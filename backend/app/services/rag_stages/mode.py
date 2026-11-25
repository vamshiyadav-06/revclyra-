"""
Per-request answer mode.

Reference mode (settings.REFERENCE_MODE_ENABLED, default on) lets the model treat retrieved passages as notes it
may correct or extend. The thin-evidence policy switches one request to the strict evidence-only behaviour
(evidence-only prompt, repair once, guard, re-verify) without touching the global setting, so concurrent
requests are unaffected. The override is a ContextVar: it is per thread (and per copied context), and it must be
set only around synchronous calls. Never put a `yield` inside `with strict_grounding(...)`: a suspended
generator would leave the override active in its consumer's code.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

from backend.app.config import settings

_STRICT_GROUNDING: ContextVar[bool] = ContextVar("rag_strict_grounding", default=False)


def effective_reference_mode() -> bool:
    """Reference mode for the current request: off inside strict_grounding(True), else the global setting."""
    if _STRICT_GROUNDING.get():
        return False
    return bool(getattr(settings, "REFERENCE_MODE_ENABLED", True))


@contextmanager
def strict_grounding(active: bool) -> Iterator[None]:
    """Strict evidence-only mode for the enclosed synchronous calls when `active`; a no-op otherwise."""
    if not active:
        yield
        return
    token = _STRICT_GROUNDING.set(True)
    try:
        yield
    finally:
        _STRICT_GROUNDING.reset(token)
