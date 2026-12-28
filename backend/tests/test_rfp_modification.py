import json
import re

from backend.app.services import rfp_modification_service as modification


def test_detects_existing_rfp_modification_only_with_docx_or_pdf():
    assert modification.is_rfp_modification_request(
        "Modify this RFP by adding FI-CA",
        [{"file_type": "docx", "text": "# Existing RFP"}],
    )
    assert not modification.is_rfp_modification_request(
        "Modify this RFP",
        [{"file_type": "txt", "text": "Existing RFP"}],
    )
    assert not modification.is_rfp_modification_request(
        "Generate a new RFP",
        [{"file_type": "docx", "text": "Existing RFP"}],
    )


def test_apply_multiple_modifications_preserves_unrelated_content():
    original = """# SAP BRIM RFP

## Scope
Use SAP CC and CI.

## Commercial
Annual budget: 500,000.
"""
    plan = modification.RfpModificationPlan(operations=[
        {"action": "replace", "section_hint": "Scope",
         "old_text": "Use SAP CC and CI.", "new_text": "Use SAP CC, CI and FI-CA."},
        {"action": "replace", "section_hint": "Commercial",
         "old_text": "Annual budget: 500,000.", "new_text": "Annual budget: 600,000."},
    ])

    updated = modification.apply_modifications(original, plan)

    assert "Use SAP CC, CI and FI-CA." in updated
    assert "Annual budget: 600,000." in updated
    assert "Use SAP CC and CI." not in updated
    assert "# SAP BRIM RFP" in updated
    assert "## Scope" in updated
    assert "## Commercial" in updated
    assert "500,000" not in updated


def test_insert_and_delete_operations(monkeypatch):
    original = "## Testing\nExisting test strategy.\n\n## Support\nExisting support model."
    plan = modification.RfpModificationPlan(operations=[
        {"action": "insert_after", "old_text": "Existing test strategy.",
         "new_text": "Add regression testing."},
        {"action": "delete", "old_text": "Existing support model."},
    ])
    updated = modification.apply_modifications(original, plan)
    # Added after a whole paragraph, the new text is its own paragraph (a single line break would merge the two
    # into one paragraph in Markdown, the original "collapsed document" defect).
    assert "Existing test strategy.\n\nAdd regression testing." in updated
    assert "Existing support model." not in updated


def test_plan_rejects_operation_that_does_not_match_source(monkeypatch):
    from backend.app.services import llm_service as llm_module

    monkeypatch.setattr(llm_module.llm_service, "generate_completion",
                        lambda *_args, **_kwargs: json.dumps({"operations": [
                            {"action": "replace", "old_text": "Use SOM.",
                             "new_text": "Use SOM and FI-CA."}
                        ]}))
    original = "## Scope\nUse FI-CA."
    try:
        modification.plan_modifications(original, "replace subscription billing")
    except ValueError as exc:
        assert "did not match" in str(exc)
    else:
        raise AssertionError("unmatched modification was accepted")


def test_modify_existing_rfp_exports_only_supported_format(monkeypatch):
    calls = {}

    monkeypatch.setattr(modification, "plan_modifications", lambda original, request, feedback="", findings=None:
        modification.RfpModificationPlan(operations=[
            {"action": "replace", "old_text": "Use FI-CA.",
             "new_text": "Use FI-CA and SOM."},
        ])
    )

    def fake_create(owner_id, markdown, formats, request_title="", **kwargs):
        calls.update(owner_id=owner_id, markdown=markdown, formats=formats, request_title=request_title)
        from types import SimpleNamespace
        return "download", [SimpleNamespace(id="file-1", filename="modified.docx", fmt="docx", size=100)]

    monkeypatch.setattr(modification.document_generator, "create_documents", fake_create)
    monkeypatch.setattr(modification, "review_rfp", lambda document, request: [])

    result = modification.modify_existing_rfp(
        "owner-1",
        "Add SOM to the attached RFP",
        [{"file_type": "docx", "text": "## Scope\nUse FI-CA."}],
    )

    assert calls["owner_id"] == "owner-1"
    assert calls["formats"] == ["docx"]
    assert "Use FI-CA and SOM." in calls["markdown"]
    assert "Use FI-CA." not in calls["markdown"]
    assert result["files"][0]["filename"] == "modified.docx"


def test_empty_attachment_is_rejected():
    try:
        modification.modify_existing_rfp(
            "owner-1",
            "Add FI-CA",
            [{"file_type": "pdf", "text": ""}],
        )
    except ValueError as exc:
        assert "existing DOCX or PDF" in str(exc)
    else:
        raise AssertionError("empty attachment was accepted")


# ---- structure-preserving modification --------------------------------------------------------------------------

import io

import docx
import pymupdf as fitz
import pytest

from backend.app.config import settings
from backend.app.services import document_generator
from backend.app.services.document_extractor import extract_document
from backend.tests.test_document_structure import WORD_MARKDOWN, word_rfp


def _plan(*operations):
    return modification.RfpModificationPlan(operations=list(operations))


def test_each_edit_changes_one_place_and_repeated_text_is_resolved_by_its_section():
    original = "## Scope\nBudget: 500.\n\n## Commercial\nBudget: 500.\n\n## Support\nBudget: 500."
    updated = modification.apply_modifications(original, _plan(
        {"action": "replace", "section_hint": "Commercial", "old_text": "Budget: 500.", "new_text": "Budget: 650."}))
    assert updated == "## Scope\nBudget: 500.\n\n## Commercial\nBudget: 650.\n\n## Support\nBudget: 500."


def test_ambiguous_edit_without_a_section_is_refused_instead_of_changing_every_copy():
    original = "## Scope\nBudget: 500.\n\n## Commercial\nBudget: 500."
    with pytest.raises(modification.RfpModificationError, match="occurs 2 times"):
        modification.apply_modifications(original, _plan(
            {"action": "replace", "old_text": "Budget: 500.", "new_text": "Budget: 650."}))


def test_table_rows_and_list_items_are_added_and_removed_inside_their_table_and_list():
    updated = modification.apply_modifications(WORD_MARKDOWN, _plan(
        {"action": "insert_after", "old_text": "| REQ-2 | Invoice monthly | Medium |",
         "new_text": "| REQ-4 | Support prepaid top-ups | High |"},
        {"action": "insert_after", "old_text": "- SAP Convergent Invoicing", "new_text": "- SAP SOM"},
        {"action": "delete", "old_text": "| REQ-3 | Support \\| pipes | Low |"},
        {"action": "delete", "old_text": "2. Run demos"},
    ))
    blocks = document_generator.parse_markdown(updated)
    tables = [b for b in blocks if b.kind == "table"]
    assert len(tables) == 1
    assert [document_generator._plain(row[0]) for row in tables[0].rows] == ["ID", "REQ-1", "REQ-2", "REQ-4"]
    bullets = [document_generator._plain(b.runs) for b in blocks if b.kind == "item" and not b.ordered]
    assert bullets == ["SAP Convergent Charging", "SAP Convergent Invoicing", "SAP SOM", "FI-CA"]
    steps = [document_generator._plain(b.runs) for b in blocks if b.kind == "item" and b.ordered]
    assert steps == ["Shortlist vendors", "Award the contract"]


def test_deleting_a_line_that_ends_in_a_line_break_leaves_no_stray_backslash():
    updated = modification.apply_modifications(WORD_MARKDOWN, _plan(
        {"action": "delete", "old_text": "Payment terms: 30 days."}))
    assert "Annual budget: 500,000 EUR.\n\n1\\. This line" in updated
    assert "EUR.\\" not in updated


def test_a_plan_that_cannot_be_applied_is_corrected_once(monkeypatch):
    from backend.app.services import llm_service as llm_module

    replies = iter([
        json.dumps({"operations": [{"action": "replace", "old_text": "Budget: 500.", "new_text": "Budget: 650."}]}),
        json.dumps({"operations": [{"action": "replace", "section_hint": "Commercial", "old_text": "Budget: 500.",
                                    "new_text": "Budget: 650."}]}),
    ])
    prompts = []

    def complete(prompt, **_kwargs):
        if prompt.startswith("Review part"):
            return json.dumps({"findings": []})
        prompts.append(prompt)
        return next(replies)

    monkeypatch.setattr(llm_module.llm_service, "generate_completion", complete)
    monkeypatch.setattr(modification.document_generator, "create_documents", lambda owner, markdown, formats, *a, **k: (
        "links", [type("F", (), dict(id="f", filename="x.docx", fmt="docx", size=1))()]))
    result = modification.modify_existing_rfp("owner", "Raise the commercial budget to 650", [
        {"file_type": "docx", "text": "## Scope\nBudget: 500.\n\n## Commercial\nBudget: 500."}])
    assert len(prompts) == 2 and "could not be applied" in prompts[1] and "occurs 2 times" in prompts[1]
    assert result["answer"].startswith("## Scope\nBudget: 500.\n\n## Commercial\nBudget: 650.")


def test_text_extracted_before_structure_was_kept_is_rebuilt_without_collapsing(monkeypatch):
    captured = {}
    monkeypatch.setattr(modification, "plan_modifications", lambda original, request, feedback="", findings=None: _plan(
        {"action": "replace", "old_text": "Budget: 500,000 EUR.", "new_text": "Budget: 650,000 EUR."}))

    def create(owner, markdown, formats, *args, **kwargs):
        captured["markdown"] = markdown
        return "links", [type("F", (), dict(id="f", filename="x.pdf", fmt="pdf", size=1))()]

    monkeypatch.setattr(modification.document_generator, "create_documents", create)
    monkeypatch.setattr(modification, "review_rfp", lambda document, request: [])
    legacy = "--- Page 1 ---\nScope\nThe vendor must:\n• Rate usage\n\n[Table 1]\nID | Priority\nREQ-1 | High\n\n" \
             "--- Page 2 ---\nBudget: 500,000 EUR."
    modification.modify_existing_rfp("owner", "Change the budget to 650,000 EUR", [{"file_type": "pdf", "text": legacy}])
    assert captured["markdown"] == ("Scope\\\nThe vendor must:\n\n- Rate usage\n\n| ID | Priority |\n| --- | --- |\n"
                                    "| REQ-1 | High |\n\nBudget: 650,000 EUR.")


EDIT_REQUEST = ("Raise the annual budget to 650,000 EUR, add SAP Subscription Order Management and requirement "
                "REQ-4 for prepaid top-ups, and remove the Run demos step.")


def _rebuilt_files(monkeypatch, attachment, plan_json, request=EDIT_REQUEST):
    """Run the real pipeline (plan parsing, edits, DOCX/PDF rendering); only the model reply and storage are fake."""
    from backend.app.services import llm_service as llm_module
    monkeypatch.setattr(llm_module.llm_service, "generate_completion", lambda *_a, **_k: json.dumps(plan_json))
    stored = {}

    def store(owner_id, data, filename, fmt):
        stored[fmt] = data
        return document_generator.GeneratedFile(id=fmt, filename=filename, label=filename, fmt=fmt, size=len(data))

    monkeypatch.setattr(document_generator, "store_file", store)
    result = modification.modify_existing_rfp("owner", request, [attachment])
    return result, stored


EDITS = {"operations": [
    {"action": "replace", "section_hint": "Commercial", "old_text": "Annual budget: 500,000 EUR.",
     "new_text": "Annual budget: 650,000 EUR."},
    {"action": "insert_after", "section_hint": "Modules in scope", "old_text": "- SAP Convergent Invoicing",
     "new_text": "- SAP Subscription Order Management"},
    {"action": "insert_after", "section_hint": "Requirements", "old_text": "| REQ-2 | Invoice monthly | Medium |",
     "new_text": "| REQ-4 | Support prepaid top-ups | High |"},
    {"action": "delete", "section_hint": "Scope", "old_text": "2. Run demos"},
]}
EXPECTED = (WORD_MARKDOWN
            .replace("500,000 EUR.", "650,000 EUR.")
            .replace("- SAP Convergent Invoicing", "- SAP Convergent Invoicing\n- SAP Subscription Order Management")
            .replace("| REQ-2 | Invoice monthly | Medium |",
                     "| REQ-2 | Invoice monthly | Medium |\n| REQ-4 | Support prepaid top-ups | High |")
            .replace("2. Run demos\n", ""))


def _docx_outline(data: bytes):
    from docx.table import Table
    outline = []
    for item in docx.Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(item, Table):
            outline.append(("table", [[cell.text for cell in row.cells] for row in item.rows]))
        elif item.text.strip():
            outline.append((item.style.name, item.text.replace("\xa0", " ")))
    return outline


def test_modified_word_rfp_keeps_its_structure_in_the_rebuilt_docx(monkeypatch):
    monkeypatch.setattr(settings, "PARSER_PROCESS_ISOLATION", False)
    text = extract_document("rfp.docx", word_rfp(), structured=True)["text"]

    result, files = _rebuilt_files(monkeypatch, {"name": "rfp.docx", "file_type": "docx", "text": text}, EDITS)

    assert result["answer"].startswith(EXPECTED)  # only the requested changes; everything else as it was
    assert [f["format"] for f in result["files"]] == ["docx"]
    assert _docx_outline(files["docx"]) == [
        ("Subtitle", "RevClyra"),
        ("Heading 1", "SAP BRIM Implementation RFP"),
        ("Heading 2", "Introduction"),
        ("Normal", "Acme Telecom invites vendors to respond. Responses are due on 30 June 2026."),
        ("Heading 2", "Scope"),
        ("Heading 3", "Modules in scope"),
        ("Normal", "• SAP Convergent Charging"),
        ("Normal", "• SAP Convergent Invoicing"),
        ("Normal", "• SAP Subscription Order Management"),
        ("Normal", "• FI-CA"),
        ("Heading 3", "Requirements"),
        ("table", [["ID", "Requirement", "Priority"], ["REQ-1", "Rate 5 million events per hour", "High"],
                   ["REQ-2", "Invoice monthly", "Medium"], ["REQ-4", "Support prepaid top-ups", "High"],
                   ["REQ-3", "Support | pipes", "Low"]]),
        ("Normal", "Evaluation steps:"),
        ("Normal", "1. Shortlist vendors"),
        ("Normal", "2. Award the contract"),
        ("Heading 2", "Commercial"),
        ("Normal", "Annual budget: 650,000 EUR.\nPayment terms: 30 days."),
        ("Normal", "1. This line only looks like a list."),
    ]


def test_modified_pdf_rfp_keeps_its_structure_in_the_rebuilt_pdf(monkeypatch):
    monkeypatch.setattr(settings, "PARSER_PROCESS_ISOLATION", False)
    source_pdf = document_generator.render_pdf(WORD_MARKDOWN, "RFP")
    text = extract_document("rfp.pdf", source_pdf, structured=True)["text"]

    result, files = _rebuilt_files(monkeypatch, {"name": "rfp.pdf", "file_type": "pdf", "text": text}, EDITS)

    assert [f["format"] for f in result["files"]] == ["pdf"]
    rebuilt = fitz.open("pdf", files["pdf"])
    assert "<br>" not in rebuilt[0].get_text()
    # Read back with the same structured reader: headings, lists, the table and line breaks are all still there.
    reread = extract_document("rebuilt.pdf", files["pdf"], structured=True)["text"]
    # The renderer numbers the list afresh after "2. Run demos" was removed; a PDF cannot keep the "1\\." escape.
    assert reread == EXPECTED.replace("3. Award", "2. Award").replace("1\\. This line", "1. This line")


# ---- a generated RFP, uploaded and modified, is exported exactly like normal generation ------------------------

def _visible_docx(data: bytes):
    """Every paragraph and table as Word renders it: paragraph properties, then the runs merged where adjacent runs
    share their formatting (how the text is split into runs is not visible)."""
    import zipfile
    from lxml import etree
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    body = etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml")).find("w:body", ns)
    out = []
    for paragraph in body.iter("{%s}p" % ns["w"]):
        props = paragraph.find("w:pPr", ns)
        runs = []
        for run in paragraph.iter("{%s}r" % ns["w"]):
            format_ = etree.tostring(run.find("w:rPr", ns)) if run.find("w:rPr", ns) is not None else b""
            text = "".join(t.text or "" for t in run.iter("{%s}t" % ns["w"]))
            if runs and runs[-1][0] == format_.replace(b"<w:rPr/>", b"") and not run.findall("w:br", ns):
                runs[-1][1] += text
            else:
                runs.append([format_.replace(b"<w:rPr/>", b""), text])
        out.append((etree.tostring(props) if props is not None else b"", [tuple(r) for r in runs if r[1]]))
    return out


def test_generated_rfp_modified_after_upload_exports_exactly_like_normal_generation(monkeypatch):
    """Normal generation and modification share one exporter (create_documents(..., rfp=True)); the only difference is
    the content. A generated RFP uploaded and changed comes back identical except for the requested change."""
    from backend.tests.test_rfp_generation import _render_rich, _rich_snapshot
    monkeypatch.setattr(settings, "PARSER_PROCESS_ISOLATION", False)
    markdown = document_generator._clean_markdown(_render_rich(_rich_snapshot())[0])
    title = document_generator.title_of(markdown)
    generated_docx = document_generator.render_docx(markdown, title, rfp=True)  # what normal generation exports
    old = next(line for line in markdown.splitlines() if line.startswith("Body of ") and markdown.count(line) == 1)
    new = old.replace("Body of", "Revised body of")
    changed = markdown.replace(old, new)

    text = extract_document("generated.docx", generated_docx, structured=True)["text"]
    _result, files = _rebuilt_files(monkeypatch, {"name": "g.docx", "file_type": "docx", "text": text},
                                    {"operations": [{"action": "replace", "old_text": old, "new_text": new}]})

    assert _visible_docx(files["docx"]) == _visible_docx(document_generator.render_docx(changed, title, rfp=True))

    generated_pdf = document_generator.render_pdf(markdown, title)
    text = extract_document("generated.pdf", generated_pdf, structured=True)["text"]
    _result, files = _rebuilt_files(monkeypatch, {"name": "g.pdf", "file_type": "pdf", "text": text},
                                    {"operations": [{"action": "replace", "old_text": old, "new_text": new}]})
    expected, actual = fitz.open("pdf", document_generator.render_pdf(changed, title)), fitz.open("pdf", files["pdf"])

    def words(document):
        return [[(round(w[0], 1), round(w[1], 1), round(w[2], 1), round(w[3], 1), w[4]) for w in page.get_text("words")]
                for page in document]
    assert words(actual) == words(expected)  # every word on the same page at the same place


# ---- review-then-edit (Workflow 3: upload an RFP and get a corrected one back) ------------------------------------

from backend.app.services.rfp_modification_service import RfpModificationError, RfpReviewFinding

USER_REQUEST = ("I have uploaded an existing RFP. Please correct the incomplete requirements, improve the technical "
                "sections, add missing acceptance criteria and return the modified RFP.")


def incomplete_rfp() -> bytes:
    """A customer's own incomplete RFP (not from RevClyra, not SAP): a placeholder requirement, a duplicated
    requirement under a new ID, an unfinished sentence, an empty section and two different deadlines."""
    document = docx.Document()
    document.add_heading("Patient Scheduling Platform RFP", 1)
    document.add_heading("1. Background", 2)
    document.add_paragraph("Northwind Health operates 12 clinics and wants to replace its paper-based appointment "
                           "process.")
    document.add_heading("2. Functional Requirements", 2)
    table = document.add_table(rows=1, cols=3)
    for cell, text in zip(table.rows[0].cells, ["ID", "Requirement", "Priority"]):
        cell.text = text
    for row in (["FR-1", "Patients book appointments online", "High"],
                ["FR-2", "Clinic staff manage appointment calendars", "High"],
                ["FR-3", "TBD", "Medium"],
                ["FR-4", "Patients book appointments online", "High"]):
        for cell, text in zip(table.add_row().cells, row):
            cell.text = text
    document.add_heading("3. Technical Requirements", 2)
    document.add_paragraph("The platform must integrate with the existing patient record system and")
    document.add_paragraph("All data must be stored in the European Union.")
    document.add_heading("4. Acceptance Criteria", 2)
    document.add_heading("5. Commercial", 2)
    document.add_paragraph("Responses are due on 30 June 2027.")
    document.add_paragraph("Vendors must state one-time and recurring fees separately.")
    document.add_paragraph("Responses are due on 15 July 2027.")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _between(text, start, end):
    return text[text.index(start) + len(start):text.index(end)]


def _fake_reviewer_and_editor(prompts):
    """The model's two jobs, faked: review findings for each part, then a plan that cites them by id."""
    def complete(prompt, **_kwargs):
        prompts.append(prompt)
        if prompt.startswith("Review part"):
            return json.dumps({"findings": [
                {"category": "incomplete", "section": "2. Functional Requirements", "quote": "| FR-3 | TBD | Medium |",
                 "issue": "FR-3 has no requirement text.", "suggestion": "Describe it or mark it open."},
                {"category": "missing", "section": "4. Acceptance Criteria", "quote": "",
                 "issue": "No acceptance criteria are defined for FR-1 and FR-2.", "suggestion": "Add one per requirement."},
                {"category": "contradiction", "section": "5. Commercial", "quote": "Responses are due on 15 July 2027.",
                 "issue": "Two different response deadlines.", "suggestion": "Keep one; the customer must confirm."},
                {"category": "error", "section": "3. Technical Requirements", "quote": "The vendor shall host in Azure.",
                 "issue": "Quoted text that the document does not contain.", "suggestion": ""},
            ]})
        listed = json.loads(_between(prompt, "Review findings:\n", "\n\nExisting document:"))
        ids = {(f["category"], f["section"].split(". ", 1)[-1]): f["id"] for f in listed}
        dangling = next(f["id"] for f in listed if f["quote"].startswith("The platform must integrate"))
        return json.dumps({"operations": [
            {"action": "replace", "section_hint": "Functional Requirements", "old_text": "| FR-3 | TBD | Medium |",
             "new_text": "| FR-3 | Open item: Northwind Health to confirm what FR-3 requires | Medium |",
             "reason": "FR-3 was a placeholder; marked as an open item.",
             "finding_ids": [ids[("incomplete", "Functional Requirements")]]},
            {"action": "delete", "section_hint": "Functional Requirements",
             "old_text": "| FR-4 | Patients book appointments online | High |",
             "reason": "FR-4 repeated FR-1.", "finding_ids": [ids[("duplicate", "Functional Requirements")]]},
            {"action": "replace", "section_hint": "Technical Requirements",
             "old_text": "The platform must integrate with the existing patient record system and",
             "new_text": "The platform must integrate with the existing patient record system. **Open item:** "
                         "Northwind Health to confirm the patient record system and the integration method.",
             "reason": "Completed the unfinished integration requirement.", "finding_ids": [dangling]},
            {"action": "insert_after", "section_hint": "Acceptance Criteria", "old_text": "## 4. Acceptance Criteria",
             "new_text": "- FR-1: a patient can book an available appointment online and receives a confirmation.\n"
                         "- FR-2: clinic staff can create, move and cancel appointments in a clinic calendar.",
             "reason": "Added acceptance criteria for the defined requirements.",
             "finding_ids": [ids[("missing", "Acceptance Criteria")], ids[("incomplete", "Acceptance Criteria")]]},
            {"action": "replace", "section_hint": "Commercial", "old_text": "Responses are due on 15 July 2027.",
             "new_text": "**Open item:** Northwind Health to confirm the response deadline (the RFP states both "
                         "30 June 2027 and 15 July 2027).",
             "reason": "Resolved the contradictory deadline as an open item.",
             "finding_ids": [ids[("contradiction", "Commercial")]]},
        ]})
    return complete


def _modified_upload(monkeypatch, name, data, request=USER_REQUEST):
    from backend.app.services import llm_service as llm_module
    monkeypatch.setattr(settings, "PARSER_PROCESS_ISOLATION", False)
    prompts = []
    monkeypatch.setattr(llm_module.llm_service, "generate_completion", _fake_reviewer_and_editor(prompts))
    stored = {}

    def store(owner_id, content, filename, fmt):
        stored[fmt] = content
        return document_generator.GeneratedFile(id=fmt, filename=filename, label=filename, fmt=fmt, size=len(content))

    monkeypatch.setattr(document_generator, "store_file", store)
    text = extract_document(name, data, structured=True)["text"]
    result = modification.modify_existing_rfp("owner", request, [{"name": name, "file_type": name[-4:].strip("."),
                                                                   "text": text}])
    return text, result, stored, prompts


def test_rule_checks_find_duplicates_reused_ids_empty_sections_placeholders_and_unfinished_sentences():
    document = ("# RFP\n\n## Scope\n\nThe vendor must migrate all open customer accounts.\n\n"
                "| ID | Requirement |\n| --- | --- |\n| R-1 | Export invoices every night |\n"
                "| R-2 | Export invoices every night |\n| R-1 | Import payments hourly |\n\n"
                "## Security\n\n## Testing\n\nTest scope: [insert scope here]\n\n"
                "The vendor must provide load testing for the billing interfaces including\n\n"
                "## Migration\n\nThe vendor must migrate all open customer accounts.")
    found = {(f.category, f.section, f.quote) for f in modification.deterministic_findings(document)}
    assert found == {
        ("duplicate", "Scope", "| R-2 | Export invoices every night |"),
        ("contradiction", "Scope", "| R-1 | Import payments hourly |"),
        ("incomplete", "Security", "## Security"),
        ("incomplete", "Testing", "Test scope: [insert scope here]"),
        ("incomplete", "Testing", "The vendor must provide load testing for the billing interfaces including"),
        ("duplicate", "Migration", "The vendor must migrate all open customer accounts."),
    }


def test_the_review_reads_every_part_of_a_long_rfp(monkeypatch):
    from backend.app.services import llm_service as llm_module
    sections = [f"## Section {n}\n\n" + "\n\n".join(f"Requirement {n}.{i}: the vendor must deliver item {n}.{i}."
                                                    for i in range(900)) for n in range(1, 5)]
    document = "# Long RFP\n\n" + "\n\n".join(sections)
    windows = modification.review_windows(document)
    assert len(windows) > 1 and "".join(windows) == document  # nothing skipped, nothing repeated
    assert all(len(window) <= modification.REVIEW_WINDOW_CHARS for window in windows)

    prompts = []
    monkeypatch.setattr(llm_module.llm_service, "generate_completion",
                        lambda prompt, **_k: prompts.append(prompt) or json.dumps({"findings": []}))
    modification.review_rfp(document, "Correct the attached RFP")
    assert len(prompts) == len(windows)
    assert all(window in prompt for window, prompt in zip(windows, prompts))
    assert all("## Section 4" in prompt for prompt in prompts)  # each part is reviewed against the whole outline


def test_an_unreadable_review_reply_is_retried_once_then_fails_the_change(monkeypatch):
    from backend.app.services import llm_service as llm_module
    replies = iter(["not json", json.dumps({"findings": [{"category": "incomplete", "quote": "Use FI-CA.",
                                                          "issue": "Too short."}]})])
    monkeypatch.setattr(llm_module.llm_service, "generate_completion", lambda *_a, **_k: next(replies))
    assert [f.issue for f in modification.review_rfp("## Scope\nUse FI-CA.", "Improve the RFP")] == ["Too short."]

    monkeypatch.setattr(llm_module.llm_service, "generate_completion", lambda *_a, **_k: "not json")
    with pytest.raises(ValueError):
        modification.review_rfp("## Scope\nUse FI-CA.", "Improve the RFP")


ORIGINAL = ("## Scope\n\nThe vendor must support 2 million subscribers.\n\n| ID | Requirement |\n| --- | --- |\n"
            "| REQ-1 | Bill monthly |\n| REQ-2 | Bill monthly |\n\n## Support\n\nThe vendor must provide support.")


@pytest.mark.parametrize("operations, request_text, findings, message", [
    ([{"action": "replace", "old_text": "Bill monthly |\n| REQ-2", "new_text": "Bill monthly |\n| REQ-2"}],
     "Improve the RFP", [], "does not change the document"),
    ([{"action": "replace", "old_text": "The vendor must provide support.",
       "new_text": "The vendor must provide support 24x7 with a 4-hour response time."}],
     "Improve the support section", [], "adds numbers that are not in the document or the request: 24, 4"),
    ([{"action": "delete", "old_text": "| REQ-1 | Bill monthly |"}],
     "Fix the RFP", [], "removes requirement IDs that must be kept: REQ-1"),
    ([{"action": "delete", "old_text": "The vendor must provide support."}],
     "Improve the RFP", [], "not a duplicate or contradiction and was not asked to be removed"),
], ids=["no change", "invented values", "lost requirement", "unrequested deletion"])
def test_a_plan_that_breaks_a_modification_rule_is_refused(operations, request_text, findings, message):
    with pytest.raises(RfpModificationError, match=re.escape(message)):
        modification.checked_update(ORIGINAL, request_text, _plan(*operations), findings)


def test_allowed_changes_keep_requirements_and_mark_unknown_values_as_open_items():
    duplicate = RfpReviewFinding(id="F1", category="duplicate", quote="| REQ-2 | Bill monthly |", issue="Repeats REQ-1")
    updated = modification.checked_update(ORIGINAL, "Correct the RFP", _plan(
        {"action": "delete", "old_text": "| REQ-2 | Bill monthly |", "finding_ids": ["F1"]},
        {"action": "replace", "old_text": "The vendor must provide support.",
         "new_text": "The vendor must provide support for 2 million subscribers. **Open item:** the customer must "
                     "confirm support hours and response times."},
        {"action": "insert_after", "old_text": "| REQ-1 | Bill monthly |", "new_text": "| REQ-3 | Bill quarterly |"},
    ), [duplicate])
    assert "| REQ-1 | Bill monthly |\n| REQ-3 | Bill quarterly |\n\n## Support" in updated  # new ID REQ-3 allowed
    assert "REQ-2" not in updated and "**Open item:**" in updated
    # A removal the user asked for needs no finding.
    assert "Support" not in modification.checked_update(
        ORIGINAL, "Remove the support section", _plan({"action": "delete", "old_text": "## Support"},
                                                      {"action": "delete", "old_text": "The vendor must provide support."}))


def test_a_plan_with_invented_values_is_replanned_with_the_reason(monkeypatch):
    from backend.app.services import llm_service as llm_module
    replies = iter([
        json.dumps({"findings": []}),
        json.dumps({"operations": [{"action": "replace", "old_text": "The vendor must provide support.",
                                    "new_text": "The vendor must provide support with 99.9% availability."}]}),
        json.dumps({"operations": [{"action": "replace", "old_text": "The vendor must provide support.",
                                    "new_text": "The vendor must provide support. **Open item:** the customer must "
                                                "confirm the availability target."}]}),
    ])
    prompts = []
    monkeypatch.setattr(llm_module.llm_service, "generate_completion",
                        lambda prompt, **_k: prompts.append(prompt) or next(replies))
    monkeypatch.setattr(modification.document_generator, "create_documents", lambda owner, markdown, formats, *a, **k: (
        "links", [type("F", (), dict(id="f", filename="x.docx", fmt="docx", size=1))()]))
    result = modification.modify_existing_rfp("owner", "Improve the support section of the attached RFP",
                                              [{"file_type": "docx", "text": ORIGINAL}])
    assert "adds numbers that are not in the document or the request: 99.9" in prompts[2]
    assert "99.9" not in result["answer"] and "the customer must confirm the availability target" in result["answer"]


def test_an_incomplete_word_rfp_is_reviewed_and_corrected_in_place(monkeypatch):
    original, result, stored, prompts = _modified_upload(monkeypatch, "rfp.docx", incomplete_rfp())
    updated = result["answer"].split("\n\n---\n\n")[0]

    # The whole uploaded RFP was reviewed, and the plan was made from the findings.
    assert prompts[0].startswith("Review part 1 of 1") and original in prompts[0]
    assert '"issue": "FR-3 has no requirement text."' in prompts[1]
    assert "The vendor shall host in Azure." not in json.dumps(result["findings"])  # a made-up quote is dropped
    assert {f["category"] for f in result["findings"]} == {"incomplete", "missing", "duplicate", "contradiction"}

    # Meaningful changes: the placeholder, the duplicate, the unfinished sentence, the empty section, the conflict.
    assert "| FR-3 | TBD |" not in updated and "FR-4" not in updated
    assert "patient record system and\n" not in updated + "\n"
    assert "## 4. Acceptance Criteria\n\n- FR-1: a patient can book" in updated
    assert "15 July 2027." not in updated.replace("and 15 July 2027).", "")
    assert updated.count("Open item:") == 3

    # Everything valid is still there, unchanged and in the same order.
    for line in ("# Patient Scheduling Platform RFP", "## 1. Background",
                 "Northwind Health operates 12 clinics and wants to replace its paper-based appointment process.",
                 "| FR-1 | Patients book appointments online | High |",
                 "| FR-2 | Clinic staff manage appointment calendars | High |",
                 "All data must be stored in the European Union.", "Responses are due on 30 June 2027.",
                 "Vendors must state one-time and recurring fees separately."):
        assert line in original and line in updated
    headings = [line for line in original.splitlines() if line.startswith("#")]
    assert [line for line in updated.splitlines() if line.startswith("#")] == headings

    # The returned Word file is the corrected RFP, with its headings, table and list.
    outline = _docx_outline(stored["docx"])
    assert [text for style, text in outline if style.startswith("Heading")] == [h.lstrip("# ") for h in headings]
    table = next(rows for kind, rows in outline if kind == "table")
    assert [row[0] for row in table] == ["ID", "FR-1", "FR-2", "FR-3"]
    assert ("Normal", "• FR-1: a patient can book an available appointment online and receives a confirmation.") \
        in outline

    # The chat answer says what was found and what changed.
    report = result["answer"].split("\n\n---\n\n")[1]
    assert report.startswith("**Review of the uploaded RFP:** 6 findings (3 incomplete, 1 missing, 1 duplicate, "
                             "1 contradiction).")
    assert "**Changes made to the document (5):**" in report
    assert "- Removed in Functional Requirements: FR-4 repeated FR-1." in report
    assert "**Open items added:** 3." in report
    assert "Findings not changed" not in report  # every finding was addressed


def test_an_incomplete_pdf_rfp_is_corrected_and_returned_as_pdf(monkeypatch):
    source = document_generator.render_pdf(
        extract_document("rfp.docx", incomplete_rfp(), structured=True)["text"], "RFP")
    original, result, stored, _prompts = _modified_upload(monkeypatch, "rfp.pdf", source)
    assert [f["format"] for f in result["files"]] == ["pdf"]
    reread = extract_document("modified.pdf", stored["pdf"], structured=True)["text"]
    for kept in ("Patients book appointments online", "All data must be stored in the European Union.",
                 "Responses are due on 30 June 2027.", "## 4. Acceptance Criteria"):
        assert kept in reread
    assert "FR-4" not in reread and "Open item:" in reread and "TBD" not in reread


def _fake_export(calls):
    def create(owner_id, markdown, formats, *_args, **_kwargs):
        from types import SimpleNamespace
        calls.update(markdown=markdown, formats=formats)
        return "download", [SimpleNamespace(id="file-1", filename=f"modified.{formats[0]}", fmt=formats[0], size=1)]
    return create


def test_a_long_rfp_is_planned_part_by_part_so_an_edit_in_its_last_part_is_made(monkeypatch):
    from backend.app.services import llm_service as llm_module
    filler = "\n\n".join(f"## Section {n}\n\n" + "\n".join(f"- The vendor must describe capability {n}.{i}."
                                                          for i in range(60)) for n in range(1, 70))
    original = filler + "\n\n## Support\n\nThe vendor must provide support."
    assert len(original) > modification.PLAN_DOCUMENT_CHARS
    prompts = []

    def plan(prompt, **_kwargs):
        prompts.append(prompt)
        if "The vendor must provide support." in prompt.split("Document", 1)[-1]:
            return json.dumps({"operations": [{"action": "replace", "old_text": "The vendor must provide support.",
                                               "new_text": "The vendor must provide support during business hours.",
                                               "section_hint": "Support"}]})
        return json.dumps({"operations": []})

    monkeypatch.setattr(llm_module.llm_service, "generate_completion", plan)
    result = modification.plan_modifications(original, "Clarify the support section")
    assert len(prompts) == len(modification.review_windows(original, modification.PLAN_DOCUMENT_CHARS)) > 1
    updated = modification.apply_modifications(original, result)
    assert updated == original.replace("provide support.", "provide support during business hours.")


def test_a_plan_refused_twice_still_returns_a_revised_rfp_with_the_valid_changes(monkeypatch):
    from backend.app.services import llm_service as llm_module
    mixed = {"operations": [
        {"action": "replace", "old_text": "The vendor must provide support.",
         "new_text": "The vendor must provide support. **Recommendation:** ask vendors to state their support model.",
         "reason": "Support was vague"},
        {"action": "replace", "old_text": "The vendor must support 2 million subscribers.",
         "new_text": "The vendor must support 5 million subscribers.", "reason": "Raise the volume"},
    ]}
    monkeypatch.setattr(llm_module.llm_service, "generate_completion", lambda *_a, **_k: json.dumps(mixed))
    monkeypatch.setattr(modification, "review_rfp", lambda document, request: [])
    calls = {}
    monkeypatch.setattr(modification.document_generator, "create_documents", _fake_export(calls))
    result = modification.modify_existing_rfp("owner", "Improve the support section",
                                              [{"file_type": "pdf", "text": ORIGINAL}])
    assert "**Recommendation:** ask vendors to state their support model." in calls["markdown"]
    assert "2 million subscribers" in calls["markdown"] and "5 million" not in calls["markdown"]
    assert calls["formats"] == ["pdf"] and result["files"]
    assert "**Changes not applied (1):**" in result["answer"]
    assert "Raise the volume: The plan adds numbers that are not in the document or the request: 5" in result["answer"]
    assert "**Recommendations added:** 1." in result["answer"]


def test_a_plan_with_no_valid_change_returns_the_original_rfp_instead_of_failing(monkeypatch):
    monkeypatch.setattr(modification, "review_rfp", lambda document, request: [])

    def refuse(original, request, feedback="", findings=None):
        raise RfpModificationError("The plan does not change the document. Make the requested changes.")

    monkeypatch.setattr(modification, "plan_modifications", refuse)
    calls = {}
    monkeypatch.setattr(modification.document_generator, "create_documents", _fake_export(calls))
    result = modification.modify_existing_rfp("owner", "Improve the RFP", [{"file_type": "docx", "text": ORIGINAL}])
    assert calls["markdown"] == modification.document_structure.attachment_markdown(ORIGINAL)
    assert "Not every requested change could be applied automatically." in result["answer"]


def test_when_the_model_review_fails_the_rule_based_checks_still_find_and_fix_duplicates(monkeypatch):
    def unavailable(document, request):
        raise ValueError("review reply unreadable")

    observed = {}

    def plan(original, request, feedback="", findings=None):
        observed["findings"] = findings
        duplicate = next(f for f in findings if f.category == "duplicate")
        return modification.RfpModificationPlan(operations=[{
            "action": "delete", "old_text": "| REQ-2 | Issue one invoice per contract account every month |",
            "finding_ids": [duplicate.id],
            "section_hint": "Scope", "reason": "REQ-2 repeats REQ-1"}])

    monkeypatch.setattr(modification, "review_rfp", unavailable)
    monkeypatch.setattr(modification, "plan_modifications", plan)
    calls = {}
    monkeypatch.setattr(modification.document_generator, "create_documents", _fake_export(calls))
    original = ORIGINAL.replace("Bill monthly", "Issue one invoice per contract account every month")
    result = modification.modify_existing_rfp("owner", "Clean up the RFP", [{"file_type": "docx", "text": original}])
    assert [f.id for f in observed["findings"]][0] == "F1"
    assert "| REQ-2 | Issue one invoice" not in calls["markdown"] and "| REQ-1 | Issue one invoice" in calls["markdown"]
    assert "only the rule-based checks" in result["answer"]


def test_the_change_report_shows_every_change_with_before_and_after_and_labels_added_content():
    plan = _plan(
        {"action": "replace", "old_text": "The vendor must provide support.", "section_hint": "Support",
         "new_text": "The vendor must provide support. **Assumption:** support covers production only. "
                     "**Open item:** confirm the support hours.", "reason": "Support was vague"},
        {"action": "insert_after", "old_text": "| REQ-1 | Bill monthly |", "new_text": "| REQ-3 | Bill quarterly |",
         "section_hint": "Scope", "reason": "Requested"})
    report = modification.change_report([], plan)
    assert "- Changed in Support: Support was vague" in report
    assert "  - Before \u201cThe vendor must provide support.\u201d; now \u201cThe vendor must provide support." in report
    assert "  - After \u201c| REQ-1 | Bill monthly |\u201d; added \u201c| REQ-3 | Bill quarterly |\u201d" in report
    assert "**Assumptions added:** 1." in report and "**Open items added:** 1." in report
    assert "**Questions for you before the RFP is issued:**\n- confirm the support hours." in report


GENERATED = ("## Scope\n\nThe vendor must provide support.\n\n## Customer Requirements Baseline\n\n"
             "### Source document: brd.docx\n\n- **SR-001** The system must rate time-of-use tariffs.\n"
             "- **SR-002** Invoices must be issued monthly.\n\n## Vendor Response\n\nAnswer every requirement.")


@pytest.mark.parametrize("operation, request_text, allowed", [
    ({"action": "replace", "old_text": "Invoices must be issued monthly.", "new_text": "Invoices are issued monthly."},
     "Improve the wording of the RFP", False),
    ({"action": "delete", "old_text": "- **SR-002** Invoices must be issued monthly."}, "Clean up the RFP", False),
    ({"action": "replace", "old_text": "**SR-002** Invoices must be issued monthly.",
      "new_text": "**SR-002** Invoices must be issued monthly and on demand."}, "Add on-demand invoicing to SR-002", True),
    ({"action": "replace", "old_text": "Invoices must be issued monthly.", "new_text": "Invoices must be issued weekly."},
     "Change the customer requirements: invoices weekly", True),
    ({"action": "insert_after", "old_text": "- **SR-002** Invoices must be issued monthly.",
      "new_text": "  **Open item:** confirm the invoice delivery channel."}, "Improve the wording of the RFP", True),
    ({"action": "replace", "old_text": "The vendor must provide support.",
      "new_text": "The vendor must provide support for every in-scope system."}, "Improve the wording of the RFP", True),
], ids=["reworded", "deleted", "requested by id", "baseline named", "open item added", "outside the baseline"])
def test_the_customers_own_wording_in_the_baseline_is_kept_unless_the_change_is_requested(operation, request_text, allowed):
    plan = _plan({**operation, "section_hint": "Customer Requirements Baseline"
                  if "SR-" in operation["old_text"] or "Invoices" in operation["old_text"] else "Scope"})
    if allowed:
        assert modification.checked_update(GENERATED, request_text, plan) != GENERATED
    else:
        with pytest.raises(RfpModificationError, match="customer's own wording"):
            modification.checked_update(GENERATED, request_text, plan)


def test_a_repeated_baseline_requirement_found_by_the_review_can_be_removed():
    document = GENERATED.replace("- **SR-002** Invoices must be issued monthly.",
                                 "- **SR-002** Invoices must be issued monthly.\n- **SR-003** Invoices must be issued monthly.")
    finding = RfpReviewFinding(id="F1", category="duplicate", quote="- **SR-003** Invoices must be issued monthly.",
                               issue="Repeats SR-002")
    updated = modification.checked_update(document, "Clean up the RFP", _plan(
        {"action": "delete", "old_text": "- **SR-003** Invoices must be issued monthly.", "finding_ids": ["F1"]}), [finding])
    assert "SR-003" not in updated and "SR-002" in updated


# ---- synchronization of changed requirement values (Scenario 3) ---------------------------------------------------

GENERATED_RFP = """# Telecommunications SAP BRIM Request for Proposal

## Executive Summary

This request invites proposals for the approved SAP BRIM scope. The customer operates in Telecommunications. The selected BRIM components are SOM, CC, and CI.

## Project Scope and Objectives

- **Availability target:** 99.9% availability
- **Existing SAP landscape:** SAP ECC 6.0

**Vendor response requested:** Describe how 99.9% availability is achieved and monitored.

## Performance and Availability

### Requirements and open items for Performance and Availability

- **REQ-AVAILABILITY-TARGET – Availability target (customer-approved):** 99.9% availability *Source: questionnaire response.*
- **REQ-DAILY-USAGE-EVENTS – Daily usage-event volume (customer-approved):** 2 million events per day *Source: questionnaire response.*
- **REQ-PEAK-EVENT-THROUGHPUT – Peak event-processing throughput (clarification required):** 50000 events per second *Source: uploaded document, \u201cpeak of 50000 events per second\u201d.* *Clarification needed: The stated peak is 2,160x the daily average.* *Sizing check: daily events 2000000; peak-to-average ratio 2160.00.*
- **REQ-INVOICE-ACCURACY – Invoice accuracy (customer-approved):** 99.9% invoice accuracy *Source: questionnaire response.*

### Assumptions and unresolved items

- **Open item – Peak event-processing throughput:** Confirm the unit of the stated peak.

## Requirement traceability matrix

| Requirement ID | Requirement and RFP section | Business objectives | Deliverables and vendor response | Acceptance criteria |
|---|---|---|---|---|
| REQ-AVAILABILITY-TARGET | 99.9% availability (section: Performance and Availability) | Not mapped | Deliverables: Not mapped. | Not mapped |
| REQ-DAILY-USAGE-EVENTS | 2 million events per day (section: Performance and Availability) | Not mapped | Deliverables: Not mapped. | Not mapped |
| REQ-INVOICE-ACCURACY | 99.9% invoice accuracy (section: Performance and Availability) | Not mapped | Deliverables: Not mapped. | Not mapped |
| SR-001 | Availability must be 99.9% per month. (section: Customer Requirements Baseline) | Not mapped | Deliverables: Not mapped. | Not mapped |

## Customer Requirements Baseline

### Performance

- **SR-001** Availability must be 99.9% per month.
- **SR-002** The platform must process 2 million events per day.

## Recommendations and Open Questions

### Open questions

- **Open question – REQ-PEAK-EVENT-THROUGHPUT Peak event-processing throughput:** The stated peak is 2,160x the daily average.
- **Open question – Procurement timetable:** Set the RFP issue date.
"""


def _line(document, prefix):
    return next(line for line in document.split("\n") if line.startswith(prefix))


def _value_plan(*changes):
    return modification.RfpModificationPlan(operations=[
        modification.RfpModificationOperation(action="replace", old_text=_line(GENERATED_RFP, prefix),
                                              new_text=_line(GENERATED_RFP, prefix).replace(old, new))
        for prefix, old, new in changes])


def test_a_changed_value_is_updated_everywhere_it_is_stated_and_nowhere_else():
    plan = _value_plan(("- **REQ-AVAILABILITY-TARGET", "99.9% availability", "99.95% availability"),
                       ("- **REQ-DAILY-USAGE-EVENTS", "2 million events", "5 million events"))
    updated = modification.checked_update(GENERATED_RFP, "Set availability to 99.95% and 5 million events per day", plan)
    synced, report = modification.synchronize_values(GENERATED_RFP, updated, plan)
    # Every copy of the changed values: scope summary, traceability rows and the Customer Requirements Baseline.
    assert "- **Availability target:** 99.95% availability" in synced
    assert "| REQ-AVAILABILITY-TARGET | 99.95% availability (section:" in synced
    assert "- **SR-001** Availability must be 99.95% per month." in synced
    assert "| SR-001 | Availability must be 99.95% per month." in synced
    assert "- **SR-002** The platform must process 5 million events per day." in synced
    assert "| REQ-DAILY-USAGE-EVENTS | 5 million events per day" in synced
    assert "2 million" not in synced and report["remaining"] == []
    # Vendor guidance that repeats the value is updated too: no old value remains.
    assert "**Vendor response requested:** Describe how 99.95% availability is achieved and monitored." in synced
    # The same figure for another requirement is left alone, even when filed under the "Availability" section.
    assert "99.9% invoice accuracy *Source" in synced
    assert "| REQ-INVOICE-ACCURACY | 99.9% invoice accuracy (section: Performance and Availability) |" in synced
    # Structure, IDs and tables are unchanged.
    assert [line for line in synced.split("\n") if line.startswith("#")] == \
        [line for line in GENERATED_RFP.split("\n") if line.startswith("#")]
    assert set(re.findall(r"\b(?:REQ|SR)-[A-Z0-9-]+", synced)) == set(re.findall(r"\b(?:REQ|SR)-[A-Z0-9-]+", GENERATED_RFP))
    assert sum(line.startswith("|") for line in synced.split("\n")) == sum(line.startswith("|") for line in GENERATED_RFP.split("\n"))
    assert report["refreshed"] == ["REQ-AVAILABILITY-TARGET", "REQ-DAILY-USAGE-EVENTS"]


def test_an_updated_requirement_line_is_refreshed_and_its_open_questions_are_resolved():
    plan = _value_plan(("- **REQ-PEAK-EVENT-THROUGHPUT", "50000 events per second", "500 events per second"))
    updated = modification.checked_update(GENERATED_RFP, "Set the peak to 500 events per second", plan)
    synced, report = modification.synchronize_values(GENERATED_RFP, updated, plan)
    peak = _line(synced, "- **REQ-PEAK-EVENT-THROUGHPUT")
    assert peak == ("- **REQ-PEAK-EVENT-THROUGHPUT – Peak event-processing throughput (customer-approved):** "
                    "500 events per second *Source: updated at the customer's request.*")
    # The sizing check of the related daily volume described the old peak; the open question and item are resolved.
    assert "Sizing check" not in synced and "50000" not in synced
    assert "Open question – REQ-PEAK-EVENT-THROUGHPUT" not in synced and "Open item – Peak" not in synced
    assert "Open question – Procurement timetable" in synced
    assert report["refreshed"] == ["REQ-PEAK-EVENT-THROUGHPUT"]


def test_a_plan_without_value_changes_leaves_the_document_as_the_plan_made_it():
    plan = modification.RfpModificationPlan(operations=[modification.RfpModificationOperation(
        action="insert_after", old_text="- **Existing SAP landscape:** SAP ECC 6.0",
        new_text="- **Recommendation:** Confirm the target release.")])
    updated = modification.apply_modifications(GENERATED_RFP, plan)
    assert modification.synchronize_values(GENERATED_RFP, updated, plan) == (
        updated, {"updated_copies": 0, "refreshed": [], "remaining": []})


def test_an_inserted_list_item_is_its_own_line_even_after_part_of_a_line():
    document = "## Objectives\n\n- Reduce revenue leakage\n- Improve billing accuracy\n\nClosing paragraph."
    plan = modification.RfpModificationPlan(operations=[modification.RfpModificationOperation(
        action="insert_after", old_text="Reduce revenue", new_text="- Enable scalable growth")])
    assert modification.apply_modifications(document, plan) == (
        "## Objectives\n\n- Reduce revenue leakage\n- Enable scalable growth\n- Improve billing accuracy\n\nClosing paragraph.")
    # Text that continues a sentence is still added in the sentence.
    plan.operations[0].new_text = "and churn"
    assert "- Reduce revenue and churn leakage" in modification.apply_modifications(document, plan)


def test_scenario_3_modified_rfp_exports_no_old_value_anywhere(monkeypatch):
    title = "Telecommunications SAP BRIM Request for Proposal"
    text = extract_document("generated.docx", document_generator.render_docx(GENERATED_RFP, title, rfp=True),
                            structured=True)["text"]
    original = modification.document_structure.attachment_markdown(text)
    old_line = _line(original, "- **REQ-AVAILABILITY-TARGET")
    plan = {"operations": [{"action": "replace", "section_hint": "Performance and Availability", "old_text": old_line,
                            "new_text": old_line.replace("99.9% availability", "99.95% availability")}]}
    result, files = _rebuilt_files(monkeypatch, {"name": "rfp.docx", "file_type": "docx", "text": text}, plan,
                                   request="Change the availability target to 99.95%")
    reread = extract_document("modified.docx", files["docx"], structured=True)["text"]
    assert reread.count("99.95% availability") == 4 and "99.95% per month" in reread
    assert "99.9% availability" not in reread and "99.9% per month" not in reread
    assert "99.9% invoice accuracy" in reread  # another requirement's value
    assert "applied everywhere they appear" in result["answer"]


def test_equal_text_in_a_document_not_generated_here_is_changed_only_where_asked():
    document = "## Scope\n\nBudget: 500 EUR.\n\n## Commercial\n\nBudget: 500 EUR."
    plan = modification.RfpModificationPlan(operations=[modification.RfpModificationOperation(
        action="replace", section_hint="Commercial", old_text="Budget: 500 EUR.", new_text="Budget: 650 EUR.")])
    updated = modification.apply_modifications(document, plan)
    assert modification.synchronize_values(document, updated, plan)[0] == updated == (
        "## Scope\n\nBudget: 500 EUR.\n\n## Commercial\n\nBudget: 650 EUR.")


# ---- list values, replacements, change summary and duplicate cleanup (stabilization) -----------------------------

LIST_RFP = """# Telecommunications SAP BRIM Request for Proposal

## Integration Requirements

**Vendor response requested:** Provide an interface inventory.

### Requirements and open items for Integration Requirements

- **REQ-INTEGRATIONS – Integrations (customer-approved):** SAP S/4HANA ERP, Salesforce CRM, legacy billing platform, payment gateway *Source: questionnaire response.*
- **REQ-SECURITY – Security and compliance (customer-approved):** ISO 27001, GDPR *Source: questionnaire response.*
- **REQ-PEAK-EVENT-THROUGHPUT – Peak event-processing throughput (customer-approved):** 10,000 events/sec *Source: questionnaire response.*

## Requirement traceability matrix

| Requirement ID | Requirement and RFP section | Business objectives |
|---|---|---|
| REQ-INTEGRATIONS | SAP S/4HANA ERP, Salesforce CRM, legacy billing platform, payment gateway (section: Integration Requirements) | Not mapped |
| REQ-SECURITY | ISO 27001, GDPR (section: Integration Requirements) | Not mapped |

## Customer Requirements Baseline

- **SR-001** The solution integrates with SAP S/4HANA ERP, Salesforce CRM, legacy billing platform, payment gateway.
- **SR-002** Interfaces to SAP S/4HANA ERP and Salesforce CRM use REST.
- **SR-003** Salesforce CRM holds the customer master for integrations.
- **SR-004** Salesforce Marketing Cloud sends campaign data to the integration layer.
- **SR-005** The platform must comply with ISO 27001 and GDPR.
- **SR-006** The platform must sustain 10,000 events/sec at peak.
"""


def _list_update(prefix, old, new, request="Update the RFP"):
    line = _line(LIST_RFP, prefix)
    plan = modification.RfpModificationPlan(operations=[modification.RfpModificationOperation(
        action="replace", old_text=line, new_text=line.replace(old, new))])
    updated = modification.checked_update(LIST_RFP, request, plan)
    synced, report = modification.synchronize_values(LIST_RFP, updated, plan)
    return synced, report, plan


def test_items_added_to_a_list_read_naturally_in_every_copy():
    synced, report, _ = _list_update(
        "- **REQ-INTEGRATIONS", "Salesforce CRM, legacy", "Salesforce CRM, SAP Integration Suite, "
        "SAP Business Technology Platform (SAP BTP), legacy", "Add SAP Integration Suite and SAP BTP")
    new = ("SAP S/4HANA ERP, Salesforce CRM, SAP Integration Suite, SAP Business Technology Platform (SAP BTP), "
           "legacy billing platform")
    assert f"| REQ-INTEGRATIONS | {new}, payment gateway (section:" in synced
    # The customer's sentence keeps its wording and reads as a sentence; nothing is appended at its end.
    assert f"- **SR-001** The solution integrates with {new}, and payment gateway." in synced
    # A sentence naming only some of the items states something else: it is not extended.
    assert "- **SR-002** Interfaces to SAP S/4HANA ERP and Salesforce CRM use REST." in synced
    assert synced.count("SAP Integration Suite") == 3 and report["remaining"] == []


def test_a_replaced_value_disappears_everywhere_it_is_the_same_requirement_and_nowhere_else():
    synced, report, _ = _list_update("- **REQ-INTEGRATIONS", "Salesforce CRM", "Microsoft Dynamics 365",
                                     "Replace Salesforce CRM with Microsoft Dynamics 365")
    assert "Salesforce CRM" not in synced and report["remaining"] == []
    assert "- **SR-002** Interfaces to SAP S/4HANA ERP and Microsoft Dynamics 365 use REST." in synced
    assert "- **SR-003** Microsoft Dynamics 365 holds the customer master for integrations." in synced
    assert "Microsoft Dynamics 365, Microsoft Dynamics 365" not in synced  # never both, never twice
    assert "- **SR-004** Salesforce Marketing Cloud sends campaign data" in synced  # similar text, other system
    removed, _report, _ = _list_update("- **REQ-INTEGRATIONS", "legacy billing platform, ", "",
                                       "Remove the legacy billing platform")
    assert "legacy billing platform" not in removed
    assert "integrates with SAP S/4HANA ERP, Salesforce CRM, and payment gateway." in removed


def test_compliance_standards_and_figures_are_replaced_not_appended():
    synced, _report, _ = _list_update("- **REQ-SECURITY", "ISO 27001, GDPR", "ISO 27001, GDPR, SOC 2 Type II",
                                      "Add SOC 2 Type II")
    assert "- **SR-005** The platform must comply with ISO 27001, GDPR, and SOC 2 Type II." in synced
    assert "| REQ-SECURITY | ISO 27001, GDPR, SOC 2 Type II (section:" in synced
    peak, report, _ = _list_update("- **REQ-PEAK-EVENT-THROUGHPUT", "10,000", "15,000", "Raise the peak to 15,000")
    assert "10,000" not in peak and "- **SR-006** The platform must sustain 15,000 events/sec at peak." in peak
    assert report["remaining"] == []


def test_the_change_summary_names_each_requirement_and_its_old_and_new_value():
    _synced, report, plan = _list_update("- **REQ-PEAK-EVENT-THROUGHPUT", "10,000", "15,000",
                                         "Raise the peak to 15,000 events/sec")
    text = modification.value_summary(LIST_RFP, _synced, plan, report)
    assert "- \u2713 Peak event-processing throughput: 10,000 \u2192 15,000" in text
    synced, report, plan = _list_update("- **REQ-SECURITY", "ISO 27001, GDPR", "ISO 27001, GDPR, SOC 2 Type II",
                                   "Add SOC 2 Type II")
    assert "- \u2713 Added SOC 2 Type II (Security and compliance)" in modification.value_summary(LIST_RFP, synced, plan, report)
    # A value that could not be updated everywhere is listed with the sections where it remains.
    text = modification.value_summary(LIST_RFP, LIST_RFP, plan, {"remaining": ["Salesforce CRM"]})
    assert "Not updated everywhere: \u201cSalesforce CRM\u201d still appears in Requirements and open items for " \
           "Integration Requirements; Requirement traceability matrix; Customer Requirements Baseline." in text
    insert = modification.RfpModificationPlan(operations=[modification.RfpModificationOperation(
        action="insert_after", old_text=_line(LIST_RFP, "- **REQ-SECURITY"),
        new_text="- **REQ-SUPPORT-EXPECTATIONS – Post-go-live support expectations (customer-approved):** 8 weeks hypercare support")])
    assert "- \u2713 Added Post-go-live support expectations: 8 weeks hypercare support" in \
        modification.value_summary(LIST_RFP, LIST_RFP, insert, {})


def test_duplicates_added_by_a_modification_are_removed_and_existing_repetitions_kept():
    original = "## Deliverables\n\n- Solution design\n- Test plan\n- Test plan\n\n## Other\n\n- Solution design"
    updated = original.replace("- Test plan\n- Test plan", "- Test plan\n- Test plan\n- Cutover plan\n- Solution design")
    cleaned, removed = modification.remove_new_duplicates(original, updated)
    # The repeated "Test plan" was in the uploaded document; "Solution design" in another list is another list.
    assert cleaned == "## Deliverables\n\n- Solution design\n- Test plan\n- Test plan\n- Cutover plan\n\n## Other\n\n- Solution design"
    assert removed == 1
    line = _line(LIST_RFP, "- **REQ-SECURITY")
    doubled = LIST_RFP.replace(line, line.replace("ISO 27001, GDPR", "ISO 27001, GDPR, ISO 27001"))
    cleaned, removed = modification.remove_new_duplicates(LIST_RFP, doubled)
    assert _line(cleaned, "- **REQ-SECURITY") == line and removed == 1


def test_word_export_differs_only_in_the_updated_values():
    import io as _io
    synced, _report, _ = _list_update("- **REQ-INTEGRATIONS", "Salesforce CRM", "Microsoft Dynamics 365",
                                      "Replace Salesforce CRM with Microsoft Dynamics 365")

    def word(markdown):
        document = docx.Document(_io.BytesIO(document_generator.render_docx(markdown, "RFP", rfp=True)))
        return ([(p.style.name, p.text) for p in document.paragraphs],
                [[cell.text for cell in row.cells] for table in document.tables for row in table.rows])

    (paragraphs, rows), (new_paragraphs, new_rows) = word(LIST_RFP), word(synced)
    assert [style for style, _ in paragraphs] == [style for style, _ in new_paragraphs]
    assert [len(row) for row in rows] == [len(row) for row in new_rows]
    changed = [old for (_, old), (_, new) in zip(paragraphs, new_paragraphs) if old != new] + \
        [" ".join(old) for old, new in zip(rows, new_rows) if old != new]
    assert changed and all("Salesforce CRM" in text for text in changed)


# ---- final stabilization: locating copied text, actionable review findings ---------------------------------------

def test_text_copied_with_other_spacing_dashes_or_escapes_is_found_and_named_exactly():
    line = _line(GENERATED_RFP, "- **REQ-AVAILABILITY-TARGET")
    copied = line.replace("\u2013", "-").replace("- **REQ", "- \\*\\*REQ").replace(" (", "\n(")
    operation = modification.RfpModificationOperation(action="replace", old_text=copied,
                                                      new_text=line.replace("99.9%", "99.95%"))
    updated = modification.apply_modifications(GENERATED_RFP, modification.RfpModificationPlan(operations=[operation]))
    assert operation.old_text == line  # later checks (baseline, deletions, synchronization) see the document's text
    assert _line(updated, "- **REQ-AVAILABILITY-TARGET").startswith("- **REQ-AVAILABILITY-TARGET") and "99.95%" in updated
    # Different words are still refused, and text found in two places still needs its section.
    with pytest.raises(modification.RfpModificationError, match="did not match"):
        modification.apply_modifications(GENERATED_RFP, modification.RfpModificationPlan(operations=[
            modification.RfpModificationOperation(action="replace", old_text="99.8% availability", new_text="x")]))
    twice = "## A\n\nUse SAP \u2013 FI-CA.\n\n## B\n\nUse SAP \u2013 FI-CA."
    with pytest.raises(modification.RfpModificationError):
        modification.apply_modifications(twice, modification.RfpModificationPlan(operations=[
            modification.RfpModificationOperation(action="replace", old_text="Use SAP - FI-CA.", new_text="Use CI.")]))
    in_b = modification.apply_modifications(twice, modification.RfpModificationPlan(operations=[
        modification.RfpModificationOperation(action="replace", old_text="Use SAP - FI-CA.", new_text="Use CI.",
                                              section_hint="B")]))
    assert in_b == "## A\n\nUse SAP \u2013 FI-CA.\n\n## B\n\nUse CI."


def test_review_findings_on_the_customers_reproduced_wording_are_not_reported(monkeypatch):
    document = GENERATED_RFP.replace("## Recommendations and Open Questions", (
        "### Source document: requirements.docx\n\n#### Acme Telecom Requirements\n\n#### Performance\n\n"
        "- **SR-009** The platform must scale.\n\n## Recommendations and Open Questions"))
    found = modification.deterministic_findings(document)
    # A customer title heading followed by same-level headings is the customer's structure, not an empty section.
    assert not any(f.quote == "#### Acme Telecom Requirements" for f in found)
    reply = {"findings": [
        {"category": "incomplete", "section": "Customer Requirements Baseline", "quote": "The platform must scale.",
         "issue": "No acceptance criteria."},
        {"category": "duplicate", "section": "Customer Requirements Baseline", "quote": "The platform must scale.",
         "issue": "Repeats a requirement."},
        {"category": "incomplete", "section": "Performance", "quote": "99.9% invoice accuracy",
         "issue": "No measurement method."}]}
    monkeypatch.setattr(modification.llm_service, "generate_completion", lambda *_a, **_k: json.dumps(reply))
    issues = {(f.category, f.issue) for f in modification.review_rfp(document, "Improve the RFP")}
    assert ("incomplete", "No acceptance criteria.") not in issues
    assert ("duplicate", "Repeats a requirement.") in issues and ("incomplete", "No measurement method.") in issues
    # Documents without a reproduced baseline keep every finding.
    assert modification._actionable("## Scope\nUse FI-CA.", found) == found
