"""Read-only knowledge-base integrity audit for SAP identifiers. Writes nothing to the database or the KB.

  python -m backend.scripts.audit_kb_identifiers [--output report.json]

Reports, for SME review (nothing is changed automatically):
* object-type conflicts: an identifier the verified registry records as a database table, listed in a
  T-code catalogue document or next to "transaction"/"T-code" (and the reverse for registry transactions);
* documents whose filenames match the repository's synthetic manual generators
  (backend/generate_sap_docs.py, backend/generate_brim_master_docs.py), which must not be treated as SAP sources;
* source-tier counts (self_authored documents are excluded from retrieval while INCLUDE_SELF_AUTHORED_DOCS=False).

Quarantine, if an SME agrees, is the existing audited and reversible tier change:
PATCH /api/documents/{id}/tier {"source_tier": "self_authored"}. The original file is never deleted.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_CATALOGUE_NAME = re.compile(r"t-?codes?|transactions?", re.IGNORECASE)
_TX_LABEL = re.compile(r"\b(?:transaction(?:\s+code)?|t-?code|tcode)\b", re.IGNORECASE)
_TABLE_LABEL = re.compile(r"\b(?:database\s+)?tables?\b", re.IGNORECASE)


def generator_filenames() -> set:
    """Filenames the synthetic generators write, read from their source without importing them."""
    names = set()
    for script in ("generate_sap_docs.py", "generate_brim_master_docs.py"):
        path = ROOT / "backend" / script
        if path.exists():
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith(".pdf"):
                    names.add(node.value)
    return names


def _lines_around(text: str, start: int, end: int) -> str:
    left = text.rfind("\n", 0, start)
    left = text.rfind("\n", 0, left) if left > 0 else left  # one line before
    right = text.find("\n", end)
    right = text.find("\n", right + 1) if right >= 0 else -1  # one line after
    return text[max(0, left):(right if right >= 0 else len(text))]


def audit(db) -> dict:
    from sqlalchemy import text
    from backend.app.services.sap_entity_service import SAP_TECHNICAL_ENTITIES

    registry = {e["name"].upper(): e["type"] for e in SAP_TECHNICAL_ENTITIES.values() if e.get("type") in ("tcode", "table")}
    patterns = {name: re.compile(rf"(?<![A-Za-z0-9_/]){re.escape(name)}(?![A-Za-z0-9_])") for name in registry}
    conflicts = defaultdict(lambda: {"registry_type": None, "documents": Counter(), "examples": []})
    rows = db.execute(text(
        "SELECT d.id, d.filename, d.source_tier, dc.page_number, dc.chunk_text "
        "FROM document_chunks dc JOIN documents d ON d.id = dc.document_id")).all()
    for doc_id, filename, tier, page, chunk in rows:
        # A pure T-code catalogue (not a "T-codes and tables" volume): every listed name is presented as a transaction.
        catalogue = bool(_CATALOGUE_NAME.search(filename or "")) and not _TABLE_LABEL.search(
            (filename or "").replace("_", " "))
        for name, rx in patterns.items():
            for m in rx.finditer(chunk or ""):
                around = _lines_around(chunk, m.start(), m.end())
                line_start = chunk.rfind("\n", 0, m.start()) + 1
                line_end = chunk.find("\n", m.end())
                line = chunk[line_start:line_end if line_end >= 0 else len(chunk)]
                if registry[name] == "table":
                    wrong = (catalogue or _TX_LABEL.search(line)) and not _TABLE_LABEL.search(around)
                else:
                    wrong = bool(re.search(rf"\btable\s+{re.escape(name)}\b", around, re.IGNORECASE))
                if wrong:
                    entry = conflicts[name]
                    entry["registry_type"] = registry[name]
                    entry["documents"][f"{filename} p.{page}"] += 1
                    if len(entry["examples"]) < 2:
                        entry["examples"].append(re.sub(r"\s+", " ", around)[:240])
    docs = db.execute(text("SELECT id, filename, source_tier FROM documents")).all()
    generated = generator_filenames()
    return {
        "chunks_scanned": len(rows),
        "documents": len(docs),
        "source_tiers": dict(Counter((t or "self_authored") for _, _, t in docs)),
        "object_type_conflicts": {k: {**v, "documents": dict(v["documents"])} for k, v in sorted(conflicts.items())},
        "synthetic_generator_documents": [{"id": str(i), "filename": f, "source_tier": t}
                                          for i, f, t in docs if f in generated],
        "synthetic_generator_filenames_known": len(generated),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output")
    args = parser.parse_args()
    from sqlalchemy.engine import make_url
    from backend.app.config import settings
    from backend.app.database import SessionLocal

    url = make_url(settings.DATABASE_URL)
    with SessionLocal() as db:
        db.connection().exec_driver_sql("SET TRANSACTION READ ONLY")
        report = {"database": url.database, **audit(db)}
        db.rollback()
    print(json.dumps(report, indent=2))
    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
