"""Structure-preserving extraction of chat-attached Word and PDF documents (document_structure)."""
import io
import os

import docx
import pymupdf as fitz
import pytest
from docx.enum.text import WD_BREAK
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.main import app
from backend.app.security.auth import get_current_user
from backend.app.services import document_generator, document_structure
from backend.app.services.document_extractor import extract_document


@pytest.fixture(autouse=True)
def in_process_parser(monkeypatch):
    # The isolated-parser path is covered by its own test below.
    monkeypatch.setattr(settings, "PARSER_PROCESS_ISOLATION", False)


def word_rfp() -> bytes:
    document = docx.Document()
    document.add_paragraph("SAP BRIM Implementation RFP", style="Title")
    document.add_heading("Introduction", level=1)
    intro = document.add_paragraph("Acme Telecom invites vendors to respond. ")
    intro.add_run("Responses are due on 30 June 2026.").bold = True
    document.add_heading("Scope", level=1)
    document.add_heading("Modules in scope", level=2)
    for module in ("SAP Convergent Charging", "SAP Convergent Invoicing", "FI-CA"):
        document.add_paragraph(module, style="List Bullet")
    document.add_heading("Requirements", level=2)
    table = document.add_table(rows=4, cols=3)
    for r, row in enumerate([("ID", "Requirement", "Priority"), ("REQ-1", "Rate 5 million events per hour", "High"),
                             ("REQ-2", "Invoice monthly", "Medium"), ("REQ-3", "Support | pipes", "Low")]):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    document.add_paragraph("Evaluation steps:")
    for step in ("Shortlist vendors", "Run demos", "Award the contract"):
        document.add_paragraph(step, style="List Number")
    document.add_heading("Commercial", level=1)
    budget = document.add_paragraph("Annual budget: 500,000 EUR.")
    budget.add_run().add_break(WD_BREAK.LINE)
    budget.add_run("Payment terms: 30 days.")
    document.add_paragraph("1. This line only looks like a list.")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


WORD_MARKDOWN = """# SAP BRIM Implementation RFP

## Introduction

Acme Telecom invites vendors to respond. **Responses are due on 30 June 2026.**

## Scope

### Modules in scope

- SAP Convergent Charging
- SAP Convergent Invoicing
- FI-CA

### Requirements

| ID | Requirement | Priority |
| --- | --- | --- |
| REQ-1 | Rate 5 million events per hour | High |
| REQ-2 | Invoice monthly | Medium |
| REQ-3 | Support \\| pipes | Low |

Evaluation steps:

1. Shortlist vendors
2. Run demos
3. Award the contract

## Commercial

Annual budget: 500,000 EUR.\\
Payment terms: 30 days.

1\\. This line only looks like a list."""


def test_word_attachment_keeps_heading_levels_lists_tables_and_emphasis_in_reading_order():
    extracted = extract_document("rfp.docx", word_rfp(), structured=True)

    assert extracted["text"] == WORD_MARKDOWN
    blocks = document_generator.parse_markdown(extracted["text"])
    assert [b.level for b in blocks if b.kind == "heading"] == [1, 2, 2, 3, 3, 2]
    assert [b.kind for b in blocks].count("table") == 1
    assert [b.ordered for b in blocks if b.kind == "item"] == [False] * 3 + [True] * 3
    # The escaped "1." stays an ordinary paragraph.
    assert blocks[-1].kind == "paragraph"


def test_word_merged_cells_appear_once_and_cell_lists_keep_markers():
    document = docx.Document()
    table = document.add_table(rows=3, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Area", "Detail"
    merged = table.cell(1, 0).merge(table.cell(1, 1))
    merged.text = "Merged across both columns"
    table.cell(2, 0).text = "Modules"
    cell = table.cell(2, 1)
    cell.text = "Charging"
    cell.paragraphs[0].style = document.styles["List Bullet"]
    cell.add_paragraph("Invoicing", style="List Bullet")
    buffer = io.BytesIO()
    document.save(buffer)

    text = extract_document("t.docx", buffer.getvalue(), structured=True)["text"]

    assert "| Merged across both columns |  |" in text
    assert text.count("Merged across both columns") == 1
    assert "| Modules | • Charging<br>• Invoicing |" in text


def test_default_extraction_used_by_ingestion_and_knowledge_intelligence_is_unchanged():
    plain_docx = extract_document("rfp.docx", word_rfp())["text"]
    assert plain_docx.startswith("SAP BRIM Implementation RFP\n\n### Introduction")
    assert plain_docx.endswith("[Table 1]\nID | Requirement | Priority\nREQ-1 | Rate 5 million events per hour | High\n"
                               "REQ-2 | Invoice monthly | Medium\nREQ-3 | Support | pipes | Low")

    pdf = document_generator.render_pdf(WORD_MARKDOWN, "RFP")
    assert extract_document("rfp.pdf", pdf)["text"].startswith("--- Page 1 ---\nSAP BRIM Implementation RFP\nIntroduction")


def test_pdf_attachment_keeps_headings_lists_tables_and_line_breaks():
    pdf = document_generator.render_pdf(WORD_MARKDOWN, "RFP")

    text = extract_document("rfp.pdf", pdf, structured=True)["text"]

    # The only difference from the source: a PDF cannot tell an escaped "1." from a list item.
    assert text == WORD_MARKDOWN.replace("1\\. This line", "1. This line")
    assert "1 / 1" not in text  # the renderer's page number is not content


def test_pdf_table_continued_over_pages_stays_one_table_with_every_row():
    rows = "\n".join(f"| R-{n} | Requirement text {n} | High |" for n in range(1, 81))
    pdf = document_generator.render_pdf(f"# Long table\n\n| ID | Requirement | Priority |\n| --- | --- | --- |\n{rows}", "T")
    assert len(fitz.open("pdf", pdf)) > 1

    text = extract_document("t.pdf", pdf, structured=True)["text"]

    blocks = [b for b in document_generator.parse_markdown(text) if b.kind == "table"]
    assert len(blocks) == 1
    values = [[document_generator._plain(cell) for cell in row] for row in blocks[0].rows]
    assert values == [["ID", "Requirement", "Priority"]] + [[f"R-{n}", f"Requirement text {n}", "High"]
                                                            for n in range(1, 81)]


def test_pdf_running_header_and_footer_are_dropped_but_repeated_content_is_kept():
    document = fitz.open()
    for number in range(1, 5):
        page = document.new_page()
        page.insert_text((72, 30), "Acme Telecom RFP - Confidential", fontsize=9)
        page.insert_text((72, 120), f"Section {number} body text that differs on each page.", fontsize=11)
        page.insert_text((72, 140), "Status: Open", fontsize=11)
        page.insert_text((280, 815), f"Page {number} of 4", fontsize=9)

    text = extract_document("h.pdf", document.tobytes(), structured=True)["text"]

    assert "Confidential" not in text and "Page 1 of 4" not in text
    assert all(f"Section {n} body text" in text for n in range(1, 5))
    assert text.count("Status: Open") == 4


def test_structured_extraction_falls_back_to_plain_text(monkeypatch):
    def broken(_document):
        raise RuntimeError("unreadable layout")

    monkeypatch.setattr(document_structure, "docx_markdown", broken)
    data = word_rfp()
    assert extract_document("rfp.docx", data, structured=True)["text"] == extract_document("rfp.docx", data)["text"]


def test_chat_upload_extracts_word_and_pdf_with_structure():
    app.dependency_overrides[get_current_user] = lambda: type("U", (), dict(
        id="test-user", email="t@example.com", name="T", role="consultant", is_admin=False, token_version=0,
        groups=["all"]))()
    try:
        client = TestClient(app)
        response = client.post("/api/chats/extract-document", files={"file": (
            "rfp.docx", word_rfp(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert response.status_code == 200, response.text
    assert response.json()["text"] == WORD_MARKDOWN


def test_isolated_parser_passes_the_structured_option(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "PARSER_PROCESS_ISOLATION", True)
    monkeypatch.setattr(settings, "PARSER_REQUIRE_OS_SANDBOX", os.name != "nt")
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMP", str(tmp_path))
    data = word_rfp()
    assert extract_document("rfp.docx", data, structured=True)["text"] == WORD_MARKDOWN
    assert "[Table 1]" in extract_document("rfp.docx", data)["text"]


def test_text_extracted_before_structure_was_kept_is_converted():
    legacy_pdf = ("--- Page 1 ---\nScope\nThe vendor must:\n• Rate usage\n• Invoice monthly\n1 / 2\n\n"
                  "--- Page 2 ---\n1. Shortlist vendors\n2. Award\nBudget: 500,000 EUR.")
    assert document_structure.attachment_markdown(legacy_pdf) == (
        "Scope\\\nThe vendor must:\n\n- Rate usage\n- Invoice monthly\n1. Shortlist vendors\n2. Award\n\n"
        "Budget: 500,000 EUR.")
    items = [b for b in document_generator.parse_markdown(document_structure.attachment_markdown(legacy_pdf))
             if b.kind == "item"]
    assert [b.ordered for b in items] == [False, False, True, True]  # two lists: the type change separates them
    legacy_docx = "### Scope\n\nUse FI-CA.\n\n\n[Table 1]\nID | Priority\nREQ-1 | High"
    assert document_structure.attachment_markdown(legacy_docx) == (
        "### Scope\n\nUse FI-CA.\n\n| ID | Priority |\n| --- | --- |\n| REQ-1 | High |")
    structured = "## Scope\n\n- Item"
    assert document_structure.attachment_markdown(structured) == structured


def test_table_cell_line_breaks_render_as_breaks_in_pdf():
    pdf = document_generator.render_pdf("| Area | Detail |\n| --- | --- |\n| Modules | Charging<br>Invoicing |", "T")
    text = fitz.open("pdf", pdf)[0].get_text()
    assert "<br>" not in text and "Charging\nInvoicing" in text


def test_word_rfp_exported_by_the_generator_reads_back_as_the_same_markdown():
    markdown = ("# SAP BRIM RFP\n\n## Scope\n\n- Charging\n   - Rating\n- Invoicing\n\n1. Plan\n2. Build\n\n"
                "| ID | Requirement |\n| --- | --- |\n| REQ-1 | Rate events |\n\nSee [SAP Help](https://help.sap.com/ci).")
    exported = document_generator.render_docx(markdown, "SAP BRIM RFP", rfp=True)

    text = extract_document("g.docx", exported, structured=True)["text"]

    # The exporter's "RevClyra" cover line is not content; its typed list markers are lists again.
    # (Nested markers are indented by the parent marker's width; a numbered list right after a bullet list is a
    # separate list either way.)
    assert text == markdown.replace("   - Rating", "  - Rating").replace("- Invoicing\n\n1. Plan", "- Invoicing\n1. Plan")


def test_pdf_links_wrapped_lines_and_list_formatting_are_kept():
    pdf = document_generator.render_pdf("- **REQ-1 · Scope:** Charging *Source: questionnaire.*\n\n"
                                        "| Evaluator score (0–5) | Weight |\n| --- | --- |\n| 4 | 20 |", "T")
    text = extract_document("t.pdf", pdf, structured=True)["text"]
    assert text.startswith("- **REQ-1 · Scope:** Charging *Source: questionnaire.*")

    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 100), "See the SAP Help Portal for details.", fontsize=11)
    page.insert_link({"kind": fitz.LINK_URI, "from": page.search_for("SAP Help Portal")[0],
                      "uri": "https://help.sap.com/ci"})
    linked = extract_document("l.pdf", document.tobytes(), structured=True)["text"]
    assert linked == "See the [SAP Help Portal](https://help.sap.com/ci) for details."
    assert document_structure._join_line("(0–", "5)") == "(0–5)"
    assert document_structure._join_line("Charging –", "Rating") == "Charging – Rating"


def _with_content_controls_and_text_box() -> bytes:
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    document = docx.Document()
    document.add_heading("Requirements", level=1)
    document.add_paragraph("Opening paragraph.")
    anchor = document.add_paragraph("Paragraph after the controls.")
    anchor._p.addprevious(parse_xml(
        f'<w:sdt {nsdecls("w")}><w:sdtContent><w:p><w:r><w:t>FR-9 The system must archive invoices for ten years.'
        '</w:t></w:r></w:p></w:sdtContent></w:sdt>'))
    boxed = document.add_paragraph("Anchor of the text box.")
    boxed._p.append(parse_xml(
        f'<w:r {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml"><w:pict><v:shape><v:textbox><w:txbxContent><w:p><w:r>'
        '<w:t>Callout: dunning must start after 30 days.</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></w:r>'))
    inline = document.add_paragraph("Customer name: ")
    inline._p.append(parse_xml(
        f'<w:sdt {nsdecls("w")}><w:sdtContent><w:r><w:t>Contoso Energy Limited</w:t></w:r></w:sdtContent></w:sdt>'))
    revised = document.add_paragraph("Billing runs ")
    revised._p.append(parse_xml(
        f'<w:ins {nsdecls("w")} w:id="1" w:author="Customer"><w:r><w:t>every month</w:t></w:r></w:ins>'))
    revised._p.append(parse_xml(f'<w:del {nsdecls("w")} w:id="2" w:author="Customer"><w:r><w:delText>weekly</w:delText></w:r></w:del>'))
    revised._p.append(parse_xml(f'<w:r {nsdecls("w")}><w:t xml:space="preserve"> per account.</w:t></w:r>'))
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_word_content_controls_and_text_boxes_are_never_dropped():
    text = extract_document("brd.docx", _with_content_controls_and_text_box(), structured=True)["text"]
    for value in ("FR-9 The system must archive invoices for ten years.", "Callout: dunning must start after 30 days.",
                  "Contoso Energy Limited", "Paragraph after the controls."):
        assert value in text, value
    # A block-level content control stays in its place in the reading order.
    assert text.index("Opening paragraph.") < text.index("FR-9") < text.index("Paragraph after the controls.")
    assert text.index("Callout: dunning") < text.index("Anchor of the text box.")
    # Inline content controls and tracked insertions stay in their sentence; deleted text is not content.
    assert "Customer name: Contoso Energy Limited" in text
    assert "Billing runs every month per account." in text and "weekly" not in text
    assert document_structure.RECOVERED_HEADING not in text


def test_exported_documents_need_no_recovery():
    assert document_structure.RECOVERED_HEADING not in extract_document("rfp.docx", word_rfp(), structured=True)["text"]
    pdf = document_generator.render_pdf(WORD_MARKDOWN, "RFP")
    assert document_structure.RECOVERED_HEADING not in extract_document("rfp.pdf", pdf, structured=True)["text"]


def _scanned_pdf() -> bytes:
    document = fitz.open()
    document.new_page().insert_text((72, 72), "Page one has text.")
    image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 20), False)
    image.clear_with(200)
    document.new_page().insert_image(fitz.Rect(72, 72, 272, 172), pixmap=image)
    document.new_page().insert_text((72, 72), "Page three has text.")
    return document.tobytes()


def test_a_scanned_pdf_page_is_read_with_ocr_or_noted_never_skipped():
    document = fitz.open("pdf", _scanned_pdf())
    seen = []
    read = document_structure.pdf_markdown(document, ocr=lambda page: seen.append(page.number) or ["Scanned requirement text."])
    assert seen == [1]
    assert read.index("Page one has text.") < read.index("Scanned requirement text.") < read.index("Page three has text.")
    noted = document_structure.pdf_markdown(fitz.open("pdf", _scanned_pdf()))
    assert "*Page 2 is a scanned image without readable text; review it in the original.*" in noted
    unreadable = document_structure.pdf_markdown(fitz.open("pdf", _scanned_pdf()), ocr=lambda _page: [])
    assert "Page 2 is a scanned image" in unreadable


def test_structured_attachments_are_read_whole_beyond_the_plain_text_limit():
    from backend.app.services import document_extractor
    document = docx.Document()
    for number in range(4000):
        document.add_paragraph(f"REQ-{number} The solution shall support enterprise capability number {number}.")
    buffer = io.BytesIO()
    document.save(buffer)
    structured = extract_document("big.docx", buffer.getvalue(), structured=True)["text"]
    assert len(structured) > document_extractor.MAX_CHARACTERS_PER_DOCUMENT
    assert "REQ-3999 The solution shall support enterprise capability number 3999." in structured
    plain = extract_document("big.docx", buffer.getvalue())["text"]
    assert len(plain) <= document_extractor.MAX_CHARACTERS_PER_DOCUMENT  # ingestion path unchanged
