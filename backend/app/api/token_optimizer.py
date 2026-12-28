"""Token optimizer admin API (/api/admin/llm/token-optimizer, get_current_admin_user).

Every figure comes from the database (token_optimization_events + llm_usage_events), never from samples:
  estimated_*   tokenizer counts made before sending (method per row: exact / approximate / heuristic)
  actual_*      provider-reported usage (llm_usage_events rows with tokens_estimated = false)
Cost uses LLM_MODEL_PRICING only; a model without a price is "unpriced" (never guessed). No prompt text, answer
text, provider error text or API key is returned; keys are named by ordinal label.
"""

import json
from collections import defaultdict
from datetime import timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from backend.app.database import get_db
from backend.app.models.llm_resources import LlmUsageEvent, TokenOptimizationEvent, TokenOptimizerSettings
from backend.app.models.user import User
from backend.app.security.auth import get_current_admin_user
from backend.app.services import audit_log, llm_metrics
from backend.app.services.llm_resources.accounting import accounting, utcnow
from backend.app.services.token_optimizer.cache import optimizer_cache
from backend.app.services.token_optimizer.config import env_defaults, optimizer_config, validate_overrides
from backend.app.services.token_optimizer.tokenizer import tokenizers

admin_router = APIRouter(prefix="/admin/llm/token-optimizer", tags=["Admin token optimizer"])

MAX_ROWS = 20000  # rows aggregated per request (most recent first)
SECTIONS = ("system", "fixed_instructions", "question", "rag", "history", "memory", "summary")


def _window(days: int):
    return utcnow() - timedelta(days=max(1, min(int(days), 90)))


def _load(db: Session, days: int, user_id: Optional[str] = None):
    """(optimization rows, {optimization_id: [usage rows]}) of the window."""
    accounting.flush()  # include rows this worker has not written yet
    query = db.query(TokenOptimizationEvent).filter(TokenOptimizationEvent.created_at >= _window(days))
    if user_id:
        query = query.filter(TokenOptimizationEvent.user_id == user_id)
    rows = query.order_by(TokenOptimizationEvent.created_at.desc()).limit(MAX_ROWS).all()
    calls: Dict[str, List[LlmUsageEvent]] = defaultdict(list)
    ids = [row.id for row in rows]
    for start in range(0, len(ids), 1000):
        chunk = ids[start:start + 1000]
        for call in (db.query(LlmUsageEvent).filter(LlmUsageEvent.optimization_id.in_(chunk))
                     .order_by(LlmUsageEvent.created_at.asc()).all()):
            calls[call.optimization_id].append(call)
    return rows, calls


def _details(row: TokenOptimizationEvent) -> Dict[str, Any]:
    try:
        return json.loads(row.details) if row.details else {}
    except Exception:
        return {}


def _answer_call(calls: List[LlmUsageEvent]) -> Optional[LlmUsageEvent]:
    return next((c for c in reversed(calls) if c.status == "success"), None)


def _price_saving(call: Optional[LlmUsageEvent], saved_tokens: int) -> Optional[float]:
    if call is None or saved_tokens <= 0:
        return 0.0 if saved_tokens <= 0 else None
    price = llm_metrics.price_of(call.provider, call.model)
    if price is None:
        return None
    return saved_tokens * price[0] / 1_000_000


def _summary(rows, calls) -> Dict[str, Any]:
    out = {
        "requests": len(rows), "applied": 0, "shadow": 0, "not_applied": defaultdict(int),
        "estimated_original_tokens": 0, "estimated_optimized_tokens": 0, "estimated_sent_tokens": 0,
        "estimated_saved_tokens": 0, "shadow_estimated_saveable_tokens": 0,
        "actual_input_tokens": 0, "actual_output_tokens": 0, "actual_cached_tokens": 0,
        "calls_with_actual_usage": 0, "calls_estimated_only": 0, "provider_calls": 0, "failed_calls": 0,
        "retries": 0, "fallback_requests": 0, "budget_violations": 0, "mandatory_overflow_requests": 0,
        "complexity": defaultdict(int), "token_methods": defaultdict(int), "optimizer_ms_avg": None,
        "estimated_cost_saved_usd": 0.0, "unpriced_saving_requests": 0, "actual_cost_usd": 0.0,
        "unpriced_calls": 0, "estimate_vs_actual": None,
    }
    ms, ratios = [], []
    for row in rows:
        own = calls.get(row.id, [])
        out["estimated_original_tokens"] += row.original_tokens
        out["estimated_optimized_tokens"] += row.optimized_tokens
        out["estimated_sent_tokens"] += row.sent_tokens
        out["complexity"][row.complexity] += 1
        out["token_methods"][row.token_method] += 1
        if row.optimizer_ms is not None:
            ms.append(row.optimizer_ms)
        if not row.budget_ok:
            out["budget_violations"] += 1
        if row.mandatory_overflow:
            out["mandatory_overflow_requests"] += 1
        saved = max(0, row.original_tokens - row.sent_tokens)
        if row.applied:
            out["applied"] += 1
            out["estimated_saved_tokens"] += saved
            money = _price_saving(_answer_call(own), saved)
            if money is None:
                out["unpriced_saving_requests"] += 1
            else:
                out["estimated_cost_saved_usd"] += money
        else:
            out["not_applied"][row.reason or "unknown"] += 1
            if row.mode == "shadow":
                out["shadow"] += 1
                out["shadow_estimated_saveable_tokens"] += max(0, row.original_tokens - row.optimized_tokens)
        providers = [c.provider for c in own]
        if len(set(providers)) > 1:
            out["fallback_requests"] += 1
        out["retries"] += max(0, len(own) - 1)
        estimates = _details(row).get("sent_estimates") or {}
        for call in own:
            out["provider_calls"] += 1
            if call.status != "success":
                out["failed_calls"] += 1
                continue
            if call.tokens_estimated:
                out["calls_estimated_only"] += 1
                continue
            out["calls_with_actual_usage"] += 1
            out["actual_input_tokens"] += call.input_tokens
            out["actual_output_tokens"] += call.output_tokens
            out["actual_cached_tokens"] += call.cached_tokens or 0
            cost = llm_metrics.estimate_cost(call.provider, call.model, call.input_tokens, call.output_tokens)
            if cost is None:
                out["unpriced_calls"] += 1
            else:
                out["actual_cost_usd"] += cost
            estimate = estimates.get(f"{call.provider}:{call.model}")
            if estimate:
                ratios.append(call.input_tokens / float(estimate))
    out["optimizer_ms_avg"] = round(sum(ms) / len(ms), 1) if ms else None
    if out["estimated_original_tokens"]:
        out["estimated_reduction_percent"] = round(
            100.0 * out["estimated_saved_tokens"] / max(1, sum(r.original_tokens for r in rows if r.applied)), 1)
    else:
        out["estimated_reduction_percent"] = None
    if ratios:
        ratios.sort()
        out["estimate_vs_actual"] = {"calls": len(ratios), "median_ratio": round(ratios[len(ratios) // 2], 3),
                                     "min_ratio": round(ratios[0], 3), "max_ratio": round(ratios[-1], 3)}
    out["estimated_cost_saved_usd"] = round(out["estimated_cost_saved_usd"], 6)
    out["actual_cost_usd"] = round(out["actual_cost_usd"], 6)
    for key in ("not_applied", "complexity", "token_methods"):
        out[key] = dict(out[key])
    return out


def _components(rows) -> Dict[str, Any]:
    sections = {name: {"original": 0, "optimized": 0, "allocated": 0, "requests": 0} for name in SECTIONS}
    stats = defaultdict(int)
    cache = defaultdict(int)
    for row in rows:
        details = _details(row)
        for name, values in (details.get("sections") or {}).items():
            if name in sections and isinstance(values, dict):
                target = sections[name]
                target["original"] += int(values.get("original") or 0)
                target["optimized"] += int(values.get("optimized") or 0)
                target["allocated"] += int(values.get("allocated") or 0)
                target["requests"] += 1
        for group in ("rag", "history", "summary"):
            for key, value in (details.get(group) or {}).items():
                if isinstance(value, bool):
                    stats[f"{group}.{key}"] += int(value)
                elif isinstance(value, (int, float)):
                    stats[f"{group}.{key}"] += value
        for key, value in (details.get("cache") or {}).items():
            cache[key] += int(value or 0)
        repeat = details.get("prefix_repeat")
        if repeat is not None:
            cache["prefix_hit" if repeat else "prefix_miss"] += 1
    for values in sections.values():
        values["saved"] = max(0, values["original"] - values["optimized"])
    return {"sections": sections, "stats": dict(stats), "cache": dict(cache)}


@admin_router.get("")
def overview(days: int = Query(7, ge=1, le=90), admin: User = Depends(get_current_admin_user),
             db: Session = Depends(get_db)) -> Dict[str, Any]:
    rows, calls = _load(db, days)
    return {
        "window_days": days,
        "config": optimizer_config.current(),
        "environment": env_defaults(),
        "summary": _summary(rows, calls),
        "components": _components(rows),
        "tokenizers": tokenizers.status(),
        "calibration": tokenizers.calibration(),
        "tokenizer_mismatches": tokenizers.mismatches(),
        "process_cache": dict(optimizer_cache.stats),
        "rows_capped": len(rows) >= MAX_ROWS,
    }


@admin_router.get("/providers")
def providers(days: int = Query(7, ge=1, le=90), admin: User = Depends(get_current_admin_user),
              db: Session = Depends(get_db)) -> Dict[str, Any]:
    rows, calls = _load(db, days)
    by_row = {row.id: row for row in rows}
    table: Dict[tuple, Dict[str, Any]] = {}
    for opt_id, own in calls.items():
        row = by_row.get(opt_id)
        answer = _answer_call(own)
        first = own[0].provider if own else None
        for index, call in enumerate(own):
            key = (call.provider, call.model, call.key_label or "")
            entry = table.setdefault(key, {
                "provider": call.provider, "model": call.model, "key_label": call.key_label, "calls": 0,
                "successes": 0, "failures": 0, "retries": 0, "fallback_answers": 0, "actual_input_tokens": 0,
                "actual_output_tokens": 0, "actual_cached_tokens": 0, "estimated_only_calls": 0,
                "estimated_sent_tokens": 0, "estimated_saved_tokens": 0, "actual_cost_usd": None,
                "estimated_cost_saved_usd": None,
            })
            entry["calls"] += 1
            if index > 0:
                entry["retries"] += 1
            if call.status != "success":
                entry["failures"] += 1
                continue
            entry["successes"] += 1
            if call is answer and row is not None:
                entry["estimated_sent_tokens"] += row.sent_tokens
                saved = max(0, row.original_tokens - row.sent_tokens) if row.applied else 0
                entry["estimated_saved_tokens"] += saved
                money = _price_saving(call, saved)
                if money is not None:
                    entry["estimated_cost_saved_usd"] = (entry["estimated_cost_saved_usd"] or 0.0) + money
                if first and call.provider != first:
                    entry["fallback_answers"] += 1
            if call.tokens_estimated:
                entry["estimated_only_calls"] += 1
                continue
            entry["actual_input_tokens"] += call.input_tokens
            entry["actual_output_tokens"] += call.output_tokens
            entry["actual_cached_tokens"] += call.cached_tokens or 0
            cost = llm_metrics.estimate_cost(call.provider, call.model, call.input_tokens, call.output_tokens)
            if cost is not None:
                entry["actual_cost_usd"] = (entry["actual_cost_usd"] or 0.0) + cost
    items = sorted(table.values(), key=lambda e: (e["provider"], e["model"], e["key_label"] or ""))
    return {"window_days": days, "items": items}


@admin_router.get("/users")
def users(days: int = Query(7, ge=1, le=90), limit: int = Query(100, ge=1, le=1000),
          admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    rows, calls = _load(db, days)
    per_user: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        entry = per_user.setdefault(row.user_id or "", {
            "user_id": row.user_id, "requests": 0, "applied": 0, "conversations": set(),
            "estimated_original_tokens": 0, "estimated_sent_tokens": 0, "estimated_saved_tokens": 0,
            "actual_input_tokens": 0, "actual_output_tokens": 0})
        entry["requests"] += 1
        entry["applied"] += int(row.applied)
        if row.conversation_id:
            entry["conversations"].add(row.conversation_id)
        entry["estimated_original_tokens"] += row.original_tokens
        entry["estimated_sent_tokens"] += row.sent_tokens
        entry["estimated_saved_tokens"] += max(0, row.original_tokens - row.sent_tokens) if row.applied else 0
        for call in calls.get(row.id, []):
            if call.status == "success" and not call.tokens_estimated:
                entry["actual_input_tokens"] += call.input_tokens
                entry["actual_output_tokens"] += call.output_tokens
    ids = [uid for uid in per_user if uid]
    emails = {u.id: u.email for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}
    items = []
    for uid, entry in per_user.items():
        entry["conversations"] = len(entry["conversations"])
        entry["email"] = emails.get(uid) if uid else None
        items.append(entry)
    items.sort(key=lambda e: -e["estimated_saved_tokens"])
    return {"window_days": days, "items": items[:limit]}


@admin_router.get("/requests")
def recent_requests(days: int = Query(7, ge=1, le=90), limit: int = Query(50, ge=1, le=500),
                    user_id: Optional[str] = None, admin: User = Depends(get_current_admin_user),
                    db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Per-request before/after (estimates) and the provider calls with their actual usage."""
    rows, calls = _load(db, days, user_id=user_id)
    items = []
    for row in rows[:limit]:
        details = _details(row)
        items.append({
            "id": row.id, "created_at": row.created_at.isoformat() + "Z", "user_id": row.user_id,
            "conversation_id": row.conversation_id, "path": row.path, "mode": row.mode, "applied": row.applied,
            "reason": row.reason, "complexity": row.complexity, "token_method": row.token_method,
            "estimated_original_tokens": row.original_tokens, "estimated_optimized_tokens": row.optimized_tokens,
            "estimated_sent_tokens": row.sent_tokens, "profile_total": row.profile_total,
            "effective_total": row.effective_total, "mandatory_overflow": row.mandatory_overflow,
            "budget_ok": row.budget_ok, "optimizer_ms": row.optimizer_ms,
            "sections": details.get("sections") or {},
            "calls": [{"provider": c.provider, "model": c.model, "key_label": c.key_label, "status": c.status,
                       "failure_category": c.failure_category, "input_tokens": c.input_tokens,
                       "output_tokens": c.output_tokens, "cached_tokens": c.cached_tokens,
                       "tokens_estimated": c.tokens_estimated} for c in calls.get(row.id, [])],
        })
    return {"window_days": days, "items": items}


@admin_router.get("/settings")
def get_settings(admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)) -> Dict[str, Any]:
    row = db.get(TokenOptimizerSettings, 1)
    return {"effective": optimizer_config.current(), "environment": env_defaults(),
            "overrides": json.loads(row.settings) if row and row.settings else {}}


@admin_router.put("/settings")
def put_settings(payload: Dict[str, Any], request: Request, admin: User = Depends(get_current_admin_user),
                 db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Replace the stored overrides (mode on/shadow/off, rollout percent, budgets per profile, limits)."""
    overrides, error = validate_overrides(payload)
    if error:
        raise HTTPException(status_code=422, detail=error)
    row = db.get(TokenOptimizerSettings, 1)
    if row is None:
        row = TokenOptimizerSettings(id=1, settings="{}")
        db.add(row)
    row.settings = json.dumps(overrides, sort_keys=True)
    row.updated_at = utcnow()
    row.updated_by = admin.id
    db.commit()
    optimizer_config.invalidate()
    audit_log.record("token_optimizer_settings_changed", request=request, principal=admin,
                     details={"keys": sorted(overrides), "mode": overrides.get("mode")})
    return {"effective": optimizer_config.current(), "environment": env_defaults(), "overrides": overrides}
