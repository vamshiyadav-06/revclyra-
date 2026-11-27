"""The upload queue and the legacy ingest.py path index the same document the same way (audit AI-03..AI-06).

Before the cleanup the queue (executor.py) gave every chunk section "Page N", kept SAP Help Portal headers and
footers ("Generated on: ...", "Page 2 of 3") in the chunk text, and never recorded the document's SAP release,
while ingest.py detected headings, stripped that boilerplate and stored the release. Reranking boosts section
matches and release filtering reads sap_release, so uploaded documents were retrieved worse than the same file
indexed by ingest.py. No database is used: the executor's commits and embeddings are replaced in these tests.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.config import settings
from backend.app.ingestion import executor
from backend.app.services.document_extractor import clean_extracted_text, clean_knowledge_text
from backend.app.services.document_service import DocumentService, document_service
from backend.app.services.sap_release import release_for_document

fitz = pytest.importorskip("fitz")

PAGES = [
    "1.1 Flexible Billing\n"
    "Generated on: 2024-05-01 10:00:00 Warning This document has been generated from SAP Help Portal\n"
    "Flexible billing merges billable items from SAP Convergent Charging into invoicing documents. "
    "The billing process groups billable items by provider contract and posts them to FI-CA.",
    "Continued explanation without a heading. Page 2 of 3\n"
    "Contract accounts receivable and payable posts the invoicing document and updates open items in DFKKOP.",
    "2 Convergent Invoicing\nCONVERGENT INVOICING SETUP\n"
    "Invoicing in SAP S/4HANA 2023 creates invoicing documents from billing documents using transaction FKKINV_MON.",
]


def _pdf(tmp_path: Path) -> Path:
    doc = fitz.open()
    for text in PAGES:
        page = doc.new_page()
        page.insert_text((40, 60), text, fontsize=8)
    path = tmp_path / "SAP_BRIM_S4HANA_2023_Billing.pdf"
    doc.save(str(path))
    doc.close()
    return path


def _shape(chunks):
    return [(c["page_number"], c["section"], c.get("subsection", ""), c["chunk_text"]) for c in chunks]


def _legacy_chunks(path: Path):
    """What ingest.run_ingestion stores for the file (its per-page loop, without the database)."""
    chunks = []
    for page in document_service.extract_document_pages(path):
        chunks.extend(document_service.chunk_page_text(
            text=page["text"], page_number=page["page_number"], document_name=path.name,
            active_section=page.get("active_section", "Overview"),
            active_subsection=page.get("active_subsection", ""),
        ))
    return chunks


class _Recorder:
    """Runs executor._process_pdf without a database: commits are no-ops and staging records the chunks."""

    def __init__(self, monkeypatch, segment_pages: int):
        self.staged = []
        monkeypatch.setattr(settings, "INGESTION_SEGMENT_PAGES", segment_pages)
        monkeypatch.setattr(executor, "_commit", lambda db, task, ctx: None)
        monkeypatch.setattr(executor, "_stage_chunks", lambda db, task, document, chunks: self.stage(chunks))

    def stage(self, chunks):
        self.staged.extend(chunks)
        return len(chunks)


def _task(next_page=1, staged=0):
    return SimpleNamespace(id="task-1", total_pages=0, next_page=next_page, chunks_staged=staged, stage="")


def _document(path: Path):
    return SimpleNamespace(filename=path.name, title="SAP BRIM Billing", page_count=None, stage="",
                           sap_release=None, release_checked_at=None)


def test_knowledge_cleaner_keeps_the_legacy_behaviour_and_the_attachment_cleaner_is_unchanged():
    raw = "Intro text\r\nGenerated on: 2024-05-01 x\n\n\n\nPage 3 of 9\nOriginal content: https://help.sap.com/a\nBody\t\tend"
    assert DocumentService.clean_text(raw) == clean_knowledge_text(raw) == "Intro text\n\nBody end"
    # Chat attachments keep every line the user's document contains.
    assert clean_extracted_text(raw) == "Intro text\nGenerated on: 2024-05-01 x\n\nPage 3 of 9\nOriginal content: https://help.sap.com/a\nBody end"


@pytest.mark.parametrize("segment_pages", [1, 2, 3])
def test_queue_indexes_a_pdf_exactly_like_the_legacy_pipeline(tmp_path, monkeypatch, segment_pages):
    path = _pdf(tmp_path)
    recorder = _Recorder(monkeypatch, segment_pages)
    reads = []
    real_read = executor.extract_knowledge_pdf_pages
    monkeypatch.setattr(executor, "extract_knowledge_pdf_pages",
                        lambda p, first, last: reads.append((first, last)) or real_read(p, first, last))
    monkeypatch.setattr(executor, "_front_pages", lambda *a: pytest.fail("a fresh run needs no extra front-page read"))

    executor._process_pdf(None, _task(), _document(path), path, executor.TaskContext("w"))

    expected_reads = [(first, min(3, first + segment_pages - 1)) for first in range(1, 4, segment_pages)]
    assert reads == expected_reads  # every page is read once, by its segment
    legacy = _legacy_chunks(path)
    assert legacy, "the sample PDF must produce chunks"
    assert _shape(recorder.staged) == _shape(legacy)
    sections = {(c["page_number"], c["section"]) for c in recorder.staged}
    assert (1, "1.1 Flexible Billing") in sections and (2, "1.1 Flexible Billing") in sections  # carried over
    assert (3, "2 Convergent Invoicing") in sections
    assert not any(c["section"].startswith("Page ") for c in recorder.staged)
    text = "\n".join(c["chunk_text"] for c in recorder.staged)
    assert "Generated on" not in text and "Page 2 of 3" not in text and "help.sap.com" not in text


def test_a_resumed_task_continues_with_the_section_of_its_last_staged_chunk(tmp_path, monkeypatch):
    path = _pdf(tmp_path)
    recorder = _Recorder(monkeypatch, 1)
    monkeypatch.setattr(executor, "_resume_section_state", lambda db, task: ("1.1 Flexible Billing", ""))

    executor._process_pdf(None, _task(next_page=2, staged=1), _document(path), path, executor.TaskContext("w"))

    legacy_tail = [c for c in _legacy_chunks(path) if c["page_number"] >= 2]
    assert _shape(recorder.staged) == _shape(legacy_tail)


def test_the_queue_records_the_sap_release_from_the_front_pages(tmp_path, monkeypatch):
    path = _pdf(tmp_path)
    _Recorder(monkeypatch, 1)
    document = _document(path)

    executor._process_pdf(None, _task(), document, path, executor.TaskContext("w"))

    legacy_release = release_for_document(path.name, document.title, document_service.extract_document_pages(path))
    assert legacy_release == "s4hana 2023"
    assert document.sap_release == legacy_release
    assert document.release_checked_at is not None


def test_markdown_is_split_on_headings_like_the_legacy_pipeline(tmp_path, monkeypatch):
    path = tmp_path / "som-guide.md"
    path.write_text(
        "# Subscription Order Management\nSOM captures subscription orders and distributes provider contracts "
        "to Convergent Charging and Convergent Invoicing.\n\n## Provider contracts\nA provider contract holds "
        "the agreed products, prices and the contract account used for billing in FI-CA.\n",
        encoding="utf-8",
    )
    recorder = _Recorder(monkeypatch, 1)
    document = _document(path)

    executor._process_whole(None, _task(), document, path, executor.TaskContext("w"))

    assert _shape(recorder.staged) == _shape(_legacy_chunks(path))
    assert {c["section"] for c in recorder.staged} == {"Subscription Order Management", "Provider contracts"}
