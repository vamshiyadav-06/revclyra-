"""
Figures read when they are asked for (Phase 3 observability): CPU and memory, the answer limiter, the inference
queues, degraded searches, the ingestion queue and the latest answer-quality evaluation run (Phase 4).

RuntimeCollector turns them into Prometheus families at each scrape of GET /metrics; the admin operations page
(observability/operations.py) reads the same functions. Each source is read on its own, so one that fails drops
only its own families. The ingestion queue is read from the database at most every 15 seconds (5 seconds after a
failure), with a 2-second statement timeout, so scrapes never hammer a slow or unreachable database. The evaluation
results folder is read at most once a minute.
"""

import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, Iterator, Optional, Tuple

import psutil
from prometheus_client import Counter
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
from prometheus_client.registry import Collector
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from backend.app.database import SessionLocal
from backend.app.ingestion.task_queue import WORKER_STALE_SECONDS
from backend.app.models.ingestion import (
    JOB_ACTIVE_STATES, JOB_RUNNING, TASK_COMPLETED, TASK_QUEUED, TASK_RETRY_WAIT, IngestionJob, IngestionTask,
    IngestionWorkerHeartbeat, utcnow,
)
from backend.app.observability import evaluation_results, metrics
from backend.app.observability.metrics import name_label
from backend.app.services.capacity import answer_bulkhead
from backend.app.services.embedding_service import embedding_service
from backend.app.services.retrieval_service import degraded_retrieval_counts

logger = logging.getLogger(__name__)

CGROUP_ROOT = Path("/sys/fs/cgroup")
# cgroup v1 reports "no limit" as a huge number (PAGE_COUNTER_MAX rounded to pages), not as "max".
_V1_UNLIMITED = 2 ** 60

SCRAPE_ERRORS = Counter("revclyra_ingestion_scrape_errors",
                        "Failed reads of the ingestion queue figures (database errors or timeouts).",
                        registry=metrics.REGISTRY)

_PROCESS = psutil.Process()


# ----------------------------------------------------------------------------- CPU and memory

def _read_int(path: Path) -> Optional[int]:
    try:
        raw = path.read_text().strip()
    except (OSError, ValueError):
        return None
    if raw == "max":
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _stat_value(path: Path, key: str) -> Optional[int]:
    """One "key value" line of a cgroup memory.stat file, or None when the file or the key cannot be read."""
    try:
        for line in path.read_text().splitlines():
            name, _, value = line.partition(" ")
            if name == key:
                return int(value)
    except (OSError, ValueError):
        return None
    return None


def _working_set(usage: Optional[int], stat: Path, key: str) -> Optional[int]:
    """Usage minus the inactive file cache (`key` in memory.stat), never below 0; the raw usage when memory.stat
    cannot be read."""
    if usage is None:
        return None
    cache = _stat_value(stat, key)
    return usage if cache is None else max(0, usage - cache)


def container_memory(root: Path = CGROUP_ROOT) -> Tuple[Optional[int], Optional[int]]:
    """(used, limit) in bytes from the container's cgroup: v2 memory.current and memory.max ("max" means no
    limit), else v1 memory/memory.usage_in_bytes and memory/memory.limit_in_bytes (2**60 or more means no
    limit). (None, None) when neither exists (no container, or not Linux).

    "Used" is the working set, as docker stats and Kubernetes report it: usage minus the inactive file cache
    (memory.stat inactive_file; v1 total_inactive_file). Usage alone counts file cache the kernel reclaims before
    it would kill the container, so in a long-running container it creeps towards the limit while the memory
    actually needed stays far lower."""
    if (root / "memory.current").exists():
        return (_working_set(_read_int(root / "memory.current"), root / "memory.stat", "inactive_file"),
                _read_int(root / "memory.max"))
    v1 = root / "memory"
    if (v1 / "memory.usage_in_bytes").exists():
        limit = _read_int(v1 / "memory.limit_in_bytes")
        return (_working_set(_read_int(v1 / "memory.usage_in_bytes"), v1 / "memory.stat", "total_inactive_file"),
                limit if limit is not None and limit < _V1_UNLIMITED else None)
    return None, None


def resource_snapshot() -> Dict[str, Optional[float]]:
    """This process's CPU and memory, and memory in use (the container's working set) against the container limit
    when there is one (else the host's memory). The CPU percentages are measured since the previous call, so the first one after start may
    read 0.0."""
    used, limit = container_memory()
    if used is not None and limit:
        memory_used, memory_ratio = used, used / limit
    else:
        host = psutil.virtual_memory()
        memory_used, memory_ratio, limit = (used if used is not None else host.used), host.percent / 100.0, None
    cpu = _PROCESS.cpu_times()
    return {
        "process_cpu_percent": _PROCESS.cpu_percent(interval=None),
        "system_cpu_percent": psutil.cpu_percent(interval=None),
        "process_memory_bytes": _PROCESS.memory_info().rss,
        "process_threads": _PROCESS.num_threads(),
        "process_cpu_seconds": cpu.user + cpu.system,
        "memory_used_bytes": memory_used,
        "memory_limit_bytes": limit,
        "memory_used_ratio": max(0.0, min(1.0, memory_ratio)),
    }


# ----------------------------------------------------------------------------- the ingestion queue

def fetch_ingestion_snapshot(db: Session, now: datetime) -> Dict:
    """The ingestion queue's figures. `now` is naive UTC, like models.ingestion.utcnow(). A live worker is one the
    admin ingestion page counts as online (a heartbeat in the last task_queue.WORKER_STALE_SECONDS)."""
    db.execute(text("SET LOCAL statement_timeout = 2000"))
    active_task = (db.query(IngestionTask.status, func.count(IngestionTask.id))
                   .join(IngestionJob, IngestionJob.id == IngestionTask.job_id)
                   .filter(IngestionJob.status.in_(JOB_ACTIVE_STATES))
                   .group_by(IngestionTask.status).all())
    active_jobs = (db.query(IngestionJob.status, func.count(IngestionJob.id))
                   .filter(IngestionJob.status.in_(JOB_ACTIVE_STATES))
                   .group_by(IngestionJob.status).all())
    oldest = (db.query(func.min(IngestionTask.enqueued_at))
              .join(IngestionJob, IngestionJob.id == IngestionTask.job_id)
              .filter(IngestionJob.status == JOB_RUNNING,
                      IngestionTask.status.in_((TASK_QUEUED, TASK_RETRY_WAIT)))
              .scalar())
    live = (db.query(func.count(IngestionWorkerHeartbeat.id))
            .filter(IngestionWorkerHeartbeat.last_seen_at >= now - timedelta(seconds=WORKER_STALE_SECONDS))
            .scalar())
    chunks = (db.query(func.coalesce(func.sum(IngestionTask.chunks_indexed), 0))
              .filter(IngestionTask.status == TASK_COMPLETED, IngestionTask.finished_at >= now - timedelta(hours=1))
              .scalar())
    return {
        "tasks": {status: int(count) for status, count in active_task},
        "jobs": {status: int(count) for status, count in active_jobs},
        "oldest_queued_seconds": max(0.0, (now - oldest).total_seconds()) if oldest is not None else None,
        "live_workers": int(live or 0),
        "chunks_indexed_last_hour": int(chunks or 0),
    }


class IngestionSnapshotCache:
    """Remembers the last snapshot for `ttl_seconds`, and a failure for FAILURE_SECONDS, so concurrent scrapes and
    a dead database cost at most one query every few seconds. get() never raises."""

    FAILURE_SECONDS = 5.0

    def __init__(self, fetch: Callable[[], Dict], ttl_seconds: float = 15.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._fetch = fetch
        self._ttl = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._value: Optional[Dict] = None
        self._expires: Optional[float] = None

    def get(self) -> Optional[Dict]:
        with self._lock:
            now = self._clock()
            if self._expires is not None and now < self._expires:
                return self._value
            try:
                value = self._fetch()
            except Exception as exc:
                SCRAPE_ERRORS.inc()
                # The type only: database errors can carry host names and statements.
                logger.warning("Ingestion queue figures unavailable (%s); retrying in %.0f s",
                               type(exc).__name__, self.FAILURE_SECONDS)
                self._value, self._expires = None, now + self.FAILURE_SECONDS
                return None
            self._value, self._expires = value, now + self._ttl
            return value


def _fetch_with_session() -> Dict:
    db = SessionLocal()
    try:
        return fetch_ingestion_snapshot(db, utcnow())
    finally:
        db.close()


INGESTION = IngestionSnapshotCache(_fetch_with_session)


# ----------------------------------------------------------------------------- the answer-quality evaluation

def read_evaluation() -> Dict:
    """The latest evaluation run summary as {"summary": dict or None, "error": bool}. Never raises: a results folder
    that cannot be read is an error (logged with the exception type only), not "no run yet"."""
    try:
        return {"summary": evaluation_results.latest_summary(), "error": False}
    except Exception as exc:
        logger.warning("Evaluation results unavailable (%s)", type(exc).__name__)
        return {"summary": None, "error": True}


# A weekly run's figures: reading the results folder once a minute is plenty.
EVALUATION = IngestionSnapshotCache(read_evaluation, ttl_seconds=60.0)


# ----------------------------------------------------------------------------- Prometheus families

def _answer_families() -> Iterator:
    stats = answer_bulkhead.stats()
    yield GaugeMetricFamily("revclyra_answers_in_progress", "Answers being generated now.", value=stats["active"])
    yield GaugeMetricFamily("revclyra_answers_waiting", "Answers waiting for a free answer slot.",
                            value=stats["waiting"])
    rejected = CounterMetricFamily("revclyra_answers_rejected", "Answers refused by the answer limiter, by reason.",
                                   labels=["reason"])
    rejected.add_metric(["busy"], stats["rejected_busy"])
    rejected.add_metric(["per_user"], stats["rejected_per_user"])
    yield rejected


def _embedding_families() -> Iterator:
    events = CounterMetricFamily("revclyra_embedding_events",
                                 "Inference queue events (submitted, texts, batches, timeouts, rejections, failures), "
                                 "by queue.", labels=["scheduler", "event"])
    for name, status in sorted((embedding_service.runtime_status().get("schedulers") or {}).items()):
        for event, count in sorted(((status or {}).get("counters") or {}).items()):
            events.add_metric([name_label(name), name_label(event)], float(count))
    yield events


def _degraded_families() -> Iterator:
    searches = CounterMetricFamily("revclyra_degraded_searches",
                                   "Searches answered by keyword search only, by the embedding error behind them.",
                                   labels=["error"])
    for error, count in sorted(degraded_retrieval_counts().items()):
        searches.add_metric([name_label(error)], float(count))
    yield searches


def _resource_families() -> Iterator:
    snap = resource_snapshot()
    yield GaugeMetricFamily("revclyra_process_resident_memory_bytes", "Resident memory of this backend process.",
                            value=snap["process_memory_bytes"])
    yield GaugeMetricFamily("revclyra_process_threads", "Threads of this backend process.",
                            value=snap["process_threads"])
    yield CounterMetricFamily("revclyra_process_cpu_seconds", "CPU time used by this backend process.",
                              value=snap["process_cpu_seconds"])
    if snap["memory_used_bytes"] is not None:
        yield GaugeMetricFamily("revclyra_memory_used_bytes",
                                "Memory in use: the container's working set (usage minus reclaimable file "
                                "cache) when it has a limit, else the host's.",
                                value=snap["memory_used_bytes"])
    if snap["memory_limit_bytes"] is not None:
        yield GaugeMetricFamily("revclyra_memory_limit_bytes", "The container's memory limit.",
                                value=snap["memory_limit_bytes"])
    yield GaugeMetricFamily("revclyra_memory_used_ratio",
                            "Memory in use as a share of the container limit (of host memory without one).",
                            value=snap["memory_used_ratio"])


def _ingestion_families() -> Iterator:
    snap = INGESTION.get()
    if snap is None:
        return
    tasks = GaugeMetricFamily("revclyra_ingestion_tasks", "Tasks of active ingestion jobs, by status.",
                              labels=["status"])
    for status, count in sorted(snap["tasks"].items()):
        tasks.add_metric([name_label(status)], count)
    yield tasks
    jobs = GaugeMetricFamily("revclyra_ingestion_jobs", "Active ingestion jobs, by status.", labels=["status"])
    for status, count in sorted(snap["jobs"].items()):
        jobs.add_metric([name_label(status)], count)
    yield jobs
    yield GaugeMetricFamily("revclyra_ingestion_oldest_queued_seconds",
                            "Age of the oldest task waiting in a running job (0 when none waits).",
                            value=snap["oldest_queued_seconds"] or 0)
    yield GaugeMetricFamily("revclyra_ingestion_live_workers", "Ingestion workers with a recent heartbeat.",
                            value=snap["live_workers"])
    yield GaugeMetricFamily("revclyra_ingestion_chunks_indexed_last_hour",
                            "Chunks indexed by tasks that completed in the last hour.",
                            value=snap["chunks_indexed_last_hour"])


_EVALUATION_GAUGES = (
    ("revclyra_eval_unsupported_claim_ratio", "unsupported_claim_rate",
     "Share of checkable answer statements the judge found unsupported (latest evaluation run)."),
    ("revclyra_eval_citation_correct_ratio", "citation_correctness",
     "Share of cited answer statements that their cited passages support (latest evaluation run)."),
    ("revclyra_eval_tcode_false_acceptances", "tcode_false_acceptances",
     "Trap or invented identifiers the answers accepted (latest evaluation run)."),
    ("revclyra_eval_tcode_false_rejections", "tcode_false_rejections",
     "Correct transaction codes the guard removed although the passages show them (latest evaluation run)."),
    ("revclyra_eval_unsupported_question_pass_ratio", "unsupported_question_pass_rate",
     "Share of unsupported questions answered as expected: refused or premise corrected (latest evaluation run)."),
)


def _evaluation_families() -> Iterator:
    summary = (EVALUATION.get() or {}).get("summary")
    if not summary:  # no run yet (or an unreadable folder): no evaluation gauges, so no stale alert either
        return
    figures = evaluation_results.summary_figures(summary, time.time())
    yield GaugeMetricFamily("revclyra_eval_last_run_timestamp_seconds",
                            "When the latest answer-quality evaluation run finished (Unix time).",
                            value=evaluation_results.summary_timestamp(summary))
    for name, key, documentation in _EVALUATION_GAUGES:
        if figures[key] is not None:  # a figure the run could not measure is left out, never reported as 0
            yield GaugeMetricFamily(name, documentation, value=figures[key])
    if figures["recall_at_10"] is not None:
        recall = GaugeMetricFamily("revclyra_eval_recall_at_10",
                                   "Recall@10 of the latest evaluation run, on expert-reviewed (official) or "
                                   "agent-checked (provisional) page labels.", labels=["basis"])
        recall.add_metric([figures["recall_basis"]], figures["recall_at_10"])
        yield recall
    yield GaugeMetricFamily("revclyra_eval_regressions",
                            "Metrics of the latest evaluation run that got worse than in the accepted run.",
                            value=len(figures["regressions"]))
    yield GaugeMetricFamily("revclyra_eval_provisional",
                            "1 when the latest evaluation run included questions no expert has validated yet.",
                            value=1 if figures["provisional"] else 0)


_SOURCES = (_answer_families, _embedding_families, _degraded_families, _resource_families, _ingestion_families,
            _evaluation_families)
_warned: set = set()


class RuntimeCollector(Collector):
    """Reads every source at each scrape. describe() returns nothing, so registering it never runs collect()
    (and its database read) at import time."""

    def describe(self):
        return []

    def collect(self):
        for source in _SOURCES:
            try:
                families = list(source())
            except Exception as exc:
                if source.__name__ not in _warned:
                    _warned.add(source.__name__)
                    logger.warning("Metrics source %s failed (%s); its figures are left out of the scrape",
                                   source.__name__, type(exc).__name__)
                continue
            yield from families


RUNTIME_COLLECTOR = RuntimeCollector()
metrics.REGISTRY.register(RUNTIME_COLLECTOR)
