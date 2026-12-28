"""generated_documents: chat/message association and PDF preview state of assistant-created files.

Files the assistant creates were only described by a JSON sidecar next to the file (owner, filename), so a
conversation could not list its documents and there was nowhere to track a preview conversion. This table
records each file once (its id is the file's existing 32-hex id) with the owning user, chat and message, and
the preview conversion state used by the background worker. Additive; the file store itself is unchanged.
Idempotent.

Revision ID: 0029_generated_documents
Revises: 0028_message_tokens_charged
Create Date: 2026-12-22
"""
from alembic import op
from sqlalchemy import inspect, text

revision = "0029_generated_documents"
down_revision = "0028_message_tokens_charged"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("generated_documents"):
        return
    bind.execute(text("""
        CREATE TABLE generated_documents (
            id VARCHAR(32) PRIMARY KEY,
            user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            chat_id VARCHAR(36) REFERENCES chats(id) ON DELETE CASCADE,
            message_id VARCHAR(36) REFERENCES messages(id) ON DELETE SET NULL,
            filename VARCHAR(255) NOT NULL,
            file_format VARCHAR(16) NOT NULL,
            size_bytes INTEGER,
            preview_status VARCHAR(20) NOT NULL DEFAULT 'not_applicable',
            preview_attempts INTEGER NOT NULL DEFAULT 0,
            preview_error VARCHAR(64),
            preview_page_count INTEGER,
            preview_size_bytes INTEGER,
            preview_next_attempt_at TIMESTAMP WITHOUT TIME ZONE,
            preview_lease_until TIMESTAMP WITHOUT TIME ZONE,
            created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
            updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL
        )
    """))
    bind.execute(text("CREATE INDEX ix_generated_documents_user_id ON generated_documents (user_id)"))
    bind.execute(text("CREATE INDEX ix_generated_documents_message_id ON generated_documents (message_id)"))
    bind.execute(text("CREATE INDEX ix_generated_documents_chat_created ON generated_documents (chat_id, created_at)"))
    bind.execute(text("CREATE INDEX ix_generated_documents_preview_status ON generated_documents (preview_status)"))


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(text("DROP TABLE IF EXISTS generated_documents"))
