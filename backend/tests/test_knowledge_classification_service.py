"""BRIM knowledge folders, Task 4: the classification service (PostgreSQL *_test database).

Spec §5.3, §5.5 and §10: identity-based staleness, no classification inside reads, manual overrides, duplicates,
deleted documents, concurrency. Each test creates its own documents (filename prefix ``pytest-brim-``) and removes
them afterwards; conftest guarantees this is a *_test database.
"""

import threading
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from backend.app.config import settings
from backend.app.database import SessionLocal, engine
from backend.app.knowledge.brim_classifier import CATEGORY_IDS, CLASSIFIER_VERSION
from backend.app.knowledge.brim_coverage_topics import TAXONOMY_VERSION
from backend.app.models.audit_event import AuditEvent
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.models.document_category import DocumentCategory, DocumentModuleMapping, DocumentTopicEvidence
from backend.app.services import knowledge_classification_service as svc

UNIT = [1.0] + [0.0] * (settings.EMBEDDING_DIM - 1)
SOM = ("The provider contract is created from the solution quotation and distributed through order "
       "distribution infrastructure. A change process updates the provider contract.")
FICA = ("Dunning for each contract account works on the open items of the contract account; payment lots "
        "and the reconciliation key are posted in contract accounts receivable and payable.")
ADMIN = SimpleNamespace(id="admin-pytest-brim", is_admin=True)


@pytest.fixture
def db():
    session = SessionLocal()
    session.query(Document).filter(Document.filename.like("pytest-brim-%")).delete(synchronize_session=False)
    session.commit()
    yield session
    session.rollback()
    session.query(Document).filter(Document.filename.like("pytest-brim-%")).delete(synchronize_session=False)
    session.commit()
    session.close()


def make_doc(db, texts, *, status="completed", tier="official_sap", file_hash=None, name=None):
    doc = Document(filename=name or f"pytest-brim-{uuid.uuid4().hex}.pdf", title="BRIM test", status=status,
                   file_hash=file_hash or uuid.uuid4().hex * 2, source_tier=tier, page_count=len(texts),
                   file_size_bytes=1000 * len(texts))
    db.add(doc)
    db.flush()
    add_chunks(db, doc, texts)
    db.commit()
    return doc


def add_chunks(db, doc, texts):
    for i, text in enumerate(texts):
        db.add(DocumentChunk(document_id=doc.id, document_name=doc.filename, chunk_index=i, page_number=i + 1,
                             section="S", chunk_text=text, embedding=UNIT,
                             embedding_model=settings.EMBEDDING_MODEL, embedding_version=settings.EMBEDDING_VERSION))
    db.flush()


def row(db, doc):
    db.expire_all()
    return db.get(DocumentCategory, doc.id)


def entry(payload, doc):
    return next(d for d in payload["documents"] if d["id"] == doc.id)


def test_classify_document_files_and_stores_evidence(db):
    doc = make_doc(db, [SOM] * 10)
    svc.classify_document(db, doc.id)
    r = row(db, doc)
    assert (r.category, r.auto_category, r.source, r.state, r.reason) == ("som", "som", "auto", "classified", "classified")
    assert (r.classifier_version, r.taxonomy_version) == (CLASSIFIER_VERSION, TAXONOMY_VERSION)
    assert r.source_file_hash == doc.file_hash and r.chunk_signature.startswith("completed|10:")
    maps = {m.module: m.role for m in db.query(DocumentModuleMapping).filter_by(document_id=doc.id)}
    assert maps == {"SOM": "primary"}
    ev = {e.topic_id: (e.matched_chunks, e.authoritative_chunks, e.evidence_kind)
          for e in db.query(DocumentTopicEvidence).filter_by(document_id=doc.id)}
    assert ev["som.provider_contract"] == (10, 10, "keyword")


def test_document_without_chunks_is_not_chunked(db):
    doc = make_doc(db, [], status="pending")
    svc.classify_document(db, doc.id)
    r = row(db, doc)
    assert (r.category, r.reason, r.state) == ("unclassified", "not_chunked", "classified")


def test_multi_module_document_has_primary_and_secondary_mappings(db):
    doc = make_doc(db, [SOM] * 6 + [FICA] * 3 + ["Intro."])
    svc.classify_document(db, doc.id)
    maps = {m.module: m.role for m in db.query(DocumentModuleMapping).filter_by(document_id=doc.id)}
    assert maps == {"SOM": "primary", "FI-CA": "secondary"}
    assert db.query(DocumentChunk).filter_by(document_id=doc.id).count() == 10  # nothing duplicated


def test_manual_move_survives_reclassification(db):
    doc = make_doc(db, [SOM] * 10)
    svc.classify_document(db, doc.id)
    svc.set_category(db, doc.id, "cc", principal=ADMIN)
    svc.classify_document(db, doc.id)
    r = row(db, doc)
    assert (r.category, r.source, r.auto_category, r.moved_by) == ("cc", "manual", "som", ADMIN.id)


def test_reset_returns_to_auto(db):
    doc = make_doc(db, [SOM] * 10)
    svc.classify_document(db, doc.id)
    svc.set_category(db, doc.id, "cc", principal=ADMIN)
    svc.set_category(db, doc.id, None, principal=ADMIN)
    r = row(db, doc)
    assert (r.category, r.source, r.moved_by) == ("som", "auto", None)


def test_manual_move_shows_unclassified_without_chunks(db):
    doc = make_doc(db, [SOM] * 10)
    svc.classify_document(db, doc.id)
    svc.set_category(db, doc.id, "cc", principal=ADMIN)
    db.query(DocumentChunk).filter_by(document_id=doc.id).delete()
    doc.status = "failed"
    db.commit()
    payload = svc.folder(db, "unclassified")
    assert entry(payload, doc)["reason"] == "not_chunked"
    assert all(d["id"] != doc.id for d in svc.folder(db, "cc")["documents"])
    assert row(db, doc).source == "manual"  # the choice is remembered


def test_changed_content_with_same_chunk_count_is_stale(db):
    doc = make_doc(db, [SOM] * 10)
    svc.classify_document(db, doc.id)
    db.query(DocumentChunk).filter_by(document_id=doc.id).delete()
    add_chunks(db, doc, [FICA] * 10)  # same count, new content and new insertion_order identities
    db.commit()
    queued = []
    payload = svc.folder(db, "som", on_pending=queued.extend)
    assert entry(payload, doc)["awaiting_classification"] is True
    assert doc.id in queued
    svc.classify_document(db, doc.id)
    assert row(db, doc).category == "fica"


def test_reupload_with_new_file_hash_is_stale(db):
    doc = make_doc(db, [SOM] * 10)
    svc.classify_document(db, doc.id)
    doc.file_hash = uuid.uuid4().hex * 2
    db.commit()
    queued = []
    svc.summary(db, on_pending=queued.extend)
    assert doc.id in queued


def test_stale_rows_give_no_topic_evidence(db):
    doc = make_doc(db, [SOM] * 10, tier="official_sap")
    svc.classify_document(db, doc.id)
    before = {t["id"]: t for t in svc.folder(db, "som")["topics"]}["som.provider_contract"]["matched_chunks"]
    doc.file_hash = uuid.uuid4().hex * 2
    db.commit()
    after = {t["id"]: t for t in svc.folder(db, "som")["topics"]}["som.provider_contract"]["matched_chunks"]
    assert after == before - 10


def test_reads_never_classify(db):
    doc = make_doc(db, [SOM] * 10)
    calls = []
    original = svc.classify_document
    svc.classify_document = lambda *a, **k: calls.append(a)  # type: ignore[assignment]
    try:
        svc.summary(db)
        svc.folder(db, "unclassified")
    finally:
        svc.classify_document = original
    assert calls == []
    assert entry(svc.folder(db, "unclassified"), doc)["awaiting_classification"] is True


def test_noop_move_records_no_audit(db):
    doc = make_doc(db, [SOM] * 10)
    svc.classify_document(db, doc.id)

    def audit_count():
        db.expire_all()
        return db.query(AuditEvent).filter(AuditEvent.action == "document_category_changed",
                                           AuditEvent.target == doc.id).count()

    svc.set_category(db, doc.id, "cc", principal=ADMIN)
    assert audit_count() == 1
    svc.set_category(db, doc.id, "cc", principal=ADMIN)
    svc.set_category(db, doc.id, None, principal=ADMIN)
    svc.set_category(db, doc.id, None, principal=ADMIN)
    assert audit_count() == 2


def test_classify_reads_only_chunk_text(db):
    doc = make_doc(db, [SOM] * 5)
    statements = []

    def spy(conn, cursor, statement, params, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", spy)
    try:
        svc.classify_document(db, doc.id)
    finally:
        event.remove(engine, "before_cursor_execute", spy)
    chunk_reads = [s for s in statements if "FROM document_chunks" in s and s.lstrip().upper().startswith("SELECT")]
    assert chunk_reads and not any("embedding" in s for s in chunk_reads)


def test_summary_lists_eight_folders_in_order(db):
    make_doc(db, [SOM] * 10)
    data = svc.summary(db)
    assert [c["id"] for c in data["categories"]] == list(CATEGORY_IDS)
    unclassified = data["categories"][-1]
    assert unclassified["coverage"] is None
    assert {"documents", "pages", "chunks", "size_bytes", "awaiting_classification"} <= set(unclassified)


def test_authority_decides_matching_or_requires_verification(db):
    doc = make_doc(db, [FICA] * 10, tier="self_authored")
    svc.classify_document(db, doc.id)
    topics = {t["id"]: t for t in svc.folder(db, "fica")["topics"]}
    if topics["fica.payment_lot"]["authoritative_chunks"] == 0:  # no official FI-CA documents in this database
        assert topics["fica.payment_lot"]["status"] == "requires_verification"
    official = make_doc(db, [FICA] * 3, tier="official_sap")
    svc.classify_document(db, official.id)
    topics = {t["id"]: t for t in svc.folder(db, "fica")["topics"]}
    assert topics["fica.payment_lot"]["status"] == "matching"


def test_duplicates_are_listed_once_each_and_counted_once(db):
    same = uuid.uuid4().hex * 2
    first = make_doc(db, [SOM] * 10, file_hash=same)
    base = {t["id"]: t for t in svc.folder(db, "som")["topics"]}
    svc.classify_document(db, first.id)
    one = {t["id"]: t for t in svc.folder(db, "som")["topics"]}["som.provider_contract"]["matched_chunks"]
    second = make_doc(db, [SOM] * 10, file_hash=same)
    svc.classify_document(db, second.id)
    payload = svc.folder(db, "som")
    two = {t["id"]: t for t in payload["topics"]}["som.provider_contract"]["matched_chunks"]
    assert two == one and one == base["som.provider_contract"]["matched_chunks"] + 10
    assert entry(payload, second)["duplicate_of"] == first.id and entry(payload, first)["duplicate_of"] is None


def test_duplicate_original_is_the_most_authoritative_copy(db):
    # Checkpoint 3 review L2: an official copy uploaded later must not lose its authority.
    same = uuid.uuid4().hex * 2
    unreviewed = make_doc(db, [SOM] * 5, file_hash=same, tier="unreviewed")
    official = make_doc(db, [SOM] * 5, file_hash=same, tier="official_sap")
    for d in (unreviewed, official):
        svc.classify_document(db, d.id)
    payload = svc.folder(db, "som")
    assert entry(payload, official)["duplicate_of"] is None
    assert entry(payload, unreviewed)["duplicate_of"] == official.id


def test_duplicate_original_is_a_copy_that_can_count(db):
    # Final review I-2: a failed (unchunked) official copy must not make the good copy's evidence disappear.
    same = uuid.uuid4().hex * 2
    failed_official = make_doc(db, [], status="failed", file_hash=same, tier="official_sap")
    good = make_doc(db, [SOM] * 6, file_hash=same, tier="unreviewed")
    for d in (failed_official, good):
        svc.classify_document(db, d.id)
    som = svc.folder(db, "som")
    assert entry(som, good)["duplicate_of"] is None
    assert entry(svc.folder(db, "unclassified"), failed_official)["duplicate_of"] == good.id
    without_good = make_doc(db, [SOM] * 1, tier="unreviewed")  # control: a different file
    svc.classify_document(db, without_good.id)
    topics = {t["id"]: t for t in svc.folder(db, "som")["topics"]}
    assert topics["som.provider_contract"]["matched_chunks"] >= 6 + 1


def test_deleted_document_rows_cascade(db):
    doc = make_doc(db, [SOM] * 10)
    svc.classify_document(db, doc.id)
    db.delete(db.get(Document, doc.id))
    db.commit()
    assert db.query(DocumentCategory).filter_by(document_id=doc.id).count() == 0
    assert db.query(DocumentTopicEvidence).filter_by(document_id=doc.id).count() == 0
    assert db.query(DocumentModuleMapping).filter_by(document_id=doc.id).count() == 0
    assert svc.classify_document(db, doc.id) is None  # a queued job for a deleted document is a no-op


def test_concurrent_classification_of_one_document(db):
    doc = make_doc(db, [SOM] * 20)
    doc_id = doc.id  # read once here: `doc` belongs to this thread's session
    errors, barrier = [], threading.Barrier(4)

    def job():
        s = SessionLocal()
        try:
            barrier.wait()
            svc.classify_document(s, doc_id)
        except Exception:  # pragma: no cover - the assertion reports it
            import traceback
            errors.append(traceback.format_exc())
        finally:
            s.close()

    threads = [threading.Thread(target=job) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    r = row(db, doc)
    assert r.category == "som" and r.state == "classified"
    assert db.query(DocumentModuleMapping).filter_by(document_id=doc.id).count() == 1


def test_empty_folder_lists_its_full_checklist(db):
    payload = svc.folder(db, "cm")
    assert payload["topics"] and all("status" in t for t in payload["topics"])
    if not payload["documents"]:
        assert all(t["status"] == "none" for t in payload["topics"])
        assert payload["coverage"]["percent"] == 0


def test_invalid_and_unknown_inputs(db):
    doc = make_doc(db, [SOM] * 3)
    with pytest.raises(ValueError):
        svc.set_category(db, doc.id, "xyz", principal=ADMIN)
    with pytest.raises(KeyError):
        svc.set_category(db, "no-such-document", "som", principal=ADMIN)
    with pytest.raises(KeyError):
        svc.folder(db, "xyz")


def test_failed_rows_are_not_requeued_by_reads(db):
    # Checkpoint 2 review H1: a failure must settle until the content changes (no retry storm from page loads).
    fresh = make_doc(db, [SOM] * 3)
    svc.mark_failed(db, fresh.id, "RuntimeError", attempts=3)
    changed = make_doc(db, [SOM] * 3)
    svc.classify_document(db, changed.id)
    doc = db.get(Document, changed.id)
    doc.file_hash = uuid.uuid4().hex * 2
    db.commit()
    svc.mark_failed(db, changed.id, "RuntimeError", attempts=3)
    queued = []
    svc.summary(db, on_pending=queued.extend)
    assert fresh.id not in queued and changed.id not in queued
    doc = db.get(Document, changed.id)
    doc.file_hash = uuid.uuid4().hex * 2  # new content after the failure: try again
    db.commit()
    queued = []
    svc.summary(db, on_pending=queued.extend)
    assert changed.id in queued


def test_document_status_is_part_of_the_identity(db):
    # Checkpoint 2 review M1: classified while still 'processing' (not_chunked) must go stale once completed.
    doc = make_doc(db, [SOM] * 5, status="processing")
    svc.classify_document(db, doc.id)
    assert row(db, doc).reason == "not_chunked"
    live = db.get(Document, doc.id)
    live.status = "completed"
    db.commit()
    queued = []
    svc.summary(db, on_pending=queued.extend)
    assert doc.id in queued


def test_busy_lock_is_reported_not_swallowed(db):
    # Checkpoint 2 review M1: a job that cannot take the lock says so, so the worker can try again.
    doc = make_doc(db, [SOM] * 3)
    holder = SessionLocal()
    try:
        holder.execute(svc.text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"brim:{doc.id}"})
        assert svc.classify_document(db, doc.id) is svc.LOCKED
    finally:
        holder.rollback()
        holder.close()


def test_tier_change_updates_evidence_without_reclassifying(db):
    # Checkpoint 2 review M2: authority comes from the document's current tier at read time.
    doc = make_doc(db, [FICA] * 10, tier="self_authored")
    svc.classify_document(db, doc.id)
    before = {t["id"]: t for t in svc.folder(db, "fica")["topics"]}["fica.payment_lot"]["authoritative_chunks"]
    live = db.get(Document, doc.id)
    live.source_tier = "official_sap"
    db.commit()
    after = {t["id"]: t for t in svc.folder(db, "fica")["topics"]}["fica.payment_lot"]["authoritative_chunks"]
    assert after == before + 10


def test_mark_failed_records_type_only(db):
    doc = make_doc(db, [SOM] * 3)
    svc.mark_failed(db, doc.id, "RuntimeError", attempts=3)
    r = row(db, doc)
    assert (r.state, r.last_error, r.attempts) == ("failed", "RuntimeError", 3)
    assert entry(svc.folder(db, "unclassified"), doc)["state"] == "failed"
