"""Persistent document-ingestion queue: jobs, tasks with checkpoints, staged chunks, worker heartbeats.

Additive only: four new tables and one nullable column (documents.source_path, the file's path relative to the
knowledge-base folder so uploaded folder structure is kept). Existing rows and retrieval are unchanged; a NULL
source_path keeps the old location DOCUMENTS_DIR/filename.

Revision ID: 0021_ingestion_queue
Revises: 0020_document_categories
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
from pgvector.sqlalchemy import Vector

from backend.app.config import settings

revision = "0021_ingestion_queue"
down_revision = "0020_document_categories"
branch_labels = None
depends_on = None

OPEN_TASK_PREDICATE = sa.text("status IN ('queued', 'running', 'retry_wait')")


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if not inspector.has_table("documents"):
        return

    document_columns = {c["name"] for c in inspector.get_columns("documents")}
    if "source_path" not in document_columns:
        op.add_column("documents", sa.Column("source_path", sa.String(length=1024), nullable=True))
        op.create_unique_constraint("uq_documents_source_path", "documents", ["source_path"])

    if not inspector.has_table("ingestion_jobs"):
        op.create_table(
            "ingestion_jobs",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("created_by", sa.String(length=64), nullable=True),
            sa.Column("force", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("paused_at", sa.DateTime(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_ingestion_jobs_status", "ingestion_jobs", ["status"])

    if not inspector.has_table("ingestion_tasks"):
        op.create_table(
            "ingestion_tasks",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("job_id", sa.String(length=36), sa.ForeignKey("ingestion_jobs.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("document_id", sa.String(length=36), sa.ForeignKey("documents.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("previous_status", sa.String(length=50), nullable=True),
            sa.Column("cost_units", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
            sa.Column("next_attempt_at", sa.DateTime(), nullable=True),
            sa.Column("lease_owner", sa.String(length=128), nullable=True),
            sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
            sa.Column("next_page", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("total_pages", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("chunks_staged", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("chunks_indexed", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("stage", sa.String(length=120), nullable=False, server_default="Queued"),
            sa.Column("error_code", sa.String(length=64), nullable=True),
            sa.Column("enqueued_at", sa.DateTime(), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_ingestion_tasks_job_id", "ingestion_tasks", ["job_id"])
        op.create_index("ix_ingestion_tasks_document_id", "ingestion_tasks", ["document_id"])
        op.create_index("ix_ingestion_tasks_status", "ingestion_tasks", ["status"])
        op.create_index("ix_ingestion_tasks_updated_at", "ingestion_tasks", ["updated_at"])
        op.create_index("ix_ingestion_tasks_claim", "ingestion_tasks", ["job_id", "status", "cost_units"])
        op.create_index("uq_ingestion_tasks_open_document", "ingestion_tasks", ["document_id"], unique=True,
                        postgresql_where=OPEN_TASK_PREDICATE)

    if not inspector.has_table("ingestion_staged_chunks"):
        op.create_table(
            "ingestion_staged_chunks",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("task_id", sa.String(length=36), sa.ForeignKey("ingestion_tasks.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("document_id", sa.String(length=36), sa.ForeignKey("documents.id", ondelete="CASCADE"),
                      nullable=False),
            sa.Column("document_name", sa.String(length=255), nullable=False),
            sa.Column("chunk_index", sa.Integer(), nullable=False),
            sa.Column("page_number", sa.Integer(), nullable=False),
            sa.Column("section", sa.String(length=255), nullable=True),
            sa.Column("chunk_text", sa.Text(), nullable=False),
            sa.Column("metadata_json", sa.Text(), nullable=True),
            # Same size as document_chunks.embedding, so promotion is a plain INSERT ... SELECT.
            sa.Column("embedding", Vector(settings.EMBEDDING_DIM), nullable=False),
            sa.Column("embedding_model", sa.String(length=255), nullable=False),
            sa.Column("embedding_version", sa.String(length=64), nullable=False),
            sa.UniqueConstraint("task_id", "chunk_index", name="uq_ingestion_staged_chunks_task_index"),
        )
        op.create_index("ix_ingestion_staged_chunks_task_id", "ingestion_staged_chunks", ["task_id"])
        op.create_index("ix_ingestion_staged_chunks_document_id", "ingestion_staged_chunks", ["document_id"])

    if not inspector.has_table("ingestion_workers"):
        op.create_table(
            "ingestion_workers",
            sa.Column("id", sa.String(length=128), primary_key=True),
            sa.Column("hostname", sa.String(length=255), nullable=True),
            sa.Column("pid", sa.Integer(), nullable=True),
            sa.Column("mode", sa.String(length=16), nullable=False),
            sa.Column("concurrency", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("active_tasks", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("throttle_reason", sa.String(length=64), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    for table in ("ingestion_workers", "ingestion_staged_chunks", "ingestion_tasks", "ingestion_jobs"):
        if inspector.has_table(table):
            op.drop_table(table)
    if inspector.has_table("documents"):
        document_columns = {c["name"] for c in inspector.get_columns("documents")}
        if "source_path" in document_columns:
            op.drop_constraint("uq_documents_source_path", "documents", type_="unique")
            op.drop_column("documents", "source_path")
