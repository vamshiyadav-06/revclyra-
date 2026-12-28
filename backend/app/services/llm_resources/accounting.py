"""UsageAccountingService: persistent usage history in PostgreSQL (llm_usage_events, llm_resource_events).

Provider calls are recorded in memory and written in batches by a background thread (started in the app
lifespan, flushed at shutdown), so an answer never waits for an INSERT. Each row's primary key is the call's
idempotency key and inserts use ON CONFLICT DO NOTHING: a batch that is retried after a lost commit cannot count
a call twice. The buffer is bounded; if the database is down for long, the oldest unsaved rows are dropped and
the loss is logged (live limits keep working from the shared store).
"""

import json
import logging
import threading
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, List, Optional

from backend.app.config import settings

logger = logging.getLogger(__name__)

MAX_BUFFER = 20000
BATCH = 500
FLUSH_EVERY_SECONDS = 1.0


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def day_start(now: Optional[datetime] = None) -> datetime:
    now = now or utcnow()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def month_start(now: Optional[datetime] = None) -> datetime:
    return day_start(now).replace(day=1)


class UsageAccountingService:
    def __init__(self):
        self._lock = threading.Lock()
        self._usage: Deque[Dict[str, Any]] = deque()
        self._events: Deque[Dict[str, Any]] = deque()
        self._optimizations: Deque[Dict[str, Any]] = deque()
        self._dropped = 0
        self._inflight: List[Dict[str, Any]] = []  # usage rows being written right now (see user_totals)
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    @staticmethod
    def enabled() -> bool:
        return bool(getattr(settings, "LLM_USAGE_ACCOUNTING_ENABLED", True))

    def _push(self, queue: Deque[Dict[str, Any]], row: Dict[str, Any]) -> None:
        if not self.enabled():
            return
        with self._lock:
            if len(queue) >= MAX_BUFFER:
                queue.popleft()
                self._dropped += 1
            queue.append(row)

    def record_call(self, *, event_id: str, user_id: Optional[str], request_id: Optional[str], provider: str,
                    model: str, key_label: Optional[str], quota_group: Optional[str], purpose: Optional[str],
                    status: str, failure_category: Optional[str], input_tokens: int, output_tokens: int,
                    tokens_estimated: bool, latency_ms: Optional[float], optimization_id: Optional[str] = None,
                    cached_tokens: Optional[int] = None) -> None:
        self._push(self._usage, {
            "id": event_id[:64], "created_at": utcnow(), "user_id": user_id, "request_id": request_id,
            "provider": provider[:20], "model": (model or "unknown")[:200], "key_label": key_label,
            "quota_group": (quota_group or "")[:64] or None, "purpose": (purpose or "")[:40] or None,
            "status": status, "failure_category": failure_category, "input_tokens": int(input_tokens or 0),
            "output_tokens": int(output_tokens or 0), "tokens_estimated": bool(tokens_estimated),
            "latency_ms": latency_ms, "optimization_id": (optimization_id or None),
            "cached_tokens": int(cached_tokens) if isinstance(cached_tokens, int) else None,
        })

    def record_optimization(self, row: Dict[str, Any]) -> None:
        """One token optimizer request row (token_optimization_events), written by the same batched writer."""
        self._push(self._optimizations, row)

    def record_event(self, kind: str, reason: Optional[str] = None, *, user_id: Optional[str] = None,
                     request_id: Optional[str] = None, detail: Optional[Dict[str, Any]] = None) -> None:
        self._push(self._events, {
            "id": uuid.uuid4().hex, "created_at": utcnow(), "kind": kind[:32], "reason": (reason or "")[:64] or None,
            "user_id": user_id, "request_id": request_id,
            "detail": json.dumps(detail, default=str)[:4000] if detail else None,
        })

    def pending(self) -> int:
        with self._lock:
            return len(self._usage) + len(self._events) + len(self._optimizations)

    def flush(self) -> int:
        """Write the buffered rows now; returns how many were written. Never raises."""
        written = 0
        for queue, model_name in ((self._usage, "LlmUsageEvent"), (self._events, "LlmResourceEvent"),
                                  (self._optimizations, "TokenOptimizationEvent")):
            while True:
                with self._lock:
                    batch = [queue.popleft() for _ in range(min(BATCH, len(queue)))]
                    if queue is self._usage:
                        self._inflight.extend(batch)
                if not batch:
                    break
                try:
                    self._insert(model_name, batch)
                    written += len(batch)
                    self._settle(batch)
                except Exception as exc:
                    with self._lock:  # put the batch back (front) for the next attempt; ids keep it idempotent
                        self._drop_inflight(batch)
                        queue.extendleft(reversed(batch))
                        while len(queue) > MAX_BUFFER:
                            queue.pop()
                            self._dropped += 1
                    logger.warning("LLM usage accounting: write failed (%s); will retry", type(exc).__name__)
                    return written
        if self._dropped:
            logger.warning("LLM usage accounting: %d records were dropped (buffer full)", self._dropped)
            self._dropped = 0
        return written

    def _drop_inflight(self, batch: List[Dict[str, Any]]) -> None:
        if self._inflight:
            ids = {id(row) for row in batch}
            self._inflight = [row for row in self._inflight if id(row) not in ids]

    def _settle(self, batch: List[Dict[str, Any]]) -> None:
        with self._lock:
            self._drop_inflight(batch)

    def unsaved_user_tokens(self, user_id: str, since: datetime) -> int:
        """Successful tokens of `user_id` recorded by this process and not yet in the database (buffered or being
        written). A row being written may already be committed: then it is counted twice (errs on the safe side)."""
        with self._lock:
            rows = list(self._usage) + list(self._inflight)
        return sum(int(r["input_tokens"]) + int(r["output_tokens"]) for r in rows
                   if r.get("user_id") == user_id and r.get("status") == "success" and r["created_at"] >= since)

    @staticmethod
    def _insert(model_name: str, rows: List[Dict[str, Any]]) -> None:
        from sqlalchemy.dialects.postgresql import insert
        from backend.app.database import SessionLocal
        from backend.app.models import llm_resources as models
        table = getattr(models, model_name).__table__
        db = SessionLocal()
        try:
            db.execute(insert(table).values(rows).on_conflict_do_nothing(index_elements=["id"]))
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def run() -> None:
            while not self._stop.wait(FLUSH_EVERY_SECONDS):
                self.flush()
            self.flush()

        self._thread = threading.Thread(target=run, name="llm-usage-accounting", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        self.flush()

    def clear(self) -> None:  # tests
        with self._lock:
            self._usage.clear()
            self._inflight.clear()
            self._events.clear()
            self._optimizations.clear()

    # ---------------------------------------------------------------- reads (admin view, restart recovery)

    @staticmethod
    def user_tokens_since(db, user_id: str, since: datetime) -> int:
        from sqlalchemy import func
        from backend.app.models.llm_resources import LlmUsageEvent
        total = (db.query(func.coalesce(func.sum(LlmUsageEvent.input_tokens + LlmUsageEvent.output_tokens), 0))
                 .filter(LlmUsageEvent.user_id == user_id, LlmUsageEvent.created_at >= since,
                         LlmUsageEvent.status == "success").scalar())
        return int(total or 0)

    def user_totals(self, user_id: str) -> Dict[str, int]:
        """Today's and this month's tokens of one user from the history (restart recovery of live counters).
        Only successful calls count against a user: an ambiguous timeout stays charged to the provider's quota
        window (it may have been processed) but the user got no answer from it."""
        from sqlalchemy import case, func
        from backend.app.database import SessionLocal
        from backend.app.models.llm_resources import LlmUsageEvent
        today, month = day_start(), month_start()
        tokens = LlmUsageEvent.input_tokens + LlmUsageEvent.output_tokens
        db = SessionLocal()
        try:  # one short query (both totals) instead of a flush and two queries: seeding runs under load
            day, total = db.query(
                func.coalesce(func.sum(case((LlmUsageEvent.created_at >= today, tokens), else_=0)), 0),
                func.coalesce(func.sum(tokens), 0),
            ).filter(LlmUsageEvent.user_id == user_id, LlmUsageEvent.created_at >= month,
                     LlmUsageEvent.status == "success").one()
        finally:
            db.close()
        return {"day": int(day or 0) + self.unsaved_user_tokens(user_id, today),
                "month": int(total or 0) + self.unsaved_user_tokens(user_id, month)}

    @staticmethod
    def users_report(db, limit: int = 200) -> List[Dict[str, Any]]:
        """Per-user totals for this month with today's share (admin view)."""
        from sqlalchemy import Integer, case, cast, func
        from backend.app.models.llm_resources import LlmUsageEvent
        from backend.app.models.user import User
        today = day_start()
        ok = LlmUsageEvent.status == "success"
        tokens = case((ok, LlmUsageEvent.input_tokens + LlmUsageEvent.output_tokens), else_=0)
        rows = (db.query(
                    LlmUsageEvent.user_id,
                    func.count(LlmUsageEvent.id),
                    func.sum(cast(LlmUsageEvent.status == "success", Integer)),
                    func.sum(cast(LlmUsageEvent.status != "success", Integer)),
                    func.coalesce(func.sum(case((ok, LlmUsageEvent.input_tokens), else_=0)), 0),
                    func.coalesce(func.sum(case((ok, LlmUsageEvent.output_tokens), else_=0)), 0),
                    func.coalesce(func.sum(case((LlmUsageEvent.created_at >= today, tokens), else_=0)), 0),
                    func.coalesce(func.sum(tokens), 0),
                    func.max(LlmUsageEvent.created_at))
                .filter(LlmUsageEvent.created_at >= month_start(), LlmUsageEvent.user_id.isnot(None))
                .group_by(LlmUsageEvent.user_id)
                .order_by(func.sum(tokens).desc())
                .limit(limit).all())
        ids = [r[0] for r in rows]
        people = {u.id: u for u in db.query(User).filter(User.id.in_(ids)).all()} if ids else {}
        report = []
        for user_id, calls, ok, failed, tin, tout, day, month, last in rows:
            person = people.get(user_id)
            report.append({
                "user_id": user_id, "email": getattr(person, "email", None), "name": getattr(person, "name", None),
                "is_admin": bool(getattr(person, "is_admin", False)), "calls": int(calls or 0),
                "successes": int(ok or 0), "failures": int(failed or 0), "input_tokens": int(tin or 0),
                "output_tokens": int(tout or 0), "day_tokens": int(day or 0), "month_tokens": int(month or 0),
                "last_call_at": last.isoformat() + "Z" if last else None,
            })
        return report

    @staticmethod
    def routing_report(db, hours: int = 24) -> Dict[str, Any]:
        from sqlalchemy import Integer, cast, func
        from backend.app.models.llm_resources import LlmResourceEvent, LlmUsageEvent
        since = utcnow() - timedelta(hours=hours)
        by_provider = (db.query(LlmUsageEvent.provider, func.count(LlmUsageEvent.id),
                                func.sum(cast(LlmUsageEvent.status == "success", Integer)),
                                func.avg(LlmUsageEvent.latency_ms))
                       .filter(LlmUsageEvent.created_at >= since).group_by(LlmUsageEvent.provider).all())
        requests = (db.query(func.count(func.distinct(LlmUsageEvent.request_id)))
                    .filter(LlmUsageEvent.created_at >= since, LlmUsageEvent.request_id.isnot(None)).scalar()) or 0
        calls_in_requests = (db.query(func.count(LlmUsageEvent.id))
                             .filter(LlmUsageEvent.created_at >= since, LlmUsageEvent.request_id.isnot(None)).scalar()) or 0
        fallbacks = dict(db.query(LlmResourceEvent.reason, func.count(LlmResourceEvent.id))
                         .filter(LlmResourceEvent.created_at >= since, LlmResourceEvent.kind == "fallback_answer")
                         .group_by(LlmResourceEvent.reason).all())
        events = (db.query(LlmResourceEvent.kind, LlmResourceEvent.reason, func.count(LlmResourceEvent.id))
                  .filter(LlmResourceEvent.created_at >= since)
                  .group_by(LlmResourceEvent.kind, LlmResourceEvent.reason).all())
        recent = (db.query(LlmResourceEvent).filter(LlmResourceEvent.created_at >= since)
                  .order_by(LlmResourceEvent.created_at.desc()).limit(50).all())
        return {
            "hours": hours,
            "requests": int(requests),
            "avg_calls_per_request": round(calls_in_requests / requests, 2) if requests else None,
            "providers": [{"provider": p, "calls": int(c or 0), "successes": int(s or 0), "failures": int((c or 0) - (s or 0)),
                           "fallback_answers": int(fallbacks.get(p, 0)),
                           "avg_latency_ms": round(float(a), 1) if a is not None else None}
                          for p, c, s, a in by_provider],
            "event_counts": [{"kind": k, "reason": r, "count": int(n)} for k, r, n in events],
            "recent_events": [{"kind": e.kind, "reason": e.reason, "user_id": e.user_id,
                               "at": e.created_at.isoformat() + "Z", "detail": json.loads(e.detail) if e.detail else None}
                              for e in recent],
        }


accounting = UsageAccountingService()

