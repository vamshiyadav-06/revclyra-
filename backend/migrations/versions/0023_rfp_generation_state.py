"""Persist approved snapshots and RFP generation/verification state.

Revision ID: 0023_rfp_generation_state
Revises: 0022_document_discovery
"""
from alembic import op
import sqlalchemy as sa


revision = "0023_rfp_generation_state"
down_revision = "0022_document_discovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("document_discovery_sessions", sa.Column("approved_snapshot_json", sa.Text(), nullable=True))
    op.add_column("document_discovery_sessions", sa.Column("approved_snapshot_sha256", sa.String(length=64), nullable=True))
    op.add_column("document_discovery_sessions", sa.Column("generation_json", sa.Text(), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column("document_discovery_sessions", "generation_json")
    op.drop_column("document_discovery_sessions", "approved_snapshot_sha256")
    op.drop_column("document_discovery_sessions", "approved_snapshot_json")
