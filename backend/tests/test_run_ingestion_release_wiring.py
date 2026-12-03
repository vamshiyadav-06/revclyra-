
"""Tests for run_ingestion release metadata, incremental decisions,
and offline SQLAlchemy database compatibility.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytestmark = pytest.mark.usefixtures("baseline_dense_profile")

from backend.app.config import settings
from backend.app.ingestion import incremental, ingest
from backend.app.ingestion.incremental import evaluate_document_ingestion
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.services import document_extractor


PAGES_2023 = [
    {
        "page_number": 1,
        "text": "Applies to: SAP S/4HANA 2023",
        "active_section": "A",
    }
]

OLD_CHECK = datetime(2026, 1, 1, tzinfo=timezone.utc)

PAGES_NONE = [
    {
        "page_number": 1,
        "text": "Billing overview",
        "active_section": "A",
    }
]


# ---------------------------------------------------------------------
# Fake SQLAlchemy query and database interfaces
# ---------------------------------------------------------------------


class FakeQuery:
    """Minimal SQLAlchemy Query interface used by ingestion tests."""

    def __init__(self, db, model):
        self.db = db
        self.model = model
        self.doc_id = None
        self.filename = None

    def filter(self, *criteria):
        for criterion in criteria:
            value = getattr(
                getattr(criterion, "right", None),
                "value",
                None,
            )

            if self.model is Document:
                self.filename = value
            elif value is not None and self.doc_id is None:
                self.doc_id = value

        return self

    def join(self, *args, **kwargs):
        return self

    def first(self):
        return self.db.docs.get(self.filename)

    def count(self):
        return self.db.chunk_counts.get(self.doc_id, 0)

    def scalar(self):
        return self.count()

    def delete(self, synchronize_session=False, **kwargs):
        self.db.deleted.append(self.doc_id)
        return self.db.chunk_counts.get(self.doc_id, 0)


class FakeDB:
    """Offline fake Session supporting the interfaces used by ingestion."""

    def __init__(self, docs=(), chunk_counts=None):
        self.docs = {doc.filename: doc for doc in docs}
        self.chunk_counts = chunk_counts or {}

        self.deleted = []
        self.added = []
        self.commits = 0
        self.flushes = 0
        self.executed_statements = []

    def query(self, model):
        return FakeQuery(self, model)

    def add(self, obj):
        if isinstance(obj, Document) and obj.id is None:
            obj.id = f"new-{obj.filename}"

        self.added.append(obj)

    def add_all(self, rows):
        self.added.extend(rows)

    def execute(self, statement, params=None, **kwargs):
        """Support SQLAlchemy execute(insert(Model), mappings)."""

        table = getattr(statement, "table", None)

        if getattr(table, "name", None) != DocumentChunk.__tablename__:
            raise NotImplementedError(
                f"Unsupported statement: {statement}"
            )

        if params is None:
            rows = []
        elif isinstance(params, dict):
            rows = [params]
        else:
            rows = list(params)

        inserted = [
            DocumentChunk(**mapping)
            for mapping in rows
        ]

        self.added.extend(inserted)
        self.executed_statements.append(statement)

        return SimpleNamespace(rowcount=len(inserted))

    def commit(self):
        self.commits += 1

    def flush(self):
        self.flushes += 1

        for chunk in self.added:
            if isinstance(chunk, DocumentChunk) and chunk.id is None:
                chunk.id = (
                    f"chunk-{self.flushes}-{len(self.added)}"
                )

    def refresh(self, obj):
        pass

    def rollback(self):
        pass


# ---------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------


def _existing(filename, file_hash="h-same", **kw):
    """Create a document fixture matching normal Document defaults."""

    fields = {
        "id": f"id-{filename}",
        "filename": filename,
        "title": "Guide",
        "file_hash": file_hash,
        "page_count": 1,
        "version": "1.0",
        "status": "completed",
        "vector_indexed": True,
        "sap_release": None,
        "release_checked_at": None,
    }

    fields.update(kw)

    return SimpleNamespace(**fields)


@pytest.fixture
def env(monkeypatch, tmp_path):
    """Provide isolated ingestion dependencies without a real database."""

    state = SimpleNamespace(
        files=[],
        hashes={},
        pages={},
        extract_calls=[],
        failing=set(),
    )

    # run_ingestion() performs a real page-count check before calling the
    # mocked document extraction service. Keep this fixture isolated from
    # the PDF parser because these tests provide page data through state.pages.
    monkeypatch.setattr(
        document_extractor,
        "pdf_page_count",
        lambda path: len(state.pages[path.name]),
    )

    state.embed = MagicMock(
        side_effect=lambda texts: [
            [0.0] for _ in texts
        ]
    )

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

    def chunk_page_text(
        text,
        page_number,
        document_name,
        active_section,
        active_subsection,
    ):
        return [
            {
                "chunk_text": text,
                "page_number": page_number,
                "section": active_section,
                "metadata": {},
            }
        ]

    state.add_file = add_file

    fake_document_service = SimpleNamespace(
        compute_file_hash=lambda path: state.hashes[path.name],
        extract_document_pages=extract,
        get_document_info=lambda name: {"title": "Guide"},
        chunk_page_text=chunk_page_text,
    )

    # Both modules import document_service independently.
    # Keep their mocked references consistent.

    monkeypatch.setattr(
        ingest,
        "discover_knowledge_base_files",
        lambda: state.files,
    )

    monkeypatch.setattr(
        ingest,
        "document_service",
        fake_document_service,
    )

    monkeypatch.setattr(
        incremental,
        "document_service",
        fake_document_service,
    )

    monkeypatch.setattr(
        ingest,
        "embedding_service",
        SimpleNamespace(
            embedding_model="m",
            embedding_version="v1",
            embed_batch=state.embed,
        ),
    )

    monkeypatch.setattr(
        ingest,
        "retrieval_service",
        SimpleNamespace(
            invalidate_cache=state.invalidate,
        ),
    )

    return state


# ---------------------------------------------------------------------
# Release metadata and ingestion workflow tests
# ---------------------------------------------------------------------


def test_unchanged_unchecked_document_is_backfilled_but_still_skipped(env):
    env.add_file("a.pdf", "h-same", PAGES_2023)

    doc = _existing("a.pdf")
    db = FakeDB([doc], {doc.id: 3})

    results = ingest.run_ingestion(db)

    assert results == [
        {
            "filename": "a.pdf",
            "status": "skipped",
            "reason": "already_up_to_date",
            "chunks": 3,
        }
    ]

    assert doc.sap_release == "s4hana 2023"
    assert isinstance(doc.release_checked_at, datetime)

    assert env.extract_calls == ["a.pdf"]
    assert db.deleted == []
    assert db.added == []
    assert db.commits == 1

    env.embed.assert_not_called()
    env.invalidate.assert_called_once()


def test_unchanged_checked_document_is_not_parsed(env):
    env.add_file("a.pdf", "h-same", PAGES_2023)

    checked = OLD_CHECK

    doc = _existing(
        "a.pdf",
        sap_release="ecc6.0",
        release_checked_at=checked,
    )

    db = FakeDB([doc], {doc.id: 3})

    results = ingest.run_ingestion(db)

    assert [result["status"] for result in results] == ["skipped"]
    assert env.extract_calls == []

    assert (
        doc.sap_release,
        doc.release_checked_at,
    ) == ("ecc6.0", checked)

    assert db.commits == 0

    env.invalidate.assert_called_once()


def test_changed_document_is_reset_and_redetected_and_chunks_recreated(
    env,
    monkeypatch,
):
    env.add_file("a.pdf", "h-new", PAGES_2023)

    doc = _existing(
        "a.pdf",
        file_hash="h-old",
        sap_release="ecc6.0",
        release_checked_at=OLD_CHECK,
    )

    db = FakeDB([doc], {doc.id: 3})

    calls = []

    real_reset = ingest.reset_document_release
    real_record = ingest.record_document_release

    def tracked_reset(document):
        calls.append("reset")
        return real_reset(document)

    def tracked_record(document, pages):
        calls.append("record")
        return real_record(document, pages)

    monkeypatch.setattr(
        ingest,
        "reset_document_release",
        tracked_reset,
    )

    monkeypatch.setattr(
        ingest,
        "record_document_release",
        tracked_record,
    )

    results = ingest.run_ingestion(db)

    assert calls == ["reset", "record"]

    assert results == [
        {
            "filename": "a.pdf",
            "status": "ingested",
            "page_count": 1,
            "chunks": 1,
        }
    ]

    assert db.deleted == [doc.id]
    assert doc.file_hash == "h-new"

    assert doc.sap_release == "s4hana 2023"
    assert isinstance(doc.release_checked_at, datetime)
    assert doc.release_checked_at > OLD_CHECK

    assert env.embed.call_count == 1

    assert sum(
        isinstance(obj, DocumentChunk)
        for obj in db.added
    ) == 1


def test_changed_document_without_release_ends_null_but_checked(env):
    env.add_file("a.pdf", "h-new", PAGES_NONE)

    doc = _existing(
        "a.pdf",
        file_hash="h-old",
        sap_release="ecc6.0",
        release_checked_at=OLD_CHECK,
    )

    db = FakeDB([doc], {doc.id: 3})

    ingest.run_ingestion(db)

    assert doc.sap_release is None
    assert doc.release_checked_at is not None
    assert doc.release_checked_at > OLD_CHECK


def test_new_document_gets_release_fields_on_insert(env):
    env.add_file("n.pdf", "h-n", PAGES_2023)

    db = FakeDB()

    results = ingest.run_ingestion(db)

    assert results[0]["status"] == "ingested"

    (new_doc,) = [
        obj
        for obj in db.added
        if isinstance(obj, Document)
    ]

    assert new_doc.sap_release == "s4hana 2023"
    assert isinstance(new_doc.release_checked_at, datetime)


def test_new_unmarked_document_is_checked_with_null_release(env):
    env.add_file("n.pdf", "h-n", PAGES_NONE)

    db = FakeDB()

    ingest.run_ingestion(db)

    (new_doc,) = [
        obj
        for obj in db.added
        if isinstance(obj, Document)
    ]

    assert new_doc.sap_release is None
    assert isinstance(new_doc.release_checked_at, datetime)


def test_candidate_profile_ingestion_writes_sidecar_rows_in_the_same_chunk_batch(
    env,
    monkeypatch,
):
    env.add_file("n.pdf", "h-n", PAGES_2023)

    db = FakeDB()
    sidecar_rows = []

    monkeypatch.setattr(
        settings,
        "RAG_DENSE_EMBEDDING_PROFILE",
        "bge_m3",
    )

    def make_rows(chunks):
        row = SimpleNamespace(
            chunk_id=chunks[0].id,
            embedding_key="bge_m3",
        )

        sidecar_rows.append(row)

        return [row]

    monkeypatch.setattr(
        ingest,
        "build_active_profile_rows",
        make_rows,
    )

    ingest.run_ingestion(db)

    (chunk,) = [
        obj
        for obj in db.added
        if isinstance(obj, DocumentChunk)
    ]

    assert db.flushes == 1
    assert sidecar_rows[0].chunk_id == chunk.id
    assert sidecar_rows[0] in db.added
    assert db.commits >= 2


def test_backfill_failure_stays_null_is_still_skipped_and_the_loop_continues(
    env,
):
    env.add_file("a.pdf", "h-same", PAGES_2023)
    env.add_file("b.pdf", "h-same", PAGES_2023)

    env.failing.add("a.pdf")

    first = _existing("a.pdf")
    second = _existing("b.pdf")

    db = FakeDB(
        [first, second],
        {
            first.id: 2,
            second.id: 4,
        },
    )

    results = ingest.run_ingestion(db)

    assert [
        (result["filename"], result["status"], result["chunks"])
        for result in results
    ] == [
        ("a.pdf", "skipped", 2),
        ("b.pdf", "skipped", 4),
    ]

    assert first.release_checked_at is None
    assert first.sap_release is None

    assert second.sap_release == "s4hana 2023"
    assert second.release_checked_at is not None

    env.invalidate.assert_called_once()


# ---------------------------------------------------------------------
# Incremental ingestion regression tests
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "status",
    ["failed", "pending", "processing"],
)
def test_non_completed_document_is_never_up_to_date(status):
    doc = SimpleNamespace(
        id="test-document",
        file_hash="h-same",
        status=status,
        vector_indexed=True,
    )

    needs, reason, _ = evaluate_document_ingestion(
        FakeDB(),
        doc,
    )

    assert needs is True
    assert reason == f"status_{status}"


def test_missing_status_is_treated_as_pending():
    doc = SimpleNamespace(
        id="test-document",
        file_hash="h-same",
        vector_indexed=True,
    )

    needs, reason, _ = evaluate_document_ingestion(
        FakeDB(),
        doc,
    )

    assert needs is True
    assert reason == "status_pending"


def test_missing_vector_index_is_never_up_to_date():
    doc = SimpleNamespace(
        id="test-document",
        file_hash="h-same",
        status="completed",
    )

    needs, reason, _ = evaluate_document_ingestion(
        FakeDB(),
        doc,
    )

    assert needs is True
    assert reason == "vector_not_indexed"


def test_explicitly_unindexed_document_is_never_up_to_date():
    doc = SimpleNamespace(
        id="test-document",
        file_hash="h-same",
        status="completed",
        vector_indexed=False,
    )

    needs, reason, _ = evaluate_document_ingestion(
        FakeDB(),
        doc,
    )

    assert needs is True
    assert reason == "vector_not_indexed"
