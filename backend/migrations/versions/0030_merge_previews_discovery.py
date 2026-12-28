"""Merge the document-preview and knowledge-discovery migration branches.

0029_generated_documents (main, document previews) and 0029_merge_discovery_and_tokens (merge/ki-rfp-improvements)
both descend from 0028_message_tokens_charged. They touch independent tables, so no ordering is required; this
revision only joins the two heads so `alembic upgrade head` and get_current_head() see a single head again.
No schema change.

Revision ID: 0030_merge_previews_discovery
Revises: 0029_generated_documents, 0029_merge_discovery_and_tokens
Create Date: 2026-12-23
"""

revision = "0030_merge_previews_discovery"
down_revision = ("0029_generated_documents", "0029_merge_discovery_and_tokens")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
