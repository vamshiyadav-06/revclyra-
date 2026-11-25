"""
Trace id on every log line of an answer.

The answer pipeline is a generator that process_query drains on the request thread and that stream_query hands
to the detached stream, which runs it on its own thread with a copied context. A ContextVar set once around the
whole generator would therefore be wrong twice: it would stay set in the consumer's code while the generator is
suspended at a `yield`, and a step that runs in another context would not see it. `run_in_trace_context` sets the
variable around each step only (inside one `next()` call, so the set and the reset happen in the same context)
and resets it in a `finally` before the step's event is handed on, like mode.py's "no yield inside" rule.

`TraceLogFilter` sets `record.trace_id` on records emitted while the variable is set (the message is not rewritten);
the console formatter renders it as a `trace=<id> ` prefix. The id is for logs and admin diagnostics only; it is
never part of a regular user's payload.
"""

import logging
from contextvars import ContextVar
from typing import Any, Dict, Generator, Optional

from backend.app.config import settings

current_trace_id: ContextVar[Optional[str]] = ContextVar("rag_trace_id", default=None)


class TraceLogFilter(logging.Filter):
    """Tags a record with the answer's trace id (`record.trace_id`) while the id is set.

    The message and args are never touched: every other handler (caplog, a file or JSON handler, uvicorn's) sees
    the bare message, and what a handler does with the attribute is its formatter's business. The app's console
    formatter (`logging_config.AppLogFormatter`) renders `trace=<id> ` before the message."""

    def filter(self, record: logging.LogRecord) -> bool:
        trace_id = current_trace_id.get()
        if trace_id and not getattr(record, "trace_id", None):
            record.trace_id = trace_id
        return True


def _close_in_trace(trace_id: str, events: Generator[Dict[str, Any], None, Dict[str, Any]]) -> None:
    token = current_trace_id.set(trace_id)
    try:
        events.close()
    finally:
        current_trace_id.reset(token)


def run_in_trace_context(
    trace_id: str, events: Generator[Dict[str, Any], None, Dict[str, Any]],
) -> Generator[Dict[str, Any], None, Dict[str, Any]]:
    """Yields the events of `events` with the trace id set during each step; returns its return value.

    Cancellation (GeneratorExit) and any other exception raised at the yield close `events` first, so its own
    cleanup runs; an error inside a step propagates. A plain pass-through when the trace flag is off."""
    if not settings.RAG_STAGE_TRACE_ENABLED:
        return (yield from events)
    sent: Any = None
    while True:
        token = current_trace_id.set(trace_id)
        try:
            event = events.send(sent)
        except StopIteration as stop:
            return stop.value
        finally:
            current_trace_id.reset(token)
        try:
            sent = yield event
        except BaseException:
            _close_in_trace(trace_id, events)
            raise
