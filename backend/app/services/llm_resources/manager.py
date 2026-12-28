"""LLMResourceManager: shared capacity, fair allocation and usage accounting for every LLM call.

It is not a second router. LLMService still walks providers, keys and models in order (with the ordering of
llm_routing); this manager answers two questions on that walk and records the outcome:

1. begin_request (answer endpoints, via capacity.answer_capacity): may this user start an answer now?
   Checks the user's concurrent answers, everyone's concurrent answers and the user's daily/monthly token
   budget, and reserves one slot plus an estimated token amount (at most the room left) in ONE atomic step
   (Redis Lua), so two workers can never hand out the same remaining budget. A user whose budget is used up,
   counting what running answers have reserved, is refused. Released when the answer ends (idempotent), or by
   expiry if the worker died.
2. acquire_call (ModelCooldowns.admit, right before each provider call): may this key/model be called now?
   Checks the provider's concurrency, the user's fair share of it, and the quota group's requests/tokens per
   minute and tokens per day, and reserves them atomically. A refusal makes the caller skip to the next
   model/key/provider exactly like a cooldown does. The lease is released by the call's reported outcome
   (llm_monitor), with the reserved estimate replaced by the provider-reported usage.

Quota groups: keys of one provider share one group ("groq") unless LLM_KEY_QUOTA_GROUPS says otherwise, so the
manager never assumes that several keys of one account have independent quotas. Every limit is either
configured by an administrator (exact, enforced here) or unknown; remaining provider quota is never claimed
unless it was configured.

Failure handling never breaks an answer: any error inside the manager is logged and the call proceeds as if
no limit were configured (fail open), except the explicit user limits, which are only refused on a real
"over the limit" answer from the store.
"""

import contextlib
import contextvars
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from collections import deque
from typing import Any, Deque, Dict, Iterator, List, Optional, Set, Tuple

from backend.app.config import settings
from backend.app.services import llm_state
from backend.app.services.llm_resources.accounting import accounting
from backend.app.services.llm_resources.policy import PROVIDERS, registry

logger = logging.getLogger(__name__)

# Failures after which the same provider is not tried again within one request (the outage is the provider's,
# another model of it would fail the same way). Rate limits and auth errors are per model / per key and keep
# their own cooldown rules.
TRANSIENT_PROVIDER_CATEGORIES = {"timeout", "provider_error"}
USER_REFUSALS = {
    "user_concurrency": (429, "You already have answers in progress. Wait for one to finish, then try again."),
    "global_concurrency": (503, "The assistant is handling many requests right now. Please try again in a few seconds."),
    "user_daily_tokens": (429, "You have reached today's AI usage limit. It resets at 00:00 UTC."),
    "user_monthly_tokens": (429, "You have reached this month's AI usage limit. It resets on the 1st (UTC)."),
}
SHARED_STATE_REFUSAL = (503, "The assistant cannot check usage limits right now. Please try again in a moment.")


def require_shared_state() -> bool:
    """True when the limits must hold across all workers: Redis only, never a per-process fallback."""
    value = str(getattr(settings, "LLM_RESOURCE_REQUIRE_REDIS", "auto") or "auto").strip().lower()
    if value in ("true", "1", "yes"):
        return True
    if value in ("false", "0", "no"):
        return False
    return str(getattr(settings, "ENVIRONMENT", "")).lower() == "production"


class ResourceLimitExceeded(Exception):
    def __init__(self, reason: str, status: int, detail: str, retry_after: int):
        super().__init__(detail)
        self.reason, self.status, self.detail, self.retry_after = reason, status, detail, retry_after


@dataclass
class Lease:
    member: str
    provider: str
    slot: str
    model: str
    group: str
    tokens: int
    minute_tokens_key: str
    day_tokens_key: str
    thread: int
    started: float
    key_live_key: Optional[str] = None
    key_minute_tokens_key: Optional[str] = None
    key_day_tokens_key: Optional[str] = None


@dataclass
class RequestScope:
    request_id: str
    user_id: Optional[str]
    priority: int = 1
    member: Optional[str] = None  # the user-level reservation ("<id>|<user>|<tokens>")
    leases: Dict[int, List[Lease]] = field(default_factory=dict)
    failed_providers: Set[str] = field(default_factory=set)
    refusals: Dict[str, str] = field(default_factory=dict)  # "provider" -> last capacity refusal reason
    refused_slots: Set[str] = field(default_factory=set)  # keys refused by their own limits in this request
    ended: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)


_scope: contextvars.ContextVar[Optional[RequestScope]] = contextvars.ContextVar("llm_resource_scope", default=None)


def _optimization_id() -> Optional[str]:
    """The token optimizer request the current call belongs to (token_optimizer.analytics), or None."""
    try:
        from backend.app.services.token_optimizer.analytics import current_id
        return current_id()
    except Exception:
        return None
_loose_leases: Dict[int, List[Lease]] = {}  # calls outside an answer request (background jobs), per thread
_loose_lock = threading.Lock()
# Reseeding a user's day/month counters reads the usage history. Many users arriving at once after a Redis restart
# (or at midnight) must not take the whole database pool from the requests themselves.
_SEED_SLOTS = threading.BoundedSemaphore(4)
# Releases that failed (Redis down or timed out): retried by the queue's recovery loop once Redis answers again.
# Only the set removal is retried (idempotent); a token adjustment is never re-applied, because a timed-out script
# may have run. Entries are (keys, member, give_up_at); a member past its own expiry needs no release.
_failed_releases: "Deque[Tuple[List[str], str, float]]" = deque(maxlen=50000)


def _utc() -> datetime:
    return datetime.now(timezone.utc)


def _day(now: Optional[datetime] = None) -> str:
    return (now or _utc()).strftime("%Y%m%d")


def _month(now: Optional[datetime] = None) -> str:
    return (now or _utc()).strftime("%Y%m")


def _minute(now_ts: Optional[float] = None) -> int:
    return int((now_ts if now_ts is not None else time.time()) // 60)


def seconds_to_midnight() -> int:
    now = _utc()
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((tomorrow - now).total_seconds()))


def seconds_to_month_end() -> int:
    now = _utc()
    first = (now.replace(day=28) + timedelta(days=4)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((first - now).total_seconds()))


def key_label(slot_name: str) -> str:
    """'groq#2' -> 'groq key 3' (the ordinal people see: key 1 is the provider's normal key). Never the key."""
    provider, _, number = str(slot_name).partition("#")
    try:
        return f"{provider} key {int(number) + 1}" if number else f"{provider} key 1"
    except ValueError:
        return f"{provider} key ?"


class LLMResourceManager:
    def __init__(self, store=None):
        self._store_override = store

    @property
    def store(self):
        if self._store_override is not None:
            return self._store_override
        # Production: Redis or a refusal (SharedStateUnavailable), never limits kept in one process.
        return llm_state.store.strict if require_shared_state() else llm_state.store

    @staticmethod
    def enabled() -> bool:
        return bool(getattr(settings, "LLM_RESOURCE_MANAGER_ENABLED", True))

    @staticmethod
    def lease_seconds() -> float:
        return max(60.0, float(getattr(settings, "LLM_REQUEST_DEADLINE_SECONDS", 120) or 120) + 60.0)

    # ------------------------------------------------------------------------------------------ keys
    @staticmethod
    def user_live_key(user_id: str) -> str:
        return f"r:u:{user_id}:live"

    @staticmethod
    def user_day_key(user_id: str, day: Optional[str] = None) -> str:
        return f"r:u:{user_id}:d:{day or _day()}"

    @staticmethod
    def user_month_key(user_id: str, month: Optional[str] = None) -> str:
        return f"r:u:{user_id}:m:{month or _month()}"

    GLOBAL_LIVE = "r:g:live"

    @staticmethod
    def provider_live_key(provider: str) -> str:
        return f"r:p:{provider}:live"

    @staticmethod
    def group_keys(group: str, minute: int, day: str) -> List[str]:
        return [f"r:q:{group}:r:{minute}", f"r:q:{group}:t:{minute}", f"r:q:{group}:d:{day}"]

    @staticmethod
    def slot_live_key(slot_name: str) -> str:
        return f"r:s:{slot_name}:live"

    @staticmethod
    def slot_keys(slot_name: str, minute: int, day: str) -> List[str]:
        """One API key's own counters (requests and tokens this minute, tokens today), named by slot."""
        return [f"r:s:{slot_name}:r:{minute}", f"r:s:{slot_name}:t:{minute}", f"r:s:{slot_name}:d:{day}"]

    STATS = "r:stats"

    # ------------------------------------------------------------------------------------------ scope
    @staticmethod
    def current_scope() -> Optional[RequestScope]:
        return _scope.get()

    def _limits_for(self, user: Any) -> Dict[str, int]:
        policy = registry.policy()
        own = registry.user_limits(getattr(user, "id", None))
        is_admin = bool(getattr(user, "is_admin", False))

        def pick(name: str, default: int) -> int:
            value = own.get(name)
            return max(0, int(value)) if value is not None else default

        # Administrators are not token-limited unless an administrator set a limit on their own account.
        return {
            "daily": pick("daily_tokens", 0 if is_admin else policy.user_daily_tokens),
            "monthly": pick("monthly_tokens", 0 if is_admin else policy.user_monthly_tokens),
            "concurrent": pick("max_concurrent", policy.user_max_concurrent),
            "priority": int(own.get("priority") if own.get("priority") is not None else (2 if is_admin else 1)),
            "global": policy.global_max_concurrent,
            "estimate": policy.request_token_estimate,
        }

    def _seed_user_counters(self, user_id: str) -> None:
        """Live day/month counters are recreated from the usage history when missing (Redis restarted, or a
        worker without Redis started): limits stay correct across restarts."""
        day_key, month_key = self.user_day_key(user_id), self.user_month_key(user_id)
        if self.store.get(day_key) is not None and self.store.get(month_key) is not None:
            return
        with _SEED_SLOTS:
            if self.store.get(day_key) is not None and self.store.get(month_key) is not None:
                return  # seeded by another request while this one waited
            totals = accounting.user_totals(user_id)  # history + this process's unsaved rows (no flush under load)
        self.store.set(day_key, str(totals["day"]), ttl=2 * 86400, nx=True)
        self.store.set(month_key, str(totals["month"]), ttl=32 * 86400, nx=True)

    @staticmethod
    def activate(scope: Optional[RequestScope]):
        """Make `scope` the current request scope; returns the token for `deactivate`."""
        return _scope.set(scope)

    @staticmethod
    def deactivate(token) -> None:
        try:
            _scope.reset(token)
        except (ValueError, RuntimeError):  # reset from another context: nothing to undo here
            pass

    @contextlib.contextmanager
    def scoped(self, user: Any, purpose: str = "answer") -> Iterator[RequestScope]:
        """begin_request + activate for the duration of a block, then end_request (tests, background work)."""
        scope = self.begin_request(user, purpose)
        token = self.activate(scope)
        try:
            yield scope
        finally:
            self.deactivate(token)
            self.end_request(scope)

    def begin_request(self, user: Any, purpose: str = "answer") -> RequestScope:
        """Admit one answer for `user`. Raises ResourceLimitExceeded. The caller activates the returned scope
        (activate/deactivate) and ends it with end_request when the answer is over."""
        user_id = getattr(user, "id", None)
        scope = RequestScope(request_id=uuid.uuid4().hex, user_id=user_id)
        if not self.enabled() or not user_id:
            return scope
        try:
            limits = self._limits_for(user)
            scope.priority = limits["priority"]
            if limits["daily"] or limits["monthly"]:
                self._seed_user_counters(user_id)
            prefix = f"{scope.request_id}|{user_id}"
            now = time.time()
            reason, value = self.store.script("user_admit", [
                self.user_live_key(user_id), self.GLOBAL_LIVE, self.user_day_key(user_id), self.user_month_key(user_id),
            ], [prefix, now, now + self.lease_seconds(), limits["concurrent"], limits["global"],
                limits["daily"], limits["monthly"], limits["estimate"]])
        except llm_state.SharedStateUnavailable:
            # The admission script may have run before the reply timed out: release whatever it stored for this
            # request id once the store answers again (the member's token part is unknown here: "|*").
            _failed_releases.append(([self.user_live_key(user_id), self.GLOBAL_LIVE],
                                     f"{scope.request_id}|{user_id}|*", time.time() + self.lease_seconds()))
            raise ResourceLimitExceeded("shared_state_unavailable", *SHARED_STATE_REFUSAL, 5) from None
        except Exception as exc:
            if require_shared_state():
                logger.error("LLM resource admission failed (%s); refusing the answer", type(exc).__name__)
                raise ResourceLimitExceeded("shared_state_unavailable", *SHARED_STATE_REFUSAL, 5) from None
            logger.warning("LLM resource admission unavailable (%s); answering without shared limits", type(exc).__name__)
            return scope
        if reason != "ok":
            self._count(f"refused:{reason}")
            accounting.record_event("user_limit", reason, user_id=user_id, request_id=scope.request_id,
                                    detail={"value": int(value or 0)})
            status, detail = USER_REFUSALS.get(reason, (429, "Please try again shortly."))
            retry = {"user_daily_tokens": seconds_to_midnight(), "user_monthly_tokens": seconds_to_month_end()}.get(reason, 5)
            raise ResourceLimitExceeded(reason, status, detail, retry)
        scope.member = f"{prefix}|{int(value)}"  # what the script stored (it may reserve less than estimated)
        return scope

    def end_request(self, scope: Optional[RequestScope]) -> None:
        """Release the user-level reservation and any call lease still open. Idempotent, never raises."""
        if scope is None:
            return
        with scope.lock:
            if scope.ended:
                return
            scope.ended = True
            leftovers = [lease for leases in scope.leases.values() for lease in leases]
            scope.leases.clear()
        for lease in leftovers:
            self._release(lease, delta=-lease.tokens)
        if scope.member and scope.user_id:
            try:
                self.store.script("release_member", [self.user_live_key(scope.user_id), self.GLOBAL_LIVE], [scope.member])
            except Exception as exc:
                logger.warning("LLM resource release failed (%s); retried when the store answers again",
                               type(exc).__name__)
                _failed_releases.append(([self.user_live_key(scope.user_id), self.GLOBAL_LIVE], scope.member,
                                         time.time() + self.lease_seconds()))

    # ------------------------------------------------------------------------------------------ calls
    def _thread_leases(self, scope: Optional[RequestScope]) -> List[Lease]:
        ident = threading.get_ident()
        if scope is not None:
            return scope.leases.setdefault(ident, [])
        with _loose_lock:
            return _loose_leases.setdefault(ident, [])

    def acquire_call(self, slot_name: str, model: str, tokens: int) -> bool:
        """Reserve capacity for one provider call (see module doc). False = skip this key/model now."""
        if not self.enabled():
            return True
        provider = str(slot_name).split("#", 1)[0]
        if provider not in PROVIDERS:
            return True
        scope = _scope.get()
        if scope is not None and provider in scope.failed_providers:
            return False
        try:
            policy = registry.policy()
            if not policy.enabled(provider):
                self._refused(scope, provider, "provider_disabled")
                return False
            leases = self._thread_leases(scope)
            # Calls of one thread are sequential: a lease still open here belongs to a call that ended without
            # reporting (empty reply, a skipped continuation). Release it before taking the next one.
            for stale in list(leases):
                leases.remove(stale)
                self._release(stale, delta=-stale.tokens)
            tokens = max(1, int(tokens or 1))
            group = policy.quota_group(slot_name)
            now = time.time()
            minute, day = _minute(now), _day()
            requests_key, minute_tokens_key, day_tokens_key = self.group_keys(group, minute, day)
            key_requests_key, key_minute_key, key_day_key = self.slot_keys(slot_name, minute, day)
            key_live_key = self.slot_live_key(slot_name)
            owner = (scope.user_id if scope is not None and scope.user_id else "-")
            member = f"{uuid.uuid4().hex}|{owner}|{tokens}"
            # Provider limits (shared by the quota group's keys), then the key's own limits; the key's counters
            # are kept even without key limits so the dashboard can show each key's use.
            reason, _value = self.store.script("call_acquire", [
                self.provider_live_key(provider), requests_key, minute_tokens_key, day_tokens_key,
                key_live_key, key_requests_key, key_minute_key, key_day_key,
            ], [member, owner, now, now + self.lease_seconds(), policy.limit(provider, "max_concurrent"),
                policy.owner_max(provider, scope.priority if scope is not None else 1) if owner != "-" else 0,
                policy.limit(provider, "rpm"), policy.limit(provider, "tpm"), policy.limit(provider, "daily_tokens"),
                tokens, policy.key_limit(slot_name, "max_concurrent"), policy.key_limit(slot_name, "rpm"),
                policy.key_limit(slot_name, "tpm"), policy.key_limit(slot_name, "daily_tokens")])
        except Exception as exc:
            if require_shared_state():
                # No shared view of the provider's limits: do not call it from this process alone.
                self._refused(scope, provider, "shared_state_unavailable")
                return False
            logger.warning("LLM capacity check unavailable (%s); calling without shared limits", type(exc).__name__)
            return True
        if reason != "ok":
            self._refused(scope, provider, reason)
            if str(reason).startswith("key_") and scope is not None:
                scope.refused_slots.add(slot_name)  # the router may try the provider's next key
            return False
        leases.append(Lease(member=member, provider=provider, slot=slot_name, model=model, group=group, tokens=tokens,
                            minute_tokens_key=minute_tokens_key, day_tokens_key=day_tokens_key,
                            thread=threading.get_ident(), started=time.monotonic(), key_live_key=key_live_key,
                            key_minute_tokens_key=key_minute_key, key_day_tokens_key=key_day_key))
        return True

    @staticmethod
    def slot_refused(slot_name: str) -> bool:
        """This request was refused for the key's own limits (not the provider's): another key may still work."""
        scope = _scope.get()
        return scope is not None and slot_name in scope.refused_slots

    def _refused(self, scope: Optional[RequestScope], provider: str, reason: str) -> None:
        self._count(f"refused:{reason}")
        if scope is not None:
            scope.refusals[provider] = reason

    def _release(self, lease: Lease, delta: int) -> None:
        keys = [self.provider_live_key(lease.provider), lease.minute_tokens_key, lease.day_tokens_key]
        if lease.key_live_key and lease.key_minute_tokens_key and lease.key_day_tokens_key:
            keys += [lease.key_live_key, lease.key_minute_tokens_key, lease.key_day_tokens_key]
        try:
            self.store.script("call_release", keys, [lease.member, int(delta)])
        except Exception as exc:
            logger.warning("LLM lease release failed (%s); retried when the store answers again", type(exc).__name__)
            live_sets = [self.provider_live_key(lease.provider)] + ([lease.key_live_key] if lease.key_live_key else [])
            _failed_releases.append((live_sets, lease.member, time.time() + self.lease_seconds()))

    def retry_failed_releases(self) -> int:
        """Release what could not be released during a store outage. Returns how many were retried; stops at the
        first failure (still down) and keeps the rest. Never raises."""
        done = 0
        now = time.time()
        while _failed_releases:
            keys, member, give_up_at = _failed_releases[0]
            if now < give_up_at:
                try:
                    if member.endswith("|*"):  # every member stored under this request id
                        prefix = member[:-1]
                        for key in keys:
                            for stored in self.store.script("live_members", [key], [now]):
                                if str(stored).startswith(prefix):
                                    self.store.script("release_member", [key], [stored])
                    else:
                        self.store.script("release_member", keys, [member])
                except Exception:
                    return done
                done += 1
            _failed_releases.popleft()
        return done

    def _take_lease(self, provider: str, model: Optional[str], slot_name: Optional[str]) -> Optional[Lease]:
        scope = _scope.get()
        leases = self._thread_leases(scope)
        for lease in reversed(leases):
            if lease.provider == provider and (slot_name is None or lease.slot == slot_name):
                leases.remove(lease)
                return lease
        return None

    def finish_call(self, provider: str, model: Optional[str], *, ok: bool, slot_name: Optional[str] = None,
                    input_tokens: int = 0, output_tokens: int = 0, tokens_estimated: bool = False,
                    latency_ms: Optional[float] = None, category: Optional[str] = None,
                    provider_wide: bool = False, cached_tokens: Optional[int] = None) -> None:
        """A provider call ended (from llm_monitor). Releases its lease with the actual usage, adds the user's
        tokens, records the call for the history and the key's status. Never raises."""
        if not self.enabled() or provider not in PROVIDERS:
            return
        try:
            scope = _scope.get()
            lease = self._take_lease(provider, model, slot_name)
            ambiguous = (not ok) and category == "timeout"
            actual = int(input_tokens or 0) + int(output_tokens or 0) if ok else 0
            if lease is not None:
                # Success: replace the estimate by the real usage. Ambiguous timeout: keep the reservation in the
                # provider's window (the provider may have processed it). Clear failure: refund it.
                delta = (actual - lease.tokens) if ok else (0 if ambiguous else -lease.tokens)
                self._release(lease, delta)
            slot = slot_name or (lease.slot if lease is not None else provider)
            group = lease.group if lease is not None else registry.policy().quota_group(slot)
            user_id = scope.user_id if scope is not None else None
            if not ok and scope is not None and provider_wide and category in TRANSIENT_PROVIDER_CATEGORIES:
                scope.failed_providers.add(provider)
            try:  # live counters (Redis); the history row below is written even when they cannot be updated
                if ok and user_id and actual:
                    self.store.incrby(self.user_day_key(user_id), actual, ttl=2 * 86400)
                    self.store.incrby(self.user_month_key(user_id), actual, ttl=32 * 86400)
                now = time.time()
                status_fields = ({"last_success_at": now} if ok else
                                 {"last_failure_at": now, "last_failure_category": category or "provider_error"})
                self.store.hset(f"r:k:{slot}", status_fields)
                self.store.hincrby(f"r:k:{slot}", "successes" if ok else "failures", 1)
            except Exception as exc:
                # A missed live increment is corrected when the counter is reseeded from the history (it expires
                # or Redis restarts); the user is not charged twice.
                logger.warning("LLM live usage counters not updated for %s (%s)", provider, type(exc).__name__)
            accounting.record_call(
                event_id=(lease.member.split("|", 1)[0] if lease is not None else uuid.uuid4().hex),
                user_id=user_id, request_id=scope.request_id if scope is not None else None, provider=provider,
                model=model or (lease.model if lease is not None else "unknown"), key_label=key_label(slot),
                quota_group=group, purpose=None,
                status="success" if ok else ("ambiguous_timeout" if ambiguous else "failure"),
                failure_category=None if ok else (category or "provider_error"),
                input_tokens=int(input_tokens or 0) if ok else (lease.tokens if (ambiguous and lease) else 0),
                output_tokens=int(output_tokens or 0) if ok else 0,
                tokens_estimated=bool(tokens_estimated) if ok else ambiguous, latency_ms=latency_ms,
                optimization_id=_optimization_id(), cached_tokens=cached_tokens if ok else None)
        except Exception as exc:
            logger.warning("LLM usage accounting failed for %s (%s)", provider, type(exc).__name__)

    def fallback_answer(self, provider: str, model: Optional[str]) -> None:
        scope = _scope.get()
        accounting.record_event("fallback_answer", provider, user_id=scope.user_id if scope else None,
                                request_id=scope.request_id if scope else None, detail={"model": model})

    # ------------------------------------------------------------------------------------------ availability
    def refusal_retry_at(self, reason: str) -> Optional[float]:
        """When capacity refused for `reason` can be expected again (None = not today)."""
        now = time.time()
        if reason in ("provider_concurrency", "fair_share", "key_concurrency"):
            return now + 1.0
        if reason in ("requests_per_minute", "tokens_per_minute", "key_requests_per_minute", "key_tokens_per_minute"):
            return (_minute(now) + 1) * 60.0 + 0.2
        return None  # daily_tokens, key_daily_tokens, provider_disabled

    def record_exhaustion(self, reason: str, detail: Optional[Dict[str, Any]] = None) -> None:
        scope = _scope.get()
        self._count(f"exhausted:{reason}")
        try:
            self.store.hset(self.STATS, {"last_exhausted_at": time.time(), "last_exhausted_reason": reason})
        except Exception:
            pass
        accounting.record_event("exhausted", reason, user_id=scope.user_id if scope else None,
                                request_id=scope.request_id if scope else None, detail=detail)
        logger.warning("[LLM RESOURCES] No provider capacity for this request (reason=%s)", reason)

    def _count(self, name: str) -> None:
        try:
            self.store.hincrby(self.STATS, name, 1)
        except Exception:
            pass

    # ------------------------------------------------------------------------------------------ admin view
    def _read(self, operation: str, key: str, default: Any) -> Any:
        """Admin reads never raise: with Redis down (required mode) they show nothing rather than failing."""
        try:
            return getattr(self.store, operation)(key)
        except Exception:
            return default

    def live_members(self, key: str) -> List[str]:
        try:
            return list(self.store.script("live_members", [key], [time.time()]))
        except Exception:
            return []

    def provider_inflight(self, provider: str) -> Dict[str, int]:
        members = self.live_members(self.provider_live_key(provider))
        owners = {m.split("|")[1] for m in members if m.count("|") >= 2}
        return {"in_flight": len(members), "users": len(owners - {"-"})}

    def group_usage(self, group: str) -> Dict[str, int]:
        requests_key, tokens_key, day_key = self.group_keys(group, _minute(), _day())

        def num(key: str) -> int:
            try:
                return int(float(self._read("get", key, None) or 0))
            except (TypeError, ValueError):
                return 0

        return {"requests_this_minute": num(requests_key), "tokens_this_minute": num(tokens_key),
                "tokens_today": num(day_key)}

    def _count_or_none(self, key: str) -> Optional[int]:
        """A counter's value (0 when absent), or None when the store cannot be read (unknown)."""
        try:
            value = self.store.get(key)
        except Exception:
            return None
        try:
            return int(float(value or 0))
        except (TypeError, ValueError):
            return 0

    def key_usage(self, slot_name: str) -> Dict[str, Optional[int]]:
        """One API key's live use: calls in flight, requests and tokens this minute, tokens today. None = unknown
        (the shared store could not be read)."""
        requests_key, tokens_key, day_key = self.slot_keys(slot_name, _minute(), _day())
        try:
            in_flight: Optional[int] = len(list(self.store.script("live_members", [self.slot_live_key(slot_name)],
                                                                 [time.time()])))
        except Exception:
            in_flight = None
        return {"in_flight": in_flight, "requests_this_minute": self._count_or_none(requests_key),
                "tokens_this_minute": self._count_or_none(tokens_key), "tokens_today": self._count_or_none(day_key)}

    def user_live(self, user_id: str) -> Dict[str, int]:
        members = self.live_members(self.user_live_key(user_id))

        def num(key: str) -> Optional[int]:
            value = self._read("get", key, None)
            try:
                return int(float(value)) if value is not None else None
            except (TypeError, ValueError):
                return None

        return {"in_flight": len(members), "day_tokens_live": num(self.user_day_key(user_id)),
                "month_tokens_live": num(self.user_month_key(user_id))}

    def key_status(self, slot_name: str) -> Dict[str, Any]:
        data = self._read("hgetall", f"r:k:{slot_name}", {})

        def num(name: str) -> Optional[float]:
            try:
                return float(data[name]) if name in data else None
            except ValueError:
                return None

        return {"last_success_at": num("last_success_at"), "last_failure_at": num("last_failure_at"),
                "last_failure_category": data.get("last_failure_category"),
                "successes": int(num("successes") or 0), "failures": int(num("failures") or 0)}

    def stats(self) -> Dict[str, Any]:
        data = self._read("hgetall", self.STATS, {})
        refused = {k.split(":", 1)[1]: int(float(v)) for k, v in data.items() if k.startswith("refused:")}
        exhausted = {k.split(":", 1)[1]: int(float(v)) for k, v in data.items() if k.startswith("exhausted:")}
        queue = {k.split(":", 1)[1]: int(float(v)) for k, v in data.items() if k.startswith("queue:")}
        return {"refusals": refused, "exhaustion": exhausted, "queue": queue,
                "global_in_flight": len(self.live_members(self.GLOBAL_LIVE)),
                "last_exhausted_at": float(data["last_exhausted_at"]) if "last_exhausted_at" in data else None,
                "last_exhausted_reason": data.get("last_exhausted_reason")}


resource_manager = LLMResourceManager()
