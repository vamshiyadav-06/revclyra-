"""Join upstream main with the staged-embedding migration branch.

Revision ID: 0033_merge_main_staged
Revises: 0032_merge_main_and_optimizer, 0030_ingestion_staged_embeddings
"""

revision = "0033_merge_main_staged"
down_revision = ("0032_merge_main_and_optimizer", "0030_ingestion_staged_embeddings")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
