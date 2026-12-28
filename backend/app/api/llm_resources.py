"""LLM resource management API.

Admin (/api/admin/llm/resources, get_current_admin_user): provider/key/quota overview, per-user usage, routing
and exhaustion history, and the controls (limits, priorities, queue, provider enable/disable, per-user limits).
Responses name keys by ordinal ("groq key 2"), never by value; no prompts, answers or provider error text.
Changes are validated, stored in llm_resource_settings / llm_user_limits and audited.

User (/api/llm/queue): a signed-in user's own waiting answers, and cancelling one of them.
"""

import json
import os
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.database import get_db
from backend.app.models.llm_resources import LlmResourceSettings, LlmUserLimit
from backend.app.models.user import User
from backend.app.security.auth import get_current_admin_user, get_current_user
from backend.app.services import audit_log, llm_routing, llm_state
from backend.app.services.llm_circuit import circuit_breaker
from backend.app.services.llm_resources.accounting import accounting, utcnow
from backend.app.services.llm_resources.manager import key_label, require_shared_state, resource_manager
from backend.app.services.llm_resources.policy import (LIMIT_FIELDS, PROVIDERS, PRIORITIES, env_policy, registry,
                                                        validate_overrides)
from backend.app.services.llm_resources.queue import request_queue

admin_router = APIRouter(prefix="/admin/llm/resources", tags=["Admin LLM resources"])
user_router = APIRouter(prefix="/llm", tags=["LLM queue"])

APPROACHING_SHARE = 0.8
# Limit field -> the live counter it is checked against.
USAGE_OF = {"max_concurrent": "in_flight", "rpm": "requests_this_minute", "tpm": "tokens_this_minute",
            "daily_tokens": "tokens_today"}


def _service():
    from backend.app.services.llm_service import llm_service
    return llm_service


def _remaining(details: Dict[str, Dict[str, Any]], usage: Dict[str, Any]) -> Dict[str, Optional[int]]:
    """Remaining quota per field: a number only for a configured limit whose use is known (None otherwise: the
    limit is unlimited, not configured, or the use could not be read)."""
    out: Dict[str, Optional[int]] = {}
    for name in LIMIT_FIELDS:
        used = usage.get(USAGE_OF[name])
        detail = details[name]
        out[name] = max(0, detail["value"] - used) if detail["state"] == "limited" and used is not None else None
    return out


def _key_rows(provider: str, models: List[str]) -> List[Dict[str, Any]]:
    from backend.app.services.llm_service import model_cooldowns
    rows = []
    policy = registry.policy()
    for slot in _service()._key_slots(provider):
        waits = [model_cooldowns.remaining(slot.name, model) for model in models] or [0.0]
        status = resource_manager.key_status(slot.name)
        if min(waits) > 0:
            state = "rejected" if status.get("last_failure_category") in ("auth_error", "insufficient_credits") else "cooling_down"
        else:
            state = "available"
        details = {name: policy.key_limit_detail(slot.name, name) for name in LIMIT_FIELDS}
        usage = resource_manager.key_usage(slot.name)
        rows.append({
            "label": key_label(slot.name), "slot": slot.name, "ordinal": slot.ordinal, "state": state,
            "cooldown_seconds": round(min(waits), 1), "models_cooling_down": sum(1 for w in waits if w > 0),
            "quota_group": policy.quota_group(slot.name), **status,
            # The key's own limits (on top of the provider's), its live use and what is left of each limit.
            "limits": details, "usage": usage, "remaining": _remaining(details, usage),
        })
    return rows


@admin_router.get("")
def overview(admin: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """Providers, keys, quota groups, live capacity, routing scores and the queue."""
    service, policy = _service(), registry.policy()
    providers = []
    for provider in PROVIDERS:
        models = list(getattr(service, f"{provider.upper()}_MODELS", []) or [])
        keys = _key_rows(provider, models)
        groups = sorted({row["quota_group"] for row in keys} or {policy.quota_group(provider)})
        limits = {name: policy.limit(provider, name) or None for name in LIMIT_FIELDS}
        # "limited" (value), "unlimited" (explicitly no limit) or "not_configured" (nothing enforced here; the
        # provider's own quota is unknown), with where the value comes from (environment or admin).
        limit_details = {name: policy.provider_limit_detail(provider, name) for name in LIMIT_FIELDS}
        inflight = resource_manager.provider_inflight(provider)
        group_rows = []
        for group in groups:
            usage = resource_manager.group_usage(group)
            remaining = {}
            for name, used_name in (("rpm", "requests_this_minute"), ("tpm", "tokens_this_minute"), ("daily_tokens", "tokens_today")):
                remaining[name] = max(0, limits[name] - usage[used_name]) if limits[name] else None
            group_rows.append({"group": group, **usage, "remaining": remaining,
                               "keys": [row["label"] for row in keys if row["quota_group"] == group]})
        providers.append({
            "provider": provider, "enabled": policy.enabled(provider), "configured": bool(keys),
            "models": models, "model_scores": llm_routing.score_models(provider, models),
            "keys": keys, "keys_available": sum(1 for row in keys if row["state"] == "available"),
            "limits": limits, "limit_details": limit_details,
            "concurrency_remaining": (max(0, limits["max_concurrent"] - inflight["in_flight"])
                                      if limits["max_concurrent"] else None),
            "quota_groups": group_rows, "circuit": circuit_breaker.snapshot(provider), **inflight,
        })
    return {
        "providers": providers,
        "provider_scores": llm_routing.score_providers(list(PROVIDERS)),
        "routing_strategy": llm_routing.strategy(),
        "queue": {"size": request_queue.size(), "max_size": policy.queue_max_size, "enabled": policy.queue_enabled},
        "stats": resource_manager.stats(),
        "state_shared_across_workers": bool(getattr(llm_state.store, "_redis", None) is not None and llm_state.store.shared),
        "accounting_pending": accounting.pending(),
        "redis_fallbacks": {"count": int(getattr(llm_state.store, "fallbacks", 0)),
                            "last_at": getattr(llm_state.store, "last_fallback_at", None)},
        "shared_state": _shared_state(),
        "notes": [
            "Remaining quota is shown only for limits configured here; provider-side quotas that are not configured "
            "are unknown (providers do not report them to this application).",
            "Provider limits apply to each quota group (keys share their provider's group unless configured "
            "otherwise); key limits apply to one API key on top of them.",
            "Per-minute and daily windows are this application's own count of reserved and reported tokens.",
            "Without Redis, live counters, reservations and the queue are per backend process; where Redis is "
            "required (production by default) new answers are refused while it is unreachable instead.",
        ],
        "generated_at": time.time(),
    }


def _shared_state() -> Dict[str, Any]:
    """How this worker holds the limits: Redis (shared by all workers), required (refuse when Redis is down) or
    per process. Never the Redis URL."""
    required = require_shared_state()
    strict = llm_state.store.strict
    configured = getattr(llm_state.store, "_redis", None) is not None
    reachable = strict.ping() if configured else False
    mode = "redis" if reachable else ("refusing_new_answers" if required else "per_process")
    return {"required": required, "redis_configured": configured, "redis_reachable": reachable, "mode": mode,
            "strict_failures": strict.failures, "last_failure_at": strict.last_failure_at,
            "last_recovered_at": strict.last_recovered_at, "worker_pid": os.getpid(),
            # Workers that renewed their heartbeat in the shared store in the last 15 s (pid-random ids).
            "workers_sharing_limits": len(request_queue.workers()) if reachable or not required else 0,
            "interrupted_answers_recovered": request_queue.recovered}


def _effective_user_limits(user: Optional[User], own: Dict[str, Any], policy) -> Dict[str, Any]:
    is_admin = bool(getattr(user, "is_admin", False))

    def pick(name: str, default: int) -> int:
        return int(own[name]) if own.get(name) is not None else default

    return {"daily_tokens": pick("daily_tokens", 0 if is_admin else policy.user_daily_tokens),
            "monthly_tokens": pick("monthly_tokens", 0 if is_admin else policy.user_monthly_tokens),
            "max_concurrent": pick("max_concurrent", policy.user_max_concurrent),
            "priority": int(own.get("priority") if own.get("priority") is not None else (2 if is_admin else 1))}


@admin_router.get("/users")
def users(limit: int = Query(200, ge=1, le=1000), admin: User = Depends(get_current_admin_user),
          db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Per-user usage this month (from the history) with live in-flight answers and remaining budget."""
    accounting.flush()
    policy = registry.policy()
    rows = accounting.users_report(db, limit=limit)
    overrides = {row.user_id: row for row in db.query(LlmUserLimit).all()}
    known = {row["user_id"] for row in rows}
    for user_id in overrides.keys() - known:  # users with their own limits but no usage yet
        person = db.get(User, user_id)
        rows.append({"user_id": user_id, "email": getattr(person, "email", None), "name": getattr(person, "name", None),
                     "is_admin": bool(getattr(person, "is_admin", False)), "calls": 0, "successes": 0, "failures": 0,
                     "input_tokens": 0, "output_tokens": 0, "day_tokens": 0, "month_tokens": 0, "last_call_at": None})
    people = {u.id: u for u in db.query(User).filter(User.id.in_([r["user_id"] for r in rows])).all()} if rows else {}
    for row in rows:
        own_row = overrides.get(row["user_id"])
        own = ({"daily_tokens": own_row.daily_tokens, "monthly_tokens": own_row.monthly_tokens,
                "max_concurrent": own_row.max_concurrent, "priority": own_row.priority} if own_row else {})
        limits = _effective_user_limits(people.get(row["user_id"]), own, policy)
        live = resource_manager.user_live(row["user_id"])
        day = max(row["day_tokens"], live["day_tokens_live"] or 0)
        month = max(row["month_tokens"], live["month_tokens_live"] or 0)
        remaining_day = max(0, limits["daily_tokens"] - day) if limits["daily_tokens"] else None
        remaining_month = max(0, limits["monthly_tokens"] - month) if limits["monthly_tokens"] else None
        approaching = any(limit and used >= APPROACHING_SHARE * limit
                          for limit, used in ((limits["daily_tokens"], day), (limits["monthly_tokens"], month)))
        row.update({"limits": limits, "has_own_limits": own_row is not None, "in_flight": live["in_flight"],
                    "day_tokens": day, "month_tokens": month, "remaining_today": remaining_day,
                    "remaining_this_month": remaining_month, "approaching_limit": bool(approaching),
                    "priority_label": PRIORITIES.get(limits["priority"], "normal")})
    return {"users": rows, "defaults": {"daily_tokens": policy.user_daily_tokens, "monthly_tokens": policy.user_monthly_tokens,
                                        "max_concurrent": policy.user_max_concurrent},
            "generated_at": time.time()}


@admin_router.get("/routing")
def routing(hours: int = Query(24, ge=1, le=24 * 31), admin: User = Depends(get_current_admin_user),
            db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Calls, successes, failures, fallback answers, latency and resource events over the last `hours`."""
    accounting.flush()
    return {**accounting.routing_report(db, hours=hours), "live": resource_manager.stats(),
            "queue_size": request_queue.size(), "generated_at": time.time()}


def _settings_body(db: Session) -> Dict[str, Any]:
    """Effective and environment values, the administrators' own limit overrides (so a form can tell an admin
    value from an inherited one), where each limit comes from, and the configured key slots (labels only)."""
    row = db.get(LlmResourceSettings, 1)
    try:
        stored = validate_overrides(json.loads(row.settings)) if row is not None and row.settings else {}
    except (TypeError, ValueError):
        stored = {}
    policy = registry.policy()
    service = _service()
    slots = [{"slot": slot.name, "label": key_label(slot.name), "provider": provider}
             for provider in PROVIDERS for slot in service._key_slots(provider)]
    return {"effective": policy.public(), "environment": env_policy().public(),
            "admin_overrides": {"provider_limits": stored.get("provider_limits", {}),
                                "key_limits": stored.get("key_limits", {})},
            "limit_sources": policy.limit_sources, "key_slots": slots}


@admin_router.get("/settings")
def get_settings(admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    return _settings_body(db)


@admin_router.put("/settings")
def put_settings(payload: Dict[str, Any], request: Request, admin: User = Depends(get_current_admin_user),
                 db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Replace the stored overrides with the given values (a value of null returns to the environment value)."""
    try:
        overrides = validate_overrides(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    row = db.get(LlmResourceSettings, 1)
    if row is None:
        row = LlmResourceSettings(id=1, settings="{}")
        db.add(row)
    row.settings = json.dumps(overrides, sort_keys=True)
    row.updated_at = utcnow()
    row.updated_by = admin.id
    db.commit()
    registry.invalidate()
    audit_log.record("llm_resource_settings_changed", request=request, principal=admin,
                     details={"keys": sorted(overrides)})
    return _settings_body(db)


class UserLimitsIn(BaseModel):
    daily_tokens: Optional[int] = Field(default=None, ge=0)
    monthly_tokens: Optional[int] = Field(default=None, ge=0)
    max_concurrent: Optional[int] = Field(default=None, ge=0, le=100)
    priority: int = Field(default=1, ge=0, le=2)


@admin_router.put("/users/{user_id}/limits")
def put_user_limits(user_id: str, payload: UserLimitsIn, request: Request, admin: User = Depends(get_current_admin_user),
                    db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Set one user's limits (null = the global default, 0 = no limit) and priority (0 low, 1 normal, 2 high)."""
    if db.get(User, user_id) is None:
        raise HTTPException(status_code=404, detail="User not found")
    row = db.get(LlmUserLimit, user_id) or LlmUserLimit(user_id=user_id)
    row.daily_tokens, row.monthly_tokens = payload.daily_tokens, payload.monthly_tokens
    row.max_concurrent, row.priority = payload.max_concurrent, payload.priority
    row.updated_at, row.updated_by = utcnow(), admin.id
    db.merge(row)
    db.commit()
    registry.invalidate()
    audit_log.record("llm_user_limits_changed", request=request, principal=admin, target=user_id,
                     details=payload.model_dump())
    return {"user_id": user_id, **payload.model_dump()}


@admin_router.delete("/users/{user_id}/limits")
def delete_user_limits(user_id: str, request: Request, admin: User = Depends(get_current_admin_user),
                       db: Session = Depends(get_db)) -> Dict[str, Any]:
    row = db.get(LlmUserLimit, user_id)
    if row is not None:
        db.delete(row)
        db.commit()
    registry.invalidate()
    audit_log.record("llm_user_limits_cleared", request=request, principal=admin, target=user_id)
    return {"user_id": user_id, "cleared": row is not None}


QUEUE_UNAVAILABLE = "The queue status is temporarily unavailable. Please try again in a moment."


@user_router.get("/queue")
def my_queue(current_user: User = Depends(get_current_user)) -> Dict[str, Any]:
    """Your answers that are waiting for AI capacity (position 0 = next)."""
    try:
        tickets = request_queue.tickets_of(current_user.id)
    except Exception:  # shared state unreachable: say so, never an internal error page
        raise HTTPException(status_code=503, detail=QUEUE_UNAVAILABLE, headers={"Retry-After": "5"}) from None
    return {"tickets": tickets, "generated_at": time.time()}


@user_router.delete("/queue/{ticket_id}")
def cancel_my_ticket(ticket_id: str, current_user: User = Depends(get_current_user)) -> Dict[str, Any]:
    try:
        cancelled = request_queue.cancel(current_user.id, ticket_id)
    except Exception:
        raise HTTPException(status_code=503, detail=QUEUE_UNAVAILABLE, headers={"Retry-After": "5"}) from None
    if not cancelled:
        raise HTTPException(status_code=404, detail="No such waiting answer")
    return {"cancelled": ticket_id}
