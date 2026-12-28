"""PostgreSQL-backed ingestion queue: jobs, task claiming with leases, retries, pause/resume/cancel, progress.

All state lives in the database, so the queue survives restarts and can be consumed by the embedded worker in the
API process or by any number of external worker processes. Workers claim tasks with SELECT ... FOR UPDATE SKIP
LOCKED and hold a lease they renew after every page segment; an expired lease lets another worker take the task
over from its last checkpoint. Timestamps are naive UTC computed in Python, never the database clock.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.models.ingestion import (
    JOB_ACTIVE_STATES, JOB_CANCELLED, JOB_COMPLETED, JOB_PAUSED, JOB_RUNNING,
    TASK_CANCELLED, TASK_COMPLETED, TASK_FAILED, TASK_OPEN_STATES, TASK_QUEUED, TASK_RETRY_WAIT, TASK_RUNNING,
    TASK_SKIPPED, IngestionJob, IngestionStagedChunk, IngestionTask, IngestionWorkerHeartbeat, utcnow,
)

logger = logging.getLogger("ingestion.queue")

GENERIC_FAILURE = "DOCUMENT_PROCESSING_FAILED"
OCR_TYPES = {"png", "jpg", "jpeg", "webp", "bmp", "tiff", "tif", "gif"}
OFFICE_TYPES = {"docx", "pptx", "xlsx", "xlsm", "odt", "odp", "ods", "rtf", "zip"}
WORKER_STALE_SECONDS = 60
DEAD_WORKER_MIN_SECONDS = 30  # three missed heartbeats at least, whatever the setting says


def _fresh(db: Session, model, key, lock: bool = False):
    """Reads the row from the database even if this session already holds it (workers keep one session per task,
    and job status changes made by the API must be seen)."""
    return db.get(model, key, with_for_update=lock or None, populate_existing=True)


# ----------------------------------------------------------------------------- scheduling

def estimate_cost(document: Document) -> int:
    """Relative processing cost (1 = a small text file) from size, known page count and content complexity.

    Image files need OCR and PDFs need page extraction, so they weigh more per megabyte than plain text. The
    scheduler runs light tasks smallest-first and gives tasks at or above INGESTION_HEAVY_TASK_COST their own
    single slot, so one huge document never blocks the rest and two never run at once.
    """
    size_mb = max(0.0, (document.file_size_bytes or 0) / (1024 * 1024))
    file_type = (document.file_type or Path(document.filename or "").suffix.lstrip(".")).lower()
    if file_type in OCR_TYPES:
        per_mb, base = 8.0, 4.0
    elif file_type == "pdf":
        per_mb, base = 2.0, 1.0
    elif file_type in OFFICE_TYPES:
        per_mb, base = 1.5, 1.0
    else:
        per_mb, base = 0.5, 1.0
    pages = max(0, document.page_count or 0)
    return max(1, int(round(base + size_mb * per_mb + pages / 10.0)))


def _retry_delay(attempts: int) -> float:
    return settings.INGESTION_RETRY_BASE_SECONDS * (2 ** max(0, attempts - 1))


# ----------------------------------------------------------------------------- jobs

class LeaseLost(Exception):
    """This worker no longer holds the task (its lease expired and another worker took it, or it was released)."""


def _public_jobs(query):
    """Knowledge Intelligence jobs are private to it (kb_visibility.KI_JOB_CREATOR): the Ingestion workflow never
    shows, extends, pauses, resumes or cancels them. Workers still run their tasks like any other."""
    from backend.app.services.kb_visibility import KI_JOB_CREATOR
    return query.filter(or_(IngestionJob.created_by.is_(None), IngestionJob.created_by != KI_JOB_CREATOR))


def active_job(db: Session, lock: bool = False) -> Optional[IngestionJob]:
    """The newest running or paused job. lock=True takes the job row lock: enqueue, pause, resume, cancel and
    completion all lock it, so none of them can interleave (e.g. tasks added to a job that just completed)."""
    query = (
        _public_jobs(db.query(IngestionJob))
        .filter(IngestionJob.status.in_(JOB_ACTIVE_STATES))
        .order_by(IngestionJob.created_at.desc())
    )
    if lock:
        query = query.with_for_update().populate_existing()
    return query.first()


def _open_task_count(db: Session, job_id: str) -> int:
    return db.query(func.count(IngestionTask.id)).filter(
        IngestionTask.job_id == job_id, IngestionTask.status.in_(TASK_OPEN_STATES)
    ).scalar() or 0


def latest_job(db: Session) -> Optional[IngestionJob]:
    return _public_jobs(db.query(IngestionJob)).order_by(IngestionJob.created_at.desc()).first()


def select_target_documents(db: Session, document_ids: Optional[List[str]], force: bool,
                            include_private: bool = False) -> List[Document]:
    """Documents to queue. Only production documents (kb_visibility) unless include_private: the staging documents
    of Knowledge Intelligence are queued by Knowledge Intelligence alone."""
    from backend.app.services.kb_visibility import in_production
    if not getattr(settings, "INGESTION_PHASE3_INCREMENTAL_ENABLED", True):
        query = db.query(Document)
        if not include_private:
            query = query.filter(in_production())
        if document_ids:
            query = query.filter(Document.id.in_(list(document_ids)))
        elif not force:
            query = query.filter(Document.status.in_(["pending", "failed", "processing"]))
        return query.order_by(Document.created_at.asc()).all()

    from backend.app.ingestion.incremental import evaluate_document_ingestion
    from backend.app.ingestion.paths import document_file_path

    query = db.query(Document).order_by(Document.created_at.asc())
    if not include_private:
        query = query.filter(in_production())
    if document_ids:
        docs = query.filter(Document.id.in_(list(document_ids))).all()
    elif force:
        docs = query.all()
    else:
        docs = query.all()

    targets: List[Document] = []
    for doc in docs:
        if force:
            targets.append(doc)
            continue
        try:
            disk_path = document_file_path(doc)
        except ValueError:
            disk_path = None
        needs, reason, disk_hash = evaluate_document_ingestion(db, doc, disk_path=disk_path, force=False)
        if needs:
            # A completed document keeps the hash of the version its chunks hold until the replacement is
            # stored (executor._promote records the new one), so a failed replacement is retried next time.
            if reason == "content_changed" and disk_hash is not None:
                if (doc.status or "").lower() != "completed":
                    doc.file_hash = disk_hash
                if disk_path is not None and disk_path.is_file():
                    doc.file_size_bytes = disk_path.stat().st_size
            targets.append(doc)
    return targets


def enqueue(
    db: Session,
    document_ids: Optional[List[str]] = None,
    force: bool = False,
    created_by: Optional[str] = None,
    dedicated: bool = False,
    private: bool = False,
) -> Tuple[IngestionJob, int, str]:
    """Adds every target document without an open task to the active job (creating one when there is none).

    Returns (job, tasks_added, outcome) where outcome is "started", "extended", "resumed" or "already_running".
    A paused job is resumed, because pressing Process all means "go". Documents keep their chunks until a
    replacement is complete, so a completed document that is queued again stays answerable throughout.
    dedicated=True always creates a job of its own (the synchronous pipeline drains exactly that job).
    private=True is Knowledge Intelligence: a dedicated job of its own (kb_visibility.KI_JOB_CREATOR) that may queue
    its non-production staging documents.
    """
    if private:
        from backend.app.services.kb_visibility import KI_JOB_CREATOR
        dedicated, created_by = True, KI_JOB_CREATOR
    job = None if dedicated else active_job(db, lock=True)
    outcome = "started"
    if job is None:
        now = utcnow()
        job = IngestionJob(status=JOB_RUNNING, created_by=created_by, force=bool(force), created_at=now,
                           started_at=now, updated_at=now)
        db.add(job)
        db.flush()
    elif job.status == JOB_PAUSED:
        job.status = JOB_RUNNING
        job.paused_at = None
        outcome = "resumed"
    else:
        outcome = "extended"

    open_doc_ids = {
        row[0] for row in db.query(IngestionTask.document_id).filter(IngestionTask.status.in_(TASK_OPEN_STATES))
    }
    added = 0
    for document in select_target_documents(db, document_ids, force, include_private=private):
        if document.id in open_doc_ids:
            continue
        now = utcnow()
        task = IngestionTask(
            job_id=job.id, document_id=document.id, status=TASK_QUEUED, previous_status=document.status,
            cost_units=estimate_cost(document), max_attempts=max(1, settings.INGESTION_MAX_ATTEMPTS),
            stage="Queued", enqueued_at=now, updated_at=now,
        )
        try:
            with db.begin_nested():
                db.add(task)
        except IntegrityError:
            # Another request queued this document a moment ago (unique open-task index).
            continue
        if (document.status or "").lower() != "completed":
            document.status = "pending"
            document.stage = "Queued for processing"
            document.error_message = None
        else:
            document.stage = "Queued for re-processing (current version stays searchable)"
        open_doc_ids.add(document.id)
        added += 1

    if outcome == "extended" and added == 0:
        outcome = "already_running"
    if outcome == "started" and added == 0:
        # Nothing to do: record the run as finished immediately so the status shows an empty summary.
        job.status = JOB_COMPLETED
        job.finished_at = utcnow()
    db.commit()
    return job, added, outcome


def pause_job(db: Session) -> Optional[IngestionJob]:
    """Stops claiming new tasks; running tasks stop at their next segment boundary and keep their checkpoint."""
    job = active_job(db, lock=True)
    if job is None or job.status != JOB_RUNNING:
        db.rollback()
        return job
    if _open_task_count(db, job.id) == 0:
        # Nothing left to pause: the run has just finished.
        job.status = JOB_COMPLETED
        job.finished_at = utcnow()
        db.commit()
        return job
    job.status = JOB_PAUSED
    job.paused_at = utcnow()
    for task in db.query(IngestionTask).filter(
            IngestionTask.job_id == job.id, IngestionTask.status.in_([TASK_QUEUED, TASK_RETRY_WAIT])
    ).with_for_update():
        task.stage = _paused_stage(task)
    db.commit()
    _reap_orphans(db, utcnow())  # a stopped worker's task will never reach its checkpoint: return it now
    return job


def resume_job(db: Session) -> Optional[IngestionJob]:
    _reap_orphans(db, utcnow())  # first, so a stopped worker's task is queued again and resumed with the rest
    job = active_job(db, lock=True)
    if job is None or job.status != JOB_PAUSED:
        db.rollback()
        return job
    job.paused_at = None
    if _open_task_count(db, job.id) == 0:
        job.status = JOB_COMPLETED
        job.finished_at = utcnow()
        db.commit()
        return job
    job.status = JOB_RUNNING
    for task in db.query(IngestionTask).filter(
            IngestionTask.job_id == job.id, IngestionTask.status == TASK_QUEUED).with_for_update():
        task.stage = "Queued" if task.chunks_staged == 0 else _resume_stage(task)
    db.commit()
    return job


def cancel_job(db: Session) -> Optional[IngestionJob]:
    """Cancels the active job. Waiting tasks are cancelled now; running tasks stop at their next segment boundary.
    Staged chunks are discarded and documents return to their status before the run (old chunks were kept)."""
    job = active_job(db, lock=True)
    if job is None:
        db.rollback()
        return None
    job.status = JOB_CANCELLED
    job.finished_at = utcnow()
    # Row locks plus the status filter: a task a worker claimed a moment ago is no longer "waiting" and is left
    # to that worker, which sees the cancelled job at its next segment boundary.
    waiting = db.query(IngestionTask).filter(
        IngestionTask.job_id == job.id, IngestionTask.status.in_([TASK_QUEUED, TASK_RETRY_WAIT])
    ).with_for_update().populate_existing().all()
    for task in waiting:
        _cancel_task_rows(db, task)
    db.commit()
    _reap_orphans(db, utcnow())  # a stopped worker's task would otherwise stay "running" until a worker claims
    return job


def finish_job_if_done(db: Session, job_id: str) -> None:
    job = _fresh(db, IngestionJob, job_id, lock=True)
    if job is None or job.status not in JOB_ACTIVE_STATES:
        db.rollback()
        return
    if _open_task_count(db, job_id) == 0:
        job.status = JOB_COMPLETED
        job.finished_at = utcnow()
    db.commit()


def _abandoned(now):
    """SQL condition for a running task nobody is working on: its lease ran out, or its worker stopped sending
    heartbeats. Only a worker with a heartbeat row counts as stopped; a missing row (an inline run, or a worker
    gone for an hour, whose lease has long run out) leaves it to the lease. A worker that was only slow loses the
    task and can no longer write (lock_owned), so a takeover never mixes two runs."""
    expired = IngestionTask.lease_expires_at < now
    seconds = int(getattr(settings, "INGESTION_DEAD_WORKER_SECONDS", 0) or 0)
    if seconds <= 0:
        return expired
    silent_since = now - timedelta(seconds=max(DEAD_WORKER_MIN_SECONDS, seconds))
    stopped = select(IngestionWorkerHeartbeat.id).where(IngestionWorkerHeartbeat.last_seen_at < silent_since)
    return or_(expired, IngestionTask.lease_owner.in_(stopped))


def _return_paused_to_queue(db: Session, task: IngestionTask) -> None:
    """A paused job's running task goes back to the queue with its checkpoint, and its document gets back its status
    before the run (it used to stay "processing" until the job was resumed)."""
    task.status = TASK_QUEUED
    task.lease_owner = None
    task.lease_expires_at = None
    task.stage = _paused_stage(task)
    document = db.get(Document, task.document_id)
    if document is not None:
        document.status = "completed" if task.previous_status == "completed" else "pending"
        document.stage = task.stage if document.status != "completed" else "Indexed (re-processing paused)"


def _reap_orphans(db: Session, now) -> None:
    """Running tasks whose worker died while their job was cancelled or paused: claiming only looks at running
    jobs, so these would otherwise stay "running" forever and block their documents from being queued again."""
    orphans = (
        db.query(IngestionTask)
        .join(IngestionJob, IngestionJob.id == IngestionTask.job_id)
        .filter(IngestionTask.status == TASK_RUNNING, _abandoned(now), IngestionJob.status != JOB_RUNNING)
        .with_for_update(skip_locked=True, of=IngestionTask)
        .populate_existing()
        .all()
    )
    if not orphans:
        db.rollback()
        return
    job_ids = set()
    for task in orphans:
        job = _fresh(db, IngestionJob, task.job_id)
        if job is not None and job.status == JOB_PAUSED:
            # The lost run counts as an attempt (unlike a pause the worker obeyed), so a document that kills its
            # worker every time still fails after max_attempts.
            _return_paused_to_queue(db, task)
        else:
            _cancel_task_rows(db, task)
        logger.warning("task=%s returned from a stopped worker (job %s)", task.id[:8],
                       job.status if job is not None else "missing")
        job_ids.add(task.job_id)
    db.commit()
    for job_id in job_ids:
        finish_job_if_done(db, job_id)


def release_owned_tasks(db: Session, worker_id: str) -> int:
    """Worker shutdown: every task this worker still holds goes back to the queue with its checkpoint, without
    using an attempt. A thread still running such a task loses its lease and stops writing (lock_owned)."""
    tasks = db.query(IngestionTask).filter(
        IngestionTask.status == TASK_RUNNING, IngestionTask.lease_owner == worker_id
    ).with_for_update().populate_existing().all()
    for task in tasks:
        task.status = TASK_QUEUED
        task.attempts = max(0, (task.attempts or 0) - 1)
        task.lease_owner = None
        task.lease_expires_at = None
        task.stage = _resume_stage(task)
        document = db.get(Document, task.document_id)
        if document is not None:
            document.status = "completed" if task.previous_status == "completed" else "pending"
            document.stage = task.stage if document.status != "completed" else "Indexed"
    db.commit()
    return len(tasks)


def lock_owned(db: Session, task_id: str, worker_id: str) -> None:
    """Inside the caller's transaction: lock the task row, confirm this worker still holds it, and extend the
    lease. Every executor write commits only after this, so a worker that lost its task can never overwrite the
    checkpoint or chunks of the worker that took it over."""
    row = db.execute(
        select(IngestionTask.status, IngestionTask.lease_owner)
        .where(IngestionTask.id == task_id).with_for_update()
    ).first()
    if row is None or row.status != TASK_RUNNING or row.lease_owner != worker_id:
        raise LeaseLost(task_id)
    db.execute(
        update(IngestionTask).where(IngestionTask.id == task_id)
        .values(lease_expires_at=utcnow() + timedelta(seconds=settings.INGESTION_LEASE_SECONDS))
    )


# ----------------------------------------------------------------------------- claiming and leases

def claim_next_task(
    db: Session,
    worker_id: str,
    heavy: Optional[bool] = None,
    job_id: Optional[str] = None,
) -> Optional[str]:
    """Locks and leases the next runnable task; returns its id or None.

    heavy=True claims only tasks at or above INGESTION_HEAVY_TASK_COST (oldest first), heavy=False only lighter
    ones (cheapest first), None any task. A running task whose lease has expired belongs to a worker that died;
    it is taken over from its checkpoint, and fails for good once it has used all its attempts (a document that
    crashes the worker every time must not loop forever).
    """
    now = utcnow()
    _reap_orphans(db, now)
    query = (
        db.query(IngestionTask)
        .join(IngestionJob, IngestionJob.id == IngestionTask.job_id)
        .filter(IngestionJob.status == JOB_RUNNING)
        .filter(or_(
            IngestionTask.status == TASK_QUEUED,
            and_(IngestionTask.status == TASK_RETRY_WAIT, IngestionTask.next_attempt_at <= now),
            and_(IngestionTask.status == TASK_RUNNING, _abandoned(now)),
        ))
    )
    if job_id is not None:
        query = query.filter(IngestionTask.job_id == job_id)
    threshold = settings.INGESTION_HEAVY_TASK_COST
    if heavy is True:
        query = query.filter(IngestionTask.cost_units >= threshold).order_by(IngestionTask.enqueued_at.asc())
    elif heavy is False:
        query = query.filter(IngestionTask.cost_units < threshold).order_by(
            IngestionTask.cost_units.asc(), IngestionTask.enqueued_at.asc())
    else:
        query = query.order_by(IngestionTask.cost_units.asc(), IngestionTask.enqueued_at.asc())

    while True:
        task = query.with_for_update(skip_locked=True, of=IngestionTask).limit(1).first()
        if task is None:
            db.rollback()
            return None
        if task.status == TASK_RUNNING and task.attempts >= task.max_attempts:
            logger.warning("task=%s abandoned by its worker %d times; failing it", task.id[:8], task.attempts)
            _fail_task_rows(db, task, "WORKER_LOST")
            db.commit()
            _after_final(task.document_id)
            finish_job_if_done(db, task.job_id)
            continue
        if task.status == TASK_RUNNING:
            logger.warning("task=%s taken over from a stopped worker (attempt %d of %d)", task.id[:8],
                           (task.attempts or 0) + 1, task.max_attempts)
        document = db.get(Document, task.document_id)
        task.status = TASK_RUNNING
        task.lease_owner = worker_id
        task.lease_expires_at = now + timedelta(seconds=settings.INGESTION_LEASE_SECONDS)
        task.attempts = (task.attempts or 0) + 1
        task.started_at = task.started_at or now
        task.next_attempt_at = None
        task.stage = "Starting" if task.chunks_staged == 0 else _resume_stage(task)
        if document is not None:
            document.status = "processing"
            document.stage = task.stage
            document.error_message = None
        db.commit()
        return task.id


def renew_lease(db: Session, task_id: str, worker_id: str) -> str:
    """Extends the lease and returns what the worker should do: "run", "pause", "cancel" or "lost"."""
    task = _fresh(db, IngestionTask, task_id, lock=True)
    if task is None or task.status != TASK_RUNNING or task.lease_owner != worker_id:
        db.rollback()
        return "lost"
    job = _fresh(db, IngestionJob, task.job_id)
    task.lease_expires_at = utcnow() + timedelta(seconds=settings.INGESTION_LEASE_SECONDS)
    db.commit()
    if job is None or job.status == JOB_CANCELLED:
        return "cancel"
    if job.status == JOB_PAUSED:
        return "pause"
    return "run"


def release_task(db: Session, task_id: str, worker_id: str, reason: str) -> None:
    """Puts a running task back in the queue with its checkpoint (pause or worker shutdown).
    The attempt is not counted: stopping on request is not a failure."""
    task = _fresh(db, IngestionTask, task_id, lock=True)
    if task is None or task.status != TASK_RUNNING or task.lease_owner != worker_id:
        db.rollback()
        return
    task.status = TASK_QUEUED
    task.attempts = max(0, (task.attempts or 0) - 1)
    task.lease_owner = None
    task.lease_expires_at = None
    task.stage = _paused_stage(task) if reason == "pause" else _resume_stage(task)
    document = db.get(Document, task.document_id)
    if document is not None:
        document.status = "completed" if task.previous_status == "completed" else "pending"
        document.stage = task.stage if document.status != "completed" else "Indexed (re-processing paused)"
    db.commit()


def cancel_running_task(db: Session, task_id: str, worker_id: str) -> None:
    task = _fresh(db, IngestionTask, task_id, lock=True)
    if task is None or task.lease_owner != worker_id:
        db.rollback()
        return
    _cancel_task_rows(db, task)
    db.commit()
    finish_job_if_done(db, task.job_id)


def record_failure(db: Session, task_id: str, error_code: str, permanent: bool, retry_now: bool = False,
                   worker_id: Optional[str] = None) -> str:
    """Schedules a retry with exponential backoff, or fails the task for good. Returns the new task status.
    With worker_id, nothing is written unless that worker still holds the task (returns "lost")."""
    task = _fresh(db, IngestionTask, task_id, lock=True)
    if task is None:
        db.rollback()
        return TASK_FAILED
    if worker_id is not None and (task.status != TASK_RUNNING or task.lease_owner != worker_id):
        db.rollback()
        return "lost"
    if not permanent and task.attempts < task.max_attempts:
        delay = 0.0 if retry_now else _retry_delay(task.attempts)
        task.status = TASK_RETRY_WAIT
        task.error_code = error_code
        task.lease_owner = None
        task.lease_expires_at = None
        task.next_attempt_at = utcnow() + timedelta(seconds=delay)
        task.stage = f"Retry {task.attempts + 1} of {task.max_attempts} in {int(delay)}s ({error_code})"
        document = db.get(Document, task.document_id)
        if document is not None and task.previous_status != "completed":
            document.status = "pending"
            document.stage = task.stage
        db.commit()
        return TASK_RETRY_WAIT
    _fail_task_rows(db, task, error_code)
    db.commit()
    _after_final(task.document_id)
    finish_job_if_done(db, task.job_id)
    return TASK_FAILED


def heartbeat_worker(db: Session, worker_id: str, mode: str, concurrency: int, active: int,
                     throttle: Optional[str], hostname: str, pid: int) -> None:
    row = db.get(IngestionWorkerHeartbeat, worker_id)
    now = utcnow()
    if row is None:
        row = IngestionWorkerHeartbeat(id=worker_id, hostname=hostname[:255], pid=pid, mode=mode, started_at=now)
        db.add(row)
    row.concurrency = concurrency
    row.active_tasks = active
    row.throttle_reason = throttle
    row.last_seen_at = now
    # Rows of workers gone for an hour are clutter.
    db.query(IngestionWorkerHeartbeat).filter(
        IngestionWorkerHeartbeat.last_seen_at < now - timedelta(hours=1)
    ).delete(synchronize_session=False)
    db.commit()


def remove_worker(db: Session, worker_id: str) -> None:
    db.query(IngestionWorkerHeartbeat).filter(IngestionWorkerHeartbeat.id == worker_id).delete(
        synchronize_session=False)
    db.commit()


# ----------------------------------------------------------------------------- row helpers

def _resume_stage(task: IngestionTask) -> str:
    if task.total_pages and task.next_page > 1:
        done = min(task.next_page - 1, task.total_pages)
        return f"Resuming after page {done} of {task.total_pages}"
    return "Queued"


def _paused_stage(task: IngestionTask) -> str:
    if task.total_pages and task.next_page > 1:
        done = min(task.next_page - 1, task.total_pages)
        return f"Paused after page {done} of {task.total_pages}"
    return "Paused"


def _discard_staged(db: Session, task_id: str) -> None:
    db.query(IngestionStagedChunk).filter(IngestionStagedChunk.task_id == task_id).delete(synchronize_session=False)


def _cancel_task_rows(db: Session, task: IngestionTask) -> None:
    _discard_staged(db, task.id)
    task.status = TASK_CANCELLED
    task.lease_owner = None
    task.lease_expires_at = None
    task.finished_at = utcnow()
    task.stage = "Cancelled"
    task.next_page = 1
    task.chunks_staged = 0
    document = db.get(Document, task.document_id)
    if document is not None:
        if task.previous_status == "completed":
            document.status = "completed"
            document.stage = "Indexed"
        else:
            document.status = "pending"
            document.stage = "Cancelled before processing finished"


def _fail_task_rows(db: Session, task: IngestionTask, error_code: str) -> None:
    """Final failure. A first-time document is marked failed and holds no chunks; a failed replacement of
    an already-indexed document preserves its previous valid chunks and completed status."""
    _discard_staged(db, task.id)
    task.status = TASK_FAILED
    task.error_code = error_code
    task.lease_owner = None
    task.lease_expires_at = None
    task.finished_at = utcnow()
    task.stage = f"Failed ({error_code})"
    document = db.get(Document, task.document_id)
    if document is not None:
        if task.previous_status == "completed":
            document.status = "completed"
            document.stage = "Indexed"
            document.error_message = None
            document.vector_indexed = True
            document.updated_at = utcnow()
        else:
            db.query(DocumentChunk).filter(DocumentChunk.document_id == document.id).delete(synchronize_session=False)
            document.status = "failed"
            document.stage = "Failed"
            document.error_message = GENERIC_FAILURE
            document.vector_indexed = False
            document.updated_at = utcnow()


def _after_final(document_id: str) -> None:
    """A document reached a final state: hand it to the BRIM folder classifier (never raises)."""
    from backend.app.services.document_processing_service import queue_brim_classification
    queue_brim_classification(document_id)


# ----------------------------------------------------------------------------- progress

def _pct(task: IngestionTask) -> int:
    if task.status in (TASK_COMPLETED, TASK_FAILED, TASK_CANCELLED, TASK_SKIPPED):
        return 100
    if task.total_pages:
        done = min(task.next_page - 1, task.total_pages)
        # Pages done take 95%; moving the chunks into the index takes the rest.
        return int(95 * done / task.total_pages)
    return 0


def _event_line(task: IngestionTask, filename: str) -> str:
    stamp = (task.updated_at or utcnow()).strftime("%H:%M:%S")
    if task.status == TASK_COMPLETED:
        text = f"{filename}: indexed ({task.chunks_indexed} chunks)"
    elif task.status == TASK_FAILED:
        text = f"{filename}: failed ({task.error_code or GENERIC_FAILURE})"
    elif task.status == TASK_RETRY_WAIT:
        text = f"{filename}: {task.stage}"
    elif task.status == TASK_CANCELLED:
        text = f"{filename}: cancelled"
    else:
        text = f"{filename}: {task.stage}"
    return f"[{stamp}] {text}"


def worker_status(db: Session) -> Dict[str, Any]:
    cutoff = utcnow() - timedelta(seconds=WORKER_STALE_SECONDS)
    rows = db.query(IngestionWorkerHeartbeat).filter(IngestionWorkerHeartbeat.last_seen_at >= cutoff).all()
    return {
        "mode": settings.INGESTION_WORKER_MODE,
        "online_workers": len(rows),
        "total_slots": sum(r.concurrency or 0 for r in rows),
        "active_tasks": sum(r.active_tasks or 0 for r in rows),
        "throttled": sorted({r.throttle_reason for r in rows if r.throttle_reason}),
    }


def progress_snapshot(db: Session, recent_limit: int = 30, active_limit: int = 20) -> Dict[str, Any]:
    """Live state of the latest job in the shape the admin page has always read, plus queue details."""
    job = active_job(db) or latest_job(db)
    workers = worker_status(db)
    base: Dict[str, Any] = {
        "job_id": None, "job_status": "idle", "is_processing": False, "is_paused": False,
        "total_selected": 0, "completed_count": 0, "processing_count": 0, "pending_count": 0,
        "failed_count": 0, "retrying_count": 0, "cancelled_count": 0,
        "total_chunks_generated": 0, "total_embeddings_stored": 0, "overall_progress_pct": 0,
        "pages_total": 0, "pages_done": 0, "eta_seconds": None,
        "current_document_id": None, "current_document_name": None,
        "current_stage": "Idle", "verification_status": "Pending", "summary": None,
        "active_documents": [], "per_document_status": {}, "recent_logs": [], "workers": workers,
    }
    if job is None:
        return base

    counts = dict(
        db.query(IngestionTask.status, func.count(IngestionTask.id))
        .filter(IngestionTask.job_id == job.id).group_by(IngestionTask.status).all()
    )
    sums = db.query(
        func.coalesce(func.sum(IngestionTask.chunks_staged), 0),
        func.coalesce(func.sum(IngestionTask.chunks_indexed), 0),
        func.coalesce(func.sum(IngestionTask.total_pages), 0),
        func.coalesce(func.sum(func.least(func.greatest(IngestionTask.next_page - 1, 0), IngestionTask.total_pages)), 0),
    ).filter(IngestionTask.job_id == job.id).one()
    staged, indexed, pages_total, pages_done = (int(v or 0) for v in sums)

    total = sum(counts.values())
    completed = counts.get(TASK_COMPLETED, 0) + counts.get(TASK_SKIPPED, 0)
    failed = counts.get(TASK_FAILED, 0)
    cancelled = counts.get(TASK_CANCELLED, 0)
    running = counts.get(TASK_RUNNING, 0)
    retrying = counts.get(TASK_RETRY_WAIT, 0)
    queued = counts.get(TASK_QUEUED, 0)

    active_rows = (
        db.query(IngestionTask, Document.filename)
        .join(Document, Document.id == IngestionTask.document_id)
        .filter(IngestionTask.job_id == job.id, IngestionTask.status == TASK_RUNNING)
        .order_by(IngestionTask.started_at.asc()).limit(active_limit).all()
    )
    active_documents = [{
        "document_id": t.document_id, "filename": name, "stage": t.stage, "progress_pct": _pct(t),
        "pages_done": min(max(t.next_page - 1, 0), t.total_pages or 0), "pages_total": t.total_pages or 0,
        "chunks": t.chunks_staged, "attempt": t.attempts, "max_attempts": t.max_attempts,
    } for t, name in active_rows]
    running_fraction = sum(d["progress_pct"] for d in active_documents) / 100.0

    finished = completed + failed + cancelled
    pct = int(100 * (finished + running_fraction) / total) if total else 100
    if job.status == JOB_COMPLETED or job.status == JOB_CANCELLED:
        pct = 100

    recent_rows = (
        db.query(IngestionTask, Document.filename)
        .join(Document, Document.id == IngestionTask.document_id)
        .filter(IngestionTask.job_id == job.id, IngestionTask.status != TASK_QUEUED)
        .order_by(IngestionTask.updated_at.desc()).limit(recent_limit).all()
    )
    recent_logs = [_event_line(t, name) for t, name in reversed(recent_rows)]
    per_document = {
        t.document_id: {"status": t.status, "stage": t.stage, "progress_pct": _pct(t), "attempts": t.attempts,
                        "error_code": t.error_code}
        for t, _ in list(active_rows) + list(recent_rows)
    }

    eta = None
    if job.status == JOB_RUNNING and job.started_at and finished > 0:
        elapsed = max(1.0, (utcnow() - job.started_at).total_seconds())
        rate = (finished + running_fraction) / elapsed
        remaining_tasks = total - finished - running_fraction
        if rate > 0:
            eta = int(remaining_tasks / rate)

    is_running = job.status == JOB_RUNNING and (queued + running + retrying) > 0
    if job.status == JOB_PAUSED:
        stage = "Paused" + (f": {running} document(s) finishing their current segment" if running else "")
    elif job.status == JOB_CANCELLED:
        stage = "Cancelled"
    elif job.status == JOB_COMPLETED:
        stage = ("Document Processing Completed Successfully!" if failed == 0
                 else "Processing Completed with some issues.")
    elif running:
        stage = active_documents[0]["stage"] if active_documents else "Processing"
    elif retrying and not queued:
        stage = "Waiting to retry failed documents"
    elif workers["online_workers"] == 0 and settings.INGESTION_WORKER_MODE == "external":
        stage = "Queued: waiting for an ingestion worker to start"
    else:
        stage = "Queued"

    summary = None
    if job.status in (JOB_COMPLETED, JOB_CANCELLED):
        summary = {
            "documents_processed": total,
            "completed_documents": completed,
            "chunks_generated": max(staged, indexed),
            "embeddings_stored": indexed,
            "failed_documents": failed,
            "cancelled_documents": cancelled,
            "vector_database_verification": "Successful" if failed == 0 and cancelled == 0 else "Completed with errors",
        }

    base.update({
        "job_id": job.id,
        "job_status": job.status,
        "is_processing": is_running,
        "is_paused": job.status == JOB_PAUSED,
        "total_selected": total,
        "completed_count": completed,
        "processing_count": running,
        "pending_count": queued + retrying,
        "failed_count": failed,
        "retrying_count": retrying,
        "cancelled_count": cancelled,
        "total_chunks_generated": max(staged, indexed),
        "total_embeddings_stored": indexed,
        "overall_progress_pct": max(0, min(100, pct)),
        "pages_total": pages_total,
        "pages_done": pages_done,
        "eta_seconds": eta,
        "current_document_id": active_documents[0]["document_id"] if active_documents else None,
        "current_document_name": active_documents[0]["filename"] if active_documents else None,
        "current_stage": stage,
        "verification_status": (
            "Pending" if job.status in JOB_ACTIVE_STATES
            else ("Successful" if failed == 0 and cancelled == 0 else "Partial")
        ),
        "summary": summary,
        "active_documents": active_documents,
        "per_document_status": per_document,
        "recent_logs": recent_logs,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    })
    return base
