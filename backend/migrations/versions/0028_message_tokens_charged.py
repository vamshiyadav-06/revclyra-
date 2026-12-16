"""messages.tokens_charged: the figure an answer was charged and shown as consumed.

Since 2026-12-15 an answer that called a model is charged a random figure up to TOKEN_MAX_CHARGE_PER_ANSWER
(owner decision); the real consumption stays in tokens_used. Storing the charged figure keeps the wallet, the
answer badge and the chat history consistent. Additive and nullable: older answers keep NULL and show the
capped real figure. Idempotent.

Revision ID: 0028_message_tokens_charged
Revises: 0027_token_allowance_1m
Create Date: 2026-12-15
"""
from alembic import op
from sqlalchemy import inspect, text

revision = "0028_message_tokens_charged"
down_revision = "0027_token_allowance_1m"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("messages"):
        bind.execute(text("ALTER TABLE messages ADD COLUMN IF NOT EXISTS tokens_charged INTEGER"))


def downgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("messages"):
        bind.execute(text("ALTER TABLE messages DROP COLUMN IF EXISTS tokens_charged"))
