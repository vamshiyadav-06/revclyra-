"""Original source URL on knowledge-base citations (crawled GitHub files and web pages), shown to admins only.

Citations deliberately store no chunk id ("chunk-ref"), so the URL is resolved when the citation is written.

Revision ID: 0028_citation_source_url
Revises: 0027_github_ingestion
"""
from alembic import op
import sqlalchemy as sa

revision = "0028_citation_source_url"
down_revision = "0027_github_ingestion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("citations")}
    if "source_url" not in columns:  # fresh databases are built from the current models
        op.add_column("citations", sa.Column("source_url", sa.String(length=2000), nullable=True))


def downgrade() -> None:
    op.drop_column("citations", "source_url")
