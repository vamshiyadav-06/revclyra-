"""Answer streams that outlive the browser connection (owner request 2026-11-04).

An answer's SSE generator also saves the answer when it reaches its end. Starlette stops pulling from a
response's iterator when the client disconnects, which used to stop generation and lose the answer whenever
the user started a new chat, opened another one, reloaded or closed the tab. `detached` runs the generator in
its own thread and hands its events to the response through a queue: the generator always runs to the end,
and a disconnected response simply stops reading.

Only an explicit Stop cancels an answer: the save-partial endpoint registers the stream id with
`stream_cancellations.cancel`, and the runner closes the generator before its next event, so it saves nothing
further (the stopped text was saved by save-partial). Cancellation is per process: with several backend
processes, a Stop handled by another process does not reach the generator, which then finishes and upgrades
the saved partial answer (the existing "interrupted" upgrade in messages.py).
"""

import contextvars
import hashlib
import logging
import struct
import tempfile
import threading
import time
from typing import Dict, Iterator, Optional

from backend.app.config import settings
from backend.app.services.capacity import take_current_ticket

logger = logging.getLogger(__name__)

# Matches the stream token lifetime (security/stream_tokens.py): an older id cannot be used to stop anything.
CANCELLATION_TTL_SECONDS = 2 * 60 * 60
_END = object()
_OVERFLOW = object()
_DELIVERY_ERROR = 'data: {"type":"error","message":"Live updates exceeded the delivery limit. The answer will continue saving; reopen this chat shortly."}\n\n'


class _StreamBuffer:
    """Bound both RAM and temporary storage without blocking a detached producer.

    A length-prefixed sequential spool needs no unbounded per-event index. The
    temporary file is private/automatically deleted and never exposed as a URL.
    A disconnected/over-budget reader stops delivery, not answer persistence.
    """
    def __init__(self, max_bytes: int):
        self._condition = threading.Condition()
        self._file = tempfile.SpooledTemporaryFile(max_size=min(64 * 1024, max_bytes), mode="w+b")
        self.max_bytes = max_bytes
        self.written = self.read_offset = 0
        self.finished = self.disconnected = self.overflow = False

    def put(self, event):
        with self._condition:
            if self.disconnected or self.overflow:
                return
            binary = isinstance(event, bytes)
            payload = event if binary else event.encode("utf-8")
            if self.written + len(payload) + 5 > self.max_bytes:
                self.overflow = True
            else:
                try:
                    self._file.seek(self.written)
                    self._file.write(struct.pack(">I?", len(payload), binary))
                    self._file.write(payload)
                    self.written += len(payload) + 5
                except OSError:
                    self.overflow = True
            if self.overflow:
                self._file.close()
            self._condition.notify_all()

    def get(self):
        with self._condition:
            self._condition.wait_for(lambda: self.finished or self.overflow or self.written > self.read_offset)
            if self.overflow:
                return _OVERFLOW
            if self.read_offset == self.written:
                return _END
            self._file.seek(self.read_offset)
            length, binary = struct.unpack(">I?", self._file.read(5))
            payload = self._file.read(length)
            self.read_offset += 5 + length
            return payload if binary else payload.decode("utf-8")

    def finish(self):
        with self._condition:
            self.finished = True
            self._condition.notify_all()

    def disconnect(self):
        with self._condition:
            self.disconnected = True
            self._file.close()


class StreamCancellations:
    """Stream ids the user stopped, held as SHA-256 digests (the id is a credential) for a limited time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stopped: Dict[str, float] = {}

    @staticmethod
    def _digest(stream_id: str) -> str:
        return hashlib.sha256(stream_id.encode("utf-8")).hexdigest()

    def cancel(self, stream_id: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._stopped = {key: at for key, at in self._stopped.items() if now - at < CANCELLATION_TTL_SECONDS}
            self._stopped[self._digest(stream_id)] = now

    def is_cancelled(self, stream_id: Optional[str]) -> bool:
        if not stream_id:
            return False
        with self._lock:
            return self._digest(stream_id) in self._stopped

    def clear(self) -> None:
        with self._lock:
            self._stopped.clear()


stream_cancellations = StreamCancellations()


def detached(events: Iterator[str], stream_id: Optional[str] = None,
             deadline_seconds: Optional[float] = None) -> Iterator[str]:
    """Yields `events` while running them to completion in a background thread, whether or not anyone is
    still reading. Context variables (request context, generation context) are carried into the thread.

    The capacity slot of the request (services/capacity.py), if any, is taken over here: the producer thread
    releases it when the answer ends, so an answer that outlives the browser still counts as running. This
    function is deliberately not a generator: it must read the slot in the endpoint's own context, while the
    generator below only starts later, in the response's context."""
    from backend.app.services.llm_resources.manager import resource_manager
    return _detached(events, stream_id, take_current_ticket(), resource_manager.current_scope(), deadline_seconds)


def _detached(events: Iterator[str], stream_id: Optional[str], ticket, resource_scope=None,
              deadline_seconds: Optional[float] = None) -> Iterator[str]:
    channel = _StreamBuffer(int(settings.DETACHED_STREAM_MAX_BYTES))
    context = contextvars.copy_context()

    def pump() -> None:
        for event in events:
            channel.put(event)
            if stream_cancellations.is_cancelled(stream_id):
                logger.info("Answer stream stopped by the user; generation cancelled")
                break

    def produce() -> None:
        if resource_scope is not None:
            # The LLM resource scope (user, request id, call leases) was opened in the endpoint's context.
            from backend.app.services.llm_resources.manager import _scope
            _scope.set(resource_scope)
        try:
            if deadline_seconds is None:
                pump()
            else:
                # The whole answer (retrieval, every provider attempt, continuation, repair) shares one budget.
                # It is opened here because every step of the stream runs in this thread and context.
                from backend.app.services.llm_service import request_deadline_scope
                with request_deadline_scope(deadline_seconds) as deadline:
                    pump()
                    if deadline.remaining() <= 0:
                        logger.warning("Answer stream reached its %.0f s request deadline", float(deadline.seconds))
        except Exception:  # the answer generators report their own errors; this only guards the thread
            logger.exception("Answer stream failed in the background")
        finally:
            try:
                close = getattr(events, "close", None)
                if close is not None:
                    close()
            except Exception:
                logger.exception("Closing the answer stream failed")
            finally:
                if ticket is not None:
                    ticket.release()
                channel.finish()

    try:
        threading.Thread(target=context.run, args=(produce,), name="answer-stream", daemon=True).start()
    except BaseException:
        channel.disconnect()
        if ticket is not None:
            ticket.release()
        close = getattr(events, "close", None)
        if close is not None:
            close()
        raise
    try:
        while True:
            item = channel.get()
            if item is _END:
                return
            if item is _OVERFLOW:
                logger.warning("Detached stream delivery budget exhausted; generation continues without live delivery")
                yield _DELIVERY_ERROR
                return
            yield item
    finally:
        channel.disconnect()
