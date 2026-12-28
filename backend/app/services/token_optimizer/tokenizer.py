"""Provider-aware token counting (Token Counter Engine + Provider-Aware Tokenizer).

Every count says how it was made:
  exact        the model family's own tokenizer (OpenAI gpt-oss models on Groq/OpenRouter: o200k_base)
  approximate  a BPE tokenizer of a similar family (cl100k_base) for models whose tokenizer is not available
               locally (Llama on Groq, Gemini, most OpenRouter models), corrected by the measured ratio between
               the provider's reported prompt tokens and our count for that model (calibration below)
  heuristic    characters / 4, when no tokenizer could be loaded (offline image, missing encoding file)

All of these are ESTIMATES made before the request. The provider-reported usage after the call is the only
"actual" figure and is stored separately (llm_usage_events); nothing here is ever reported as actual.

The tiktoken encodings are loaded in a background thread on first use, so a request never waits for a download:
until an encoding is ready (or if it cannot be loaded) counts are heuristic and say so.
"""

import functools
import logging
import math
import threading
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

logger = logging.getLogger(__name__)

CHARS_PER_TOKEN = 4
CALIBRATION_ALPHA = 0.2  # weight of the newest provider/estimate ratio
CALIBRATION_BOUNDS = (0.5, 2.0)  # a ratio outside this is a mismatch to report, not a calibration

EXACT_FAMILIES = ("gpt-oss", "openai/gpt-4o", "openai/gpt-4.1", "openai/o")


@dataclass(frozen=True)
class TokenCount:
    tokens: int
    method: str  # exact | approximate | heuristic
    encoding: Optional[str] = None


class Tokenizers:
    def __init__(self):
        self._lock = threading.Lock()
        self._encodings: Dict[str, object] = {}
        self._failed: Dict[str, str] = {}
        self._loading: set = set()
        self._calibration: Dict[Tuple[str, str], float] = {}
        self._mismatches: Dict[Tuple[str, str], int] = {}
        self.disabled = False  # tests: force the heuristic ("missing tokenizer")

    # -------------------------------------------------------------- encodings

    def _encoding(self, name: str, wait: bool = False):
        if self.disabled:
            return None
        enc = self._encodings.get(name)
        if enc is not None or name in self._failed:
            return enc
        with self._lock:
            if name in self._loading or name in self._encodings or name in self._failed:
                start = False
            else:
                self._loading.add(name)
                start = True
        if start:
            thread = threading.Thread(target=self._load, args=(name,), name=f"tokenizer-{name}", daemon=True)
            thread.start()
            if wait:
                thread.join(30)
        return self._encodings.get(name)

    def _load(self, name: str) -> None:
        try:
            import tiktoken
            enc = tiktoken.get_encoding(name)
            enc.encode("warm up")
            self._encodings[name] = enc
        except Exception as exc:
            self._failed[name] = type(exc).__name__
            logger.warning("Tokenizer %s unavailable (%s); token counts use the character heuristic", name,
                           type(exc).__name__)
        finally:
            with self._lock:
                self._loading.discard(name)

    def warm(self, wait: bool = False) -> None:
        for name in ("o200k_base", "cl100k_base"):
            self._encoding(name, wait=wait)

    def status(self) -> Dict[str, str]:
        out = {}
        for name in ("o200k_base", "cl100k_base"):
            if self.disabled:
                out[name] = "disabled"
            elif name in self._encodings:
                out[name] = "loaded"
            elif name in self._failed:
                out[name] = f"unavailable ({self._failed[name]})"
            else:
                out[name] = "loading" if name in self._loading else "not loaded"
        return out

    # -------------------------------------------------------------- counting

    @staticmethod
    def family(provider: Optional[str], model: Optional[str]) -> Tuple[str, bool]:
        """(encoding name, exact?) for a provider/model."""
        name = (model or "").lower()
        if any(part in name for part in EXACT_FAMILIES):
            return "o200k_base", True
        return "cl100k_base", False

    def count(self, text: str, provider: Optional[str] = None, model: Optional[str] = None) -> TokenCount:
        text = text or ""
        if not text:
            return TokenCount(0, "exact" if not self.disabled else "heuristic")
        encoding, exact = self.family(provider, model)
        enc = self._encoding(encoding)
        if enc is None:
            return TokenCount(int(math.ceil(len(text) / CHARS_PER_TOKEN)), "heuristic")
        try:
            raw = _encoded_length(enc, encoding, text)
        except Exception:
            return TokenCount(int(math.ceil(len(text) / CHARS_PER_TOKEN)), "heuristic")
        if exact:
            return TokenCount(raw, "exact", encoding)
        factor = self._calibration.get((provider or "", model or ""), 1.0)
        return TokenCount(int(math.ceil(raw * factor)), "approximate", encoding)

    def tokens(self, text: str, provider: Optional[str] = None, model: Optional[str] = None) -> int:
        return self.count(text, provider, model).tokens

    # -------------------------------------------------------------- estimate vs actual

    def observe(self, provider: str, model: str, estimated: int, actual: int) -> Optional[float]:
        """A provider reported `actual` prompt tokens for a request we estimated at `estimated` (same counting
        method as count()). Updates the per-model correction used for approximate counts; returns actual/estimated,
        or None when either number is unusable. Ratios outside CALIBRATION_BOUNDS are counted as mismatches and do
        not move the calibration (a wrong figure must not skew every later estimate)."""
        if not estimated or not actual or estimated <= 0 or actual <= 0:
            return None
        ratio = actual / float(estimated)
        key = (provider or "", model or "")
        with self._lock:
            if CALIBRATION_BOUNDS[0] <= ratio <= CALIBRATION_BOUNDS[1]:
                if self.family(provider, model)[1]:
                    return ratio  # exact tokenizer: nothing to calibrate (chat-format overhead is small)
                previous = self._calibration.get(key, 1.0)
                # estimated was already multiplied by `previous`; the raw ratio is ratio * previous
                self._calibration[key] = (1 - CALIBRATION_ALPHA) * previous + CALIBRATION_ALPHA * ratio * previous
            else:
                self._mismatches[key] = self._mismatches.get(key, 0) + 1
        return ratio

    def calibration(self) -> Dict[str, float]:
        return {f"{p}:{m}": round(v, 4) for (p, m), v in self._calibration.items()}

    def mismatches(self) -> Dict[str, int]:
        return {f"{p}:{m}": v for (p, m), v in self._mismatches.items()}

    def reset(self) -> None:  # tests
        with self._lock:
            self._calibration.clear()
            self._mismatches.clear()


@functools.lru_cache(maxsize=16384)
def _cached_length(encoding: str, text: str, enc_id: int) -> int:
    return len(_ENCODERS[enc_id].encode(text, disallowed_special=()))


_ENCODERS: Dict[int, object] = {}


def _encoded_length(enc, encoding: str, text: str) -> int:
    """Token count of `text`, memoised (the same passages, lines and prompts are counted several times)."""
    if len(text) > 50_000:
        return len(enc.encode(text, disallowed_special=()))
    _ENCODERS[id(enc)] = enc
    return _cached_length(encoding, text, id(enc))


tokenizers = Tokenizers()
