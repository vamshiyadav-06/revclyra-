"""Local, provider-free check of the draft intelligent-routing labels."""

import json
import math
import statistics
import time
from pathlib import Path

from backend.app.services.intelligent_query_router import intelligent_query_router
from backend.app.config import settings


DATASET = Path(__file__).parent / "datasets" / "intelligent_router_review_draft.jsonl"


def main():
    settings.INTELLIGENT_ROUTER_ENABLED = True
    rows = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]
    outcomes = []
    elapsed = []
    for row in rows:
        analysis = type("Analysis", (), {"needs_clarification": row.get("analysis_needs_clarification", False)})()
        start = time.perf_counter()
        decision = intelligent_query_router.route(row["query"], row["query"], analysis)
        elapsed.append((time.perf_counter() - start) * 1000)
        outcomes.append({
            "id": row["id"],
            "intent_correct": decision.primary_intent.value == row["primary_intent"],
            "web_expected": row["requires_web_search"],
            "web_predicted": decision.requires_web_search,
        })
    web_tp = sum(x["web_expected"] and x["web_predicted"] for x in outcomes)
    web_fp = sum(not x["web_expected"] and x["web_predicted"] for x in outcomes)
    web_fn = sum(x["web_expected"] and not x["web_predicted"] for x in outcomes)
    total = len(rows)
    sorted_ms = sorted(elapsed)
    p95 = sorted_ms[min(total - 1, math.ceil(total * 0.95) - 1)]
    report = {
        "dataset": DATASET.name,
        "label_status": "draft, not independently reviewed; fixture concordance only",
        "cases": total,
        "primary_intent_fixture_accuracy": round(sum(x["intent_correct"] for x in outcomes) / total, 4),
        "web_precision_fixture": round(web_tp / (web_tp + web_fp), 4) if web_tp + web_fp else None,
        "web_recall_fixture": round(web_tp / (web_tp + web_fn), 4) if web_tp + web_fn else None,
        "false_web_triggers": web_fp,
        "missed_web_triggers": web_fn,
        "local_rule_latency_ms_p50": round(statistics.median(sorted_ms), 4),
        "local_rule_latency_ms_p95": round(p95, 4),
        "provider_calls": 0,
        "answer_correctness": "not evaluated",
        "cases_detail": outcomes,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
