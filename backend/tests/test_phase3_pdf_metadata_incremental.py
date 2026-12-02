"""Phase 3 tests: PDF reader reuse, document metadata caching, and incremental ingestion."""

import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.ingestion import executor, task_queue as tq
from backend.app.ingestion.incremental import current_processing_signature, evaluate_document_ingestion
from backend.app.ingestion.ingest import run_ingestion
from backend.app.ingestion.perf import IngestionPerfTracker, bind_tracker
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.models.ingestion import IngestionJob, IngestionStagedChunk, IngestionTask
from backend.app.security.log_safety import privacy_fingerprint
from backend.app.services import document_extractor as de
from backend.app.services import knowledge_classification_worker as kcw
from backend.app.services.document_service import DocumentService, bind_document_metadata_cache, document_service
from backend.app.services.embedding_service import embedding_service

fitz = pytest.importorskip("fitz")


def _make_sap_pdf(path: Path, pages: int = 6) -> Path:
    doc = fitz.open()
    for i in range(1, pages + 1):
        page = doc.new_page()
        page.insert_text(
            (40, 60),
            f"1.{i} SAP BRIM Convergent Invoicing\n"
            f"Transaction FKKINV_MON processes DFKKINVDOC_H items on page {i}. "
            + ("Convergent invoicing groups billable items by contract account. " * 6),
            fontsize=8,
        )
    doc.save(str(path))
    doc.close()
    return path


def test_pdf_reader_reuse_opens_once_and_closes_on_error(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_PHASE3_PDF_REUSE_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_PERF_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_SEGMENT_PAGES", 2)

    pdf_path = _make_sap_pdf(tmp_path / "SAP_BRIM_Reader_Test.pdf", pages=6)

    # 1. Verify extraction equivalence with reuse ON vs OFF
    with de.open_knowledge_pdf_reader(pdf_path) as reader:
        assert reader is not None
        assert reader.page_count == 6
        pages_reused = []
        for first in (1, 3, 5):
            pages_reused.extend(de.extract_knowledge_pdf_pages(pdf_path, first, first + 1))
        assert reader._doc is not None
    # Closed on __exit__
    assert reader._doc is None

    monkeypatch.setattr(settings, "INGESTION_PHASE3_PDF_REUSE_ENABLED", False)
    pages_legacy = []
    for first in (1, 3, 5):
        pages_legacy.extend(de.extract_knowledge_pdf_pages(pdf_path, first, first + 1))
    assert pages_reused == pages_legacy

    # 2. Verify _process_pdf opens PDF exactly once and closes on exception
    monkeypatch.setattr(settings, "INGESTION_PHASE3_PDF_REUSE_ENABLED", True)
    monkeypatch.setattr(executor, "_commit", lambda db, task, ctx: None)
    monkeypatch.setattr(executor, "_stage_chunks", lambda db, task, document, chunks: len(chunks))
    task = SimpleNamespace(id="t1", total_pages=0, next_page=1, chunks_staged=0, stage="")
    doc = SimpleNamespace(id="d1", filename=pdf_path.name, title="T", page_count=None, stage="", sap_release=None, release_checked_at=None)
    tracker = IngestionPerfTracker(pipeline="queue", document_ref=privacy_fingerprint(pdf_path.name))
    with bind_tracker(tracker):
        executor._process_pdf(None, task, doc, pdf_path, executor.TaskContext("w1"))
    summary = tracker.finalize("completed")
    assert summary["pdf_open_count"] == 1
    assert summary["pages_processed"] == 6

    # Exception closes reader cleanly
    with pytest.raises(RuntimeError):
        with de.open_knowledge_pdf_reader(pdf_path) as err_reader:
            raise RuntimeError("boom")
    assert err_reader._doc is None


def test_metadata_cache_reuses_and_isolates_threads(monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_PHASE3_METADATA_CACHE_ENABLED", True)

    # Known SAP_DOC_METADATA entry caches full doc_info
    with bind_document_metadata_cache("SAP CC.pdf", "hash0", "doc0"):
        k1 = DocumentService.get_document_info("SAP CC.pdf", "FI-CA")
        k2 = DocumentService.get_document_info("SAP CC.pdf", "SOM")
        assert k1 == k2 and k1["module"] == "CC / BRIM"

    # Unknown filename caches document-level title/filename while preserving per-page sample_text classification
    with bind_document_metadata_cache("custom_brim_guide.pdf", "hash1", "doc1"):
        a = DocumentService.get_document_info("custom_brim_guide.pdf", "FI-CA DFKKOP")
        b = DocumentService.get_document_info("custom_brim_guide.pdf", "SOM order")
        assert a["title"] == b["title"] == "Custom Brim Guide"
        assert a["module"] == "FI-CA / BRIM"
        assert b["module"] == "SOM / BRIM"

    # Different document invalidates
    with bind_document_metadata_cache("other_cc_guide.pdf", "hash2", "doc2"):
        c = DocumentService.get_document_info("other_cc_guide.pdf", "Convergent Charging")
        assert c["module"] == "CC / BRIM"

    # Thread isolation check
    results = {}
    def worker_fn(name, expected_mod):
        with bind_document_metadata_cache(name, "h", name):
            results[name] = DocumentService.get_document_info(name, "")["module"]
            assert results[name] == expected_mod

    t1 = threading.Thread(target=worker_fn, args=("som_doc.pdf", "SOM / BRIM"))
    t2 = threading.Thread(target=worker_fn, args=("fica_doc.pdf", "FI-CA / BRIM"))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert results == {"som_doc.pdf": "SOM / BRIM", "fica_doc.pdf": "FI-CA / BRIM"}


def test_incremental_ingestion_decisions_and_both_pipelines(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENTS_DIR", tmp_path)
    monkeypatch.setattr(settings, "INGESTION_PHASE3_INCREMENTAL_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_PHASE3_PDF_REUSE_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_PHASE3_METADATA_CACHE_ENABLED", True)
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    monkeypatch.setattr(kcw.classification_worker, "enqueue", lambda doc_id: True)

    dim = settings.EMBEDDING_DIM
    monkeypatch.setattr(embedding_service, "embed_batch", lambda texts: [[1.0] + [0.0] * (dim - 1) for _ in texts])

    unique = uuid.uuid4().hex[:8]
    fname = f"inc_test_{unique}.pdf"
    pdf_path = _make_sap_pdf(tmp_path / fname, pages=3)

    with SessionLocal() as db:
        try:
            # 1. First ingestion via legacy run_ingestion
            res1 = run_ingestion(db)
            assert any(r["filename"] == fname and r["status"] == "ingested" for r in res1)
            doc = db.query(Document).filter(Document.filename == fname).one()
            assert doc.status == "completed"
            assert doc.version == current_processing_signature()

            # 2. Unchanged -> skipped in both pipelines
            needs, reason, _ = evaluate_document_ingestion(db, doc, disk_path=pdf_path, force=False)
            assert needs is False and reason == "already_up_to_date"
            res2 = run_ingestion(db)
            assert any(r["filename"] == fname and r["status"] == "skipped" for r in res2)
            assert tq.select_target_documents(db, [doc.id], force=False) == []

            # 3. Failed document with existing chunks -> NEVER skipped
            doc.status = "failed"
            db.commit()
            needs, reason, _ = evaluate_document_ingestion(db, doc, disk_path=pdf_path, force=False)
            assert needs is True and reason == "status_failed"
            assert len(tq.select_target_documents(db, [doc.id], force=False)) == 1

            # Restore completed & test config change
            doc.status = "completed"
            doc.version = "p3:0000000000000000"
            db.commit()
            needs, reason, _ = evaluate_document_ingestion(db, doc, disk_path=pdf_path, force=False)
            assert needs is True and reason == "config_changed"

            # 4. Force reprocessing on unchanged valid doc
            doc.version = current_processing_signature()
            db.commit()
            needs, reason, _ = evaluate_document_ingestion(db, doc, disk_path=pdf_path, force=True)
            assert needs is True and reason == "forced"
            res_force = run_ingestion(db, force=True)
            assert any(r["filename"] == fname and r["status"] == "ingested" for r in res_force)

            # 5. Modified file on disk -> reprocessed
            _make_sap_pdf(pdf_path, pages=4)
            needs, reason, new_hash = evaluate_document_ingestion(db, doc, disk_path=pdf_path, force=False)
            assert needs is True and reason == "content_changed" and new_hash != doc.file_hash
            res_mod = run_ingestion(db)
            assert any(r["filename"] == fname and r["status"] == "ingested" and r["page_count"] == 4 for r in res_mod)

            # 6. Simultaneous enqueue never creates duplicate tasks
            doc.status = "pending"
            db.commit()
            job1, added1, _ = tq.enqueue(db, document_ids=[doc.id], force=False, dedicated=True)
            job2, added2, _ = tq.enqueue(db, document_ids=[doc.id], force=False, dedicated=True)
            assert added1 == 1 and added2 == 0
            tq.cancel_job(db)
            db.query(IngestionTask).filter(IngestionTask.document_id == doc.id).delete(synchronize_session=False)
            db.query(IngestionJob).filter(IngestionJob.id.in_([job1.id, job2.id])).delete(synchronize_session=False)
            db.commit()
        finally:
            doc = db.query(Document).filter(Document.filename == fname).first()
            if doc:
                db.query(IngestionStagedChunk).filter(IngestionStagedChunk.document_id == doc.id).delete(synchronize_session=False)
                db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).delete(synchronize_session=False)
                db.query(IngestionTask).filter(IngestionTask.document_id == doc.id).delete(synchronize_session=False)
                db.delete(doc)
                db.commit()

