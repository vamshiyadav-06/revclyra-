"""Shared state for LLM provider monitoring: circuit breakers, call metrics, budgets and health results.

With REDIS_URL set (every production stack has it, for rate limits) all API workers share one view through
Redis, so a circuit opened by one worker is open for all and only one worker probes or health-checks a
provider at a time (SET NX leases). Without Redis, or while Redis is unreachable, the state is kept in this
process, the same fail-safe the rate limiter uses (security/ratelimit.py). No value stored here is secret:
keys hold provider and model names, counters and timestamps, never API keys or prompts.
"""

import logging
import threading
import time
from typing import Dict, List, Optional

from backend.app.config import settings

logger = logging.getLogger(__name__)

PREFIX = "revclyra:llm:"


class MemoryStore:
    """Process-local store with the subset of Redis semantics the monitors need (thread safe, TTL aware)."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._values: Dict[str, object] = {}
        self._expiry: Dict[str, float] = {}

    def _alive(self, key: str) -> bool:
        until = self._expiry.get(key)
        if until is not None and self._clock() >= until:
            self._values.pop(key, None)
            self._expiry.pop(key, None)
        return key in self._values

    def _hash(self, key: str) -> Dict[str, str]:
        if not self._alive(key) or not isinstance(self._values[key], dict):
            self._values[key] = {}
        return self._values[key]  # type: ignore[return-value]

    def hgetall(self, key: str) -> Dict[str, str]:
        with self._lock:
            return dict(self._values[key]) if self._alive(key) and isinstance(self._values[key], dict) else {}

    def hset(self, key: str, mapping: Dict[str, object]) -> None:
        with self._lock:
            self._hash(key).update({field: str(value) for field, value in mapping.items()})

    def hsetnx(self, key: str, field: str, value: object) -> bool:
        with self._lock:
            values = self._hash(key)
            if field in values:
                return False
            values[field] = str(value)
            return True

    def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        with self._lock:
            values = self._hash(key)
            values[field] = str(int(float(values.get(field, "0"))) + amount)
            return int(values[field])

    def hincrbyfloat(self, key: str, field: str, amount: float) -> float:
        with self._lock:
            values = self._hash(key)
            values[field] = repr(float(values.get(field, "0")) + amount)
            return float(values[field])

    def get(self, key: str) -> Optional[str]:
        with self._lock:
            value = self._values.get(key) if self._alive(key) else None
            return value if isinstance(value, str) else None

    def set(self, key: str, value: str, ttl: Optional[float] = None, nx: bool = False) -> bool:
        with self._lock:
            if nx and self._alive(key):
                return False
            self._values[key] = str(value)
            if ttl:
                self._expiry[key] = self._clock() + ttl
            else:
                self._expiry.pop(key, None)
            return True

    def expire(self, key: str, ttl: float) -> None:
        with self._lock:
            if self._alive(key):
                self._expiry[key] = self._clock() + ttl

    def delete(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._values.pop(key, None)
                self._expiry.pop(key, None)

    def sadd(self, key: str, *members: str) -> None:
        with self._lock:
            if not self._alive(key) or not isinstance(self._values[key], set):
                self._values[key] = set()
            self._values[key].update(members)  # type: ignore[union-attr]

    def srem(self, key: str, *members: str) -> None:
        with self._lock:
            value = self._values.get(key) if self._alive(key) else None
            if isinstance(value, set):
                value.difference_update(members)

    def smembers(self, key: str) -> List[str]:
        with self._lock:
            value = self._values.get(key) if self._alive(key) else None
            return sorted(value) if isinstance(value, set) else []

    def incrby(self, key: str, amount: int = 1, ttl: Optional[float] = None) -> int:
        with self._lock:
            value = self._values.get(key) if self._alive(key) else None
            try:
                current = int(float(value)) if isinstance(value, str) else 0
            except ValueError:
                current = 0
            self._values[key] = str(current + int(amount))
            if ttl:
                self._expiry[key] = self._clock() + ttl
            return current + int(amount)

    def script(self, name: str, keys: List[str], args: List[object]) -> list:
        """Run one of the resource manager's atomic operations (llm_resources/atomic.py) under the lock.
        Scores and expiries in those operations are Unix seconds passed by the caller, not this clock."""
        from backend.app.services.llm_resources import atomic
        with self._lock:
            return atomic.PY[name](self, keys, args)

    def clear(self) -> None:
        with self._lock:
            self._values.clear()
            self._expiry.clear()


class RedisStore:
    """The same interface on a redis-py client (decode_responses=True). Keys are prefixed."""

    def __init__(self, client):
        self._r = client
        self._scripts: Dict[str, object] = {}

    def hgetall(self, key: str) -> Dict[str, str]:
        return dict(self._r.hgetall(PREFIX + key) or {})

    def hset(self, key: str, mapping: Dict[str, object]) -> None:
        self._r.hset(PREFIX + key, mapping={field: str(value) for field, value in mapping.items()})

    def hsetnx(self, key: str, field: str, value: object) -> bool:
        return bool(self._r.hsetnx(PREFIX + key, field, str(value)))

    def hincrby(self, key: str, field: str, amount: int = 1) -> int:
        return int(self._r.hincrby(PREFIX + key, field, amount))

    def hincrbyfloat(self, key: str, field: str, amount: float) -> float:
        return float(self._r.hincrbyfloat(PREFIX + key, field, amount))

    def get(self, key: str) -> Optional[str]:
        return self._r.get(PREFIX + key)

    def set(self, key: str, value: str, ttl: Optional[float] = None, nx: bool = False) -> bool:
        px = int(ttl * 1000) if ttl else None
        return bool(self._r.set(PREFIX + key, str(value), px=px, nx=nx))

    def expire(self, key: str, ttl: float) -> None:
        self._r.pexpire(PREFIX + key, int(ttl * 1000))

    def delete(self, *keys: str) -> None:
        if keys:
            self._r.delete(*(PREFIX + key for key in keys))

    def sadd(self, key: str, *members: str) -> None:
        if members:
            self._r.sadd(PREFIX + key, *members)

    def srem(self, key: str, *members: str) -> None:
        if members:
            self._r.srem(PREFIX + key, *members)

    def smembers(self, key: str) -> List[str]:
        return sorted(self._r.smembers(PREFIX + key) or [])

    def incrby(self, key: str, amount: int = 1, ttl: Optional[float] = None) -> int:
        value = int(self._r.incrby(PREFIX + key, int(amount)))
        if ttl:
            self._r.pexpire(PREFIX + key, int(ttl * 1000))
        return value

    def script(self, name: str, keys: List[str], args: List[object]) -> list:
        """Run a resource-manager operation as one atomic Lua script (EVALSHA, loaded on first use)."""
        from backend.app.services.llm_resources import atomic
        runner = self._scripts.get(name)
        if runner is None:
            runner = self._scripts[name] = self._r.register_script(atomic.LUA[name])
        return list(runner(keys=[PREFIX + key for key in keys], args=[str(a) for a in args]))

    def reset_connections(self) -> None:
        """Drop every pooled connection after an error: connections that went stale during an outage would each
        cost a full socket timeout before being replaced; new ones are opened on demand (fast connect timeout)."""
        try:
            self._r.connection_pool.disconnect()
        except Exception:
            pass

    def clear(self) -> None:  # tests only; never used against a shared deployment database
        raise RuntimeError("RedisStore.clear is not supported")


class SharedStore:
    """Redis when configured and reachable, otherwise the process-local store. A Redis error switches to the
    local store for RETRY_SECONDS (so a call never waits for a dead Redis twice in a row) and is logged at most
    once a minute. `shared` says which one the last operation used (shown to administrators)."""

    RETRY_SECONDS = 10.0
    LOG_EVERY_SECONDS = 60.0

    def __init__(self, redis_store: Optional[RedisStore] = None, local: Optional[MemoryStore] = None):
        self._redis = redis_store
        self.local = local or MemoryStore()
        self._retry_at = 0.0
        self._logged_at = 0.0
        self.shared = redis_store is not None
        # Times this process switched to its local state after a Redis error. While local, the LLM resource
        # limits (llm_resources) hold per process only; the admin page shows this count.
        self.fallbacks = 0
        self.last_fallback_at: Optional[float] = None
        # Redis-only view for state that must be shared (the LLM resource limits in production).
        self.strict = StrictStore(self)

    def _call(self, operation: str, *args, **kwargs):
        if self._redis is not None and time.monotonic() >= self._retry_at:
            try:
                result = getattr(self._redis, operation)(*args, **kwargs)
                self.shared = True
                return result
            except Exception as exc:
                self._retry_at = time.monotonic() + self.RETRY_SECONDS
                reset = getattr(self._redis, "reset_connections", None)
                if reset is not None:
                    reset()
                self.fallbacks += 1
                self.last_fallback_at = time.time()
                now = time.monotonic()
                if now - self._logged_at >= self.LOG_EVERY_SECONDS:
                    self._logged_at = now
                    logger.warning("LLM monitoring state: Redis unavailable (%s); using per-process state",
                                   type(exc).__name__)
        self.shared = False
        return getattr(self.local, operation)(*args, **kwargs)

    def __getattr__(self, operation: str):
        if operation.startswith("_") or operation not in _OPERATIONS:
            raise AttributeError(operation)
        return lambda *args, **kwargs: self._call(operation, *args, **kwargs)


class SharedStateUnavailable(RuntimeError):
    """Redis is required for this state and is not configured or not answering. Carries no URL or secret."""


class StrictStore:
    """The Redis side of a SharedStore without the per-process fallback: an error raises SharedStateUnavailable,
    so the caller can refuse instead of enforcing a limit in one process only. After a failure, calls fail fast
    for RETRY_SECONDS (a dead Redis is not waited for on every request), then Redis is tried again: recovery
    needs no restart."""

    RETRY_SECONDS = 1.0

    def __init__(self, shared: "SharedStore"):
        self._shared = shared
        self._retry_at = 0.0
        self._logged_at = 0.0
        self.failures = 0
        self.last_failure_at: Optional[float] = None
        self.last_recovered_at: Optional[float] = None
        self.available = shared._redis is not None

    def _call(self, operation: str, *args, **kwargs):
        redis = self._shared._redis
        if redis is None:
            self.available = False
            raise SharedStateUnavailable("REDIS_URL is not configured")
        if time.monotonic() < self._retry_at:
            raise SharedStateUnavailable("Redis unavailable")
        try:
            result = getattr(redis, operation)(*args, **kwargs)
        except Exception as exc:
            self._retry_at = time.monotonic() + self.RETRY_SECONDS
            self.failures += 1
            self.last_failure_at = time.time()
            self.available = False
            reset = getattr(redis, "reset_connections", None)
            if reset is not None:
                reset()
            now = time.monotonic()
            if now - self._logged_at >= SharedStore.LOG_EVERY_SECONDS:
                self._logged_at = now
                logger.error("LLM resource limits: Redis unavailable (%s); refusing new answers until it is back "
                             "(no per-process fallback)", type(exc).__name__)
            raise SharedStateUnavailable(type(exc).__name__) from None
        if not self.available:
            self.available = True
            self.last_recovered_at = time.time()
            logger.warning("LLM resource limits: Redis reachable again; shared limits restored")
        self._shared.shared = True
        return result

    def ping(self) -> bool:
        try:
            self._call("get", "r:ping")
            return True
        except SharedStateUnavailable:
            return False

    def __getattr__(self, operation: str):
        if operation.startswith("_") or operation not in _OPERATIONS:
            raise AttributeError(operation)
        return lambda *args, **kwargs: self._call(operation, *args, **kwargs)


_OPERATIONS = {"hgetall", "hset", "hsetnx", "srem", "hincrby", "hincrbyfloat", "get", "set", "expire", "delete", "sadd", "smembers",
               "incrby", "script"}


def _build_store() -> SharedStore:
    if settings.REDIS_URL:
        try:
            import redis

            # Connect fails fast (0.5 s) when Redis is down; an operation may take up to 2 s under load before it
            # counts as a failure, because a failure switches the shared limits to per-process state for 10 s.
            client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True,
                                          socket_timeout=2.0, socket_connect_timeout=0.5)
            return SharedStore(RedisStore(client))
        except Exception as exc:
            logger.warning("LLM monitoring state: REDIS_URL not usable (%s); using per-process state", type(exc).__name__)
    return SharedStore()


store = _build_store()


def reset_local_state() -> None:
    """Clear the process-local state (tests, and the shared store's fallback copy)."""
    store.local.clear()

