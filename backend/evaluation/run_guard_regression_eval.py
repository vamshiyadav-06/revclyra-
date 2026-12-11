"""Transaction-guard regression evaluation on a fixed, self-contained dataset (no database, no model).

  python -m backend.evaluation.run_guard_regression_eval [--dataset <jsonl>] [--output <file.json>]

Every case in datasets/transaction_guard_regression_v1.jsonl is an answer statement, the user question and the
evidence passages it is checked against. The statement goes through transaction_guard.guard_transaction_claims
exactly as a reference-mode answer does:

* expected "keep"   - a correct claim that the evidence supports (in several styles and wordings);
* expected "remove" - a wrong purpose, a table presented as a transaction, an invented or unsupported code,
                      an unsupported purpose, a release/conflict case the claim does not qualify, or an SD table
                      (VBRK/VBRP/VBAK/VBAP) presented as part of SAP BRIM / Convergent Invoicing.

Reported: false acceptance (expected remove, kept) and false rejection (expected keep, removed), overall and per
category, with the guard statuses that caused each removal.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_DATASET = Path(__file__).resolve().parent / "datasets" / "transaction_guard_regression_v1.jsonl"


def load(path: Path):
    evidence, cases, meta = {}, [], {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        kind = rec.get("record")
        if kind == "evidence":
            evidence[rec["id"]] = {"chunk_text": rec["text"], "document_name": rec["document_name"],
                                   "source_type": "knowledge_base", "evidence_id": rec["id"]}
        elif kind == "case":
            cases.append(rec)
        elif kind == "meta":
            meta = rec
    return meta, evidence, cases


def evaluate(path: Path = DEFAULT_DATASET):
    from backend.app.services import transaction_guard

    meta, evidence, cases = load(path)
    captured = []
    original_apply = transaction_guard.apply_guard

    def recording_apply(answer, verification, **kwargs):
        captured.extend(verification.get("critical_failures") or [])
        return original_apply(answer, verification, **kwargs)

    transaction_guard.apply_guard = recording_apply
    rows = []
    try:
        for case in cases:
            passages = [evidence[e] for e in case["evidence"]]
            captured.clear()
            out = transaction_guard.guard_transaction_claims(case["query"], case["claim"], passages)
            removed = bool(out["applied"])
            rows.append({
                "id": case["id"], "category": case["category"], "expected": case["expected"],
                "removed": removed,
                "correct": removed == (case["expected"] == "remove"),
                "statuses": sorted({f"{f.get('identifier')}:{f.get('status')}" for f in captured}),
            })
    finally:
        transaction_guard.apply_guard = original_apply

    by_cat = defaultdict(lambda: {"n": 0, "errors": 0})
    for r in rows:
        by_cat[r["category"]]["n"] += 1
        by_cat[r["category"]]["errors"] += 0 if r["correct"] else 1
    must_remove = [r for r in rows if r["expected"] == "remove"]
    must_keep = [r for r in rows if r["expected"] == "keep"]
    summary = {
        "dataset": meta.get("version", path.name),
        "cases": len(rows),
        "false_acceptance": {"n": len(must_remove), "kept": sum(not r["removed"] for r in must_remove)},
        "false_rejection": {"n": len(must_keep), "removed": sum(r["removed"] for r in must_keep)},
        "by_category": dict(sorted(by_cat.items())),
    }
    return summary, rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET))
    parser.add_argument("--output")
    args = parser.parse_args()
    summary, rows = evaluate(Path(args.dataset))
    print(json.dumps(summary, indent=2))
    for r in rows:
        if not r["correct"]:
            kind = "FALSE ACCEPTANCE" if r["expected"] == "remove" else "false rejection"
            print(f"{kind}: {r['id']} ({r['category']}) {r['statuses']}")
    if args.output:
        Path(args.output).write_text(json.dumps({"summary": summary, "rows": rows}, indent=2) + "\n",
                                     encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
