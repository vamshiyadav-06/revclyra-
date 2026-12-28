"""LLM usage, cost and reliability metrics per provider and model (fed by llm_monitor).

Shared counters (Redis through llm_state when configured, otherwise per process; Redis in the production
stack runs without persistence, so counters start again from zero when Redis restarts):
  calls, successes, failures (and how many were provider-side), input/output tokens (provider-reported when
  the response carries usage; otherwise estimated from characters and flagged), estimated cost, answers that
  came after a fallback, latency, last success / last failure.
Estimated cost uses LLM_MODEL_PRICING only. A model without a price has an *unknown* cost: it is counted as
such and never treated as free, including ':free' models (free tiers change and can be withdrawn).
Daily and monthly estimated spend (UTC) back LLM_DAILY_BUDGET_USD / LLM_MONTHLY_BUDGET_USD.

The recent-success window used by adaptive routing is per process (each worker routes on what it saw).
"""

import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Deque, Dict, List, Optional, Tuple

from backend.app.config import settings
from backend.app.services import llm_state

logger = logging.getLogger(__name__)

_INDEX = "m:index"
_SINCE = "m:since"
PROCESS_STARTED_AT = time.time()  # without Redis the counters live in this process and start here
_window_lock = threading.Lock()
_windows: Dict[Tuple[str, str], Deque[Tuple[bool, Optional[float]]]] = {}
_pricing_cache: Tuple[str, Dict[str, Tuple[float, float]]] = ("", {})


def _store():
    return llm_state.store


def _key(provider: str, model: str) -> str:
    return f"m:{provider}|{model}"


def _now() -> float:
    return time.time()


# ---------------------------------------------------------------------------------------------- pricing

def pricing() -> Dict[str, Tuple[float, float]]:
    """{"provider:model": (input USD per 1M tokens, output USD per 1M tokens)} from LLM_MODEL_PRICING."""
    global _pricing_cache
    raw = (getattr(settings, "LLM_MODEL_PRICING", "") or "").strip()
    if raw == _pricing_cache[0]:
        return _pricing_cache[1]
    parsed: Dict[str, Tuple[float, float]] = {}
    if raw:
        try:
            for name, price in json.loads(raw).items():
                parsed[str(name).strip()] = (float(price.get("input", 0)), float(price.get("output", 0)))
        except Exception as exc:
            logger.error("LLM_MODEL_PRICING is not valid JSON {\"provider:model\": {\"input\": x, \"output\": y}} (%s); "
                         "costs are unknown", type(exc).__name__)
            parsed = {}
    _pricing_cache = (raw, parsed)
    return parsed


def price_of(provider: str, model: str) -> Optional[Tuple[float, float]]:
    return pricing().get(f"{provider}:{model}")


def is_zero_cost(provider: str, model: str) -> bool:
    price = price_of(provider, model)
    return price is not None and price[0] == 0 and price[1] == 0


def estimate_cost(provider: str, model: str, input_tokens: Optional[int], output_tokens: Optional[int]) -> Optional[float]:
    price = price_of(provider, model)
    if price is None or input_tokens is None or output_tokens is None:
        return None
    return (input_tokens * price[0] + output_tokens * price[1]) / 1_000_000


# ---------------------------------------------------------------------------------------------- recording

def _window(provider: str, model: str) -> Deque[Tuple[bool, Optional[float]]]:
    size = max(1, int(getattr(settings, "LLM_ROUTING_WINDOW", 50)))
    key = (provider, model)
    window = _windows.get(key)
    if window is None or window.maxlen != size:
        window = deque(window or (), maxlen=size)
        _windows[key] = window
    return window


def _period_keys() -> Tuple[str, str]:
    today = datetime.now(timezone.utc)
    return f"cost:day:{today:%Y-%m-%d}", f"cost:month:{today:%Y-%m}"


def _mark_since(store) -> None:
    """The first time anything was counted in this store (kept by Redis across restarts of the app)."""
    try:
        store.set(_SINCE, str(_now()), nx=True)
    except Exception:  # pragma: no cover - only a display hint
        pass


def counting_since() -> float:
    """When the current counters started: the first recorded event in Redis, else this process's start."""
    if getattr(_store(), "shared", False):
        try:
            value = _store().get(_SINCE)
            if value:
                return float(value)
        except (TypeError, ValueError):
            pass
    return PROCESS_STARTED_AT


def record_success(provider: str, model: str, latency_ms: Optional[float], input_tokens: Optional[int],
                   output_tokens: Optional[int], tokens_estimated: bool = False) -> None:
    store, key = _store(), _key(provider, model)
    _mark_since(store)
    store.sadd(_INDEX, f"{provider}|{model}")
    store.hincrby(key, "calls", 1)
    store.hincrby(key, "successes", 1)
    store.hset(key, {"last_success_at": _now()})
    if latency_ms is not None:
        store.hincrbyfloat(key, "latency_ms_total", float(latency_ms))
        store.hincrby(key, "latency_samples", 1)
    if input_tokens is not None:
        store.hincrby(key, "input_tokens", int(input_tokens))
    if output_tokens is not None:
        store.hincrby(key, "output_tokens", int(output_tokens))
    if tokens_estimated:
        store.hincrby(key, "estimated_token_calls", 1)
    cost = estimate_cost(provider, model, input_tokens, output_tokens)
    if cost is None:
        store.hincrby(key, "unknown_cost_calls", 1)
    elif cost:
        store.hincrbyfloat(key, "cost_usd", cost)
        day, month = _period_keys()
        store.hincrbyfloat(day, "usd", cost)
        store.expire(day, 3 * 86400)
        store.hincrbyfloat(month, "usd", cost)
        store.expire(month, 40 * 86400)
    with _window_lock:
        _window(provider, model).append((True, latency_ms))


def record_failure(provider: str, model: str, category: str, scope: str) -> None:
    store, key = _store(), _key(provider, model)
    _mark_since(store)
    store.sadd(_INDEX, f"{provider}|{model}")
    store.hincrby(key, "calls", 1)
    store.hincrby(key, "failures", 1)
    if scope == "provider":
        store.hincrby(key, "provider_failures", 1)
    store.hset(key, {"last_failure_at": _now(), "last_failure_category": category})
    if scope != "ignore":  # a too-long prompt is not the model's fault and does not lower its success rate
        with _window_lock:
            _window(provider, model).append((False, None))


def record_fallback(provider: str, model: Optional[str]) -> None:
    store, key = _store(), _key(provider, model or "unknown")
    store.sadd(_INDEX, f"{provider}|{model or 'unknown'}")
    store.hincrby(key, "fallback_answers", 1)


# ---------------------------------------------------------------------------------------------- reading

def recent(provider: str, model: str) -> Dict[str, Optional[float]]:
    """Success rate and average latency over this process's recent calls of the model."""
    with _window_lock:
        items = list(_windows.get((provider, model), ()))
    latencies = [latency for ok, latency in items if ok and latency is not None]
    return {
        "samples": len(items),
        "success_rate": (sum(1 for ok, _ in items if ok) / len(items)) if items else None,
        "avg_latency_ms": (sum(latencies) / len(latencies)) if latencies else None,
    }


def provider_recent(provider: str) -> Dict[str, Optional[float]]:
    with _window_lock:
        items = [item for (p, _), window in _windows.items() if p == provider for item in window]
    return {"samples": len(items),
            "success_rate": (sum(1 for ok, _ in items if ok) / len(items)) if items else None}


def _num(data: Dict[str, str], field: str) -> float:
    try:
        return float(data.get(field, 0) or 0)
    except ValueError:
        return 0.0


def model_metrics() -> List[Dict[str, object]]:
    rows = []
    for member in _store().smembers(_INDEX):
        provider, _, model = member.partition("|")
        data = _store().hgetall(_key(provider, model))
        calls, successes = int(_num(data, "calls")), int(_num(data, "successes"))
        samples = int(_num(data, "latency_samples"))
        price = price_of(provider, model)
        rows.append({
            "provider": provider, "model": model,
            "requests": calls, "successes": successes, "failures": int(_num(data, "failures")),
            "provider_failures": int(_num(data, "provider_failures")),
            "success_rate": round(successes / calls, 4) if calls else None,
            "fallback_answers": int(_num(data, "fallback_answers")),
            "avg_latency_ms": round(_num(data, "latency_ms_total") / samples, 1) if samples else None,
            "input_tokens": int(_num(data, "input_tokens")), "output_tokens": int(_num(data, "output_tokens")),
            "calls_with_estimated_tokens": int(_num(data, "estimated_token_calls")),
            "estimated_cost_usd": round(_num(data, "cost_usd"), 6),
            "calls_with_unknown_cost": int(_num(data, "unknown_cost_calls")),
            "priced": price is not None,
            "last_success_at": _num(data, "last_success_at") or None,
            "last_failure_at": _num(data, "last_failure_at") or None,
            "last_failure_category": data.get("last_failure_category"),
            "recent": recent(provider, model),
        })
    return sorted(rows, key=lambda row: (str(row["provider"]), str(row["model"])))


def provider_totals(rows: Optional[List[Dict[str, object]]] = None) -> Dict[str, Dict[str, object]]:
    totals: Dict[str, Dict[str, object]] = {}
    for row in rows if rows is not None else model_metrics():
        t = totals.setdefault(str(row["provider"]), {
            "requests": 0, "successes": 0, "failures": 0, "provider_failures": 0, "fallback_answers": 0,
            "input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0.0, "calls_with_unknown_cost": 0,
            "calls_with_estimated_tokens": 0, "last_success_at": None, "last_failure_at": None,
            "_latency_sum": 0.0, "_latency_n": 0,
        })
        for field in ("requests", "successes", "failures", "provider_failures", "fallback_answers", "input_tokens",
                      "output_tokens", "calls_with_unknown_cost", "calls_with_estimated_tokens"):
            t[field] = int(t[field]) + int(row[field])  # type: ignore[arg-type]
        t["estimated_cost_usd"] = round(float(t["estimated_cost_usd"]) + float(row["estimated_cost_usd"]), 6)  # type: ignore[arg-type]
        for field in ("last_success_at", "last_failure_at"):
            if row[field] and (t[field] is None or row[field] > t[field]):  # type: ignore[operator]
                t[field] = row[field]
        if row["avg_latency_ms"] is not None:
            t["_latency_sum"] = float(t["_latency_sum"]) + float(row["avg_latency_ms"]) * int(row["successes"])  # type: ignore[arg-type]
            t["_latency_n"] = int(t["_latency_n"]) + int(row["successes"])  # type: ignore[arg-type]
    for t in totals.values():
        n = int(t.pop("_latency_n"))
        latency_sum = float(t.pop("_latency_sum"))
        t["avg_latency_ms"] = round(latency_sum / n, 1) if n else None
        requests = int(t["requests"])
        t["success_rate"] = round(int(t["successes"]) / requests, 4) if requests else None
    return totals


def budget_status() -> Dict[str, object]:
    day_key, month_key = _period_keys()
    out: Dict[str, object] = {}
    exhausted = False
    for name, key, limit in (("daily", day_key, getattr(settings, "LLM_DAILY_BUDGET_USD", 0.0)),
                             ("monthly", month_key, getattr(settings, "LLM_MONTHLY_BUDGET_USD", 0.0))):
        spent = round(_num(_store().hgetall(key), "usd"), 6)
        limit = float(limit or 0)
        hit = bool(limit > 0 and spent >= limit)
        exhausted = exhausted or hit
        out[name] = {"limit_usd": limit or None, "estimated_spent_usd": spent, "exhausted": hit}
    out["exhausted"] = exhausted
    out["pricing_configured"] = bool(pricing())
    return out


def reset_local() -> None:
    """Tests: forget the per-process windows (the shared counters live in llm_state)."""
    with _window_lock:
        _windows.clear()
