"""Bounded, prioritised embedding inference for one loaded model.

One worker thread owns each model, so the encoder is never used concurrently (the previous per-process lock
gave the same guarantee but no admission control, no deadline and no batching). Requests wait in two bounded
queues:

* interactive (query embeddings for chat, RFP and memory recall): served first. Requests that are queued
  together are encoded as one batch, so concurrent questions share a forward pass instead of queueing one by
  one behind the lock (audit H-1). A full queue rejects immediately (`EmbeddingOverloaded`); a request that is
  still queued at its deadline fails with `EmbeddingTimeout` and is never encoded.
* bulk (document embeddings for ingestion and backfill): encoded in small slices; between slices the worker
  serves any waiting interactive request, so bulk work cannot starve questions. Bulk submitters block for
  queue space (back-pressure) up to their own deadline.

The worker is a daemon thread started on first use. `shutdown()` stops admission, fails waiting requests with
`EmbeddingUnavailable` and joins the worker.
"""
from __future__ import annotations

import collections
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict, List, Optional

import numpy as np

from backend.app.observability.metrics import record_embedding_encode, record_embedding_timeout

logger = logging.getLogger(__name__)

INTERACTIVE = "interactive"
BULK = "bulk"


class EmbeddingUnavailable(RuntimeError):
    """The embedding runtime cannot serve requests (shut down or failed)."""


class EmbeddingOverloaded(EmbeddingUnavailable):
    """Admission refused: the bounded queue is full. Callers should report "busy, retry shortly"."""


class EmbeddingTimeout(EmbeddingUnavailable):
    """The request reached its deadline before it was encoded."""


@dataclass
class SchedulerConfig:
    max_interactive_queue: int = 32
    max_bulk_queue: int = 8
    max_interactive_batch: int = 16
    bulk_slice: int = 4
    interactive_timeout_s: float = 15.0
    bulk_timeout_s: float = 900.0
    # Interactive texts encoded together are capped by total characters so one long batch cannot blow up
    # activation memory (BGE-M3 accepts 8192 tokens per text).
    max_batch_chars: int = 24000


@dataclass
class _Request:
    texts: List[str]
    priority: str
    deadline: float
    enqueued: float = field(default_factory=time.monotonic)
    done: threading.Event = field(default_factory=threading.Event)
    result: Optional[np.ndarray] = None
    error: Optional[BaseException] = None
    cancelled: bool = False
    # Bulk requests are encoded slice by slice; finished slices accumulate here.
    parts: List[np.ndarray] = field(default_factory=list)
    offset: int = 0
    started: Optional[float] = None


class _Stats:
    """Thread-safe counters plus bounded latency samples for percentiles (no external telemetry)."""

    def __init__(self, window: int = 512):
        self.lock = threading.Lock()
        self.counters: Dict[str, int] = collections.Counter()
        self.encode_ms: Deque[float] = collections.deque(maxlen=window)
        self.wait_ms: Dict[str, Deque[float]] = {
            INTERACTIVE: collections.deque(maxlen=window), BULK: collections.deque(maxlen=window),
        }
        self.batch_sizes: Deque[int] = collections.deque(maxlen=window)
        self.last_error: Optional[str] = None

    def incr(self, name: str, amount: int = 1) -> None:
        with self.lock:
            self.counters[name] += amount

    @staticmethod
    def _pct(samples, q: float) -> Optional[float]:
        if not samples:
            return None
        return round(float(np.percentile(np.fromiter(samples, dtype=np.float64), q)), 2)

    def snapshot(self) -> Dict:
        with self.lock:
            enc = list(self.encode_ms)
            waits = {k: list(v) for k, v in self.wait_ms.items()}
            sizes = list(self.batch_sizes)
            return {
                "counters": dict(self.counters),
                "encode_ms": {"p50": self._pct(enc, 50), "p95": self._pct(enc, 95), "p99": self._pct(enc, 99),
                              "samples": len(enc)},
                "queue_wait_ms": {
                    k: {"p50": self._pct(v, 50), "p95": self._pct(v, 95), "p99": self._pct(v, 99), "samples": len(v)}
                    for k, v in waits.items()
                },
                "batch_size": {"mean": round(float(np.mean(sizes)), 2) if sizes else None,
                               "max": max(sizes) if sizes else None},
                "last_error": self.last_error,
            }


class InferenceScheduler:
    def __init__(self, name: str, encode: Callable[[List[str]], np.ndarray], config: SchedulerConfig):
        self.name = name
        self._encode = encode
        self.config = config
        self._cond = threading.Condition()
        self._interactive: Deque[_Request] = collections.deque()
        self._bulk: Deque[_Request] = collections.deque()
        self._worker: Optional[threading.Thread] = None
        self._closed = False
        self._active = 0
        self.stats = _Stats()

    # ---------------------------------------------------------------- submission
    def submit(self, texts: List[str], priority: str = INTERACTIVE, timeout: Optional[float] = None) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        if priority not in (INTERACTIVE, BULK):
            raise ValueError(f"Unknown embedding priority {priority!r}.")
        limit = timeout if timeout is not None else (
            self.config.interactive_timeout_s if priority == INTERACTIVE else self.config.bulk_timeout_s)
        now = time.monotonic()
        request = _Request(texts=list(texts), priority=priority, deadline=now + max(0.001, float(limit)))
        with self._cond:
            if self._closed:
                raise EmbeddingUnavailable(f"Embedding runtime {self.name} is shut down.")
            if priority == INTERACTIVE:
                if len(self._interactive) >= self.config.max_interactive_queue:
                    self.stats.incr("rejected_interactive")
                    raise EmbeddingOverloaded(f"Embedding queue for {self.name} is full.")
                self._interactive.append(request)
            else:
                # Back-pressure: bulk producers wait for space instead of growing the queue.
                while len(self._bulk) >= self.config.max_bulk_queue and not self._closed:
                    remaining = request.deadline - time.monotonic()
                    if remaining <= 0:
                        self.stats.incr("timeouts_bulk")
                        record_embedding_timeout(self.name, priority)
                        raise EmbeddingTimeout(f"Bulk embedding admission for {self.name} timed out.")
                    self._cond.wait(min(remaining, 1.0))
                if self._closed:
                    raise EmbeddingUnavailable(f"Embedding runtime {self.name} is shut down.")
                self._bulk.append(request)
            self.stats.incr(f"submitted_{priority}")
            self.stats.incr(f"texts_{priority}", len(texts))
            self._ensure_worker()
            self._cond.notify_all()

        remaining = request.deadline - time.monotonic()
        finished = request.done.wait(max(0.0, remaining))
        if not finished:
            with self._cond:
                if not request.done.is_set():
                    request.cancelled = True  # the worker skips it; partial bulk work is discarded
                    self.stats.incr(f"timeouts_{priority}")
                    record_embedding_timeout(self.name, priority)
                    raise EmbeddingTimeout(f"Embedding request for {self.name} exceeded its deadline.")
        if request.error is not None:
            raise request.error
        return request.result

    # ---------------------------------------------------------------- worker
    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run, name=f"embed-{self.name}", daemon=True)
            self._worker.start()

    def _expire(self, queue: Deque[_Request], now: float) -> None:
        keep = collections.deque()
        while queue:
            req = queue.popleft()
            if req.cancelled:
                continue
            if req.deadline <= now:
                req.cancelled = True
                req.error = EmbeddingTimeout(f"Embedding request for {self.name} expired in the queue.")
                self.stats.incr(f"timeouts_{req.priority}")
                record_embedding_timeout(self.name, req.priority)
                req.done.set()
                continue
            keep.append(req)
        queue.extend(keep)

    def _take_batch(self):
        """Called with the condition held. Returns (requests, texts, is_bulk_slice)."""
        now = time.monotonic()
        self._expire(self._interactive, now)
        if self._interactive:
            batch, texts, chars = [], [], 0
            while self._interactive:
                req = self._interactive[0]
                size = sum(len(t) for t in req.texts)
                if batch and (len(texts) + len(req.texts) > self.config.max_interactive_batch
                              or chars + size > self.config.max_batch_chars):
                    break
                self._interactive.popleft()
                batch.append(req)
                texts.extend(req.texts)
                chars += size
            return batch, texts, False
        self._expire(self._bulk, now)
        if self._bulk:
            req = self._bulk[0]
            end = min(len(req.texts), req.offset + max(1, self.config.bulk_slice))
            return [req], req.texts[req.offset:end], True
        return [], [], False

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._closed and not self._interactive and not self._bulk:
                    self._cond.wait(5.0)
                if self._closed and not self._interactive and not self._bulk:
                    return
                batch, texts, bulk_slice = self._take_batch()
                if not batch:
                    continue
                self._active = len(texts)
                self._cond.notify_all()  # bulk producers may now have queue space
            started = time.monotonic()
            for req in batch:
                if req.started is None:
                    req.started = started
                    self.stats.wait_ms[req.priority].append((started - req.enqueued) * 1000.0)
            try:
                vectors = np.asarray(self._encode(texts), dtype=np.float32)
                if vectors.ndim != 2 or vectors.shape[0] != len(texts):
                    raise ValueError(f"Encoder returned shape {vectors.shape} for {len(texts)} texts.")
                error = None
            except BaseException as exc:  # delivered to every caller in the batch
                vectors, error = None, exc
                self.stats.last_error = type(exc).__name__
                self.stats.incr("failures")
            elapsed = (time.monotonic() - started) * 1000.0
            record_embedding_encode(self.name, elapsed / 1000)
            self.stats.encode_ms.append(elapsed)
            self.stats.batch_sizes.append(len(texts))
            self.stats.incr("batches")
            with self._cond:
                self._active = 0
                if bulk_slice:
                    req = batch[0]
                    if error is not None or req.cancelled:
                        if self._bulk and self._bulk[0] is req:
                            self._bulk.popleft()
                        if not req.cancelled:
                            req.error = error
                            req.done.set()
                    else:
                        req.parts.append(vectors)
                        req.offset += len(texts)
                        if req.offset >= len(req.texts):
                            if self._bulk and self._bulk[0] is req:
                                self._bulk.popleft()
                            req.result = np.concatenate(req.parts, axis=0)
                            req.parts = []
                            self.stats.incr("completed_bulk")
                            req.done.set()
                else:
                    position = 0
                    for req in batch:
                        count = len(req.texts)
                        if error is not None:
                            req.error = error
                        else:
                            req.result = vectors[position:position + count]
                            self.stats.incr("completed_interactive")
                        position += count
                        req.done.set()
                self._cond.notify_all()

    # ---------------------------------------------------------------- lifecycle / status
    def depth(self) -> Dict[str, int]:
        with self._cond:
            return {INTERACTIVE: len(self._interactive), BULK: len(self._bulk), "active_texts": self._active}

    def shutdown(self, timeout: float = 5.0) -> None:
        with self._cond:
            self._closed = True
            for queue in (self._interactive, self._bulk):
                while queue:
                    req = queue.popleft()
                    if not req.done.is_set():
                        req.error = EmbeddingUnavailable(f"Embedding runtime {self.name} is shutting down.")
                        req.done.set()
            self._cond.notify_all()
            worker = self._worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout)

    def status(self) -> Dict:
        return {"name": self.name, "closed": self._closed, "queue": self.depth(),
                "config": {
                    "max_interactive_queue": self.config.max_interactive_queue,
                    "max_bulk_queue": self.config.max_bulk_queue,
                    "max_interactive_batch": self.config.max_interactive_batch,
                    "bulk_slice": self.config.bulk_slice,
                    "interactive_timeout_s": self.config.interactive_timeout_s,
                    "bulk_timeout_s": self.config.bulk_timeout_s,
                },
                **self.stats.snapshot()}
