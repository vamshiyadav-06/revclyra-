"""Join main's head (0030_merge_previews_discovery) with the feature/latest-sap-brim-updates head
(0031_merge_wallet_optimizer), so databases migrated from either line upgrade to a single head.
No schema change.

Revision ID: 0032_merge_main_and_optimizer
Revises: 0030_merge_previews_discovery, 0031_merge_wallet_optimizer
"""

revision = "0032_merge_main_and_optimizer"
down_revision = ("0030_merge_previews_discovery", "0031_merge_wallet_optimizer")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
