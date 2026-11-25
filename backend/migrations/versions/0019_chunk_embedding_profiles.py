"""Add isolated, versioned document chunk embeddings for retrieval experiments.

Revision ID: 0019_chunk_embedding_profiles
Revises: 0018_document_sap_release
"""
from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy import inspect

revision = "0019_chunk_embedding_profiles"
down_revision = "0018_document_sap_release"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if not inspector.has_table("document_chunks") or inspector.has_table("chunk_embeddings"):
        return
    op.create_table(
        "chunk_embeddings",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("chunk_id", sa.String(length=36), sa.ForeignKey("document_chunks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("embedding_key", sa.String(length=100), nullable=False),
        sa.Column("model_name", sa.String(length=255), nullable=False),
        sa.Column("model_revision", sa.String(length=64), nullable=False),
        sa.Column("embedding_version", sa.String(length=64), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=False),
        sa.Column("preprocessing", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("chunk_id", "embedding_key", name="uq_chunk_embedding_profile"),
        sa.CheckConstraint("dimensions IN (384, 1024)", name="ck_chunk_embedding_dimensions"),
        sa.CheckConstraint("vector_dims(embedding) = dimensions", name="ck_chunk_embedding_vector_dimensions"),
    )
    op.create_index("ix_chunk_embeddings_chunk_id", "chunk_embeddings", ["chunk_id"])
    op.create_index("ix_chunk_embeddings_embedding_key", "chunk_embeddings", ["embedding_key"])
    op.create_table(
        "embedding_backfill_runs",
        sa.Column("run_id", sa.String(length=36), primary_key=True),
        sa.Column("embedding_key", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("processed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_chunk_id", sa.String(length=36), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    # The additive table only contains rebuildable candidate vectors. Core MiniLM vectors remain untouched.
    inspector = inspect(op.get_bind())
    if inspector.has_table("chunk_embeddings"):
        op.drop_table("chunk_embeddings")
    if inspector.has_table("embedding_backfill_runs"):
        op.drop_table("embedding_backfill_runs")
