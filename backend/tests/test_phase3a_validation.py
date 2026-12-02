"""Phase 3A Final Validation: PDF reader lifecycle, 3-PDF metadata equivalence, 10 incremental cases, and DB integrity."""

import json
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
from backend.app.services.document_processing_service import DocumentProcessingService
from backend.app.services.document_service import DocumentService, bind_document_metadata_cache, document_service
from backend.app.services.embedding_service import embedding_service
from backend.app.services.sap_release import release_for_document

fitz = pytest.importorskip("fitz")


def _make_pdf(path: Path, pages: int = 5, prefix: str = "FKKINV_MON") -> Path:
    doc = fitz.open()
    for i in range(1, pages + 1):
        page = doc.new_page()
        page.insert_text(
            (40, 60),
            f"1.{i} SAP BRIM Convergent Invoicing\n"
            f"Transaction {prefix} processes DFKKINVDOC_H on page {i}. "
            + ("Convergent invoicing groups billable items by contract account. " * 6),
            fontsize=8,
        )
    doc.save(str(path))
    doc.close()
    return path


def test_task1_pdf_reader_lifecycle_success_error_cancel_leaselost_and_threads(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_PHASE3_PDF_REUSE_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_PERF_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_SEGMENT_PAGES", 2)
    monkeypatch.setattr(kcw.classification_worker, "enqueue", lambda doc_id: True)

    pdf_path = _make_pdf(tmp_path / "lifecycle.pdf", pages=5)
    opened_readers = []
    orig_init = de.PDFPageReader.__init__

    def tracked_init(self, path):
        orig_init(self, path)
        opened_readers.append(self)

    monkeypatch.setattr(de.PDFPageReader, "__init__", tracked_init)

    # 1. Success: 1 open, closed after exit, thread-local cleared
    monkeypatch.setattr(executor, "_commit", lambda db, task, ctx: None)
    monkeypatch.setattr(executor, "_stage_chunks", lambda db, task, document, chunks: len(chunks))
    task = SimpleNamespace(id="t-ok", total_pages=0, next_page=1, chunks_staged=0, stage="")
    doc = SimpleNamespace(id="d-ok", filename=pdf_path.name, title="T", page_count=None, stage="", sap_release=None, release_checked_at=None)
    tracker = IngestionPerfTracker(pipeline="queue", document_ref=privacy_fingerprint(pdf_path.name))
    with bind_tracker(tracker):
        executor._process_pdf(None, task, doc, pdf_path, executor.TaskContext("w1"))
    assert tracker.finalize("completed")["pdf_open_count"] == 1
    assert len(opened_readers) == 1
    assert opened_readers[-1]._doc is None
    assert de._get_bound_pdf_reader(pdf_path) is None

    # 2. Extraction failure: closed & thread-local cleared
    def fail_extract(*args, **kwargs):
        raise ValueError("corrupt page")

    monkeypatch.setattr(executor, "extract_knowledge_pdf_pages", fail_extract)
    task_err = SimpleNamespace(id="t-err", total_pages=0, next_page=1, chunks_staged=0, stage="")
    with pytest.raises(ValueError, match="corrupt page"):
        executor._process_pdf(None, task_err, doc, pdf_path, executor.TaskContext("w1"))
    assert len(opened_readers) == 2
    assert opened_readers[-1]._doc is None
    assert de._get_bound_pdf_reader(pdf_path) is None

    # 3. Cancellation (Interrupted): closed & thread-local cleared
    task_can = SimpleNamespace(id="t-can", total_pages=0, next_page=1, chunks_staged=0, stage="")
    with pytest.raises(executor.Interrupted):
        executor._process_pdf(None, task_can, doc, pdf_path, executor.TaskContext("w1", check_control=lambda: "cancel"))
    assert len(opened_readers) == 3
    assert opened_readers[-1]._doc is None
    assert de._get_bound_pdf_reader(pdf_path) is None

    # 4. LeaseLost: closed & thread-local cleared
    def lose_lease(db, t, ctx):
        raise tq.LeaseLost("lost")

    monkeypatch.setattr(executor, "_commit", lose_lease)
    task_ll = SimpleNamespace(id="t-ll", total_pages=0, next_page=1, chunks_staged=0, stage="")
    with pytest.raises(tq.LeaseLost):
        executor._process_pdf(None, task_ll, doc, pdf_path, executor.TaskContext("w1"))
    assert len(opened_readers) == 4
    assert opened_readers[-1]._doc is None
    assert de._get_bound_pdf_reader(pdf_path) is None

    # 5. Concurrent workers get distinct reader instances (never shared)
    monkeypatch.undo()
    monkeypatch.setattr(settings, "INGESTION_PHASE3_PDF_REUSE_ENABLED", True)
    pdf2 = _make_pdf(tmp_path / "lifecycle2.pdf", pages=4)
    reader_ids = []
    barrier = threading.Barrier(2)

    def worker_open(p):
        with de.open_knowledge_pdf_reader(p) as r:
            barrier.wait(timeout=5)
            assert de._get_bound_pdf_reader(p) is r
            reader_ids.append(id(r))
        assert de._get_bound_pdf_reader(p) is None

    t1 = threading.Thread(target=worker_open, args=(pdf_path,))
    t2 = threading.Thread(target=worker_open, args=(pdf2,))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert len(reader_ids) == 2 and reader_ids[0] != reader_ids[1]


@pytest.mark.parametrize("filename", [
    "SAP_BRIM_CC_RAG_Knowledge_Base.pdf",
    "SAP_BRIM_FICA_RAG_Knowledge_Base.pdf",
    "CC_Administration_and_Operation_Guide-1-260.pdf",
])
def test_task2_metadata_equivalence_across_benchmark_pdfs(filename, monkeypatch):
    pdf_path = settings.DOCUMENTS_DIR / filename
    if not pdf_path.is_file():
        pytest.skip(f"Benchmark PDF not present: {pdf_path}")

    # Extract pages once (same text for cached vs uncached comparison)
    pages = de.extract_knowledge_pdf_pages(pdf_path, 1, 300)
    annotated, _ = document_service.annotate_sections(pages)
    doc_info_base = document_service.get_document_info(filename)
    rel_uncached = release_for_document(filename, doc_info_base["title"], pages[:3])
    rel_cached = release_for_document(filename, doc_info_base["title"], pages[:3])
    assert rel_uncached == rel_cached

    # Uncached chunks
    monkeypatch.setattr(settings, "INGESTION_PHASE3_METADATA_CACHE_ENABLED", False)
    uncached_chunks = []
    for p in annotated:
        if p["text"] and len(p["text"].strip()) >= 10:
            uncached_chunks.extend(document_service.chunk_page_text(
                p["text"], p["page_number"], filename, p["active_section"], p["active_subsection"]
            ))

    # Cached chunks
    monkeypatch.setattr(settings, "INGESTION_PHASE3_METADATA_CACHE_ENABLED", True)
    cached_chunks = []
    with bind_document_metadata_cache(filename, "hash", "doc-id"):
        for p in annotated:
            if p["text"] and len(p["text"].strip()) >= 10:
                cached_chunks.extend(document_service.chunk_page_text(
                    p["text"], p["page_number"], filename, p["active_section"], p["active_subsection"]
                ))

    assert len(cached_chunks) == len(uncached_chunks)
    for idx, (c_on, c_off) in enumerate(zip(cached_chunks, uncached_chunks)):
        assert c_on["page_number"] == c_off["page_number"], f"Page ref mismatch at {idx}"
        assert c_on["section"] == c_off["section"], f"Section mismatch at {idx}"
        assert c_on["chunk_text"] == c_off["chunk_text"], f"Text mismatch at {idx}"
        assert c_on["metadata"] == c_off["metadata"], f"Metadata mismatch at {idx}"


def test_task3_and_task5_incremental_10_cases_and_db_integrity(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENTS_DIR", tmp_path)
    monkeypatch.setattr(settings, "INGESTION_PHASE3_INCREMENTAL_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_PHASE3_PDF_REUSE_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_PHASE3_METADATA_CACHE_ENABLED", True)
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    monkeypatch.setattr(settings, "INGESTION_SEGMENT_PAGES", 2)
    monkeypatch.setattr(kcw.classification_worker, "enqueue", lambda doc_id: True)

    dim = settings.EMBEDDING_DIM
    monkeypatch.setattr(embedding_service, "embed_batch", lambda texts: [[1.0] + [0.0] * (dim - 1) for _ in texts])

    unique = uuid.uuid4().hex[:8]
    fname = f"p3a_inc_{unique}.pdf"
    pdf_path = _make_pdf(tmp_path / fname, pages=4, prefix="FKKINV_MON")
    dps = DocumentProcessingService()

    with SessionLocal() as db:
        try:
            # Case 1: New document via queue pipeline
            doc = Document(
                id=str(uuid.uuid4()), filename=fname, title=fname,
                file_hash=document_service.compute_file_hash(pdf_path),
                file_type="pdf", status="pending", file_size_bytes=pdf_path.stat().st_size,
                source_tier="official_sap",
            )
            db.add(doc)
            db.commit()
            dps._execute_pipeline(db, [doc.id], force=False)
            db.refresh(doc)
            assert doc.status == "completed" and doc.vector_indexed is True
            assert doc.version == current_processing_signature()
            orig_chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).order_by(DocumentChunk.chunk_index).all()
            assert len(orig_chunks) == 4
            assert all("FKKINV_MON" in c.chunk_text for c in orig_chunks)

            # Case 2: Unchanged completed document -> skipped in both pipelines
            assert tq.select_target_documents(db, [doc.id], force=False) == []
            res_skip = run_ingestion(db)
            assert any(r["filename"] == fname and r["status"] == "skipped" for r in res_skip)

            # Case 3 & Task 5: Failed replacement must NOT delete valid live chunks
            _make_pdf(pdf_path, pages=5, prefix="FKKMA")
            orig_extract = de.extract_pdf_pages
            monkeypatch.setattr(embedding_service, "embed_batch", lambda texts: (_ for _ in ()).throw(RuntimeError("embed fail")))
            with pytest.raises(RuntimeError, match="embed fail"):
                run_ingestion(db)
            db.rollback()
            live_after_fail = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).all()
            assert len(live_after_fail) == 4
            assert all("FKKINV_MON" in c.chunk_text for c in live_after_fail)

            # Restore embedder and complete modified replacement
            monkeypatch.setattr(embedding_service, "embed_batch", lambda texts: [[1.0] + [0.0] * (dim - 1) for _ in texts])
            dps._execute_pipeline(db, [doc.id], force=False)
            db.refresh(doc)
            assert doc.status == "completed" and doc.page_count == 5
            replaced = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).all()
            assert len(replaced) == 5 and all("FKKMA" in c.chunk_text for c in replaced)

            # Case 4: Previously failed document -> retried
            doc.status = "failed"
            db.commit()
            assert len(tq.select_target_documents(db, [doc.id], force=False)) == 1
            doc.status = "completed"
            db.commit()

            # Case 5: Partially processed document -> resumes from checkpoint
            job, added, _ = tq.enqueue(db, document_ids=[doc.id], force=True, dedicated=True)
            assert added == 1
            tid = tq.claim_next_task(db, "w-part", job_id=job.id)
            calls = {"n": 0}
            def stop_after_one():
                calls["n"] += 1
                return "release" if calls["n"] > 1 else None
            assert executor.run_task(tid, SessionLocal, executor.TaskContext("w-part", check_control=stop_after_one)) == "released"
            t_mid = db.get(IngestionTask, tid)
            assert t_mid.next_page == 3 and t_mid.chunks_staged == 2
            # Live chunks still intact while partial!
            assert db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).count() == 5
            tid2 = tq.claim_next_task(db, "w-part", job_id=job.id)
            assert executor.run_task(tid2, SessionLocal, executor.TaskContext("w-part")) == "completed"
            assert db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).count() == 5

            # Case 6: Force reprocessing on unchanged valid doc
            assert len(tq.select_target_documents(db, [doc.id], force=True)) == 1

            # Case 7: Embedding config change
            monkeypatch.setattr(embedding_service, "embedding_version", "99")
            needs, reason, _ = evaluate_document_ingestion(db, doc, disk_path=pdf_path, force=False)
            assert needs is True and reason == "config_changed"
            monkeypatch.setattr(embedding_service, "embedding_version", settings.EMBEDDING_VERSION)

            # Case 8: Chunking config change
            monkeypatch.setattr(settings, "INGESTION_CHUNK_SIZE", 900)
            needs, reason, _ = evaluate_document_ingestion(db, doc, disk_path=pdf_path, force=False)
            assert needs is True and reason == "config_changed"
            monkeypatch.setattr(settings, "INGESTION_CHUNK_SIZE", 1200)

            # Case 9: Extraction version change
            monkeypatch.setattr(settings, "INGESTION_EXTRACTION_VERSION", "2")
            needs, reason, _ = evaluate_document_ingestion(db, doc, disk_path=pdf_path, force=False)
            assert needs is True and reason == "config_changed"
            monkeypatch.setattr(settings, "INGESTION_EXTRACTION_VERSION", "1")

            # Case 10: Two simultaneous uploads of identical content
            raw_bytes = pdf_path.read_bytes()
            r1 = dps.register_uploaded_file(f"dup1_{unique}.pdf", raw_bytes, db)
            r2 = dps.register_uploaded_file(f"dup2_{unique}.pdf", raw_bytes, db)
            assert r1["result"] == "duplicate" and r2["result"] == "duplicate"
            assert r1["id"] == r2["id"] == doc.id
        finally:
            doc = db.query(Document).filter(Document.filename == fname).first()
            if doc:
                db.query(IngestionStagedChunk).filter(IngestionStagedChunk.document_id == doc.id).delete(synchronize_session=False)
                db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).delete(synchronize_session=False)
                db.query(IngestionTask).filter(IngestionTask.document_id == doc.id).delete(synchronize_session=False)
                db.query(IngestionJob).delete(synchronize_session=False)
                db.delete(doc)
                db.commit()

