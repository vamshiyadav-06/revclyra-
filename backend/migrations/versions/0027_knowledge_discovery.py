"""Knowledge Intelligence automatic discovery: the history of documents found by discovery scans, and the report of
each source's last scan. Additive; existing sources and updates are unchanged.

Revision ID: 0027_knowledge_discovery
Revises: 0026_knowledge_intelligence
"""
from alembic import op
import sqlalchemy as sa

revision = "0027_knowledge_discovery"
down_revision = "0026_knowledge_intelligence"
branch_labels = None
depends_on = None

TABLE = "knowledge_discovered_documents"


def upgrade() -> None:
    # A fresh database gets present-day models from the baseline, so both objects can already exist.
    inspector = sa.inspect(op.get_bind())
    if "last_scan" not in {c["name"] for c in inspector.get_columns("knowledge_sources")}:
        op.add_column("knowledge_sources", sa.Column("last_scan", sa.JSON(), nullable=True))
    if TABLE in inspector.get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("source_id", sa.String(length=36), sa.ForeignKey("knowledge_sources.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("doc_key", sa.String(length=64), nullable=False),
        sa.Column("url", sa.String(length=1000), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("sap_document_id", sa.String(length=255), nullable=True),
        sa.Column("version", sa.String(length=64), nullable=True),
        sa.Column("source_updated", sa.String(length=64), nullable=True),
        sa.Column("found_by", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("last_outcome", sa.String(length=64), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("update_id", sa.String(length=36), sa.ForeignKey("knowledge_updates.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("source_id", "doc_key", name="uq_knowledge_discovered_document"),
    )


def downgrade() -> None:
    op.drop_table(TABLE)
    op.drop_column("knowledge_sources", "last_scan")
