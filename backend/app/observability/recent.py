"""
Per-minute counters and latency samples for the last hour, kept in this process.

The admin Operations card asks "what happened in the last 15 minutes" without a Prometheus server; this window
answers it. Minutes are buckets keyed by `int(clock() // 60)`; a read over N minutes counts the current minute as
one. Buckets older than the window are dropped when a new minute starts, and each key keeps at most
`max_samples_per_minute` samples per minute, so memory stays bounded under any load.
"""

import math
import threading
import time
from collections import defaultdict
from typing import Callable, Dict, List, Optional, Sequence, Set


class _Minute:
    __slots__ = ("counts", "samples")

    def __init__(self) -> None:
        self.counts: Dict[str, float] = defaultdict(float)
        self.samples: Dict[str, List[float]] = defaultdict(list)


class RecentWindow:
    def __init__(self, minutes: int = 60, clock: Callable[[], float] = time.time,
                 max_samples_per_minute: int = 2000) -> None:
        self._minutes = max(1, int(minutes))
        self._clock = clock
        self._max_samples = max(1, int(max_samples_per_minute))
        self._buckets: Dict[int, _Minute] = {}
        self._lock = threading.Lock()

    def _current_minute(self) -> int:
        return int(self._clock() // 60)

    def _bucket(self, minute: int) -> _Minute:
        """The bucket of `minute`, created on first use; creating one drops the minutes that left the window.
        Caller holds the lock."""
        bucket = self._buckets.get(minute)
        if bucket is None:
            bucket = self._buckets[minute] = _Minute()
            oldest = minute - self._minutes + 1
            for stale in [m for m in self._buckets if m < oldest]:
                del self._buckets[stale]
        return bucket

    def _recent(self, minutes: int) -> List[_Minute]:
        """Buckets of the last `minutes` minutes (current one included), oldest first. Caller holds the lock."""
        current = self._current_minute()
        first = current - max(1, min(int(minutes), self._minutes)) + 1
        return [self._buckets[m] for m in sorted(self._buckets) if first <= m <= current]

    def add(self, key: str, amount: float = 1.0) -> None:
        with self._lock:
            self._bucket(self._current_minute()).counts[key] += amount

    def observe(self, key: str, value: float) -> None:
        with self._lock:
            samples = self._bucket(self._current_minute()).samples[key]
            if len(samples) < self._max_samples:
                samples.append(float(value))

    def total(self, key: str, minutes: int) -> float:
        with self._lock:
            return float(sum(bucket.counts.get(key, 0.0) for bucket in self._recent(minutes)))

    def samples(self, key: str, minutes: int) -> List[float]:
        with self._lock:
            out: List[float] = []
            for bucket in self._recent(minutes):
                out.extend(bucket.samples.get(key, ()))
            return out

    def keys(self, prefix: str, minutes: int) -> Set[str]:
        with self._lock:
            found: Set[str] = set()
            for bucket in self._recent(minutes):
                found.update(k for k in bucket.counts if k.startswith(prefix))
                found.update(k for k in bucket.samples if k.startswith(prefix))
            return found

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    """The q-th percentile with linear interpolation between ranks (as numpy.percentile); None without values."""
    ordered = sorted(float(v) for v in values)
    if not ordered:
        return None
    rank = (len(ordered) - 1) * max(0.0, min(100.0, float(q))) / 100.0
    low, high = math.floor(rank), math.ceil(rank)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)
