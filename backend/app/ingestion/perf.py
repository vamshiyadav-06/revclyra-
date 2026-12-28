"""Lightweight, configurable stage-wise performance instrumentation for document ingestion.

Uses monotonic ``time.perf_counter()`` timers, thread-local tracker binding (safe under concurrent
worker slots), and structured JSON logging without ever logging document content, raw filenames,
or credentials.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional

from backend.app.config import settings
from backend.app.ingestion import resources

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore

logger = logging.getLogger("ingestion.perf")

_THREAD_LOCAL = threading.local()
_SINKS_LOCK = threading.Lock()
_PERF_SINKS: List[Callable[[Dict[str, Any]], None]] = []


def is_perf_enabled() -> bool:
    return bool(getattr(settings, "INGESTION_PERF_ENABLED", True))


def register_perf_sink(callback: Callable[[Dict[str, Any]], None]) -> None:
    """Register a callback to receive structured ingestion performance summaries (for tests/benchmarks)."""
    with _SINKS_LOCK:
        if callback not in _PERF_SINKS:
            _PERF_SINKS.append(callback)


def unregister_perf_sink(callback: Callable[[Dict[str, Any]], None]) -> None:
    with _SINKS_LOCK:
        if callback in _PERF_SINKS:
            _PERF_SINKS.remove(callback)


def _emit_to_sinks(payload: Dict[str, Any]) -> None:
    with _SINKS_LOCK:
        sinks = list(_PERF_SINKS)
    for sink in sinks:
        try:
            sink(dict(payload))
        except Exception:
            pass


def _process_rss_mb() -> Optional[float]:
    if psutil is not None:
        try:
            return round(psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024), 2)
        except Exception:
            pass
    return None


def _available_ram_mb() -> Optional[float]:
    avail = resources.available_memory_mb()
    if avail is not None:
        return round(avail, 2)
    if psutil is not None:
        try:
            return round(psutil.virtual_memory().available / (1024 * 1024), 2)
        except Exception:
            pass
    return None


@dataclass
class IngestionPerfTracker:
    """Collects stage-wise timings and resource metrics for one document/task ingestion run."""

    pipeline: str
    document_ref: str
    task_id: Optional[str] = None
    embeddings_enabled: bool = True
    worker_concurrency: int = 1
    worker_active_slots: int = 1
    queue_wait_s: float = 0.0
    status: str = "running"

    pdf_open_count: int = 0
    pdf_open_init_s: float = 0.0
    page_extraction_s: float = 0.0
    text_preprocessing_s: float = 0.0
    metadata_calc_s: float = 0.0
    chunking_s: float = 0.0
    embedding_s: float = 0.0
    embedding_lock_wait_s: float = 0.0
    # Search vectors of the active dense profile (e.g. BGE-M3), built just before the chunks go live. Kept apart
    # from embedding_s (the staging pass) because on a CPU this step is usually most of a document's time.
    profile_embedding_s: float = 0.0
    profile_embedding_lock_wait_s: float = 0.0
    db_staging_s: float = 0.0
    db_insert_commit_s: float = 0.0
    resource_wait_s: float = 0.0
    checkpoint_s: float = 0.0

    pages_processed: int = 0
    chunks_generated: int = 0
    embeddings_generated: int = 0
    profile_embeddings_generated: int = 0
    profile_embeddings_reused: int = 0  # saved earlier or copied from the replaced version
    cache_hits: int = 0
    cache_misses: int = 0
    cache_lookup_s: float = 0.0
    segments_processed: int = 0

    _start_pc: float = field(default_factory=time.perf_counter)
    _total_s: Optional[float] = None
    _peak_rss_mb: Optional[float] = None
    _cpu_start: Optional[float] = None
    _cpu_percent: Optional[float] = None
    _finalized: bool = False

    def __post_init__(self) -> None:
        self.sample_memory()
        if psutil is not None:
            try:
                proc = psutil.Process(os.getpid())
                times = proc.cpu_times()
                self._cpu_start = float(times.user + times.system)
            except Exception:
                self._cpu_start = None

    def sample_memory(self) -> None:
        rss = _process_rss_mb()
        if rss is not None and (self._peak_rss_mb is None or rss > self._peak_rss_mb):
            self._peak_rss_mb = rss

    def add_stage(self, stage: str, elapsed_s: float) -> None:
        if elapsed_s < 0:
            return
        if hasattr(self, stage):
            setattr(self, stage, getattr(self, stage) + elapsed_s)

    def inc_pdf_open(self, count: int = 1) -> None:
        self.pdf_open_count += count

    @contextmanager
    def measure(self, stage: str) -> Iterator[None]:
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.add_stage(stage, time.perf_counter() - t0)

    def log_segment(self, first_page: int, last_page: int, chunks_count: int) -> None:
        self.segments_processed += 1
        self.sample_memory()
        if not getattr(settings, "INGESTION_PERF_LOG_SEGMENTS", False):
            return
        logger.info(
            "INGESTION_SEGMENT_PERF %s",
            json.dumps({
                "pipeline": self.pipeline,
                "task_id": self.task_id,
                "document_ref": self.document_ref,
                "segment": self.segments_processed,
                "first_page": first_page,
                "last_page": last_page,
                "chunks": chunks_count,
                "rss_mb": _process_rss_mb(),
            }, sort_keys=True),
        )

    def finalize(self, status: str) -> Dict[str, Any]:
        if self._finalized:
            return self.to_dict()
        self._finalized = True
        self.status = status
        total_s = max(0.0, time.perf_counter() - self._start_pc)
        self._total_s = total_s
        self.sample_memory()

        if psutil is not None and self._cpu_start is not None and total_s > 0:
            try:
                proc = psutil.Process(os.getpid())
                times = proc.cpu_times()
                cpu_delta = max(0.0, float(times.user + times.system) - self._cpu_start)
                self._cpu_percent = round((cpu_delta / total_s) * 100.0, 2)
            except Exception:
                self._cpu_percent = None

        summary = self.to_dict()
        logger.info("INGESTION_PERF %s", json.dumps(summary, sort_keys=True))
        _emit_to_sinks(summary)
        return summary

    def to_dict(self) -> Dict[str, Any]:
        total_s = self._total_s if self._total_s is not None else max(0.0, time.perf_counter() - self._start_pc)
        chunks_per_sec = round(self.chunks_generated / self.chunking_s, 2) if self.chunking_s > 0 else 0.0
        embeddings_per_sec = (
            round(self.embeddings_generated / self.embedding_s, 2)
            if self.embeddings_enabled and self.embedding_s > 0
            else 0.0
        )
        profile_embeddings_per_sec = (
            round(self.profile_embeddings_generated / self.profile_embedding_s, 2)
            if self.profile_embedding_s > 0
            else 0.0
        )
        worker_util_pct = (
            round((self.worker_active_slots / max(1, self.worker_concurrency)) * 100.0, 2)
            if self.worker_concurrency > 0
            else 0.0
        )
        total_cache_lookups = self.cache_hits + self.cache_misses
        cache_hit_pct = (
            round((self.cache_hits / total_cache_lookups) * 100.0, 2)
            if total_cache_lookups > 0
            else 0.0
        )
        return {
            "pipeline": self.pipeline,
            "task_id": self.task_id,
            "document_ref": self.document_ref,
            "status": self.status,
            "embeddings_enabled": self.embeddings_enabled,
            "pages_processed": self.pages_processed,
            "chunks_generated": self.chunks_generated,
            "embeddings_generated": self.embeddings_generated,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "cache_hit_pct": cache_hit_pct,
            "cache_lookup_s": round(self.cache_lookup_s, 6),
            "segments_processed": self.segments_processed,
            "pdf_open_count": self.pdf_open_count,
            "pdf_open_init_s": round(self.pdf_open_init_s, 6),
            "page_extraction_s": round(self.page_extraction_s, 6),
            "text_preprocessing_s": round(self.text_preprocessing_s, 6),
            "metadata_calc_s": round(self.metadata_calc_s, 6),
            "chunking_s": round(self.chunking_s, 6),
            "embedding_s": round(self.embedding_s, 6),
            "embedding_lock_wait_s": round(self.embedding_lock_wait_s, 6),
            "profile_embedding_s": round(self.profile_embedding_s, 6),
            "profile_embedding_lock_wait_s": round(self.profile_embedding_lock_wait_s, 6),
            "profile_embeddings_generated": self.profile_embeddings_generated,
            "profile_embeddings_reused": self.profile_embeddings_reused,
            "profile_embeddings_per_sec": profile_embeddings_per_sec,
            "db_staging_s": round(self.db_staging_s, 6),
            "db_insert_commit_s": round(self.db_insert_commit_s, 6),
            "queue_wait_s": round(self.queue_wait_s, 6),
            "resource_wait_s": round(self.resource_wait_s, 6),
            "checkpoint_s": round(self.checkpoint_s, 6),
            "total_s": round(total_s, 6),
            "chunks_per_sec": chunks_per_sec,
            "embeddings_per_sec": embeddings_per_sec,
            "cpu_percent": self._cpu_percent,
            "peak_rss_mb": self._peak_rss_mb,
            "available_ram_mb": _available_ram_mb(),
            "worker_concurrency": self.worker_concurrency,
            "worker_active_slots": self.worker_active_slots,
            "worker_utilization_pct": worker_util_pct,
        }


def get_active_tracker() -> Optional[IngestionPerfTracker]:
    if not is_perf_enabled():
        return None
    return getattr(_THREAD_LOCAL, "tracker", None)


@contextmanager
def bind_tracker(tracker: Optional[IngestionPerfTracker]) -> Iterator[Optional[IngestionPerfTracker]]:
    if tracker is None or not is_perf_enabled():
        yield None
        return
    prev = getattr(_THREAD_LOCAL, "tracker", None)
    _THREAD_LOCAL.tracker = tracker
    try:
        yield tracker
    finally:
        _THREAD_LOCAL.tracker = prev


@contextmanager
def measure_active(stage: str) -> Iterator[None]:
    tracker = get_active_tracker()
    if tracker is None:
        yield
        return
    t0 = time.perf_counter()
    try:
        yield
    finally:
        tracker.add_stage(stage, time.perf_counter() - t0)


def record_pdf_open(init_seconds: float) -> None:
    tracker = get_active_tracker()
    if tracker is not None:
        tracker.inc_pdf_open(1)
        tracker.add_stage("pdf_open_init_s", init_seconds)
