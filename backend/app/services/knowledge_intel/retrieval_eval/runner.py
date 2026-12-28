"""Runs a document-specific retrieval evaluation and decides whether publishing keeps or improves retrieval quality.

prepare(): after chunking, extract the document profile and generate its questions (stored, so the administrator
           sees them before validation ends and a re-validation asks the same questions).
evaluate(): baseline run (published knowledge base) and candidate run (with the staged passages), per-question
           metrics, the comparison, the decision rules, and the stored report. Returns the validation check.

Decision rules are a list (`RULES`); each reads the summary and the settings and returns failure reasons. A new rule
is one more function in that list."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.services.knowledge_intel.retrieval_eval import config as eval_config
from backend.app.services.knowledge_intel.retrieval_eval.metrics import (METRICS, MetricContext, RankedPassage,
                                                                         composite, describe, grade, score)
from backend.app.services.knowledge_intel.retrieval_eval.profile import ChunkView, extract_profile
from backend.app.services.knowledge_intel.retrieval_eval.questions import (CONTROL, DOCUMENT, EvalQuestion,
                                                                           control_questions, generate)
from backend.app.services.knowledge_intel.retrieval_eval.retriever import Backend, DatabaseBackend, Retriever

CHECK_NAME = "retrieval_evaluation"
REPORT_KEY = "retrieval_evaluation"
REPORT_VERSION = 1
_SNIPPET = 220
# A composite change smaller than this is reported as "maintained", not as an improvement or a drop.
_SAME = 0.005


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


def chunk_views(db: Session, document_id: Optional[str]) -> List[ChunkView]:
    from backend.app.models.chunk import DocumentChunk
    if not document_id:
        return []
    rows = (db.query(DocumentChunk.id, DocumentChunk.chunk_text, DocumentChunk.section)
            .filter(DocumentChunk.document_id == document_id).order_by(DocumentChunk.chunk_index).all())
    return [ChunkView(id=r[0], text=r[1] or "", section=r[2]) for r in rows]


# ---- preparation --------------------------------------------------------------------------------------------------

def _prepared(update, chunks: Sequence[ChunkView], cfg: eval_config.EvalConfig) -> Dict[str, Any]:
    stored = (update.evaluation or {}).get(REPORT_KEY) or {}
    if (stored.get("document_id") == update.document_id and stored.get("questions") is not None
            and stored.get("max_questions") == cfg.max_questions):
        return stored
    profile = extract_profile(chunks, title=update.title or "", analysis=update.analysis or {})
    questions = generate(profile, chunks, title=update.title or "", limit=cfg.max_questions)
    return {"version": REPORT_VERSION, "status": "prepared", "document_id": update.document_id,
            "prepared_at": _now(), "max_questions": cfg.max_questions, "profile": profile.to_json(),
            "questions": [q.to_json() for q in questions]}


def prepare(db: Session, update, chunks: Optional[Sequence[ChunkView]] = None) -> Dict[str, Any]:
    """Profile and questions of the update's chunked document, stored in update.evaluation. Does not commit."""
    chunks = chunk_views(db, update.document_id) if chunks is None else chunks
    report = _prepared(update, chunks, eval_config.load())
    evaluation = dict(update.evaluation or {})
    evaluation[REPORT_KEY] = report
    update.evaluation = evaluation
    return report


# ---- scoring ------------------------------------------------------------------------------------------------------

def _passage_json(rank: int, p: RankedPassage) -> Dict[str, Any]:
    text = " ".join((p.text or "").split())
    return {"rank": rank, "chunk_id": p.chunk_id, "document_id": p.document_id, "title": p.title,
            "is_new": p.is_new, "grade": round(p.grade, 3), "score": p.score, "dense": p.dense,
            "lexical": p.lexical, "snippet": text[:_SNIPPET] + ("…" if len(text) > _SNIPPET else "")}


def _run_json(values, comp, ranked: Sequence[RankedPassage], keep: int) -> Dict[str, Any]:
    return {"metrics": values, "composite": comp,
            "top": [_passage_json(i + 1, p) for i, p in enumerate(ranked[:keep])]}


def _mean(values: List[float]) -> Optional[float]:
    return round(sum(values) / len(values), 4) if values else None


def _compare(rows: List[Dict[str, Any]], names: Sequence[str]) -> Dict[str, Any]:
    """Means over the questions where a value is defined in both runs, so both sides average the same questions."""
    metrics = {}
    for name in names:
        pairs = [(r["baseline"]["metrics"].get(name), r["candidate"]["metrics"].get(name)) for r in rows]
        pairs = [(b, a) for b, a in pairs if b is not None and a is not None]
        before, after = _mean([b for b, _ in pairs]), _mean([a for _, a in pairs])
        metrics[name] = {"before": before, "after": after, "questions": len(pairs),
                         "delta": None if before is None else round(after - before, 4)}
    pairs = [(r["baseline"]["composite"], r["candidate"]["composite"]) for r in rows]
    pairs = [(b, a) for b, a in pairs if b is not None and a is not None]
    before, after = _mean([b for b, _ in pairs]), _mean([a for _, a in pairs])
    return {"questions": len(rows), "metrics": metrics,
            "composite": {"before": before, "after": after,
                          "delta": None if before is None else round(after - before, 4)}}


def _summarise(rows: List[Dict[str, Any]], cfg: eval_config.EvalConfig) -> Dict[str, Any]:
    document = [r for r in rows if r["origin"] == DOCUMENT]
    control = [r for r in rows if r["origin"] == CONTROL]
    with_delta = [r for r in rows if r["delta"] is not None]
    hits = [r for r in document if r["new_content_rank"] is not None]
    summary = {
        "document": _compare(document, cfg.metrics),
        "control": _compare(control, cfg.metrics) if control else None,
        "new_content_hit_rate": round(len(hits) / len(document), 4) if document else 0.0,
        "degraded_questions": sum(1 for r in with_delta if r["degraded"]),
        "degraded_share": round(sum(1 for r in with_delta if r["degraded"]) / len(with_delta), 4)
        if with_delta else 0.0,
    }
    delta = summary["document"]["composite"]["delta"]
    summary["verdict"] = ("not_measured" if delta is None else "improved" if delta > _SAME
                          else "regressed" if delta < -_SAME else "maintained")
    return summary


# ---- decision rules -----------------------------------------------------------------------------------------------

Failure = Dict[str, Any]
Rule = Callable[[Dict[str, Any], eval_config.EvalConfig], List[Failure]]


def _fmt(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def rule_has_questions(summary, cfg) -> List[Failure]:
    if summary["document"]["questions"] > 0:
        return []
    return [{"code": "NO_QUESTIONS", "message": "No evaluation question could be built from the document.",
             "measured": 0, "required": 1}]


def rule_new_content_found(summary, cfg) -> List[Failure]:
    rate = summary["new_content_hit_rate"]
    if summary["document"]["questions"] == 0 or rate >= cfg.min_new_content_hit_rate:
        return []
    return [{"code": "NEW_CONTENT_NOT_RETRIEVED", "measured": rate, "required": cfg.min_new_content_hit_rate,
             "message": f"The new document was in the top {cfg.top_k} results for {rate:.0%} of its own questions "
                        f"(required: {cfg.min_new_content_hit_rate:.0%})."}]


def rule_metrics_maintained(summary, cfg) -> List[Failure]:
    failures = []
    for origin, label in (("document", "the document's questions"), ("control", "the control questions")):
        part = summary.get(origin)
        for name, values in ((part or {}).get("metrics") or {}).items():
            delta = values.get("delta")
            if delta is not None and delta < -cfg.max_drop(name) - 1e-9:
                failures.append({
                    "code": "METRIC_REGRESSED", "metric": name, "origin": origin, "measured": delta,
                    "required": -cfg.max_drop(name),
                    "message": f"{METRICS[name].label} fell from {_fmt(values['before'])} to {_fmt(values['after'])} "
                               f"on {label} (allowed drop: {cfg.max_drop(name):.2f})."})
    return failures


def rule_composite_gain(summary, cfg) -> List[Failure]:
    composite_ = summary["document"]["composite"]
    if composite_["delta"] is None or composite_["delta"] >= cfg.min_composite_gain - 1e-9:
        return []
    return [{"code": "COMPOSITE_BELOW_MINIMUM", "measured": composite_["delta"], "required": cfg.min_composite_gain,
             "message": f"Overall retrieval quality changed by {composite_['delta']:+.3f} "
                        f"({_fmt(composite_['before'])} → {_fmt(composite_['after'])}); required: "
                        f"{cfg.min_composite_gain:+.3f} or better."}]


def rule_few_degraded(summary, cfg) -> List[Failure]:
    share = summary["degraded_share"]
    if share <= cfg.max_degraded_share + 1e-9:
        return []
    return [{"code": "TOO_MANY_DEGRADED_QUESTIONS", "measured": share, "required": cfg.max_degraded_share,
             "message": f"{summary['degraded_questions']} questions ({share:.0%}) got worse results by more than "
                        f"{cfg.question_drop_tolerance:.2f} (allowed: {cfg.max_degraded_share:.0%})."}]


RULES: List[Rule] = [rule_has_questions, rule_new_content_found, rule_metrics_maintained, rule_composite_gain,
                     rule_few_degraded]


# ---- evaluation ---------------------------------------------------------------------------------------------------

def _check(passed: Optional[bool], detail: Any) -> Dict[str, Any]:
    return {"name": CHECK_NAME, "passed": passed, "mandatory": True, "detail": detail}


def _score_question(question: EvalQuestion, baseline: List[RankedPassage], candidate: List[RankedPassage],
                    cfg: eval_config.EvalConfig) -> Dict[str, Any]:
    for passage in (*baseline, *candidate):
        passage.grade = round(grade(question.expected_terms, passage.text), 4)
    pool = {p.chunk_id: p.grade for p in (*baseline, *candidate)}
    ctx = MetricContext(top_k=cfg.top_k, citation_k=cfg.citation_k, relevant_grade=cfg.relevant_grade,
                        ideal_grades=sorted(pool.values(), reverse=True))
    before, after = score(question, baseline, ctx, cfg.metrics), score(question, candidate, ctx, cfg.metrics)
    comp_before, comp_after = composite(before, cfg.weight), composite(after, cfg.weight)
    delta = None if comp_before is None or comp_after is None else round(comp_after - comp_before, 4)
    return {"question_id": question.id, "origin": question.origin, "delta": delta,
            "degraded": delta is not None and delta < -cfg.question_drop_tolerance - 1e-9,
            "new_content_rank": next((i + 1 for i, p in enumerate(candidate) if p.is_new), None),
            "baseline": _run_json(before, comp_before, baseline, cfg.stored_results),
            "candidate": _run_json(after, comp_after, candidate, cfg.stored_results)}


def _compact(summary: Dict[str, Any], failures: List[Failure], control_count: int) -> Dict[str, Any]:
    document = summary["document"]
    return {"verdict": summary["verdict"], "questions": document["questions"], "control_questions": control_count,
            "new_content_hit_rate": summary["new_content_hit_rate"], "degraded_share": summary["degraded_share"],
            "composite": document["composite"],
            "metrics": {n: {k: v[k] for k in ("before", "after", "delta")} for n, v in document["metrics"].items()},
            "failures": [{"code": f["code"], "message": f["message"]} for f in failures]}


def evaluate(db: Session, update, chunks: Sequence[ChunkView], *, cfg: Optional[eval_config.EvalConfig] = None,
             backend: Optional[Backend] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(validation check, full report). The report replaces evaluation[REPORT_KEY]; nothing is committed here."""
    cfg = cfg or eval_config.load()
    report = dict(_prepared(update, chunks, cfg))
    questions = [EvalQuestion.from_json(q) for q in report.get("questions") or []]
    controls = control_questions(cfg.control_questions) if cfg.control_questions else []
    report.update({"status": "evaluated", "evaluated_at": _now(), "config": cfg.to_json(),
                   "metric_definitions": describe(cfg.metrics), "control_questions": [q.to_json() for q in controls],
                   "embedding_profile": settings.RAG_DENSE_EMBEDDING_PROFILE})
    asked = questions + controls
    pairs = []
    if questions:
        retriever = Retriever(backend or DatabaseBackend(db, settings.RAG_DENSE_EMBEDDING_PROFILE), chunks, cfg,
                              staged_document_id=update.document_id, staged_title=update.title or "")
        pairs = retriever.rank(asked)
    rows = [_score_question(q, pair.baseline, pair.candidate, cfg) for q, pair in zip(asked, pairs)]
    summary = _summarise(rows, cfg)
    failures = [failure for rule in RULES for failure in rule(summary, cfg)]
    report.update({"results": rows, "summary": summary, "failures": failures, "passed": not failures})
    return _check(not failures, _compact(summary, failures, len(controls))), report
