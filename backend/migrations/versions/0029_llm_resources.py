"""LLM resource management: per-call usage history, resource events, admin settings and per-user limits.
Additive; no existing table is changed.

Revision ID: 0029_llm_resources
Revises: 0028_citation_source_url
"""
from alembic import op
import sqlalchemy as sa

revision = "0029_llm_resources"
down_revision = "0028_citation_source_url"
branch_labels = None
depends_on = None


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "llm_usage_events" not in existing:  # a fresh database gets these tables from the present-day models
        op.create_table(
            "llm_usage_events",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("user_id", sa.String(36), nullable=True),
            sa.Column("request_id", sa.String(64), nullable=True),
            sa.Column("provider", sa.String(20), nullable=False),
            sa.Column("model", sa.String(200), nullable=False),
            sa.Column("key_label", sa.String(40), nullable=True),
            sa.Column("quota_group", sa.String(64), nullable=True),
            sa.Column("purpose", sa.String(40), nullable=True),
            sa.Column("status", sa.String(24), nullable=False),
            sa.Column("failure_category", sa.String(40), nullable=True),
            sa.Column("input_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("output_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("tokens_estimated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("latency_ms", sa.Float(), nullable=True),
        )
        op.create_index("ix_llm_usage_events_user_created", "llm_usage_events", ["user_id", "created_at"])
        op.create_index("ix_llm_usage_events_created", "llm_usage_events", ["created_at"])
    if "llm_resource_events" not in existing:
        op.create_table(
            "llm_resource_events",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("kind", sa.String(32), nullable=False),
            sa.Column("reason", sa.String(64), nullable=True),
            sa.Column("user_id", sa.String(36), nullable=True),
            sa.Column("request_id", sa.String(64), nullable=True),
            sa.Column("detail", sa.Text(), nullable=True),
        )
        op.create_index("ix_llm_resource_events_created", "llm_resource_events", ["created_at"])
    if "llm_resource_settings" not in existing:
        op.create_table(
            "llm_resource_settings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("settings", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("updated_by", sa.String(36), nullable=True),
        )
    if "llm_user_limits" not in existing:
        op.create_table(
            "llm_user_limits",
            sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("daily_tokens", sa.Integer(), nullable=True),
            sa.Column("monthly_tokens", sa.Integer(), nullable=True),
            sa.Column("max_concurrent", sa.Integer(), nullable=True),
            sa.Column("priority", sa.Integer(), nullable=False, server_default=sa.text("1")),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("updated_by", sa.String(36), nullable=True),
        )


def downgrade() -> None:
    for table in ("llm_user_limits", "llm_resource_settings", "llm_resource_events", "llm_usage_events"):
        op.drop_table(table)
