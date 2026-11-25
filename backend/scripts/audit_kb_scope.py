"""
Audit the ingested knowledge-base documents for SAP BRIM scope. READ-ONLY: it opens a read-only transaction, never
writes to the database and never excludes or deletes a document; it writes one Markdown report.

    python -m backend.scripts.audit_kb_scope [--output KB_SCOPE_AUDIT_REPORT.md] [--sample 300]

Run it from the repository root. The report lists BRIM-relevant, mixed-scope, unrelated and uncertain documents, and
proposes exclusions (unrelated documents only) for a person to review.
"""

import argparse
import sys
from datetime import date
from pathlib import Path

from sqlalchemy import text

from backend.app.database import SessionLocal
from backend.app.services.kb_scope_audit import (
    classify_document, render_report, sample_stride, score_chunks, summarize,
)


def audit(sample_limit: int):
    db = SessionLocal()
    try:
        db.execute(text("SET TRANSACTION READ ONLY"))
        documents = db.execute(text(
            "SELECT id, filename, title, source_tier, page_count FROM documents ORDER BY filename"
        )).fetchall()
        verdicts = []
        for doc_id, filename, title, tier, pages in documents:
            total = db.execute(
                text("SELECT count(*) FROM document_chunks WHERE document_id = :id"), {"id": doc_id}
            ).scalar() or 0
            stride = sample_stride(total, sample_limit)
            rows = db.execute(
                text("SELECT chunk_text FROM document_chunks WHERE document_id = :id AND chunk_index % :stride = 0"),
                {"id": doc_id, "stride": stride},
            ).fetchall()
            stats = score_chunks(row[0] for row in rows)
            verdicts.append(classify_document(
                filename=filename or "", title=title or "", source_tier=tier or "", pages=int(pages or 0),
                chunks_total=int(total), stats=stats,
            ))
        return verdicts
    finally:
        db.rollback()  # nothing was written; end the read-only transaction
        db.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--output", default="KB_SCOPE_AUDIT_REPORT.md", help="Markdown report to write")
    parser.add_argument("--sample", type=int, default=300, help="chunks sampled per document (default 300)")
    args = parser.parse_args(argv)

    verdicts = audit(args.sample)
    report = render_report(verdicts, generated_on=date.today().isoformat(), sample_limit=args.sample)
    Path(args.output).write_text(report, encoding="utf-8")
    counts = summarize(verdicts)
    print(f"Audited {len(verdicts)} documents -> {args.output}")
    for name, count in counts.items():
        print(f"  {name}: {count}")
    print(f"  proposed exclusions: {sum(1 for v in verdicts if v.propose_exclusion)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
