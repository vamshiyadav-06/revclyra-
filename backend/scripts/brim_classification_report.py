"""Read-only BRIM classification report over a real document library (spec §7, §10.2; plan Task 7).

Usage (the URL comes from the environment so it never appears in a process listing):

    set BRIM_REPORT_DB_URL=postgresql+psycopg2://...
    python -m backend.scripts.brim_classification_report --out <dir>

Safety: the connection is opened with `default_transaction_read_only=on`, the transaction is additionally set
READ ONLY, and the script only SELECTs from `documents` and `document_chunks`. It never imports
backend.app.database (that would bind the application engine). It writes nothing to the database.

Output: classification-report.md and classification-report.json in --out.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url

from backend.app.corpus.module_tagger import DOCUMENT_MODULE_PRIORS, MODULE_RULES
from backend.app.knowledge.brim_classifier import (
    CATEGORY_IDS,
    CATEGORY_NAMES,
    CLASSIFIER_VERSION,
    MODULE_TO_CATEGORY,
    STRONG_WEIGHT,
    _is_specific,
    classify_chunks,
    normalise_filename,
    prior_module_for,
)
from backend.app.knowledge.brim_coverage_topics import CHECKLIST, TAXONOMY_VERSION, count_topic_hits, topic_status

AUTHORITATIVE_TIERS = {"official_sap", "sap_partner_or_book", "official_sap_domain"}

_CLOUD_INTEGRATION = re.compile(
    r"\bcloud\s+integration\b|\bi-?flows?\b|\bintegration\s+flows?\b|\bcpi\b|\bintegration\s+suite\b"
    r"|\bmessage\s+mapping\b|\b(?:soap|odata|sftp|idoc|http)\s+adapter\b|\btenant\b", re.I)
_CONVERGENT_INVOICING = re.compile(
    r"\bconvergent\s+invoicing\b|\bbillable\s+items?\b|\bconsumption\s+items?\b|\bfkkbix\w*|\bfkkinv\w*"
    r"|\binvoicing\s+(?:process|documents?)\b|\bbilling\s+documents?\b", re.I)
CI_DOCUMENT = re.compile(r"^sap ci[1-4]$")


def read_only_engine(url: str) -> Engine:
    u = make_url(url)
    if u.drivername == "postgresql":
        u = u.set(drivername="postgresql+psycopg2")
    u = u.update_query_dict({"options": "-c default_transaction_read_only=on"})
    return create_engine(u, pool_pre_ping=True, hide_parameters=True)


def ci_content_verdict(texts: Sequence[str]) -> Dict[str, object]:
    """Which product a CIx document is about, from its own text (owner condition §10.2)."""
    cpi = sum(len(_CLOUD_INTEGRATION.findall(t or "")) for t in texts)
    inv = sum(len(_CONVERGENT_INVOICING.findall(t or "")) for t in texts)
    if cpi == 0 and inv == 0:
        verdict = "no_signal"
    elif cpi >= 2 * max(inv, 1):
        verdict = "cloud_integration"
    elif inv >= 2 * max(cpi, 1):
        verdict = "convergent_invoicing"
    else:
        verdict = "mixed"
    return {"verdict": verdict, "cloud_integration_terms": cpi, "convergent_invoicing_terms": inv}


def strong_evidence(texts: Iterable[str], limit: int = 12) -> List[Tuple[str, str]]:
    """(module, matched text) pairs that the classifier counts as strong, most frequent first."""
    counter: Counter = Counter()
    for t in texts:
        for module, rules in MODULE_RULES.items():
            for pattern, weight in rules:
                if weight < STRONG_WEIGHT:
                    continue
                for m in pattern.finditer(t or ""):
                    if _is_specific(m.group(0)):
                        counter[(module, m.group(0).lower())] += 1
    return [k for k, _ in counter.most_common(limit)]


def _excerpt(texts: Sequence[str], n: int = 2, width: int = 240) -> List[str]:
    out = []
    for t in texts:
        clean = " ".join((t or "").split())
        if len(clean) >= 80:
            out.append(clean[:width] + ("…" if len(clean) > width else ""))
        if len(out) >= n:
            break
    return out


def collect(engine: Engine) -> List[Dict[str, object]]:
    docs: List[Dict[str, object]] = []
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        rows = conn.execute(text(
            "SELECT id, filename, title, status, source_tier, file_hash, page_count, file_size_bytes, created_at "
            "FROM documents ORDER BY created_at, id")).mappings().all()
        chunks: Dict[str, List[str]] = defaultdict(list)
        result = conn.execution_options(stream_results=True, yield_per=1000).execute(text(
            "SELECT document_id, chunk_text FROM document_chunks ORDER BY document_id, chunk_index"))
        for doc_id, chunk_text in result:
            chunks[doc_id].append(chunk_text or "")
        conn.rollback()
    for r in rows:
        d = dict(r)
        d["texts"] = chunks.get(r["id"], []) if r["status"] == "completed" else []
        d["chunk_count"] = len(chunks.get(r["id"], []))
        docs.append(d)
    return docs


def analyse(docs: List[Dict[str, object]]) -> Dict[str, object]:
    from backend.app.services.knowledge_classification_service import duplicate_rank

    # Same rule as the service: a copy whose evidence can count first, then tier, then upload date.
    classified = {d["id"]: classify_chunks(d["texts"], d["filename"]) for d in docs}
    countable = {d["id"]: bool(d["texts"]) and classified[d["id"]].category != "unclassified" for d in docs}
    originals: Dict[str, str] = {}
    for d in sorted(docs, key=lambda d: (not countable[d["id"]], duplicate_rank(d["source_tier"]),
                                         d["created_at"] or datetime.min, d["id"])):
        originals.setdefault(d["file_hash"], d["id"])
    results, evidence = [], defaultdict(lambda: {"matched": 0, "authoritative": 0})
    for d in docs:
        texts = d["texts"]
        r = classified[d["id"]]
        duplicate_of = None if originals[d["file_hash"]] == d["id"] else originals[d["file_hash"]]
        item = {
            "id": d["id"], "filename": d["filename"], "status": d["status"], "tier": d["source_tier"],
            "chunks": d["chunk_count"], "pages": d["page_count"] or 0, "size_bytes": d["file_size_bytes"] or 0,
            "category": r.category, "reason": r.reason, "confidence": r.confidence,
            "shares": {k: v for k, v in r.module_shares.items() if v}, "secondary": r.secondary_modules,
            "prior": prior_module_for(d["filename"]), "duplicate_of": duplicate_of,
        }
        if CI_DOCUMENT.match(normalise_filename(d["filename"])):
            item["ci_inspection"] = {**ci_content_verdict(texts), "strong_evidence": strong_evidence(texts),
                                     "excerpts": _excerpt(texts)}
        if r.category != "unclassified" and duplicate_of is None and texts:
            authoritative = d["source_tier"] in AUTHORITATIVE_TIERS
            for topic_id, n in count_topic_hits(texts).items():
                evidence[topic_id]["matched"] += n
                evidence[topic_id]["authoritative"] += n if authoritative else 0
        results.append(item)

    coverage = {}
    for cid, topics in CHECKLIST.items():
        rows = []
        for t in topics:
            e = evidence.get(t.id, {"matched": 0, "authoritative": 0})
            rows.append({"id": t.id, "label": t.label, "matched": e["matched"], "authoritative": e["authoritative"],
                         "status": topic_status(e["matched"], e["authoritative"], t.min_chunks)})
        counts = Counter(r["status"] for r in rows)
        coverage[cid] = {"percent": round(100 * counts["matching"] / len(rows)), "counts": dict(counts), "topics": rows}
    return {"documents": results, "coverage": coverage}


def checks(report: Dict[str, object]) -> List[Dict[str, str]]:
    docs = report["documents"]
    out = []
    for d in docs:
        insp = d.get("ci_inspection")
        if not insp:
            continue
        expected = {"cloud_integration": "unclassified", "convergent_invoicing": "ci"}.get(insp["verdict"])
        ok = expected is None or d["category"] == expected
        out.append({"check": f"{d['filename']}: content says {insp['verdict']} "
                             f"(CPI terms {insp['cloud_integration_terms']}, CI terms {insp['convergent_invoicing_terms']})"
                             f" → expected {expected or 'owner review'}, got {d['category']}",
                    "result": "PASS" if ok else "FAIL"})
    for d in docs:
        if d["prior"] and d["chunks"]:
            prior_cat = MODULE_TO_CATEGORY[d["prior"]]
            supported = d["shares"].get(d["prior"], 0) > 0
            if d["category"] == prior_cat:
                result = "PASS"
            elif not supported:
                result = "REVIEW (content does not support the prior)"
            else:
                result = "REVIEW (content mixed)"
            out.append({"check": f"{d['filename']}: known {d['prior']} document → {d['category']}", "result": result})
    chunked = [d for d in docs if d["chunks"]]
    if chunked:
        biggest, n = Counter(d["category"] for d in chunked).most_common(1)[0]
        share = n / len(chunked)
        out.append({"check": f"largest folder share among chunked documents: {biggest} {share:.0%} (limit 60%)",
                    "result": "PASS" if share <= 0.6 else "FAIL"})
    return out


def render(report: Dict[str, object], results: List[Dict[str, str]]) -> str:
    docs = report["documents"]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "# BRIM classification report (read-only, real library)", "",
        f"Generated {now} · classifier v{CLASSIFIER_VERSION} · taxonomy v{TAXONOMY_VERSION} · "
        f"{len(docs)} documents, {sum(1 for d in docs if d['chunks'])} with chunks.",
        "Read-only: connection opened with `default_transaction_read_only=on`; only SELECTs on `documents` and "
        "`document_chunks`; nothing written.", "",
        "Coverage below is **Preliminary Topic Coverage**: keyword evidence, not verified knowledge.", "",
        "## Checks", "", "| Result | Check |", "|---|---|",
    ]
    lines += [f"| {c['result']} | {c['check']} |" for c in results]
    lines += ["", "## Distribution across the eight folders", "", "| Folder | Documents | With chunks | Chunks | Pages |",
              "|---|---:|---:|---:|---:|"]
    for cid in CATEGORY_IDS:
        members = [d for d in docs if d["category"] == cid]
        lines.append(f"| {CATEGORY_NAMES[cid]} | {len(members)} | {sum(1 for d in members if d['chunks'])} | "
                     f"{sum(d['chunks'] for d in members)} | {sum(d['pages'] for d in members)} |")
    lines += ["", "## SAP CI1–CI4: individual content inspection", ""]
    for d in docs:
        insp = d.get("ci_inspection")
        if not insp:
            continue
        lines += [f"### {d['filename']}", "",
                  f"- Status {d['status']}, {d['chunks']} chunks, tier `{d['tier']}`.",
                  f"- Content verdict: **{insp['verdict']}** (Cloud Integration terms {insp['cloud_integration_terms']}, "
                  f"Convergent Invoicing terms {insp['convergent_invoicing_terms']}).",
                  f"- Classified: **{d['category']}** ({d['reason']}, confidence {d['confidence']}).",
                  f"- Strong BRIM evidence the classifier counted: "
                  f"{', '.join(f'{m}: “{t}”' for m, t in insp['strong_evidence']) or 'none'}."]
        lines += [f"- Excerpt: “{e}”" for e in insp["excerpts"]]
        lines.append("")
    lines += ["## Preliminary Topic Coverage", "",
              "| Folder | Matching evidence | Requires verification | Limited evidence | No matching evidence | % matching |",
              "|---|---:|---:|---:|---:|---:|"]
    for cid, cov in report["coverage"].items():
        c = cov["counts"]
        lines.append(f"| {CATEGORY_NAMES[cid]} | {c.get('matching', 0)} | {c.get('requires_verification', 0)} | "
                     f"{c.get('limited', 0)} | {c.get('none', 0)} | {cov['percent']}% |")
    lines += ["", "### Topics with no matching evidence", ""]
    for cid, cov in report["coverage"].items():
        missing = [t["label"] for t in cov["topics"] if t["status"] == "none"]
        if missing:
            lines.append(f"- **{CATEGORY_NAMES[cid]}:** {', '.join(missing)}")
    lines += ["", "## Every document", "", "| Document | Status | Tier | Chunks | Folder | Confidence | Module shares | Prior | Duplicate |",
              "|---|---|---|---:|---|---:|---|---|---|"]
    for d in sorted(docs, key=lambda d: (CATEGORY_IDS.index(d["category"]), d["filename"].lower())):
        shares = ", ".join(f"{k} {v:.0%}" for k, v in sorted(d["shares"].items(), key=lambda kv: -kv[1]))
        lines.append(f"| {d['filename']} | {d['status']} | {d['tier']} | {d['chunks']} | {d['category']} | "
                     f"{d['confidence']:.2f} | {shares or '—'} | {d['prior'] or '—'} | {'yes' if d['duplicate_of'] else ''} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    url = os.environ.get("BRIM_REPORT_DB_URL")
    if not url:
        raise SystemExit("Set BRIM_REPORT_DB_URL.")
    engine = read_only_engine(url)
    report = analyse(collect(engine))
    results = checks(report)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "classification-report.md").write_text(render(report, results), encoding="utf-8")
    slim = {**report, "documents": [{k: v for k, v in d.items()} for d in report["documents"]], "checks": results}
    (args.out / "classification-report.json").write_text(json.dumps(slim, indent=2, default=str), encoding="utf-8")
    print(f"documents={len(report['documents'])} checks={Counter(c['result'].split()[0] for c in results)}")


if __name__ == "__main__":
    main()
