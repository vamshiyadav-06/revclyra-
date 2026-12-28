"""Merge the knowledge-discovery and token-wallet migration branches.

Both 0027_knowledge_discovery (feature/ki-rfp-improvements) and 0027_token_allowance_1m -> 0028_message_tokens_charged
(main) revise 0026_knowledge_intelligence. They touch independent tables, so no ordering is required; this revision
only joins the two heads so `alembic upgrade head` and get_current_head() see a single head again. No schema change.

Revision ID: 0029_merge_discovery_and_tokens
Revises: 0027_knowledge_discovery, 0028_message_tokens_charged
Create Date: 2026-12-23
"""

revision = "0029_merge_discovery_and_tokens"
down_revision = ("0027_knowledge_discovery", "0028_message_tokens_charged")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
