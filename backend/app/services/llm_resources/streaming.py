"""Streaming responses that keep the answer's LLM resource scope (user, request id, call leases).

A synchronous generator handed to StreamingResponse is advanced in the server's thread pool, one `next()` per
event, each on whichever thread is free and in the response task's context: the scope opened by
`answer_capacity` in the endpoint's context is gone, so provider calls made while streaming were recorded
without a user and a lease taken on one thread could be looked up on another.

`scope_bound(events)` runs the generator on one dedicated thread, in a copy of the endpoint's context (which
holds the active scope). Back-pressure is unchanged (one event is produced per event read) and closing the
response closes the generator on that same thread. It must be called in the endpoint (it reads the context
there), not inside the generator."""
from __future__ import annotations

import asyncio
import contextvars
from concurrent.futures import ThreadPoolExecutor
from typing import AsyncIterator, Iterator

_END = object()


def scope_bound(events: Iterator) -> AsyncIterator:
    from backend.app.services.llm_resources.manager import _scope, resource_manager
    scope = resource_manager.current_scope()
    context = contextvars.copy_context()

    def step():
        if scope is not None and _scope.get() is not scope:
            _scope.set(scope)
        return next(events, _END)

    return _pinned(events, context, step)


async def _pinned(events: Iterator, context: contextvars.Context, step) -> AsyncIterator:
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="answer-stream")
    try:
        while True:
            item = await asyncio.wrap_future(executor.submit(context.run, step))
            if item is _END:
                return
            yield item
    finally:
        close = getattr(events, "close", None)
        if close is not None:
            # Queued behind a step that may still be running (the client went away mid-event): the generator
            # is closed on its own thread once that step returns, which releases what it holds.
            executor.submit(context.run, close)
        executor.shutdown(wait=False)
