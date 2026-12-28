"""Prompt Caching Manager.

* Results cache (summary compression, evidence compression, system prompt normalisation): keyed by a digest of
  EVERYTHING the result depends on (inputs, question terms, budget, optimizer version), so a changed summary, new
  chunk text or new budget is a different key; nothing has to be invalidated by hand and nothing leaks between
  conversations (the conversation id is part of every summary key). Kept in the shared store (Redis when
  configured, so all workers reuse it) with a TTL, plus a small per-process LRU in front of it.
* Prompt-prefix tracking: the stable prefix of a request (system prompt, per provider/model) is what provider-side
  prompt caching can reuse. We record whether the same prefix was sent to the same model within PREFIX_TTL_SECONDS
  (a "prefix repeat"); the provider's own report of cached input tokens is stored per call in llm_usage_events
  (cached_tokens). Cached tokens are NOT subtracted from input tokens anywhere: providers count them as input.
"""

import logging
import threading
from collections import OrderedDict
from typing import Dict, Optional

logger = logging.getLogger(__name__)

VERSION = "1"
RESULT_TTL_SECONDS = 6 * 3600
PREFIX_TTL_SECONDS = 3600
LOCAL_ITEMS = 512
MAX_VALUE_CHARS = 200_000


class OptimizerCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._local: "OrderedDict[str, str]" = OrderedDict()
        self.stats: Dict[str, int] = {}

    @staticmethod
    def _store():
        from backend.app.services import llm_state
        return llm_state.store

    def _count(self, name: str) -> None:
        with self._lock:
            self.stats[name] = self.stats.get(name, 0) + 1

    def get(self, kind: str, key: str) -> Optional[str]:
        full = f"t:c:{VERSION}:{kind}:{key}"
        with self._lock:
            if full in self._local:
                self._local.move_to_end(full)
                value = self._local[full]
                self.stats[f"{kind}_hit"] = self.stats.get(f"{kind}_hit", 0) + 1
                return value
        try:
            value = self._store().get(full)
        except Exception:
            value = None
        if value is not None:
            self._remember(full, value)
            self._count(f"{kind}_hit")
            return value
        self._count(f"{kind}_miss")
        return None

    def put(self, kind: str, key: str, value: str) -> None:
        if value is None or len(value) > MAX_VALUE_CHARS:
            return
        full = f"t:c:{VERSION}:{kind}:{key}"
        self._remember(full, value)
        try:
            self._store().set(full, value, ttl=RESULT_TTL_SECONDS)
        except Exception as exc:
            logger.debug("Optimizer cache write skipped (%s)", type(exc).__name__)

    def _remember(self, full: str, value: str) -> None:
        with self._lock:
            self._local[full] = value
            self._local.move_to_end(full)
            while len(self._local) > LOCAL_ITEMS:
                self._local.popitem(last=False)

    def prefix_seen(self, provider: str, model: str, prefix_digest: str) -> bool:
        """True when this exact prefix was sent to this provider/model recently (a provider cache could reuse it)."""
        key = f"t:p:{provider}:{model}:{prefix_digest}"
        try:
            fresh = self._store().set(key, "1", ttl=PREFIX_TTL_SECONDS, nx=True)
        except Exception:
            return False
        self._count("prefix_miss" if fresh else "prefix_hit")
        return not fresh

    def clear(self) -> None:  # tests
        with self._lock:
            self._local.clear()
            self.stats.clear()


optimizer_cache = OptimizerCache()
