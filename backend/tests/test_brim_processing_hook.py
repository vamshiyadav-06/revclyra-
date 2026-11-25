"""BRIM knowledge folders, Task 5: background classification worker and the document-processing hook.

Spec §10.5: the hook only enqueues (no database work in the ingestion session) and can never fail ingestion; the
worker uses its own session per attempt, retries with backoff, then records the failure type.
"""

import uuid

import pytest

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.document_category import DocumentCategory
from backend.app.services import document_processing_service as dps
from backend.app.services import knowledge_classification_service as svc
from backend.app.services.knowledge_classification_worker import ClassificationWorker, FullRunActive


class FakeSession:
    instances = []

    def __init__(self):
        self.closed = self.rolled_back = False
        FakeSession.instances.append(self)

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def make_worker(classify, mark_failed=None):
    FakeSession.instances = []
    failures = []
    worker = ClassificationWorker(
        session_factory=FakeSession, backoff=(0.0, 0.0), autostart=False, classify=classify,
        mark_failed=mark_failed or (lambda db, doc_id, error_type, attempts: failures.append((doc_id, error_type, attempts))),
    )
    return worker, failures


def test_worker_retries_then_succeeds_with_a_fresh_session_each_attempt():
    calls = []

    def flaky(db, doc_id):
        calls.append(db)
        if len(calls) < 3:
            raise RuntimeError("transient")
        return object()

    worker, failures = make_worker(flaky)
    worker.enqueue("doc-1")
    worker.run_until_idle()
    assert len(calls) == 3 and len({id(s) for s in calls}) == 3
    assert all(s.closed for s in FakeSession.instances)
    assert calls[0].rolled_back and calls[1].rolled_back
    assert failures == []


def test_worker_gives_up_after_three_attempts_and_records_the_type():
    worker, failures = make_worker(lambda db, doc_id: (_ for _ in ()).throw(ValueError("boom")))
    worker.enqueue("doc-2")
    worker.run_until_idle()
    assert failures == [("doc-2", "ValueError", 3)]


def test_worker_survives_a_failure_while_recording_the_failure():
    def broken_mark(*args, **kwargs):
        raise RuntimeError("database down")

    worker, _ = make_worker(lambda db, doc_id: (_ for _ in ()).throw(ValueError()), mark_failed=broken_mark)
    worker.enqueue("doc-3")
    worker.run_until_idle()  # must not raise
    worker.enqueue("doc-4")
    assert worker.pending_count() == 1


def test_locked_document_is_retried_not_dropped():
    # Checkpoint 2 review M1: another job (or process) held the document's lock.
    results = [svc.LOCKED, None]
    calls = []

    def classify(db, doc_id):
        calls.append(doc_id)
        return results.pop(0)

    worker, failures = make_worker(classify)
    worker._lock_retry_delay = 0.0
    worker.enqueue("busy-1")
    worker.run_until_idle()
    assert calls == ["busy-1", "busy-1"] and failures == []


def test_session_factory_failure_does_not_kill_the_worker():
    # Checkpoint 2 review L3.
    def broken_factory():
        raise RuntimeError("pool exhausted")

    failures = []
    worker = ClassificationWorker(session_factory=broken_factory, backoff=(0.0, 0.0), autostart=False,
                                  classify=lambda db, d: None,
                                  mark_failed=lambda db, d, e, a: failures.append((d, e, a)))
    worker.enqueue("doc-f")
    worker.run_until_idle()  # must not raise
    assert worker.pending_count() == 0


def test_enqueue_deduplicates_waiting_documents():
    seen = []
    worker, _ = make_worker(lambda db, doc_id: seen.append(doc_id))
    assert worker.enqueue("a") is True
    assert worker.enqueue("a") is False
    assert worker.enqueue_many(["a", "b", "b"]) == 1
    worker.run_until_idle()
    assert seen == ["a", "b"]


def test_full_run_is_exclusive_until_the_queue_drains():
    worker, _ = make_worker(lambda db, doc_id: None)
    assert worker.start_full_run(["x", "y"]) == 2
    assert worker.full_run_active
    with pytest.raises(FullRunActive):
        worker.start_full_run(["z"])
    worker.run_until_idle()
    assert not worker.full_run_active


def test_background_thread_processes_the_queue():
    seen = []
    worker = ClassificationWorker(session_factory=FakeSession, backoff=(0.0, 0.0),
                                  classify=lambda db, doc_id: seen.append(doc_id),
                                  mark_failed=lambda *a, **k: None)
    worker.enqueue("bg-1")
    assert worker.wait_idle(timeout=10)
    assert seen == ["bg-1"]


def test_hook_never_raises(monkeypatch):
    from backend.app.services import knowledge_classification_worker as kcw

    def explode(document_id):
        raise RuntimeError("queue broken")

    monkeypatch.setattr(kcw.classification_worker, "enqueue", explode)
    dps.queue_brim_classification("doc-x")  # no exception


# ---- end to end through the real pipeline (throwaway *_test database) ----

SOM_TEXT = ("The provider contract is created from the solution quotation and distributed through order "
            "distribution infrastructure. A change process updates the provider contract.\n") * 20


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENTS_DIR", tmp_path)
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    dim = settings.EMBEDDING_DIM
    monkeypatch.setattr(dps.embedding_service, "embed_batch", lambda texts: [[1.0] + [0.0] * (dim - 1) for _ in texts])
    queued = []
    from backend.app.services import knowledge_classification_worker as kcw
    monkeypatch.setattr(kcw.classification_worker, "enqueue", lambda document_id: queued.append(document_id) or True)
    db = SessionLocal()
    created = []

    def add(name, content=None):
        if content is not None:
            (tmp_path / name).write_text(content, encoding="utf-8")
        doc = Document(filename=name, title=name, file_hash=uuid.uuid4().hex * 2, file_type="txt", status="pending",
                       source_tier="official_sap")
        db.add(doc)
        db.commit()
        created.append(doc.id)
        return doc.id

    yield db, add, queued
    db.rollback()
    db.query(Document).filter(Document.id.in_(created)).delete(synchronize_session=False)
    db.commit()
    db.close()


def test_processing_success_enqueues_and_worker_files_the_document(pipeline):
    db, add, queued = pipeline
    doc_id = add(f"pytest-brim-{uuid.uuid4().hex}.txt", SOM_TEXT)
    dps.document_processing_service._execute_pipeline(db, [doc_id], False)
    db.expire_all()
    assert db.get(Document, doc_id).status == "completed"
    assert queued == [doc_id]
    assert db.get(DocumentCategory, doc_id) is None  # nothing written in the ingestion session

    worker = ClassificationWorker(backoff=(0.0, 0.0), autostart=False)
    worker.enqueue(doc_id)
    worker.run_until_idle()
    db.expire_all()
    assert db.get(DocumentCategory, doc_id).category == "som"


def test_processing_failure_enqueues_and_files_as_not_chunked(pipeline):
    db, add, queued = pipeline
    doc_id = add(f"pytest-brim-{uuid.uuid4().hex}.txt")  # no file on disk: processing fails
    dps.document_processing_service._execute_pipeline(db, [doc_id], False)
    db.expire_all()
    assert db.get(Document, doc_id).status == "failed"
    assert queued == [doc_id]
    worker = ClassificationWorker(backoff=(0.0, 0.0), autostart=False)
    worker.enqueue(doc_id)
    worker.run_until_idle()
    db.expire_all()
    r = db.get(DocumentCategory, doc_id)
    assert (r.category, r.reason) == ("unclassified", "not_chunked")


def test_processing_completes_even_when_queueing_fails(pipeline, monkeypatch):
    db, add, _ = pipeline
    from backend.app.services import knowledge_classification_worker as kcw
    monkeypatch.setattr(kcw.classification_worker, "enqueue",
                        lambda document_id: (_ for _ in ()).throw(RuntimeError("queue down")))
    doc_id = add(f"pytest-brim-{uuid.uuid4().hex}.txt", SOM_TEXT)
    dps.document_processing_service._execute_pipeline(db, [doc_id], False)
    db.expire_all()
    assert db.get(Document, doc_id).status == "completed"


def test_classifier_errors_never_touch_the_document(pipeline, monkeypatch):
    db, add, _ = pipeline
    doc_id = add(f"pytest-brim-{uuid.uuid4().hex}.txt", SOM_TEXT)
    dps.document_processing_service._execute_pipeline(db, [doc_id], False)
    monkeypatch.setattr(svc, "classify_document", lambda s, d: (_ for _ in ()).throw(RuntimeError("bug")))
    worker = ClassificationWorker(backoff=(0.0, 0.0), autostart=False)
    worker.enqueue(doc_id)
    worker.run_until_idle()
    db.expire_all()
    assert db.get(Document, doc_id).status == "completed"
    r = db.get(DocumentCategory, doc_id)
    assert (r.state, r.last_error, r.attempts) == ("failed", "RuntimeError", 3)
