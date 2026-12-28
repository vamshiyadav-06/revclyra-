"""Ingestion worker: consumes the PostgreSQL queue with controlled concurrency and resource-aware throttling.

Run modes (INGESTION_WORKER_MODE):
  embedded  the API process starts one worker at startup (development default; Process all works out of the box);
  external  a separate process consumes the queue (production: the ingest-worker service). Start it with
            `python -m backend.app.ingestion.worker`. Several may run at once; row locks keep them apart;
  off       nothing consumes the queue in this process (tests; or an API container next to external workers).

Balancing: each worker runs INGESTION_MAX_CONCURRENCY slots. One heavy slot takes the oldest task whose estimated
cost reaches INGESTION_HEAVY_TASK_COST; the other slots take light tasks smallest-first, so a large document never
blocks the rest. When memory is low or the CPU is saturated only the first slot keeps working (progress continues,
load does not grow), and in embedded mode segments wait briefly while chat answers are running.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
import uuid
from typing import Callable, List, Optional

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.ingestion import task_queue as q
from backend.app.ingestion import resources
from backend.app.ingestion.executor import TaskContext, run_task

logger = logging.getLogger("ingestion.worker")

IDLE_POLL_MAX_SECONDS = 15.0
HEARTBEAT_SECONDS = 10.0
RESOURCE_WAIT_MAX_SECONDS = 120.0


def _refresh_retrieval_index() -> None:
    from backend.app.services.retrieval_service import retrieval_service
    retrieval_service.schedule_index_refresh()


class IngestionWorker:
    def __init__(
        self,
        mode: str = "embedded",
        concurrency: Optional[int] = None,
        session_factory: Callable = SessionLocal,
        on_index_changed: Optional[Callable[[], None]] = None,
    ):
        self.mode = mode
        self.concurrency = max(1, int(concurrency or settings.INGESTION_MAX_CONCURRENCY))
        self.session_factory = session_factory
        self.worker_id = f"{socket.gethostname()[:80]}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self._on_index_changed = on_index_changed or (_refresh_retrieval_index if mode == "embedded" else (lambda: None))
        self._stop = threading.Event()
        self._wake = threading.Condition()
        self._heavy_permit = threading.Semaphore(1)
        self._threads: List[threading.Thread] = []
        self._active = 0
        self._active_lock = threading.Lock()
        self._throttle: Optional[str] = None

    # ------------------------------------------------------------------ lifecycle

    @property
    def running(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    def start(self) -> None:
        if self.running:
            return
        from backend.app.services.embedding_service import embedding_service
        applied_threads = embedding_service.configure_worker_torch_threads(self.mode)
        if applied_threads is not None:
            logger.info("Configured ingestion PyTorch threads=%d (mode=%s)", applied_threads, self.mode)
        self._stop.clear()
        self._threads = [
            threading.Thread(target=self._slot_loop, args=(slot,), daemon=True, name=f"IngestionSlot-{slot}")
            for slot in range(self.concurrency)
        ]
        self._threads.append(threading.Thread(target=self._heartbeat_loop, daemon=True, name="IngestionHeartbeat"))
        for thread in self._threads:
            thread.start()
        logger.info("Ingestion worker %s started (%s mode, %d slots)", self.worker_id, self.mode, self.concurrency)

    def stop(self, timeout: float = 20.0) -> None:
        """Running tasks stop at their next segment boundary and go back to the queue with their checkpoint."""
        self._stop.set()
        self.wake()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        try:
            # Anything still running (a segment longer than the timeout) goes back to the queue now, with its
            # checkpoint and without using an attempt; the thread loses its lease and writes nothing more.
            with self.session_factory() as db:
                released = q.release_owned_tasks(db, self.worker_id)
            if released:
                logger.info("Returned %d running task(s) to the queue at shutdown", released)
        except Exception as err:
            logger.warning("Could not return running tasks to the queue (%s)", type(err).__name__)
        try:
            with self.session_factory() as db:
                q.remove_worker(db, self.worker_id)
        except Exception as err:
            logger.warning("Could not remove worker heartbeat (%s)", type(err).__name__)
        logger.info("Ingestion worker %s stopped", self.worker_id)

    def wake(self) -> None:
        with self._wake:
            self._wake.notify_all()

    def _sleep(self, seconds: float) -> None:
        with self._wake:
            self._wake.wait(timeout=seconds)

    # ------------------------------------------------------------------ loops

    def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            try:
                with self.session_factory() as db:
                    with getattr(self, "_throttle_lock", threading.Lock()):
                        throttle_val = self._throttle
                    q.heartbeat_worker(db, self.worker_id, self.mode, self.concurrency, self._active,
                                       throttle_val, socket.gethostname(), os.getpid())
            except Exception as err:
                logger.warning("Ingestion heartbeat failed (%s)", type(err).__name__)
            self._stop.wait(HEARTBEAT_SECONDS)

    def _resource_block(self, slot: int) -> Optional[str]:
        """A reason this slot must not start more work now. Slot 0 is never blocked by memory or CPU."""
        reason = resources.throttle_reason(embedded=self.mode == "embedded")
        if not hasattr(self, "_throttle_lock"):
            self._throttle_lock = threading.Lock()
        with self._throttle_lock:
            if reason in (resources.LOW_MEMORY, resources.HIGH_CPU) and slot > 0:
                self._throttle = reason
                return reason
            if reason is None or slot > 0:
                self._throttle = reason
        return None

    def _yield_to_chat(self) -> bool:
        if self.mode != "embedded" or not settings.INGESTION_YIELD_TO_CHAT:
            return False
        waited = False
        deadline = time.monotonic() + settings.INGESTION_YIELD_MAX_SECONDS
        while not self._stop.is_set() and time.monotonic() < deadline and resources.active_chat_answers() > 0:
            waited = True
            time.sleep(0.25)
        return waited

    def _slot_loop(self, slot: int) -> None:
        idle_wait = settings.INGESTION_POLL_SECONDS
        while not self._stop.is_set():
            try:
                if self._resource_block(slot):
                    self._sleep(settings.INGESTION_POLL_SECONDS * 2)
                    continue
                task_id, holds_heavy = self._claim()
                if task_id is None:
                    self._sleep(idle_wait)
                    idle_wait = min(IDLE_POLL_MAX_SECONDS, idle_wait * 1.5)
                    continue
                idle_wait = settings.INGESTION_POLL_SECONDS
                try:
                    with self._active_lock:
                        self._active += 1
                    run_task(task_id, self.session_factory, self._context(task_id, slot))
                finally:
                    with self._active_lock:
                        self._active -= 1
                    if holds_heavy:
                        self._heavy_permit.release()
            except Exception as err:
                # A database outage must not kill the slot; it retries after a pause.
                logger.error("Ingestion slot %d error (%s)", slot, type(err).__name__, exc_info=True)
                self._sleep(max(5.0, settings.INGESTION_POLL_SECONDS))

    def _claim(self):
        holds_heavy = self._heavy_permit.acquire(blocking=False)
        try:
            with self.session_factory() as db:
                task_id = q.claim_next_task(db, self.worker_id, heavy=True) if holds_heavy else None
                if task_id is None:
                    if holds_heavy:
                        self._heavy_permit.release()
                        holds_heavy = False
                    task_id = q.claim_next_task(db, self.worker_id, heavy=False)
            return task_id, holds_heavy
        except Exception:
            if holds_heavy:
                self._heavy_permit.release()
            raise

    def _context(self, task_id: str, slot: int) -> TaskContext:
        def check_control() -> Optional[str]:
            if self._stop.is_set():
                return "release"
            with self.session_factory() as db:
                action = q.renew_lease(db, task_id, self.worker_id)
            return None if action == "run" else action

        def wait_for_resources() -> bool:
            waited = self._yield_to_chat()
            max_wait = float(getattr(settings, "INGESTION_RESOURCE_WAIT_MAX_SECONDS", RESOURCE_WAIT_MAX_SECONDS))
            deadline = time.monotonic() + max_wait
            while (not self._stop.is_set() and time.monotonic() < deadline and self._resource_block(slot)):
                waited = True
                self._stop.wait(settings.INGESTION_POLL_SECONDS)
            return waited

        def get_active_slots() -> int:
            with self._active_lock:
                return self._active

        return TaskContext(self.worker_id, check_control=check_control, wait_for_resources=wait_for_resources,
                           on_index_changed=self._on_index_changed,
                           worker_concurrency=self.concurrency, worker_active_slots=get_active_slots)


def drain_job_inline(job_id: str, session_factory: Callable = SessionLocal,
                     on_index_changed: Optional[Callable[[], None]] = None, max_tasks: int = 100_000) -> int:
    """Processes every task of one job in the calling thread, retrying failures immediately.

    Used by the synchronous pipeline entry point (scripts and tests). Returns the number of task runs.
    """
    worker_id = f"inline:{uuid.uuid4().hex[:8]}"
    runs = 0

    def make_context(task_id: str) -> TaskContext:
        def check_control() -> Optional[str]:
            with session_factory() as db:
                action = q.renew_lease(db, task_id, worker_id)
            return None if action == "run" else action
        return TaskContext(worker_id, check_control=check_control,
                           on_index_changed=on_index_changed or (lambda: None))

    while runs < max_tasks:
        with session_factory() as db:
            task_id = q.claim_next_task(db, worker_id, heavy=None, job_id=job_id)
        if task_id is None:
            break
        run_task(task_id, session_factory, make_context(task_id), retry_now=True)
        runs += 1
    with session_factory() as db:
        q.finish_job_if_done(db, job_id)
    return runs


# ---------------------------------------------------------------------- embedded worker in the API process

_embedded: Optional[IngestionWorker] = None
_embedded_lock = threading.Lock()


def ensure_embedded_worker() -> Optional[IngestionWorker]:
    """Starts the in-process worker when INGESTION_WORKER_MODE is "embedded"; wakes it if it is running."""
    global _embedded
    if settings.INGESTION_WORKER_MODE != "embedded":
        return None
    with _embedded_lock:
        if _embedded is None or not _embedded.running:
            _embedded = IngestionWorker(mode="embedded")
            _embedded.start()
        else:
            _embedded.wake()
        return _embedded


def stop_embedded_worker(timeout: float = 20.0) -> None:
    global _embedded
    with _embedded_lock:
        worker, _embedded = _embedded, None
    if worker is not None:
        worker.stop(timeout)


# ---------------------------------------------------------------------- external worker process

def main() -> int:
    from backend.app.database import check_database_connection, schema_revision_status
    from backend.app.logging_config import setup_logging

    setup_logging()
    check_database_connection()
    current, head = schema_revision_status()
    if current != head:
        logger.critical("Database schema is at %s but the worker needs %s; run the migrations first.", current, head)
        return 2

    worker = IngestionWorker(mode="external")
    stopping = threading.Event()

    def request_stop(signum, _frame):
        logger.info("Signal %s received; stopping after the current segments.", signum)
        stopping.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, request_stop)
        except (ValueError, OSError):
            pass
    worker.start()
    # GitHub knowledge ingestion crawls where documents are processed (idle unless an admin started a job).
    from backend.app.services.github_ingest import runner as github_runner
    github_runner.ensure_running()
    try:
        while not stopping.is_set():
            stopping.wait(1.0)
    finally:
        github_runner.stop(10.0)
        worker.stop(timeout=max(5.0, settings.SHUTDOWN_DRAIN_SECONDS))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
