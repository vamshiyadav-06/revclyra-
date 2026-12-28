"""Persistent records of the LLM resource manager (services/llm_resources).

- llm_usage_events: one row per provider call (success, failure, ambiguous timeout), written in batches by
  UsageAccountingService. The primary key is the call's idempotency key, so a retried batch never counts a
  call twice. Rows carry provider/model names, the key's ordinal label ("groq key 2"), never the key itself,
  and never prompts or answers.
- llm_resource_events: resource exhaustion, queue and limit events (admin monitoring).
- llm_resource_settings: the administrators' overrides of the LLM_* resource settings (one JSON row).
- llm_user_limits: per-user overrides (token limits, concurrency, priority).
Timestamps are naive UTC (models.ingestion.utcnow).
"""
from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String, Text

from backend.app.database import Base
from backend.app.models.ingestion import utcnow


class LlmUsageEvent(Base):
    __tablename__ = "llm_usage_events"

    id = Column(String(64), primary_key=True)  # idempotency key of the call
    created_at = Column(DateTime, nullable=False, default=utcnow)
    user_id = Column(String(36), nullable=True)  # no FK: history outlives deleted accounts, no cascade work
    request_id = Column(String(64), nullable=True)
    provider = Column(String(20), nullable=False)
    model = Column(String(200), nullable=False)
    key_label = Column(String(40), nullable=True)
    quota_group = Column(String(64), nullable=True)
    purpose = Column(String(40), nullable=True)
    status = Column(String(24), nullable=False)  # success | failure | ambiguous_timeout
    failure_category = Column(String(40), nullable=True)
    input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    tokens_estimated = Column(Boolean, nullable=False, default=False)
    latency_ms = Column(Float, nullable=True)
    # Token optimizer (0030): the optimized request this call belongs to, and the provider-reported cached input
    # tokens (NULL = not reported). Cached tokens are part of input_tokens, never subtracted from them.
    optimization_id = Column(String(64), nullable=True)
    cached_tokens = Column(Integer, nullable=True)

    __table_args__ = (
        Index("ix_llm_usage_events_user_created", "user_id", "created_at"),
        Index("ix_llm_usage_events_created", "created_at"),
        Index("ix_llm_usage_events_optimization", "optimization_id"),
    )


class LlmResourceEvent(Base):
    __tablename__ = "llm_resource_events"

    id = Column(String(64), primary_key=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    kind = Column(String(32), nullable=False)  # exhausted | queued | queue_timeout | queue_rejected | user_limit ...
    reason = Column(String(64), nullable=True)
    user_id = Column(String(36), nullable=True)
    request_id = Column(String(64), nullable=True)
    detail = Column(Text, nullable=True)  # small JSON: provider names, limits, counts; never prompts or keys

    __table_args__ = (Index("ix_llm_resource_events_created", "created_at"),)


class LlmResourceSettings(Base):
    __tablename__ = "llm_resource_settings"

    id = Column(Integer, primary_key=True)  # always 1
    settings = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime, nullable=False, default=utcnow)
    updated_by = Column(String(36), nullable=True)


class LlmUserLimit(Base):
    __tablename__ = "llm_user_limits"

    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    daily_tokens = Column(Integer, nullable=True)  # None = the global default; 0 = no limit
    monthly_tokens = Column(Integer, nullable=True)
    max_concurrent = Column(Integer, nullable=True)
    priority = Column(Integer, nullable=False, default=1)  # 0 low, 1 normal, 2 high
    updated_at = Column(DateTime, nullable=False, default=utcnow)
    updated_by = Column(String(36), nullable=True)


class TokenOptimizationEvent(Base):
    """One optimized LLM request (token optimizer). Token figures here are ESTIMATES made before sending (method in
    token_method); actual provider usage is in llm_usage_events rows with the same optimization_id."""
    __tablename__ = "token_optimization_events"

    id = Column(String(64), primary_key=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    request_id = Column(String(64), nullable=True)
    user_id = Column(String(36), nullable=True)  # no FK, like llm_usage_events
    conversation_id = Column(String(36), nullable=True)
    path = Column(String(20), nullable=False)  # scholar | sprint | general
    mode = Column(String(10), nullable=False)  # on | shadow
    applied = Column(Boolean, nullable=False, default=False)  # the optimized prompt was the one sent
    reason = Column(String(40), nullable=True)  # why not applied: shadow | no_gain | optimizer_error
    complexity = Column(String(10), nullable=False)
    token_method = Column(String(12), nullable=False)  # exact | approximate | heuristic
    counting_model = Column(String(200), nullable=True)
    original_tokens = Column(Integer, nullable=False, default=0)
    optimized_tokens = Column(Integer, nullable=False, default=0)
    sent_tokens = Column(Integer, nullable=False, default=0)
    profile_total = Column(Integer, nullable=False, default=0)
    effective_total = Column(Integer, nullable=False, default=0)
    mandatory_overflow = Column(Integer, nullable=False, default=0)
    output_reserve = Column(Integer, nullable=False, default=0)
    budget_ok = Column(Boolean, nullable=False, default=True)
    optimizer_ms = Column(Float, nullable=True)
    details = Column(Text, nullable=True)  # JSON: per-section counts, allocation, cache, stats; never prompt text

    __table_args__ = (
        Index("ix_token_opt_events_created", "created_at"),
        Index("ix_token_opt_events_user_created", "user_id", "created_at"),
        Index("ix_token_opt_events_conversation", "conversation_id"),
        Index("ix_token_opt_events_request", "request_id"),
    )


class TokenOptimizerSettings(Base):
    """Admin overrides of the token optimizer configuration (row id 1, JSON)."""
    __tablename__ = "token_optimizer_settings"

    id = Column(Integer, primary_key=True)
    settings = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime, nullable=False, default=utcnow)
    updated_by = Column(String(36), nullable=True)
