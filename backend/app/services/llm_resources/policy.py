"""ProviderRegistry: the effective resource policy (LLM_* settings overridden by the administrators' values
stored in llm_resource_settings) and per-user limits (llm_user_limits).

Values are cached for a few seconds per process, so every worker picks up an administrator's change within
CACHE_SECONDS without a database read per request. Reading the database never breaks an answer: on any error
the environment values are used.
"""

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union

from backend.app.config import settings

logger = logging.getLogger(__name__)

PROVIDERS = ("groq", "gemini", "openrouter")
CACHE_SECONDS = 5.0
LIMIT_FIELDS = ("max_concurrent", "rpm", "tpm", "daily_tokens")
# A configured limit is a whole number > 0 or UNLIMITED (explicitly no limit). A field that is absent is not
# configured: this application then enforces nothing and the provider's own quota is unknown. Both 0 (the older
# spelling of "no limit") and the word "unlimited" are read as UNLIMITED. No limit is ever assumed.
UNLIMITED = "unlimited"
LimitValue = Union[int, str]
SLOT_NAME = re.compile(r"^(groq|gemini|openrouter)(#[1-9][0-9]?)?$")
DEFAULT_WEIGHTS = {"priority": 0.4, "reliability": 0.25, "latency": 0.1, "cost": 0.1, "capacity": 0.15}
PRIORITIES = {0: "low", 1: "normal", 2: "high"}

# Keys an administrator may set (validated by `validate_overrides`), with their types.
EDITABLE: Dict[str, type] = {
    "user_daily_tokens": int,
    "user_monthly_tokens": int,
    "user_max_concurrent": int,
    "global_max_concurrent": int,
    "request_token_estimate": int,
    "fair_share": float,
    "queue_enabled": bool,
    "queue_max_wait_seconds": float,
    "queue_max_per_user": int,
    "queue_max_size": int,
    "queue_max_retries": int,
    "provider_limits": dict,
    "key_limits": dict,
    "quota_groups": dict,
    "provider_enabled": dict,
    "provider_priority": list,
    "model_priority": dict,
    "routing_weights": dict,
    "routing_strategy": str,
}
STRATEGIES = ("priority", "adaptive", "scored")


def _json(raw: str, default):
    if not raw:
        return default
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("LLM resource setting is not valid JSON; ignored")
        return default
    return value if isinstance(value, type(default)) else default


@dataclass
class Policy:
    user_daily_tokens: int = 0
    user_monthly_tokens: int = 0
    user_max_concurrent: int = 0
    global_max_concurrent: int = 0
    request_token_estimate: int = 4000
    fair_share: float = 0.5
    queue_enabled: bool = True
    queue_max_wait_seconds: float = 30.0
    queue_max_per_user: int = 2
    queue_max_size: int = 200
    queue_max_retries: int = 2
    queue_fairness_seconds: float = 5.0
    provider_limits: Dict[str, Dict[str, LimitValue]] = field(default_factory=dict)
    # Per API key ("groq" = key 1, "groq#1" = key 2, ...), enforced on top of the provider's limits.
    key_limits: Dict[str, Dict[str, LimitValue]] = field(default_factory=dict)
    # Where each configured limit comes from: "environment" or "admin" ({provider or slot: {field: source}}).
    limit_sources: Dict[str, Dict[str, str]] = field(default_factory=dict)
    quota_groups: Dict[str, str] = field(default_factory=dict)
    provider_enabled: Dict[str, bool] = field(default_factory=dict)
    provider_priority: List[str] = field(default_factory=list)
    model_priority: Dict[str, List[str]] = field(default_factory=dict)
    routing_weights: Dict[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    routing_strategy: str = "priority"
    overridden: List[str] = field(default_factory=list)

    def limit(self, provider: str, name: str) -> int:
        """The provider's enforced limit: 0 when there is none (unlimited or not configured)."""
        return _enforced((self.provider_limits.get(provider) or {}).get(name))

    def key_limit(self, slot_name: str, name: str) -> int:
        """The key's own enforced limit: 0 when there is none (unlimited or not configured)."""
        return _enforced((self.key_limits.get(slot_name) or {}).get(name))

    def provider_limit_detail(self, provider: str, name: str) -> Dict[str, Any]:
        """{"state": "limited" | "unlimited" | "not_configured", "value": int | None, "source": "environment" |
        "admin" | None}."""
        return _detail((self.provider_limits.get(provider) or {}).get(name),
                       (self.limit_sources.get(provider) or {}).get(name))

    def key_limit_detail(self, slot_name: str, name: str) -> Dict[str, Any]:
        return _detail((self.key_limits.get(slot_name) or {}).get(name),
                       (self.limit_sources.get(f"key:{slot_name}") or {}).get(name))

    def quota_group(self, slot_name: str) -> str:
        provider = str(slot_name).split("#", 1)[0]
        return str(self.quota_groups.get(slot_name) or self.quota_groups.get(provider) or provider)

    def enabled(self, provider: str) -> bool:
        return bool(self.provider_enabled.get(provider, True))

    def owner_max(self, provider: str, priority: int = 1) -> int:
        """Most slots of a provider one user may hold at once (0 = no cap). High priority users are not capped;
        the cap never drops below 1 (a user can always get one slot when one is free)."""
        total = self.limit(provider, "max_concurrent")
        if total <= 0 or self.fair_share <= 0 or priority >= 2:
            return 0
        share = self.fair_share * (0.5 if priority <= 0 else 1.0)
        return max(1, int(total * min(1.0, share)))

    def public(self) -> Dict[str, Any]:
        data = {name: getattr(self, name) for name in EDITABLE}
        data["queue_fairness_seconds"] = self.queue_fairness_seconds
        data["overridden"] = list(self.overridden)
        return data


def env_policy() -> Policy:
    weights = dict(DEFAULT_WEIGHTS)
    weights.update({k: float(v) for k, v in _json(getattr(settings, "LLM_ROUTING_WEIGHTS", ""), {}).items()
                    if k in DEFAULT_WEIGHTS and isinstance(v, (int, float))})
    return Policy(
        user_daily_tokens=max(0, int(getattr(settings, "LLM_USER_DAILY_TOKEN_LIMIT", 0) or 0)),
        user_monthly_tokens=max(0, int(getattr(settings, "LLM_USER_MONTHLY_TOKEN_LIMIT", 0) or 0)),
        user_max_concurrent=max(0, int(getattr(settings, "LLM_USER_MAX_CONCURRENT", 0) or 0)),
        global_max_concurrent=max(0, int(getattr(settings, "LLM_GLOBAL_MAX_CONCURRENT", 0) or 0)),
        request_token_estimate=max(1, int(getattr(settings, "LLM_REQUEST_TOKEN_ESTIMATE", 4000) or 4000)),
        fair_share=max(0.0, min(1.0, float(getattr(settings, "LLM_FAIR_SHARE", 0.5) or 0))),
        queue_enabled=bool(getattr(settings, "LLM_QUEUE_ENABLED", True)),
        queue_max_wait_seconds=max(0.0, float(getattr(settings, "LLM_QUEUE_MAX_WAIT_SECONDS", 30) or 0)),
        queue_max_per_user=max(0, int(getattr(settings, "LLM_QUEUE_MAX_PER_USER", 2) or 0)),
        queue_max_size=max(0, int(getattr(settings, "LLM_QUEUE_MAX_SIZE", 200) or 0)),
        queue_max_retries=max(0, int(getattr(settings, "LLM_QUEUE_MAX_RETRIES", 2) or 0)),
        queue_fairness_seconds=max(0.0, float(getattr(settings, "LLM_QUEUE_FAIRNESS_SECONDS", 5) or 0)),
        provider_limits=_clean_limits(_json(getattr(settings, "LLM_PROVIDER_LIMITS", ""), {})),
        key_limits=_clean_key_limits(_json(getattr(settings, "LLM_KEY_LIMITS", ""), {})),
        quota_groups={str(k): str(v) for k, v in _json(getattr(settings, "LLM_KEY_QUOTA_GROUPS", ""), {}).items()},
        routing_weights=weights,
        routing_strategy=(str(getattr(settings, "LLM_ROUTING_STRATEGY", "priority") or "priority").strip().lower()
                          if str(getattr(settings, "LLM_ROUTING_STRATEGY", "priority") or "").strip().lower() in STRATEGIES
                          else "priority"),
    )


def _limit_value(value: Any) -> Optional[LimitValue]:
    """One limit as configured -> int > 0, UNLIMITED, or None (not configured). Raises ValueError when invalid."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip().lower()
        if text == UNLIMITED:
            return UNLIMITED
        if text == "":
            return None
        raise ValueError("a limit is a whole number >= 0 or \"unlimited\"")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("a limit is a whole number >= 0 or \"unlimited\"")
    return UNLIMITED if value == 0 else int(value)


def _enforced(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _detail(value: Any, source: Optional[str]) -> Dict[str, Any]:
    if value == UNLIMITED:
        return {"state": "unlimited", "value": None, "source": source}
    if _enforced(value):
        return {"state": "limited", "value": int(value), "source": source}
    return {"state": "not_configured", "value": None, "source": None}


def _clean_row(limits: Any, strict: bool) -> Dict[str, LimitValue]:
    """Configured fields only (absent / null fields are not configured). strict: raise on bad input, otherwise
    (environment) drop the bad field with a warning."""
    if not isinstance(limits, dict):
        if strict:
            raise ValueError(f"limits are an object with the fields {', '.join(LIMIT_FIELDS)}")
        return {}
    values: Dict[str, LimitValue] = {}
    for name, raw in limits.items():
        if name not in LIMIT_FIELDS:
            if strict:
                raise ValueError(f"limit fields are {', '.join(LIMIT_FIELDS)}")
            continue
        try:
            value = _limit_value(raw)
        except ValueError:
            if strict:
                raise
            logger.warning("LLM limit %s ignored: not a whole number or \"unlimited\"", name)
            continue
        if value is not None:
            values[name] = value
    return values


def _clean_limits(raw: Dict[str, Any], strict: bool = False) -> Dict[str, Dict[str, LimitValue]]:
    cleaned: Dict[str, Dict[str, LimitValue]] = {}
    for provider, limits in (raw or {}).items():
        if provider not in PROVIDERS:
            if strict:
                raise ValueError("provider_limits: providers are groq, gemini, openrouter")
            continue
        cleaned[provider] = _clean_row(limits, strict)
    return cleaned


def _clean_key_limits(raw: Dict[str, Any], strict: bool = False) -> Dict[str, Dict[str, LimitValue]]:
    """{"groq": {...}, "groq#1": {...}}: per key slot ("groq" is the provider's normal key, "groq#1" its first
    fallback key). The limits of a key, never the key itself."""
    cleaned: Dict[str, Dict[str, LimitValue]] = {}
    for slot, limits in (raw or {}).items():
        if not isinstance(slot, str) or not SLOT_NAME.match(slot):
            if strict:
                raise ValueError('key_limits: keys are slot names such as "groq" (key 1) or "groq#1" (key 2)')
            continue
        cleaned[slot] = _clean_row(limits, strict)
    return cleaned


def validate_overrides(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Administrator input -> stored overrides. Unknown keys and wrong types are rejected (ValueError)."""
    if not isinstance(raw, dict):
        raise ValueError("settings must be an object")
    out: Dict[str, Any] = {}
    for name, value in raw.items():
        if name not in EDITABLE:
            raise ValueError(f"unknown setting: {name}")
        if value is None:
            continue  # None = back to the environment value
        kind = EDITABLE[name]
        if kind is bool:
            if not isinstance(value, bool):
                raise ValueError(f"{name} must be true or false")
            out[name] = value
        elif kind in (int, float):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise ValueError(f"{name} must be a number >= 0")
            if name == "fair_share" and value > 1:
                raise ValueError("fair_share must be between 0 and 1")
            if name == "request_token_estimate" and value < 1:
                raise ValueError("request_token_estimate must be at least 1")
            out[name] = kind(value)
        elif name in ("provider_limits", "key_limits"):
            if not isinstance(value, dict):
                raise ValueError(f"{name} must be an object")
            try:
                cleaned = _clean_limits(value, strict=True) if name == "provider_limits" else _clean_key_limits(value, strict=True)
            except ValueError as exc:
                raise ValueError(f"{name}: {exc}") from None
            out[name] = {scope: row for scope, row in cleaned.items() if row}
        elif name == "quota_groups":
            if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) and v.strip()
                                                      and k.split("#", 1)[0] in PROVIDERS for k, v in value.items()):
                raise ValueError("quota_groups: {\"groq#1\": \"group name\"}")
            out[name] = {k: v.strip()[:64] for k, v in value.items()}
        elif name == "provider_enabled":
            if not isinstance(value, dict) or any(p not in PROVIDERS or not isinstance(v, bool) for p, v in value.items()):
                raise ValueError("provider_enabled: {\"groq\": true}")
            out[name] = value
        elif name == "provider_priority":
            if not isinstance(value, list) or any(p not in PROVIDERS for p in value) or len(set(value)) != len(value):
                raise ValueError("provider_priority: a list of distinct providers")
            out[name] = value
        elif name == "model_priority":
            if not isinstance(value, dict) or any(p not in PROVIDERS or not isinstance(v, list)
                                                  or not all(isinstance(m, str) for m in v) for p, v in value.items()):
                raise ValueError("model_priority: {\"groq\": [\"model\", ...]}")
            out[name] = {p: [m.strip() for m in v if m.strip()] for p, v in value.items()}
        elif name == "routing_strategy":
            if value not in STRATEGIES:
                raise ValueError(f"routing_strategy: one of {', '.join(STRATEGIES)}")
            out[name] = value
        elif name == "routing_weights":
            if not isinstance(value, dict) or any(k not in DEFAULT_WEIGHTS or isinstance(v, bool)
                                                  or not isinstance(v, (int, float)) or v < 0 for k, v in value.items()):
                raise ValueError(f"routing_weights: fields are {', '.join(DEFAULT_WEIGHTS)}")
            out[name] = {k: float(v) for k, v in value.items()}
    return out


class ProviderRegistry:
    """Cached policy and per-user limits. One thread reloads at a time (single flight): while it does, the others
    keep using the previous values, so a burst of requests never opens one database session each."""

    def __init__(self):
        self._lock = threading.Lock()
        self._reload_lock = threading.Lock()
        self._cached: Optional[Policy] = None
        self._user_limits: Dict[str, Dict[str, Optional[int]]] = {}
        self._cached_at = 0.0

    @staticmethod
    def _load() -> tuple:
        """(overrides, {user_id: limits}) from the database, in one session."""
        from backend.app.database import SessionLocal
        from backend.app.models.llm_resources import LlmResourceSettings, LlmUserLimit
        db = SessionLocal()
        try:
            row = db.get(LlmResourceSettings, 1)
            overrides = _json(row.settings, {}) if row is not None else {}
            users = {r.user_id: {"daily_tokens": r.daily_tokens, "monthly_tokens": r.monthly_tokens,
                                 "max_concurrent": r.max_concurrent, "priority": r.priority}
                     for r in db.query(LlmUserLimit).all()}
            return overrides, users
        finally:
            db.close()

    def _refresh(self) -> None:
        policy = env_policy()
        users: Dict[str, Dict[str, Optional[int]]] = {}
        try:
            raw, users = self._load()
            overrides = validate_overrides(raw)
        except Exception as exc:  # table missing (not migrated yet), database down, bad stored value
            logger.debug("LLM resource overrides unavailable (%s)", type(exc).__name__)
            overrides = {}
            with self._lock:
                users = dict(self._user_limits)  # keep the last known per-user limits
        sources: Dict[str, Dict[str, str]] = {}
        for prefix, table in (("", policy.provider_limits), ("key:", policy.key_limits)):
            for scope, row in table.items():
                sources.setdefault(prefix + scope, {}).update({f: "environment" for f in row})
        for name, value in overrides.items():
            if name == "routing_weights":
                policy.routing_weights = {**policy.routing_weights, **value}
            elif name in ("provider_limits", "key_limits"):
                # Field by field: an administrator's value replaces the environment's for that field only.
                table, prefix = (policy.provider_limits, "") if name == "provider_limits" else (policy.key_limits, "key:")
                for scope, row in value.items():
                    table[scope] = {**table.get(scope, {}), **row}
                    sources.setdefault(prefix + scope, {}).update({f: "admin" for f in row})
            else:
                setattr(policy, name, value)
        policy.limit_sources = sources
        policy.overridden = sorted(overrides)
        with self._lock:
            self._cached, self._user_limits, self._cached_at = policy, users, time.monotonic()

    def _current(self) -> Policy:
        with self._lock:
            cached, fresh = self._cached, self._cached is not None and time.monotonic() - self._cached_at < CACHE_SECONDS
        if fresh:
            return cached  # type: ignore[return-value]
        if cached is None:
            with self._reload_lock:  # first use: everyone waits for the one load
                with self._lock:
                    if self._cached is None:
                        pass
                    else:
                        return self._cached
                self._refresh()
        elif self._reload_lock.acquire(blocking=False):  # stale: one thread reloads, the others use the old values
            try:
                self._refresh()
            finally:
                self._reload_lock.release()
        with self._lock:
            return self._cached  # type: ignore[return-value]

    def policy(self) -> Policy:
        return self._current()

    def user_limits(self, user_id: Optional[str]) -> Dict[str, Optional[int]]:
        """The user's own row of llm_user_limits ({} when none), from the same cache as the policy."""
        if not user_id:
            return {}
        self._current()
        with self._lock:
            return dict(self._user_limits.get(user_id) or {})

    def invalidate(self) -> None:
        with self._lock:
            self._cached = None
            self._cached_at = 0.0


registry = ProviderRegistry()
