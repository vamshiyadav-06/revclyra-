"""Free token allowance is now 1,000,000 tokens (was 100), charged at the LLM tokens each answer consumes.

users.token_balance_milli holds thousandths of a token, so 1,000,000 tokens is 1,000,000,000: about half the
INTEGER range. The column becomes BIGINT so the configured allowance (settings.TOKEN_ALLOWANCE) has headroom.
Every existing wallet below the new allowance is raised to it once, so current users get the new allowance
immediately instead of at their next refill. Refill dates (token_refill_at) and every other account column are
left as they are, so the three-day cycle continues unchanged. Idempotent.

Downgrade restores the 100-token default and INTEGER type, capping balances at 100 tokens (as 0017 did).

Revision ID: 0027_token_allowance_1m
Revises: 0026_knowledge_intelligence
Create Date: 2026-12-15
"""
from alembic import op
from sqlalchemy import inspect, text

revision = "0027_token_allowance_1m"
down_revision = "0026_knowledge_intelligence"
branch_labels = None
depends_on = None

NEW_ALLOWANCE_MILLI = 1_000_000 * 1000
OLD_ALLOWANCE_MILLI = 100 * 1000


def _has_wallet(bind) -> bool:
    inspector = inspect(bind)
    return inspector.has_table("users") and "token_balance_milli" in {c["name"] for c in inspector.get_columns("users")}


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_wallet(bind):
        return
    bind.execute(text("ALTER TABLE users ALTER COLUMN token_balance_milli TYPE BIGINT"))
    bind.execute(text(f"ALTER TABLE users ALTER COLUMN token_balance_milli SET DEFAULT {NEW_ALLOWANCE_MILLI}"))
    bind.execute(text("UPDATE users SET token_balance_milli = :allowance WHERE token_balance_milli < :allowance"),
                 {"allowance": NEW_ALLOWANCE_MILLI})


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_wallet(bind):
        return
    bind.execute(text("UPDATE users SET token_balance_milli = :allowance WHERE token_balance_milli > :allowance"),
                 {"allowance": OLD_ALLOWANCE_MILLI})
    bind.execute(text(f"ALTER TABLE users ALTER COLUMN token_balance_milli SET DEFAULT {OLD_ALLOWANCE_MILLI}"))
    bind.execute(text("ALTER TABLE users ALTER COLUMN token_balance_milli TYPE INTEGER"))
