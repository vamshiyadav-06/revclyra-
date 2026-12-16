"""Free token wallet for individual accounts.

Every individual account has an allowance (settings.TOKEN_ALLOWANCE, 1,000,000) that is topped back up to the
full allowance every settings.TOKEN_REFILL_DAYS days (3): unused tokens do not pile up, and the refill happens
the first time the account is touched after the date (sign-in, profile, a question), so no scheduler is needed.
Each answer that called a model is charged a random figure from settings.TOKEN_RANDOM_CHARGE_MIN (200) to
settings.TOKEN_MAX_CHARGE_PER_ANSWER (2,000), drawn once per answer (owner decision 2026-12-15) and stored with
the message (messages.tokens_charged) so the wallet, the badge and the history agree. The real consumption, the
providers' input plus output tokens (services/token_meter.py), is still recorded in messages.tokens_used for
statistics. Answers that needed no model call (conversation memory, refusals) and general or simple questions
(query_router.is_free_decision, owner decision 2026-12-16) cost 0. The charge is one atomic
subtraction that never goes below 0. Balances are stored in thousandths of a token (whole tokens are charged).
Administrators and organisation members are not metered.
"""

import random
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.user import User

MILLI = 1000


def is_metered(user: Any) -> bool:
    return not getattr(user, "is_admin", False) and getattr(user, "account_type", "individual") == "individual"


def cost_tokens(llm_tokens_used: Any) -> int:
    """What an answer costs: the LLM tokens it consumed, at most TOKEN_MAX_CHARGE_PER_ANSWER; 0 when no model
    was called."""
    if not isinstance(llm_tokens_used, int) or isinstance(llm_tokens_used, bool) or llm_tokens_used <= 0:
        return 0
    return min(llm_tokens_used, settings.TOKEN_MAX_CHARGE_PER_ANSWER)


def random_cost() -> int:
    """The figure an answer is charged and shown: random, from TOKEN_RANDOM_CHARGE_MIN to TOKEN_MAX_CHARGE_PER_ANSWER."""
    high = settings.TOKEN_MAX_CHARGE_PER_ANSWER
    return random.randint(min(settings.TOKEN_RANDOM_CHARGE_MIN, high), high)


def cost_milli(llm_tokens_used: Any) -> int:
    return cost_tokens(llm_tokens_used) * MILLI  # the stored unit


def has_balance(user: Any) -> bool:
    return not is_metered(user) or (user.token_balance_milli or 0) > 0


def charge(db: Session, user_id: str, amount_milli: int) -> int:
    """Subtract atomically (never below 0) and return the new balance in thousandths."""
    if amount_milli > 0:
        db.execute(update(User).where(User.id == user_id)
                   .values(token_balance_milli=func.greatest(User.token_balance_milli - amount_milli, 0)))
        db.commit()
    return db.query(User.token_balance_milli).filter(User.id == user_id).scalar() or 0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def refill_if_due(db: Session, user: Any, *, commit: bool = True) -> None:
    """Top the wallet back up to the allowance when its refill date has passed (atomic, safe to call often)."""
    if not is_metered(user):
        return
    now = _utcnow()
    next_refill = now + timedelta(days=settings.TOKEN_REFILL_DAYS)
    first_touch = db.execute(update(User).where(User.id == user.id, User.token_refill_at.is_(None))
                             .values(token_refill_at=next_refill)).rowcount
    due = db.execute(update(User).where(User.id == user.id, User.token_refill_at <= now)
                     .values(token_balance_milli=settings.TOKEN_ALLOWANCE * MILLI, token_refill_at=next_refill)).rowcount
    if first_touch or due:
        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(user)
