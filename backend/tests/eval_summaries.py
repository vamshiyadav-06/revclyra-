"""Answer-quality evaluation run summaries for the observability tests: the shape backend/evaluation/brim_eval.py
writes to <EVALUATION_RESULTS_DIR>/brim_eval/<label>/summary.json."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.app.observability import collectors

DAY = 86400.0


def iso_ago(seconds: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_summary(label: str = "weekly-2026-12-21", seconds_ago: float = DAY, **changes) -> dict:
    """A complete run summary generated `seconds_ago`; keyword arguments replace whole top-level keys."""
    summary = {
        "generated_at": iso_ago(seconds_ago), "label": label, "git_sha": None, "git_dirty": True,
        "dataset": {"name": "sap_brim_eval_v3.jsonl", "sha256": "ab" * 32, "rows": 120,
                    "by_status": {"draft": 100, "needs_fix": 2, "sme_validated": 18}},
        "judge": {"name": "gemini", "model": "gemini-2.5-flash"}, "answer_models": {"openai/gpt-oss-120b": 118},
        "reference_mode": True, "retrieval_profile": "bge_m3", "provisional": True,
        "counts": {"rows": 120, "judged": 117, "unscored": 2, "pipeline_errors": 1},
        "retrieval": {
            "official": {"recall_at_5": 0.6, "recall_at_10": 0.7, "mrr": 0.5, "ndcg_at_10": 0.55, "rows": 15},
            "provisional": {"recall_at_5": 0.5, "recall_at_10": 0.62, "mrr": 0.41, "ndcg_at_10": 0.47, "rows": 80},
            "gold_in_model_passages_rate": 0.81,
        },
        "claims": {"unsupported_claim_rate": 0.12, "unsupported_cited_rate": 0.1, "unsupported_uncited_rate": 0.2,
                   "citation_correctness": 0.85, "checkable": 412},
        "facts": {"required_fact_coverage": 0.7, "must_not_claim_violations": 2},
        "tcodes": {"correct_kept": 20, "false_rejections": 1, "false_acceptances": 0, "codes": 22, "rows": 38},
        "behaviour": {"pass_rate_by_kind": {"unsupported/out_of_domain": 1.0},
                      "unsupported_question_pass_rate": 0.88},
        "live_checker": {"confusion": {"supported": {"supported": 300, "not_supported": 20},
                                       "not_supported": {"supported": 30, "not_supported": 50}},
                         "agreement": 0.875, "false_supported_share": 0.0625, "missed_support_share": 0.375},
        "latency_ms": {"p50": 9000.0, "p95": 21000.0}, "tokens": {"mean": 5200.0},
        "regressions": [], "comparison_skipped": "no accepted run",
    }
    summary.update(changes)
    return summary


class ResultsFolder:
    """`root` as EVALUATION_RESULTS_DIR, read through a fresh 60-second cache whose clock the test moves."""

    def __init__(self, root: Path, monkeypatch) -> None:
        self.root, self.now = root, 0.0
        monkeypatch.setenv("EVALUATION_RESULTS_DIR", str(root))
        monkeypatch.setattr(collectors, "EVALUATION", collectors.IngestionSnapshotCache(
            collectors.read_evaluation, ttl_seconds=60.0, clock=lambda: self.now))

    def write(self, summary: dict) -> Path:
        folder = self.root / "brim_eval" / summary["label"]
        folder.mkdir(parents=True)
        (folder / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
        return folder

    def later(self, seconds: float = 61.0) -> None:
        self.now += seconds
