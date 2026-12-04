"""Persistent ingestion queue: segments and checkpoints, resume, retries, fault isolation, pause/resume/cancel,
lease takeover, duplicate detection, nested folders, the worker, and chat availability during ingestion.

Runs against the throwaway *_test database (conftest). Embeddings are stubbed; files live in a temporary folder.
"""

import threading
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.ingestion import executor as executor_module
from backend.app.ingestion import task_queue as tq
from backend.app.ingestion.executor import TaskContext, run_task
from backend.app.ingestion.paths import safe_relative_folder, resolve_inside_root
from backend.app.ingestion.worker import IngestionWorker, drain_job_inline
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.models.ingestion import IngestionJob, IngestionStagedChunk, IngestionTask, utcnow
from backend.app.services import document_processing_service as dps
from backend.app.services.retrieval_service import RetrievalService

PAGE_TEXT = ("Convergent invoicing creates invoices from billable items in SAP BRIM. "
             "The billing run groups items by contract account and posts to FI-CA. ") * 6


# ----------------------------------------------------------------------------- pure helpers

@pytest.mark.parametrize("raw, expected", [
    ("Billing/SOM/guide.pdf", "Billing/SOM"),
    ("guide.pdf", ""),
    (None, ""),
    ("../../etc/passwd", "etc"),
    ("/abs/path/file.pdf", "abs/path"),
    ("C:\\Users\\me\\docs\\file.pdf", "Users/me/docs"),
    ("a/./b/../c/x.pdf", "a/b/c"),
    ("we<ird>|name/x.pdf", "we_ird__name"),
])
def test_uploaded_folder_paths_are_sanitised_and_stay_relative(raw, expected):
    assert safe_relative_folder(raw) == expected


def test_resolving_a_path_outside_the_knowledge_base_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENTS_DIR", tmp_path)
    with pytest.raises(ValueError):
        resolve_inside_root("../outside.pdf")
    assert resolve_inside_root("a/b.pdf") == (tmp_path / "a" / "b.pdf").resolve()


def test_cost_estimate_ranks_ocr_and_large_pdfs_above_text():
    def doc(name, size_mb, pages=0):
        return SimpleNamespace(filename=name, file_type=name.rsplit(".", 1)[1],
                               file_size_bytes=int(size_mb * 1024 * 1024), page_count=pages)
    text = tq.estimate_cost(doc("notes.txt", 0.01))
    pdf = tq.estimate_cost(doc("guide.pdf", 30, 400))
    image = tq.estimate_cost(doc("scan.png", 5))
    assert text == 1
    assert pdf >= settings.INGESTION_HEAVY_TASK_COST > text
    assert image > text


# ----------------------------------------------------------------------------- database fixtures

def _make_pdf(path, pages):
    import pymupdf as fitz
    document = fitz.open()
    for number in range(1, pages + 1):
        page = document.new_page()
        page.insert_textbox(fitz.Rect(36, 36, 560, 800), f"Page {number}. {PAGE_TEXT}", fontsize=9)
    document.save(str(path))
    document.close()


def _cancel_active_jobs():
    with SessionLocal() as db:
        while tq.active_job(db) is not None:
            tq.cancel_job(db)


@pytest.fixture
def kb(tmp_path, monkeypatch):
    """Temporary knowledge-base folder, stub embeddings, no BRIM classifier, no active job before or after."""
    monkeypatch.setattr(settings, "DOCUMENTS_DIR", tmp_path)
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    monkeypatch.setattr(settings, "INGESTION_SEGMENT_PAGES", 2)
    monkeypatch.setattr(settings, "INGESTION_RETRY_BASE_SECONDS", 30.0)
    dim = settings.EMBEDDING_DIM
    calls = {"embed": 0}

    def fake_embed(texts):
        calls["embed"] += 1
        return [[1.0] + [0.0] * (dim - 1) for _ in texts]

    monkeypatch.setattr(dps.embedding_service, "embed_batch", fake_embed)
    from backend.app.services import knowledge_classification_worker as kcw
    monkeypatch.setattr(kcw.classification_worker, "enqueue", lambda document_id: True)
    _cancel_active_jobs()
    created = []

    def add(name, content=None, pdf_pages=0, folder="", status="pending"):
        relative = f"{folder}/{name}" if folder else name
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if pdf_pages:
            _make_pdf(target, pdf_pages)
        elif content is not None:
            target.write_text(content, encoding="utf-8")
        with SessionLocal() as db:
            doc = Document(filename=name, source_path=relative if folder else None, title=name,
                           file_hash=uuid.uuid4().hex * 2, file_type=name.rsplit(".", 1)[1], status=status,
                           file_size_bytes=target.stat().st_size if target.exists() else 0,
                           source_tier="official_sap")
            db.add(doc)
            db.commit()
            created.append(doc.id)
            return doc.id

    yield SimpleNamespace(add=add, dir=tmp_path, calls=calls, created=created)

    _cancel_active_jobs()
    with SessionLocal() as db:
        job_ids = {row[0] for row in db.query(IngestionTask.job_id).filter(IngestionTask.document_id.in_(created))}
        db.query(Document).filter(Document.id.in_(created)).delete(synchronize_session=False)
        if job_ids:
            db.query(IngestionJob).filter(IngestionJob.id.in_(job_ids)).delete(synchronize_session=False)
        db.commit()


def _enqueue(ids, dedicated=True, force=True):
    with SessionLocal() as db:
        job, added, outcome = tq.enqueue(db, document_ids=ids, force=force, dedicated=dedicated)
        return job.id, added, outcome


def _claim(job_id, worker="w-test"):
    with SessionLocal() as db:
        return tq.claim_next_task(db, worker, heavy=None, job_id=job_id)


def _task(doc_id):
    with SessionLocal() as db:
        return db.query(IngestionTask).filter(IngestionTask.document_id == doc_id).order_by(
            IngestionTask.enqueued_at.desc()).first()


def _doc(doc_id):
    with SessionLocal() as db:
        return db.get(Document, doc_id)


def _chunks(doc_id):
    with SessionLocal() as db:
        return db.query(DocumentChunk).filter(DocumentChunk.document_id == doc_id).order_by(
            DocumentChunk.chunk_index).all()


def _staged(task_id):
    with SessionLocal() as db:
        return db.query(IngestionStagedChunk).filter(IngestionStagedChunk.task_id == task_id).count()


def _ctx(worker="w-test", stop_after_checks=None):
    """Context whose check_control asks the task to stop ("release") from the n-th check on."""
    state = {"checks": 0}

    def check_control():
        state["checks"] += 1
        if stop_after_checks is not None and state["checks"] > stop_after_checks:
            return "release"
        with SessionLocal() as db:
            action = tq.renew_lease(db, task_id_holder["id"], worker)
        return None if action == "run" else action

    task_id_holder = {}
    return TaskContext(worker, check_control=check_control), task_id_holder


# ----------------------------------------------------------------------------- segments, checkpoints, promotion

def test_ingestion_and_chat_reuse_the_same_pinned_profile_encoder(kb, monkeypatch, cached_encoder_check):
    import importlib
    from backend.app.services import embedding_model_loader as loader
    from backend.app.services.embedding_profiles import get_profile
    from backend.app.services.embedding_service import EmbeddingService
    from backend.app.models.chunk_embedding import ChunkEmbedding

    calls = []
    profile = get_profile("bge_m3")

    class Encoder:
        def encode(self, texts, **kwargs):
            return np.ones((len(texts), profile.dimensions), dtype=np.float32)

    def construct(*args, **kwargs):
        calls.append(kwargs)
        return loader.load_sentence_transformer(*args, **kwargs) if cached_encoder_check else Encoder()

    monkeypatch.setattr(loader, "_runtimes", {})
    monkeypatch.setattr(importlib.import_module("backend.app.services.embedding_service"),
                        "load_sentence_transformer", construct)
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "bge_m3")
    if cached_encoder_check:
        # The ordinary queue fixture stubs legacy vectors; opt-in verification
        # exercises both real legacy and real pinned sidecar encoding instead.
        monkeypatch.setattr(dps.embedding_service, "embed_batch", EmbeddingService().embed_batch)
    query = EmbeddingService().embed_profile_batch("bge_m3", ["SAP BRIM invoicing"], query=True)
    assert len(query[0]) == profile.dimensions
    text = PAGE_TEXT + f" Unique encoder lifecycle {'real' if cached_encoder_check else 'synthetic'} verification."
    doc_id = kb.add("encoder-lifecycle.txt", content=text)
    job_id, added, _ = _enqueue([doc_id])
    assert added == 1
    task_id = _claim(job_id)
    ctx, holder = _ctx()
    holder["id"] = task_id
    assert run_task(task_id, SessionLocal, ctx) == "completed"
    chunks = _chunks(doc_id)
    assert chunks
    with SessionLocal() as db:
        rows = db.query(ChunkEmbedding).filter(ChunkEmbedding.chunk_id.in_([c.id for c in chunks])).all()
        assert len(rows) == len(chunks)
        assert all(row.model_revision == profile.revision and row.dimensions == 1024 for row in rows)
        by_id = {chunk.id: chunk for chunk in chunks}
        for row in rows:
            expected = EmbeddingService().embed_profile_batch("bge_m3", [by_id[row.chunk_id].chunk_text])[0]
            assert np.allclose(row.embedding, expected, atol=1e-6)
    assert sum(call.get("revision") == profile.revision for call in calls) == 1
    assert len(calls) == (2 if cached_encoder_check else 1)


def test_large_pdf_resumes_from_its_checkpoint_and_is_invisible_until_complete(kb, monkeypatch):
    doc_id = kb.add("big-guide.pdf", pdf_pages=5)
    ranges = []
    real_extract = executor_module.extract_knowledge_pdf_pages
    monkeypatch.setattr(executor_module, "extract_knowledge_pdf_pages",
                        lambda path, first, last: ranges.append((first, last)) or real_extract(path, first, last))
    job_id, added, _ = _enqueue([doc_id])
    assert added == 1

    # First run: stops ("release", e.g. worker shutdown) after the first segment.
    task_id = _claim(job_id)
    ctx, holder = _ctx(stop_after_checks=1)
    holder["id"] = task_id
    assert run_task(task_id, SessionLocal, ctx) == "released"

    task = _task(doc_id)
    assert (task.status, task.next_page, task.total_pages) == ("queued", 3, 5)
    assert task.attempts == 0  # stopping on request does not use up an attempt
    assert task.chunks_staged > 0 and _staged(task_id) == task.chunks_staged
    assert _chunks(doc_id) == []  # nothing visible to retrieval yet
    assert _doc(doc_id).status == "pending"

    # Second run continues at page 3 and promotes everything.
    task_id_2 = _claim(job_id)
    assert task_id_2 == task_id
    ctx, holder = _ctx()
    holder["id"] = task_id
    assert run_task(task_id, SessionLocal, ctx) == "completed"

    assert ranges == [(1, 2), (3, 4), (5, 5)]  # pages 1-2 were not extracted again
    chunks = _chunks(doc_id)
    assert sorted({c.page_number for c in chunks}) == [1, 2, 3, 4, 5]
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert _staged(task_id) == 0
    document = _doc(doc_id)
    assert (document.status, document.vector_indexed, document.page_count) == ("completed", True, 5)
    task = _task(doc_id)
    assert task.status == "completed" and task.chunks_indexed == len(chunks)


def test_reprocessing_keeps_the_previous_chunks_live_until_the_new_version_is_complete(kb):
    doc_id = kb.add("live.pdf", pdf_pages=4)
    job_id, _, _ = _enqueue([doc_id])
    drain_job_inline(job_id)
    old_ids = {c.id for c in _chunks(doc_id)}
    assert old_ids

    job_id, _, _ = _enqueue([doc_id])
    task_id = _claim(job_id)
    ctx, holder = _ctx(stop_after_checks=1)
    holder["id"] = task_id
    run_task(task_id, SessionLocal, ctx)
    assert {c.id for c in _chunks(doc_id)} == old_ids  # still answering from the old version
    assert _doc(doc_id).status == "completed"

    drain_job_inline(job_id)
    new_ids = {c.id for c in _chunks(doc_id)}
    assert new_ids and not (new_ids & old_ids)


# ----------------------------------------------------------------------------- retries and fault isolation

def test_transient_failure_is_retried_with_backoff_then_succeeds(kb, monkeypatch):
    doc_id = kb.add("flaky.txt", PAGE_TEXT)
    real = dps.embedding_service.embed_batch
    state = {"failed": False}

    def flaky(texts):
        if not state["failed"]:
            state["failed"] = True
            raise RuntimeError("model server hiccup")
        return real(texts)

    monkeypatch.setattr(dps.embedding_service, "embed_batch", flaky)
    job_id, _, _ = _enqueue([doc_id])
    task_id = _claim(job_id)
    ctx, holder = _ctx()
    holder["id"] = task_id
    assert run_task(task_id, SessionLocal, ctx) == "retry"

    task = _task(doc_id)
    assert task.status == "retry_wait" and task.error_code == "PROCESSING_ERROR"
    assert task.next_attempt_at > utcnow() + timedelta(seconds=20)  # exponential backoff, base 30 s
    assert _claim(job_id) is None  # not before the backoff

    with SessionLocal() as db:
        db.query(IngestionTask).filter(IngestionTask.id == task_id).update({"next_attempt_at": utcnow()})
        db.commit()
    assert _claim(job_id) == task_id
    ctx, holder = _ctx()
    holder["id"] = task_id
    assert run_task(task_id, SessionLocal, ctx) == "completed"
    assert _task(doc_id).attempts == 2


def test_permanent_failure_fails_at_once_and_does_not_stop_the_other_documents(kb):
    good = kb.add("good.txt", PAGE_TEXT)
    empty = kb.add("empty.txt", "   ")
    missing = kb.add("missing.txt")  # no file on disk
    job_id, added, _ = _enqueue([good, empty, missing])
    assert added == 3
    drain_job_inline(job_id)

    assert _doc(good).status == "completed"
    for doc_id, code in ((empty, "NO_READABLE_TEXT"), (missing, "FILE_MISSING")):
        task = _task(doc_id)
        assert (task.status, task.error_code, task.attempts) == ("failed", code, 1)
        document = _doc(doc_id)
        assert (document.status, document.error_message) == ("failed", "DOCUMENT_PROCESSING_FAILED")
    with SessionLocal() as db:
        assert db.get(IngestionJob, job_id).status == "completed"


def test_a_task_abandoned_by_a_crashed_worker_is_taken_over_then_failed_after_max_attempts(kb):
    doc_id = kb.add("crashy.txt", PAGE_TEXT)
    job_id, _, _ = _enqueue([doc_id])
    with SessionLocal() as db:
        db.query(IngestionTask).filter(IngestionTask.document_id == doc_id).update({"max_attempts": 2})
        db.commit()

    for attempt in (1, 2):
        task_id = _claim(job_id, worker=f"dead-{attempt}")
        assert task_id is not None
        with SessionLocal() as db:  # the worker died: its lease runs out
            db.query(IngestionTask).filter(IngestionTask.id == task_id).update(
                {"lease_expires_at": utcnow() - timedelta(seconds=1)})
            db.commit()
        assert _task(doc_id).attempts == attempt

    assert _claim(job_id, worker="survivor") is None
    task = _task(doc_id)
    assert (task.status, task.error_code) == ("failed", "WORKER_LOST")
    assert _doc(doc_id).status == "failed"


def test_a_live_lease_is_never_claimed_twice(kb):
    doc_id = kb.add("solo.txt", PAGE_TEXT)
    job_id, _, _ = _enqueue([doc_id])
    assert _claim(job_id, worker="a") is not None
    assert _claim(job_id, worker="b") is None
    with SessionLocal() as db:
        assert tq.renew_lease(db, _task(doc_id).id, "b") == "lost"


# ----------------------------------------------------------------------------- queue control

def test_pause_resume_and_cancel(kb):
    first = kb.add("one.txt", PAGE_TEXT)
    second = kb.add("two.txt", PAGE_TEXT + " second")
    previously_indexed = kb.add("three.txt", PAGE_TEXT + " third")
    drain_job_inline(_enqueue([previously_indexed])[0])
    assert _doc(previously_indexed).status == "completed"

    job_id, added, outcome = _enqueue([first, second, previously_indexed], dedicated=False)
    assert (added, outcome) == (3, "started")
    assert _doc(previously_indexed).status == "completed"  # still searchable while queued again

    running = _claim(job_id)
    with SessionLocal() as db:
        assert tq.pause_job(db).status == "paused"
        snapshot = tq.progress_snapshot(db)
    assert snapshot["is_paused"] and snapshot["job_status"] == "paused" and not snapshot["is_processing"]
    assert _claim(job_id) is None  # nothing new starts while paused
    with SessionLocal() as db:
        assert tq.renew_lease(db, running, "w-test") == "pause"  # the running one stops at its next segment
        tq.release_task(db, running, "w-test", "pause")
    assert _task(_task_doc(running)).stage.startswith("Paused")

    with SessionLocal() as db:
        assert tq.resume_job(db).status == "running"
    assert _claim(job_id) is not None

    with SessionLocal() as db:
        assert tq.cancel_job(db).status == "cancelled"
    statuses = {doc: _task(doc).status for doc in (first, second, previously_indexed)}
    assert list(statuses.values()).count("cancelled") == 2  # the waiting ones at once; the running one at its boundary
    assert _doc(previously_indexed).status == "completed"
    assert len(_chunks(previously_indexed)) > 0


def _task_doc(task_id):
    with SessionLocal() as db:
        return db.get(IngestionTask, task_id).document_id


def test_a_document_is_never_queued_twice(kb):
    doc_id = kb.add("once.txt", PAGE_TEXT)
    job_id, added, _ = _enqueue([doc_id], dedicated=False)
    assert added == 1
    again_job, added_again, outcome = _enqueue([doc_id], dedicated=False)
    assert (again_job, added_again, outcome) == (job_id, 0, "already_running")


# ----------------------------------------------------------------------------- the worker

def test_worker_processes_a_mixed_batch_with_controlled_concurrency(kb, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_POLL_SECONDS", 0.2)
    monkeypatch.setattr(settings, "INGESTION_HEAVY_TASK_COST", 2)
    ids = [kb.add(f"batch-{i}.txt", PAGE_TEXT + f" document {i}") for i in range(4)]
    ids.append(kb.add("batch-big.pdf", pdf_pages=5))
    ids.append(kb.add("batch-bad.txt", " "))
    concurrent = {"now": 0, "max": 0}
    lock = threading.Lock()
    real_run = run_task

    def counting_run(*args, **kwargs):
        with lock:
            concurrent["now"] += 1
            concurrent["max"] = max(concurrent["max"], concurrent["now"])
        try:
            return real_run(*args, **kwargs)
        finally:
            with lock:
                concurrent["now"] -= 1

    from backend.app.ingestion import worker as worker_module
    monkeypatch.setattr(worker_module, "run_task", counting_run)
    job_id, added, _ = _enqueue(ids, dedicated=False)
    assert added == len(ids)

    worker = IngestionWorker(mode="external", concurrency=2, on_index_changed=lambda: None)
    worker.start()
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            with SessionLocal() as db:
                if db.get(IngestionJob, job_id).status == "completed":
                    break
            time.sleep(0.3)
    finally:
        worker.stop(timeout=10)

    with SessionLocal() as db:
        assert db.get(IngestionJob, job_id).status == "completed"
        snapshot = tq.progress_snapshot(db)
    assert concurrent["max"] <= 2
    assert [_doc(i).status for i in ids] == ["completed"] * 5 + ["failed"]
    assert snapshot["completed_count"] == 5 and snapshot["failed_count"] == 1
    assert snapshot["summary"]["documents_processed"] == 6
    assert snapshot["overall_progress_pct"] == 100


def test_worker_shutdown_returns_running_work_to_the_queue_with_its_checkpoint(kb, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_POLL_SECONDS", 0.2)
    doc_id = kb.add("shutdown.pdf", pdf_pages=6)
    started = threading.Event()
    real_extract = executor_module.extract_knowledge_pdf_pages

    def slow_extract(path, first, last):
        started.set()
        time.sleep(0.5)
        return real_extract(path, first, last)

    monkeypatch.setattr(executor_module, "extract_knowledge_pdf_pages", slow_extract)
    _enqueue([doc_id], dedicated=False)
    worker = IngestionWorker(mode="external", concurrency=1, on_index_changed=lambda: None)
    worker.start()
    assert started.wait(30)
    worker.stop(timeout=20)

    task = _task(doc_id)
    assert task.status == "queued" and 1 < task.next_page <= 7 or task.status == "completed"
    if task.status == "queued":
        assert _staged(task.id) == task.chunks_staged and _chunks(doc_id) == []


# ----------------------------------------------------------------------------- uploads, folders, duplicates

@pytest.fixture
def client():
    from backend.app.api.documents import authenticate_document_operator
    from backend.app.main import app
    app.dependency_overrides[authenticate_document_operator] = lambda: SimpleNamespace(id="test-admin", is_admin=True)
    yield TestClient(app)
    app.dependency_overrides.pop(authenticate_document_operator, None)


def test_folder_upload_keeps_structure_and_skips_duplicate_content(kb, client):
    unique = uuid.uuid4().hex
    content = f"SAP BRIM subscription order management guide {unique}".encode()
    response = client.post(
        "/api/documents/upload",
        files=[("files", ("guide.txt", content, "text/plain")),
               ("files", ("copy-of-guide.txt", content, "text/plain")),
               ("files", ("other.md", f"# Billing {unique}".encode(), "text/markdown"))],
        data={"relative_paths": ["Kit/SOM/guide.txt", "Kit/Backup/copy-of-guide.txt", "Kit/other.md"]},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    kb.created.extend(d["id"] for d in body["documents"])
    assert body["registered_count"] == 2 and body["duplicate_count"] == 1
    assert body["duplicates"][0]["existing_filename"] == "guide.txt"
    folders = {d["filename"]: d["folder"] for d in body["documents"]}
    assert folders == {"guide.txt": "Kit/SOM", "other.md": "Kit"}
    assert (kb.dir / "Kit" / "SOM" / "guide.txt").read_bytes() == content
    assert not (kb.dir / "Kit" / "Backup").exists()

    guide_id = next(d["id"] for d in body["documents"] if d["filename"] == "guide.txt")
    dps.document_processing_service._execute_pipeline(SessionLocal(), [guide_id], True)
    assert _doc(guide_id).status == "completed"  # the nested file was found and indexed

    deleted = client.delete(f"/api/documents/{guide_id}").json()
    assert deleted["file_deleted_from_disk"] is True


def test_upload_rejects_more_files_than_one_request_may_carry(client, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_MAX_FILES_PER_REQUEST", 2)
    files = [("files", (f"f{i}.txt", b"text", "text/plain")) for i in range(3)]
    response = client.post("/api/documents/upload", files=files)
    assert response.status_code == 413 and response.json()["detail"] == "UPLOAD_TOO_MANY_FILES"


def test_upload_config_reports_the_batch_limits(client):
    body = client.get("/api/documents/upload-config").json()
    assert body["max_files_per_request"] == settings.UPLOAD_MAX_FILES_PER_REQUEST
    assert body["max_request_bytes"] == settings.MAX_TOTAL_UPLOAD_BYTES
    assert ".pdf" in body["allowed_extensions"]


def test_disk_scan_registers_nested_files_and_skips_copies(kb):
    unique = uuid.uuid4().hex
    (kb.dir / "Area" / "Deep").mkdir(parents=True)
    (kb.dir / "Area" / "Deep" / f"nested-{unique}.txt").write_text(f"{PAGE_TEXT} {unique}", encoding="utf-8")
    (kb.dir / "Area" / f"copy-{unique}.txt").write_text(f"{PAGE_TEXT} {unique}", encoding="utf-8")
    service = dps.DocumentProcessingService()
    with SessionLocal() as db:
        assert service.sync_disk_documents_with_db(db) == 1
        rows = db.query(Document).filter(Document.filename.in_(
            [f"nested-{unique}.txt", f"copy-{unique}.txt"])).all()
        kb.created.extend(r.id for r in rows)
    assert len(rows) == 1
    assert rows[0].source_path in (f"Area/Deep/nested-{unique}.txt", f"Area/copy-{unique}.txt")
    with SessionLocal() as db:
        assert service.sync_disk_documents_with_db(db) == 0  # the copy is remembered, not re-hashed into a row


# ----------------------------------------------------------------------------- chat availability

class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def order_by(self, *_args):
        return self

    def count(self):
        return len(self.rows)

    def all(self):
        return list(self.rows)


class _Session:
    def __init__(self, chunks):
        self.chunks = chunks
        self.count_queries = 0

    def query(self, *cols):
        if cols[0] is DocumentChunk:
            self.count_queries += 1
            return _Rows(self.chunks)
        return _Rows([(c.document_id, ["all"] if cols[1].key == "allowed_groups" else None)
                      for c in self.chunks])


def _chunk(i):
    return SimpleNamespace(id=f"c{i}", document_id="d1", document_name="g.pdf", page_number=1, section=None,
                           chunk_text=f"billing text {i}", embedding=np.ones(settings.EMBEDDING_DIM).tolist(),
                           insertion_order=i, embedding_model="m", embedding_version="v")


def test_queries_keep_the_current_index_while_new_chunks_are_indexed_in_the_background(monkeypatch):
    service = RetrievalService()
    session = _Session([_chunk(0)])
    first = service._get_cache(session)
    assert len(first[0]) == 1

    refreshes = []
    monkeypatch.setattr(service, "schedule_index_refresh", lambda: refreshes.append(1))
    session.chunks.append(_chunk(1))  # the ingestion worker promoted a document
    service._cache_checked_at = 0.0  # validation interval elapsed
    stale = service._get_cache(session)
    assert stale[0] is first[0]  # answered from the current index, no rebuild inside the request
    assert refreshes == [1]

    rebuilt = service._get_cache(session, force_rebuild=True)  # what the background refresh runs
    assert len(rebuilt[0]) == 2
    assert service._get_cache(session)[0] is rebuilt[0]


def test_hard_invalidation_still_drops_the_index_at_once():
    service = RetrievalService()
    session = _Session([_chunk(0)])
    service._get_cache(session)
    session.chunks.clear()
    service.invalidate_cache()
    assert service._get_cache(session)[0] == []  # deletions never serve the old index


def test_a_rebuild_started_before_an_invalidation_is_not_installed():
    service = RetrievalService()
    session = _Session([_chunk(0)])
    generation = service._cache_generation
    service.invalidate_cache()
    result = service._build_cache(session, (1, None), generation)
    assert len(result[0]) == 1 and service._cache_chunks is None


# ----------------------------------------------------------------------------- review regressions (2026-11-26)

def _expire_lease(task_id):
    with SessionLocal() as db:
        db.query(IngestionTask).filter(IngestionTask.id == task_id).update(
            {"lease_expires_at": utcnow() - timedelta(seconds=1)})
        db.commit()


def test_a_dead_workers_task_in_a_cancelled_job_is_reaped_and_the_document_can_be_queued_again(kb):
    doc_id = kb.add("orphan.txt", PAGE_TEXT)
    job_id, _, _ = _enqueue([doc_id], dedicated=False)
    task_id = _claim(job_id, worker="dead")
    with SessionLocal() as db:
        tq.cancel_job(db)
    assert _task(doc_id).status == "running"  # its worker died before reaching a segment boundary
    _expire_lease(task_id)

    assert _claim(job_id, worker="other") is None  # claiming reaps it
    assert _task(doc_id).status == "cancelled"
    assert _doc(doc_id).status == "pending"
    assert _enqueue([doc_id], dedicated=False)[1] == 1


def test_a_worker_that_lost_its_task_writes_nothing(kb):
    doc_id = kb.add("lost.pdf", pdf_pages=4)
    job_id, _, _ = _enqueue([doc_id])
    task_id = _claim(job_id, worker="slow")
    with SessionLocal() as db:  # its lease ran out and another worker took the task over
        db.query(IngestionTask).filter(IngestionTask.id == task_id).update({"lease_owner": "fast"})
        db.commit()
    ctx = TaskContext("slow")  # never asked to stop at a checkpoint: the write itself must be refused
    assert run_task(task_id, SessionLocal, ctx) == "lost"
    task = _task(doc_id)
    assert (task.status, task.lease_owner, task.next_page, task.chunks_staged) == ("running", "fast", 1, 0)
    assert _staged(task_id) == 0
    with SessionLocal() as db:
        assert tq.record_failure(db, task_id, "PROCESSING_ERROR", permanent=True, worker_id="slow") == "lost"
    assert _task(doc_id).status == "running"


def test_the_job_completes_when_its_last_task_fails_as_worker_lost(kb):
    doc_id = kb.add("poison.txt", PAGE_TEXT)
    job_id, _, _ = _enqueue([doc_id])
    with SessionLocal() as db:
        db.query(IngestionTask).filter(IngestionTask.document_id == doc_id).update({"max_attempts": 1})
        db.commit()
    task_id = _claim(job_id, worker="dead")
    _expire_lease(task_id)
    assert _claim(job_id, worker="next") is None
    with SessionLocal() as db:
        assert db.get(IngestionJob, job_id).status == "completed"


def test_worker_shutdown_returns_its_tasks_without_using_an_attempt(kb):
    doc_id = kb.add("held.txt", PAGE_TEXT)
    job_id, _, _ = _enqueue([doc_id])
    _claim(job_id, worker="stopping")
    with SessionLocal() as db:
        assert tq.release_owned_tasks(db, "stopping") == 1
    task = _task(doc_id)
    assert (task.status, task.attempts, task.lease_owner) == ("queued", 0, None)


def test_pausing_a_job_with_nothing_left_completes_it(kb):
    doc_id = kb.add("quick.txt", PAGE_TEXT)
    job_id, _, _ = _enqueue([doc_id], dedicated=False)
    drain_job_inline(job_id)
    with SessionLocal() as db:
        db.query(IngestionJob).filter(IngestionJob.id == job_id).update({"status": "running"})
        db.commit()
        assert tq.pause_job(db).status == "completed"


def test_uploading_a_failed_documents_file_again_restores_the_missing_file(kb):
    content = f"SAP BRIM restored file {uuid.uuid4().hex}".encode()
    import hashlib
    with SessionLocal() as db:
        doc = Document(filename="gone.txt", source_path="Old/gone.txt", title="gone.txt",
                       file_hash=hashlib.sha256(content).hexdigest(), file_type="txt", status="failed")
        db.add(doc)
        db.commit()
        kb.created.append(doc.id)
        result = dps.DocumentProcessingService().register_uploaded_file("gone.txt", content, db, "New/gone.txt")
    assert result["result"] == "requeued" and result["id"] == doc.id
    assert (kb.dir / "Old" / "gone.txt").read_bytes() == content
    assert _doc(doc.id).status == "pending"


def test_results_computed_across_an_invalidation_are_not_cached(monkeypatch):
    from backend.app.services import retrieval_service as retrieval_module
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    service = RetrievalService()
    session = _Session([_chunk(0)])
    monkeypatch.setattr(retrieval_module.embedding_service, "embed_text",
                        lambda text: [1.0] + [0.0] * (settings.EMBEDDING_DIM - 1))
    real_tokens = service.extract_query_tokens

    def tokens_then_invalidate(query):
        service.invalidate_cache()  # e.g. an admin deletes a document while this query runs
        return real_tokens(query)

    monkeypatch.setattr(service, "extract_query_tokens", tokens_then_invalidate)
    service.hybrid_search(session, "billing text", top_k=3)
    assert service._query_result_cache == {}


def test_permanent_replacement_failure_preserves_previous_chunks(kb):
    doc_id = kb.add("replace_fail.pdf", pdf_pages=3)
    job_id, _, _ = _enqueue([doc_id])
    drain_job_inline(job_id)
    old_ids = {c.id for c in _chunks(doc_id)}
    assert old_ids
    assert _doc(doc_id).status == "completed"

    # Remove the file on disk so replacement hits a permanent FILE_MISSING failure.
    (kb.dir / "replace_fail.pdf").unlink()
    job_id2, _, _ = _enqueue([doc_id])
    task_id = _claim(job_id2)
    ctx, holder = _ctx()
    holder["id"] = task_id
    outcome = run_task(task_id, SessionLocal, ctx)
    assert outcome == "failed"

    assert _task(doc_id).status == "failed"
    assert _task(doc_id).error_code == "FILE_MISSING"
    assert _doc(doc_id).status == "completed"
    assert _doc(doc_id).vector_indexed is True
    assert _doc(doc_id).error_message is None
    assert {c.id for c in _chunks(doc_id)} == old_ids
    with SessionLocal() as db:
        assert db.query(IngestionStagedChunk).filter(IngestionStagedChunk.task_id == task_id).count() == 0
