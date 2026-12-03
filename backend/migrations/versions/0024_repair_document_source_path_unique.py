
"""Repair the documents.source_path unique constraint.

Revision ID: 0024_document_source_path_unique
Revises: 0023_rfp_generation_state

Migration 0021 could add source_path without creating its unique
constraint when the column already existed. This migration repairs
that partially applied schema without disturbing existing documents.
"""

from alembic import op
import sqlalchemy as sa


revision = "0024_document_source_path_unique"
down_revision = "0023_rfp_generation_state"
branch_labels = None
depends_on = None

CONSTRAINT_NAME = "uq_documents_source_path"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("documents"):
        return

    columns = {
        column["name"]
        for column in inspector.get_columns("documents")
    }

    # Ensure the nullable column exists.
    if "source_path" not in columns:
        op.add_column(
            "documents",
            sa.Column("source_path", sa.String(length=1024), nullable=True),
        )

    # Refresh the constraint information after inspecting the table.
    inspector = sa.inspect(bind)

    unique_constraints = {
        constraint["name"]
        for constraint in inspector.get_unique_constraints("documents")
    }

    if CONSTRAINT_NAME in unique_constraints:
        return

    # Do not silently discard or rewrite duplicate source paths.
    duplicate = bind.execute(
        sa.text(
            """
            SELECT source_path, COUNT(*)
            FROM documents
            WHERE source_path IS NOT NULL
            GROUP BY source_path
            HAVING COUNT(*) > 1
            LIMIT 1
            """
        )
    ).first()

    if duplicate:
        raise RuntimeError(
            "Cannot create uq_documents_source_path: "
            f"duplicate source_path found: {duplicate[0]!r}"
        )

    op.create_unique_constraint(
        CONSTRAINT_NAME,
        "documents",
        ["source_path"],
    )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())

    if not inspector.has_table("documents"):
        return

    unique_constraints = {
        constraint["name"]
        for constraint in inspector.get_unique_constraints("documents")
    }

    if CONSTRAINT_NAME in unique_constraints:
        op.drop_constraint(
            CONSTRAINT_NAME,
            "documents",
            type_="unique",
        )
