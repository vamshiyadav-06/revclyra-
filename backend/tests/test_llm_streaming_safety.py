"""Streaming failover safety: a provider may be replaced only before its first visible token.

Runs LLMService.stream_answer (knowledge answers) and stream_sprint_reply (_stream_configured) against the
fake SDKs of test_llm_routing; no network, no real key."""

import pytest

from backend.tests.test_llm_routing import (GEMINI_KEY, GROQ_KEY, OR_KEY, UP, Fakes, FakeStream, StatusError,
                                            called, llm_module, service, tiers as _tiers)
from backend.app.services import llm_metrics

tiers = _tiers

LLMStreamInterrupted = llm_module.LLMStreamInterrupted


def stream_answer():
    meta, info = llm_module.GenerationResult(), {}
    with llm_module.generation_context(0, info):
        chunks = list(service.stream_answer("What is SAP CI?", [], result=meta))
    return chunks, meta, info


def stream_sprint():
    info = {}
    with llm_module.generation_context(0, info):
        chunks = list(service.stream_sprint_reply("What is SAP CI?"))
    return chunks, info


@pytest.mark.parametrize("run", ["answer", "sprint"])
def test_a_provider_failing_before_its_first_token_is_replaced(tiers, run):
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: StatusError(503, "unavailable"),
                                  GEMINI_KEY: lambda m: "Streamed |from |Gemini."})
    if run == "answer":
        chunks, meta, info = stream_answer()
        assert meta.provider == "gemini" and meta.available is True
    else:
        chunks, info = stream_sprint()
    assert "".join(chunks) == "Streamed from Gemini."
    assert (info["provider"], info["model"]) == ("gemini", "gm-a")
    assert called(OR_KEY) == []
    assert llm_metrics.provider_totals()["gemini"]["fallback_answers"] == 1


def test_an_empty_stream_counts_as_no_answer_and_falls_through(tiers):
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: FakeStream([])})
    chunks, meta, info = stream_answer()
    assert meta.provider == "gemini" and called(GROQ_KEY) == ["gq-a", "gq-b"]


@pytest.mark.parametrize("run", ["answer", "sprint"])
def test_a_failure_after_the_first_token_is_not_restarted_elsewhere(tiers, run):
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: FakeStream(["Visible ", "partial ", "answer"], fail_after=2)})
    received = []
    generator = service.stream_answer("What is SAP CI?", []) if run == "answer" else service.stream_sprint_reply("q")
    with llm_module.generation_context(0, {}):
        with pytest.raises(LLMStreamInterrupted):
            for chunk in generator:
                received.append(chunk)
    assert received == ["Visible ", "partial "]          # nothing repeated, nothing from another provider
    assert called(GROQ_KEY) == ["gq-a"]                   # not even Groq's second model
    assert called(GEMINI_KEY) == [] and called(OR_KEY) == []
    assert all(stream.closed for stream in Fakes.streams)


def test_no_duplicate_output_when_the_first_model_fails_before_any_token(tiers):
    state = {"n": 0}

    def groq(model):
        state["n"] += 1
        return StatusError(503) if model == "gq-a" else "One answer only."

    Fakes.behaviour = dict(UP, **{GROQ_KEY: groq})
    chunks, meta, info = stream_answer()
    assert "".join(chunks) == "One answer only."
    assert (meta.provider, info["model"]) == ("groq", "gq-b")


def test_the_provider_stream_is_closed_when_the_consumer_stops_early(tiers):
    Fakes.behaviour = dict(UP, **{GROQ_KEY: lambda m: FakeStream(["First ", "second ", "third"])})
    with llm_module.generation_context(0, {}):
        generator = service.stream_answer("What is SAP CI?", [])
        assert next(generator) == "First "
        generator.close()  # client disconnected / request cancelled
    assert Fakes.streams and Fakes.streams[0].closed
    assert called(GEMINI_KEY) == [] and called(OR_KEY) == []


def test_the_answering_provider_and_model_are_recorded_for_a_streamed_answer(tiers):
    Fakes.behaviour = dict(UP)
    chunks, meta, info = stream_answer()
    assert "".join(chunks) == "Answer from Groq."
    assert (meta.provider, info["provider"], info["model"]) == ("groq", "groq", "gq-a")
    row = next(r for r in llm_metrics.model_metrics() if r["model"] == "gq-a")
    assert row["successes"] == 1 and row["calls_with_estimated_tokens"] == 1  # streams report no usage here
