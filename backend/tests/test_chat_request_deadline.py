"""Chat answers run under one request-wide deadline (2026-12-24 architecture audit, Phase 1 item 2).

Before: only /api/rag/query and the LLM stream step opened a deadline. The JSON chat endpoint had none, and a
nested answer stream opened a fresh budget of its own, so the provider cascade could outlive the request.
"""

import time

from backend.app.config import settings
from backend.app.services.detached_stream import detached
from backend.app.services.llm_service import (
    LLMService, RequestDeadline, current_deadline, deadline_scope, request_deadline_scope,
)


def test_an_inner_scope_never_starts_a_fresh_budget():
    with deadline_scope(RequestDeadline(seconds=5)) as outer:
        with request_deadline_scope(600) as inner:
            assert inner is outer
            assert current_deadline().remaining() <= 5
    assert current_deadline() is None


def test_the_default_budget_is_the_configured_request_deadline(monkeypatch):
    monkeypatch.setattr(settings, "LLM_REQUEST_DEADLINE_SECONDS", 42)
    with request_deadline_scope() as deadline:
        assert deadline.seconds == 42
    assert current_deadline() is None


def test_every_step_of_a_detached_answer_sees_the_same_deadline():
    seen = []

    def events():
        for index in range(3):
            seen.append(current_deadline())
            yield f"event-{index}"

    assert list(detached(events(), deadline_seconds=30)) == ["event-0", "event-1", "event-2"]
    assert seen[0] is not None and all(deadline is seen[0] for deadline in seen)
    assert seen[0].seconds == 30


def test_a_detached_answer_without_a_deadline_is_unchanged():
    seen = []

    def events():
        seen.append(current_deadline())
        yield "event"

    assert list(detached(events())) == ["event"]
    assert seen == [None]


def test_a_nested_answer_stream_cannot_outlive_the_request_deadline(monkeypatch):
    """The sprint stream used to open its own full budget; inside a chat request it must use what is left."""
    budgets = []

    def fake_stream(self, prompt, system_prompt, regeneration_index=None):
        budgets.append(current_deadline().remaining())
        yield "answer"

    monkeypatch.setattr(settings, "LLM_REQUEST_DEADLINE_SECONDS", 600)
    monkeypatch.setattr(LLMService, "_stream_configured", fake_stream)
    service = LLMService()

    def events():
        yield from service.stream_sprint_reply("question")

    assert "".join(detached(events(), deadline_seconds=2)) == "answer"
    assert budgets and budgets[0] <= 2


def test_provider_calls_stop_once_the_request_deadline_has_passed(monkeypatch):
    """After the deadline the Gemini loop tries no model and reports the deadline, instead of carrying on."""
    import google.generativeai as genai

    calls = []
    monkeypatch.setattr(genai, "configure", lambda **kwargs: None)
    monkeypatch.setattr(genai, "GenerativeModel", lambda **kwargs: calls.append(kwargs))
    for key, value in {"LLM_ALLOWED_PROVIDERS": "gemini", "LLM_PROVIDER": "gemini", "LLM_MODEL": "gemini-a",
                       "LLM_GEMINI_MODELS": "gemini-a,gemini-b", "LLM_ALLOW_FREE_TIER": False}.items():
        monkeypatch.setattr(settings, key, value)
    service = LLMService()
    service.gemini_api_key = "test-key"
    with deadline_scope(RequestDeadline(seconds=0.01)):
        time.sleep(0.05)
        answer = service.generate_completion("question", "system")
    assert calls == []
    assert not answer or "couldn't generate" in answer.lower()
