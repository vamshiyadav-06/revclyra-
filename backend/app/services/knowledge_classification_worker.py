"""Background worker that files documents into BRIM folders (spec §10.5).

The document-processing pipeline and the BRIM read endpoints only *enqueue* a document id; this worker does the
classification on its own daemon thread, with a fresh database session per attempt (an isolated transaction),
up to MAX_ATTEMPTS attempts with backoff, and finally records the failure type on the document's folder row.
Per-document advisory locks in the service protect against concurrent jobs, including other processes.

Logs carry an id prefix and an exception type only.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Callable, Iterable, Optional, Sequence

from backend.app.database import SessionLocal

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
DEFAULT_BACKOFF = (1.0, 4.0)  # waits before attempts 2 and 3
LOCK_RETRY_DELAY = 2.0  # another job/process held the document's lock: try again after this
MAX_LOCK_RETRIES = 5


class FullRunActive(RuntimeError):
    """A 'Reclassify all' run is still in progress."""


class ClassificationWorker:
    def __init__(
        self,
        session_factory: Callable[[], object] = SessionLocal,
        backoff: Sequence[float] = DEFAULT_BACKOFF,
        autostart: bool = True,
        classify: Optional[Callable] = None,
        mark_failed: Optional[Callable] = None,
    ):
        self._session_factory = session_factory
        self._backoff = tuple(backoff)
        self._autostart = autostart
        self._classify = classify
        self._mark_failed = mark_failed
        self._queue: deque = deque()
        self._queued: set = set()
        self._busy = False
        self._full_run = False
        self._cond = threading.Condition()
        self._thread: Optional[threading.Thread] = None
        self._lock_retry_delay = LOCK_RETRY_DELAY
        self._lock_retries: dict = {}

    # ------------------------------------------------------------ queueing

    def enqueue(self, document_id: str) -> bool:
        with self._cond:
            added = self._add(document_id)
            if added:
                self._cond.notify()
        self._ensure_thread()
        return added

    def enqueue_many(self, document_ids: Iterable[str]) -> int:
        with self._cond:
            added = sum(1 for d in document_ids if self._add(d))
            if added:
                self._cond.notify()
        self._ensure_thread()
        return added

    def start_full_run(self, document_ids: Iterable[str]) -> int:
        """Queues every document for a 'Reclassify all' run; refuses while one is still running."""
        with self._cond:
            if self._full_run:
                raise FullRunActive()
            ids = list(document_ids)
            for d in ids:
                self._add(d)
            self._full_run = bool(self._queue) or self._busy
            self._cond.notify()
        self._ensure_thread()
        return len(ids)

    @property
    def full_run_active(self) -> bool:
        with self._cond:
            return self._full_run

    def pending_count(self) -> int:
        with self._cond:
            return len(self._queue) + (1 if self._busy else 0)

    def _add(self, document_id: str) -> bool:
        if not document_id or document_id in self._queued:
            return False
        self._queued.add(document_id)
        self._queue.append(document_id)
        return True

    # ------------------------------------------------------------ processing

    def _ensure_thread(self) -> None:
        if not self._autostart:
            return
        with self._cond:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="brim-classifier", daemon=True)
                self._thread.start()

    def _take(self, block: bool) -> Optional[str]:
        with self._cond:
            while not self._queue:
                if self._full_run and not self._busy:
                    self._full_run = False
                self._cond.notify_all()
                if not block:
                    return None
                self._cond.wait()
            document_id = self._queue.popleft()
            self._queued.discard(document_id)
            self._busy = True
            return document_id

    def _done(self) -> None:
        with self._cond:
            self._busy = False
            if not self._queue:
                self._full_run = False
            self._cond.notify_all()

    def _loop(self) -> None:
        while True:
            document_id = self._take(block=True)
            try:
                self._process(document_id)
            finally:
                self._done()

    def run_until_idle(self) -> None:
        """Processes the queue in the calling thread (tests and scripts)."""
        while True:
            document_id = self._take(block=False)
            if document_id is None:
                return
            try:
                self._process(document_id)
            finally:
                self._done()

    def wait_idle(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._queue or self._busy:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            return True

    def _classify_fn(self):
        if self._classify is not None:
            return self._classify
        from backend.app.services import knowledge_classification_service as svc
        return svc.classify_document

    def _mark_failed_fn(self):
        if self._mark_failed is not None:
            return self._mark_failed
        from backend.app.services import knowledge_classification_service as svc
        return svc.mark_failed

    def _retry_locked(self, document_id: str) -> None:
        """Another job or process holds the document's lock: queue it again instead of dropping it (review M1)."""
        tries = self._lock_retries.get(document_id, 0) + 1
        if tries > MAX_LOCK_RETRIES:
            self._lock_retries.pop(document_id, None)
            logger.info("BRIM classification document_ref=%s left to the lock holder", str(document_id)[:8])
            return
        self._lock_retries[document_id] = tries
        if self._lock_retry_delay <= 0:
            with self._cond:
                self._add(document_id)
            return
        timer = threading.Timer(self._lock_retry_delay, self.enqueue, args=(document_id,))
        timer.daemon = True
        timer.start()

    @staticmethod
    def _close(db) -> None:
        if db is None:
            return
        for step in ("rollback", "close"):
            try:
                getattr(db, step)()
            except Exception:
                pass

    def _process(self, document_id: str) -> None:
        from backend.app.services.knowledge_classification_service import LOCKED

        error_type = "Exception"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            db = None
            try:
                db = self._session_factory()
                result = self._classify_fn()(db, document_id)
                if result is LOCKED:
                    self._retry_locked(document_id)
                else:
                    self._lock_retries.pop(document_id, None)
                return
            except Exception as exc:
                error_type = type(exc).__name__
                logger.warning("BRIM classification document_ref=%s attempt %d/%d failed (%s)",
                               str(document_id)[:8], attempt, MAX_ATTEMPTS, error_type)
            finally:
                self._close(db)
            if attempt < MAX_ATTEMPTS:
                delay = self._backoff[min(attempt - 1, len(self._backoff) - 1)] if self._backoff else 0.0
                if delay > 0:
                    time.sleep(delay)

        db = None
        try:
            db = self._session_factory()
            self._mark_failed_fn()(db, document_id, error_type, MAX_ATTEMPTS)
        except Exception as exc:
            logger.error("BRIM classification document_ref=%s could not record failure (%s)",
                         str(document_id)[:8], type(exc).__name__)
        finally:
            self._close(db)


classification_worker = ClassificationWorker()
