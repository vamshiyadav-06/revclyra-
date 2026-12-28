"""RequestQueueManager: answers wait here when every provider is only temporarily out of capacity.

Used by LLMService when a provider walk produced no answer and the earliest moment any provider is expected to
have capacity again (cooldown with retry-after, per-minute window, open circuit, busy concurrency slots) is
within the wait limit. The answer keeps its own worker thread (the existing answer stream / detached producer),
so no HTTP request is held beyond the request deadline and the user's conversation context stays with it:

- join: one atomic step checks the user's and the global queue size and places the ticket in fair order
  (each answer a user already has waiting moves their next one back by LLM_QUEUE_FAIRNESS_SECONDS; high
  priority users move forward);
- wait: polls its rank; it may proceed when the expected capacity time has passed and it is among the first
  `release_batch` tickets; cancellation (DELETE /api/llm/queue/{id}) and expiry end the wait;
- leave: always, in a finally block.

Durability (Redis): the order, the tickets (owner, worker, request, the user's reservation, status) and an index
of all tickets live in Redis, so every worker sees the same queue and a worker restart loses nothing but the
answers that worker itself was running. A waiting ticket holds a short lease (LEASE_SECONDS) that its worker
renews while it waits; when a worker dies the lease runs out and the ticket leaves the order by itself, so it
never blocks other users. `recover_orphans` (run by every worker every RECOVERY_EVERY_SECONDS, and at startup)
then takes over such a ticket exactly once (HSETNX claim), but only when its worker has also stopped renewing its
heartbeat (WORKER_ALIVE_SECONDS): during a Redis outage live workers cannot renew either: it releases the user's reservation at once instead
of after its expiry, and marks the ticket "interrupted" so the user sees that this answer must be sent again
(GET /api/llm/queue). The answer itself is not re-run elsewhere: its conversation context and the client's
stream lived in the worker that died.

Duplicate execution: a ticket proceeds only after claiming it ("run"); recovery claims it as "recovered". The
claim is atomic, so a ticket is either run by its own worker or recovered, never both. A worker whose ticket
was recovered while it stalled stops waiting ("interrupted") and does not answer.

Users can see their waiting answers. The outcome is never a fabricated answer: either the provider walk runs
again, or the caller returns the normal "unavailable" response.
"""

import logging
import os
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from backend.app.services.llm_resources.manager import RequestScope, resource_manager
from backend.app.services.llm_resources.policy import registry

logger = logging.getLogger(__name__)

QUEUE = "r:queue"
QUEUE_EXPIRY = "r:queue:exp"
TICKETS = "r:queue:tickets"  # index of every ticket not yet finished (recovery scans it)
WORKERS = "r:workers"         # backend workers sharing this Redis (renewed by each worker's recovery loop)
POLL_SECONDS = 0.25
LEASE_SECONDS = 15.0          # a waiting ticket not renewed for this long belongs to a worker that stopped
TOUCH_EVERY_SECONDS = 1.0
RECOVERY_EVERY_SECONDS = 2.0
WORKER_ALIVE_SECONDS = 30.0   # a worker's heartbeat outlives a short Redis outage; only then is it considered gone
INTERRUPTED_VISIBLE_SECONDS = 600
WORKER_ID = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"


def _ticket_key(ticket_id: str) -> str:
    return f"r:queue:t:{ticket_id}"


def _cancel_key(ticket_id: str) -> str:
    return f"r:queue:cancel:{ticket_id}"


def _user_tickets_key(user_id: str) -> str:
    return f"r:queue:u:{user_id}"


class RequestQueueManager:
    def __init__(self, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time):
        self._sleep = sleep
        self._clock = clock
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.recovered = 0
        self._unforgotten: Deque[Tuple[str, str]] = deque(maxlen=50000)

    @property
    def store(self):
        return resource_manager.store

    @staticmethod
    def release_batch() -> int:
        policy = registry.policy()
        configured = sum(policy.limit(p, "max_concurrent") for p in policy.provider_limits)
        return max(2, min(configured, 20)) if configured else 4

    def wait(self, scope: Optional[RequestScope], retry_at: Optional[float], max_wait: float) -> str:
        """Block until this answer may try the providers again. Returns 'retry', or why it may not:
        'queue_disabled', 'not_temporary', 'user_queue_full', 'queue_full', 'cancelled', 'queue_timeout',
        'queue_unavailable' (Redis failed while waiting), 'interrupted' (taken over by recovery)."""
        policy = registry.policy()
        now = self._clock()
        if not policy.queue_enabled or max_wait <= 0:
            return "queue_disabled"
        if retry_at is None or retry_at - now > max_wait:
            return "not_temporary"
        owner = (scope.user_id if scope is not None and scope.user_id else "-")
        ticket_id = uuid.uuid4().hex
        member = f"{ticket_id}|{owner}"
        expires_at = now + max_wait
        priority = scope.priority if scope is not None else 1
        boost = max(0, priority - 1) * policy.queue_fairness_seconds * 2 - (policy.queue_fairness_seconds if priority <= 0 else 0)
        ticket = _ticket_key(ticket_id)
        try:
            # The ticket record exists before the ticket is in the order, so recovery can always handle it.
            self.store.hset(ticket, {"owner": owner, "worker": WORKER_ID, "joined_at": now, "retry_at": retry_at,
                                     "expires_at": expires_at, "status": "queued", "heartbeat_at": now,
                                     "request": scope.request_id if scope is not None else "",
                                     "reservation": (scope.member or "") if scope is not None else ""})
            self.store.expire(ticket, max_wait + INTERRUPTED_VISIBLE_SECONDS)
            self.store.sadd(TICKETS, ticket_id)
            if owner != "-":
                self.store.sadd(_user_tickets_key(owner), ticket_id)
                self.store.expire(_user_tickets_key(owner), max_wait + INTERRUPTED_VISIBLE_SECONDS)
            reason, rank = self.store.script("queue_join", [QUEUE, QUEUE_EXPIRY], [
                member, owner, now, min(expires_at, now + LEASE_SECONDS), policy.queue_max_per_user,
                policy.queue_max_size, policy.queue_fairness_seconds, boost])
        except Exception as exc:
            logger.warning("LLM queue unavailable (%s)", type(exc).__name__)
            self._forget(ticket_id, owner)
            return "queue_disabled"
        if reason != "ok":
            self._forget(ticket_id, owner)
            resource_manager._count(f"queue:{reason}")
            from backend.app.services.llm_resources.accounting import accounting
            accounting.record_event("queue_rejected", reason, user_id=None if owner == "-" else owner,
                                    request_id=scope.request_id if scope else None)
            return reason
        resource_manager._count("queue:joined")
        if scope is not None:
            scope.refusals.clear()
            scope.refused_slots.clear()
        outcome = "queue_unavailable"
        try:
            touched, last_position = now, None
            while True:
                now = self._clock()
                if self.store.get(_cancel_key(ticket_id)):
                    resource_manager._count("queue:cancelled")
                    outcome = "cancelled"
                    return outcome
                if now >= expires_at:
                    resource_manager._count("queue:timeout")
                    outcome = "queue_timeout"
                    return outcome
                if now - touched >= TOUCH_EVERY_SECONDS:
                    touched = now
                    state, _ = self.store.script("queue_touch", [QUEUE, QUEUE_EXPIRY, ticket],
                                                 [member, min(expires_at, now + LEASE_SECONDS), now])
                    if state == "claimed":
                        outcome = "interrupted"
                        return outcome
                _, position = self.store.script("queue_rank", [QUEUE, QUEUE_EXPIRY], [member, now])
                position = int(position)
                if position < 0:
                    # Out of the order: the lease ran out (this worker stalled) or it was recovered.
                    if self.store.hgetall(ticket).get("claim") == "recovered":
                        outcome = "interrupted"
                    else:
                        resource_manager._count("queue:timeout")
                        outcome = "queue_timeout"
                    return outcome
                if position != last_position:  # one write per change, not per poll
                    last_position = position
                    self.store.hset(ticket, {"position": position})
                if now >= retry_at and position < self.release_batch():
                    # Exactly one of "run" (here) and "recovered" (recover_orphans) wins this ticket.
                    if not self.store.hsetnx(ticket, "claim", "run"):
                        outcome = "interrupted"
                        return outcome
                    resource_manager._count("queue:released")
                    self.store.hset(ticket, {"status": "processing"})
                    outcome = "retry"
                    return outcome
                self._sleep(POLL_SECONDS)
        except Exception as exc:  # Redis went away while waiting: stop waiting, never wait on local state
            logger.warning("LLM queue unavailable while waiting (%s)", type(exc).__name__)
            return "queue_unavailable"
        finally:
            if outcome == "interrupted":
                resource_manager._count("queue:interrupted")
            try:
                self.store.script("release_member", [QUEUE, QUEUE_EXPIRY], [member])
            except Exception:
                pass
            if outcome != "interrupted":  # an interrupted ticket stays visible to its user
                self._forget(ticket_id, owner)

    def _forget(self, ticket_id: str, owner: str) -> bool:
        try:
            self.store.srem(TICKETS, ticket_id)
            if owner and owner != "-":
                self.store.srem(_user_tickets_key(owner), ticket_id)
            self.store.delete(_ticket_key(ticket_id))
            return True
        except Exception:
            # Redis down: retried by the recovery loop, so the ticket is not later mistaken for an interrupted one.
            self._unforgotten.append((ticket_id, owner))
            return False

    def retry_forget(self) -> int:
        done = 0
        while self._unforgotten:
            ticket_id, owner = self._unforgotten[0]
            try:
                self.store.srem(TICKETS, ticket_id)
                if owner and owner != "-":
                    self.store.srem(_user_tickets_key(owner), ticket_id)
                self.store.delete(_ticket_key(ticket_id))
            except Exception:
                return done
            self._unforgotten.popleft()
            done += 1
        return done

    # ------------------------------------------------------------------------------------------ recovery
    def recover_orphans(self) -> int:
        """Take over the waiting tickets of workers that stopped (lease not renewed for LEASE_SECONDS): release
        the user's reservation and mark the ticket interrupted. Each ticket is taken over once, by one worker."""
        now = self._clock()
        recovered = 0
        live_workers = None
        for ticket_id in self.store.smembers(TICKETS):
            ticket = _ticket_key(ticket_id)
            data = self.store.hgetall(ticket)
            if not data:
                self.store.srem(TICKETS, ticket_id)
                continue
            if data.get("status") != "queued":
                if data.get("claim"):
                    self.store.srem(TICKETS, ticket_id)
                continue
            try:
                heartbeat = float(data.get("heartbeat_at") or data.get("joined_at") or 0)
            except ValueError:
                heartbeat = 0.0
            if now - heartbeat < LEASE_SECONDS:
                continue
            # A ticket that missed its renewals is taken over only when its worker has stopped as well: during a
            # Redis outage live workers cannot renew either, and their answers must not be dropped.
            worker = data.get("worker")
            if worker == WORKER_ID:
                continue
            if live_workers is None:
                live_workers = set(self.store.script("live_members", [WORKERS], [now]))
            if worker in live_workers:
                continue
            if not self.store.hsetnx(ticket, "claim", "recovered"):
                continue  # its worker took it ("run") or another worker recovered it
            owner = data.get("owner") or "-"
            self.store.script("release_member", [QUEUE, QUEUE_EXPIRY], [f"{ticket_id}|{owner}"])
            reservation = data.get("reservation")
            if reservation and owner != "-":
                self.store.script("release_member", [resource_manager.user_live_key(owner),
                                                     resource_manager.GLOBAL_LIVE], [reservation])
            self.store.hset(ticket, {"status": "interrupted", "interrupted_at": now, "position": -1})
            self.store.expire(ticket, INTERRUPTED_VISIBLE_SECONDS)
            self.store.srem(TICKETS, ticket_id)
            recovered += 1
            resource_manager._count("queue:recovered")
            from backend.app.services.llm_resources.accounting import accounting
            try:
                waited = round(now - float(data.get("joined_at") or now), 1)
            except ValueError:
                waited = None
            accounting.record_event("queue_recovered", "worker_stopped", user_id=None if owner == "-" else owner,
                                    request_id=data.get("request") or None,
                                    detail={"worker": data.get("worker"), "waited_seconds": waited})
        if recovered:
            self.recovered += recovered
            logger.warning("[LLM QUEUE] Recovered %d waiting answer(s) of a stopped worker", recovered)
        return recovered

    def heartbeat(self) -> int:
        """Register this worker as sharing the limits; returns how many workers currently do."""
        now = self._clock()
        _, count = self.store.script("heartbeat", [WORKERS], [WORKER_ID, now + WORKER_ALIVE_SECONDS, now])
        return int(count)

    def workers(self) -> List[str]:
        return resource_manager.live_members(WORKERS)

    def start(self) -> None:
        """Background recovery in this worker (at startup, then every RECOVERY_EVERY_SECONDS)."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def run() -> None:
            while True:
                try:
                    self.heartbeat()
                    resource_manager.retry_failed_releases()
                    self.retry_forget()
                    self.recover_orphans()
                except Exception as exc:
                    logger.debug("LLM queue recovery skipped (%s)", type(exc).__name__)
                if self._stop.wait(RECOVERY_EVERY_SECONDS):
                    return

        self._thread = threading.Thread(target=run, name="llm-queue-recovery", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)

    # ------------------------------------------------------------------------------------------ user API
    @staticmethod
    def _ticket_view(ticket_id: str, data: Dict[str, str], position: Any) -> Dict[str, Any]:
        try:
            rank = int(float(position))
        except (TypeError, ValueError):
            rank = -1
        return {"id": ticket_id, "position": rank, "status": data.get("status", "queued"),
                "retry_at": float(data["retry_at"]) if data.get("retry_at") else None,
                "expires_at": float(data["expires_at"]) if data.get("expires_at") else None}

    def tickets_of(self, user_id: str) -> List[Dict[str, Any]]:
        now = self._clock()
        out, seen = [], set()
        for member in resource_manager.live_members(QUEUE_EXPIRY):
            ticket_id, _, owner = member.partition("|")
            if owner != user_id:
                continue
            data = self.store.hgetall(_ticket_key(ticket_id))
            try:
                _, position = self.store.script("queue_rank", [QUEUE, QUEUE_EXPIRY], [member, now])
            except Exception:
                position = data.get("position", -1)
            seen.add(ticket_id)
            out.append(self._ticket_view(ticket_id, data, position))
        # Answers interrupted by a worker restart stay listed (status "interrupted") until dismissed or expired.
        for ticket_id in self.store.smembers(_user_tickets_key(user_id)):
            if ticket_id in seen:
                continue
            data = self.store.hgetall(_ticket_key(ticket_id))
            if not data:
                self.store.srem(_user_tickets_key(user_id), ticket_id)
            elif data.get("owner") == user_id and data.get("status") == "interrupted":
                out.append(self._ticket_view(ticket_id, data, -1))
        return out

    def cancel(self, user_id: str, ticket_id: str) -> bool:
        data = self.store.hgetall(_ticket_key(ticket_id))
        if not data or data.get("owner") != user_id:
            return False
        if data.get("status") == "interrupted":
            self._forget(ticket_id, user_id)  # dismiss: nothing is running for it
            return True
        self.store.set(_cancel_key(ticket_id), "1", ttl=600)
        return True

    def size(self) -> int:
        return len(resource_manager.live_members(QUEUE_EXPIRY))


request_queue = RequestQueueManager()
