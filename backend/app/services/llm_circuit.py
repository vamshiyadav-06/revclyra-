"""Per-provider circuit breaker for the LLM fallback chain (Groq -> Gemini -> OpenRouter).

CLOSED     normal traffic. Each provider-side failure of a model call (see failure_scope) adds one to the
           provider's consecutive-failure count; any successful call of that provider resets it.
OPEN       reached at LLM_CIRCUIT_FAILURE_THRESHOLD consecutive failures. LLMService skips the provider (the
           next eligible provider answers) until LLM_CIRCUIT_COOLDOWN_SECONDS have passed.
HALF_OPEN  after the cooldown, exactly one request may use the provider as a probe (an atomic SET NX lease, so
           concurrent requests and other workers do not probe at the same time). The probe's first call
           outcome closes the circuit (success) or reopens it for another cooldown (failure). A probe that
           makes no call (all models cooling down) lets the lease expire after LLM_CIRCUIT_PROBE_LEASE_SECONDS.

Model-level problems (an unknown or decommissioned model, a per-model rate limit) are handled by the existing
per-key/per-model cooldowns (llm_service.ModelCooldowns): a 404 never counts against the provider, and since
any success resets the count, one failing model cannot open a provider whose other models answer. Client
errors (a too-long prompt, a 400/413/422, a moderation refusal) and the request's own deadline never count.

Recovery needs no restart: an open circuit becomes probe-able by itself, and administrators can reset it.
"""

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Callable, Dict, Optional

from backend.app.config import settings
from backend.app.services import llm_state

logger = logging.getLogger(__name__)

PROVIDERS = ("groq", "gemini", "openrouter")
CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"

# Failure scopes (failure_scope):
PROVIDER_FAILURE = "provider"  # counts towards the provider circuit
MODEL_FAILURE = "model"        # this model only (its cooldown); never opens the provider
NOT_A_FAILURE = "ignore"       # client error or request deadline

_CLIENT_STATUSES = {400, 403, 409, 413, 414, 422}
_PROVIDER_STATUSES = {401, 402, 408, 425, 429, 500, 502, 503, 504} | set(range(520, 530))
_SDK_MODULES = ("groq", "openai", "google", "httpx", "httpcore", "grpc", "requests", "urllib3")
_PROVIDER_TERMS = ("timeout", "timed out", "connection", "connect", "unavailable", "rate limit", "ratelimit",
                   "resource exhausted", "resourceexhausted", "quota", "overloaded", "bad gateway",
                   "internal server error", "service unavailable")
_MODEL_TERMS = ("does not exist", "model not found", "notfound", "decommissioned", "not supported for")
_AUTH_TERMS = ("invalid api key", "invalid_api_key", "api key not valid", "api_key_invalid", "unauthorized",
               "authentication", "permission denied", "permissiondenied", "incorrect api key")


def _status(error: BaseException) -> Optional[int]:
    response = getattr(error, "response", None)
    for value in (getattr(error, "status_code", None), getattr(response, "status_code", None),
                  getattr(error, "code", None)):
        if isinstance(value, int) and 100 <= value <= 599:
            return value
    return None


def failure_scope(error: BaseException) -> str:
    """How a failed provider call counts: PROVIDER_FAILURE, MODEL_FAILURE or NOT_A_FAILURE."""
    name = type(error).__name__
    if name in ("RequestDeadlineExceeded", "LLMStreamInterrupted", "GeminiKeyBusy"):
        return NOT_A_FAILURE
    message = f"{name} {error}".lower()
    status = _status(error)
    if any(term in message for term in _AUTH_TERMS) and status in (None, 400, 401, 403):
        return PROVIDER_FAILURE  # rejected key (Gemini reports it as a 400)
    if status == 404 or any(term in message for term in _MODEL_TERMS):
        return MODEL_FAILURE
    if status in _CLIENT_STATUSES:
        return NOT_A_FAILURE
    if status in _PROVIDER_STATUSES:
        return PROVIDER_FAILURE
    if status is not None:
        return NOT_A_FAILURE
    module = type(error).__module__.split(".")[0]
    if isinstance(error, (ConnectionError, TimeoutError)) or module in _SDK_MODULES:
        return PROVIDER_FAILURE if any(term in message for term in _PROVIDER_TERMS) or module in _SDK_MODULES \
            else NOT_A_FAILURE
    return NOT_A_FAILURE  # our own bug (TypeError, ...) must not take a provider out of service


@dataclass(frozen=True)
class Permit:
    """Permission to send this request to a provider. probe=True: this request is the HALF_OPEN probe."""

    provider: str
    probe: bool = False


class CircuitBreaker:
    def __init__(self, store=None, clock: Callable[[], float] = time.time):
        self._store = store
        self._clock = clock

    @property
    def store(self):
        return self._store if self._store is not None else llm_state.store

    @staticmethod
    def _key(provider: str) -> str:
        return f"cb:{provider}"

    @staticmethod
    def _probe_key(provider: str) -> str:
        return f"cb:{provider}:probe"

    @staticmethod
    def enabled() -> bool:
        return bool(getattr(settings, "LLM_CIRCUIT_BREAKER_ENABLED", True))

    @staticmethod
    def _threshold() -> int:
        return max(1, int(getattr(settings, "LLM_CIRCUIT_FAILURE_THRESHOLD", 5)))

    @staticmethod
    def _cooldown() -> float:
        return max(1.0, float(getattr(settings, "LLM_CIRCUIT_COOLDOWN_SECONDS", 60.0)))

    @staticmethod
    def _lease() -> float:
        return max(1.0, float(getattr(settings, "LLM_CIRCUIT_PROBE_LEASE_SECONDS", 30.0)))

    def _read(self, provider: str) -> Dict[str, str]:
        return self.store.hgetall(self._key(provider))

    # ------------------------------------------------------------------ routing decision

    def allow(self, provider: str) -> Optional[Permit]:
        """A Permit when the provider may be used now, None while its circuit is open (or another request
        holds the probe). Never raises: a breaker problem must not stop answers."""
        if not self.enabled() or provider not in PROVIDERS:
            return Permit(provider)
        try:
            data = self._read(provider)
            state = data.get("state", CLOSED)
            if state == CLOSED:
                return Permit(provider)
            if state == OPEN and self._clock() < float(data.get("opened_at", "0")) + self._cooldown():
                return None
            if state == OPEN:
                self.store.hset(self._key(provider), {"state": HALF_OPEN})
                logger.info("[CIRCUIT] %s cooldown over: half-open, waiting for one probe request", provider)
            if self.store.set(self._probe_key(provider), uuid.uuid4().hex, ttl=self._lease(), nx=True):
                self.store.hincrby(self._key(provider), "probes", 1)
                logger.info("[CIRCUIT] %s: this request is the half-open probe", provider)
                return Permit(provider, probe=True)
            return None
        except Exception as exc:
            logger.warning("[CIRCUIT] state for %s unreadable (%s); allowing the request", provider, type(exc).__name__)
            return Permit(provider)

    def is_open(self, provider: str) -> bool:
        """True while the stored state is OPEN: no further model call of this provider, even inside a request
        that already started using it (the circuit opened mid-request, or its probe just failed). HALF_OPEN is
        not open: the probe request's calls go through."""
        if not self.enabled() or provider not in PROVIDERS:
            return False
        try:
            return self._read(provider).get("state", CLOSED) == OPEN
        except Exception:
            return False

    # ------------------------------------------------------------------ outcomes of model calls

    def record_success(self, provider: str) -> None:
        if provider not in PROVIDERS:
            return
        try:
            data = self._read(provider)
            if data.get("state", CLOSED) != CLOSED:
                logger.info("[CIRCUIT] %s recovered: circuit closed", provider)
            if data.get("state", CLOSED) != CLOSED or data.get("failures", "0") != "0":
                self.store.hset(self._key(provider), {"state": CLOSED, "failures": 0, "closed_at": self._clock()})
                self.store.delete(self._probe_key(provider))
        except Exception as exc:
            logger.warning("[CIRCUIT] success for %s not recorded (%s)", provider, type(exc).__name__)

    def record_failure(self, provider: str, category: str = "provider_error") -> None:
        """One provider-side failure (callers pass only PROVIDER_FAILURE scopes)."""
        if provider not in PROVIDERS or not self.enabled():
            return
        try:
            key = self._key(provider)
            failures = self.store.hincrby(key, "failures", 1)
            state = self._read(provider).get("state", CLOSED)
            self.store.hset(key, {"last_failure_at": self._clock(), "last_failure_category": category})
            if state == HALF_OPEN or (state == CLOSED and failures >= self._threshold()):
                self.store.hset(key, {"state": OPEN, "opened_at": self._clock()})
                self.store.hincrby(key, "opened_count", 1)
                self.store.delete(self._probe_key(provider))
                logger.warning("[CIRCUIT] %s circuit OPEN after %d consecutive failures (%s); skipping it for %.0f s",
                               provider, failures, category, self._cooldown())
        except Exception as exc:
            logger.warning("[CIRCUIT] failure for %s not recorded (%s)", provider, type(exc).__name__)

    # ------------------------------------------------------------------ administration

    def snapshot(self, provider: str) -> Dict[str, object]:
        data = self._read(provider)
        state = data.get("state", CLOSED)
        opened_at = float(data["opened_at"]) if data.get("opened_at") else None
        retry_at = opened_at + self._cooldown() if state == OPEN and opened_at else None
        if state == OPEN and retry_at is not None and self._clock() >= retry_at:
            state = HALF_OPEN  # eligible for a probe; the stored state flips on the next request
        return {
            "provider": provider,
            "state": state,
            "enabled": self.enabled(),
            "consecutive_failures": int(float(data.get("failures", "0"))),
            "failure_threshold": self._threshold(),
            "cooldown_seconds": self._cooldown(),
            "opened_at": opened_at,
            "retry_at": retry_at,
            "probe_in_progress": self.store.get(self._probe_key(provider)) is not None,
            "times_opened": int(float(data.get("opened_count", "0"))),
            "last_failure_at": float(data["last_failure_at"]) if data.get("last_failure_at") else None,
            "last_failure_category": data.get("last_failure_category"),
        }

    def reset(self, provider: str) -> None:
        self.store.delete(self._key(provider), self._probe_key(provider))
        logger.info("[CIRCUIT] %s circuit reset by an administrator", provider)


circuit_breaker = CircuitBreaker()
