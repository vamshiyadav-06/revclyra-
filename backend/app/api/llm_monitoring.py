"""Administrator monitoring of the LLM providers: health, usage/cost metrics and circuit breakers.

Admin only (get_current_admin_user, which also audits denied attempts). Responses carry provider and model
names, counters, timestamps and failure categories; never API keys (keys are reported by ordinal), prompts,
answers or raw provider error text. Resets are audited.
"""

import time
from typing import Any, Dict, Literal

from fastapi import APIRouter, Depends, Request

from backend.app.models.user import User
from backend.app.security.auth import get_current_admin_user
from backend.app.services import audit_log, llm_health, llm_metrics, llm_state
from backend.app.services.llm_circuit import PROVIDERS, circuit_breaker

router = APIRouter(prefix="/admin/llm", tags=["Admin LLM monitoring"])

Provider = Literal["groq", "gemini", "openrouter"]


@router.get("/providers/health")
def providers_health(admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """Per-provider and per-model health from real traffic, circuit state and the last active check."""
    return llm_health.provider_health()


@router.post("/providers/health/check")
def run_health_check(request: Request, admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """Run an active check now (unbilled list-model / key-info calls); at most one per 30 s across workers."""
    outcome = llm_health.run_checks(force=True)
    audit_log.record("llm_health_check", request=request, principal=admin, details={"ran": bool(outcome.get("ran"))})
    return {"check": outcome, **llm_health.provider_health()}


@router.get("/providers/metrics")
def providers_metrics(admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """Requests, failures, fallbacks, latency, tokens and estimated cost per provider and model."""
    models = llm_metrics.model_metrics()
    return {
        "providers": llm_metrics.provider_totals(models),
        "models": models,
        "budget": llm_metrics.budget_status(),
        "cost_is_estimate": True,
        "notes": [
            "Costs are estimates from LLM_MODEL_PRICING; models without a price have an unknown cost.",
            "Token counts are provider-reported where the response includes usage, otherwise estimated "
            "from characters (see calls_with_estimated_tokens).",
            "Counters are shared across workers through Redis when configured and reset when Redis restarts.",
        ],
        "state_shared_across_workers": bool(llm_state.store.shared),
        # Without Redis: this backend process's start (a restart or --reload clears the counters).
        "counting_since": llm_metrics.counting_since(),
        "generated_at": time.time(),
    }


@router.get("/circuit-breakers")
def circuit_breakers(admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    return {"breakers": [circuit_breaker.snapshot(provider) for provider in PROVIDERS],
            "state_shared_across_workers": bool(llm_state.store.shared), "generated_at": time.time()}


@router.post("/circuit-breakers/{provider}/reset")
def reset_circuit(provider: Provider, request: Request, admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """Close the provider's circuit now (its failure count starts again from zero)."""
    circuit_breaker.reset(provider)
    audit_log.record("llm_circuit_reset", request=request, principal=admin, target=provider)
    return {"reset": provider, "breaker": circuit_breaker.snapshot(provider)}


@router.post("/providers/{provider}/reset")
def reset_provider(provider: Provider, request: Request, admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """Close the circuit and clear this process's key/model cooldowns of the provider, so the next request
    tries it again (for example after replacing a rejected key). Usage metrics are kept."""
    from backend.app.services.llm_service import model_cooldowns
    circuit_breaker.reset(provider)
    model_cooldowns.clear_provider(provider)
    audit_log.record("llm_provider_reset", request=request, principal=admin, target=provider)
    return {"reset": provider, "breaker": circuit_breaker.snapshot(provider)}
