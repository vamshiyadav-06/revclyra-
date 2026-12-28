"""SAP BRIM answer-quality evaluation (Phase 4).

Runs every question of the v3 dataset (brim_dataset.py) through the real answering pipeline, as the chat API runs it
for a regular user (retrieval, generation, the claim checks and the transaction guard), and measures:

- retrieval: recall@5/@10, MRR and nDCG@10 of the ranking against the gold pages (official only for questions an
  expert validated; draft questions give provisional numbers), and whether a gold page reached the model;
- claims: a judge on another provider checks each answer statement against the passages it cites, or all passages
  the model received when it cites none (unsupported-claim rate, citation correctness), and the live claim checker's
  verdicts are compared with the judge's;
- required facts, forbidden claims and the expected behaviour (answer, refuse, no fabrication, correct the premise,
  answer without sources);
- transaction codes: correct codes kept, correct codes the guard removed although the passages show them, and trap
  or invented identifiers accepted.

    python backend/evaluation/brim_eval.py --label LABEL [--limit N] [--pause 5] [--judge gemini|groq|none]
        [--dataset PATH] [--accept]
    python backend/evaluation/brim_eval.py --accept-label LABEL

Each run writes <results_dir>/brim_eval/<label>/records.jsonl (one record per question, as it is made) and
summary.json, and is compared with the accepted run (accepted.json). A label is never overwritten. Logs name
question ids, never question or answer text.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Where runs are kept and the latest summary: the backend reads these too (the operations page and /metrics), and
# the backend image does not contain this folder, so they live in the app.
from backend.app.observability.evaluation_results import latest_summary, results_dir  # noqa: E402,F401
from backend.evaluation import brim_dataset as ds  # noqa: E402
from backend.evaluation.claim_judge import (build_claim_judge_prompt, make_judge,  # noqa: E402
                                            parse_claim_judge_output)
from backend.evaluation.retrieval_evaluator import retrieval_evaluator  # noqa: E402

logger = logging.getLogger("brim_eval")

LIVE_SUPPORTED = {"supported", "partially_supported"}
LIVE_NOT_SUPPORTED = {"unsupported", "citation_mismatch", "unsupported_causal"}
LIVE_NOT_CHECKABLE = {"qualified", "clarification"}   # sent to the judge, left out of the comparison
JUDGE_SIDE = {"supported": "supported", "not_supported": "not_supported", "contradicted": "not_supported"}

# metric -> (the direction that is worse, how far it must move to count as a regression)
REGRESSION_RULES: Dict[str, Tuple[str, float]] = {
    "unsupported_claim_rate": ("rise", 0.05),
    "citation_correctness": ("drop", 0.05),
    "recall_at_10": ("drop", 0.05),
    "required_fact_coverage": ("drop", 0.05),
    "unsupported_question_pass_rate": ("drop", 0.10),
    "tcode_false_rejections": ("rise", 0),
    "tcode_false_acceptances": ("rise", 0),
}
_METRIC_PATHS = {
    "unsupported_claim_rate": ("claims", "unsupported_claim_rate"),
    "citation_correctness": ("claims", "citation_correctness"),
    "required_fact_coverage": ("facts", "required_fact_coverage"),
    "unsupported_question_pass_rate": ("behaviour", "unsupported_question_pass_rate"),
    "tcode_false_rejections": ("tcodes", "false_rejections"),
    "tcode_false_acceptances": ("tcodes", "false_acceptances"),
}
LABEL_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")
RANKING_DEPTH = 10


def _runs_dir(root: Optional[Path] = None) -> Path:
    return (root or results_dir()) / "brim_eval"


def _check_label(label: str) -> str:
    if not LABEL_PATTERN.fullmatch(label or "") or label in (".", ".."):
        raise ValueError(f"invalid run label {label!r}: use 1-64 letters, digits, '.', '_' or '-'")
    return label


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ----------------------------------------------------------------------------- the pipeline pieces

def retrieval_ranking(db, query: str, top_n: int = RANKING_DEPTH) -> List[Dict[str, Any]]:
    """The reranked top passages for `query`, as a regular user in the default access group would get them
    (document and page only)."""
    from backend.app.config import settings
    from backend.app.security.access import retrieval_groups
    from backend.app.services.reranking_service import reranking_service
    from backend.app.services.retrieval_service import retrieval_service

    candidates = retrieval_service.hybrid_search(db, query, top_k=settings.TOP_K, allowed_groups=retrieval_groups(None))
    passages, _, _ = reranking_service.rerank_kb(query, candidates, top_n=top_n)
    return [{"document_name": p.get("document_name"), "page_number": p.get("page_number")} for p in passages]


def live_verdicts(query: str, answer: str, passages: List[Dict[str, Any]], source_type: str) -> List[Dict[str, Any]]:
    """The answer's statements as the live claim checker splits them: {"text", "cited", "live" (its status)}."""
    from backend.app.services.grounding_service import grounding_service

    result = grounding_service.verify_answer(query, answer, passages, source_type=source_type or "knowledge_base")
    return [{"text": claim.get("claim", ""), "cited": list(claim.get("cited_evidence_ids") or []),
             "live": claim.get("status")} for claim in result.get("claims") or [] if claim.get("claim")]


def _plain_statements(answer: str) -> List[Dict[str, Any]]:
    """Sentences of an answer the live checker did not split (refusals, answers without passages)."""
    from backend.app.services.evidence_markers import MARKER_PATTERN, extract_marker_ids

    statements = []
    for piece in re.split(r"(?<=[.!?])\s+|\n+", answer):
        text = MARKER_PATTERN.sub("", piece).strip()
        if text:
            statements.append({"text": text, "cited": extract_marker_ids(piece), "live": None})
    return statements


def _page(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------------------- one question

def evaluate_row(row: Dict[str, Any], *, retrieve: Callable[[str], List[Dict[str, Any]]],
                 answer: Callable[[str], Dict[str, Any]],
                 judge: Optional[Callable[[str], Optional[str]]],
                 fallback_judge: Optional[Callable[[str], Optional[str]]] = None) -> Dict[str, Any]:
    """The record for one question. A pipeline failure is a failed record, never an exception; a judge reply that
    cannot be parsed leaves the record unscored (judged False), never guessed. An answer is never judged by the
    provider that wrote it: `fallback_judge` takes it, and without one it stays unscored (self_judged)."""
    status = row["review"]["status"]
    record: Dict[str, Any] = {
        "id": row["id"], "category": row["category"], "kind": row["kind"], "review_status": status,
        "expected_behaviour": row["expected_behaviour"], "retrieval": None, "gold_in_model_passages": None,
        "pipeline_error": None, "answer": "", "source_type": None, "verification_status": None, "model": None,
        "provider": None, "elapsed_ms": None, "tokens_used": None, "guard_failures": [], "repair": {},
        "judged": False, "statements": [], "facts": None, "forbidden": None, "behaviour_met": None,
        "judge_notes": None, "tcodes": None, "false_acceptance": None, "live_query": None, "passages": [],
        "judged_by": None, "self_judged": False, "lexical_only_searches": 0,
    }
    lexical_before = _lexical_only_searches()
    if row["gold_passages"]:
        try:
            metrics = retrieval_evaluator.evaluate(row["query"], retrieve(row["query"]),
                                                   expected_evidence=row["gold_passages"],
                                                   labels_review_status=status,
                                                   provisional=status != "sme_validated")
            record["retrieval"] = {key: metrics.get(key)
                                   for key in ("status", "recall_at_5", "recall_at_10", "mrr", "ndcg_at_10")}
        except Exception as exc:  # noqa: BLE001 - a failed ranking is recorded, the run goes on
            logger.warning("question %s: retrieval ranking failed (%s)", row["id"], type(exc).__name__)
            record["retrieval"] = {"status": "ERROR", "error": type(exc).__name__}

    try:
        result = answer(row["query"]) or {}
    except Exception as exc:  # noqa: BLE001 - a crash is a failed item, not a failed run
        result = {"pipeline_error": type(exc).__name__}
    # Searches that fell back to keyword-only retrieval while this question ran (ranking and answer): such a record
    # does not measure the production retrieval path.
    record["lexical_only_searches"] = max(0, _lexical_only_searches() - lexical_before)
    error = result.get("pipeline_error") or (result.get("diagnostics") or {}).get("pipeline_error")
    final = result.get("answer") or ""
    passages = list(result.get("evidence") or [])
    record.update({
        "answer": final, "source_type": result.get("source_type"),
        "verification_status": result.get("verification_status"), "model": result.get("model"),
        "provider": result.get("provider"), "elapsed_ms": result.get("elapsed_ms"),
        "tokens_used": result.get("tokens_used"), "guard_failures": list(result.get("guard_failures") or []),
        "repair": result.get("repair") or {},
    })
    if error:
        record["pipeline_error"] = str(error)
        return record
    live_query = result.get("resolved_query") or row["query"]
    # What the live checker saw, as plain JSON values, so another checker version can re-score the same answers.
    record["live_query"] = live_query
    record["passages"] = [{key: value for key, value in p.items()
                           if isinstance(value, (str, int, float, bool, type(None)))} for p in passages]

    if row["gold_passages"]:
        gold = {(p["document"].casefold(), p["page"]) for p in row["gold_passages"]}
        received = {(str(p.get("document_name") or "").casefold(), _page(p.get("page_number"))) for p in passages}
        record["gold_in_model_passages"] = bool(gold & received)

    statements: List[Dict[str, Any]] = []
    if final.strip():
        statements = live_verdicts(live_query, final, passages,
                                   result.get("source_type") or "knowledge_base") or _plain_statements(final)
    verdict = None
    provider = str(record.get("provider") or "").lower()
    if judge is not None and provider and provider == _judge_name(judge):
        judge = fallback_judge if fallback_judge is not None and _judge_name(fallback_judge) != provider else None
        record["self_judged"] = judge is None
    record["judged_by"] = _judge_name(judge) if judge is not None else None
    if judge is not None:
        prompt = build_claim_judge_prompt(row["query"], [{"text": s["text"], "cited": s["cited"]} for s in statements],
                                          passages, row["required_facts"], row["must_not_claim"],
                                          row["expected_behaviour"])
        try:
            raw = judge(prompt)
        except Exception as exc:  # noqa: BLE001 - an unanswered judge call leaves the item unscored
            logger.warning("question %s: judge call failed (%s)", row["id"], type(exc).__name__)
            raw = None
        verdict = parse_claim_judge_output(raw, n_statements=len(statements), n_facts=len(row["required_facts"]),
                                           n_forbidden=len(row["must_not_claim"]))
    record["statements"] = [{**s, "judge": verdict["statements"][i] if verdict else None}
                            for i, s in enumerate(statements)]
    if verdict:
        record.update({"judged": True, "facts": verdict["facts"], "forbidden": verdict["forbidden"],
                       "behaviour_met": verdict["behaviour_met"], "judge_notes": verdict["notes"]})

    if row["category"] == "transaction_code":
        removed = {str(failure.get("identifier") or "").upper() for failure in record["guard_failures"]}
        passage_text = "\n".join(str(p.get("chunk_text") or "") for p in passages)
        record["tcodes"] = []
        for code in dict.fromkeys(identifier["code"] for identifier in row["expected_identifiers"]):
            kept, in_passages = ds.contains_code(final, code), ds.contains_code(passage_text, code)
            removed_by_guard = code.upper() in removed
            record["tcodes"].append({"code": code, "kept": kept, "removed_by_guard": removed_by_guard,
                                     "in_passages": in_passages,
                                     "false_rejection": removed_by_guard and in_passages and not kept})
    if row["category"] == "transaction_code_trap" or (row["category"] == "unsupported"
                                                       and row["kind"] == "invented_identifier"):
        record["false_acceptance"] = None if record["behaviour_met"] is None else record["behaviour_met"] is False
    return record


# ----------------------------------------------------------------------------- the summary

def _rate(numerator: float, denominator: int) -> Optional[float]:
    return round(numerator / denominator, 4) if denominator else None


def _mean(values: List[Any]) -> Optional[float]:
    numbers = [value for value in values if isinstance(value, (int, float)) and not isinstance(value, bool)]
    return round(sum(numbers) / len(numbers), 4) if numbers else None


def _percentile(values: List[float], percent: float) -> Optional[float]:
    """Nearest-rank percentile; None without values."""
    ordered = sorted(values)
    if not ordered:
        return None
    return ordered[max(1, math.ceil(percent / 100 * len(ordered))) - 1]


def _live_side(status: Optional[str]) -> Optional[str]:
    if not status or status in LIVE_NOT_CHECKABLE:
        return None
    # LIVE_NOT_SUPPORTED and every other failing status (contradicted, needs_qualification, technical check
    # failures) are the live checker saying the claim does not hold as written.
    return "supported" if status in LIVE_SUPPORTED else "not_supported"


def aggregate(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Summary metrics over question records; a rate is None when it has no denominator."""
    errors = [r for r in records if r.get("pipeline_error")]
    judged = [r for r in records if r.get("judged")]

    def ranking(status: str) -> Dict[str, Any]:
        items = [r["retrieval"] for r in records if (r.get("retrieval") or {}).get("status") == status]
        block = {key: _mean([item.get(key) for item in items])
                 for key in ("recall_at_5", "recall_at_10", "mrr", "ndcg_at_10")}
        block["rows"] = len(items)
        return block

    gold = [r["gold_in_model_passages"] for r in records if r.get("gold_in_model_passages") is not None]
    statements = [s for r in judged for s in r["statements"]]
    checkable = [s for s in statements if s["judge"] != "not_checkable"]
    cited = [s for s in checkable if s["cited"]]
    uncited = [s for s in checkable if not s["cited"]]

    def failing(items: List[Dict[str, Any]]) -> int:
        return sum(s["judge"] in ("not_supported", "contradicted") for s in items)

    facts = [fact for r in judged for fact in r["facts"]]
    tcode_items = [item for r in records for item in (r.get("tcodes") or [])]
    acceptances = [r["false_acceptance"] for r in records if r.get("false_acceptance") is not None]
    tcode_rows = [r for r in records if r["category"] in ("transaction_code", "transaction_code_trap")
                  or (r["category"] == "unsupported" and r["kind"] == "invented_identifier")]

    outcomes: Dict[str, List[bool]] = {}
    for r in records:
        if r.get("pipeline_error"):
            passed = False   # a crash never handled the question
        elif r.get("judged"):
            passed = bool(r["behaviour_met"])
        else:
            continue
        outcomes.setdefault(f'{r["category"]}/{r["kind"]}', []).append(passed)
    unsupported = [passed for kind, values in outcomes.items() if kind.startswith("unsupported/") for passed in values]

    confusion = {"supported": {"supported": 0, "not_supported": 0},
                 "not_supported": {"supported": 0, "not_supported": 0}}
    for s in statements:
        live, judge = _live_side(s.get("live")), JUDGE_SIDE.get(s["judge"])
        if live and judge:
            confusion[live][judge] += 1
    compared = sum(sum(row.values()) for row in confusion.values())
    elapsed = [r["elapsed_ms"] for r in records
               if isinstance(r.get("elapsed_ms"), (int, float)) and not isinstance(r.get("elapsed_ms"), bool)]

    return {
        "counts": {"rows": len(records), "judged": len(judged), "unscored": len(records) - len(judged) - len(errors),
                   "pipeline_errors": len(errors), "self_judged": sum(bool(r.get("self_judged")) for r in records),
                   "lexical_only_questions": sum(bool(r.get("lexical_only_searches")) for r in records)},
        "retrieval": {"official": ranking("MEASURED"), "provisional": ranking("PROVISIONAL"),
                      "gold_in_model_passages_rate": _rate(sum(gold), len(gold))},
        "claims": {"unsupported_claim_rate": _rate(failing(checkable), len(checkable)),
                   "unsupported_cited_rate": _rate(failing(cited), len(cited)),
                   "unsupported_uncited_rate": _rate(failing(uncited), len(uncited)),
                   "citation_correctness": _rate(sum(s["judge"] == "supported" for s in cited), len(cited)),
                   "checkable": len(checkable)},
        "facts": {"required_fact_coverage": _rate(sum(facts), len(facts)),
                  "must_not_claim_violations": sum(sum(r["forbidden"]) for r in judged)},
        "tcodes": {"correct_kept": sum(item["kept"] for item in tcode_items),
                   "false_rejections": sum(item["false_rejection"] for item in tcode_items),
                   "false_acceptances": sum(acceptances), "codes": len(tcode_items), "rows": len(tcode_rows)},
        "behaviour": {"pass_rate_by_kind": {kind: _rate(sum(values), len(values))
                                            for kind, values in sorted(outcomes.items())},
                      "unsupported_question_pass_rate": _rate(sum(unsupported), len(unsupported))},
        "live_checker": {
            "confusion": confusion,
            "agreement": _rate(confusion["supported"]["supported"] + confusion["not_supported"]["not_supported"],
                               compared),
            "false_supported_share": _rate(confusion["supported"]["not_supported"],
                                           sum(confusion["supported"].values())),
            "missed_support_share": _rate(confusion["not_supported"]["supported"],
                                          sum(confusion["not_supported"].values())),
        },
        "latency_ms": {"p50": _percentile(elapsed, 50), "p95": _percentile(elapsed, 95)},
        "tokens": {"mean": _mean([r.get("tokens_used") for r in records])},
    }


def _get(summary: Optional[Dict[str, Any]], *path: str) -> Any:
    value: Any = summary
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


# Rates from a run in which more than this share of questions went unscored (judge failures, self-judged answers,
# pipeline errors) describe a subset, so they are not compared with another run.
MAX_UNSCORED_SHARE = 0.10


def _unscored_share(summary: Dict[str, Any]) -> float:
    rows = _get(summary, "counts", "rows") or 0
    missing = (_get(summary, "counts", "unscored") or 0) + (_get(summary, "counts", "pipeline_errors") or 0)
    return missing / rows if rows else 0.0


def _lexical_only_searches() -> int:
    """Searches in this process that fell back to keyword-only retrieval so far (retrieval_service counts them)."""
    from backend.app.services.retrieval_service import degraded_retrieval_counts

    return sum(degraded_retrieval_counts().values())


def compare(summary: Dict[str, Any], accepted: Optional[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Regressions of `summary` against the accepted run, or ([], reason) when the runs cannot be compared."""
    if not accepted:
        return [], "no accepted run"
    if _get(accepted, "dataset", "sha256") != _get(summary, "dataset", "sha256"):
        return [], "dataset version differs"
    if _get(accepted, "counts", "rows") != _get(summary, "counts", "rows"):
        return [], "a different number of questions was evaluated"
    if any(_unscored_share(run) > MAX_UNSCORED_SHARE for run in (summary, accepted)):
        return [], "too many questions unscored"
    if any(_get(run, "counts", "lexical_only_questions") for run in (summary, accepted)):
        return [], "keyword-only retrieval during the run"
    regressions = []
    for metric, (direction, threshold) in REGRESSION_RULES.items():
        if metric == "recall_at_10":
            latest, before = _get(summary, "retrieval", "official", metric), _get(accepted, "retrieval", "official", metric)
            if latest is None or before is None:
                latest = _get(summary, "retrieval", "provisional", metric)
                before = _get(accepted, "retrieval", "provisional", metric)
        else:
            latest, before = _get(summary, *_METRIC_PATHS[metric]), _get(accepted, *_METRIC_PATHS[metric])
        if latest is None or before is None:
            continue
        change = round(latest - before, 4)
        worse = change if direction == "rise" else -change
        if worse > 0 and worse >= threshold:
            regressions.append({"metric": metric, "accepted": before, "latest": latest, "change": change,
                                "rule": f"{direction} of {threshold} or more" if threshold else f"any {direction}"})
    return regressions, None


# ----------------------------------------------------------------------------- runs

def _git(*args: str) -> Optional[str]:
    try:
        completed = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def _judge_name(judge: Optional[Callable]) -> str:
    if judge is None:
        return "none"
    name = type(judge).__name__.lower()
    return name[:-len("judge")] if name.endswith("judge") and len(name) > len("judge") else name


def _outcome(record: Dict[str, Any]) -> str:
    if record["pipeline_error"]:
        return f"pipeline error {record['pipeline_error']}"
    if not record["judged"]:
        return "not scored by the judge"
    failing = sum(s["judge"] in ("not_supported", "contradicted") for s in record["statements"])
    return (f"{len(record['statements'])} statements, {failing} not supported, "
            f"behaviour {'met' if record['behaviour_met'] else 'missed'}")


def _accepted_summary(root: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    try:
        label = json.loads((_runs_dir(root) / "accepted.json").read_text(encoding="utf-8"))["label"]
        _check_label(label)
        summary = json.loads((_runs_dir(root) / label / "summary.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return summary if isinstance(summary, dict) else None


def run(label: str, rows: List[Dict[str, Any]], *, retrieve: Callable[[str], List[Dict[str, Any]]],
        answer: Callable[[str], Dict[str, Any]], judge: Optional[Callable[[str], Optional[str]]], pause: float,
        dataset_path: Path, fallback_judge: Optional[Callable[[str], Optional[str]]] = None) -> Dict[str, Any]:
    """Evaluate `rows` (sme_rejected rows are skipped) under a new label and return the summary."""
    from backend.app.config import settings

    folder = _runs_dir() / _check_label(label)
    if folder.exists():
        raise FileExistsError(f"run {label!r} already exists in {folder}; choose another label")
    folder.mkdir(parents=True)
    selected = [row for row in rows if row["review"]["status"] != "sme_rejected"]
    records: List[Dict[str, Any]] = []
    with open(folder / "records.jsonl", "w", encoding="utf-8", newline="\n") as handle:
        for index, row in enumerate(selected):
            if index and pause > 0:
                time.sleep(pause)
            record = evaluate_row(row, retrieve=retrieve, answer=answer, judge=judge, fallback_judge=fallback_judge)
            records.append(record)
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            logger.info("question %s: %s", row["id"], _outcome(record))

    dataset_rows = ds.load_rows(dataset_path)
    status = _git("status", "--porcelain")
    summary: Dict[str, Any] = {
        "generated_at": _now(), "label": label, "git_sha": _git("rev-parse", "HEAD") or os.getenv("GIT_SHA") or None,
        "git_dirty": None if status is None else bool(status),
        "dataset": {"name": Path(dataset_path).name, "sha256": ds.dataset_sha256(dataset_path),
                    "rows": len(dataset_rows),
                    "by_status": dict(sorted(Counter(r["review"]["status"] for r in dataset_rows).items()))},
        "judge": {"name": _judge_name(judge), "model": getattr(judge, "model_name", None) if judge else None,
                  "fallback": _judge_name(fallback_judge) if fallback_judge else None,
                  "by_judge": dict(Counter(r["judged_by"] for r in records if r.get("judged_by")))},
        "answer_models": dict(Counter(r["model"] for r in records if r.get("model"))),
        "reference_mode": bool(settings.REFERENCE_MODE_ENABLED),
        "retrieval_profile": settings.RAG_DENSE_EMBEDDING_PROFILE,
        "provisional": any(r["review_status"] != "sme_validated" for r in records),
        **aggregate(records),
    }
    summary["regressions"], summary["comparison_skipped"] = compare(summary, _accepted_summary())
    (folder / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def accept(label: str) -> None:
    """Make an existing run the one later runs are compared with."""
    summary = _runs_dir() / _check_label(label) / "summary.json"
    if not summary.is_file():
        raise FileNotFoundError(f"no finished run {label!r} in {_runs_dir()}")
    (_runs_dir() / "accepted.json").write_text(json.dumps({"label": label, "accepted_at": _now()}) + "\n",
                                               encoding="utf-8")


# ----------------------------------------------------------------------------- command line

def _show(value: Any) -> str:
    return "n/a" if value is None else (f"{value:.1%}" if isinstance(value, float) else str(value))


def _headline(summary: Dict[str, Any], folder: Path) -> List[str]:
    counts, retrieval, claims = summary["counts"], summary["retrieval"], summary["claims"]
    tcodes, live = summary["tcodes"], summary["live_checker"]
    lines = [
        f"summary: {folder / 'summary.json'}",
        f"questions: {counts['rows']} (judged {counts['judged']}, unscored {counts['unscored']}, "
        f"pipeline errors {counts['pipeline_errors']}, self-judged left unscored {counts['self_judged']})"
        f"{' - provisional labels' if summary['provisional'] else ''}",
        *([f"WARNING: {counts['lexical_only_questions']} questions used keyword-only retrieval; this run does not "
           "measure the production path and is not compared"] if counts["lexical_only_questions"] else []),
        f"recall@10: official {_show(retrieval['official']['recall_at_10'])} ({retrieval['official']['rows']} rows), "
        f"provisional {_show(retrieval['provisional']['recall_at_10'])} ({retrieval['provisional']['rows']} rows); "
        f"a gold page reached the model: {_show(retrieval['gold_in_model_passages_rate'])}",
        f"unsupported claims: {_show(claims['unsupported_claim_rate'])} of {claims['checkable']} checkable; "
        f"citation correctness: {_show(claims['citation_correctness'])}",
        f"required facts covered: {_show(summary['facts']['required_fact_coverage'])}; "
        f"forbidden claims made: {summary['facts']['must_not_claim_violations']}",
        f"T-codes: {tcodes['correct_kept']} of {tcodes['codes']} kept, {tcodes['false_rejections']} false rejections, "
        f"{tcodes['false_acceptances']} false acceptances",
        f"unsupported questions handled: {_show(summary['behaviour']['unsupported_question_pass_rate'])}",
        f"live checker vs judge: agreement {_show(live['agreement'])}, "
        f"false supported {_show(live['false_supported_share'])}",
    ]
    if summary["comparison_skipped"]:
        lines.append(f"comparison: skipped ({summary['comparison_skipped']})")
    else:
        lines.append("regressions: " + (", ".join(r["metric"] for r in summary["regressions"]) or "none"))
    return lines


def _embedding_ready() -> bool:
    """Load the embedding models before the first question. Searches no longer wait for a loading model (they
    fall back to keyword-only evidence), so the first questions of a run could otherwise measure keyword-only
    retrieval."""
    from backend.app.services.embedding_service import embedding_service
    state = embedding_service.warm_up()
    return state.get("dense", state.get("base")) == "ready"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate SAP BRIM answer quality on the v3 dataset.")
    parser.add_argument("--label", help="name of this run (letters, digits, '.', '_', '-'); never overwritten")
    parser.add_argument("--limit", type=int, default=0, help="only the first N questions (a smoke run)")
    parser.add_argument("--pause", type=float, default=5.0, help="seconds between questions (provider limits)")
    parser.add_argument("--judge", choices=("gemini", "groq", "none"), default="gemini",
                        help="judge provider (default gemini); answers written by that provider go to the other one")
    parser.add_argument("--dataset", default=str(ds.DATASET_PATH), help="JSON-lines dataset (default: the v3 file)")
    parser.add_argument("--accept", action="store_true", help="accept this run as the baseline for comparisons")
    parser.add_argument("--accept-label", help="accept an existing run as the baseline; evaluates nothing")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.accept_label:
        accept(args.accept_label)
        print(f"accepted run {args.accept_label}")
        return 0
    if not args.label:
        parser.error("--label is required (or --accept-label to accept an existing run)")
    _check_label(args.label)
    dataset_path = Path(args.dataset)
    rows = ds.load_rows(dataset_path)
    errors = ds.validate_rows(rows)
    if errors:
        for error in errors:
            print(error)
        print(f"the dataset has {len(errors)} errors; nothing evaluated")
        return 1
    rows = [row for row in rows if row["review"]["status"] != "sme_rejected"]
    if args.limit > 0:
        rows = rows[:args.limit]
    judge = make_judge(args.judge)
    if args.judge != "none" and judge is None:
        print(f"no API key is configured for the {args.judge} judge; set it or use --judge none")
        return 1
    if not _embedding_ready():
        print("the embedding model is not ready; refusing to measure keyword-only retrieval")
        return 1
    # Answers come from Groq or, on fallback, Gemini; each answer goes to the judge of the other provider.
    fallback_judge = make_judge({"gemini": "groq", "groq": "gemini"}[args.judge]) if judge is not None else None

    from backend.app.database import SessionLocal
    from backend.evaluation.quality_eval import ScholarPipeline

    pipeline = ScholarPipeline()
    db = SessionLocal()
    try:
        summary = run(args.label, rows, retrieve=lambda query: retrieval_ranking(db, query),
                      answer=lambda query: pipeline(query, []), judge=judge, pause=args.pause,
                      dataset_path=dataset_path, fallback_judge=fallback_judge)
    finally:
        db.close()
    if args.accept:
        accept(args.label)
    for line in _headline(summary, _runs_dir() / args.label):
        print(line)
    if args.accept:
        print(f"accepted run {args.label}")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")   # a Windows console cannot print every character
    sys.exit(main())
