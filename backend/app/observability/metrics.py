"""
Prometheus metrics, and the in-process window behind the admin Operations card (Phase 3 observability).

One dedicated registry (never prometheus_client's global one), rendered by `/metrics` (api/metrics.py). The
recording helpers below are called from the existing hook points (provider calls, the per-answer stage trace,
searches, the embedding inference queue, answer completion, the request middleware) and update both Prometheus
and `WINDOW`. Pull-time numbers (answer slots, inference queues, CPU and memory, the ingestion queue) come from
observability/collectors.py.

Privacy: every label value comes from a fixed set or a configured name (provider, model, scheduler, route
template); anything else becomes "other". No user, chat, document or organisation id and no question, answer or
document text ever becomes a label. Recording never breaks the request that records: each helper catches and
logs its own errors.
"""

import collections
import functools
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from backend.app.config import APP_VERSION
from backend.app.observability.recent import RecentWindow

logger = logging.getLogger(__name__)

REGISTRY = CollectorRegistry(auto_describe=True)
WINDOW = RecentWindow(minutes=60)
# The last unhandled errors for the Operations card: time, route template, error class and request id only.
RECENT_ERRORS: collections.deque = collections.deque(maxlen=10)

PROVIDERS = ("groq", "gemini", "openrouter")
# LLMService._provider_failure_category's categories, plus empty replies and the request deadline.
PROVIDER_ERRORS = ("auth_error", "insufficient_credits", "rate_limited", "timeout", "invalid_response",
                   "provider_error", "empty_response", "deadline")
OUTCOMES = ("verified", "partial", "insufficient", "unverified", "unavailable", "refused", "abstained",
            "conversational", "error", "other")
STAGES = ("retrieval", "posting_retrieval", "hop", "evidence_quality", "corrective", "evidence_selection",
          "generation", "verification", "total")
ENDPOINTS = ("chat", "chat_stream", "rag", "rag_stream")
MODES = ("scholar", "sprint")
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD")
SEARCH_KINDS = ("single", "batch")

_NAME = re.compile(r"[A-Za-z0-9._:/-]{1,80}")
_ROUTE = re.compile(r"/[A-Za-z0-9._~/{}:-]{0,200}")
_ERROR_CLASS = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,60}")
_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")

ANSWER_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60, 120)
ENCODE_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)
HTTP_BUCKETS = (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)

QUESTIONS = Counter("revclyra_questions", "Answers completed, by endpoint, mode and outcome.",
                    ["endpoint", "mode", "outcome"], registry=REGISTRY)
DEGRADED_ANSWERS = Counter("revclyra_answers_degraded", "Answers whose sources were found by keyword search only.",
                           ["endpoint"], registry=REGISTRY)
ANSWER_STAGE_SECONDS = Histogram("revclyra_answer_stage_seconds", "Time per answer pipeline stage.", ["stage"],
                                 buckets=ANSWER_BUCKETS, registry=REGISTRY)
SEARCH_SECONDS = Histogram("revclyra_search_seconds", "Hybrid search time, by kind and result-cache use.",
                           ["kind", "cache"], buckets=ANSWER_BUCKETS, registry=REGISTRY)
LLM_REQUEST_SECONDS = Histogram("revclyra_llm_request_seconds", "Time of successful LLM provider calls.",
                                ["provider", "model"], buckets=ANSWER_BUCKETS, registry=REGISTRY)
LLM_FAILURES = Counter("revclyra_llm_failures", "Failed LLM provider calls, by provider, model and error category.",
                       ["provider", "model", "error"], registry=REGISTRY)
EMBEDDING_ENCODE_SECONDS = Histogram("revclyra_embedding_encode_seconds", "Embedding batch encode time.",
                                     ["scheduler"], buckets=ENCODE_BUCKETS, registry=REGISTRY)
HTTP_REQUESTS = Counter("revclyra_http_requests", "HTTP requests, by method, route template and status.",
                        ["method", "route", "status"], registry=REGISTRY)
HTTP_REQUEST_SECONDS = Histogram("revclyra_http_request_seconds", "Time until the response starts, by route template.",
                                 ["route"], buckets=HTTP_BUCKETS, registry=REGISTRY)
UNHANDLED_ERRORS = Counter("revclyra_unhandled_errors",
                           "Requests that ended in an unhandled exception, and streamed answers that failed.",
                           ["route", "error"], registry=REGISTRY)
BUILD_INFO = Gauge("revclyra_build_info", "The running RevClyra version (always 1).", ["version"], registry=REGISTRY)
BUILD_INFO.labels(version=APP_VERSION).set(1)

_last_errors: Dict[str, Tuple[float, str]] = {}
_last_errors_lock = threading.Lock()
_warned: set = set()


def _safe(fn):
    """Metrics never break the caller: an exception is swallowed, and logged once per helper (type only)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - recording must never fail a request
            if fn.__name__ not in _warned:
                _warned.add(fn.__name__)
                logger.warning("[METRICS] %s failed (%s); later failures of it are not logged.",
                               fn.__name__, type(exc).__name__)
            return None
    return wrapper


# ----------------------------------------------------------------------------- label rules

def provider_label(name: Optional[str]) -> str:
    """groq, gemini or openrouter (a fallback key's `groq#2` counts as groq); anything else is "other"."""
    base = str(name or "").split("#", 1)[0].strip().lower()
    return base if base in PROVIDERS else "other"


def name_label(value: Optional[str]) -> str:
    """A configured name (model, scheduler) kept as is when it looks like one; anything else is "other"."""
    text = "" if value is None else str(value)
    return text if _NAME.fullmatch(text) else "other"


def fixed_label(value: Any, allowed: Tuple[str, ...]) -> str:
    return value if isinstance(value, str) and value in allowed else "other"


def _route_label(route: Optional[str]) -> str:
    text = str(route or "")
    if text == "unmatched" or _ROUTE.fullmatch(text):
        return text
    return "other"


def _status_label(status: Any) -> str:
    try:
        code = int(status)
    except (TypeError, ValueError):
        return "other"
    return str(code) if 100 <= code <= 599 else "other"


def answer_outcome(result: Mapping[str, Any]) -> str:
    """The answer's outcome from its source type and verification status (first matching rule wins)."""
    if not isinstance(result, Mapping):
        return "other"
    source = str(result.get("source_type") or "")
    status = str(result.get("verification_status") or "")
    if source == "refusal":
        return "refused"
    if source in ("unavailable", "interrupted"):
        return "unavailable"
    if source == "error":
        return "error"
    if status in ("verified", "partial", "insufficient", "unverified", "unavailable"):
        return status
    if status == "abstention":
        return "abstained"
    if status == "rejected":
        return "refused"
    if source in ("conversational", "conversation_memory", "product_profile"):
        return "conversational"
    return "other"


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ----------------------------------------------------------------------------- recording helpers

@_safe
def record_answer(endpoint: str, mode: Optional[str], result: Mapping[str, Any]) -> None:
    """One completed answer. Keyword-only answers carry `retrieval_mode` (retrieval_notice.label_degraded_result)."""
    outcome = answer_outcome(result)
    endpoint_label = fixed_label(endpoint, ENDPOINTS)
    QUESTIONS.labels(endpoint=endpoint_label, mode=fixed_label(str(mode or "").lower(), MODES), outcome=outcome).inc()
    WINDOW.add("questions")
    WINDOW.add(f"outcome:{outcome}")
    if isinstance(result, Mapping) and result.get("retrieval_mode"):
        DEGRADED_ANSWERS.labels(endpoint=endpoint_label).inc()
        WINDOW.add("degraded")


@_safe
def observe_answer_stages(stages_ms: Mapping[str, float], total_ms: Optional[float] = None) -> None:
    for name, ms in (stages_ms or {}).items():
        seconds = max(0.0, float(ms)) / 1000.0
        ANSWER_STAGE_SECONDS.labels(stage=fixed_label(name, STAGES)).observe(seconds)
        if name == "retrieval":
            WINDOW.observe("retrieval_seconds", seconds)
    if total_ms is not None:
        ANSWER_STAGE_SECONDS.labels(stage="total").observe(max(0.0, float(total_ms)) / 1000.0)


@_safe
def observe_search(kind: str, cache_hit: bool, seconds: float) -> None:
    SEARCH_SECONDS.labels(kind=fixed_label(kind, SEARCH_KINDS), cache="hit" if cache_hit else "miss").observe(
        max(0.0, float(seconds)))


@_safe
def record_llm_success(provider: str, model: str, seconds: float) -> None:
    label = provider_label(provider)
    LLM_REQUEST_SECONDS.labels(provider=label, model=name_label(model)).observe(max(0.0, float(seconds)))
    WINDOW.add(f"llm_calls:{label}")
    WINDOW.observe(f"llm_seconds:{label}", max(0.0, float(seconds)))


@_safe
def record_llm_failure(provider: str, model: str, error: str) -> None:
    label, category = provider_label(provider), fixed_label(error, PROVIDER_ERRORS)
    LLM_FAILURES.labels(provider=label, model=name_label(model), error=category).inc()
    WINDOW.add(f"llm_calls:{label}")
    WINDOW.add(f"llm_failures:{label}")
    with _last_errors_lock:
        _last_errors[label] = (time.time(), category)


@_safe
def record_embedding_encode(scheduler: str, seconds: float) -> None:
    EMBEDDING_ENCODE_SECONDS.labels(scheduler=name_label(scheduler)).observe(max(0.0, float(seconds)))


@_safe
def record_embedding_timeout(scheduler: str, priority: str) -> None:
    """Window only: Prometheus reads the inference queue's own counters (collectors.py). Only query embeddings
    (interactive priority) count; bulk ingestion timeouts are retried by the queue."""
    if priority == "interactive":
        WINDOW.add("embedding_timeouts")


@_safe
def record_http(method: str, route: str, status: int, seconds: float) -> None:
    route_label = _route_label(route)
    HTTP_REQUESTS.labels(method=fixed_label(str(method or "").upper(), METHODS), route=route_label,
                         status=_status_label(status)).inc()
    HTTP_REQUEST_SECONDS.labels(route=route_label).observe(max(0.0, float(seconds)))
    WINDOW.add("http_requests")
    if _status_label(status) != "other" and int(status) >= 500:
        WINDOW.add("http_5xx")


@_safe
def record_unhandled_error(route: str, error: BaseException, request_id: str) -> None:
    route_label = _route_label(route)
    name = type(error).__name__
    error_label = name if _ERROR_CLASS.fullmatch(name) else "other"
    UNHANDLED_ERRORS.labels(route=route_label, error=error_label).inc()
    WINDOW.add("unhandled")
    rid = str(request_id or "")
    RECENT_ERRORS.appendleft({"at": _iso_now(), "route": route_label, "error": error_label,
                              "request_id": rid if _REQUEST_ID.fullmatch(rid) else "unknown"})


# ----------------------------------------------------------------------------- readers

def questions_since_start() -> int:
    total = 0.0
    for family in QUESTIONS.collect():
        for sample in family.samples:
            if sample.name.endswith("_total"):
                total += sample.value
    return int(total)


def last_provider_error(provider: str) -> Optional[Tuple[float, str]]:
    """Wall time and category of the provider's latest failure; None for unknown providers or none yet."""
    label = provider_label(provider)
    if label == "other":
        return None
    with _last_errors_lock:
        return _last_errors.get(label)


def recent_errors() -> List[dict]:
    return [dict(entry) for entry in list(RECENT_ERRORS)]
