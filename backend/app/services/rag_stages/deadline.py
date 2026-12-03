"""
Hard shared deadline for the optional RAG steps (gap-closure design 2c, acceptance criterion AC2).

The extra retrieval hop and the corrective round of one question share one time budget
(settings.RAG_OPTIONAL_STAGE_BUDGET_MS, kept by StageTrace). Every optional retrieval and every optional rerank
receives the budget that is LEFT (StageTrace.optional_budget_remaining_ms) and runs through call_with_deadline: the
call runs in a daemon worker thread with a copy of the caller's context variables (per-request strict grounding,
answer language, token meter), and the caller stops waiting when that budget ends. A result that arrives later is
dropped: it is never returned or merged, and the pipeline continues with the evidence it already has
(trace note `deadline_exceeded`).

Own session: an optional retrieval runs with own_session=True. The worker opens its own database session from
`worker_session_factory` (default SessionLocal) and closes it in its `finally`, when the call really ends. It never
receives the request's session, so an abandoned call cannot touch it.

Worker cap across requests: an abandoned call keeps running, so repeated timeouts could pile up threads and
database sessions. A process-wide bounded semaphore of settings.RAG_OPTIONAL_WORKER_LIMIT slots (default 4) is
taken without blocking before a worker starts and released by the worker itself when it ends, not when the caller
stops waiting: a timed-out call keeps its slot (and its session) until it really finishes. If the worker cannot be
built or started, the caller releases the slot instead; either way it is released exactly once. When every slot is in
use the call is not started (DeadlineResult.busy), the optional step is skipped, the pipeline continues with the
evidence it already has (trace note `worker_slots_busy`). A limit of 0 or less switches the optional steps off.
Each process can therefore hold up to RAG_OPTIONAL_WORKER_LIMIT database connections for optional workers on top
of the request sessions.

Limitation (Python cannot do better): a thread cannot be killed. An abandoned retrieval or rerank runs on in the
background until it ends; its result is dropped, and it keeps its worker slot and its session until then. A call
blocked inside a database driver (a slow query, or the cold chunk-index build in RetrievalService._get_cache) or in
a model load (embedding model, cross-encoder) cannot be cancelled; the cold index build also holds the retrieval
cache lock, so other retrievals wait for it whatever the deadline. Tests prove with slow stubs that the pipeline is
not held past the deadline; the behavior of a real cold index build or a real driver call has not been exercised
(it needs PostgreSQL).
"""

import contextvars
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from backend.app.config import settings
from backend.app.database import SessionLocal

logger = logging.getLogger(__name__)

WORKER_THREAD_NAME = "rag-optional-step"

# Opens the worker's own database session (own_session=True). Module attribute so tests can replace it.
worker_session_factory: Callable[[], Any] = SessionLocal


@dataclass
class DeadlineResult:
    """finished: the call ended (returned, or raised: `error`) before the deadline. busy: no worker slot was free,
    so the call was never started. A call that was not started because no time was left, or that was still running
    at the deadline, has finished=False and busy=False."""

    finished: bool
    value: Any = None
    error: Optional[BaseException] = None
    busy: bool = False


_slots_lock = threading.Lock()
_slots: Optional[threading.BoundedSemaphore] = None
_slots_limit: Optional[int] = None


def reset_worker_slots() -> None:
    """Start a fresh slot count; the next call reads settings.RAG_OPTIONAL_WORKER_LIMIT again. Workers still running
    release into the count they took their slot from. Used between tests and after a changed limit."""
    global _slots, _slots_limit
    with _slots_lock:
        _slots, _slots_limit = None, None


def _take_slot() -> Optional[threading.BoundedSemaphore]:
    """One slot of the process-wide cap, taken without waiting; None when every slot is in use or the cap is 0."""
    global _slots, _slots_limit
    with _slots_lock:
        if _slots_limit is None:
            _slots_limit = int(settings.RAG_OPTIONAL_WORKER_LIMIT)
            _slots = threading.BoundedSemaphore(_slots_limit) if _slots_limit > 0 else None
        slots = _slots
    if slots is None or not slots.acquire(blocking=False):
        return None
    return slots


def call_with_deadline(
    fn: Callable[..., Any], timeout_ms: float, *args: Any, own_session: bool = False, **kwargs: Any,
) -> DeadlineResult:
    """Run fn(*args, **kwargs) in a daemon worker thread (copied context) and wait at most timeout_ms for it.
    timeout_ms <= 0 never starts the call. own_session: the worker calls fn(session, *args, **kwargs) with a session
    from worker_session_factory() and closes it when fn ends (never the request session). Exceptions of fn come back
    as `error`; a result that arrives after the deadline is dropped."""
    try:
        timeout_s = float(timeout_ms) / 1000.0
    except (TypeError, ValueError):
        timeout_s = 0.0
    if not timeout_s > 0:  # also NaN
        return DeadlineResult(finished=False)
    released = threading.Lock()  # made before the slot is taken, so nothing between acquire and `try` can fail

    def release_slot() -> None:
        """Give this call's slot back exactly once: from the worker's finally when it really ends, or from the
        caller when the worker never started. Whoever comes first releases; the other call is a no-op."""
        if released.acquire(blocking=False):
            slots.release()

    slots = _take_slot()
    if slots is None:
        return DeadlineResult(finished=False, busy=True)
    # Everything from taking the slot until the thread has started is guarded: a failure building the context
    # copy or the Thread, or starting it, frees the slot again (an Exception is the step's error, as before;
    # anything else, e.g. KeyboardInterrupt, propagates).
    try:
        session_factory = worker_session_factory if own_session else None  # read now: a later patch cannot reach it
        outcome: Dict[str, Any] = {}
        done = threading.Event()

        def work() -> None:
            session = None
            try:
                if session_factory is not None:
                    session = session_factory()
                    outcome["value"] = fn(session, *args, **kwargs)
                else:
                    outcome["value"] = fn(*args, **kwargs)
            except BaseException as exc:  # handed to the caller if it still waits; never raised in the thread
                outcome["error"] = exc
            finally:
                try:
                    if session is not None:
                        session.close()
                except Exception as exc:
                    logger.warning("Closing an optional-step worker session failed (%s)", type(exc).__name__)
                finally:
                    release_slot()  # only when the work has really ended (a timed-out call keeps its slot until then)
                    done.set()

        worker = threading.Thread(
            target=contextvars.copy_context().run, args=(work,), name=WORKER_THREAD_NAME, daemon=True,
        )
        worker.start()
    except BaseException as exc:  # e.g. the process cannot start another thread
        release_slot()
        if not isinstance(exc, Exception):
            raise
        return DeadlineResult(finished=True, error=exc)

    ends_at = time.perf_counter() + timeout_s
    while True:
        left = ends_at - time.perf_counter()
        if left <= 0:
            return DeadlineResult(finished=False)  # nothing reads `outcome` again: a late result is dropped
        if done.wait(left):
            break
    if "error" in outcome:
        return DeadlineResult(finished=True, error=outcome["error"])
    return DeadlineResult(finished=True, value=outcome.get("value"))


def _optional_call(trace: Any, fn: Callable[..., Any], *args: Any, own_session: bool = False,
                   **kwargs: Any) -> DeadlineResult:
    """call_with_deadline with the budget the trace has left; notes `worker_slots_busy` / `deadline_exceeded`."""
    result = call_with_deadline(fn, trace.optional_budget_remaining_ms(), *args, own_session=own_session, **kwargs)
    if result.busy:
        trace.note(worker_slots_busy=True)
        logger.info("Optional RAG step skipped: every optional worker slot is in use")
    elif not result.finished:
        trace.note(deadline_exceeded=True)
        logger.info("Optional RAG step stopped at the shared deadline; continuing with the evidence collected")
    return result


@dataclass
class OptionalStep:
    """One optional retrieval + rerank. ranked: the reranked passages, None when the step produced nothing.
    issued: the retrieval was handed to a worker (the query counts as asked). stop: the deadline was reached or no
    worker slot was free, so the caller starts no further optional step. score: the reranker's own score for the
    ranked passages (0.0 when there are none)."""

    ranked: Optional[List[Dict[str, Any]]] = None
    issued: bool = False
    stop: bool = False
    score: float = 0.0
    retrieval_metrics: Optional[Dict[str, Any]] = None


def run_optional_retrieval(
    retrieve: Callable[..., Any], rerank: Callable[..., Any], query: str, trace: Any, *,
    top_k: int, allowed_groups: Optional[Any], top_n: int, rerank_query: Optional[str] = None,
) -> OptionalStep:
    """The hop's and the corrective round's step: retrieve(session, query, top_k=, allowed_groups=) in a worker with
    its own session, then rerank(query, candidates, top_n=) in a worker, each with the budget that is left. A failed
    call skips only this step (it never adds evidence); a busy or timed-out call also stops the caller's loop.
    The candidates are ranked against `rerank_query` when given (the corrective round ranks a keyword follow-up
    against the original question or part, never against the follow-up), otherwise against `query`."""
    worker_metrics: Dict[str, Any] = {}

    def _retrieve_with_metrics(session, q, **kw):
        res = retrieve(session, q, **kw)
        owner = getattr(retrieve, "__self__", None)
        get_m = getattr(owner, "get_last_metrics", None)
        if callable(get_m):
            worker_metrics.update(get_m() or {})
        return res

    found = _optional_call(trace, _retrieve_with_metrics, query, own_session=True, top_k=top_k, allowed_groups=allowed_groups)
    if found.busy:
        return OptionalStep(stop=True)
    if not found.finished:
        return OptionalStep(issued=True, stop=True)
    if found.error is not None:
        logger.warning("Optional retrieval failed (%s); continuing", type(found.error).__name__)
        return OptionalStep(issued=True, retrieval_metrics=worker_metrics or None)
    if worker_metrics and hasattr(trace, "note"):
        trace.note(optional_retrieval_perf=worker_metrics)
    ranked = _optional_call(trace, rerank, rerank_query or query, found.value, top_n=top_n)
    if ranked.busy or not ranked.finished:
        return OptionalStep(issued=True, stop=True, retrieval_metrics=worker_metrics or None)
    error = ranked.error
    score = 0.0
    if error is None:
        try:
            passages, score, _ = ranked.value
        except (TypeError, ValueError) as exc:
            error = exc
    if error is not None:
        logger.warning("Optional rerank failed (%s); continuing", type(error).__name__)
        return OptionalStep(issued=True, retrieval_metrics=worker_metrics or None)
    try:
        score = float(score or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    return OptionalStep(ranked=list(passages or []), issued=True, score=score, retrieval_metrics=worker_metrics or None)
