"""
AC2 (gap-closure design 2c): a hard shared deadline for the optional RAG steps (extra hop, corrective round) and a
process-wide cap on their worker threads (backend/app/services/rag_stages/deadline.py).

Deterministic by construction: workers block on threading.Event gates and the tests wait for conditions (with a
generous upper bound) instead of sleeping; short sleeps only simulate a slow call. Every gate a test closes is
opened again and the workers it started are joined, so no worker outlives its test.
"""

import contextvars
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from backend.app.config import settings
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.rag_service import RAGService, rag_service
from backend.app.services.rag_stages import deadline
from backend.app.services.rag_stages.adaptive_router import RetrievalMode
from backend.app.services.rag_stages.corrective_retrieval import run_corrective_round
from backend.app.services.rag_stages.deadline import DeadlineResult, call_with_deadline
from backend.app.services.rag_stages.evidence_quality import EvidenceAssessment, MissingItem
from backend.app.services.rag_stages.mode import effective_reference_mode, strict_grounding
from backend.app.services.rag_stages.trace import StageTrace
from backend.app.services.reranking_service import reranking_service
from backend.tests.offline_rag import KB_ROWS, RAG_QUESTION, offline_rag

WAIT = 5.0    # upper bound for waiting on a condition; reaching it means the test failed, never that it passed
SLOW = 10.0   # how long a "slow" stub blocks unless its gate is opened (always opened at the end of the test)
GROUPS = frozenset({"g1"})


# ---------- helpers ----------

class _Session:
    def __init__(self, owner: "_Sessions"):
        self.owner = owner
        self.opened_in = threading.current_thread()
        self.closed_in = None

    def close(self):
        with self.owner.lock:
            self.owner.closed += 1
        self.closed_in = threading.current_thread()


class _Sessions:
    """Stands in for the database: counts the sessions the workers open and close."""

    def __init__(self):
        self.lock = threading.Lock()
        self.opened = 0
        self.closed = 0
        self.max_open = 0
        self.made = []

    def factory(self):
        session = _Session(self)
        with self.lock:
            self.opened += 1
            self.max_open = max(self.max_open, self.opened - self.closed)
            self.made.append(session)
        return session


@pytest.fixture
def sessions(monkeypatch):
    recorder = _Sessions()
    monkeypatch.setattr(deadline, "worker_session_factory", recorder.factory)
    return recorder


class _Workers:
    """A callable for call_with_deadline: blocks on `gate` (if any) or sleeps `sleep` seconds, and counts how many
    of its calls run at the same time. `join()` waits until every worker it ran in has ended."""

    def __init__(self, gate=None, sleep=0.0):
        self.gate = gate
        self.sleep = sleep
        self.cond = threading.Condition()
        self.live = 0
        self.max_live = 0
        self.started = 0
        self.threads = []

    def __call__(self, *args, **kwargs):
        with self.cond:
            self.live += 1
            self.started += 1
            self.max_live = max(self.max_live, self.live)
            self.threads.append(threading.current_thread())
            self.cond.notify_all()
        try:
            if self.gate is not None:
                self.gate.wait(SLOW)
            elif self.sleep:
                time.sleep(self.sleep)
            return "done"
        finally:
            with self.cond:
                self.live -= 1
                self.cond.notify_all()

    def wait_started(self, count):
        with self.cond:
            return self.cond.wait_for(lambda: self.started >= count, WAIT)

    def join(self):
        for thread in list(self.threads):
            thread.join(WAIT)
            assert not thread.is_alive()


def _passage(text, chunk_id):
    return {"chunk_id": chunk_id, "chunk_text": text, "score": 0.8, "rerank_score": 0.8}


# ---------- call_with_deadline ----------

def test_a_call_that_finishes_in_time_returns_its_value():
    result = call_with_deadline(lambda a, b=0: a + b, 1000, 2, b=3)
    assert result == DeadlineResult(finished=True, value=5)
    assert result.error is None and result.busy is False


def test_a_slow_call_returns_unfinished_at_the_deadline_not_when_the_call_ends():
    gate = threading.Event()
    slow = _Workers(gate)  # blocks for SLOW seconds unless released
    try:
        started = time.perf_counter()
        result = call_with_deadline(slow, 100)
        elapsed = time.perf_counter() - started
        assert result == DeadlineResult(finished=False)
        assert elapsed < 1.0          # the caller stopped waiting at the 100 ms deadline
        assert elapsed >= 0.09        # and did wait for it
        assert slow.wait_started(1)
        assert slow.live == 1         # the abandoned call is still running (a thread cannot be killed)
    finally:
        gate.set()
        slow.join()


@pytest.mark.parametrize("timeout_ms", [0, -5])
def test_zero_remaining_budget_never_starts_the_call(sessions, timeout_ms):
    fn = MagicMock(return_value="never")
    started = time.perf_counter()
    result = call_with_deadline(fn, timeout_ms, "q", own_session=True)
    assert time.perf_counter() - started < 0.5
    assert result == DeadlineResult(finished=False)
    fn.assert_not_called()
    assert sessions.opened == 0


def test_errors_are_returned_not_raised():
    boom = ValueError("bad stub")

    def fail():
        raise boom

    result = call_with_deadline(fail, 1000)
    assert result.finished is True
    assert result.error is boom
    assert result.value is None and result.busy is False


def test_late_result_is_discarded():
    gate = threading.Event()
    late = [{"chunk_id": "late"}]
    returned = threading.Event()
    threads = []

    def slow():
        threads.append(threading.current_thread())
        try:
            gate.wait(SLOW)
            return late
        finally:
            returned.set()

    result = call_with_deadline(slow, 50)
    assert result == DeadlineResult(finished=False)
    gate.set()
    assert returned.wait(WAIT)
    for thread in threads:
        thread.join(WAIT)
    # The worker ended and returned its value; the result the caller holds never receives it.
    assert result.finished is False and result.value is None and result.error is None


def test_own_session_is_opened_and_closed_in_the_worker_and_is_not_the_request_session(sessions):
    request_db = object()
    seen = {}

    def retrieve(db, query, top_k=None, allowed_groups=None):
        seen.update(db=db, query=query, top_k=top_k, groups=allowed_groups, thread=threading.current_thread(),
                    closed_during_call=sessions.closed)
        return ["row"]

    result = call_with_deadline(retrieve, 1000, "q", own_session=True, top_k=3, allowed_groups=GROUPS)
    assert result == DeadlineResult(finished=True, value=["row"])
    assert sessions.opened == 1 and sessions.closed == 1
    session = sessions.made[0]
    assert seen["db"] is session and seen["db"] is not request_db
    assert (seen["query"], seen["top_k"], seen["groups"]) == ("q", 3, GROUPS)
    assert seen["thread"] is not threading.current_thread()
    assert session.opened_in is seen["thread"] and session.closed_in is seen["thread"]
    assert seen["closed_during_call"] == 0


def test_without_own_session_no_session_is_opened(sessions):
    result = call_with_deadline(lambda query: query.upper(), 1000, "q")
    assert result.value == "Q"
    assert sessions.opened == 0


def test_context_variables_reach_the_worker(monkeypatch):
    monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", True)
    var = contextvars.ContextVar("deadline_test_var", default="unset")
    token = var.set("request value")
    try:
        with strict_grounding(True):
            inside = call_with_deadline(lambda: (var.get(), effective_reference_mode()), 1000)
        outside = call_with_deadline(lambda: (var.get(), effective_reference_mode()), 1000)
    finally:
        var.reset(token)
    assert inside.value == ("request value", False)   # the per-request strict override reaches the worker
    assert outside.value == ("request value", True)

    def change():
        var.set("changed in the worker")
        return var.get()

    assert call_with_deadline(change, 1000).value == "changed in the worker"
    assert var.get() == "unset"   # the worker runs in a copy: nothing leaks back into the request


# ---------- the worker cap across requests ----------

def test_all_worker_slots_busy_skips_the_step_at_once(sessions, monkeypatch):
    monkeypatch.setattr(settings, "RAG_OPTIONAL_WORKER_LIMIT", 2)
    gate = threading.Event()
    blocked = _Workers(gate)
    results = []
    callers = [
        threading.Thread(target=lambda: results.append(call_with_deadline(blocked, WAIT * 1000, own_session=True)))
        for _ in range(2)
    ]
    try:
        for caller in callers:
            caller.start()
        assert blocked.wait_started(2)   # two calls in flight, each holding a slot and a session

        third = MagicMock(return_value="never")
        started = time.perf_counter()
        result = call_with_deadline(third, WAIT * 1000, own_session=True)
        assert time.perf_counter() - started < 1.0   # skipped at once, not after the timeout
        assert result == DeadlineResult(finished=False, busy=True)
        third.assert_not_called()
        assert sessions.opened == 2      # no session for the skipped call
    finally:
        gate.set()
        for caller in callers:
            caller.join(WAIT)
        blocked.join()
    assert [r.finished for r in results] == [True, True]
    assert sessions.closed == 2


def test_a_timed_out_call_keeps_its_slot_until_the_worker_ends_then_frees_it(sessions, monkeypatch):
    monkeypatch.setattr(settings, "RAG_OPTIONAL_WORKER_LIMIT", 1)
    gate = threading.Event()
    first = _Workers(gate)
    try:
        timed_out = call_with_deadline(first, 50, own_session=True)
        assert timed_out == DeadlineResult(finished=False)
        assert first.wait_started(1)
        assert first.live == 1
        assert (sessions.opened, sessions.closed) == (1, 0)   # the abandoned worker still holds its own session

        second = MagicMock(return_value="never")
        busy = call_with_deadline(second, 1000, own_session=True)
        assert busy == DeadlineResult(finished=False, busy=True)
        second.assert_not_called()
        assert sessions.opened == 1
    finally:
        gate.set()
        first.join()
    assert sessions.closed == 1   # the worker closed its session when it really ended

    third = call_with_deadline(lambda session: "ran", 1000, own_session=True)
    assert third == DeadlineResult(finished=True, value="ran")


def test_repeated_timeouts_never_exceed_the_limit_of_live_workers(sessions, monkeypatch):
    monkeypatch.setattr(settings, "RAG_OPTIONAL_WORKER_LIMIT", 2)
    workers = _Workers()
    outcomes = []
    for cycle in range(3):
        workers.gate = threading.Event()
        try:
            for _ in range(10):
                outcomes.append(call_with_deadline(workers, 10, own_session=True))
                assert sessions.opened - sessions.closed <= 2
            assert workers.wait_started(2 * (cycle + 1))
            assert workers.live == 2
            assert sessions.opened - sessions.closed == 2
        finally:
            workers.gate.set()
            workers.join()
    # Per cycle: the first two calls start and time out (their workers keep the slots), the other eight are busy.
    assert sum(1 for r in outcomes if r == DeadlineResult(finished=False)) == 6
    assert sum(1 for r in outcomes if r.busy) == 24

    # Slow calls without gates: whatever the timing, never more than the limit at once.
    slow = _Workers(sleep=0.03)
    for _ in range(30):
        call_with_deadline(slow, 5, own_session=True)
        assert sessions.opened - sessions.closed <= 2
    slow.join()
    assert slow.started >= 2
    assert workers.max_live <= 2 and slow.max_live <= 2
    assert sessions.max_open <= 2
    assert sessions.opened == sessions.closed


def test_concurrent_requests_share_the_cap(sessions, monkeypatch):
    monkeypatch.setattr(settings, "RAG_OPTIONAL_WORKER_LIMIT", 2)
    gate = threading.Event()
    blocked = _Workers(gate)
    barrier = threading.Barrier(6)
    arrived = threading.Condition()
    results = []

    def request():
        barrier.wait(WAIT)
        result = call_with_deadline(blocked, WAIT * 1000, own_session=True)
        with arrived:
            results.append(result)
            arrived.notify_all()

    requests = [threading.Thread(target=request) for _ in range(6)]
    try:
        for thread in requests:
            thread.start()
        with arrived:
            assert arrived.wait_for(lambda: len(results) >= 4, WAIT)
        assert blocked.wait_started(2)
        assert len(results) == 4 and all(r == DeadlineResult(finished=False, busy=True) for r in results)
        assert blocked.live == 2 and blocked.max_live == 2
        assert sessions.opened == 2
    finally:
        gate.set()
        for thread in requests:
            thread.join(WAIT)
        blocked.join()
    assert sum(1 for r in results if r.finished) == 2
    assert sum(1 for r in results if r.busy) == 4
    assert blocked.started == 2 and blocked.max_live == 2
    assert (sessions.opened, sessions.closed) == (2, 2)


def test_slot_is_released_when_the_worker_raises(sessions, monkeypatch):
    monkeypatch.setattr(settings, "RAG_OPTIONAL_WORKER_LIMIT", 1)

    def fail(session):
        raise RuntimeError("driver error")

    failed = call_with_deadline(fail, 1000, own_session=True)
    assert failed.finished is True and isinstance(failed.error, RuntimeError)
    assert (sessions.opened, sessions.closed) == (1, 1)   # closed although the call raised

    after = call_with_deadline(lambda session: "next", 1000, own_session=True)
    assert after == DeadlineResult(finished=True, value="next")


def test_a_failing_session_factory_is_an_error_and_frees_the_slot(monkeypatch):
    monkeypatch.setattr(settings, "RAG_OPTIONAL_WORKER_LIMIT", 1)

    def no_database():
        raise ConnectionError("pool exhausted")

    monkeypatch.setattr(deadline, "worker_session_factory", no_database)
    fn = MagicMock()
    failed = call_with_deadline(fn, 1000, own_session=True)
    assert failed.finished is True and isinstance(failed.error, ConnectionError)
    fn.assert_not_called()
    assert call_with_deadline(lambda: "next", 1000) == DeadlineResult(finished=True, value="next")


class _Abort(BaseException):
    """Not an Exception (like KeyboardInterrupt): must propagate, and must still free the slot."""


def _assert_slot_free_again():
    """With RAG_OPTIONAL_WORKER_LIMIT=1: the one slot is free again, so the next call runs (not busy)."""
    assert call_with_deadline(lambda: "next", 1000) == DeadlineResult(finished=True, value="next")


def test_a_thread_that_fails_to_start_frees_its_slot_and_opens_no_session(sessions, monkeypatch):
    """Existing semantics kept: an Exception from Thread.start is the step's error, never raised."""
    monkeypatch.setattr(settings, "RAG_OPTIONAL_WORKER_LIMIT", 1)
    fn = MagicMock()

    def cannot_start(self):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", cannot_start)
        failed = call_with_deadline(fn, 1000, own_session=True)
    assert failed.finished is True and isinstance(failed.error, RuntimeError)
    fn.assert_not_called()
    assert sessions.opened == 0
    _assert_slot_free_again()


def test_a_base_exception_while_starting_the_thread_propagates_and_frees_the_slot(sessions, monkeypatch):
    monkeypatch.setattr(settings, "RAG_OPTIONAL_WORKER_LIMIT", 1)
    fn = MagicMock()

    def interrupted(self):
        raise _Abort()

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", interrupted)
        with pytest.raises(_Abort):
            call_with_deadline(fn, 1000, own_session=True)
    fn.assert_not_called()
    assert sessions.opened == 0
    _assert_slot_free_again()


@pytest.mark.parametrize("target", ["copy_context", "thread_init"])
def test_a_failure_while_building_the_worker_frees_the_slot(sessions, monkeypatch, target):
    """Between taking the slot and starting the thread nothing may leak it: building the context copy or the Thread
    failing frees the slot again (an Exception is the step's error, like a start failure)."""
    monkeypatch.setattr(settings, "RAG_OPTIONAL_WORKER_LIMIT", 1)
    fn = MagicMock()

    def broken(*_args, **_kwargs):
        raise RuntimeError("worker could not be built")

    with monkeypatch.context() as patched:
        if target == "copy_context":
            patched.setattr(deadline.contextvars, "copy_context", broken)
        else:
            patched.setattr(threading.Thread, "__init__", broken)
        failed = call_with_deadline(fn, 1000, own_session=True)
    assert failed.finished is True and isinstance(failed.error, RuntimeError)
    fn.assert_not_called()
    assert sessions.opened == 0
    _assert_slot_free_again()


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_of_zero_or_less_disables_the_optional_steps(sessions, monkeypatch, limit):
    monkeypatch.setattr(settings, "RAG_OPTIONAL_WORKER_LIMIT", limit)
    fn = MagicMock()
    assert call_with_deadline(fn, 1000, own_session=True) == DeadlineResult(finished=False, busy=True)
    assert call_with_deadline(fn, 1000) == DeadlineResult(finished=False, busy=True)
    fn.assert_not_called()
    assert sessions.opened == 0


def test_worker_limit_setting_defaults_to_four():
    import os
    if "RAG_OPTIONAL_WORKER_LIMIT" in os.environ:
        pytest.skip("RAG_OPTIONAL_WORKER_LIMIT is set in this environment")
    assert settings.RAG_OPTIONAL_WORKER_LIMIT == 4


# ---------- the trace's shared budget ----------

def test_remaining_budget_counts_the_running_optional_stage():
    trace = StageTrace(optional_budget_ms=1000)
    assert trace.optional_budget_remaining_ms() == 1000
    assert trace.optional_budget_exceeded() is False
    with trace.stage("hop", optional=True):
        time.sleep(0.05)
        inside = trace.optional_budget_remaining_ms()
        assert inside <= 1000 - 50   # time spent in the running stage already counts
    after = trace.optional_budget_remaining_ms()
    assert after <= inside
    with trace.stage("generation"):
        time.sleep(0.02)
    assert trace.optional_budget_remaining_ms() == after   # a non-optional stage spends nothing


def test_budget_exceeded_when_nothing_is_left():
    assert StageTrace(optional_budget_ms=0).optional_budget_exceeded() is True
    assert StageTrace(optional_budget_ms=0).optional_budget_remaining_ms() == 0.0
    trace = StageTrace(optional_budget_ms=5)
    with trace.stage("corrective", optional=True):
        time.sleep(0.02)
    assert trace.optional_budget_remaining_ms() == 0.0   # never negative
    assert trace.optional_budget_exceeded() is True
    assert trace.optional_budget_left() is False


# ---------- hop and corrective steps ----------

ASPECTS = [
    "How does Convergent Invoicing post documents to FI-CA",
    "How are failed billing runs restarted",
]
IDENTIFIER_TEXT = "Check DFKKOP, DFKKKO, ERDK, BUT000 and VKONT after the run; also FP04 and FPE1 monitor it."


def _hop_service(monkeypatch, follow_up):
    """A RAGService whose first-round retrieval (each part's own text) answers at once with a passage naming
    identifiers, so the hop plans follow-ups; `follow_up(db, query)` answers the hop's queries."""
    service = RAGService()
    calls = []

    def retrieve(db, query, top_k=None, allowed_groups=None):
        calls.append({"query": query, "db": db, "groups": allowed_groups})
        if query in ASPECTS:
            return [_passage(IDENTIFIER_TEXT, f"first-{ASPECTS.index(query)}")]
        return follow_up(db, query)

    def rerank(query, rows, top_n=4):
        return [dict(r) for r in rows][:top_n], 0.8, True

    monkeypatch.setattr(RAGService, "split_question_aspects", staticmethod(lambda q: list(ASPECTS)))
    monkeypatch.setattr(service.retrieval, "retrieve", retrieve)
    monkeypatch.setattr(reranking_service, "rerank_kb", rerank)
    monkeypatch.setattr(settings, "RAG_MAX_EXTRA_HOPS", 1)
    monkeypatch.setattr(settings, "RAG_MAX_HOP_QUERIES", 3)
    return service, calls


def _module_assessment():
    return EvidenceAssessment(passages=[], sufficient=False, missing=[
        MissingItem("module", "FI-CA"), MissingItem("module", "Contract Accounting"),
    ])


def _fast_rerank(query, candidates, top_n=4):
    return [dict(c) for c in candidates][:top_n], 0.86, True


EXISTING = {"chunk_id": "chunk-ci-1", "chunk_text": "kept", "rerank_score": 0.5, "question_aspect": RAG_QUESTION}


def test_busy_hop_and_corrective_steps_continue_with_collected_evidence_and_note_worker_slots_busy(
        sessions, monkeypatch):
    monkeypatch.setattr(settings, "RAG_OPTIONAL_WORKER_LIMIT", 1)
    hop_rows = MagicMock(return_value=[_passage("hop", "hop-1")])
    service, calls = _hop_service(monkeypatch, hop_rows)
    gate = threading.Event()
    holder = _Workers(gate)
    occupier = threading.Thread(target=lambda: call_with_deadline(holder, WAIT * 1000))
    try:
        occupier.start()
        assert holder.wait_started(1)   # another request's optional worker holds the only slot

        hop_trace = StageTrace(optional_budget_ms=3000)
        kept, _score, aspect_results = service._retrieve_aspect_evidence(
            MagicMock(), "q", 5, allowed_groups=GROUPS, mode=RetrievalMode.MULTI_HOP, trace=hop_trace,
        )
        assert [c["query"] for c in calls] == ASPECTS     # no hop query was started
        hop_rows.assert_not_called()
        assert {p["chunk_id"] for p in kept} == {"first-0", "first-1"}   # the first-round evidence is kept
        notes = hop_trace.as_dict()["notes"]
        assert notes["worker_slots_busy"] is True and notes["hops"] == 0
        assert "deadline_exceeded" not in notes

        corrective_retrieve = MagicMock(return_value=[dict(r) for r in KB_ROWS])
        corrective_trace = StageTrace(optional_budget_ms=3000)
        queried = set()
        existing = dict(EXISTING)
        merged = run_corrective_round(
            corrective_retrieve, _fast_rerank, MagicMock(), RAG_QUESTION, _module_assessment(), [existing],
            GROUPS, corrective_trace, queried=queried,
        )
        corrective_retrieve.assert_not_called()
        assert merged == [existing] and queried == set()   # nothing was asked, the evidence is unchanged
        assert corrective_trace.as_dict()["notes"]["worker_slots_busy"] is True
        assert sessions.opened == 0
    finally:
        gate.set()
        occupier.join(WAIT)
        holder.join()


def test_hop_and_corrective_retrieval_use_a_worker_session_not_the_request_session(sessions, monkeypatch):
    service, calls = _hop_service(monkeypatch, lambda db, query: [_passage("hop", f"hop-{query[:6]}")])
    request_db = object()
    service._retrieve_aspect_evidence(
        request_db, "q", 5, allowed_groups=GROUPS, mode=RetrievalMode.MULTI_HOP,
        trace=StageTrace(optional_budget_ms=3000),
    )
    first_round = [c for c in calls if c["query"] in ASPECTS]
    hop = [c for c in calls if c["query"] not in ASPECTS]
    assert hop and all(c["groups"] == GROUPS for c in calls)
    assert all(c["db"] is request_db for c in first_round)   # the first round is not optional: unchanged
    assert all(c["db"] is not request_db and c["db"] in sessions.made for c in hop)
    assert sessions.opened == sessions.closed == len(hop)

    seen = []

    def retrieve(db, query, top_k=None, allowed_groups=None):
        seen.append((db, allowed_groups))
        return [dict(r) for r in KB_ROWS]

    run_corrective_round(retrieve, _fast_rerank, request_db, RAG_QUESTION, _module_assessment(), [],
                         GROUPS, StageTrace(optional_budget_ms=3000))
    assert seen and all(db is not request_db and db in sessions.made for db, _ in seen)
    assert all(groups == GROUPS for _, groups in seen)
    assert sessions.opened == sessions.closed


# ---------- pipeline ----------

TWO_PART_QUESTION = (
    "How do I configure the posting area for Convergent Invoicing to FI-CA step by step? "
    "How do I restart failed billing runs in Convergent Invoicing?"
)
RUN_ROW = {
    "chunk_id": "chunk-run-1", "document_id": "doc-2", "document_name": "SAP CI2.pdf",
    "source_type": "knowledge_base", "page_number": 40, "section": "Billing runs",
    "chunk_text": "Failed billing runs are restarted after the error is corrected; FPE1 shows the posted documents.",
    "snippet": "Failed billing runs are restarted after the error is corrected.", "score": 0.4,
}
HOP_ROW = {
    "chunk_id": "chunk-run-2", "document_id": "doc-2", "document_name": "SAP CI2.pdf",
    "source_type": "knowledge_base", "page_number": 41, "section": "Billing runs",
    "chunk_text": "FPE1 lists the documents posted by a restarted billing run.",
    "snippet": "FPE1 lists the documents posted by a restarted billing run.", "score": 0.9,
}


def _weak_confidence(query, passages):
    return {"confidence": 0.0, "should_trigger_tavily": True, "reason": "stub"}


def _strong_confidence(query, passages):
    return {"confidence": 0.95, "should_trigger_tavily": False, "signals": {}, "reason": "stub"}


def test_slow_hop_retrieval_does_not_hold_the_answer_past_the_budget_and_keeps_collected_evidence(rag_stages_on):
    part_a, part_b = RAGService.split_question_aspects(TWO_PART_QUESTION)
    gate = threading.Event()
    hop_started = threading.Event()
    hop_threads = []

    def retrieve(db, query, top_k=None, **kwargs):
        if query == part_a:
            return [dict(r) for r in KB_ROWS]
        if query == part_b:
            return [dict(RUN_ROW)]
        hop_threads.append(threading.current_thread())
        hop_started.set()
        gate.wait(SLOW)   # a slow hop retrieval (cold index, slow driver)
        return [dict(HOP_ROW)]

    kept = []

    def spy(*args, **kwargs):
        out = RAGService._retrieve_aspect_evidence(rag_service, *args, **kwargs)
        kept.append([p["chunk_id"] for p in out[0]])
        return out

    try:
        with offline_rag(), \
                patch.object(settings, "RAG_OPTIONAL_STAGE_BUDGET_MS", 300), \
                patch.object(settings, "RAG_MAX_EXTRA_HOPS", 1), \
                patch.object(settings, "RAG_MAX_HOP_QUERIES", 3), \
                patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_strong_confidence), \
                patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve), \
                patch.object(rag_service, "_retrieve_aspect_evidence", side_effect=spy):
            started = time.perf_counter()
            result = rag_service.process_query(db=MagicMock(), query=TWO_PART_QUESTION)
            elapsed = time.perf_counter() - started
        assert hop_started.wait(WAIT)  # the hop query really started
    finally:
        gate.set()
        for thread in hop_threads:
            thread.join(WAIT)
    assert len(hop_threads) == 1       # the timed-out hop query stopped the hop
    stages_ms = result["diagnostics"]["stage_trace"]["stages_ms"]
    assert stages_ms["hop"] < 2000     # the hop stopped waiting at its 300 ms budget
    assert elapsed < SLOW              # the answer never waited for the hop retrieval (it blocks for SLOW s)
    notes = result["diagnostics"]["stage_trace"]["notes"]
    assert notes["route_mode"] == "multi_hop"
    assert notes["deadline_exceeded"] is True
    assert {"chunk-ci-1", "chunk-ci-2", "chunk-run-1"} <= set(kept[0])   # the first-round evidence is kept
    assert "chunk-run-2" not in kept[0]                                   # the late hop result is not
    assert result["answer"]


def test_slow_corrective_rerank_is_abandoned_and_its_candidates_are_not_merged():
    gate = threading.Event()
    rerank_started = threading.Event()
    rerank_threads = []
    late_rows = [{"chunk_id": "late-1", "chunk_text": "Late corrective passage.", "score": 0.99}]

    def retrieve(db, query, top_k=None, **kwargs):
        return [dict(r) for r in late_rows]

    def slow_rerank(query, candidates, top_n=4):
        rerank_threads.append(threading.current_thread())
        rerank_started.set()
        gate.wait(SLOW)
        return [dict(c, rerank_score=0.99) for c in candidates], 0.99, True

    existing = dict(EXISTING)
    passages = [existing]
    aspects = [{"aspect": RAG_QUESTION, "score": 0.4, "evidence_count": 1}]
    trace = StageTrace(optional_budget_ms=300)
    try:
        with patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve), \
                patch("backend.app.services.rag_service.reranking_service.rerank_kb", side_effect=slow_rerank), \
                patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence):
            started = time.perf_counter()
            out_passages, _assessment, _confidence, _score = rag_service._corrective_retrieval(
                MagicMock(), RAG_QUESTION, _module_assessment(), passages, aspects,
                {"confidence": 0.0, "should_trigger_tavily": True}, 0.4, GROUPS, trace,
            )
            elapsed = time.perf_counter() - started
        assert rerank_started.wait(WAIT)
    finally:
        gate.set()
        for thread in rerank_threads:
            thread.join(WAIT)
    assert elapsed < SLOW / 2
    assert len(rerank_threads) == 1    # the round stopped: the second follow-up was never started
    assert [p["chunk_id"] for p in out_passages] == ["chunk-ci-1"]
    assert passages == [existing] and "corrective" not in existing
    assert aspects[0]["evidence_count"] == 1
    notes = trace.as_dict()["notes"]
    assert notes["deadline_exceeded"] is True
    # The abandoned rerank has ended by now; nothing it returned reached the evidence.
    assert [p["chunk_id"] for p in out_passages] == ["chunk-ci-1"]


def test_remaining_budget_is_shared_between_hop_and_corrective_round(sessions, monkeypatch):
    timeouts = []
    original = deadline.call_with_deadline

    def recording(fn, timeout_ms, *args, **kwargs):
        timeouts.append(timeout_ms)
        return original(fn, timeout_ms, *args, **kwargs)

    monkeypatch.setattr(deadline, "call_with_deadline", recording)

    def slowish_hop(db, query):
        time.sleep(0.3)   # finishes well inside its budget
        return [_passage("hop", "hop-1")]

    service, _calls = _hop_service(monkeypatch, slowish_hop)
    monkeypatch.setattr(settings, "RAG_MAX_HOP_QUERIES", 1)
    trace = StageTrace(optional_budget_ms=1000)
    service._retrieve_aspect_evidence(
        MagicMock(), "q", 5, allowed_groups=GROUPS, mode=RetrievalMode.MULTI_HOP, trace=trace,
    )
    assert len(timeouts) == 2          # one hop query: its retrieval and its rerank
    hop_retrieval, hop_rerank = timeouts
    assert 900 < hop_retrieval <= 1000
    assert hop_rerank <= hop_retrieval - 250    # the rerank gets what the retrieval left
    assert trace.as_dict()["optional_ms"] >= 300
    left_by_hop = trace.optional_budget_remaining_ms()   # unrounded; it only ever decreases from here
    assert left_by_hop <= 1000 - 300

    run_corrective_round(
        lambda db, query, top_k=None, allowed_groups=None: [dict(r) for r in KB_ROWS], _fast_rerank,
        MagicMock(), RAG_QUESTION, _module_assessment(), [], GROUPS, trace, max_queries=1,
    )
    assert len(timeouts) == 4
    corrective_retrieval = timeouts[2]
    assert corrective_retrieval <= left_by_hop   # what the hop left, no fresh budget
    assert corrective_retrieval < 1000 - 250


def test_a_hop_that_reaches_the_deadline_leaves_nothing_for_the_corrective_round(sessions, monkeypatch):
    gate = threading.Event()
    slow = _Workers(gate)
    service, _calls = _hop_service(monkeypatch, lambda db, query: slow(db, query) and [])
    trace = StageTrace(optional_budget_ms=200)
    corrective_retrieve = MagicMock(return_value=[dict(r) for r in KB_ROWS])
    try:
        service._retrieve_aspect_evidence(
            MagicMock(), "q", 5, allowed_groups=GROUPS, mode=RetrievalMode.MULTI_HOP, trace=trace,
        )
        assert slow.wait_started(1)
        assert slow.started == 1       # the timed-out hop query stopped the hop: no further query
        assert trace.optional_budget_exceeded() is True
        with patch.object(rag_service.retrieval, "retrieve", corrective_retrieve), \
                patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence):
            rag_service._corrective_retrieval(
                MagicMock(), RAG_QUESTION, _module_assessment(), [], [{"aspect": RAG_QUESTION, "score": 0.0,
                                                                      "evidence_count": 0}],
                {"confidence": 0.0, "should_trigger_tavily": True}, 0.0, GROUPS, trace,
            )
    finally:
        gate.set()
        slow.join()
    corrective_retrieve.assert_not_called()
    notes = trace.as_dict()["notes"]
    assert notes["deadline_exceeded"] is True and notes["corrective_skipped"] == "budget"


def test_a_corrective_round_cut_short_starts_no_further_round(monkeypatch):
    """With more than one corrective round allowed, a round whose second query found no free worker slot (or hit
    the deadline) ends the corrective retrieval: no further round starts another optional step."""
    monkeypatch.setattr(settings, "RAG_MAX_CORRECTIVE_ROUNDS", 2)
    neutral = {"chunk_id": "neutral-1", "chunk_text": "Customizing settings are maintained per client.",
               "rerank_score": 0.5}
    steps = MagicMock(side_effect=[
        deadline.OptionalStep(ranked=[dict(neutral)], issued=True),
        deadline.OptionalStep(stop=True),   # busy: nothing was started
        deadline.OptionalStep(ranked=[], issued=True),
    ])
    monkeypatch.setattr(deadline, "run_optional_retrieval", steps)
    trace = StageTrace(optional_budget_ms=10_000)
    with patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence):
        out_passages, assessment, _confidence, _score = rag_service._corrective_retrieval(
            MagicMock(), RAG_QUESTION, _module_assessment(), [],
            [{"aspect": RAG_QUESTION, "score": 0.0, "evidence_count": 0}],
            {"confidence": 0.0, "should_trigger_tavily": True}, 0.0, GROUPS, trace,
        )
    assert assessment.sufficient is False and assessment.missing   # a second round would have had work
    assert steps.call_count == 2
    assert [p["chunk_id"] for p in out_passages] == ["neutral-1"]   # what the round found is kept
    assert trace.as_dict()["notes"]["corrective_rounds"] == 1


def test_deadline_exceeded_is_noted_in_the_trace(rag_stages_on):
    gate = threading.Event()
    follow_up_started = threading.Event()
    follow_up_threads = []

    def retrieve(db, query, top_k=None, **kwargs):
        if query == RAG_QUESTION:
            return []
        follow_up_threads.append(threading.current_thread())
        follow_up_started.set()
        gate.wait(SLOW)
        return [dict(r) for r in KB_ROWS]

    try:
        with offline_rag(), \
                patch.object(settings, "RAG_OPTIONAL_STAGE_BUDGET_MS", 150), \
                patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
                patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve):
            started = time.perf_counter()
            result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
            elapsed = time.perf_counter() - started
        assert follow_up_started.wait(WAIT)
    finally:
        gate.set()
        for thread in follow_up_threads:
            thread.join(WAIT)
    assert len(follow_up_threads) == 1   # the timed-out follow-up stopped the round
    assert elapsed < SLOW
    trace = result["diagnostics"]["stage_trace"]
    assert trace["stages_ms"]["corrective"] < 2000   # stopped waiting at the 150 ms budget
    assert trace["notes"]["deadline_exceeded"] is True
    assert trace["notes"]["corrective_rounds"] == 1
    assert "corrective" in trace["stages_ms"]

    # Control: the same question with fast follow-ups records no deadline.
    with offline_rag(), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve",
                         side_effect=lambda db, q, top_k=None, **kw: [] if q == RAG_QUESTION else [dict(r) for r in KB_ROWS]):
        fast = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert "deadline_exceeded" not in fast["diagnostics"]["stage_trace"]["notes"]
    assert fast["diagnostics"]["stage_trace"]["notes"]["corrective_rounds"] == 1
