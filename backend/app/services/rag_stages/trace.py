"""
Per-question stage timing for the RAG pipeline.

A StageTrace records how long each named stage took and a few small notes (route, hop count, sufficiency).
It never holds query text, passages or user data, so it is safe to log; it is admin diagnostics only and is
never part of a regular user's payload.
"""

import time
import uuid
from contextlib import contextmanager
from typing import Any, ContextManager, Dict, Iterator, List, Optional

from backend.app.config import settings


class StageTrace:
    def __init__(self, trace_id: Optional[str] = None, optional_budget_ms: Optional[float] = None):
        self.trace_id: str = trace_id or uuid.uuid4().hex
        self._optional_budget_ms: float = float(
            settings.RAG_OPTIONAL_STAGE_BUDGET_MS if optional_budget_ms is None else optional_budget_ms
        )
        self._stages_ms: Dict[str, float] = {}
        self._optional_ms: float = 0.0
        self._open_optional: List[float] = []  # start times of the optional stages running now
        self._notes: Dict[str, Any] = {}

    def stage(self, name: str, *, optional: bool = False) -> ContextManager[None]:
        """Time a block. Re-entering a name adds to its total. Optional stages also spend the shared budget."""
        return self._stage(name, optional)

    @contextmanager
    def _stage(self, name: str, optional: bool) -> Iterator[None]:
        started = time.perf_counter()
        if optional:
            self._open_optional.append(started)
        try:
            yield
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            self._stages_ms[name] = self._stages_ms.get(name, 0.0) + elapsed_ms
            if optional:
                self._open_optional.remove(started)
                self._optional_ms += elapsed_ms

    def note(self, **fields: Any) -> None:
        self._notes.update(fields)

    def record_ms(self, name: str, elapsed_ms: float) -> None:
        """Add an externally measured stage duration in milliseconds."""
        self._stages_ms[name] = self._stages_ms.get(name, 0.0) + max(0.0, float(elapsed_ms))

    def optional_budget_left(self) -> bool:
        return self._optional_ms < self._optional_budget_ms

    def optional_budget_remaining_ms(self) -> float:
        """What the optional stages have left of the shared budget, counting the time the optional stage running
        now has already spent (a retrieval and the rerank after it share one stage). Never negative."""
        now = time.perf_counter()
        running_ms = sum((now - started) * 1000.0 for started in self._open_optional)
        return max(0.0, self._optional_budget_ms - self._optional_ms - running_ms)

    def optional_budget_exceeded(self) -> bool:
        return self.optional_budget_remaining_ms() <= 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "stages_ms": {name: round(ms, 2) for name, ms in self._stages_ms.items()},
            "optional_ms": round(self._optional_ms, 2),
            "total_ms": round(sum(self._stages_ms.values()), 2),
            "notes": dict(self._notes),
        }


def new_trace() -> StageTrace:
    # The API layer keeps no request-id contextvar (only error responses mint one), so each question gets its own id.
    return StageTrace(trace_id=uuid.uuid4().hex, optional_budget_ms=settings.RAG_OPTIONAL_STAGE_BUDGET_MS)
