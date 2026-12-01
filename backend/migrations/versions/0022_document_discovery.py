"""Durable chat-scoped adaptive document discovery sessions.

Revision ID: 0022_document_discovery
Revises: 0021_ingestion_queue
"""
from alembic import op
import sqlalchemy as sa

revision = "0022_document_discovery"
down_revision = "0021_ingestion_queue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "document_discovery_sessions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chat_id", sa.String(length=36), sa.ForeignKey("chats.id", ondelete="CASCADE"), nullable=False),
        sa.Column("document_type", sa.String(length=40), nullable=False, server_default="rfp"),
        sa.Column("status", sa.String(length=40), nullable=False, server_default="analyzing"),
        sa.Column("initial_request", sa.Text(), nullable=False),
        sa.Column("requirements_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("questions_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("answers_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_document_discovery_sessions_user_id", "document_discovery_sessions", ["user_id"])
    op.create_index("ix_document_discovery_sessions_chat_id", "document_discovery_sessions", ["chat_id"])


def downgrade() -> None:
    op.drop_index("ix_document_discovery_sessions_chat_id", table_name="document_discovery_sessions")
    op.drop_index("ix_document_discovery_sessions_user_id", table_name="document_discovery_sessions")
    op.drop_table("document_discovery_sessions")
