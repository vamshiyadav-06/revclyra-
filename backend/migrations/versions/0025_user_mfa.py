"""Add optional encrypted TOTP enrollment; never changes existing account state."""
from alembic import op
import sqlalchemy as sa

revision = "0025_user_mfa"
down_revision = "0024_document_source_path_unique"
branch_labels = None
depends_on = None


def upgrade():
    # The baseline migration builds present-day models for a fresh DB.
    bind = op.get_bind()
    if "user_mfa" not in sa.inspect(bind).get_table_names():
        op.create_table("user_mfa",
            sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("secret_ciphertext", sa.Text()), sa.Column("pending_ciphertext", sa.Text()),
            sa.Column("pending_expires_at", sa.DateTime()),
            sa.Column("last_counter", sa.BigInteger(), nullable=False, server_default="-1"),
            sa.Column("recovery_hashes", sa.JSON(), nullable=False, server_default="[]"))


def downgrade():
    op.drop_table("user_mfa")
