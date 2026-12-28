"""LLM provider health for administrators: passive signals from real traffic plus optional active checks.

Passive (always available, no extra calls): circuit-breaker state, consecutive failures, last success and last
failure, latency and success rate from llm_metrics, and the per-key/per-model cooldowns of ModelCooldowns.

Active checks (LLM_HEALTH_CHECK_INTERVAL_SECONDS, or an administrator's explicit request) call only endpoints
that providers do not bill: the model list (Groq, Gemini, OpenRouter) and, for OpenRouter whose model list is
public, the key-information endpoint. Each configured key is checked (reported by ordinal, never by value) for
reachability, authentication and latency, and each configured model for whether the provider still offers it.
A shared lease (llm_state) lets only one worker run a scheduled check per interval; results are shared.

Health is reported per provider and per model. A provider is not marked down because one model is missing
or failing: a provider is "down" only when its circuit is open or no key can reach it.
"""

import json
import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from backend.app.config import settings
from backend.app.services import llm_metrics, llm_state, provider_clients
from backend.app.services.llm_circuit import OPEN, HALF_OPEN, PROVIDERS, circuit_breaker

logger = logging.getLogger(__name__)

HEALTHY, DEGRADED, DOWN, UNKNOWN, NOT_CONFIGURED = "healthy", "degraded", "down", "unknown", "not_configured"
MANUAL_CHECK_MIN_SECONDS = 30.0
CHECK_TIMEOUT_SECONDS = 8.0

_thread: Optional[threading.Thread] = None
_stop = threading.Event()


def _service():
    from backend.app.services.llm_service import llm_service
    return llm_service


# gRPC reports "could not connect" and "the service is down" with the same code (503); only the text differs.
_CONNECTION_TERMS = ("failed to connect", "connection ", "proxy", "dns resolution", "handshake", "socket closed")


def _category(error: BaseException) -> str:
    """Why a check failed: auth_rejected, insufficient_credits, rate_limited, timeout, provider_outage (it
    answered with a server error), unreachable (no connection to it) or invalid_response."""
    from backend.app.services.llm_service import LLMService
    status = getattr(error, "status_code", None) or getattr(error, "code", None)  # groq/openai, Google
    status = status if isinstance(status, int) else None
    text = f"{type(error).__name__} {error}".lower()
    category = LLMService._provider_failure_category(error)
    if category == "auth_error" or status in (401, 403) or (status == 400 and "api key" in text):
        return "auth_rejected"  # Google answers 400 for a bad key
    if "deadlineexceeded" in text:
        return "timeout"
    if status is not None and status >= 500 and not any(term in text for term in _CONNECTION_TERMS):
        return "provider_outage"
    return "unreachable" if category == "provider_error" or (status or 0) >= 500 else category


# ------------------------------------------------------------------------------------------ active checks

def _list_models(provider: str, key: str) -> List[str]:
    if provider == "groq":
        client = provider_clients.groq_client(key, CHECK_TIMEOUT_SECONDS)
        return [m.id for m in client.models.list().data]
    if provider == "openrouter":
        client = provider_clients.openrouter_text_client(key, CHECK_TIMEOUT_SECONDS)
        client.get("/key", cast_to=object)  # authenticates the key; the model list below is public
        return [m.id for m in client.models.list().data]
    if provider == "gemini":
        from backend.app.services.provider_keys import gemini_key_gate
        with gemini_key_gate.use(key, wait_seconds=CHECK_TIMEOUT_SECONDS):
            genai = provider_clients.gemini_sdk(key)
            # Without retry=None the SDK repeats a refused connection for 60 s, whatever the timeout is.
            options = {"timeout": CHECK_TIMEOUT_SECONDS, "retry": None}
            return [str(m.name).removeprefix("models/") for m in genai.list_models(request_options=options)]
    raise ValueError(provider)


def check_provider(provider: str) -> Dict[str, Any]:
    """One active check of every configured key of the provider. Never raises; never returns a key."""
    service = _service()
    slots = service._key_slots(provider) if provider in service.allowed_providers else []
    keys: List[Dict[str, Any]] = []
    offered: Optional[set] = None
    for slot in slots:
        started = time.perf_counter()
        entry: Dict[str, Any] = {"key": slot.ordinal, "status": "ok", "latency_ms": None}
        try:
            models = _list_models(provider, slot.key)
            offered = set(models) if offered is None else offered | set(models)
        except Exception as exc:
            entry["status"] = _category(exc)
            logger.info("[HEALTH] %s key %d check failed (%s)", provider, slot.ordinal, entry["status"])
        entry["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        keys.append(entry)
    configured = list(getattr(service, f"{provider.upper()}_MODELS", []))
    return {
        "provider": provider,
        "checked_at": time.time(),
        "keys": keys,
        "reachable": any(k["status"] not in ("unreachable", "timeout") for k in keys) if keys else None,
        "authenticated_keys": sum(1 for k in keys if k["status"] == "ok"),
        "rejected_keys": sum(1 for k in keys if k["status"] == "auth_rejected"),
        "models": {model: (model in offered) if offered is not None else None for model in configured},
        "latency_ms": min((k["latency_ms"] for k in keys if k["status"] == "ok"), default=None),
    }


def run_checks(force: bool = False) -> Dict[str, Any]:
    """Check every allowed provider with keys. Scheduled runs take the shared lease (one worker per interval);
    an administrator's run (force) is limited to one per MANUAL_CHECK_MIN_SECONDS across workers."""
    store = llm_state.store
    if force:
        if not store.set("health:manual", "1", ttl=MANUAL_CHECK_MIN_SECONDS, nx=True):
            return {"ran": False, "reason": f"a check ran less than {int(MANUAL_CHECK_MIN_SECONDS)} s ago"}
    else:
        interval = float(getattr(settings, "LLM_HEALTH_CHECK_INTERVAL_SECONDS", 0) or 0)
        if not store.set("health:lease", "1", ttl=max(5.0, interval - 1.0), nx=True):
            return {"ran": False, "reason": "another worker is checking"}
    service = _service()
    for provider in PROVIDERS:
        if provider in service.allowed_providers and service._has_api_key(provider):
            store.set(f"health:result:{provider}", json.dumps(check_provider(provider)))
        else:
            store.delete(f"health:result:{provider}")
    return {"ran": True}


def last_check(provider: str) -> Optional[Dict[str, Any]]:
    raw = llm_state.store.get(f"health:result:{provider}")
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def _loop() -> None:
    while not _stop.is_set():
        interval = float(getattr(settings, "LLM_HEALTH_CHECK_INTERVAL_SECONDS", 0) or 0)
        if interval <= 0:
            return
        try:
            run_checks()
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("[HEALTH] provider check failed (%s)", type(exc).__name__)
        _stop.wait(interval)


def start_monitor() -> bool:
    """Start the background check thread (once per process) when an interval is configured."""
    global _thread
    if float(getattr(settings, "LLM_HEALTH_CHECK_INTERVAL_SECONDS", 0) or 0) <= 0:
        return False
    if _thread is not None and _thread.is_alive():
        return True
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="llm-health-monitor", daemon=True)
    _thread.start()
    logger.info("[HEALTH] LLM provider checks every %s s", settings.LLM_HEALTH_CHECK_INTERVAL_SECONDS)
    return True


def stop_monitor(timeout: float = 5.0) -> None:
    _stop.set()
    if _thread is not None:
        _thread.join(timeout)


# ------------------------------------------------------------------------------------------ assessment

def _configured_models(provider: str) -> List[str]:
    raw = getattr(settings, f"LLM_{provider.upper()}_MODELS", "") or ""
    models = [m.strip() for m in raw.split(",") if m.strip()]
    primary = (getattr(settings, "LLM_MODEL", "") or "").strip()
    if primary and (getattr(settings, "LLM_PROVIDER", "") or "").strip().lower() == provider and primary not in models:
        models.insert(0, primary)
    return models


def _model_rows(provider: str, check: Optional[Dict[str, Any]], metrics: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    from backend.app.services import llm_routing
    from backend.app.services.llm_service import model_cooldowns
    service = _service()
    eligible = set(getattr(service, f"{provider.upper()}_MODELS", []))
    slots = service._key_slots(provider)
    rows = []
    for model in _configured_models(provider):
        cooling = [slot.ordinal for slot in slots if model_cooldowns.remaining(slot.name, model) > 0]
        offered = (check or {}).get("models", {}).get(model)
        row = metrics.get(model, {})
        excluded = llm_routing.exclusion_reason(provider, model) if model in eligible else (
            "free_tier_disabled" if ":free" in model.lower() else "not_eligible")
        if excluded:
            status = "excluded"
        elif offered is False:
            status = "unavailable"
        elif slots and len(cooling) == len(slots):
            status = "cooling_down"
        elif row.get("recent", {}).get("samples") and (row["recent"].get("success_rate") or 0) < 0.5:
            status = DEGRADED
        elif row.get("successes") or offered:
            status = HEALTHY
        else:
            status = UNKNOWN
        rows.append({
            "model": model, "status": status, "excluded_reason": excluded,
            "free_tier": ":free" in model.lower(), "priced": llm_metrics.price_of(provider, model) is not None,
            "offered_by_provider": offered, "keys_cooling_down": cooling,
            "requests": row.get("requests", 0), "failures": row.get("failures", 0),
            "success_rate": row.get("success_rate"), "avg_latency_ms": row.get("avg_latency_ms"),
            "last_success_at": row.get("last_success_at"), "last_failure_at": row.get("last_failure_at"),
            "last_failure_category": row.get("last_failure_category"),
        })
    return rows


def _provider_status(configured: bool, circuit: Dict[str, Any], check: Optional[Dict[str, Any]],
                     totals: Dict[str, Any], models: List[Dict[str, Any]]) -> Tuple[str, List[str]]:
    reasons: List[str] = []
    if not configured:
        return NOT_CONFIGURED, ["no API key or provider not allowed"]
    usable = [m for m in models if m["status"] != "excluded"]
    if not usable:
        return NOT_CONFIGURED, ["no eligible model (free-tier, budget or free-only rules)"]
    if circuit["state"] == OPEN:
        return DOWN, [f"circuit open after {circuit['consecutive_failures']} consecutive failures"]
    if check and check.get("keys") and check.get("authenticated_keys") == 0:
        statuses = sorted({k["status"] for k in check["keys"]})
        if all(status in ("unreachable", "timeout", "provider_outage", "auth_rejected", "insufficient_credits")
               for status in statuses):
            return DOWN, ["no key passed the last check: " + ", ".join(statuses)]
        reasons.append("no key passed the last check: " + ", ".join(statuses))  # e.g. rate limited: reachable
    if all(m["status"] == "unavailable" for m in usable):
        return DOWN, ["the provider no longer offers any configured model"]
    if circuit["state"] == HALF_OPEN:
        reasons.append("recovering: waiting for a probe request")
    if circuit["consecutive_failures"]:
        reasons.append(f"{circuit['consecutive_failures']} consecutive failure(s)")
    if check and check.get("rejected_keys"):
        reasons.append(f"{check['rejected_keys']} key(s) rejected")
    missing = [m["model"] for m in usable if m["status"] == "unavailable"]
    if missing:
        reasons.append("models not offered: " + ", ".join(missing))
    if reasons:
        return DEGRADED, reasons
    last_ok, last_bad = totals.get("last_success_at"), totals.get("last_failure_at")
    if last_ok or (check and check.get("authenticated_keys")):
        return HEALTHY, []
    if last_bad:
        return DEGRADED, ["failed calls and no success yet"]
    return UNKNOWN, ["no traffic and no check yet"]


def provider_health() -> Dict[str, Any]:
    service = _service()
    model_rows_all = llm_metrics.model_metrics()
    totals = llm_metrics.provider_totals(model_rows_all)
    providers = []
    for provider in PROVIDERS:
        configured = provider in service.allowed_providers and service._has_api_key(provider)
        circuit = circuit_breaker.snapshot(provider)
        check = last_check(provider) if configured else None
        metrics = {str(r["model"]): r for r in model_rows_all if r["provider"] == provider}
        models = _model_rows(provider, check, metrics)
        t = totals.get(provider, {})
        status, reasons = _provider_status(configured, circuit, check, t, models)
        providers.append({
            "provider": provider, "status": status, "reasons": reasons,
            "allowed": provider in service.allowed_providers, "key_count": len(service._key_slots(provider)),
            "circuit": circuit,
            "last_success_at": t.get("last_success_at"), "last_failure_at": t.get("last_failure_at"),
            "last_failure_category": circuit.get("last_failure_category"),
            "avg_latency_ms": t.get("avg_latency_ms"), "success_rate": t.get("success_rate"),
            "requests": t.get("requests", 0), "failures": t.get("failures", 0),
            "active_check": check, "models": models,
        })
    return {
        "providers": providers,
        "provider_order": service._provider_order(regeneration_index=0),
        "routing_strategy": getattr(settings, "LLM_ROUTING_STRATEGY", "priority"),
        "health_check_interval_seconds": getattr(settings, "LLM_HEALTH_CHECK_INTERVAL_SECONDS", 0),
        "state_shared_across_workers": bool(llm_state.store.shared),
        "generated_at": time.time(),
    }
