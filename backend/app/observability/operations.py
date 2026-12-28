"""
The admin operations page's figures and alerts (Phase 3 observability): GET /api/admin/operations.

Everything comes from this backend process: the last 15 minutes from metrics.WINDOW, CPU, memory and the
ingestion queue from collectors (the same reads as GET /metrics), and the latest answer-quality evaluation run
(Phase 4) from its summary file, read at most once a minute. ALERT_CHECKS mirrors the Prometheus rules in
docker/monitoring/alerts.yml (same names, thresholds and minimum volumes), so the page warns even where no
Prometheus runs; it shows alerts only while someone has it open. With several backend processes, each reports its
own traffic.
"""

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from backend.app.observability import collectors, evaluation_results, metrics
from backend.app.observability.metrics import PROVIDERS
from backend.app.observability.recent import percentile
from backend.app.services.capacity import answer_bulkhead

logger = logging.getLogger(__name__)

WINDOW_MINUTES = 15


@dataclass(frozen=True)
class AlertCheck:
    name: str
    severity: str
    threshold: float
    min_volume: float
    message: str  # a str.format template over `value` (and the fields its check adds, such as `provider`)


ALERT_CHECKS: Tuple[AlertCheck, ...] = (
    AlertCheck("RevClyraAllLLMProvidersFailing", "critical", 0, 1,
               "Every LLM provider call failed in the last 15 minutes ({value:.0f} failures, none answered)."),
    AlertCheck("RevClyraLLMProviderFailing", "warning", 0.5, 5,
               "{provider}: {value:.0%} of calls failed in the last 15 minutes."),
    AlertCheck("RevClyraDegradedAnswersHigh", "warning", 0.1, 5,
               "{value:.0%} of answers in the last 15 minutes used keyword search only (the embedding model was "
               "unavailable)."),
    AlertCheck("RevClyraUnavailableAnswersHigh", "critical", 0.1, 5,
               "{value:.0%} of questions in the last 15 minutes got no answer (no provider was available)."),
    AlertCheck("RevClyraFailedAnswersHigh", "critical", 0.1, 5,
               "{value:.0%} of questions in the last 15 minutes failed with an error and got no answer."),
    AlertCheck("RevClyraHttp5xxHigh", "warning", 0.05, 20,
               "{value:.1%} of requests in the last 15 minutes ended in a server error."),
    AlertCheck("RevClyraRetrievalSlow", "warning", 2, 5,
               "Retrieval took {value:.1f} s at the 95th percentile in the last 15 minutes."),
    AlertCheck("RevClyraIngestionStuck", "warning", 0, 1,
               "{value:.0f} ingestion tasks are waiting in a running job and no ingestion worker is online."),
    AlertCheck("RevClyraIngestionBacklogOld", "warning", 1800, 1,
               "The oldest waiting ingestion task has waited {minutes:.0f} minutes."),
    AlertCheck("RevClyraMemoryHigh", "warning", 0.85, 0,
               "Memory use is at {value:.0%} of the limit."),
    AlertCheck("RevClyraQueryEmbeddingTimeouts", "warning", 3, 0,
               "{value:.0f} question embeddings timed out in the last 15 minutes."),
    # The weekly answer-quality evaluation (Phase 4): the latest run's summary, not the 15-minute window.
    AlertCheck("RevClyraEvalRegression", "warning", 0, 0,
               "The latest answer-quality evaluation got worse than the accepted run: {metrics}."),
    AlertCheck("RevClyraEvalStale", "warning", 691200, 0,
               "The latest answer-quality evaluation is {days} days old."),
)

_INGESTION_KEYS = ("tasks", "jobs", "oldest_queued_seconds", "live_workers", "chunks_per_minute_60m")
_RESOURCE_KEYS = ("process_cpu_percent", "system_cpu_percent", "process_memory_bytes", "memory_used_ratio",
                  "memory_limit_bytes")


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _share(part: float, whole: float) -> Optional[float]:
    return round(part / whole, 4) if whole else None


def _ms(seconds: Optional[float]) -> Optional[float]:
    return round(seconds * 1000.0, 1) if seconds is not None else None


def provider_states() -> Dict[str, Dict[str, bool]]:
    """Per provider: configured (enabled, with a key) and paused (a key, but every key-and-model pair is cooling
    down after failures, so calls skip it for now)."""
    from backend.app.services.llm_service import llm_service

    states: Dict[str, Dict[str, bool]] = {}
    for provider in PROVIDERS:
        try:
            configured = bool(llm_service._provider_enabled(provider) and llm_service._has_api_key(provider))
            models = llm_service._get_models(provider, regeneration_index=0) if configured else []
            paused = configured and not llm_service._usable_slots(provider, models)
        except Exception as exc:
            logger.warning("Provider state for %s unavailable (%s)", provider, type(exc).__name__)
            configured, paused = False, False
        states[provider] = {"configured": configured, "paused": bool(paused)}
    return states


def _provider_rows(now: float) -> List[Dict[str, Any]]:
    window, minutes = metrics.WINDOW, WINDOW_MINUTES
    states = provider_states()
    active = {key.split(":", 1)[1] for key in window.keys("llm_calls:", minutes)}
    rows = []
    for provider in PROVIDERS:
        state = states.get(provider) or {}
        if not state.get("configured") and provider not in active:
            continue
        calls = window.total(f"llm_calls:{provider}", minutes)
        failures = window.total(f"llm_failures:{provider}", minutes)
        last = metrics.last_provider_error(provider)
        recent_error = last is not None and failures > 0 and now - last[0] <= minutes * 60
        rows.append({
            "provider": provider,
            "calls_15m": int(calls),
            "failures_15m": int(failures),
            "failure_share_15m": _share(failures, calls),
            "p95_ms": _ms(percentile(window.samples(f"llm_seconds:{provider}", minutes), 95)),
            "last_error": last[1] if recent_error else None,
            "paused": bool(state.get("paused")),
        })
    return rows


def _ingestion() -> Dict[str, Any]:
    snap = collectors.INGESTION.get()
    if snap is None:  # the database could not be read: "unknown", never zero
        return {"available": False, **{key: None for key in _INGESTION_KEYS}}
    return {
        "available": True,
        "tasks": dict(snap.get("tasks") or {}),
        "jobs": dict(snap.get("jobs") or {}),
        "oldest_queued_seconds": snap.get("oldest_queued_seconds"),
        "live_workers": snap.get("live_workers"),
        "chunks_per_minute_60m": round(float(snap.get("chunks_indexed_last_hour") or 0) / 60.0, 1),
    }


def _resources() -> Dict[str, Any]:
    try:
        snap = collectors.resource_snapshot()
    except Exception as exc:
        logger.warning("Resource figures unavailable (%s)", type(exc).__name__)
        return {key: None for key in _RESOURCE_KEYS}
    return {key: snap.get(key) for key in _RESOURCE_KEYS}


def _evaluation() -> Dict[str, Any]:
    """The latest evaluation run's figures; {"available": False} before the first run, and with "error":
    "unreadable" when the results folder or the summary cannot be read."""
    read = collectors.EVALUATION.get()
    if not read or read.get("error"):
        return {"available": False, "error": "unreadable"}
    if not read.get("summary"):
        return {"available": False}
    try:
        return {"available": True, **evaluation_results.summary_figures(read["summary"], time.time())}
    except Exception as exc:
        logger.warning("The latest evaluation summary is unreadable (%s)", type(exc).__name__)
        return {"available": False, "error": "unreadable"}


def operations_snapshot() -> Dict[str, Any]:
    window, minutes = metrics.WINDOW, WINDOW_MINUTES
    limiter = answer_bulkhead.stats()
    questions = window.total("questions", minutes)
    outcomes = {key.split(":", 1)[1]: int(window.total(key, minutes)) for key in sorted(window.keys("outcome:", minutes))}
    degraded = window.total("degraded", minutes)
    unavailable = window.total("outcome:unavailable", minutes)
    failed = window.total("outcome:error", minutes)
    retrieval = window.samples("retrieval_seconds", minutes)
    requests = window.total("http_requests", minutes)
    server_errors = window.total("http_5xx", minutes)
    snapshot: Dict[str, Any] = {
        "generated_at": _iso_now(),
        "window_minutes": minutes,
        "questions": {
            "in_progress": limiter["active"], "waiting": limiter["waiting"], "last_15m": int(questions),
            "last_60m": int(window.total("questions", 60)), "since_start": metrics.questions_since_start(),
            "by_outcome_15m": {outcome: count for outcome, count in outcomes.items() if count},
        },
        "degraded": {"last_15m": int(degraded), "share_15m": _share(degraded, questions)},
        "unavailable": {"last_15m": int(unavailable), "share_15m": _share(unavailable, questions)},
        "failed": {"last_15m": int(failed), "share_15m": _share(failed, questions)},
        "retrieval": {"p50_ms": _ms(percentile(retrieval, 50)), "p95_ms": _ms(percentile(retrieval, 95)),
                      "samples_15m": len(retrieval)},
        "providers": _provider_rows(time.time()),
        "ingestion": _ingestion(),
        "embedding": {"query_timeouts_15m": int(window.total("embedding_timeouts", minutes))},
        "errors": {
            "requests_15m": int(requests), "http_5xx_15m": int(server_errors),
            "http_5xx_share_15m": _share(server_errors, requests),
            "unhandled_15m": int(window.total("unhandled", minutes)), "recent": metrics.recent_errors(),
        },
        "resources": _resources(),
        "evaluation": _evaluation(),
    }
    snapshot["alerts"] = active_alerts(snapshot)
    return snapshot


# ----------------------------------------------------------------------------- alerts

Firing = Iterator[Tuple[float, Dict[str, Any]]]


def _all_providers_failing(check: AlertCheck, snap: Dict[str, Any]) -> Firing:
    failures = sum(row["failures_15m"] for row in snap["providers"])
    successes = sum(row["calls_15m"] - row["failures_15m"] for row in snap["providers"])
    if failures >= check.min_volume and failures > check.threshold and successes == 0:
        yield failures, {}


def _provider_failing(check: AlertCheck, snap: Dict[str, Any]) -> Firing:
    for row in snap["providers"]:
        share = row["failure_share_15m"]
        if row["calls_15m"] >= check.min_volume and share is not None and share > check.threshold:
            yield share, {"provider": row["provider"]}


def _answer_share(section: str) -> Callable[[AlertCheck, Dict[str, Any]], Firing]:
    def evaluate(check: AlertCheck, snap: Dict[str, Any]) -> Firing:
        share = snap[section]["share_15m"]
        if snap["questions"]["last_15m"] >= check.min_volume and share is not None and share > check.threshold:
            yield share, {}
    return evaluate


def _http_5xx(check: AlertCheck, snap: Dict[str, Any]) -> Firing:
    errors = snap["errors"]
    share = errors["http_5xx_share_15m"]
    if errors["requests_15m"] >= check.min_volume and share is not None and share > check.threshold:
        yield share, {}


def _retrieval_slow(check: AlertCheck, snap: Dict[str, Any]) -> Firing:
    retrieval = snap["retrieval"]
    if retrieval["samples_15m"] >= check.min_volume and retrieval["p95_ms"] is not None:
        seconds = retrieval["p95_ms"] / 1000.0
        if seconds > check.threshold:
            yield seconds, {}


def _waiting_tasks(ingestion: Dict[str, Any]) -> int:
    tasks = ingestion.get("tasks") or {}
    return int(tasks.get("queued", 0)) + int(tasks.get("retry_wait", 0))


def _ingestion_stuck(check: AlertCheck, snap: Dict[str, Any]) -> Firing:
    ingestion = snap["ingestion"]
    if not ingestion["available"]:
        return
    waiting = _waiting_tasks(ingestion)
    running = int((ingestion.get("jobs") or {}).get("running", 0))
    if running and waiting >= check.min_volume and waiting > check.threshold and not ingestion["live_workers"]:
        yield waiting, {}


def _ingestion_backlog_old(check: AlertCheck, snap: Dict[str, Any]) -> Firing:
    ingestion = snap["ingestion"]
    if not ingestion["available"]:
        return
    oldest = ingestion.get("oldest_queued_seconds")  # running jobs only: a paused job's tasks wait on purpose
    if _waiting_tasks(ingestion) >= check.min_volume and oldest is not None and oldest > check.threshold:
        yield oldest, {"minutes": oldest / 60.0}


def _memory_high(check: AlertCheck, snap: Dict[str, Any]) -> Firing:
    ratio = snap["resources"].get("memory_used_ratio")
    if ratio is not None and ratio > check.threshold:
        yield ratio, {}


def _query_embedding_timeouts(check: AlertCheck, snap: Dict[str, Any]) -> Firing:
    count = snap["embedding"]["query_timeouts_15m"]
    if count >= check.threshold:
        yield count, {}


def _eval_regression(check: AlertCheck, snap: Dict[str, Any]) -> Firing:
    evaluation = snap.get("evaluation") or {}
    regressions = evaluation.get("regressions") or []
    if evaluation.get("available") and len(regressions) > check.threshold:
        yield len(regressions), {"metrics": ", ".join(item["metric"] for item in regressions)}


def _eval_stale(check: AlertCheck, snap: Dict[str, Any]) -> Firing:
    evaluation = snap.get("evaluation") or {}  # before the first run nothing is stale
    age = evaluation.get("age_seconds")
    if evaluation.get("available") and age is not None and age > check.threshold:
        yield age, {"days": int(age // 86400)}


_EVALUATORS: Dict[str, Callable[[AlertCheck, Dict[str, Any]], Firing]] = {
    "RevClyraAllLLMProvidersFailing": _all_providers_failing,
    "RevClyraLLMProviderFailing": _provider_failing,
    "RevClyraDegradedAnswersHigh": _answer_share("degraded"),
    "RevClyraUnavailableAnswersHigh": _answer_share("unavailable"),
    "RevClyraFailedAnswersHigh": _answer_share("failed"),
    "RevClyraHttp5xxHigh": _http_5xx,
    "RevClyraRetrievalSlow": _retrieval_slow,
    "RevClyraIngestionStuck": _ingestion_stuck,
    "RevClyraIngestionBacklogOld": _ingestion_backlog_old,
    "RevClyraMemoryHigh": _memory_high,
    "RevClyraQueryEmbeddingTimeouts": _query_embedding_timeouts,
    "RevClyraEvalRegression": _eval_regression,
    "RevClyraEvalStale": _eval_stale,
}


def active_alerts(snapshot: Dict[str, Any]) -> List[Dict[str, str]]:
    """The checks that fire on `snapshot`, in ALERT_CHECKS order (per provider in PROVIDERS order)."""
    alerts = []
    for check in ALERT_CHECKS:
        for value, fields in _EVALUATORS[check.name](check, snapshot):
            alerts.append({"name": check.name, "severity": check.severity,
                           "message": check.message.format(value=value, **fields)})
    return alerts
