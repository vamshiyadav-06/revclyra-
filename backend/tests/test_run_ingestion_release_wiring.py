"""Task 9 fix round 1: `run_ingestion` wiring of the release metadata, fully offline.

A fake Session answers the few query chains `run_ingestion` uses; document_service, embedding_service,
retrieval_service and file discovery are monkeypatched. No database, SessionLocal or init_db is touched.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.app.ingestion import ingest
from backend.app.config import settings
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document

PAGES_2023 = [{"page_number": 1, "text": "Applies to: SAP S/4HANA 2023", "active_section": "A"}]
OLD_CHECK = datetime(2026, 1, 1, tzinfo=timezone.utc)
PAGES_NONE = [{"page_number": 1, "text": "Billing overview", "active_section": "A"}]


class FakeQuery:
    def __init__(self, db, model):
        self.db, self.model, self.doc_id = db, model, None

    def filter(self, *criteria):
        for criterion in criteria:
            value = getattr(getattr(criterion, "right", None), "value", None)
            if self.model is Document:
                self.filename = value
            elif value is not None and self.doc_id is None:
                self.doc_id = value  # the document_id filter; later provenance filters are ignored (all compatible)
        return self

    def first(self):
        return self.db.docs.get(getattr(self, "filename", None))

    def count(self):
        return self.db.chunk_counts.get(self.doc_id, 0)

    def delete(self):
        self.db.deleted.append(self.doc_id)


class FakeDB:
    def __init__(self, docs=(), chunk_counts=None):
        self.docs = {d.filename: d for d in docs}
        self.chunk_counts = chunk_counts or {}
        self.deleted, self.added, self.commits = [], [], 0
        self.flushes = 0

    def query(self, model):
        return FakeQuery(self, model)

    def add(self, obj):
        if isinstance(obj, Document) and obj.id is None:
            obj.id = f"new-{obj.filename}"
        self.added.append(obj)

    def commit(self):
        self.commits += 1

    def flush(self):
        self.flushes += 1
        for chunk in self.added:
            if isinstance(chunk, DocumentChunk) and chunk.id is None:
                chunk.id = f"chunk-{self.flushes}-{len(self.added)}"

    def add_all(self, rows):
        self.added.extend(rows)

    def refresh(self, obj):
        pass

    def rollback(self):
        pass


def _existing(filename, file_hash="h-same", **kw):
    fields = dict(id=f"id-{filename}", filename=filename, title="Guide", file_hash=file_hash, page_count=1,
                  sap_release=None, release_checked_at=None)
    fields.update(kw)
    return SimpleNamespace(**fields)


@pytest.fixture
def env(monkeypatch, tmp_path):
    state = SimpleNamespace(files=[], hashes={}, pages={}, extract_calls=[], failing=set())
    state.embed = MagicMock(side_effect=lambda texts: [[0.0] for _ in texts])
    state.invalidate = MagicMock()

    def extract(path):
        state.extract_calls.append(path.name)
        if path.name in state.failing:
            raise RuntimeError("boom-secret")
        return state.pages[path.name]

    def add_file(name, file_hash, pages):
        path = tmp_path / name
        path.write_text("x")
        state.files.append(path)
        state.hashes[name] = file_hash
        state.pages[name] = pages

    state.add_file = add_file
    monkeypatch.setattr(ingest, "discover_knowledge_base_files", lambda: state.files)
    monkeypatch.setattr(ingest, "document_service", SimpleNamespace(
        compute_file_hash=lambda p: state.hashes[p.name],
        extract_document_pages=extract,
        get_document_info=lambda name: {"title": "Guide"},
        chunk_page_text=lambda text, page_number, document_name, active_section, active_subsection: [
            {"chunk_text": text, "page_number": page_number, "section": active_section, "metadata": {}}],
    ))
    monkeypatch.setattr(ingest, "embedding_service", SimpleNamespace(
        embedding_model="m", embedding_version="v1", embed_batch=state.embed))
    monkeypatch.setattr(ingest, "retrieval_service", SimpleNamespace(invalidate_cache=state.invalidate))
    return state


def test_unchanged_unchecked_document_is_backfilled_but_still_skipped(env):
    env.add_file("a.pdf", "h-same", PAGES_2023)
    doc = _existing("a.pdf")
    db = FakeDB([doc], {doc.id: 3})

    results = ingest.run_ingestion(db)

    assert results == [{"filename": "a.pdf", "status": "skipped", "reason": "already_up_to_date", "chunks": 3}]
    assert doc.sap_release == "s4hana 2023" and isinstance(doc.release_checked_at, datetime)
    assert env.extract_calls == ["a.pdf"]
    assert db.deleted == [] and db.added == [] and db.commits == 1  # only the backfill commit
    env.embed.assert_not_called()
    env.invalidate.assert_called_once()


def test_unchanged_checked_document_is_not_parsed(env):
    env.add_file("a.pdf", "h-same", PAGES_2023)
    checked = OLD_CHECK
    doc = _existing("a.pdf", sap_release="ecc6.0", release_checked_at=checked)
    db = FakeDB([doc], {doc.id: 3})

    results = ingest.run_ingestion(db)

    assert [r["status"] for r in results] == ["skipped"]
    assert env.extract_calls == []
    assert (doc.sap_release, doc.release_checked_at) == ("ecc6.0", checked)
    assert db.commits == 0
    env.invalidate.assert_called_once()


def test_changed_document_is_reset_and_redetected_and_chunks_recreated(env, monkeypatch):
    env.add_file("a.pdf", "h-new", PAGES_2023)
    doc = _existing("a.pdf", file_hash="h-old", sap_release="ecc6.0", release_checked_at=OLD_CHECK)
    db = FakeDB([doc], {doc.id: 3})
    calls = []
    real_reset, real_record = ingest.reset_document_release, ingest.record_document_release
    monkeypatch.setattr(ingest, "reset_document_release", lambda d: (calls.append("reset"), real_reset(d))[1])
    monkeypatch.setattr(ingest, "record_document_release", lambda d, p: (calls.append("record"), real_record(d, p))[1])

    results = ingest.run_ingestion(db)

    assert calls == ["reset", "record"]

    assert results == [{"filename": "a.pdf", "status": "ingested", "page_count": 1, "chunks": 1}]
    assert db.deleted == [doc.id]
    assert doc.file_hash == "h-new"
    assert doc.sap_release == "s4hana 2023" and isinstance(doc.release_checked_at, datetime)
    assert doc.release_checked_at > OLD_CHECK
    assert env.embed.call_count == 1
    assert sum(isinstance(o, DocumentChunk) for o in db.added) == 1


def test_changed_document_without_release_ends_null_but_checked(env):
    env.add_file("a.pdf", "h-new", PAGES_NONE)
    doc = _existing("a.pdf", file_hash="h-old", sap_release="ecc6.0", release_checked_at=OLD_CHECK)
    db = FakeDB([doc], {doc.id: 3})

    ingest.run_ingestion(db)

    assert doc.sap_release is None
    assert doc.release_checked_at is not None and doc.release_checked_at > OLD_CHECK


def test_new_document_gets_release_fields_on_insert(env):
    env.add_file("n.pdf", "h-n", PAGES_2023)
    db = FakeDB()

    results = ingest.run_ingestion(db)

    assert results[0]["status"] == "ingested"
    (new_doc,) = [o for o in db.added if isinstance(o, Document)]
    assert new_doc.sap_release == "s4hana 2023"
    assert isinstance(new_doc.release_checked_at, datetime)


def test_new_unmarked_document_is_checked_with_null_release(env):
    env.add_file("n.pdf", "h-n", PAGES_NONE)
    db = FakeDB()

    ingest.run_ingestion(db)

    (new_doc,) = [o for o in db.added if isinstance(o, Document)]
    assert new_doc.sap_release is None and isinstance(new_doc.release_checked_at, datetime)


def test_candidate_profile_ingestion_writes_sidecar_rows_in_the_same_chunk_batch(env, monkeypatch):
    env.add_file("n.pdf", "h-n", PAGES_2023)
    db = FakeDB()
    sidecar_rows = []
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "bge_m3")

    def make_rows(chunks):
        row = SimpleNamespace(chunk_id=chunks[0].id, embedding_key="bge_m3")
        sidecar_rows.append(row)
        return [row]

    monkeypatch.setattr(ingest, "build_active_profile_rows", make_rows)
    ingest.run_ingestion(db)

    (chunk,) = [obj for obj in db.added if isinstance(obj, DocumentChunk)]
    assert db.flushes == 1
    assert sidecar_rows[0].chunk_id == chunk.id
    assert sidecar_rows[0] in db.added
    assert db.commits >= 2


def test_backfill_failure_stays_null_is_still_skipped_and_the_loop_continues(env):
    env.add_file("a.pdf", "h-same", PAGES_2023)
    env.add_file("b.pdf", "h-same", PAGES_2023)
    env.failing.add("a.pdf")
    first, second = _existing("a.pdf"), _existing("b.pdf")
    db = FakeDB([first, second], {first.id: 2, second.id: 4})

    results = ingest.run_ingestion(db)

    assert [(r["filename"], r["status"], r["chunks"]) for r in results] == [
        ("a.pdf", "skipped", 2), ("b.pdf", "skipped", 4)]
    assert first.release_checked_at is None and first.sap_release is None
    assert second.sap_release == "s4hana 2023" and second.release_checked_at is not None
    env.invalidate.assert_called_once()
