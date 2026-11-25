"""BRIM knowledge folders: per-document folder assignment, module mappings and preliminary topic evidence.

Three new tables only; no existing table is altered. Read by the Super Admin BRIM pages, never by retrieval.

Revision ID: 0020_document_categories
Revises: 0019_chunk_embedding_profiles
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0020_document_categories"
down_revision = "0019_chunk_embedding_profiles"
branch_labels = None
depends_on = None


def _document_fk():
    return sa.ForeignKey("documents.id", ondelete="CASCADE")


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if not inspector.has_table("documents"):
        return

    if not inspector.has_table("document_categories"):
        op.create_table(
            "document_categories",
            sa.Column("document_id", sa.String(length=36), _document_fk(), primary_key=True),
            sa.Column("category", sa.String(length=32), nullable=False),
            sa.Column("auto_category", sa.String(length=32), nullable=False),
            sa.Column("source", sa.String(length=10), nullable=False, server_default="auto"),
            sa.Column("reason", sa.String(length=32), nullable=True),
            sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
            sa.Column("state", sa.String(length=16), nullable=False, server_default="pending"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_error", sa.String(length=64), nullable=True),
            sa.Column("classifier_version", sa.String(length=16), nullable=True),
            sa.Column("taxonomy_version", sa.String(length=16), nullable=True),
            sa.Column("source_file_hash", sa.String(length=64), nullable=True),
            sa.Column("chunk_signature", sa.String(length=64), nullable=True),
            sa.Column("moved_by", sa.String(length=36), nullable=True),
            sa.Column("classified_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_document_categories_category", "document_categories", ["category"])

    if not inspector.has_table("document_module_mappings"):
        op.create_table(
            "document_module_mappings",
            sa.Column("document_id", sa.String(length=36), _document_fk(), primary_key=True),
            sa.Column("module", sa.String(length=16), primary_key=True),
            sa.Column("role", sa.String(length=10), nullable=False),
            sa.Column("share", sa.Float(), nullable=False),
            sa.Column("chunk_count", sa.Integer(), nullable=False),
            sa.Column("classifier_version", sa.String(length=16), nullable=False),
        )

    if not inspector.has_table("document_topic_evidence"):
        op.create_table(
            "document_topic_evidence",
            sa.Column("document_id", sa.String(length=36), _document_fk(), primary_key=True),
            sa.Column("topic_id", sa.String(length=64), primary_key=True),
            sa.Column("taxonomy_version", sa.String(length=16), primary_key=True),
            sa.Column("evidence_kind", sa.String(length=16), primary_key=True),
            sa.Column("matched_chunks", sa.Integer(), nullable=False),
            sa.Column("authoritative_chunks", sa.Integer(), nullable=False),
        )
        op.create_index("ix_document_topic_evidence_topic", "document_topic_evidence", ["topic_id"])


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    if inspector.has_table("document_topic_evidence"):
        op.drop_index("ix_document_topic_evidence_topic", table_name="document_topic_evidence")
        op.drop_table("document_topic_evidence")
    if inspector.has_table("document_module_mappings"):
        op.drop_table("document_module_mappings")
    if inspector.has_table("document_categories"):
        op.drop_index("ix_document_categories_category", table_name="document_categories")
        op.drop_table("document_categories")
