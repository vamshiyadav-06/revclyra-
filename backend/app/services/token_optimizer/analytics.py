"""Token Usage Analytics: one persistent row per optimized request (token_optimization_events) and the link from
every provider call of that request to it (llm_usage_events.optimization_id, set in the resource manager).

Estimated vs actual is never mixed:
  token_optimization_events.original_tokens / optimized_tokens  ESTIMATES (before sending, tokenizer `token_method`)
  llm_usage_events.input_tokens with tokens_estimated = false     ACTUAL provider-reported usage per call
  llm_usage_events.cached_tokens                                  provider-reported cached input tokens (or NULL)
Retries and fallbacks are the request's calls in llm_usage_events (several rows with the same optimization_id;
failures have status != success; a different provider than the first is a fallback).

Rows are written by the existing batched accounting writer (idempotent primary keys, ON CONFLICT DO NOTHING), so
an answer never waits for the INSERT and a retried batch cannot double count. Shared by all workers (PostgreSQL).
"""

import contextvars
import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_current: contextvars.ContextVar[Optional["OptimizationRecord"]] = contextvars.ContextVar(
    "token_optimization_record", default=None)
_conversation: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("token_optimizer_conversation", default=None)


@dataclass
class OptimizationRecord:
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    path: str = "scholar"
    mode: str = "on"
    applied: bool = False
    reason: str = ""
    complexity: str = "MEDIUM"
    user_id: Optional[str] = None
    request_id: Optional[str] = None
    conversation_id: Optional[str] = None
    token_method: str = "heuristic"
    counting_model: Optional[str] = None
    original_tokens: int = 0
    optimized_tokens: int = 0
    sent_tokens: int = 0
    profile_total: int = 0
    effective_total: int = 0
    mandatory_overflow: int = 0
    output_reserve: int = 0
    budget_ok: bool = True
    optimizer_ms: float = 0.0
    details: Dict[str, Any] = field(default_factory=dict)
    # the provider-side estimate of what was sent, per provider/model (for estimate-vs-actual comparison)
    sent_text_chars: int = 0

    def row(self) -> Dict[str, Any]:
        from backend.app.services.llm_resources.accounting import utcnow
        return {
            "id": self.id, "created_at": utcnow(), "request_id": (self.request_id or None),
            "user_id": self.user_id, "conversation_id": self.conversation_id, "path": self.path[:20],
            "mode": self.mode[:10], "applied": bool(self.applied), "reason": (self.reason or "")[:40] or None,
            "complexity": self.complexity[:10], "token_method": self.token_method[:12],
            "counting_model": (self.counting_model or "")[:200] or None,
            "original_tokens": int(self.original_tokens), "optimized_tokens": int(self.optimized_tokens),
            "sent_tokens": int(self.sent_tokens), "profile_total": int(self.profile_total),
            "effective_total": int(self.effective_total), "mandatory_overflow": int(self.mandatory_overflow),
            "output_reserve": int(self.output_reserve), "budget_ok": bool(self.budget_ok),
            "optimizer_ms": round(float(self.optimizer_ms), 2),
            "details": json.dumps(self.details, default=str)[:16000],
        }


def current() -> Optional[OptimizationRecord]:
    return _current.get()


def current_id() -> Optional[str]:
    record = _current.get()
    return record.id if record is not None else None


def activate(record: Optional[OptimizationRecord]) -> None:
    """Calls made from now on in this context belong to `record` (None: to no optimized request)."""
    _current.set(record)


def set_conversation(conversation_id: Optional[str]) -> None:
    _conversation.set(str(conversation_id) if conversation_id else None)


def conversation() -> Optional[str]:
    return _conversation.get()


def persist(record: OptimizationRecord) -> None:
    """Queue the row for the batched writer. Never raises."""
    try:
        from backend.app.services.llm_resources.accounting import accounting
        accounting.record_optimization(record.row())
    except Exception as exc:
        logger.warning("Token optimization record not queued (%s)", type(exc).__name__)


def call_finished(provider: str, model: str, input_tokens: Optional[int], tokens_estimated: bool) -> None:
    """A provider call of the current request ended with usage: compare our estimate with the provider's count
    (only when the provider reported one; an estimate is never compared with itself)."""
    record = _current.get()
    if record is None or tokens_estimated or not input_tokens:
        return
    try:
        from backend.app.services.token_optimizer.tokenizer import tokenizers
        estimates = record.details.get("sent_estimates") or {}
        estimate = estimates.get(f"{provider}:{model}")
        if estimate is None:
            return
        ratio = tokenizers.observe(provider, model, int(estimate), int(input_tokens))
        if ratio is not None:
            record.details.setdefault("observed", []).append(
                {"provider": provider, "model": model, "estimated": int(estimate), "actual": int(input_tokens),
                 "ratio": round(ratio, 3)})
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("Estimate/actual comparison skipped (%s)", type(exc).__name__)
