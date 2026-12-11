"""Knowledge Intelligence: source registry, update queue, versions, notifications, email outbox/inbound log,
and documents.kb_state (only 'active' documents are retrieved). Additive; existing rows stay active.

Revision ID: 0026_knowledge_intelligence
Revises: 0025_user_mfa
"""
from alembic import op
import sqlalchemy as sa

revision = "0026_knowledge_intelligence"
down_revision = "0025_user_mfa"
branch_labels = None
depends_on = None

TABLES = ("email_inbound", "email_outbox", "notification_receipts", "notifications", "knowledge_monitor_state",
          "knowledge_versions", "knowledge_approval_tokens", "knowledge_update_events", "knowledge_updates",
          "knowledge_sources")


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    # A fresh database gets documents from the baseline (present-day model), which already has kb_state.
    if "kb_state" not in {c["name"] for c in inspector.get_columns("documents")}:
        op.add_column("documents", sa.Column("kb_state", sa.String(length=16), nullable=False,
                                             server_default=sa.text("'active'")))
        op.create_index("ix_documents_kb_state", "documents", ["kb_state"])
    if "knowledge_sources" in inspector.get_table_names():
        return
    op.create_table(
        "knowledge_sources",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("key", sa.String(length=64), nullable=False, unique=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("product_category", sa.String(length=64), nullable=False),
        sa.Column("official_location", sa.String(length=1000), nullable=True),
        sa.Column("access_mechanism", sa.String(length=32), nullable=False, server_default="not_configured"),
        sa.Column("authorization_status", sa.String(length=16), nullable=False, server_default="unauthorized"),
        sa.Column("may_discover", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("may_collect", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("may_store", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("may_embed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("may_redistribute", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("may_train", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("usage_notes", sa.Text(), nullable=True),
        sa.Column("authorized_by", sa.String(length=36), nullable=True),
        sa.Column("authorized_at", sa.DateTime(), nullable=True),
        sa.Column("allowed_groups", sa.JSON(), nullable=False, server_default='["all"]'),
        sa.Column("config", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("sync_interval_hours", sa.Integer(), nullable=False, server_default="24"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="idle"),
        sa.Column("last_checked_at", sa.DateTime(), nullable=True),
        sa.Column("last_success_at", sa.DateTime(), nullable=True),
        sa.Column("last_change_at", sa.DateTime(), nullable=True),
        sa.Column("next_check_at", sa.DateTime(), nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("fetch_state", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "knowledge_updates",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("ref", sa.String(length=32), nullable=False, unique=True),
        sa.Column("source_id", sa.String(length=36), sa.ForeignKey("knowledge_sources.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("item_key", sa.String(length=1000), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("content_path", sa.String(length=1024), nullable=True),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("canonical_url", sa.String(length=1000), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("detected_at", sa.DateTime(), nullable=False),
        sa.Column("sap_product", sa.String(length=100), nullable=True),
        sa.Column("sap_modules", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("sap_release", sa.String(length=100), nullable=True),
        sa.Column("edition", sa.String(length=100), nullable=True),
        sa.Column("effective_at", sa.DateTime(), nullable=True),
        sa.Column("classification", sa.String(length=16), nullable=False),
        sa.Column("relevance", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("analysis", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("requires_expert", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("state_changed_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_reminded_at", sa.DateTime(), nullable=True),
        sa.Column("approved_by", sa.String(length=36), nullable=True),
        sa.Column("approved_via", sa.String(length=16), nullable=True),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("approved_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("previous_update_id", sa.String(length=36), sa.ForeignKey("knowledge_updates.id", ondelete="SET NULL"), nullable=True),
        sa.Column("superseded_by_id", sa.String(length=36), sa.ForeignKey("knowledge_updates.id", ondelete="SET NULL"), nullable=True),
        sa.Column("document_id", sa.String(length=36), sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("progress", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("evaluation", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("version_id", sa.String(length=36), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("source_id", "item_key", "fingerprint", name="uq_knowledge_update_revision"),
    )
    op.create_index("ix_knowledge_updates_source_id", "knowledge_updates", ["source_id"])
    op.create_index("ix_knowledge_updates_state", "knowledge_updates", ["state"])
    op.create_index("ix_knowledge_updates_document_id", "knowledge_updates", ["document_id"])
    op.create_table(
        "knowledge_update_events",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("update_id", sa.String(length=36), sa.ForeignKey("knowledge_updates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("from_state", sa.String(length=20), nullable=True),
        sa.Column("to_state", sa.String(length=20), nullable=False),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=True),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_knowledge_update_events_update_id", "knowledge_update_events", ["update_id"])
    op.create_index("ix_knowledge_update_events_created_at", "knowledge_update_events", ["created_at"])
    op.create_table(
        "knowledge_approval_tokens",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("update_id", sa.String(length=36), sa.ForeignKey("knowledge_updates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("message_id_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("recipient", sa.String(length=320), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_knowledge_approval_tokens_update_id", "knowledge_approval_tokens", ["update_id"])
    op.create_table(
        "knowledge_versions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("number", sa.Integer(), nullable=False, unique=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("update_id", sa.String(length=36), sa.ForeignKey("knowledge_updates.id", ondelete="SET NULL"), nullable=True),
        sa.Column("document_id", sa.String(length=36), nullable=True),
        sa.Column("retired_document_id", sa.String(length=36), nullable=True),
        sa.Column("source_revision", sa.String(length=64), nullable=True),
        sa.Column("sap_modules", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("approved_by", sa.String(length=36), nullable=True),
        sa.Column("approved_via", sa.String(length=16), nullable=True),
        sa.Column("created_by", sa.String(length=64), nullable=True),
        sa.Column("chunks_added", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chunks_retired", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("evaluation", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("rolled_back_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "knowledge_monitor_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_tick_at", sa.DateTime(), nullable=True),
        sa.Column("last_tick_error", sa.String(length=64), nullable=True),
        sa.Column("last_email_poll_at", sa.DateTime(), nullable=True),
        sa.Column("email_status", sa.String(length=32), nullable=True),
        sa.Column("email_checked_at", sa.DateTime(), nullable=True),
    )
    op.create_table(
        "notifications",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("dedupe_key", sa.String(length=200), nullable=False, unique=True),
        sa.Column("audience", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("update_id", sa.String(length=36), sa.ForeignKey("knowledge_updates.id", ondelete="CASCADE"), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_notifications_audience", "notifications", ["audience"])
    op.create_index("ix_notifications_update_id", "notifications", ["update_id"])
    op.create_index("ix_notifications_created_at", "notifications", ["created_at"])
    op.create_table(
        "notification_receipts",
        sa.Column("notification_id", sa.String(length=36), sa.ForeignKey("notifications.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("read_at", sa.DateTime(), nullable=True),
        sa.Column("dismissed_at", sa.DateTime(), nullable=True),
        sa.Column("snoozed_until", sa.DateTime(), nullable=True),
    )
    op.create_table(
        "email_outbox",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("dedupe_key", sa.String(length=200), nullable=False, unique=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("update_id", sa.String(length=36), sa.ForeignKey("knowledge_updates.id", ondelete="SET NULL"), nullable=True),
        sa.Column("recipient", sa.String(length=320), nullable=False),
        sa.Column("subject", sa.String(length=300), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("message_id", sa.String(length=255), nullable=False),
        sa.Column("in_reply_to", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_email_outbox_update_id", "email_outbox", ["update_id"])
    op.create_index("ix_email_outbox_status", "email_outbox", ["status"])
    op.create_table(
        "email_inbound",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("message_id_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("sender", sa.String(length=320), nullable=True),
        sa.Column("update_id", sa.String(length=36), sa.ForeignKey("knowledge_updates.id", ondelete="SET NULL"), nullable=True),
        sa.Column("command", sa.String(length=16), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=64), nullable=True),
        sa.Column("received_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_email_inbound_update_id", "email_inbound", ["update_id"])
    op.create_index("ix_email_inbound_received_at", "email_inbound", ["received_at"])


def downgrade() -> None:
    for name in TABLES:
        op.drop_table(name)
    op.drop_index("ix_documents_kb_state", table_name="documents")
    op.drop_column("documents", "kb_state")
