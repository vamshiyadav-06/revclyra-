"""
Per-question token accounting: what an answer consumed (charged to the token wallet, shown live while it
streams) and the "tokens saved" comparison.

Consumption is the providers' own count wherever they report it: Groq (Qwen and the other Groq models),
Gemini and OpenRouter return prompt and completion tokens with each reply, and for a stream with its last
chunk. Each call's usage replaces that call's running estimate (about four characters per token), which only
remains for a call whose provider reported nothing. While a reply streams, its estimate grows chunk by chunk;
when the provider's count arrives, the figure is reconciled to it. The generic-chatbot baseline is always an
estimate: what a typical chatbot would process for the same question in one call (the same instructions, the
whole conversation resent unsummarised, every retrieved passage, the question and the answer). Clyptus instead
sends the top reranked passages and a rolling summary, and answers some questions (conversation memory,
refusals) without any LLM call.

The meter is only active while `metered()` steps the answer stream; LLM calls made outside a metered
stream are not recorded. An answer's LLM calls run one after another (the optional retrieval workers make no
LLM call), so the meter tracks a single current call; a lock keeps its updates atomic because the steps of a
stream may run on different threads.
"""

import contextvars
import functools
import inspect
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, Iterator, Optional, TypeVar

CHARS_PER_TOKEN = 4

T = TypeVar("T")


def estimate_tokens(chars: int) -> int:
    """Token estimate for a character count, rounded up."""
    return -(-max(chars, 0) // CHARS_PER_TOKEN)


# The live figure's characters-per-token ratio, learned from streams whose provider reported usage (Qwen packs
# about five English characters into a token, so a fixed four overstates the running count by a quarter and the
# counter would drop at the end of every answer). Billing never uses it: reported calls are charged the
# provider's count, and an unreported call stays at the documented CHARS_PER_TOKEN estimate.
_LIVE_RATIO_BOUNDS = (2.0, 8.0)
_LIVE_RATIO_WEIGHT = 0.5  # how much each new observation moves the ratio
_LIVE_RATIO_MIN_CHARS = 200  # too little text says nothing about the tokenizer
_live_ratio = float(CHARS_PER_TOKEN)
_live_ratio_lock = threading.Lock()


def live_chars_per_token() -> float:
    return _live_ratio


def reset_live_ratio() -> None:
    global _live_ratio
    with _live_ratio_lock:
        _live_ratio = float(CHARS_PER_TOKEN)


def _learn_live_ratio(chars: int, tokens: int) -> None:
    global _live_ratio
    if chars < _LIVE_RATIO_MIN_CHARS or tokens <= 0:
        return
    observed = min(_LIVE_RATIO_BOUNDS[1], max(_LIVE_RATIO_BOUNDS[0], chars / tokens))
    with _live_ratio_lock:
        _live_ratio += (observed - _live_ratio) * _LIVE_RATIO_WEIGHT


def _field(source: Any, name: str) -> Any:
    return source.get(name) if isinstance(source, dict) else getattr(source, name, None)


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def usage_tokens(usage: Any) -> int:
    """Total tokens in a provider usage report (OpenAI/Groq/OpenRouter `usage` or Gemini `usage_metadata`),
    0 when there is none. Input and output are both consumption; reasoning tokens are part of the output."""
    if usage is None:
        return 0
    total = _count(_field(usage, "total_tokens")) or _count(_field(usage, "total_token_count"))
    if total:
        return total
    return (_count(_field(usage, "prompt_tokens")) + _count(_field(usage, "completion_tokens"))
            or _count(_field(usage, "prompt_token_count")) + _count(_field(usage, "candidates_token_count")))


def chunk_usage(chunk: Any) -> Any:
    """The usage report carried by a streamed chunk, if any: OpenAI-compatible `usage`, or Groq's `x_groq.usage`
    on the final chunk."""
    usage = _field(chunk, "usage")
    if usage is None:
        x_groq = _field(chunk, "x_groq")
        usage = _field(x_groq, "usage") if x_groq is not None else None
    return usage


@dataclass
class TokenMeter:
    llm_chars: int = 0  # prompts and replies of answered LLM calls whose provider reported no usage
    system_chars: int = 0  # largest system prompt that was answered; the baseline chatbot gets the same instructions
    retrieved_chars: int = 0  # every retrieved passage, before reranking narrowed them down
    reported_tokens: int = 0  # provider-reported tokens of the answered LLM calls
    # The latest prompt sent, counted only once a reply arrives: a failed attempt (rate limit, bad key,
    # timeout) is replaced by the retry's prompt and never counted.
    staged_chars: int = 0
    staged_system_chars: int = 0
    # The current call: characters of it already in llm_chars (removed again when its usage arrives), and
    # whether its provider count has been applied (later reply text of the same call is then already included).
    call_chars: int = 0
    call_reported: bool = False
    # A general or simple question (see mark_free): its use is recorded, but nothing is charged or counted live.
    free: bool = False
    _lock: Any = field(default_factory=threading.Lock, repr=False, compare=False)

    def stage(self, prompt_chars: int, system_chars: int) -> None:
        with self._lock:
            self.staged_chars, self.staged_system_chars = prompt_chars, system_chars
            self.call_chars, self.call_reported = 0, False

    def _commit_staged(self) -> None:
        self.system_chars = max(self.system_chars, self.staged_system_chars)
        if not self.call_reported:
            self.llm_chars += self.staged_chars
            self.call_chars += self.staged_chars
        self.staged_chars = self.staged_system_chars = 0

    def commit_staged(self) -> None:
        with self._lock:
            self._commit_staged()

    def add_reply(self, chars: int) -> None:
        with self._lock:
            self._commit_staged()
            if not self.call_reported:
                self.llm_chars += chars
                self.call_chars += chars

    def apply_usage(self, tokens: int) -> None:
        """The provider's count for the current call replaces whatever was estimated for it."""
        if tokens <= 0:
            return
        with self._lock:
            if self.call_chars and not self.call_reported:
                _learn_live_ratio(self.call_chars, tokens)  # a streamed call: its prompt and text were both counted
            self.system_chars = max(self.system_chars, self.staged_system_chars)
            self.llm_chars = max(0, self.llm_chars - self.call_chars)
            self.staged_chars = self.staged_system_chars = self.call_chars = 0
            if self.call_reported:
                # A second report for the same call (e.g. a cumulative final chunk): never count it twice.
                return
            self.reported_tokens += tokens
            self.call_reported = True

    @property
    def used_tokens(self) -> int:
        """What the answer is charged: provider counts, plus the fixed estimate for calls that reported none."""
        return self.reported_tokens + estimate_tokens(self.llm_chars)

    @property
    def live_tokens(self) -> int:
        """The running figure shown while the answer streams: like used_tokens, but a reply still streaming is
        estimated with the ratio learned from reported calls, so the final correction stays small. Equal to
        used_tokens once every call has reported its usage."""
        if not self.llm_chars:
            return self.reported_tokens
        return self.reported_tokens + int(-(-self.llm_chars // live_chars_per_token()))

    def summary(self, *, question: str, answer: str, conversation_chars: int) -> Dict[str, int]:
        baseline = estimate_tokens(
            self.system_chars + conversation_chars + len(question or "") + self.retrieved_chars + len(answer or "")
        )
        used = self.used_tokens
        return {"used": used, "baseline": baseline, "saved": max(0, baseline - used)}


_active: contextvars.ContextVar[Optional[TokenMeter]] = contextvars.ContextVar("token_meter", default=None)


def metered(events: Iterable[T], meter: TokenMeter) -> Iterator[T]:
    """Steps `events` with `meter` active. The meter is set around each step rather than once, because
    Starlette may run every step of a streaming response in a different worker thread and context."""
    iterator = iter(events)
    while True:
        token = _active.set(meter)
        try:
            item = next(iterator)
        except StopIteration:
            return
        finally:
            _active.reset(token)
        yield item


def metered_call(meter: TokenMeter, func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Runs one synchronous answer call with `meter` active: the non-streaming counterpart of `metered`, so
    JSON answer endpoints measure (and charge) LLM work exactly like the streaming ones."""
    token = _active.set(meter)
    try:
        return func(*args, **kwargs)
    finally:
        _active.reset(token)


def stage_prompt(prompt: Optional[str], system_prompt: Optional[str] = None) -> None:
    """A prompt about to be sent; replaces an earlier staged prompt that got no reply."""
    meter = _active.get()
    if meter is None:
        return
    meter.stage(len(prompt or "") + len(system_prompt or ""), len(system_prompt or ""))


def commit_staged() -> None:
    """Counts the staged prompt now, for a follow-up request (continuation) that stages its own prompt."""
    meter = _active.get()
    if meter is not None:
        meter.commit_staged()


def record_reply(text: Any) -> None:
    """A non-empty reply proves the staged prompt was processed, so both are counted (as an estimate until
    the provider's usage for the call arrives)."""
    meter = _active.get()
    if meter is not None and isinstance(text, str) and text:
        meter.add_reply(len(text))


def record_usage(usage: Any) -> int:
    """The provider's usage report for the call just made (staged with stage_prompt): its input plus output
    tokens replace that call's estimate. Returns the tokens applied (0 when there was no usable report)."""
    meter = _active.get()
    tokens = usage_tokens(usage)
    if meter is not None and tokens:
        meter.apply_usage(tokens)
    return tokens


def mark_free(free: bool = True) -> None:
    """Called by a pipeline once it knows the question's route: a general or simple question is not charged."""
    meter = _active.get()
    if meter is not None:
        meter.free = free


def record_retrieved(passages: Optional[Iterable[Dict[str, Any]]]) -> None:
    meter = _active.get()
    if meter is None:
        return
    for passage in passages or []:
        text = passage.get("chunk_text") or passage.get("content") or passage.get("text") or ""
        meter.retrieved_chars += len(text) if isinstance(text, str) else 0


def meter_reply(func: Callable) -> Callable:
    """Records what a provider call returns: the string of a plain call, or every streamed chunk."""
    if inspect.isgeneratorfunction(func):
        @functools.wraps(func)
        def stream_wrapper(*args, **kwargs):
            for chunk in func(*args, **kwargs):
                record_reply(chunk)
                yield chunk
        return stream_wrapper

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        reply = func(*args, **kwargs)
        record_reply(reply)
        return reply
    return wrapper
