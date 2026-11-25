"""Add nullable document release metadata: the applicable SAP release and when it was last examined.

Additive and idempotent (skips a missing table or an existing column); no data change. Existing rows stay NULL and
are examined once by ingestion, which records release_checked_at even when no release is found.

Revision ID: 0018_document_sap_release
Revises: 0017_token_allowance_100
Create Date: 2026-11-16
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0018_document_sap_release"
down_revision = "0017_token_allowance_100"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("sap_release", sa.String(length=100)),
    ("release_checked_at", sa.DateTime()),
)


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if not inspector.has_table("documents"):
        return
    existing = {column["name"] for column in inspector.get_columns("documents")}
    for name, column_type in _COLUMNS:
        if name not in existing:
            op.add_column("documents", sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    if not inspector.has_table("documents"):
        return
    existing = {column["name"] for column in inspector.get_columns("documents")}
    for name, _ in reversed(_COLUMNS):
        if name in existing:
            op.drop_column("documents", name)
