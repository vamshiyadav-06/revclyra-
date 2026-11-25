"""BRIM knowledge folders, Task 3: migration 0020 (offline, in-memory SQLite) and the ORM models.

Spec §5.4 and §10.3/§10.4/§10.9: three new tables, nothing existing altered.
"""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

MIGRATION_PATH = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0020_document_categories.py"

CATEGORY_COLUMNS = {
    "document_id", "category", "auto_category", "source", "reason", "confidence", "state", "attempts",
    "last_error", "classifier_version", "taxonomy_version", "source_file_hash", "chunk_signature", "moved_by",
    "classified_at", "updated_at",
}
MAPPING_COLUMNS = {"document_id", "module", "role", "share", "chunk_count", "classifier_version"}
EVIDENCE_COLUMNS = {"document_id", "topic_id", "taxonomy_version", "evidence_kind", "matched_chunks",
                    "authoritative_chunks"}
NEW_TABLES = ("document_categories", "document_module_mappings", "document_topic_evidence")


def _load():
    spec = importlib.util.spec_from_file_location("migration_0020", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(module, engine, fn="upgrade"):
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            getattr(module, fn)()


def _engine(with_documents=True):
    engine = create_engine("sqlite://")
    if with_documents:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE documents (id VARCHAR(36) PRIMARY KEY, filename VARCHAR(255))"))
            conn.execute(text("INSERT INTO documents (id, filename) VALUES ('1', 'a.pdf')"))
    return engine


def _cols(engine, table):
    return {c["name"] for c in inspect(engine).get_columns(table)}


def test_revision_ids_follow_the_single_head():
    module = _load()
    assert module.revision == "0020_document_categories"
    assert module.down_revision == "0019_chunk_embedding_profiles"


def test_upgrade_creates_the_three_tables_with_columns():
    module, engine = _load(), _engine()
    _run(module, engine)
    assert _cols(engine, "document_categories") == CATEGORY_COLUMNS
    assert _cols(engine, "document_module_mappings") == MAPPING_COLUMNS
    assert _cols(engine, "document_topic_evidence") == EVIDENCE_COLUMNS
    insp = inspect(engine)
    assert insp.get_pk_constraint("document_module_mappings")["constrained_columns"] == ["document_id", "module"]
    assert insp.get_pk_constraint("document_topic_evidence")["constrained_columns"] == [
        "document_id", "topic_id", "taxonomy_version", "evidence_kind"]
    for table in NEW_TABLES:
        fks = insp.get_foreign_keys(table)
        assert fks and fks[0]["referred_table"] == "documents" and fks[0]["options"].get("ondelete") == "CASCADE"


def test_upgrade_leaves_documents_untouched():
    module, engine = _load(), _engine()
    _run(module, engine)
    assert _cols(engine, "documents") == {"id", "filename"}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM documents")).scalar() == 1


def test_upgrade_is_idempotent():
    module, engine = _load(), _engine()
    _run(module, engine)
    _run(module, engine)
    assert set(NEW_TABLES) <= set(inspect(engine).get_table_names())


def test_upgrade_skips_without_documents_table():
    module, engine = _load(), _engine(with_documents=False)
    _run(module, engine)
    assert not set(NEW_TABLES) & set(inspect(engine).get_table_names())


def test_downgrade_drops_only_the_new_tables():
    module, engine = _load(), _engine()
    _run(module, engine)
    _run(module, engine, "downgrade")
    assert set(inspect(engine).get_table_names()) == {"documents"}


def test_models_match_the_migration():
    from backend.app.models import DocumentCategory, DocumentModuleMapping, DocumentTopicEvidence

    assert DocumentCategory.__tablename__ == "document_categories"
    assert set(DocumentCategory.__table__.columns.keys()) == CATEGORY_COLUMNS
    assert set(DocumentModuleMapping.__table__.columns.keys()) == MAPPING_COLUMNS
    assert set(DocumentTopicEvidence.__table__.columns.keys()) == EVIDENCE_COLUMNS
    # Checkpoint 2 review L2: index names agree with the migration (create_all databases can downgrade).
    assert {i.name for i in DocumentCategory.__table__.indexes} == {"ix_document_categories_category"}
    assert {i.name for i in DocumentTopicEvidence.__table__.indexes} == {"ix_document_topic_evidence_topic"}
