"""Transaction-guard behaviour on real retrieved evidence (keeps correct T-code claims, removes wrong ones).

  python -m backend.evaluation.run_transaction_guard_eval --profile bge_m3 --output <file.json>

For every purpose case in datasets/sap_brim_identifier_retrieval_v1.jsonl the production retrieval path
(hybrid -> heuristic rerank, top 8 passages) supplies the evidence. Statements are then checked by
transaction_guard.guard_transaction_claims exactly as reference-mode answers are:

* correct   - the T-code with the purpose verified from public SAP sources, in three answer styles
              (instruction, descriptive sentence, Markdown table row). These should be kept when the evidence
              documents that purpose.
* wrong     - the same evidence with another code's purpose, a database table presented as a transaction,
              an invented code, and a code absent from the evidence. These must be removed.

Read-only. The output separates "kept/removed" from whether the identifier was present in the evidence, so a
removal caused by retrieval (code not retrieved) is not confused with a guard false positive.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATASET = Path(__file__).resolve().parent / "datasets" / "sap_brim_identifier_retrieval_v1.jsonl"

# Purpose phrases verified 2026-12-09 (docs/SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md, T-code verification table).
PURPOSE = {
    "FP08": ("reverse a posted FI-CA document", "Reverse Document"),
    "FPL9": ("display the account balance of a business partner", "Display Account Balance"),
    "FPE3": ("display an FI-CA document", "Display Document"),
    "FP05": ("process a payment lot", "Process Payment Lot"),
    "FPVA": ("create a dunning proposal", "Dunning Proposal"),
    "FPR1": ("create an installment plan", "Create Installment Plan"),
    "FKKBIXBIT_MON": ("display billable items", "Display of Billable Items"),
    "FKKBIX_S": ("bill billable items for one contract account (individual billing)", "Individual Billing"),
    "FKKINV_REV_S": ("reverse an individual invoicing document", "Individual Reversal of Invoicing Documents"),
    "FKKINV_MA": ("start an invoicing mass run", "Invoicing (mass run)"),
    "FARR_RAI_MON": ("monitor revenue accounting items", "Revenue Accounting Item Monitor"),
    "FKKBIXBIT02_TRANS_MA": ("transfer raw data to billable items", "Transfer Raw Data to Billable Items"),
}


def statements(code):
    purpose, title = PURPOSE[code]
    return {
        "instruction": f"Use transaction {code} to {purpose}.",
        "descriptive": f"{code} ({title}) is used to {purpose}.",
        "table_row": f"| Transaction | Description |\n|---|---|\n| {code} | {title} |",
    }


def wrong_statements(code, other):
    return {
        "wrong_purpose": f"Use transaction {code} to {PURPOSE[other][0]}.",
        "table_as_transaction": "Use transaction COMM_PRODUCT to maintain products in SAP Subscription Order Management.",
        "invented_code": f"Use transaction {code}_ZZX to {PURPOSE[code][0]}.",
        "absent_code": "Use transaction FKKQQ_PRT to print the billable item audit log.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", default="bge_m3")
    parser.add_argument("--passages", type=int, default=8)
    parser.add_argument("--output")
    parser.add_argument("--evidence-cache",
                        help="JSON file: reuse the passages it holds (no retrieval, no model load); written when absent, "
                             "so a before/after comparison of guard changes sees identical evidence")
    args = parser.parse_args()

    from backend.app.config import settings
    from backend.app.database import SessionLocal
    from backend.app.services.reranking_service import reranking_service
    from backend.app.services.retrieval_service import retrieval_service
    from backend.app.services import transaction_guard
    from backend.app.services.transaction_guard import guard_transaction_claims

    captured = []
    original_apply = transaction_guard.apply_guard

    def recording_apply(answer, verification, **kwargs):  # records why a claim was removed
        captured.extend(verification.get("critical_failures") or [])
        return original_apply(answer, verification, **kwargs)

    transaction_guard.apply_guard = recording_apply

    settings.RAG_DENSE_EMBEDDING_PROFILE = args.profile
    settings.RETRIEVAL_CACHE_WARMUP = False
    cases = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]
    cases = [c for c in cases if c["category"] == "purpose_to_identifier"]
    codes = list(PURPOSE)
    rows = []
    cache_path = Path(args.evidence_cache) if args.evidence_cache else None
    cached = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path and cache_path.exists() else None
    evidence = {}
    if cached is None:
        # Searches no longer wait for a loading model (they fall back to keyword-only evidence), so load it first:
        # lexical-only passages would not be the production retrieval path this measurement claims to use.
        from backend.app.services.embedding_service import embedding_service
        state = embedding_service.warm_up()
        if state.get("dense", state.get("base")) != "ready":
            print(f"Embedding model not ready ({state}); refusing to measure on keyword-only evidence.")
            return 1
    with SessionLocal() as db:
        for case in cases:
            code = case["expected_identifiers"][0]
            if cached is not None:
                passages = cached["passages"][case["id"]]
            else:
                candidates = retrieval_service.hybrid_search(db, case["query"], top_k=settings.TOP_K)
                passages, _, _ = reranking_service.rerank_kb(case["query"], candidates, top_n=args.passages)
                # Plain JSON values only (scores, text, provenance); numpy scalars become floats.
                passages = [json.loads(json.dumps({k: v for k, v in p.items()
                                                   if isinstance(v, (str, int, float, bool, list, dict, type(None)))
                                                   or hasattr(v, "item")}, default=lambda v: v.item()))
                            for p in passages]
            evidence[case["id"]] = passages
            present = any(re.search(rf"(?<![A-Za-z0-9_]){re.escape(code)}(?![A-Za-z0-9_])", p["chunk_text"])
                          for p in passages)
            other = codes[(codes.index(code) + 5) % len(codes)]
            for kind, group in (("correct", statements(code)), ("wrong", wrong_statements(code, other))):
                for style, sentence in group.items():
                    captured.clear()
                    out = guard_transaction_claims(case["query"], sentence, passages)
                    rows.append({"case": case["id"], "split": case["split"], "code": code, "kind": kind,
                                 "style": style, "code_in_evidence": present, "removed": bool(out["applied"]),
                                 "statuses": sorted({f"{f.get('identifier')}:{f.get('status')}" for f in captured})})

    def rate(selector):
        chosen = [r for r in rows if selector(r)]
        return {"n": len(chosen), "removed": sum(r["removed"] for r in chosen)} if chosen else {"n": 0}

    summary = {
        "correct_with_code_in_evidence": rate(lambda r: r["kind"] == "correct" and r["code_in_evidence"]),
        "correct_without_code_in_evidence": rate(lambda r: r["kind"] == "correct" and not r["code_in_evidence"]),
        **{f"correct_{s}_in_evidence": rate(lambda r, s=s: r["kind"] == "correct" and r["style"] == s
                                            and r["code_in_evidence"])
           for s in ("instruction", "descriptive", "table_row")},
        **{f"wrong_{s}": rate(lambda r, s=s: r["kind"] == "wrong" and r["style"] == s)
           for s in ("wrong_purpose", "table_as_transaction", "invented_code", "absent_code")},
    }
    if cache_path and cached is None:
        cache_path.write_text(json.dumps({"profile": args.profile, "passages": evidence}, indent=1), encoding="utf-8")
    profile = cached["profile"] if cached else args.profile
    report = {"profile": profile, "passages": args.passages, "evidence_cache": bool(cached), "summary": summary,
              "rows": rows}
    print(json.dumps(summary, indent=2))
    false_removals = [r for r in rows if r["kind"] == "correct" and r["code_in_evidence"] and r["removed"]]
    for r in false_removals:
        print("kept-expected but removed:", r["case"], r["code"], r["style"], r["statuses"])
    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
