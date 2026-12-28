"""Merge the two migration branches that split at 0026: the token wallet (0027_token_allowance_1m,
0028_message_tokens_charged) and GitHub ingestion / LLM resources / token optimizer (0027_github_ingestion ..
0030_token_optimizer). No schema change; it only gives Alembic a single head again.

Revision ID: 0031_merge_wallet_optimizer
Revises: 0028_message_tokens_charged, 0030_token_optimizer
"""

revision = "0031_merge_wallet_optimizer"
down_revision = ("0028_message_tokens_charged", "0030_token_optimizer")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
