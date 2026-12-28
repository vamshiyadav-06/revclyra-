"""Model eligibility and ordering inside the existing router (used by LLMService._get_models/_provider_order).

This is not a second router: LLMService still walks providers and models in order; this module only filters
and (with the "adaptive" strategy) reorders the lists it walks.

Eligibility, applied with every strategy:
- LLM_ALLOW_FREE_TIER=False already removes ':free' models (LLMService._configured_models).
- LLM_REQUIRE_FREE_MODELS=True keeps only zero-cost models: priced 0/0 in LLM_MODEL_PRICING, or ':free'
  models when the free tier is allowed. A paid or unpriced model is never selected.
- An exhausted daily or monthly budget (LLM_*_BUDGET_USD) applies the same zero-cost rule, so the router never
  moves to a paid model to keep answering; the user gets the "unavailable" answer instead.
- Models cooling down (ModelCooldowns) and providers with an open circuit are skipped where they are called.

Ordering:
- "priority" (default): the configured order, unchanged.
- "adaptive": the configured order is kept as the quality ranking; models whose recent success rate is below
  LLM_ROUTING_MIN_SUCCESS_RATE (after LLM_ROUTING_MIN_SAMPLES calls), or whose average latency exceeds
  LLM_ROUTING_MAX_LATENCY_MS when set, move behind the others (still in configured order). Providers are
  demoted the same way. Latency never promotes a lower-ranked model over a healthy higher-ranked one, so
  answer quality is not traded for speed. Cost acts through the budget and free-only rules above.
- "scored": every eligible model gets a weighted score (LLM_ROUTING_WEIGHTS / admin page): configured rank,
  recent success rate, average latency, cost (zero-cost best, unknown price neutral) and the provider's free
  shared capacity (llm_resources: in-flight calls against max_concurrent, this minute's tokens against tpm);
  the list is sorted by score, ties keep the configured order. Exhausted capacity is enforced separately, at
  admission (ModelCooldowns.admit), so a model without capacity is skipped whatever its score.

Administrator overrides (llm_resources policy) apply with every strategy: a disabled provider is removed, and
provider_priority / model_priority put the listed providers / models first, in that order.
"""

import logging
import time
from typing import List, Optional

from backend.app.config import settings
from backend.app.services import llm_metrics

logger = logging.getLogger(__name__)

STRATEGIES = ("priority", "adaptive", "scored")
_budget_cache = {"at": 0.0, "exhausted": False}
_BUDGET_CACHE_SECONDS = 5.0
_warned_at = {"budget": 0.0}


def strategy() -> str:
    policy = _policy()
    if policy is not None and "routing_strategy" in policy.overridden:
        return policy.routing_strategy
    value = (getattr(settings, "LLM_ROUTING_STRATEGY", "priority") or "priority").strip().lower()
    return value if value in STRATEGIES else "priority"


def _budget_limited() -> bool:
    return bool((getattr(settings, "LLM_DAILY_BUDGET_USD", 0) or 0) > 0
                or (getattr(settings, "LLM_MONTHLY_BUDGET_USD", 0) or 0) > 0)


def budget_exhausted() -> bool:
    if not _budget_limited():
        return False
    now = time.monotonic()
    if now - _budget_cache["at"] > _BUDGET_CACHE_SECONDS:
        try:
            _budget_cache["exhausted"] = bool(llm_metrics.budget_status()["exhausted"])
        except Exception as exc:
            logger.warning("LLM budget status unavailable (%s)", type(exc).__name__)
        _budget_cache["at"] = now
    return bool(_budget_cache["exhausted"])


def reset_cache() -> None:
    _budget_cache.update(at=0.0, exhausted=False)


def zero_cost(provider: str, model: str) -> bool:
    if llm_metrics.is_zero_cost(provider, model):
        return True
    return ":free" in model.lower() and bool(getattr(settings, "LLM_ALLOW_FREE_TIER", False))


def exclusion_reason(provider: str, model: str) -> Optional[str]:
    """Why an otherwise configured model may not be selected now, or None (shown to administrators)."""
    if ":free" in model.lower() and not getattr(settings, "LLM_ALLOW_FREE_TIER", False):
        return "free_tier_disabled"
    return selection_exclusion(provider, model)


def selection_exclusion(provider: str, model: str) -> Optional[str]:
    """The cost rules order_models applies on top of the configured list (the free-tier rule is already
    applied when LLMService builds its model lists)."""
    if getattr(settings, "LLM_REQUIRE_FREE_MODELS", False) and not zero_cost(provider, model):
        return "free_models_required"
    if budget_exhausted() and not zero_cost(provider, model):
        return "budget_exhausted"
    return None


def _healthy(stats) -> bool:
    min_samples = max(1, int(getattr(settings, "LLM_ROUTING_MIN_SAMPLES", 5)))
    if stats.get("samples", 0) >= min_samples and stats.get("success_rate") is not None:
        if stats["success_rate"] < float(getattr(settings, "LLM_ROUTING_MIN_SUCCESS_RATE", 0.5)):
            return False
    max_latency = float(getattr(settings, "LLM_ROUTING_MAX_LATENCY_MS", 0) or 0)
    if max_latency > 0 and (stats.get("avg_latency_ms") or 0) > max_latency:
        return False
    return True


def _policy():
    try:
        from backend.app.services.llm_resources.policy import registry
        return registry.policy()
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("LLM resource policy unavailable (%s)", type(exc).__name__)
        return None


def _prioritised(items: List[str], preferred: Optional[List[str]]) -> List[str]:
    if not preferred:
        return list(items)
    first = [item for item in preferred if item in items]
    return first + [item for item in items if item not in first]


def _capacity_free(provider: str, policy) -> float:
    """1.0 = idle or not limited, 0.0 = the provider's configured concurrency or minute token window is full."""
    if policy is None:
        return 1.0
    try:
        from backend.app.services.llm_resources.manager import resource_manager
        free = 1.0
        limit = policy.limit(provider, "max_concurrent")
        if limit:
            free = min(free, 1.0 - resource_manager.provider_inflight(provider)["in_flight"] / limit)
        tpm = policy.limit(provider, "tpm")
        if tpm:
            used = resource_manager.group_usage(policy.quota_group(provider))["tokens_this_minute"]
            free = min(free, 1.0 - used / tpm)
        return max(0.0, free)
    except Exception:
        return 1.0


def _cost_score(provider: str, model: str) -> float:
    if zero_cost(provider, model):
        return 1.0
    price = llm_metrics.price_of(provider, model)
    if price is None:
        return 0.5  # unknown: neither preferred nor avoided
    return max(0.0, 1.0 - min(1.0, (price[0] + price[1]) / 20.0))


def _score(rank: int, total: int, stats, provider: str, model: Optional[str], weights, capacity: float) -> float:
    min_samples = max(1, int(getattr(settings, "LLM_ROUTING_MIN_SAMPLES", 5)))
    reliability = stats.get("success_rate") if stats.get("samples", 0) >= min_samples else None
    latency_ref = float(getattr(settings, "LLM_ROUTING_MAX_LATENCY_MS", 0) or 0) or 10000.0
    latency = stats.get("avg_latency_ms")
    parts = {
        "priority": 1.0 - rank / max(1, total),
        "reliability": 1.0 if reliability is None else float(reliability),
        "latency": 1.0 if not latency else max(0.0, 1.0 - float(latency) / latency_ref),
        "cost": _cost_score(provider, model) if model else 0.5,
        "capacity": capacity,
    }
    return sum(float(weights.get(name, 0.0)) * value for name, value in parts.items())


def score_models(provider: str, models: List[str]) -> List[dict]:
    """Scores of `models` (admin view and the "scored" strategy)."""
    policy = _policy()
    weights = policy.routing_weights if policy is not None else {}
    capacity = _capacity_free(provider, policy)
    return [{"model": m, "score": round(_score(i, len(models), llm_metrics.recent(provider, m), provider, m, weights, capacity), 4)}
            for i, m in enumerate(models)]


def order_models(provider: str, models: List[str]) -> List[str]:
    policy = _policy()
    if policy is not None:
        models = _prioritised(models, policy.model_priority.get(provider))
    eligible = [model for model in models if selection_exclusion(provider, model) is None]
    if len(eligible) < len(models) and budget_exhausted():
        now = time.monotonic()
        if now - _warned_at["budget"] > 60:
            _warned_at["budget"] = now
            logger.warning("[ROUTING] LLM budget exhausted: only zero-cost models stay eligible")
    if strategy() == "scored":
        scores = {row["model"]: row["score"] for row in score_models(provider, eligible)}
        return sorted(eligible, key=lambda m: (-scores[m], eligible.index(m)))
    if strategy() != "adaptive":
        return eligible
    healthy = [m for m in eligible if _healthy(llm_metrics.recent(provider, m))]
    return healthy + [m for m in eligible if m not in healthy]


def score_providers(providers: List[str]) -> List[dict]:
    policy = _policy()
    weights = policy.routing_weights if policy is not None else {}
    return [{"provider": p, "score": round(_score(i, len(providers), llm_metrics.provider_recent(p), p, None, weights,
                                                   _capacity_free(p, policy)), 4)}
            for i, p in enumerate(providers)]


def order_providers(providers: List[str]) -> List[str]:
    policy = _policy()
    if policy is not None:
        providers = _prioritised([p for p in providers if policy.enabled(p)], policy.provider_priority)
    if strategy() == "scored":
        scores = {row["provider"]: row["score"] for row in score_providers(providers)}
        return sorted(providers, key=lambda p: (-scores[p], providers.index(p)))
    if strategy() != "adaptive":
        return providers
    healthy = [p for p in providers if _healthy(llm_metrics.provider_recent(p))]
    return healthy + [p for p in providers if p not in healthy]
