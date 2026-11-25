"""Task 9: release columns, migration 0018 (offline, in-memory SQLite) and the ingestion backfill decisions.

Nothing here touches PostgreSQL: the migration runs against sqlite:// through alembic's Operations/MigrationContext,
and the ingestion decisions run against fake document objects.
"""

import importlib.util
import logging
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

MIGRATION_PATH = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0018_document_sap_release.py"


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_0018", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(module, engine, fn="upgrade"):
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            getattr(module, fn)()


def _columns(engine, table="documents"):
    return {c["name"]: c for c in inspect(engine).get_columns(table)}


def _engine_with_documents():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE documents (id VARCHAR(36) PRIMARY KEY, filename VARCHAR(255))"))
        conn.execute(text("INSERT INTO documents (id, filename) VALUES ('1', 'a.pdf')"))
    return engine


# ---- migration module ----

def test_migration_revision_ids_and_callables():
    module = _load_migration()
    assert module.revision == "0018_document_sap_release"
    assert module.down_revision == "0017_token_allowance_100"
    assert callable(module.upgrade) and callable(module.downgrade)


def test_migration_adds_both_nullable_columns_without_touching_data():
    module, engine = _load_migration(), _engine_with_documents()
    _run(module, engine)
    cols = _columns(engine)
    assert cols["sap_release"]["nullable"] and cols["release_checked_at"]["nullable"]
    with engine.connect() as conn:
        row = conn.execute(text("SELECT sap_release, release_checked_at FROM documents")).one()
    assert tuple(row) == (None, None)


def test_migration_is_idempotent_when_run_twice():
    module, engine = _load_migration(), _engine_with_documents()
    _run(module, engine)
    _run(module, engine)
    assert {"sap_release", "release_checked_at"} <= set(_columns(engine))


def test_migration_skips_a_missing_table():
    module, engine = _load_migration(), create_engine("sqlite://")
    _run(module, engine)
    assert not inspect(engine).has_table("documents")


def test_migration_skips_an_existing_column_and_adds_the_other():
    module, engine = _load_migration(), _engine_with_documents()
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE documents ADD COLUMN sap_release VARCHAR(100)"))
        conn.execute(text("UPDATE documents SET sap_release = 's4hana 2023'"))
    _run(module, engine)
    assert {"sap_release", "release_checked_at"} <= set(_columns(engine))
    with engine.connect() as conn:
        assert conn.execute(text("SELECT sap_release FROM documents")).scalar_one() == "s4hana 2023"


def test_model_declares_the_release_columns():
    from backend.app.models.document import Document

    table = Document.__table__
    assert table.c.sap_release.nullable and table.c.release_checked_at.nullable
    assert table.c.sap_release.type.length == 100


# ---- ingestion decisions ----

def _doc(**kw):
    base = dict(filename="a.pdf", title="Guide", sap_release=None, release_checked_at=None)
    base.update(kw)
    return SimpleNamespace(**base)


PAGES_2023 = [{"page_number": 1, "text": "Applies to: SAP S/4HANA 2023"}]
PAGES_NONE = [{"page_number": 1, "text": "Billing overview"}]


def test_unchanged_document_never_checked_is_backfilled_and_committed(monkeypatch):
    from backend.app.ingestion import ingest

    extract = MagicMock(return_value=PAGES_2023)
    monkeypatch.setattr(ingest.document_service, "extract_document_pages", extract)
    db, doc = MagicMock(), _doc()
    assert ingest.backfill_release_if_unchecked(db, doc, Path("a.pdf"), "ref") is True
    assert doc.sap_release == "s4hana 2023"
    assert isinstance(doc.release_checked_at, datetime)
    db.commit.assert_called_once()
    extract.assert_called_once()


def test_unchanged_unmarked_document_records_the_check_with_null_release(monkeypatch):
    from backend.app.ingestion import ingest

    monkeypatch.setattr(ingest.document_service, "extract_document_pages", MagicMock(return_value=PAGES_NONE))
    doc = _doc()
    assert ingest.backfill_release_if_unchecked(MagicMock(), doc, Path("a.pdf"), "ref") is True
    assert doc.sap_release is None  # never an empty string
    assert isinstance(doc.release_checked_at, datetime)


def test_unchanged_document_already_checked_is_never_reparsed(monkeypatch):
    from backend.app.ingestion import ingest

    extract = MagicMock()
    monkeypatch.setattr(ingest.document_service, "extract_document_pages", extract)
    checked = datetime(2026, 1, 1)
    db, doc = MagicMock(), _doc(release_checked_at=checked, sap_release="ecc6.0")
    assert ingest.backfill_release_if_unchecked(db, doc, Path("a.pdf"), "ref") is False
    extract.assert_not_called()
    db.commit.assert_not_called()
    assert (doc.sap_release, doc.release_checked_at) == ("ecc6.0", checked)


def test_backfill_extraction_failure_leaves_checked_at_null_and_logs_without_content(monkeypatch, caplog):
    from backend.app.ingestion import ingest

    def boom(path):
        raise RuntimeError("secret-content-xyz")

    monkeypatch.setattr(ingest.document_service, "extract_document_pages", boom)
    db, doc = MagicMock(), _doc()
    with caplog.at_level(logging.WARNING, logger="ingestion"):
        assert ingest.backfill_release_if_unchecked(db, doc, Path("a.pdf"), "ref123") is False
    assert doc.release_checked_at is None and doc.sap_release is None
    db.commit.assert_not_called()
    assert "ref123" in caplog.text
    assert "secret-content-xyz" not in caplog.text and "a.pdf" not in caplog.text


def test_changed_document_resets_then_redetects():
    from backend.app.ingestion import ingest

    doc = _doc(sap_release="ecc6.0", release_checked_at=datetime(2026, 1, 1))
    ingest.reset_document_release(doc)
    assert (doc.sap_release, doc.release_checked_at) == (None, None)
    ingest.record_document_release(doc, PAGES_2023)
    assert doc.sap_release == "s4hana 2023" and isinstance(doc.release_checked_at, datetime)


def test_changed_document_with_no_release_ends_null_but_checked():
    from backend.app.ingestion import ingest

    doc = _doc(sap_release="ecc6.0", release_checked_at=datetime(2026, 1, 1))
    ingest.reset_document_release(doc)
    ingest.record_document_release(doc, PAGES_NONE)
    assert doc.sap_release is None and doc.release_checked_at is not None
