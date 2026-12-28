"""Token optimizer: per-request optimization analytics, admin settings, and two nullable columns on
llm_usage_events (optimization_id, cached_tokens). Additive and reversible; no existing data is changed.

Revision ID: 0030_token_optimizer
Revises: 0029_llm_resources
"""
from alembic import op
import sqlalchemy as sa

revision = "0030_token_optimizer"
down_revision = "0029_llm_resources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing = set(inspector.get_table_names())
    if "llm_usage_events" in existing:
        columns = {c["name"] for c in inspector.get_columns("llm_usage_events")}
        if "optimization_id" not in columns:
            op.add_column("llm_usage_events", sa.Column("optimization_id", sa.String(64), nullable=True))
        if "cached_tokens" not in columns:
            op.add_column("llm_usage_events", sa.Column("cached_tokens", sa.Integer(), nullable=True))
        indexes = {i["name"] for i in inspector.get_indexes("llm_usage_events")}
        if "ix_llm_usage_events_optimization" not in indexes:
            op.create_index("ix_llm_usage_events_optimization", "llm_usage_events", ["optimization_id"])
    if "token_optimization_events" not in existing:
        op.create_table(
            "token_optimization_events",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("request_id", sa.String(64), nullable=True),
            sa.Column("user_id", sa.String(36), nullable=True),
            sa.Column("conversation_id", sa.String(36), nullable=True),
            sa.Column("path", sa.String(20), nullable=False),
            sa.Column("mode", sa.String(10), nullable=False),
            sa.Column("applied", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("reason", sa.String(40), nullable=True),
            sa.Column("complexity", sa.String(10), nullable=False),
            sa.Column("token_method", sa.String(12), nullable=False),
            sa.Column("counting_model", sa.String(200), nullable=True),
            sa.Column("original_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("optimized_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("sent_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("profile_total", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("effective_total", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("mandatory_overflow", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("output_reserve", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("budget_ok", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("optimizer_ms", sa.Float(), nullable=True),
            sa.Column("details", sa.Text(), nullable=True),
        )
        op.create_index("ix_token_opt_events_created", "token_optimization_events", ["created_at"])
        op.create_index("ix_token_opt_events_user_created", "token_optimization_events", ["user_id", "created_at"])
        op.create_index("ix_token_opt_events_conversation", "token_optimization_events", ["conversation_id"])
        op.create_index("ix_token_opt_events_request", "token_optimization_events", ["request_id"])
    if "token_optimizer_settings" not in existing:
        op.create_table(
            "token_optimizer_settings",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("settings", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.Column("updated_by", sa.String(36), nullable=True),
        )


def downgrade() -> None:
    op.drop_table("token_optimizer_settings")
    op.drop_table("token_optimization_events")
    op.drop_index("ix_llm_usage_events_optimization", table_name="llm_usage_events")
    op.drop_column("llm_usage_events", "cached_tokens")
    op.drop_column("llm_usage_events", "optimization_id")
