"""Apply the experts' decisions from a returned review spreadsheet to the dataset.

    python backend/evaluation/review/import_review.py --input PATH [--reviewer NAME] [--date YYYY-MM-DD]
        [--dry-run] [--check-sources] [--dataset PATH]

Rows are matched by ID and columns by header name, so an expert may sort rows or add columns. Approve marks a row
sme_validated; Fix applies the Corrected columns (sme_validated) or, without corrections, marks it needs_fix; Reject
marks it sme_rejected. Every decision needs a reviewer name: the row's Reviewer cell, else --reviewer. Nothing is
written when the report has errors or with --dry-run.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import re
import sys
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.evaluation import brim_dataset as ds  # noqa: E402
from backend.evaluation.review import DECISIONS  # noqa: E402
from backend.evaluation.review.xlsx_reader import read_sheet  # noqa: E402

SHEET_NAME = "Review"
# Corrected column -> the row field it replaces.
CORRECTIONS = (("Corrected question", "query"), ("Corrected expected answer", "reference_answer"),
               ("Corrected facts", "required_facts"))
_NUMBERING = re.compile(r"^\s*(?:\d+[.)]|[-*\u2022])\s+")


@dataclass
class ReviewImport:
    approved: List[str] = field(default_factory=list)
    fixed: List[str] = field(default_factory=list)
    needs_fix: List[str] = field(default_factory=list)
    rejected: List[str] = field(default_factory=list)
    unchanged: List[str] = field(default_factory=list)
    unknown_ids: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def _facts(cell: str) -> List[str]:
    """One fact per line; numbering such as '1.', '2)' or a bullet is removed, blank lines are skipped."""
    facts = (_NUMBERING.sub("", line).strip() for line in cell.splitlines())
    return [fact for fact in facts if fact]


def apply_review(rows: List[Dict[str, Any]], sheet: List[List[str]], *, reviewer: Optional[str], reviewed_on: str,
                 spreadsheet_sha256: str) -> Tuple[List[Dict[str, Any]], ReviewImport]:
    """The rows with the sheet's decisions applied (the input is not modified) and a report. A decided row is
    re-validated; one that would become invalid is reported as an error and left unchanged."""
    report = ReviewImport()
    result = list(rows)
    if not sheet:
        report.errors.append("the sheet is empty")
        return result, report
    header = {str(name).strip().casefold(): index for index, name in enumerate(sheet[0]) if str(name).strip()}
    missing = [name for name in ("ID", "Decision") if name.casefold() not in header]
    if missing:
        report.errors += [f"the sheet has no {name!r} column" for name in missing]
        return result, report

    def cell(line: List[str], name: str) -> str:
        index = header.get(name.casefold())
        return str(line[index]).strip() if index is not None and index < len(line) else ""

    position = {row.get("id"): index for index, row in enumerate(rows) if isinstance(row, dict)}
    decided = Counter(cell(line, "ID") for line in sheet[1:] if cell(line, "Decision") and cell(line, "ID"))
    reported_twice = set()
    for number, line in enumerate(sheet[1:], start=2):
        row_id, decision = cell(line, "ID"), cell(line, "Decision")
        if not decision:
            if row_id in position:
                report.unchanged.append(row_id)
            continue
        if not row_id:
            report.errors.append(f"sheet row {number}: a decision without an ID")
            continue
        if row_id not in position:
            report.unknown_ids.append(row_id)
            continue
        if decided[row_id] > 1:
            if row_id not in reported_twice:
                reported_twice.add(row_id)
                report.errors.append(f"{row_id}: decided in more than one row; none of its decisions was applied")
            continue
        choice = next((option for option in DECISIONS if option.casefold() == decision.casefold()), None)
        if choice is None:
            report.errors.append(f"{row_id}: unknown decision {decision!r} (use Approve, Fix or Reject)")
            continue
        name = cell(line, "Reviewer") or (reviewer or "").strip()
        if not name:
            report.errors.append(f"{row_id}: no reviewer name; fill the Reviewer column or pass --reviewer")
            continue
        corrections = {target: cell(line, column) for column, target in CORRECTIONS if cell(line, column)}
        if choice == "Approve" and corrections:
            report.errors.append(f"{row_id}: Approve with corrections filled in; choose Fix to apply them or clear "
                                 f"the Corrected columns")
            continue
        updated = copy.deepcopy(rows[position[row_id]])
        if choice == "Fix":
            for target, value in corrections.items():
                updated[target] = _facts(value) if target == "required_facts" else value
        status = {"Approve": "sme_validated", "Reject": "sme_rejected"}.get(choice) or (
            "sme_validated" if corrections else "needs_fix")
        updated["review"] = {"status": status, "reviewer": name, "reviewed_on": reviewed_on,
                             "notes": cell(line, "Notes"), "spreadsheet_sha256": spreadsheet_sha256}
        problems = ds.validate_rows([updated])
        if problems:
            report.errors += problems
            continue
        result[position[row_id]] = updated
        if choice == "Approve":
            report.approved.append(row_id)
        elif choice == "Reject":
            report.rejected.append(row_id)
        else:
            (report.fixed if corrections else report.needs_fix).append(row_id)
    return result, report


def _valid_date(value: str) -> str:
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            date.fromisoformat(value)
            return value
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("use YYYY-MM-DD")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Apply the experts' decisions from a review spreadsheet.")
    parser.add_argument("--input", required=True, help="the returned .xlsx file")
    parser.add_argument("--reviewer", help="name used for decided rows whose Reviewer cell is empty")
    parser.add_argument("--date", type=_valid_date, default=date.today().isoformat(),
                        help="date of the decisions, YYYY-MM-DD (default: today)")
    parser.add_argument("--dry-run", action="store_true", help="report only; write nothing")
    parser.add_argument("--check-sources", action="store_true",
                        help="also run the source check on the updated rows (reads the configured database, "
                             "read-only)")
    parser.add_argument("--dataset", default=str(ds.DATASET_PATH), help="JSON-lines dataset (default: the v3 file)")
    args = parser.parse_args(argv)

    path = Path(args.input)
    try:
        sheet = read_sheet(path, SHEET_NAME)
    except zipfile.BadZipFile:
        print(f"error: {path.name} is not an .xlsx workbook; save it as an Excel workbook (.xlsx) and import again")
        return 1
    except (KeyError, ValueError) as exc:
        print(f"error: {exc}; the decisions must be on the sheet named {SHEET_NAME!r}")
        return 1
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    rows = ds.load_rows(Path(args.dataset))
    updated, report = apply_review(rows, sheet, reviewer=args.reviewer, reviewed_on=args.date,
                                   spreadsheet_sha256=sha)
    if args.check_sources:
        from sqlalchemy import text

        from backend.app.database import SessionLocal

        db = SessionLocal()
        try:
            db.execute(text("SET TRANSACTION READ ONLY"))
            report.errors += ds.check_sources(updated, ds.staging_page_text(db))
        finally:
            db.rollback()
            db.close()

    print(f"spreadsheet: {path.name} (sha256 {sha})")
    for label, ids in (("approved", report.approved), ("fixed", report.fixed), ("needs_fix", report.needs_fix),
                       ("rejected", report.rejected), ("unknown_ids", report.unknown_ids)):
        print(f"{label}: {len(ids)}" + (f" ({', '.join(ids)})" if ids else ""))
    print(f"unchanged: {len(report.unchanged)}")
    for error in report.errors:
        print(f"error: {error}")
    if report.errors:
        print("nothing written: fix the errors and import again")
        return 1
    if args.dry_run:
        print("dry run: nothing written")
        return 0
    ds.write_rows(updated, Path(args.dataset))
    print(f"wrote {len(updated)} rows to {args.dataset}")
    if not args.check_sources:
        print("next: run python backend/evaluation/brim_dataset.py --check-sources (through the staging launcher)")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")   # a Windows console cannot print every character
    sys.exit(main())
