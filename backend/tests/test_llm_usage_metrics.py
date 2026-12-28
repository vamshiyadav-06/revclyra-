"""Usage metrics on the LLM provider dashboard: every real model call is counted once, against the provider and
model that made it, and nothing else (health checks, dashboard refreshes) changes the counters.

Uses the fake SDKs of test_llm_routing; no network, no real key."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.services import llm_health, llm_metrics
from backend.tests.test_llm_routing import (GEMINI_KEY, GROQ_KEY, OR_KEY, UP, FakeClient, Fakes, StatusError,
                                            answer, llm_module, service, tiers as _tiers)

tiers = _tiers

PROVIDERS = ("groq", "gemini", "openrouter")
KEY_OF = {GROQ_KEY: "groq", GEMINI_KEY: "gemini", OR_KEY: "openrouter"}


def calls_made():
    """Provider calls the fake SDKs actually received."""
    counts = dict.fromkeys(PROVIDERS, 0)
    for key, _model, _stream in Fakes.calls:
        counts[KEY_OF[key]] += 1
    return counts


def totals():
    return llm_metrics.provider_totals()


def sprint_stream():
    info = {}
    with llm_module.generation_context(0, info):
        text = "".join(service.stream_sprint_reply("What is SAP CI?"))
    return text, info


# --------------------------------------------------------------------------------- the three user scenarios

def test_three_answers_groq_then_gemini_fallback_then_openrouter_fallback_are_all_counted(tiers):
    Fakes.behaviour = dict(UP)
    assert answer()[1].provider == "groq"
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: StatusError(503, "unavailable")})
    assert answer()[1].provider == "gemini"
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: StatusError(503), GEMINI_KEY: lambda m: StatusError(500)})
    assert answer()[1].provider == "openrouter"

    t = totals()
    # Every attempt the providers received is a counted request (failed ones included), no more, no less.
    assert {p: t[p]["requests"] for p in PROVIDERS} == calls_made()
    assert {p: t[p]["successes"] for p in PROVIDERS} == {"groq": 1, "gemini": 1, "openrouter": 1}
    assert {p: t[p]["fallback_answers"] for p in PROVIDERS} == {"groq": 0, "gemini": 1, "openrouter": 1}
    assert t["groq"]["failures"] == t["groq"]["requests"] - 1 and t["gemini"]["failures"] == 1
    # Provider-reported usage (the fake returns 100 in / 20 out) is used, not an estimate.
    assert t["groq"]["input_tokens"] == 100 and t["groq"]["output_tokens"] == 20
    assert t["groq"]["calls_with_estimated_tokens"] == 0
    for provider in PROVIDERS:
        assert t[provider]["last_success_at"] and t[provider]["avg_latency_ms"] is not None
    # Fallbacks are filed under the model that answered, never under "unknown".
    assert {(r["provider"], r["model"]) for r in llm_metrics.model_metrics() if r["fallback_answers"]} == {
        ("gemini", "gm-a"), ("openrouter", "or-paid")}


def test_streamed_fallback_is_filed_under_the_answering_model_after_the_stream_completes(tiers):
    """Regression: _stream_configured recorded the fallback at the first chunk, before the provider stream had
    set the answering model, so the dashboard showed it under model "unknown"."""
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: StatusError(503, "unavailable"),
                                  GEMINI_KEY: lambda m: "Streamed |from |Gemini."})
    text, info = sprint_stream()
    assert text == "Streamed from Gemini." and info["model"] == "gm-a"
    rows = {(r["provider"], r["model"]): r for r in llm_metrics.model_metrics()}
    assert ("gemini", "unknown") not in rows
    assert rows[("gemini", "gm-a")]["fallback_answers"] == 1 and rows[("gemini", "gm-a")]["successes"] == 1
    # Streams carry no usage in these SDK calls: their tokens are estimated and flagged as such.
    assert rows[("gemini", "gm-a")]["calls_with_estimated_tokens"] == 1


def test_a_stream_that_fails_after_partial_output_is_a_failure_not_a_success(tiers):
    from backend.tests.test_llm_routing import FakeStream
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: FakeStream(["Part ", "of ", "it"], fail_after=2)})
    meta, info = llm_module.GenerationResult(), {}
    with pytest.raises(llm_module.LLMStreamInterrupted):
        with llm_module.generation_context(0, info):
            list(service.stream_answer("What is SAP CI?", [], result=meta))
    groq = totals()["groq"]
    assert groq["requests"] == 1 and groq["failures"] == 1 and groq["successes"] == 0


# --------------------------------------------------------------------------------- calls that were not counted

def test_classifier_calls_are_counted_with_provider_tokens(tiers, monkeypatch):
    monkeypatch.setattr(settings, "INTENT_ANALYZER_MODEL", "gq-b")
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: '{"category": "sap_brim"}'})
    # conftest stubs the bound method offline; call the real one.
    assert llm_module.LLMService.analyze_question_intent(service, "What is SAP CI?") == '{"category": "sap_brim"}'
    row = next(r for r in llm_metrics.model_metrics() if (r["provider"], r["model"]) == ("groq", "gq-b"))
    assert row["requests"] == row["successes"] == 1 and row["input_tokens"] == 100
    assert row["calls_with_estimated_tokens"] == 0 and row["fallback_answers"] == 0


def test_answer_continuations_are_counted_and_their_failures_too(tiers):
    Fakes.behaviour = dict(UP, **{OR_KEY: lambda m: StatusError(503, "unavailable")})
    assert service._continue_groq(FakeClient(api_key=GROQ_KEY), "gq-a", "sys", "prompt", "partial") == "Answer from Groq."
    assert service._continue_openrouter(FakeClient(api_key=OR_KEY), "or-paid", "sys", "prompt", "partial") is None
    t = totals()
    assert (t["groq"]["requests"], t["groq"]["successes"]) == (1, 1)
    assert (t["openrouter"]["requests"], t["openrouter"]["failures"]) == (1, 1)


def test_gemini_continuation_is_counted_under_the_plain_model_name(tiers, monkeypatch):
    model = SimpleNamespace(model_name="models/gm-a",
                            generate_content=lambda *a, **k: SimpleNamespace(text="the rest", usage_metadata=None))
    assert service._continue_gemini(model, "prompt", "partial") == "the rest"
    row = next(r for r in llm_metrics.model_metrics() if r["provider"] == "gemini")
    assert (row["model"], row["successes"]) == ("gm-a", 1)


def test_query_rewriter_calls_are_counted(tiers, monkeypatch):
    from backend.app.services import query_rewriter as qr
    rewriter = qr.query_rewriter
    client = FakeClient(api_key=GROQ_KEY)
    monkeypatch.setattr(rewriter, "client", client)
    monkeypatch.setattr(settings, "LLM_GROQ_MODELS", "gq-a")
    monkeypatch.setattr(settings, "LLM_MODEL", "")
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: "What does SAP Convergent Invoicing do?"})
    before = totals().get("groq", {}).get("requests", 0)
    result = rewriter.resolve_query("and what does it do?", [
        {"role": "user", "content": "Tell me about SAP Convergent Invoicing"},
        {"role": "assistant", "content": "SAP Convergent Invoicing aggregates billable items."}])
    groq_calls = sum(1 for key, _m, _s in Fakes.calls if key == GROQ_KEY)
    assert groq_calls >= 1, result
    assert totals()["groq"]["requests"] - before == groq_calls


# --------------------------------------------------------------------------------- what must not count

def test_health_checks_never_change_usage_counters(tiers, monkeypatch):
    monkeypatch.setattr(llm_health, "_list_models", lambda provider, key: ["gq-a", "gq-b", "gm-a", "or-paid", "or-a:free"])
    assert llm_health.run_checks(force=True)["ran"]
    assert llm_metrics.model_metrics() == []
    assert all(p["requests"] == 0 for p in llm_health.provider_health()["providers"] if "requests" in p)


def test_the_admin_metrics_endpoint_returns_the_latest_counters_and_refreshing_never_resets_them(tiers):
    from backend.app.main import app
    from backend.app.security.auth import get_current_admin_user
    app.dependency_overrides[get_current_admin_user] = lambda: SimpleNamespace(id="admin", is_admin=True)
    try:
        client = TestClient(app)
        empty = client.get("/api/admin/llm/providers/metrics").json()
        assert empty["providers"] == {} and empty["counting_since"] > 0
        Fakes.behaviour = dict(UP)
        answer()
        first = client.get("/api/admin/llm/providers/metrics").json()
        assert first["providers"]["groq"]["requests"] == 1 and first["providers"]["groq"]["successes"] == 1
        second = client.get("/api/admin/llm/providers/metrics").json()
        assert second["providers"] == first["providers"]
        Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: StatusError(503)})
        answer()
        third = client.get("/api/admin/llm/providers/metrics").json()
        assert third["providers"]["gemini"]["fallback_answers"] == 1
        assert third["providers"]["groq"]["requests"] > first["providers"]["groq"]["requests"]
        text = str(third)
        assert GROQ_KEY not in text and GEMINI_KEY not in text and OR_KEY not in text and "What is SAP CI" not in text
    finally:
        app.dependency_overrides.pop(get_current_admin_user, None)


def test_counting_since_is_the_process_start_without_redis(tiers):
    assert llm_metrics.counting_since() == llm_metrics.PROCESS_STARTED_AT


def test_image_analysis_calls_are_counted(tiers, monkeypatch):
    from backend.app.services import image_vision_service as vision, provider_clients
    monkeypatch.setattr(settings, "VISION_EXTERNAL_ENABLED", True)
    monkeypatch.setattr(settings, "GROQ_API_KEY", GROQ_KEY)
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", OR_KEY)
    monkeypatch.setattr(settings, "VISION_GROQ_MODELS", "gq-vision")
    monkeypatch.setattr(settings, "VISION_OPENROUTER_MODELS", "or-vision")
    monkeypatch.setattr(provider_clients, "allowed_providers", lambda: {"groq", "openrouter"})
    monkeypatch.setattr(provider_clients, "compatible_client",
                        lambda key, base_url, timeout, headers=None: FakeClient(api_key=key))
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: StatusError(503, "unavailable"),
                                  OR_KEY: lambda m: "A billing document screenshot."})
    text, model = vision._call_vision_models("data:image/png;base64,AAAA")
    assert (text, model) == ("A billing document screenshot.", "or-vision")
    rows = {(r["provider"], r["model"]): r for r in llm_metrics.model_metrics()}
    assert rows[("groq", "gq-vision")]["failures"] == 1 and rows[("openrouter", "or-vision")]["successes"] == 1
