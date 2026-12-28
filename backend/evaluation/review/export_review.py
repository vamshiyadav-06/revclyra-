"""Write dataset rows to the expert review spreadsheet (.xlsx, made with XlsxWriter).

    python backend/evaluation/review/export_review.py --output PATH [--status draft,needs_fix] [--dataset PATH]

The workbook has an Instructions sheet and a Review sheet with one row per question. Experts choose a Decision for
each row (a drop-down list: Approve, Fix, Reject), write corrections in the Corrected columns, add their name in
Reviewer and return the file; import_review.py applies their decisions to the dataset.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import xlsxwriter  # noqa: E402

from backend.evaluation import brim_dataset as ds  # noqa: E402
from backend.evaluation.review import DECISIONS, REVIEW_COLUMNS  # noqa: E402

CATEGORY_LABELS = {"single_document": "Single document", "transaction_code": "Transaction code",
                   "transaction_code_trap": "Transaction code trap", "multi_document": "Several documents",
                   "unsupported": "Unsupported"}
COLUMN_WIDTHS = {"ID": 9, "Category": 25, "Question": 45, "Expected answer": 55, "Must contain": 35,
                 "Must not claim": 30, "Supporting passages": 70, "T-codes": 30, "Decision": 25,
                 "Corrected question": 35, "Corrected expected answer": 35, "Corrected facts": 35, "Notes": 30,
                 "Reviewer": 25}

INSTRUCTIONS_TITLE = "RevClyra SAP BRIM evaluation questions: expert review"
INSTRUCTIONS = (
    "This file lists the questions we use to measure the quality of RevClyra's answers about SAP BRIM. Each question "
    "comes with the answer we expect, the facts a correct answer must contain, claims it must not make, and the pages "
    "of the documentation that support it.",
    "The Review sheet has one row per question.",
    "For each row, choose a Decision from the list:",
    "Approve: the question, the expected answer and the facts are correct as written.",
    "Fix: something is wrong or missing. Write the correction in the Corrected question, Corrected expected answer or "
    "Corrected facts column (one fact per line) and leave a Corrected column empty when that part is right. If you "
    "cannot write the correction, explain the problem in Notes.",
    "Reject: the question should be removed, for example because it is ambiguous or not something a user would ask.",
    "Leave Decision empty for rows you have not reviewed yet.",
    "Use the Notes column for anything else we should know. Some rows already have a drafting note there: a doubt "
    "the person who drafted the question asks you to check. Keep, change or delete it as you see fit.",
    "Do not change the ID column, and do not rename or delete the sheets.",
    "Write your name in the Reviewer column of every row you decide.",
    "Save the file as an Excel workbook (.xlsx) and return it.",
)


def _numbered(items: List[str]) -> str:
    return "\n".join(f"{number}. {item}" for number, item in enumerate(items, start=1))


def _cells(row: Dict[str, Any]) -> List[str]:
    passages = "\n".join(f'{p["document"]} p.{p["page"]}: "{p["quote"]}"' for p in row["gold_passages"])
    codes = "\n".join(f'{i["code"]} ({i["kind"]}) - {i["document"]} p.{i["page"]}'
                      for i in row["expected_identifiers"])
    category = f'{CATEGORY_LABELS.get(row["category"], row["category"])}: {row["kind"].replace("_", " ")}'
    filled = [row["id"], category, row["query"], row["reference_answer"], _numbered(row["required_facts"]),
              _numbered(row["must_not_claim"]), passages, codes]
    cells = filled + [""] * (len(REVIEW_COLUMNS) - len(filled))   # the expert's columns start empty...
    cells[REVIEW_COLUMNS.index("Notes")] = row["review"].get("notes") or ""   # ...but notes so far carry over
    return cells


def export_review(rows: List[Dict[str, Any]], path: Path) -> int:
    """Write the review workbook for `rows` to `path`; returns the number of question rows written."""
    workbook = xlsxwriter.Workbook(str(path))
    try:
        title = workbook.add_format({"bold": True, "font_size": 14})
        header = workbook.add_format({"bold": True, "text_wrap": True, "valign": "top"})
        wrapped = workbook.add_format({"text_wrap": True, "valign": "top"})

        guide = workbook.add_worksheet("Instructions")
        guide.set_column(0, 0, 110, wrapped)
        guide.write_string(0, 0, INSTRUCTIONS_TITLE, title)
        for number, line in enumerate(INSTRUCTIONS, start=2):
            guide.write_string(number, 0, line, wrapped)

        sheet = workbook.add_worksheet("Review")
        for column, name in enumerate(REVIEW_COLUMNS):
            sheet.set_column(column, column, COLUMN_WIDTHS[name], wrapped)
            sheet.write_string(0, column, name, header)
        sheet.freeze_panes(1, 0)
        for number, row in enumerate(rows, start=1):
            for column, value in enumerate(_cells(row)):
                sheet.write_string(number, column, value, wrapped)
        if rows:
            decision = REVIEW_COLUMNS.index("Decision")
            sheet.data_validation(1, decision, len(rows), decision, {"validate": "list", "source": list(DECISIONS)})
    finally:
        workbook.close()
    return len(rows)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Export dataset rows to the expert review spreadsheet.")
    parser.add_argument("--output", required=True, help="the .xlsx file to write")
    parser.add_argument("--status", default="draft,needs_fix",
                        help="comma-separated review statuses to export (default: draft,needs_fix)")
    parser.add_argument("--dataset", default=str(ds.DATASET_PATH), help="JSON-lines dataset (default: the v3 file)")
    args = parser.parse_args(argv)
    statuses = [status.strip() for status in args.status.split(",") if status.strip()]
    unknown = [status for status in statuses if status not in ds.REVIEW_STATUSES]
    if unknown or not statuses:
        parser.error(f"--status takes one or more of: {', '.join(ds.REVIEW_STATUSES)}")
    rows = ds.load_rows(Path(args.dataset))
    errors = ds.validate_rows(rows)
    if errors:
        for error in errors:
            print(error)
        print(f"the dataset has {len(errors)} errors; nothing exported")
        return 1
    selected = [row for row in rows if row["review"]["status"] in statuses]
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    written = export_review(selected, output)
    print(f"exported {written} rows to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
