"""Expert review spreadsheet for sap_brim_eval_v3: export, the standard-library .xlsx reader and the import."""
import hashlib
import zipfile

import pytest
import xlsxwriter

from backend.evaluation import brim_dataset as ds
from backend.evaluation.review import DECISIONS, REVIEW_COLUMNS
from backend.evaluation.review import export_review as export_module
from backend.evaluation.review import import_review as import_module
from backend.evaluation.review.export_review import export_review
from backend.evaluation.review.import_review import apply_review
from backend.evaluation.review.xlsx_reader import read_sheet

SHA = "ab" * 32
MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _row(row_id, **changes):
    row = {"id": row_id, "category": "single_document", "kind": "process_flow",
           "query": "How does a payment lot get posted?", "answerable": True,
           "reference_answer": "A payment lot is posted with transaction FP05.",
           "required_facts": ["Payment lots are processed with FP05."], "must_not_claim": ["FP05 reverses documents."],
           "gold_passages": [{"document": "Doc A", "page": 12, "quote": "Process payment lot (FP05)"}],
           "expected_identifiers": [{"code": "FP05", "kind": "transaction", "document": "Doc A", "page": 12}],
           "expected_behaviour": "answer", "source": "new",
           "review": {"status": "draft", "reviewer": None, "reviewed_on": None, "notes": "", "spreadsheet_sha256": None}}
    row.update(changes)
    return row


_CELLS = {"reviewer": "Reviewer", "notes": "Notes", "question": "Corrected question",
          "answer": "Corrected expected answer", "facts": "Corrected facts"}


def _line(row_id, decision="", **cells):
    line = {"ID": row_id, "Decision": decision}
    line.update({_CELLS[name]: value for name, value in cells.items()})
    return line


def _sheet(*lines):
    return [list(REVIEW_COLUMNS)] + [[line.get(column, "") for column in REVIEW_COLUMNS] for line in lines]


def _apply(rows, sheet, reviewer=None):
    return apply_review(rows, sheet, reviewer=reviewer, reviewed_on="2026-12-30", spreadsheet_sha256=SHA)


def _write_xlsx(path, table, sheet_name="Review"):
    workbook = xlsxwriter.Workbook(str(path))
    worksheet = workbook.add_worksheet(sheet_name)
    for r, line in enumerate(table):
        for c, value in enumerate(line):
            worksheet.write_string(r, c, value)
    workbook.close()


# ----------------------------------------------------------------------------- export

def test_export_writes_one_row_per_question_with_the_expert_columns(tmp_path):
    path = tmp_path / "review.xlsx"
    assert export_review([_row("v3-001"), _row("v3-002")], path) == 2
    sheet = read_sheet(path, "Review")
    assert tuple(sheet[0]) == REVIEW_COLUMNS and [r[0] for r in sheet[1:]] == ["v3-001", "v3-002"]
    first = dict(zip(REVIEW_COLUMNS, sheet[1]))
    assert first["Category"] == "Single document: process flow"
    assert first["Question"] == "How does a payment lot get posted?"
    assert first["Expected answer"] == "A payment lot is posted with transaction FP05."
    assert first["Must contain"] == "1. Payment lots are processed with FP05."
    assert first["Must not claim"] == "1. FP05 reverses documents."
    assert first["Supporting passages"] == 'Doc A p.12: "Process payment lot (FP05)"'
    assert first["T-codes"] == "FP05 (transaction) - Doc A p.12"
    expert_columns = ("Decision", "Corrected question", "Corrected expected answer", "Corrected facts", "Notes",
                      "Reviewer")
    assert all(first.get(column, "") == "" for column in expert_columns)


def test_the_notes_column_starts_with_the_rows_review_notes(tmp_path):
    noted = _row("v3-001")
    noted["review"] = {**noted["review"], "notes": "Drafting note: p.124 of the same document names the role MKK."}
    path = tmp_path / "review.xlsx"
    export_review([noted, _row("v3-002")], path)
    sheet = read_sheet(path, "Review")
    notes = REVIEW_COLUMNS.index("Notes")
    assert sheet[1][notes] == "Drafting note: p.124 of the same document names the role MKK."
    assert sheet[2][notes] == ""
    text = "\n".join(" ".join(line) for line in read_sheet(path, "Instructions"))
    assert "drafting note" in text


def test_export_lists_several_facts_and_passages_one_per_line(tmp_path):
    path = tmp_path / "review.xlsx"
    row = _row("v3-001", required_facts=["First.", "Second."],
               gold_passages=[{"document": "Doc A", "page": 12, "quote": "Process payment lot (FP05)"},
                              {"document": "Doc B", "page": 3, "quote": "Clearing control is set per company code."}])
    export_review([row], path)
    first = dict(zip(REVIEW_COLUMNS, read_sheet(path, "Review")[1]))
    assert first["Must contain"] == "1. First.\n2. Second."
    assert first["Supporting passages"].splitlines() == [
        'Doc A p.12: "Process payment lot (FP05)"', 'Doc B p.3: "Clearing control is set per company code."']


def test_the_decision_column_offers_approve_fix_reject(tmp_path):
    path = tmp_path / "review.xlsx"
    export_review([_row("v3-001"), _row("v3-002")], path)
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("xl/worksheets/sheet2.xml").decode("utf-8")
    assert 'type="list"' in xml and '"Approve,Fix,Reject"' in xml
    assert 'sqref="I2:I3"' in xml   # Decision is column I, on every data row
    assert 'ySplit="1"' in xml and 'state="frozen"' in xml   # the header row stays visible


def test_export_has_an_instructions_sheet(tmp_path):
    path = tmp_path / "review.xlsx"
    export_review([_row("v3-001")], path)
    text = "\n".join(" ".join(line) for line in read_sheet(path, "Instructions"))
    for phrase in ("Approve", "Fix", "Reject", "Corrected", "one fact per line", "Reviewer", "ID", ".xlsx"):
        assert phrase in text
    with zipfile.ZipFile(path) as archive:
        workbook = archive.read("xl/workbook.xml").decode("utf-8")
    assert workbook.index('name="Instructions"') < workbook.index('name="Review"')


def test_the_export_cli_selects_rows_by_status(tmp_path, capsys):
    dataset, output = tmp_path / "rows.jsonl", tmp_path / "out" / "review.xlsx"
    signed = {"reviewer": "A. Expert", "reviewed_on": "2026-12-30", "notes": "", "spreadsheet_sha256": SHA}
    ds.write_rows([_row("v3-001"), _row("v3-002", review={"status": "needs_fix", **signed}),
                   _row("v3-003", review={"status": "sme_validated", **signed})], dataset)
    assert export_module.main(["--output", str(output), "--dataset", str(dataset)]) == 0
    assert [r[0] for r in read_sheet(output, "Review")[1:]] == ["v3-001", "v3-002"]
    assert export_module.main(["--output", str(output), "--dataset", str(dataset), "--status", "sme_validated"]) == 0
    assert [r[0] for r in read_sheet(output, "Review")[1:]] == ["v3-003"]
    assert "exported 1 rows" in capsys.readouterr().out


# ----------------------------------------------------------------------------- reader

def test_reader_handles_excel_rich_text_inline_strings_and_blank_cells(tmp_path):
    path = tmp_path / "excel.xlsx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/workbook.xml",
                         f'<workbook xmlns="{MAIN_NS}" xmlns:r="{REL_NS}"><sheets>'
                         f'<sheet name="Instructions" sheetId="1" r:id="rId1"/>'
                         f'<sheet name="Review" sheetId="2" r:id="rId7"/></sheets></workbook>')
        archive.writestr("xl/_rels/workbook.xml.rels",
                         f'<Relationships xmlns="{PKG_NS}">'
                         f'<Relationship Id="rId1" Type="{REL_NS}/worksheet" Target="worksheets/sheet1.xml"/>'
                         f'<Relationship Id="rId7" Type="{REL_NS}/worksheet" Target="/xl/worksheets/sheet9.xml"/>'
                         f'<Relationship Id="rId9" Type="{REL_NS}/sharedStrings" Target="sharedStrings.xml"/>'
                         f'</Relationships>')
        archive.writestr("xl/sharedStrings.xml",
                         f'<sst xmlns="{MAIN_NS}" count="2" uniqueCount="2"><si><t>ID</t></si>'
                         f'<si><r><rPr><b/></rPr><t>Appr</t></r><r><t xml:space="preserve">ove</t></r>'
                         f'<rPh sb="0" eb="1"><t>PHONETIC</t></rPh></si></sst>')
        archive.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{MAIN_NS}"><sheetData/></worksheet>')
        archive.writestr("xl/worksheets/sheet9.xml",
                         f'<worksheet xmlns="{MAIN_NS}"><sheetData>'
                         f'<row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="inlineStr"><is><t>Decision</t></is></c></row>'
                         f'<row r="2"><c r="A2" t="inlineStr"><is><r><t>v3-</t></r><r><t>001</t></r></is></c>'
                         f'<c r="C2" t="s"><v>1</v></c><c r="D2"><v>42</v></c><c r="E2" t="b"><v>1</v></c>'
                         f'<c r="F2" t="str"><v>formula text</v></c></row>'
                         f'<row r="4"><c r="A4" t="inlineStr"><is><t>   </t></is></c><c r="B4" s="3"/></row>'
                         f'<row r="6"><c r="C6" s="2"/></row>'
                         f'</sheetData></worksheet>')
    assert read_sheet(path, "Review") == [
        ["ID", "", "Decision", "", "", ""],
        ["v3-001", "", "Approve", "42", "TRUE", "formula text"],
        ["", "", "", "", "", ""],          # row 3 is absent from the file
        ["   ", "", "", "", "", ""],
    ]                                      # trailing empty rows 5 and 6 are dropped
    assert read_sheet(path, "Instructions") == []
    with pytest.raises(ValueError, match="Nope"):
        read_sheet(path, "Nope")


def test_reader_reads_back_what_xlsxwriter_wrote(tmp_path):
    path = tmp_path / "plain.xlsx"
    table = [["ID", "Decision", "Notes"], ["v3-001", "Approve", "line one\nline two"], ["v3-002", "", "\u2019quoted\u2019"]]
    _write_xlsx(path, table)
    assert read_sheet(path, "Review") == table


# ----------------------------------------------------------------------------- import

def test_import_approve_marks_the_row_sme_validated():
    rows, report = _apply([_row("v3-001")], _sheet(_line("v3-001", "Approve", reviewer="A. Expert")))
    assert rows[0]["review"] == {"status": "sme_validated", "reviewer": "A. Expert", "reviewed_on": "2026-12-30",
                                 "notes": "", "spreadsheet_sha256": SHA}
    assert report.approved == ["v3-001"] and report.errors == []


def test_import_fix_with_corrections_applies_them_and_validates():
    sheet = _sheet(_line("v3-001", "Fix", reviewer="A. Expert", question="How is a payment lot posted in FI-CA?",
                         answer="Corrected answer.", facts="1. First fact.\n2) Second fact.\n\n- Third fact."))
    original = [_row("v3-001")]
    rows, report = _apply(original, sheet)
    assert rows[0]["query"] == "How is a payment lot posted in FI-CA?"
    assert rows[0]["reference_answer"] == "Corrected answer."
    assert rows[0]["required_facts"] == ["First fact.", "Second fact.", "Third fact."]
    assert rows[0]["review"]["status"] == "sme_validated" and report.fixed == ["v3-001"]
    assert original == [_row("v3-001")]   # the input rows are not modified
    rows, report = _apply([_row("v3-001")], _sheet(_line("v3-001", "fix", reviewer="A. Expert", answer="Only this.")))
    assert rows[0]["query"] == "How does a payment lot get posted?" and rows[0]["reference_answer"] == "Only this."
    assert rows[0]["required_facts"] == ["Payment lots are processed with FP05."] and report.fixed == ["v3-001"]


def test_import_fix_without_corrections_marks_needs_fix():
    rows, report = _apply([_row("v3-001")], _sheet(_line("v3-001", "Fix", reviewer="A. Expert", notes="Wrong page.")))
    assert rows[0]["review"]["status"] == "needs_fix" and rows[0]["review"]["notes"] == "Wrong page."
    assert rows[0]["query"] == "How does a payment lot get posted?" and report.needs_fix == ["v3-001"]


def test_import_reject_marks_sme_rejected():
    rows, report = _apply([_row("v3-001")], _sheet(_line("v3-001", "REJECT", reviewer="A. Expert", notes="Ambiguous.")))
    assert rows[0]["review"]["status"] == "sme_rejected" and rows[0]["review"]["notes"] == "Ambiguous."
    assert report.rejected == ["v3-001"]


def test_rows_without_a_decision_are_unchanged():
    original = [_row("v3-001"), _row("v3-002")]
    rows, report = _apply(original, _sheet(_line("v3-001", ""), _line("v3-002", "   ", reviewer="A. Expert")))
    assert rows == original and report.unchanged == ["v3-001", "v3-002"]
    assert (report.approved, report.fixed, report.needs_fix, report.rejected, report.errors) == ([], [], [], [], [])


def test_unknown_ids_and_unknown_decisions_are_reported_not_applied():
    sheet = _sheet(_line("v3-999", "Approve", reviewer="A. Expert"), _line("v3-001", "Maybe", reviewer="A. Expert"))
    rows, report = _apply([_row("v3-001")], sheet)
    assert report.unknown_ids == ["v3-999"]
    assert len(report.errors) == 1 and report.errors[0].startswith("v3-001: ") and "'Maybe'" in report.errors[0]
    assert rows == [_row("v3-001")]


def test_a_decision_without_a_reviewer_name_is_an_error():
    rows, report = _apply([_row("v3-001")], _sheet(_line("v3-001", "Approve", reviewer="  ")))
    assert rows == [_row("v3-001")] and report.approved == []
    assert len(report.errors) == 1 and "reviewer" in report.errors[0].lower()
    rows, report = _apply([_row("v3-001")], _sheet(_line("v3-001", "Approve")), reviewer="B. Lead")
    assert rows[0]["review"]["reviewer"] == "B. Lead"   # --reviewer fills a blank Reviewer cell
    rows, _ = _apply([_row("v3-001")], _sheet(_line("v3-001", "Approve", reviewer="A. Expert")), reviewer="B. Lead")
    assert rows[0]["review"]["reviewer"] == "A. Expert"   # the row's own name wins


def test_import_matches_by_header_and_id_not_position():
    columns = ["Notes", " decision ", "Added by the expert", "id", "REVIEWER"]
    sheet = [columns,
             ["", "Reject", "x", "v3-002", "A. Expert"],
             ["", "", "", "", ""],                                  # a blank row the expert inserted
             ["Looks fine", "Approve", "y", "v3-001", "A. Expert"]]
    rows, report = _apply([_row("v3-001"), _row("v3-002")], sheet)
    assert [r["review"]["status"] for r in rows] == ["sme_validated", "sme_rejected"]
    assert rows[0]["review"]["notes"] == "Looks fine"
    assert (report.approved, report.rejected, report.errors) == (["v3-001"], ["v3-002"], [])


def test_a_sheet_without_the_id_or_decision_column_is_an_error():
    rows, report = _apply([_row("v3-001")], [["Question", "Decision"], ["x", "Approve"]])
    assert rows == [_row("v3-001")] and report.errors == ["the sheet has no 'ID' column"]
    rows, report = _apply([_row("v3-001")], [])
    assert rows == [_row("v3-001")] and report.errors == ["the sheet is empty"]


def test_an_id_decided_twice_is_an_error_and_neither_decision_applies():
    sheet = _sheet(_line("v3-001", "Approve", reviewer="A. Expert"), _line("v3-001", "Reject", reviewer="B. Expert"))
    rows, report = _apply([_row("v3-001")], sheet)
    assert rows == [_row("v3-001")] and report.approved == [] and report.rejected == []
    assert report.errors == ["v3-001: decided in more than one row; none of its decisions was applied"]


def test_approve_with_corrections_filled_in_is_an_error():
    sheet = _sheet(_line("v3-001", "Approve", reviewer="A. Expert", answer="A different answer."))
    rows, report = _apply([_row("v3-001")], sheet)
    assert rows == [_row("v3-001")] and len(report.errors) == 1 and "Fix" in report.errors[0]


def test_a_decision_without_an_id_is_an_error():
    rows, report = _apply([_row("v3-001")], _sheet(_line("", "Approve", reviewer="A. Expert")))
    assert rows == [_row("v3-001")] and report.errors == ["sheet row 2: a decision without an ID"]


def test_an_import_that_would_leave_a_row_invalid_is_reported_and_not_applied():
    broken = _row("v3-001", gold_passages=[{"document": "Doc A", "page": 12, "quote": "too short"}])
    rows, report = _apply([broken], _sheet(_line("v3-001", "Approve", reviewer="A. Expert")))
    assert rows == [broken] and report.approved == []
    assert len(report.errors) == 1 and report.errors[0].startswith("v3-001: ") and "20-400" in report.errors[0]


# ----------------------------------------------------------------------------- import command line

def _import_case(tmp_path, *lines):
    dataset, xlsx = tmp_path / "rows.jsonl", tmp_path / "back.xlsx"
    ds.write_rows([_row("v3-001"), _row("v3-002")], dataset)
    _write_xlsx(xlsx, _sheet(*lines))
    return dataset, xlsx


def test_the_import_cli_dry_run_writes_nothing(tmp_path, capsys):
    dataset, xlsx = _import_case(tmp_path, _line("v3-001", "Approve"), _line("v3-002", ""))
    before = dataset.read_bytes()
    code = import_module.main(["--input", str(xlsx), "--dataset", str(dataset), "--reviewer", "A. Expert",
                               "--date", "2026-12-30", "--dry-run"])
    out = capsys.readouterr().out
    assert code == 0 and dataset.read_bytes() == before
    assert "approved: 1 (v3-001)" in out and "dry run" in out


def test_the_import_cli_writes_the_reviewed_dataset(tmp_path, capsys):
    dataset, xlsx = _import_case(tmp_path, _line("v3-001", "Approve"), _line("v3-002", ""))
    code = import_module.main(["--input", str(xlsx), "--dataset", str(dataset), "--reviewer", "A. Expert",
                               "--date", "2026-12-30"])
    out = capsys.readouterr().out
    rows = ds.load_rows(dataset)
    assert code == 0 and rows[0]["review"]["status"] == "sme_validated" and rows[1]["review"]["status"] == "draft"
    assert rows[0]["review"]["spreadsheet_sha256"] == hashlib.sha256(xlsx.read_bytes()).hexdigest()
    assert ds.validate_rows(rows) == [] and "--check-sources" in out


def test_the_import_cli_writes_nothing_when_the_report_has_errors(tmp_path, capsys):
    dataset, xlsx = _import_case(tmp_path, _line("v3-001", "Approve"), _line("v3-002", "Perhaps"))
    before = dataset.read_bytes()
    code = import_module.main(["--input", str(xlsx), "--dataset", str(dataset), "--reviewer", "A. Expert",
                               "--date", "2026-12-30"])
    out = capsys.readouterr().out
    assert code == 1 and dataset.read_bytes() == before and "'Perhaps'" in out


def test_the_import_cli_rejects_a_file_that_is_not_xlsx_or_lacks_the_review_sheet(tmp_path, capsys):
    dataset, _ = _import_case(tmp_path)
    not_xlsx = tmp_path / "review.xls"
    not_xlsx.write_bytes(b"\xd0\xcf\x11\xe0 old binary workbook")
    assert import_module.main(["--input", str(not_xlsx), "--dataset", str(dataset)]) == 1
    renamed = tmp_path / "renamed.xlsx"
    _write_xlsx(renamed, _sheet(_line("v3-001", "Approve")), sheet_name="My review")
    assert import_module.main(["--input", str(renamed), "--dataset", str(dataset)]) == 1
    out = capsys.readouterr().out
    assert "not an .xlsx" in out and "Review" in out


def test_the_review_constants():
    assert DECISIONS == ("Approve", "Fix", "Reject")
    assert REVIEW_COLUMNS.index("Decision") == 8
