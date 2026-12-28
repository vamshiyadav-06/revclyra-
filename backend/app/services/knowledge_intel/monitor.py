"""The Knowledge Intelligence scheduler: a background thread in each backend process, of which only the holder of
the database lease (knowledge_monitor_state) does any work. A tick polls due sources, expires and reminds pending
approvals, moves approved updates through ingestion, validation and publication, delivers queued emails and reads
replies. State lives in the database, so a restart resumes where it stopped; a missed schedule runs once on the
next tick (no catch-up storm). It runs only while the backend runs: a stopped server or laptop monitors nothing."""
from __future__ import annotations

import logging
import os
import re
import socket
import threading
from datetime import timedelta
from typing import Any, Callable, Dict, Optional

from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.models.ingestion import utcnow
from backend.app.models.knowledge_update import EmailOutbox, KnowledgeSource, KnowledgeUpdate
from backend.app.services.knowledge_intel import approval, email_replies, notify, pipeline, sources, staging, states
from backend.app.services.knowledge_intel.discovery import engine as discovery
from backend.app.services.knowledge_intel.email_transport import EmailError, get_provider

logger = logging.getLogger("knowledge_intel")


def owner_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def acquire_lease(db: Session, owner: str) -> bool:
    row = pipeline.monitor_row(db, lock=True)
    now = utcnow()
    if row.lease_owner not in (None, owner) and row.lease_expires_at and row.lease_expires_at > now:
        db.rollback()
        return False
    row.lease_owner = owner
    row.lease_expires_at = now + timedelta(seconds=settings.KI_LEASE_SECONDS)
    db.commit()
    return True


def release_lease(db: Session, owner: str) -> None:
    row = pipeline.monitor_row(db, lock=True)
    if row.lease_owner == owner:
        row.lease_owner = None
        row.lease_expires_at = None
    db.commit()


def _schedule_next(source: KnowledgeSource, failed: bool) -> None:
    now = utcnow()
    hours = max(1, int(source.sync_interval_hours or settings.KI_DEFAULT_SYNC_HOURS))
    if failed:
        # Bounded exponential backoff: retry after 30 min, 1 h, 2 h ... never later than the normal interval (or
        # KI_MAX_BACKOFF_HOURS when that is shorter), so a temporary outage is retried soon and a long one rarely.
        minutes = settings.KI_RETRY_BASE_MINUTES * 2 ** max(0, source.consecutive_failures - 1)
        cap = 60 * min(hours, max(1.0, settings.KI_MAX_BACKOFF_HOURS))
        source.next_check_at = now + timedelta(minutes=min(minutes, cap))
    else:
        source.next_check_at = now + timedelta(hours=hours)


def sync_source(db: Session, source: KnowledgeSource, client=None) -> Dict[str, Any]:
    """Polls one source once. Never raises for a source problem; records it on the source instead."""
    now = utcnow()
    source.last_checked_at = now
    summary = {"source": source.key, "proposed": 0, "unchanged": 0, "other": 0, "failures": 0}
    if not sources.may(source, "discover") or not sources.may(source, "collect"):
        source.status = "not_authorized"
        _schedule_next(source, failed=False)
        db.commit()
        return summary
    discovering = source.access_mechanism == sources.AUTO_DISCOVERY
    if discovering:
        result = discovery.scan(db, source, client=client)
        summary["discovery"] = source.last_scan
    else:
        result = sources.poll_source(source, client=client)
    summary["unchanged"] += result.unchanged
    summary["failures"] = len(result.failures)
    for item in result.items:
        try:
            update, outcome = pipeline.register_item(db, source, item)
        except pipeline.PipelineError as exc:
            db.rollback()
            summary["failures"] += 1
            source = db.get(KnowledgeSource, source.id)
            source.last_error_code = exc.code
            if discovering:
                discovery.record_outcome(db, item, None, exc.code, failed=True)
            continue
        if discovering:
            discovery.record_outcome(db, item, update, outcome)
        source = db.get(KnowledgeSource, source.id)
        key = {"proposed": "proposed", "unchanged": "unchanged"}.get(outcome, "other")
        summary[key] += 1
    configured = len(sources.configured_urls(source))
    all_failed = result.unavailable if result.unavailable is not None else (
        configured > 0 and summary["failures"] >= configured)
    if all_failed:
        source.consecutive_failures = int(source.consecutive_failures or 0) + 1
        source.status = "unavailable"
        source.last_error_code = source.last_error_code or "SOURCE_UNAVAILABLE"
    else:
        source.consecutive_failures = 0
        source.last_success_at = now
        source.status = "changed" if summary["proposed"] else "ok"
        if not summary["failures"]:
            source.last_error_code = None
    _schedule_next(source, failed=all_failed)
    db.commit()
    return summary


def poll_due_sources(db: Session) -> list:
    now = utcnow()
    due = (db.query(KnowledgeSource).filter(KnowledgeSource.enabled.is_(True),
                                            KnowledgeSource.access_mechanism.in_(sources.POLLED))
           .filter((KnowledgeSource.next_check_at.is_(None)) | (KnowledgeSource.next_check_at <= now))
           .order_by(KnowledgeSource.next_check_at.asc().nullsfirst())
           .limit(max(1, settings.KI_MAX_SOURCES_PER_TICK)).all())
    return [sync_source(db, source) for source in due]


def _digest_due(row) -> bool:
    return row.last_tick_at is None or utcnow().date() != row.last_tick_at.date()


def deliver_outbox(db: Session, limit: int = 20) -> Dict[str, int]:
    provider = get_provider()
    counts = {"sent": 0, "failed": 0}
    if provider.name == "disabled":
        return counts
    now = utcnow()
    rows = (db.query(EmailOutbox).filter(EmailOutbox.status == "queued", EmailOutbox.next_attempt_at <= now)
            .order_by(EmailOutbox.created_at).limit(limit).all())
    status = None
    for row in rows:
        try:
            provider.send(recipient=row.recipient, subject=row.subject, body=row.body, message_id=row.message_id,
                          in_reply_to=row.in_reply_to)
        except EmailError as exc:
            row.attempts = int(row.attempts or 0) + 1
            row.last_error_code = exc.code
            if row.attempts >= settings.KI_EMAIL_MAX_ATTEMPTS:
                row.status = "dead"
            else:
                row.next_attempt_at = now + timedelta(minutes=min(360, 2 ** row.attempts))
            counts["failed"] += 1
            status = exc.code
        else:
            row.status = "sent"
            row.sent_at = now
            row.attempts = int(row.attempts or 0) + 1
            row.last_error_code = None
            counts["sent"] += 1
            status = status or "ok"
        db.commit()
    if status:
        monitor = pipeline.monitor_row(db)
        monitor.email_status = status
        monitor.email_checked_at = now
        db.commit()
    return counts


def _subscription_item(db: Session, raw: bytes) -> Optional[tuple]:
    """An official notification email from a registered email_subscription source, as a detected item."""
    import email as email_lib
    import email.policy
    parsed = email_replies.parse(raw)
    if parsed is None:
        return None
    for source in db.query(KnowledgeSource).filter(KnowledgeSource.enabled.is_(True),
                                                   KnowledgeSource.access_mechanism == sources.EMAIL_SUBSCRIPTION):
        if parsed.sender not in sources.sender_addresses(source) or not parsed.authenticated:
            continue
        msg = email_lib.message_from_bytes(raw, policy=email.policy.default)
        part = msg.get_body(preferencelist=("plain",))
        body = part.get_content() if part is not None else ""
        if not body.strip():
            return None
        stem = re.sub(r"[^\w\-]+", "_", parsed.subject)[:100].strip("_") or "sap_notification"
        item = sources.FetchedItem(item_key=f"email:{parsed.message_id}"[:1000], filename=f"{stem}.txt",
                                   title=parsed.subject or stem, data=body.encode("utf-8"),
                                   meta={"content_type": "text/plain"})
        return source, item
    return None


def poll_inbox(db: Session, limit: int = 25) -> Dict[str, int]:
    provider = get_provider()
    counts: Dict[str, int] = {}
    if provider.name == "disabled":
        return counts
    monitor = pipeline.monitor_row(db)
    monitor.last_email_poll_at = utcnow()
    db.commit()
    try:
        messages = provider.fetch_unseen(limit=limit)
    except EmailError as exc:
        monitor = pipeline.monitor_row(db)
        monitor.email_status = exc.code
        monitor.email_checked_at = utcnow()
        db.commit()
        return {"error": 1}
    for message in messages:
        try:
            outcome = approval.handle_email_reply(db, message.data)
            label = outcome.outcome
            if label == "not_a_reply":
                found = _subscription_item(db, message.data)
                if found is not None:
                    source, item = found
                    try:
                        _, label = pipeline.register_item(db, source, item)
                    except pipeline.PipelineError:
                        db.rollback()
                        label = "discovery_failed"
                else:
                    label = "unrelated"
        except Exception as exc:  # one bad message must not block the mailbox
            db.rollback()
            logger.warning("[KI] Inbound message could not be processed (%s)", type(exc).__name__)
            label = "error"
        counts[label] = counts.get(label, 0) + 1
        try:
            provider.mark_seen(message.uid)
        except EmailError:
            pass  # processing is idempotent (Message-ID / revision dedupe), so a re-read changes nothing
    monitor = pipeline.monitor_row(db)
    monitor.email_status = "ok"
    monitor.email_checked_at = utcnow()
    db.commit()
    return counts


def chat_busy() -> bool:
    try:
        from backend.app.services.capacity import answer_bulkhead
        return answer_bulkhead.stats()["active"] >= max(1, settings.KI_DEFER_WHEN_ANSWERS_AT_LEAST)
    except Exception:
        return False


def run_tick(db: Session, *, poll_email: Optional[bool] = None) -> Dict[str, Any]:
    """One pass of all duties. Callers hold the lease (or are tests)."""
    report: Dict[str, Any] = {}
    monitor = pipeline.monitor_row(db)
    paused = bool(monitor.paused)
    digest_day = _digest_due(monitor)
    db.commit()
    steps: list = []
    if not paused:
        steps.append(("sources", lambda: poll_due_sources(db)))
    steps += [
        # Staging of updates that no longer own it (superseded meanwhile, interrupted cleanup or registration).
        ("staging", lambda: staging.sweep(db)),
        ("expiry", lambda: pipeline.expire_and_remind(db)),
        ("start", lambda: [pipeline.start_processing(db, uid) for (uid,) in
                           db.query(KnowledgeUpdate.id).filter(KnowledgeUpdate.state == states.APPROVED).all()]),
        ("ingestion", lambda: pipeline.advance_processing(db)),
    ]
    if not chat_busy():
        # Validation embeds probe questions; it waits while interactive answers are busy.
        steps.append(("validation", lambda: [pipeline.validate(db, uid) for (uid,) in db.query(KnowledgeUpdate.id)
                                             .filter(KnowledgeUpdate.state == states.VALIDATING).all()]))
        steps.append(("recovery", lambda: pipeline.recover_stuck(db)))
    if digest_day and settings.KI_EMAIL_MODE == "daily":
        steps.append(("digest", lambda: notify.release_digests(db)))
    steps.append(("outbox", lambda: deliver_outbox(db)))
    due_email = poll_email if poll_email is not None else (
        monitor.last_email_poll_at is None
        or monitor.last_email_poll_at <= utcnow() - timedelta(seconds=settings.KI_EMAIL_POLL_SECONDS))
    if due_email:
        steps.append(("inbox", lambda: poll_inbox(db)))
    error = None
    for name, step in steps:
        try:
            report[name] = step()
        except Exception as exc:
            db.rollback()
            error = f"{name}:{type(exc).__name__}"
            logger.error("[KI] Scheduler step %s failed (%s)", name, type(exc).__name__, exc_info=True)
    monitor = pipeline.monitor_row(db)
    monitor.last_tick_at = utcnow()
    monitor.last_tick_error = error[:64] if error else None
    db.commit()
    return report


class KnowledgeMonitor:
    def __init__(self, session_factory: Callable[[], Session] = SessionLocal):
        self.session_factory = session_factory
        self.owner = owner_id()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        with self.session_factory() as db:
            sources.seed_registry(db)
        self._thread = threading.Thread(target=self._loop, name="knowledge-monitor", daemon=True)
        self._thread.start()
        logger.info("[KI] Knowledge monitor started (%s)", self.owner)

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)
        try:
            with self.session_factory() as db:
                release_lease(db, self.owner)
        except Exception:
            pass

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                with self.session_factory() as db:
                    if acquire_lease(db, self.owner):
                        run_tick(db)
            except Exception as exc:
                logger.error("[KI] Scheduler tick failed (%s)", type(exc).__name__)
            self._wake.wait(max(1.0, settings.KI_TICK_SECONDS))
            self._wake.clear()


_monitor: Optional[KnowledgeMonitor] = None
_monitor_lock = threading.Lock()


def ensure_monitor() -> Optional[KnowledgeMonitor]:
    global _monitor
    if not settings.KI_ENABLED:
        return None
    with _monitor_lock:
        if _monitor is None:
            _monitor = KnowledgeMonitor()
        _monitor.start()
        return _monitor


def stop_monitor(timeout: float = 10.0) -> None:
    with _monitor_lock:
        if _monitor is not None:
            _monitor.stop(timeout)


def wake_monitor() -> None:
    if _monitor is not None:
        _monitor.wake()
