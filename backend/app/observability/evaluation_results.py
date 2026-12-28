"""
The answer-quality evaluation's run summaries (Phase 4).

backend/evaluation/brim_eval.py writes one folder per run under <EVALUATION_RESULTS_DIR>/brim_eval/<label>/:
summary.json (figures) and records.jsonl (question, answer and passage text). The admin operations page and
GET /metrics read the latest summary through summary_figures(), which copies only numbers, the run label and metric
names; records.jsonl is never read here.

The evaluation tools are not in the backend image (.dockerignore), so this module imports none of them; brim_eval
imports results_dir() and latest_summary() from here.
"""

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# The default outside Docker; docker-compose.prod.yml sets /app/evaluation_results (the evaluation_results volume).
DEFAULT_RESULTS_DIR = Path(__file__).resolve().parents[2] / "evaluation" / "results"
_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")  # run labels (brim_eval.LABEL_PATTERN) and metric names
# Why brim_eval.compare() did not compare a run with the accepted run; any other value shows as "not compared".
SKIP_REASONS = ("no accepted run", "dataset version differs", "a different number of questions was evaluated",
                "too many questions unscored", "keyword-only retrieval during the run")


def results_dir() -> Path:
    """EVALUATION_RESULTS_DIR when set (the server's evaluation volume), else backend/evaluation/results."""
    configured = os.getenv("EVALUATION_RESULTS_DIR", "").strip()
    return Path(configured) if configured else DEFAULT_RESULTS_DIR


def latest_summary(root: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """The readable run summary with the greatest generated_at, or None. Unreadable summaries are skipped with a
    warning that names only their folder."""
    folder = (root or results_dir()) / "brim_eval"
    if not folder.is_dir():
        return None
    latest = None
    for path in sorted(folder.glob("*/summary.json")):
        try:
            summary = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            summary = None
        if not isinstance(summary, dict) or not isinstance(summary.get("generated_at"), str):
            logger.warning("Skipping an unreadable evaluation summary in %s", path.parent.name)
            continue
        if latest is None or summary["generated_at"] > latest["generated_at"]:
            latest = summary
    return latest


def summary_timestamp(summary: Dict[str, Any]) -> float:
    """The run's generated_at in seconds since the epoch; ValueError when it is not an ISO 8601 time."""
    moment = datetime.fromisoformat(str(summary["generated_at"]).replace("Z", "+00:00"))
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()


def _number(value: Any) -> Optional[float]:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def summary_figures(summary: Dict[str, Any], now: float) -> Dict[str, Any]:
    """What the operations page shows of a run summary (`now` in seconds since the epoch). Nothing is copied but
    numbers, the run label and metric names, so no text a summary might carry can reach the page. Raises when the
    run time cannot be read."""
    timestamp = summary_timestamp(summary)
    dataset = summary.get("dataset") or {}
    by_status = dataset.get("by_status") or {}
    retrieval = summary.get("retrieval") or {}
    official = _number((retrieval.get("official") or {}).get("recall_at_10"))
    provisional = _number((retrieval.get("provisional") or {}).get("recall_at_10"))
    claims, tcodes, counts = summary.get("claims") or {}, summary.get("tcodes") or {}, summary.get("counts") or {}
    label, skipped = summary.get("label"), summary.get("comparison_skipped")
    return {
        "generated_at": summary["generated_at"],
        "age_seconds": max(0, int(now - timestamp)),
        "label": label if isinstance(label, str) and _NAME.fullmatch(label) else None,
        "dataset_rows": _number(dataset.get("rows")),
        "reviewed_rows": _number(by_status.get("sme_validated", 0)),
        "draft_rows": _number(by_status.get("draft", 0)),
        "provisional": bool(summary.get("provisional")),
        "unsupported_claim_rate": _number(claims.get("unsupported_claim_rate")),
        "citation_correctness": _number(claims.get("citation_correctness")),
        # Official recall needs expert-reviewed page labels; until enough exist, the agent-checked labels stand in.
        "recall_at_10": official if official is not None else provisional,
        "recall_basis": "official" if official is not None else "provisional" if provisional is not None else None,
        "tcode_false_acceptances": _number(tcodes.get("false_acceptances")),
        "tcode_false_rejections": _number(tcodes.get("false_rejections")),
        "unsupported_question_pass_rate": _number((summary.get("behaviour") or {}).get("unsupported_question_pass_rate")),
        # How much of the dataset the figures cover: a partial or smoke run must not pass for a full one.
        "questions_evaluated": _number(counts.get("rows")),
        "questions_judged": _number(counts.get("judged")),
        "lexical_only_questions": _number(counts.get("lexical_only_questions")),
        "regressions": [
            {"metric": item["metric"], "accepted": _number(item.get("accepted")), "latest": _number(item.get("latest"))}
            for item in summary.get("regressions") or []
            if isinstance(item, dict) and isinstance(item.get("metric"), str) and _NAME.fullmatch(item["metric"])
        ],
        # None: compared, and `regressions` is the outcome. Otherwise the run was not compared, and why.
        "comparison_skipped": None if not skipped else skipped if skipped in SKIP_REASONS else "not compared",
    }
