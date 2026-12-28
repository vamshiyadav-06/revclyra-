"""Background worker that converts generated Word documents to their PDF preview.

Registration (generated_documents.register_files) only marks a row ``pending`` and enqueues its id; this worker
converts on its own daemon thread, so a chat request never waits for LibreOffice. It follows the pattern of the
knowledge classification worker: an in-process queue, a fresh database session per attempt, retries with
exponential backoff, and a final ``failed`` state with a user-safe code.

The database row is the source of truth, which keeps the work across restarts and processes:
- a claim is one conditional UPDATE (pending and due, or processing with an expired lease), so two workers never
  convert the same document;
- ``recover()`` at startup re-queues rows left pending or processing by a stopped process;
- work folders a killed conversion left in the temp directory are removed at startup and before each attempt,
  once older than the longest possible conversion;
- one conversion runs at a time per process (LibreOffice is memory hungry).

Logs carry an id prefix and an error code only.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from sqlalchemy import and_, or_, update

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.models.generated_document import (
    PREVIEW_FAILED, PREVIEW_PENDING, PREVIEW_PROCESSING, PREVIEW_READY, GeneratedDocument,
)
from backend.app.services import document_generator, document_preview

logger = logging.getLogger(__name__)

LEASE_GRACE_SECONDS = 60


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DocumentPreviewWorker:
    def __init__(self, session_factory: Callable[[], object] = SessionLocal, autostart: Optional[bool] = None,
                 convert: Optional[Callable] = None):
        self._session_factory = session_factory
        self._autostart = autostart
        self._convert = convert
        self._queue: deque = deque()
        self._queued: set = set()
        self._busy = False
        self._stopping = False
        self._cond = threading.Condition()
        self._thread: Optional[threading.Thread] = None
        self._timers: set = set()

    # ------------------------------------------------------------ queueing

    def _autostart_enabled(self) -> bool:
        if self._autostart is not None:
            return self._autostart
        return settings.DOCUMENT_PREVIEW_ENABLED and settings.DOCUMENT_PREVIEW_WORKER_ENABLED

    def enqueue(self, file_id: str, delay: float = 0.0) -> bool:
        if not file_id:
            return False
        if delay > 0:
            timer = threading.Timer(delay, self._timer_fired, args=(file_id,))
            timer.daemon = True
            with self._cond:
                if self._stopping:
                    return False
                self._timers.add(timer)
            timer.start()
            return True
        with self._cond:
            if self._stopping or file_id in self._queued:
                return False
            self._queued.add(file_id)
            self._queue.append(file_id)
            self._cond.notify()
        self._ensure_thread()
        return True

    def _timer_fired(self, file_id: str) -> None:
        with self._cond:
            self._timers = {timer for timer in self._timers if timer.is_alive() and timer is not threading.current_thread()}
        self.enqueue(file_id)

    def pending_count(self) -> int:
        with self._cond:
            return len(self._queue) + (1 if self._busy else 0)

    def recover(self) -> int:
        """Queue rows a stopped process left pending or processing (startup and tests)."""
        db = self._session_factory()
        try:
            rows = (
                db.query(GeneratedDocument.id, GeneratedDocument.preview_status, GeneratedDocument.preview_next_attempt_at,
                         GeneratedDocument.preview_lease_until)
                .filter(GeneratedDocument.preview_status.in_((PREVIEW_PENDING, PREVIEW_PROCESSING)))
                .all()
            )
        finally:
            self._close(db)
        now = _now()
        for file_id, status, next_at, lease_until in rows:
            due = next_at if status == PREVIEW_PENDING else lease_until
            delay = max(0.0, (due - now).total_seconds()) if due else 0.0
            self.enqueue(file_id, delay=delay + (0.5 if status == PREVIEW_PROCESSING and delay else 0.0))
        return len(rows)

    # ------------------------------------------------------------ thread

    def _ensure_thread(self) -> None:
        if not self._autostart_enabled():
            return
        with self._cond:
            if self._stopping:
                return
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="document-preview", daemon=True)
                self._thread.start()

    def start(self) -> None:
        """Start the thread and pick up work left by a previous process (called from the app lifespan)."""
        with self._cond:
            self._stopping = False
        if not self._autostart_enabled():
            return
        self._ensure_thread()
        threading.Thread(target=self._safe_recover, name="document-preview-recover", daemon=True).start()

    @staticmethod
    def _sweep_work_dirs() -> None:
        """Remove work folders of conversions a killed process abandoned (at startup and before each attempt;
        a folder is only touched once it is older than the longest possible conversion, so never a live one)."""
        try:
            swept = document_preview.sweep_stale_work_dirs(
                max(10, settings.DOCUMENT_PREVIEW_TIMEOUT_SECONDS) + LEASE_GRACE_SECONDS)
            if swept:
                logger.info("Document previews: removed %d work folder(s) left by an interrupted conversion", swept)
        except Exception as exc:
            logger.warning("Document previews: work folder cleanup failed (%s)", type(exc).__name__)

    def _safe_recover(self) -> None:
        self._sweep_work_dirs()
        try:
            count = self.recover()
            if count:
                logger.info("Document previews: %d queued from a previous run", count)
        except Exception as exc:
            logger.warning("Document previews: recovery failed (%s)", type(exc).__name__)

    def stop(self, timeout: float = 5.0) -> None:
        """Stop taking work; a running conversion finishes or is left to its lease (picked up next start)."""
        with self._cond:
            self._stopping = True
            timers, self._timers = list(self._timers), set()
            self._queue.clear()
            self._queued.clear()
            self._cond.notify_all()
            thread = self._thread
        for timer in timers:
            timer.cancel()
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def _take(self, block: bool) -> Optional[str]:
        with self._cond:
            while not self._queue:
                self._cond.notify_all()
                if not block or self._stopping:
                    return None
                self._cond.wait()
            file_id = self._queue.popleft()
            self._queued.discard(file_id)
            self._busy = True
            return file_id

    def _done(self) -> None:
        with self._cond:
            self._busy = False
            self._cond.notify_all()

    def _loop(self) -> None:
        while True:
            file_id = self._take(block=True)
            if file_id is None:
                return
            try:
                self.process(file_id)
            except Exception as exc:  # never let the thread die
                logger.warning("Document preview %s: unexpected failure (%s)", file_id[:8], type(exc).__name__)
            finally:
                self._done()

    def run_until_idle(self) -> None:
        """Process the queue in the calling thread (tests and scripts)."""
        while True:
            file_id = self._take(block=False)
            if file_id is None:
                return
            try:
                self.process(file_id)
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

    # ------------------------------------------------------------ one conversion

    def _convert_fn(self):
        return self._convert or document_preview.convert_to_pdf

    def _claim(self, db, file_id: str) -> Optional[GeneratedDocument]:
        now = _now()
        lease = now + timedelta(seconds=max(10, settings.DOCUMENT_PREVIEW_TIMEOUT_SECONDS) + LEASE_GRACE_SECONDS)
        table = GeneratedDocument.__table__
        result = db.execute(
            update(table)
            .where(table.c.id == file_id)
            .where(or_(
                and_(table.c.preview_status == PREVIEW_PENDING,
                     or_(table.c.preview_next_attempt_at.is_(None), table.c.preview_next_attempt_at <= now)),
                and_(table.c.preview_status == PREVIEW_PROCESSING,
                     or_(table.c.preview_lease_until.is_(None), table.c.preview_lease_until < now)),
            ))
            .values(preview_status=PREVIEW_PROCESSING, preview_lease_until=lease,
                    preview_attempts=table.c.preview_attempts + 1, updated_at=now)
        )
        db.commit()
        if result.rowcount != 1:
            return None
        return db.get(GeneratedDocument, file_id, populate_existing=True)

    def _requeue_if_not_due(self, db, file_id: str) -> None:
        """A pending row whose backoff has not elapsed yet: come back when it is due."""
        row = db.get(GeneratedDocument, file_id, populate_existing=True)
        if row is None or row.preview_status != PREVIEW_PENDING or row.preview_next_attempt_at is None:
            return
        delay = (row.preview_next_attempt_at - _now()).total_seconds()
        if delay > 0:
            self.enqueue(file_id, delay=delay)

    def process(self, file_id: str) -> Optional[str]:
        """One conversion attempt; returns the resulting preview status (None when the row was not claimed)."""
        db = self._session_factory()
        try:
            row = self._claim(db, file_id)
            if row is None:
                self._requeue_if_not_due(db, file_id)
                return None
            attempts = row.preview_attempts or 1
            self._sweep_work_dirs()
            found = document_generator.load_file(row.user_id, row.id)
            try:
                if found is None:
                    raise document_preview.PreviewError(document_preview.SOURCE_MISSING, retryable=False)
                result = self._convert_fn()(found[0], row.file_format)
                document_preview.store_preview(row.id, result.data)
            except document_preview.PreviewError as exc:
                return self._failed(db, row, exc.code, exc.retryable, attempts)
            except Exception as exc:
                logger.warning("Document preview %s: conversion raised %s", file_id[:8], type(exc).__name__)
                return self._failed(db, row, document_preview.CONVERSION_FAILED, True, attempts)
            row.preview_status = PREVIEW_READY
            row.preview_page_count = result.page_count
            row.preview_size_bytes = len(result.data)
            row.preview_error = None
            row.preview_lease_until = None
            row.preview_next_attempt_at = None
            db.commit()
            logger.info("Document preview %s ready (%d pages)", file_id[:8], result.page_count)
            return PREVIEW_READY
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
            raise
        finally:
            self._close(db)

    def _failed(self, db, row: GeneratedDocument, code: str, retryable: bool, attempts: int) -> str:
        row.preview_error = code
        row.preview_lease_until = None
        max_attempts = max(1, settings.DOCUMENT_PREVIEW_MAX_ATTEMPTS)
        if retryable and attempts < max_attempts:
            delay = max(0.0, settings.DOCUMENT_PREVIEW_RETRY_BASE_SECONDS) * (2 ** (attempts - 1))
            row.preview_status = PREVIEW_PENDING
            row.preview_next_attempt_at = _now() + timedelta(seconds=delay)
            db.commit()
            logger.info("Document preview %s: %s, retry %d/%d in %.0f s", row.id[:8], code, attempts + 1, max_attempts, delay)
            self.enqueue(row.id, delay=delay)
            return PREVIEW_PENDING
        row.preview_status = PREVIEW_FAILED
        row.preview_next_attempt_at = None
        db.commit()
        document_preview.delete_preview(row.id)
        logger.warning("Document preview %s failed (%s) after %d attempt(s)", row.id[:8], code, attempts)
        return PREVIEW_FAILED

    @staticmethod
    def _close(db) -> None:
        for step in ("close",):
            try:
                getattr(db, step)()
            except Exception:
                pass


preview_worker = DocumentPreviewWorker()
