"""Smart routing inside the existing router (services/llm_routing.py, LLMService._get_models/_provider_order).

The three tiers run their real provider functions against fake SDKs (Groq/OpenRouter clients and a fake
google.generativeai module): no network, no real key. Each test checks which provider actually answered."""

import importlib
import sys
from types import SimpleNamespace

import groq
import openai
import pytest

from backend.app.config import settings
from backend.app.services import llm_metrics, llm_routing, provider_keys
from backend.app.services.llm_service import LLMService, model_cooldowns

llm_module = importlib.import_module("backend.app.services.llm_service")
service = llm_module.llm_service

GROQ_KEY, GEMINI_KEY, OR_KEY = "test-groq-key-0001", "test-gemini-key-0001", "test-openrouter-key-0001"


class StatusError(Exception):
    def __init__(self, status, message="error"):
        super().__init__(f"Error code: {status} - {message}")
        self.status_code = status


class FakeStream:
    """An SDK stream: yields chunks, may fail after some of them, and records whether it was closed."""

    def __init__(self, pieces, fail_after=None):
        self.pieces, self.fail_after, self.closed = pieces, fail_after, False
        Fakes.streams.append(self)

    def __iter__(self):
        for index, piece in enumerate(self.pieces):
            if self.fail_after is not None and index == self.fail_after:
                raise StatusError(503, "connection reset mid-stream")
            yield SimpleNamespace(choices=[SimpleNamespace(
                delta=SimpleNamespace(content=piece),
                finish_reason="stop" if index == len(self.pieces) - 1 else None)])

    def close(self):
        self.closed = True


class Fakes:
    calls, behaviour, streams = [], {}, []


class FakeClient:
    def __init__(self, **kwargs):
        self.api_key = kwargs.get("api_key")
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        stream = bool(kwargs.get("stream"))
        Fakes.calls.append((self.api_key, kwargs["model"], stream))
        reply = Fakes.behaviour[self.api_key](kwargs["model"])
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, FakeStream):
            return reply
        if stream:
            pieces = reply.split(" ")
            return FakeStream([p if i == 0 else " " + p for i, p in enumerate(pieces)])
        choice = SimpleNamespace(message=SimpleNamespace(content=reply), finish_reason="stop")
        return SimpleNamespace(choices=[choice], usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20))


def install_fake_gemini(monkeypatch):
    state = {"key": None}

    def configure(api_key=None, **_kwargs):
        state["key"] = api_key

    class GenerativeModel:
        def __init__(self, model_name, system_instruction=None):
            self.name = model_name

        def generate_content(self, prompt, generation_config=None, request_options=None, stream=False):
            Fakes.calls.append((state["key"], self.name, stream))
            reply = Fakes.behaviour[state["key"]](self.name)
            if isinstance(reply, BaseException):
                raise reply
            if stream:
                return iter([SimpleNamespace(text=piece) for piece in reply.split("|")])
            return SimpleNamespace(candidates=[SimpleNamespace(finish_reason=1)], text=reply, usage_metadata=None)

    module = SimpleNamespace(configure=configure, GenerativeModel=GenerativeModel,
                             types=SimpleNamespace(GenerationConfig=lambda **kwargs: kwargs))
    monkeypatch.setitem(sys.modules, "google.generativeai", module)
    google = sys.modules.get("google")
    if google is not None:
        monkeypatch.setattr(google, "generativeai", module, raising=False)


@pytest.fixture
def tiers(monkeypatch):
    """Groq -> Gemini -> OpenRouter, every tier keyed with a fake key, default routing settings."""
    Fakes.calls, Fakes.behaviour, Fakes.streams = [], {}, []
    monkeypatch.setattr(groq, "Groq", FakeClient)
    monkeypatch.setattr(openai, "OpenAI", FakeClient)
    install_fake_gemini(monkeypatch)
    for name, value in {
        "LLM_LAST_RESORT_MODELS": "", "LLM_PROVIDER": "groq", "LLM_REQUEST_DEADLINE_SECONDS": 120.0,
        "LLM_ROUTING_STRATEGY": "priority", "LLM_REQUIRE_FREE_MODELS": False, "LLM_MODEL_PRICING": "",
        "LLM_DAILY_BUDGET_USD": 0.0, "LLM_MONTHLY_BUDGET_USD": 0.0, "LLM_CIRCUIT_BREAKER_ENABLED": True,
        "LLM_CIRCUIT_FAILURE_THRESHOLD": 5, "LLM_CIRCUIT_COOLDOWN_SECONDS": 60.0,
    }.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(service, "allowed_providers", {"groq", "gemini", "openrouter"})
    monkeypatch.setattr(service, "groq_api_key", GROQ_KEY)
    monkeypatch.setattr(service, "gemini_api_key", GEMINI_KEY)
    monkeypatch.setattr(service, "openrouter_api_key", OR_KEY)
    monkeypatch.setattr(service, "GROQ_MODELS", ["gq-a", "gq-b"])
    monkeypatch.setattr(service, "GEMINI_MODELS", ["gm-a"])
    monkeypatch.setattr(service, "OPENROUTER_MODELS", ["or-paid", "or-a:free"])
    monkeypatch.setattr(service, "_prepare_external_prompts", lambda provider, model, prompt, system: (prompt, system))
    for provider in provider_keys.PROVIDERS:
        for number in (1, 2, 3):
            monkeypatch.setattr(settings, f"{provider.upper()}_API_KEY_FALLBACK_{number}", "")
    model_cooldowns.clear()
    llm_routing.reset_cache()
    yield
    model_cooldowns.clear()


def answer():
    meta = llm_module.GenerationResult()
    text = service.generate_answer("What is SAP CI?", [], result=meta)
    return text, meta


def called(key):
    return [model for k, model, _ in Fakes.calls if k == key]


UP = {GROQ_KEY: lambda m: "Answer from Groq.", GEMINI_KEY: lambda m: "Answer from Gemini.",
      OR_KEY: lambda m: "Answer from OpenRouter."}


# --------------------------------------------------------------------------------- tier order

def test_groq_answers_when_it_is_healthy(tiers):
    Fakes.behaviour = dict(UP)
    text, meta = answer()
    assert (meta.provider, meta.model, text) == ("groq", "gq-a", "Answer from Groq.")
    assert called(GEMINI_KEY) == [] and called(OR_KEY) == []


def test_gemini_answers_when_groq_is_unavailable(tiers):
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: StatusError(503, "service unavailable")})
    text, meta = answer()
    assert (meta.provider, text) == ("gemini", "Answer from Gemini.")
    assert called(GROQ_KEY) == ["gq-a", "gq-b"] and called(OR_KEY) == []
    assert llm_metrics.provider_totals()["gemini"]["fallback_answers"] == 1


def test_openrouter_answers_when_groq_and_gemini_both_fail(tiers):
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: StatusError(503),
                                  GEMINI_KEY: lambda m: StatusError(500, "internal")})
    text, meta = answer()
    assert (meta.provider, meta.model, text) == ("openrouter", "or-paid", "Answer from OpenRouter.")
    assert meta.providers_attempted == ["groq", "gemini", "openrouter"]


def test_all_tiers_failing_gives_the_unavailable_answer_not_a_fabricated_one(tiers):
    Fakes.behaviour = {key: (lambda m: StatusError(503)) for key in (GROQ_KEY, GEMINI_KEY, OR_KEY)}
    text, meta = answer()
    assert meta.available is False and text == llm_module.UNAVAILABLE_RESPONSE


# --------------------------------------------------------------------------------- eligibility

@pytest.mark.parametrize("allow_free, expected", [
    (False, ["or-paid"]),
    (True, ["or-paid", "or-a:free"]),
])
def test_free_tier_flag_excludes_or_includes_free_models(monkeypatch, allow_free, expected):
    monkeypatch.setattr(settings, "LLM_ALLOW_FREE_TIER", allow_free)
    monkeypatch.setattr(settings, "LLM_OPENROUTER_MODELS", "or-paid,or-a:free")
    monkeypatch.setattr(settings, "LLM_LAST_RESORT_MODELS", "")
    monkeypatch.setattr(settings, "LLM_REQUIRE_FREE_MODELS", False)
    monkeypatch.setattr(settings, "LLM_DAILY_BUDGET_USD", 0.0)
    monkeypatch.setattr(settings, "LLM_MONTHLY_BUDGET_USD", 0.0)
    fresh = LLMService()
    assert fresh._get_models("openrouter", regeneration_index=0) == expected


def test_a_provider_outside_the_allowed_list_is_never_called(tiers, monkeypatch):
    monkeypatch.setattr(service, "allowed_providers", {"groq", "openrouter"})
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: StatusError(503)})
    text, meta = answer()
    assert meta.provider == "openrouter" and called(GEMINI_KEY) == []


def test_a_cooling_down_model_is_never_selected(tiers):
    Fakes.behaviour = dict(UP)
    model_cooldowns.record_failure("groq", "gq-a", StatusError(404, "model not found"))
    Fakes.calls.clear()
    text, meta = answer()
    assert (meta.provider, meta.model) == ("groq", "gq-b")
    assert "gq-a" not in called(GROQ_KEY)


def test_paid_models_are_never_selected_when_free_models_are_required(tiers, monkeypatch):
    monkeypatch.setattr(settings, "LLM_ALLOW_FREE_TIER", True)
    monkeypatch.setattr(settings, "LLM_REQUIRE_FREE_MODELS", True)
    # gq-b is priced 0/0 (e.g. a self-hosted or contractually free model); nothing else is known to be free.
    monkeypatch.setattr(settings, "LLM_MODEL_PRICING", '{"groq:gq-b": {"input": 0, "output": 0}}')
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: StatusError(503)})
    text, meta = answer()
    assert called(GROQ_KEY) == ["gq-b"]            # gq-a has no price: treated as paid, never called
    assert called(GEMINI_KEY) == []                # gm-a unpriced: skipped
    assert called(OR_KEY) == ["or-a:free"]         # only the ':free' model, never or-paid
    assert (meta.provider, meta.model) == ("openrouter", "or-a:free")


def test_free_models_required_with_none_eligible_gives_unavailable_not_a_paid_model(tiers, monkeypatch):
    monkeypatch.setattr(settings, "LLM_ALLOW_FREE_TIER", False)
    monkeypatch.setattr(settings, "LLM_REQUIRE_FREE_MODELS", True)
    Fakes.behaviour = dict(UP)
    text, meta = answer()
    assert Fakes.calls == [] and meta.available is False


def test_an_exhausted_budget_keeps_only_zero_cost_models(tiers, monkeypatch):
    monkeypatch.setattr(settings, "LLM_MODEL_PRICING",
                        '{"groq:gq-a": {"input": 10000, "output": 10000}, "openrouter:or-paid": {"input": 0, "output": 0}}')
    monkeypatch.setattr(settings, "LLM_DAILY_BUDGET_USD", 1.0)
    Fakes.behaviour = dict(UP)
    assert answer()[1].model == "gq-a"             # 100 in + 20 out tokens at $10,000/1M = $1.20 spent
    assert llm_metrics.budget_status()["daily"]["exhausted"] is True
    llm_routing.reset_cache()
    Fakes.calls.clear()
    text, meta = answer()
    assert called(GROQ_KEY) == [] and called(GEMINI_KEY) == []
    assert (meta.provider, meta.model) == ("openrouter", "or-paid")


def test_the_budget_never_blocks_anything_when_no_budget_is_set(tiers, monkeypatch):
    monkeypatch.setattr(settings, "LLM_MODEL_PRICING", '{"groq:gq-a": {"input": 10000, "output": 10000}}')
    Fakes.behaviour = dict(UP)
    for _ in range(3):
        assert answer()[1].model == "gq-a"


# --------------------------------------------------------------------------------- ordering

def test_priority_strategy_keeps_the_configured_order_even_for_a_failing_model(tiers):
    for _ in range(10):
        llm_metrics.record_failure("groq", "gq-a", "provider_error", "provider")
    assert service._get_models("groq", regeneration_index=0) == ["gq-a", "gq-b"]
    assert service._provider_order(regeneration_index=0) == ["groq", "gemini", "openrouter"]


def test_adaptive_strategy_demotes_an_unhealthy_model_and_provider(tiers, monkeypatch):
    monkeypatch.setattr(settings, "LLM_ROUTING_STRATEGY", "adaptive")
    monkeypatch.setattr(settings, "LLM_ROUTING_MIN_SAMPLES", 5)
    for _ in range(4):
        llm_metrics.record_failure("groq", "gq-a", "provider_error", "provider")
    assert service._get_models("groq", regeneration_index=0) == ["gq-a", "gq-b"]  # too few samples to judge
    llm_metrics.record_failure("groq", "gq-a", "provider_error", "provider")
    assert service._get_models("groq", regeneration_index=0) == ["gq-b", "gq-a"]
    assert service._provider_order(regeneration_index=0) == ["gemini", "openrouter", "groq"]


def test_adaptive_strategy_never_promotes_a_faster_lower_ranked_model(tiers, monkeypatch):
    monkeypatch.setattr(settings, "LLM_ROUTING_STRATEGY", "adaptive")
    for _ in range(5):
        llm_metrics.record_success("groq", "gq-a", 2000.0, 10, 10)
        llm_metrics.record_success("groq", "gq-b", 50.0, 10, 10)
    assert service._get_models("groq", regeneration_index=0) == ["gq-a", "gq-b"]


def test_adaptive_latency_ceiling_demotes_only_models_over_it(tiers, monkeypatch):
    monkeypatch.setattr(settings, "LLM_ROUTING_STRATEGY", "adaptive")
    monkeypatch.setattr(settings, "LLM_ROUTING_MAX_LATENCY_MS", 1000)
    llm_metrics.record_success("groq", "gq-a", 5000.0, 10, 10)
    llm_metrics.record_success("groq", "gq-b", 200.0, 10, 10)
    assert service._get_models("groq", regeneration_index=0) == ["gq-b", "gq-a"]


def test_an_unknown_strategy_falls_back_to_priority(monkeypatch):
    monkeypatch.setattr(settings, "LLM_ROUTING_STRATEGY", "fastest-wins")
    assert llm_routing.strategy() == "priority"


def test_regeneration_rotation_still_applies_cost_rules(tiers, monkeypatch):
    monkeypatch.setattr(settings, "LLM_REQUIRE_FREE_MODELS", True)
    monkeypatch.setattr(settings, "LLM_ALLOW_FREE_TIER", True)
    assert service._get_models("openrouter", regeneration_index=2) == ["or-a:free"]


# --------------------------------------------------------------------------------- usage and cost

def test_provider_reported_tokens_and_price_give_an_estimated_cost(tiers, monkeypatch):
    monkeypatch.setattr(settings, "LLM_MODEL_PRICING", '{"groq:gq-a": {"input": 1, "output": 2}}')
    Fakes.behaviour = dict(UP)
    answer()
    row = next(r for r in llm_metrics.model_metrics() if r["provider"] == "groq" and r["model"] == "gq-a")
    assert row["input_tokens"] == 100 and row["output_tokens"] == 20
    assert row["estimated_cost_usd"] == pytest.approx((100 * 1 + 20 * 2) / 1_000_000)
    assert row["calls_with_estimated_tokens"] == 0


def test_an_unpriced_model_reports_unknown_cost_not_zero(tiers):
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: StatusError(503)})
    answer()  # Gemini's fake reports no usage: tokens are estimated and flagged
    row = next(r for r in llm_metrics.model_metrics() if r["provider"] == "gemini")
    assert row["calls_with_unknown_cost"] == 1 and row["calls_with_estimated_tokens"] == 1


def test_a_free_model_is_not_assumed_to_cost_nothing_without_a_price(tiers, monkeypatch):
    monkeypatch.setattr(settings, "LLM_ALLOW_FREE_TIER", True)
    assert llm_metrics.estimate_cost("openrouter", "or-a:free", 100, 20) is None
    assert llm_metrics.is_zero_cost("openrouter", "or-a:free") is False
