"""The one place every LLM model call reports its outcome to (called by llm_service).

call_failed  from ModelCooldowns.record_failure, which every provider call path already uses on an error
             (answers, streams, continuations, the query rewriter, the small Groq classifiers).
call_succeeded  from the provider functions when a model returned text.

Outcomes feed the circuit breaker (llm_circuit), the usage metrics (llm_metrics) and the resource manager
(llm_resources: releases the call's capacity lease, adds the user's tokens, persists the call). Reporting never raises:
monitoring must not break an answer. Nothing here sees prompts, answers or API keys.
"""

import logging
from typing import Optional

from backend.app.services.llm_circuit import PROVIDER_FAILURE, PROVIDERS, circuit_breaker, failure_scope

logger = logging.getLogger(__name__)


def provider_of(slot_name: str) -> str:
    """'groq#2' (fallback key 2 of Groq) -> 'groq'."""
    return str(slot_name or "").split("#", 1)[0]


def _category(error: BaseException) -> str:
    from backend.app.services.llm_service import LLMService
    return LLMService._provider_failure_category(error)


def call_failed(slot_name: str, model: str, error: BaseException) -> None:
    provider = provider_of(slot_name)
    if provider not in PROVIDERS:
        return
    try:
        scope = failure_scope(error)
        category = _category(error)
        if scope == PROVIDER_FAILURE:
            circuit_breaker.record_failure(provider, category)
        from backend.app.services import llm_metrics
        llm_metrics.record_failure(provider, model, category, scope)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("LLM monitor: failure of %s not recorded (%s)", provider, type(exc).__name__)
        category, scope = "provider_error", None
    _resources().finish_call(provider, model, ok=False, slot_name=slot_name, category=category,
                             provider_wide=(scope == PROVIDER_FAILURE))


def call_succeeded(provider: str, model: str, latency_ms: Optional[float] = None,
                   input_tokens: Optional[int] = None, output_tokens: Optional[int] = None,
                   tokens_estimated: bool = False, cached_tokens: Optional[int] = None) -> None:
    if provider not in PROVIDERS:
        return
    try:
        circuit_breaker.record_success(provider)
        from backend.app.services import llm_metrics
        llm_metrics.record_success(provider, model, latency_ms, input_tokens, output_tokens, tokens_estimated)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("LLM monitor: success of %s not recorded (%s)", provider, type(exc).__name__)
    _resources().finish_call(provider, model, ok=True, input_tokens=input_tokens or 0, output_tokens=output_tokens or 0,
                             tokens_estimated=tokens_estimated, latency_ms=latency_ms, cached_tokens=cached_tokens)
    try:  # estimate vs provider-reported prompt tokens (token optimizer calibration); never raises
        from backend.app.services.token_optimizer import analytics as token_analytics
        token_analytics.call_finished(provider, model, input_tokens, tokens_estimated)
    except Exception:  # pragma: no cover - defensive
        pass
    try:
        from backend.app.services.llm_service import model_cooldowns
        model_cooldowns.reset_backoff(provider, model)
    except Exception:  # pragma: no cover - defensive
        pass


def answered_after_fallback(provider: str, model: Optional[str]) -> None:
    """The request's answer came from a provider other than the first one it tried."""
    try:
        from backend.app.services import llm_metrics
        llm_metrics.record_fallback(provider, model)
        _resources().fallback_answer(provider, model)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("LLM monitor: fallback for %s not recorded (%s)", provider, type(exc).__name__)


def _resources():
    from backend.app.services.llm_resources.manager import resource_manager
    return resource_manager
