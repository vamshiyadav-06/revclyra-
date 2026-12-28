"""Provider circuit breaker (services/llm_circuit.py) and its wiring into LLMService.

Unit tests drive the state machine with a fake clock; integration tests run the real provider functions
against fake SDK clients (no network, no real key) and check which provider is actually called."""

import importlib
import threading
import time
from types import SimpleNamespace

import groq
import openai
import pytest

from backend.app.config import settings
from backend.app.services import llm_circuit, llm_metrics, llm_state, provider_keys
from backend.app.services.llm_circuit import (CLOSED, HALF_OPEN, MODEL_FAILURE, NOT_A_FAILURE, OPEN,
                                              PROVIDER_FAILURE, CircuitBreaker, failure_scope)
from backend.app.services.llm_service import model_cooldowns

llm_module = importlib.import_module("backend.app.services.llm_service")
service = llm_module.llm_service

GROQ_KEY, OR_KEY = "test-groq-key-0001", "test-openrouter-key-0001"


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class StatusError(Exception):
    def __init__(self, status, message="error"):
        super().__init__(f"Error code: {status} - {message}")
        self.status_code = status


class FakeRedis:
    """Enough of redis-py (decode_responses=True) for RedisStore; one instance = one Redis server."""

    def __init__(self):
        self.lock = threading.Lock()
        self.data, self.expiry = {}, {}

    def _alive(self, key):
        if key in self.expiry and time.monotonic() >= self.expiry[key]:
            self.data.pop(key, None)
            self.expiry.pop(key, None)
        return key in self.data

    def hgetall(self, key):
        with self.lock:
            return dict(self.data[key]) if self._alive(key) else {}

    def hset(self, key, mapping):
        with self.lock:
            if not self._alive(key):
                self.data[key] = {}
            self.data[key].update(mapping)

    def hincrby(self, key, field, amount):
        with self.lock:
            if not self._alive(key):
                self.data[key] = {}
            self.data[key][field] = str(int(self.data[key].get(field, "0")) + amount)
            return int(self.data[key][field])

    def hincrbyfloat(self, key, field, amount):
        with self.lock:
            if not self._alive(key):
                self.data[key] = {}
            self.data[key][field] = repr(float(self.data[key].get(field, "0")) + amount)
            return float(self.data[key][field])

    def get(self, key):
        with self.lock:
            return self.data.get(key) if self._alive(key) else None

    def set(self, key, value, px=None, nx=False):
        with self.lock:
            if nx and self._alive(key):
                return None
            self.data[key] = value
            if px:
                self.expiry[key] = time.monotonic() + px / 1000
            return True

    def pexpire(self, key, ms):
        with self.lock:
            self.expiry[key] = time.monotonic() + ms / 1000

    def delete(self, *keys):
        with self.lock:
            for key in keys:
                self.data.pop(key, None)
                self.expiry.pop(key, None)

    def sadd(self, key, *members):
        with self.lock:
            self.data.setdefault(key, set()).update(members)

    def smembers(self, key):
        with self.lock:
            return set(self.data.get(key, set()))


class BrokenRedis:
    def __getattr__(self, name):
        def fail(*args, **kwargs):
            raise ConnectionError("redis down")
        return fail


@pytest.fixture(autouse=True)
def breaker_settings(monkeypatch):
    monkeypatch.setattr(settings, "LLM_CIRCUIT_BREAKER_ENABLED", True)
    monkeypatch.setattr(settings, "LLM_CIRCUIT_FAILURE_THRESHOLD", 5)
    monkeypatch.setattr(settings, "LLM_CIRCUIT_COOLDOWN_SECONDS", 60.0)
    monkeypatch.setattr(settings, "LLM_CIRCUIT_PROBE_LEASE_SECONDS", 30.0)


def breaker(clock=None, store=None):
    return CircuitBreaker(store=store or llm_state.SharedStore(), clock=clock or Clock())


def fail(cb, n, provider="groq"):
    for _ in range(n):
        cb.record_failure(provider, "provider_error")


# ----------------------------------------------------------------------------------- state machine

def test_five_consecutive_failures_open_the_circuit_and_requests_skip_it():
    cb = breaker()
    fail(cb, 4)
    assert cb.snapshot("groq")["state"] == CLOSED and cb.allow("groq") is not None
    fail(cb, 1)
    snap = cb.snapshot("groq")
    assert snap["state"] == OPEN and snap["consecutive_failures"] == 5 and snap["times_opened"] == 1
    assert cb.allow("groq") is None
    assert cb.allow("gemini") is not None  # other providers are unaffected


def test_a_success_resets_the_consecutive_count():
    cb = breaker()
    fail(cb, 4)
    cb.record_success("groq")
    fail(cb, 4)
    assert cb.snapshot("groq")["state"] == CLOSED


def test_after_the_cooldown_one_request_becomes_the_half_open_probe():
    clock = Clock()
    cb = breaker(clock)
    fail(cb, 5)
    clock.now += 59
    assert cb.allow("groq") is None
    clock.now += 2
    assert cb.snapshot("groq")["state"] == HALF_OPEN
    permit = cb.allow("groq")
    assert permit is not None and permit.probe
    assert cb.allow("groq") is None  # the probe is in flight: nobody else uses the provider
    assert cb.snapshot("groq")["probe_in_progress"]


def test_a_successful_probe_closes_the_circuit():
    clock = Clock()
    cb = breaker(clock)
    fail(cb, 5)
    clock.now += 61
    assert cb.allow("groq").probe
    cb.record_success("groq")
    snap = cb.snapshot("groq")
    assert snap["state"] == CLOSED and snap["consecutive_failures"] == 0 and not snap["probe_in_progress"]
    permit = cb.allow("groq")
    assert permit is not None and not permit.probe


def test_a_failed_probe_reopens_the_circuit_for_a_new_cooldown():
    clock = Clock()
    cb = breaker(clock)
    fail(cb, 5)
    clock.now += 61
    assert cb.allow("groq").probe
    fail(cb, 1)
    snap = cb.snapshot("groq")
    assert snap["state"] == OPEN and snap["times_opened"] == 2 and snap["opened_at"] == clock.now
    clock.now += 30
    assert cb.allow("groq") is None
    clock.now += 31
    assert cb.allow("groq").probe


def test_a_probe_that_never_reports_releases_the_slot_after_its_lease(monkeypatch):
    monkeypatch.setattr(settings, "LLM_CIRCUIT_PROBE_LEASE_SECONDS", 1.0)
    clock = Clock()
    cb = breaker(clock)
    fail(cb, 5)
    clock.now += 61
    assert cb.allow("groq").probe
    assert cb.allow("groq") is None
    time.sleep(1.05)  # the lease uses the store's own clock
    assert cb.allow("groq").probe


def test_concurrent_requests_get_exactly_one_probe():
    clock = Clock()
    cb = breaker(clock)
    fail(cb, 5)
    clock.now += 61
    start, permits = threading.Barrier(24), []

    def request():
        start.wait()
        permits.append(cb.allow("groq"))

    threads = [threading.Thread(target=request) for _ in range(24)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for p in permits if p is not None and p.probe) == 1
    assert sum(1 for p in permits if p is None) == 23


def test_two_workers_sharing_redis_see_one_circuit_and_one_probe():
    redis_server = FakeRedis()
    clock = Clock()
    worker_a = breaker(clock, llm_state.SharedStore(llm_state.RedisStore(redis_server)))
    worker_b = breaker(clock, llm_state.SharedStore(llm_state.RedisStore(redis_server)))
    fail(worker_a, 3)
    fail(worker_b, 2)
    assert worker_a.snapshot("groq")["state"] == OPEN  # failures from both workers add up
    assert worker_b.allow("groq") is None
    clock.now += 61
    assert worker_a.allow("groq").probe
    assert worker_b.allow("groq") is None  # the other worker does not probe at the same time
    worker_a.record_success("groq")
    assert worker_b.snapshot("groq")["state"] == CLOSED and worker_b.allow("groq") is not None


def test_without_reachable_redis_the_breaker_falls_back_to_process_state():
    store = llm_state.SharedStore(llm_state.RedisStore(BrokenRedis()))
    cb = breaker(store=store)
    fail(cb, 5)
    assert cb.allow("groq") is None
    assert store.shared is False


def test_disabled_breaker_never_blocks(monkeypatch):
    monkeypatch.setattr(settings, "LLM_CIRCUIT_BREAKER_ENABLED", False)
    cb = breaker()
    fail(cb, 10)
    assert cb.allow("groq") is not None and cb.snapshot("groq")["state"] == CLOSED


def test_reset_closes_an_open_circuit():
    cb = breaker()
    fail(cb, 5)
    cb.reset("groq")
    assert cb.snapshot("groq")["state"] == CLOSED and cb.allow("groq") is not None


# ----------------------------------------------------------------------------------- what counts

def _api_core(name, code, message):
    cls = type(name, (Exception,), {"__module__": "google.api_core.exceptions"})
    err = cls(message)
    err.code = code
    return err


@pytest.mark.parametrize("error, scope", [
    (StatusError(401, "invalid api key"), PROVIDER_FAILURE),
    (StatusError(429, "rate limit exceeded"), PROVIDER_FAILURE),
    (StatusError(503, "service unavailable"), PROVIDER_FAILURE),
    (StatusError(500, "internal"), PROVIDER_FAILURE),
    (StatusError(402, "insufficient credits"), PROVIDER_FAILURE),
    (StatusError(404, "model not found"), MODEL_FAILURE),
    (StatusError(400, "context length exceeded"), NOT_A_FAILURE),
    (StatusError(413, "request too large"), NOT_A_FAILURE),
    (StatusError(422, "invalid request"), NOT_A_FAILURE),
    (StatusError(403, "flagged by moderation"), NOT_A_FAILURE),
    (_api_core("InvalidArgument", 400, "400 API key not valid. Please pass a valid API key."), PROVIDER_FAILURE),
    (_api_core("ServiceUnavailable", 503, "503 unavailable"), PROVIDER_FAILURE),
    (_api_core("NotFound", 404, "404 models/x is not found"), MODEL_FAILURE),
    (TimeoutError("timed out"), PROVIDER_FAILURE),
    (ConnectionError("connection refused"), PROVIDER_FAILURE),
    (llm_module.RequestDeadlineExceeded("deadline"), NOT_A_FAILURE),
    (llm_module.LLMStreamInterrupted(category="deadline"), NOT_A_FAILURE),
    (TypeError("bug in our code"), NOT_A_FAILURE),
])
def test_failure_scope(error, scope):
    assert failure_scope(error) == scope


def test_sdk_connection_errors_count_against_the_provider():
    import httpx
    err = groq.APIConnectionError(request=httpx.Request("POST", "https://api.groq.com/x"))
    assert failure_scope(err) == PROVIDER_FAILURE


# ----------------------------------------------------------------------------------- LLMService wiring

class FakeClient:
    calls, behaviour = [], {}

    def __init__(self, **kwargs):
        self.api_key = kwargs.get("api_key")
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        FakeClient.calls.append((self.api_key, kwargs["model"], bool(kwargs.get("stream"))))
        reply = FakeClient.behaviour[self.api_key](kwargs["model"])
        if isinstance(reply, BaseException):
            raise reply
        if kwargs.get("stream"):
            pieces = reply.split(" ")
            return [SimpleNamespace(choices=[SimpleNamespace(
                delta=SimpleNamespace(content=(p if i == 0 else " " + p)),
                finish_reason="stop" if i == len(pieces) - 1 else None)]) for i, p in enumerate(pieces)]
        choice = SimpleNamespace(message=SimpleNamespace(content=reply), finish_reason="stop")
        return SimpleNamespace(choices=[choice], usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20))


@pytest.fixture
def providers(monkeypatch):
    FakeClient.calls, FakeClient.behaviour = [], {}
    monkeypatch.setattr(groq, "Groq", FakeClient)
    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    monkeypatch.setattr(settings, "LLM_LAST_RESORT_MODELS", "")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_REQUEST_DEADLINE_SECONDS", 120.0)
    monkeypatch.setattr(service, "allowed_providers", {"groq", "gemini", "openrouter"})
    monkeypatch.setattr(service, "groq_api_key", GROQ_KEY)
    monkeypatch.setattr(service, "openrouter_api_key", OR_KEY)
    monkeypatch.setattr(service, "gemini_api_key", "")
    monkeypatch.setattr(service, "GROQ_MODELS", ["gq-a", "gq-b"])
    monkeypatch.setattr(service, "OPENROUTER_MODELS", ["or-a"])
    monkeypatch.setattr(service, "GEMINI_MODELS", ["gm-a"])
    monkeypatch.setattr(service, "_prepare_external_prompts", lambda provider, model, prompt, system: (prompt, system))
    for provider in provider_keys.PROVIDERS:
        for number in (1, 2, 3):
            monkeypatch.setattr(settings, f"{provider.upper()}_API_KEY_FALLBACK_{number}", "")
    clock = Clock()
    monkeypatch.setattr(llm_circuit.circuit_breaker, "_clock", clock)
    model_cooldowns.clear()
    yield clock
    model_cooldowns.clear()


def groq_calls():
    return [c for c in FakeClient.calls if c[0] == GROQ_KEY]


def answer():
    meta = llm_module.GenerationResult()
    text = service.generate_answer("What is SAP CI?", [], result=meta)
    return text, meta


def test_an_open_groq_circuit_routes_requests_to_the_next_provider_without_calling_groq(providers):
    FakeClient.behaviour = {GROQ_KEY: lambda m: StatusError(503, "unavailable"), OR_KEY: lambda m: "Answer from OpenRouter."}
    for _ in range(3):  # 2 Groq models per request; the 5th failure (3rd request, first model) opens the circuit
        text, meta = answer()
        assert meta.provider == "openrouter"
    assert llm_circuit.circuit_breaker.snapshot("groq")["state"] == OPEN
    assert len(groq_calls()) == 5  # once open, the request's remaining Groq model is not called either
    FakeClient.calls.clear()
    text, meta = answer()
    assert groq_calls() == []
    assert meta.provider == "openrouter" and meta.providers_attempted == ["openrouter"]
    totals = llm_metrics.provider_totals()
    assert totals["openrouter"]["fallback_answers"] == 4
    assert totals["groq"]["provider_failures"] == 5


def test_groq_recovers_by_itself_after_the_cooldown_without_a_restart(providers):
    clock = providers
    state = {"down": True}
    FakeClient.behaviour = {GROQ_KEY: lambda m: StatusError(503) if state["down"] else "Answer from Groq.",
                            OR_KEY: lambda m: "Answer from OpenRouter."}
    for _ in range(3):
        answer()
    assert llm_circuit.circuit_breaker.snapshot("groq")["state"] == OPEN
    state["down"] = False
    clock.now += 61
    FakeClient.calls.clear()
    text, meta = answer()  # this request is the probe
    assert meta.provider == "groq" and text == "Answer from Groq."
    assert groq_calls() == [(GROQ_KEY, "gq-a", False)]
    assert llm_circuit.circuit_breaker.snapshot("groq")["state"] == CLOSED
    assert answer()[1].provider == "groq"


def test_a_failing_probe_reopens_and_keeps_traffic_on_the_fallback(providers):
    clock = providers
    FakeClient.behaviour = {GROQ_KEY: lambda m: StatusError(503), OR_KEY: lambda m: "Answer from OpenRouter."}
    for _ in range(3):
        answer()
    clock.now += 61
    FakeClient.calls.clear()
    assert answer()[1].provider == "openrouter"
    assert groq_calls() == [(GROQ_KEY, "gq-a", False)]  # the probe's first call failed: no second Groq call
    assert llm_circuit.circuit_breaker.snapshot("groq")["state"] == OPEN
    FakeClient.calls.clear()
    answer()
    assert groq_calls() == []


def test_client_errors_never_open_the_circuit(providers):
    FakeClient.behaviour = {GROQ_KEY: lambda m: StatusError(400, "context length exceeded"),
                            OR_KEY: lambda m: "Answer from OpenRouter."}
    for _ in range(6):
        answer()
    assert llm_circuit.circuit_breaker.snapshot("groq")["state"] == CLOSED


def test_one_unavailable_model_does_not_open_a_provider_whose_other_model_answers(providers):
    FakeClient.behaviour = {GROQ_KEY: lambda m: StatusError(404, "model not found") if m == "gq-a" else "Answer from gq-b.",
                            OR_KEY: lambda m: "never"}
    for _ in range(8):
        model_cooldowns.clear()  # keep calling the 404 model, as if its cooldown had passed
        text, meta = answer()
        assert (meta.provider, meta.model) == ("groq", "gq-b")
    assert llm_circuit.circuit_breaker.snapshot("groq")["state"] == CLOSED


def test_streaming_skips_an_open_circuit_before_the_first_token(providers):
    FakeClient.behaviour = {GROQ_KEY: lambda m: StatusError(503), OR_KEY: lambda m: "Streamed answer from OpenRouter."}
    for _ in range(3):
        answer()
    FakeClient.calls.clear()
    info = {}
    with llm_module.generation_context(0, info):
        text = "".join(service.stream_sprint_reply("What is SAP CI?"))
    assert text == "Streamed answer from OpenRouter."
    assert groq_calls() == [] and info["provider"] == "openrouter"


def test_the_small_groq_classifier_respects_an_open_circuit(providers):
    FakeClient.behaviour = {GROQ_KEY: lambda m: StatusError(503), OR_KEY: lambda m: "x"}
    for _ in range(3):
        answer()
    FakeClient.calls.clear()
    assert service._fast_groq_reply("prompt", "gq-a", 2.0, 10, "purpose") is None
    assert groq_calls() == []
