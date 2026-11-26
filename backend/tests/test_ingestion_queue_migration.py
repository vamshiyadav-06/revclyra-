"""Migration 0021_ingestion_queue: additive tables and documents.source_path, checked on the *_test database."""

import importlib.util
from pathlib import Path

from sqlalchemy import inspect

from backend.app.database import engine
from backend.app.models import IngestionJob, IngestionStagedChunk, IngestionTask, IngestionWorkerHeartbeat

MIGRATION_PATH = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0021_ingestion_queue.py"
MODELS = (IngestionJob, IngestionTask, IngestionStagedChunk, IngestionWorkerHeartbeat)


def _load():
    spec = importlib.util.spec_from_file_location("migration_0021", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_revision_ids_follow_the_single_head():
    module = _load()
    assert module.revision == "0021_ingestion_queue"
    assert module.down_revision == "0020_document_categories"


def test_tables_match_the_models_and_documents_only_gain_source_path():
    inspector = inspect(engine)
    for model in MODELS:
        columns = {c["name"] for c in inspector.get_columns(model.__tablename__)}
        assert columns == set(model.__table__.columns.keys()), model.__tablename__
    document_columns = {c["name"]: c for c in inspector.get_columns("documents")}
    assert document_columns["source_path"]["nullable"] is True
    assert "uq_documents_source_path" in {u["name"] for u in inspector.get_unique_constraints("documents")}


def test_one_open_task_per_document_is_enforced_by_a_partial_unique_index():
    indexes = {i["name"]: i for i in inspect(engine).get_indexes("ingestion_tasks")}
    open_index = indexes["uq_ingestion_tasks_open_document"]
    assert open_index["unique"] and open_index["column_names"] == ["document_id"]
    where = str(open_index.get("dialect_options", {}).get("postgresql_where", ""))
    assert "queued" in where and "running" in where and "retry_wait" in where


def test_queue_rows_are_removed_with_their_document():
    inspector = inspect(engine)
    for table in ("ingestion_tasks", "ingestion_staged_chunks"):
        fks = {fk["referred_table"]: fk for fk in inspector.get_foreign_keys(table)}
        assert fks["documents"]["options"].get("ondelete") == "CASCADE"
