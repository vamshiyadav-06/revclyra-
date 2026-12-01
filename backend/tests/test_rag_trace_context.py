"""Trace id on every log line of an answer (rag_stages/trace_context.py).

The wrapper sets a ContextVar around each step of the answer generator and resets it in a `finally` before the
step's event is handed on. The detached stream runs the whole generator on its own thread with a copied context
and closes it on cancellation, and a consumer may run each step in a different context, so the tests drive the
wrapper in exactly those ways. No sleeps: ordering is forced with Events and Barriers.
"""

import contextvars
import io
import json
import logging
import re
import threading
from typing import Any, Dict, Generator, List
from unittest.mock import MagicMock

import pytest

from backend.app.config import settings
from backend.app.logging_config import AppLogFormatter, setup_logging
from backend.app.services.detached_stream import detached, stream_cancellations
from backend.app.services.public_payload import public_done_event
from backend.app.services.rag_service import rag_service
from backend.app.services.rag_stages.trace_context import (
    TraceLogFilter,
    current_trace_id,
    run_in_trace_context,
)
from backend.tests.offline_rag import RAG_QUESTION, offline_rag
from backend.tests.test_logging_privacy import restore_logging  # noqa: F401  (fixture)

TEST_LOGGER = "test.rag_trace_context"
WAIT_SECONDS = 10


class _Capture(logging.Handler):
    """Like the app's console handler (trace filter + AppLogFormatter): `messages` are the formatted lines, `raw`
    the untouched record messages, both collected in the emitting thread."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.messages: List[str] = []
        self.raw: List[str] = []
        self.addFilter(TraceLogFilter())
        self.setFormatter(AppLogFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        self.raw.append(record.getMessage())
        self.messages.append(self.format(record))


@pytest.fixture
def trace_on(monkeypatch):
    monkeypatch.setattr(settings, "RAG_STAGE_TRACE_ENABLED", True)


@pytest.fixture
def capture():
    logger = logging.getLogger(TEST_LOGGER)
    handler = _Capture()
    previous = (logger.level, logger.propagate)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous[0])
        logger.propagate = previous[1]


class _Inner:
    """A stand-in for the answer generator: logs and records the variable inside every step."""

    def __init__(self, steps: int = 3, fail_at: int | None = None, gate: threading.Event | None = None):
        self.steps = steps
        self.fail_at = fail_at
        self.gate = gate  # when set, step 2 waits for it (lets a test act between two steps)
        self.seen: List[Any] = []
        self.closed = threading.Event()
        self.finished = False

    def events(self) -> Generator[Dict[str, Any], None, Dict[str, Any]]:
        log = logging.getLogger(TEST_LOGGER)
        try:
            for index in range(1, self.steps + 1):
                if index == 2 and self.gate is not None:
                    assert self.gate.wait(WAIT_SECONDS)
                self.seen.append(current_trace_id.get())
                log.info("step %d", index)
                if self.fail_at == index:
                    raise RuntimeError("boom in step %d" % index)
                yield {"type": "status", "step": index}
            self.finished = True
            return {"answer": "done"}
        finally:
            self.closed.set()


def _drain(gen):
    out = []
    while True:
        try:
            out.append(next(gen))
        except StopIteration as stop:
            return out, stop.value


# ---------------------------------------------------------------- filter

def _record(msg="hello %s", args=("world",)) -> logging.LogRecord:
    return logging.LogRecord("t", logging.INFO, __file__, 1, msg, args, None)


def test_filter_sets_the_attribute_only_while_a_trace_is_set_and_never_alters_the_message():
    flt = TraceLogFilter()
    untouched = _record()
    assert flt.filter(untouched) is True
    assert not hasattr(untouched, "trace_id")
    assert untouched.getMessage() == "hello world"

    token = current_trace_id.set("abc123")
    try:
        tagged = _record()
        assert flt.filter(tagged) is True
        already = _record()
        already.trace_id = "kept-id"
        assert flt.filter(already) is True
    finally:
        current_trace_id.reset(token)
    assert tagged.trace_id == "abc123"
    assert already.trace_id == "kept-id"  # an id already on the record is not overwritten
    # the message and args are untouched, a %-args record still formats
    assert tagged.msg == "hello %s" and tagged.args == ("world",)
    assert tagged.getMessage() == "hello world"
    assert current_trace_id.get() is None


def test_formatter_renders_the_prefix_exactly_once_and_leaves_other_records_unchanged():
    formatter = AppLogFormatter()
    plain = _record()
    plain_line = formatter.format(plain)
    assert "trace=" not in plain_line and plain_line.endswith("[INFO] hello world")

    tagged = _record()
    tagged.created = plain.created  # same timestamp, so the two lines are comparable
    tagged.trace_id = "abc123"
    line = formatter.format(tagged)
    assert line.count("trace=") == 1
    assert line.endswith("[INFO] trace=abc123 hello world")
    assert formatter.format(tagged) == line  # formatting twice never doubles the prefix
    assert tagged.getMessage() == "hello world"
    assert line.replace("trace=abc123 ", "") == plain_line  # same timestamp/level layout


def test_a_record_is_rendered_once_per_handler_and_other_handlers_see_the_bare_message():
    logger = logging.getLogger(TEST_LOGGER + ".two")
    first, second = _Capture(), _Capture()
    bare: List[str] = []

    class _Bare(logging.Handler):  # a file/JSON-style handler that uses the message only
        def emit(self, record):
            bare.append(record.getMessage())

    bare_handler = _Bare()
    logger.addHandler(bare_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(first)
    logger.addHandler(second)
    token = current_trace_id.set("feed01")
    try:
        logger.info("one record")
    finally:
        current_trace_id.reset(token)
        logger.removeHandler(first)
        logger.removeHandler(second)
        logger.removeHandler(bare_handler)
    for handler in (first, second):
        assert len(handler.messages) == 1
        assert handler.messages[0].count("trace=") == 1
        assert handler.messages[0].endswith("[INFO] trace=feed01 one record")
        assert handler.raw == ["one record"]
    assert bare == ["one record"]


def test_setup_logging_installs_the_filter_on_the_console_handler_once(restore_logging):  # noqa: F811
    setup_logging("INFO")
    setup_logging("INFO")
    consoles = [h for h in logging.getLogger().handlers if isinstance(h, logging.StreamHandler)
                and not type(h).__module__.startswith("_pytest")]
    assert len(consoles) == 1
    assert sum(isinstance(f, TraceLogFilter) for f in consoles[0].filters) == 1


# ---------------------------------------------------------------- wrapper

def test_variable_is_set_only_during_each_step_and_none_between_yields(trace_on):
    inner = _Inner(steps=3)
    gen = run_in_trace_context("tid-1", inner.events())
    assert current_trace_id.get() is None
    for expected_step in (1, 2, 3):
        event = next(gen)
        assert event["step"] == expected_step
        assert current_trace_id.get() is None  # nothing leaks while the consumer holds the generator
    with pytest.raises(StopIteration):
        next(gen)
    assert inner.seen == ["tid-1", "tid-1", "tid-1"]
    assert current_trace_id.get() is None


def test_return_value_is_passed_through(trace_on):
    events, result = _drain(run_in_trace_context("tid-2", _Inner(steps=2).events()))
    assert [e["step"] for e in events] == [1, 2]
    assert result == {"answer": "done"}


def test_wrapper_is_passthrough_when_trace_flag_is_off(monkeypatch):
    monkeypatch.setattr(settings, "RAG_STAGE_TRACE_ENABLED", False)
    inner = _Inner(steps=2)
    events, result = _drain(run_in_trace_context("tid-3", inner.events()))
    assert [e["step"] for e in events] == [1, 2]
    assert result == {"answer": "done"}
    assert inner.seen == [None, None]  # the variable was never set


# ---------------------------------------------------------------- detached streaming

def _as_text(wrapped):
    """detached() carries strings; close the wrapped generator when this one is closed."""
    try:
        for event in wrapped:
            yield json.dumps(event)
    finally:
        wrapped.close()


def _assert_all_prefixed(messages: List[str], trace_id: str, expected: int):
    assert len(messages) == expected
    assert all(f"[INFO] trace={trace_id} step " in m and m.count("trace=") == 1 for m in messages), messages


def test_trace_id_is_present_in_every_step_of_a_detached_stream(trace_on, capture):
    inner = _Inner(steps=4)
    wrapped = run_in_trace_context("tid-det", inner.events())
    items = list(detached(_as_text(wrapped)))
    assert [json.loads(i)["step"] for i in items] == [1, 2, 3, 4]
    assert inner.seen == ["tid-det"] * 4
    _assert_all_prefixed(capture.messages, "tid-det", 4)
    assert current_trace_id.get() is None


@pytest.mark.parametrize("_attempt", range(5))
def test_trace_id_is_present_when_each_step_runs_in_a_different_thread(trace_on, capture, _attempt):
    inner = _Inner(steps=3)
    wrapped = run_in_trace_context("tid-thr", inner.events())
    results: List[Any] = []
    threads_seen = []
    turns = [threading.Event() for _ in range(4)]
    all_stepped = threading.Barrier(5)

    def step(index: int):
        assert turns[index].wait(WAIT_SECONDS)
        threads_seen.append(threading.get_ident())
        try:
            results.append(("event", next(wrapped)))
        except StopIteration as stop:
            results.append(("return", stop.value))
        finally:
            if index + 1 < len(turns):
                turns[index + 1].set()
            all_stepped.wait(WAIT_SECONDS)

    workers = []
    for index in range(4):  # three steps and the final StopIteration
        context = contextvars.copy_context()
        worker = threading.Thread(target=context.run, args=(step, index))
        worker.start()
        workers.append(worker)
    turns[0].set()
    all_stepped.wait(WAIT_SECONDS)  # keep every worker alive so the OS cannot recycle an earlier thread id
    for worker in workers:
        worker.join(WAIT_SECONDS)
        assert not worker.is_alive()
        assert current_trace_id.get() is None
    assert len(set(threads_seen)) == 4
    assert results[-1] == ("return", {"answer": "done"})
    assert inner.seen == ["tid-thr"] * 3
    _assert_all_prefixed(capture.messages, "tid-thr", 3)


# ---------------------------------------------------------------- cleanup

def test_variable_is_cleared_after_normal_completion(trace_on):
    inner = _Inner(steps=2)
    _drain(run_in_trace_context("tid-ok", inner.events()))
    assert current_trace_id.get() is None
    assert inner.finished is True and inner.closed.is_set()


def test_cancellation_closes_the_inner_generator_and_clears_the_variable(trace_on, capture):
    # 1) the user's Stop: stream_cancellations.cancel; the detached runner closes the generator before its next event
    stream_cancellations.clear()
    gate = threading.Event()
    inner = _Inner(steps=50, gate=gate)
    stream = detached(_as_text(run_in_trace_context("tid-cancel", inner.events())), stream_id="stream-cancel-1")
    try:
        first = next(stream)
        assert json.loads(first)["step"] == 1
        stream_cancellations.cancel("stream-cancel-1")
        gate.set()  # the producer may already be waiting in step 2; either way it stops at its next check
        assert inner.closed.wait(WAIT_SECONDS)
        rest = list(stream)  # the stream ends; nothing keeps running
        assert inner.finished is False
        assert len(rest) <= 1
        assert current_trace_id.get() is None
        assert len(inner.seen) <= 2
    finally:
        stream_cancellations.clear()

    # 2) gen.close() directly (a consumer abandoning the generator)
    inner2 = _Inner(steps=5)
    gen = run_in_trace_context("tid-close", inner2.events())
    next(gen)
    assert current_trace_id.get() is None
    gen.close()
    assert inner2.closed.is_set() and inner2.finished is False
    assert current_trace_id.get() is None
    with pytest.raises(StopIteration):
        next(gen)


def test_an_error_inside_a_step_propagates_and_clears_the_variable(trace_on, capture):
    inner = _Inner(steps=3, fail_at=2)
    gen = run_in_trace_context("tid-err", inner.events())
    next(gen)
    with pytest.raises(RuntimeError, match="boom in step 2"):
        next(gen)
    assert current_trace_id.get() is None
    assert inner.closed.is_set()
    _assert_all_prefixed(capture.messages, "tid-err", 2)


def test_two_interleaved_answers_never_see_each_others_id(trace_on, capture):
    first, second = _Inner(steps=3), _Inner(steps=3)
    gen_a = run_in_trace_context("tid-A", first.events())
    gen_b = run_in_trace_context("tid-B", second.events())
    for _ in range(3):
        next(gen_a)
        assert current_trace_id.get() is None
        next(gen_b)
        assert current_trace_id.get() is None
    assert first.seen == ["tid-A"] * 3
    assert second.seen == ["tid-B"] * 3
    assert [re.search(r"trace=(\S+)", m).group(1) for m in capture.messages] == ["tid-A", "tid-B"] * 3


def test_a_second_request_after_a_failed_one_starts_clean(trace_on):
    failing = _Inner(steps=2, fail_at=1)
    with pytest.raises(RuntimeError):
        next(run_in_trace_context("tid-failed", failing.events()))
    assert current_trace_id.get() is None

    healthy = _Inner(steps=2)
    events, result = _drain(run_in_trace_context("tid-next", healthy.events()))
    assert healthy.seen == ["tid-next", "tid-next"]
    assert result == {"answer": "done"}
    assert current_trace_id.get() is None


def test_interleaved_answers_on_threads_do_not_cross(trace_on):
    """Two answers stepped alternately from two threads at a barrier: each step sees only its own id."""
    first, second = _Inner(steps=3), _Inner(steps=3)
    barrier = threading.Barrier(2)
    errors: List[BaseException] = []

    def run(trace_id: str, inner: _Inner):
        try:
            gen = run_in_trace_context(trace_id, inner.events())
            while True:
                barrier.wait(WAIT_SECONDS)
                try:
                    next(gen)
                except StopIteration:
                    break
                assert current_trace_id.get() is None
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)
            barrier.abort()

    workers = [threading.Thread(target=run, args=("tid-T1", first)), threading.Thread(target=run, args=("tid-T2", second))]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(WAIT_SECONDS)
    assert not errors
    assert first.seen == ["tid-T1"] * 3 and second.seen == ["tid-T2"] * 3


# ---------------------------------------------------------------- end to end

def test_pipeline_log_lines_carry_the_trace_id_and_a_regular_user_payload_does_not(rag_stages_on, caplog):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)  # what setup_logging builds: trace filter + AppLogFormatter
    handler.addFilter(TraceLogFilter())
    handler.setFormatter(AppLogFormatter())
    root = logging.getLogger()
    previous_level = root.level
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    try:
        with offline_rag():
            payload = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    finally:
        root.removeHandler(handler)
        root.setLevel(previous_level)
    console = stream.getvalue().splitlines()

    trace_id = payload["diagnostics"]["stage_trace"]["trace_id"]
    assert payload["validation_audit"]["stage_trace"]["trace_id"] == trace_id
    pipeline = [m for m in console if "[RAG] Retrieval started" in m or "[RAG] stage_trace id=" in m]
    assert len(pipeline) >= 2
    assert all(f"[INFO] trace={trace_id} [RAG] " in m and m.count("trace=") == 1 for m in pipeline), pipeline
    assert f"id={trace_id}" in next(m for m in pipeline if "stage_trace id=" in m)
    assert current_trace_id.get() is None
    # every other handler (caplog here) sees the message untouched, whatever handlers earlier tests left on the root
    seen = [r.getMessage() for r in caplog.records
            if "[RAG] Retrieval started" in r.getMessage() or "[RAG] stage_trace id=" in r.getMessage()]
    assert len(seen) >= 2 and all(m.startswith("[RAG] ") for m in seen), seen

    public = public_done_event({"type": "done", **payload})
    assert not any("trace" in key for key in public)
    assert trace_id not in json.dumps(public)
