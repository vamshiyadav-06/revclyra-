"""Phase 3 instrumentation hooks: provider calls, stage timings, searches, the inference queue and finished
answers record their metrics (observability/metrics.py) at the points the existing code already reaches."""

import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.app.api import messages as messages_api
from backend.app.api import rag as rag_api
from backend.app.config import settings
from backend.app.main import app
from backend.app.observability import metrics
from backend.app.services import audit_log, token_wallet
from backend.app.services.conversation_memory_service import conversation_memory_service
from backend.app.services.embedding_scheduler import EmbeddingTimeout, InferenceScheduler, SchedulerConfig
from backend.app.services.llm_service import LLMService, LLMStreamInterrupted, ModelCooldowns
from backend.app.services.rag_service import RAGService
from backend.app.services.rag_stages.trace import StageTrace
from backend.app.services.retrieval_service import retrieval_service
from backend.tests.org_helpers import OrgFixtures, headers_for

client = TestClient(app)

ANSWER = "Convergent Invoicing transfers invoicing documents to FI-CA for posting."


def _value(name, **labels):
    return metrics.REGISTRY.get_sample_value(name, labels) or 0.0


class _Status(Exception):
    def __init__(self, status_code, message="x"):
        super().__init__(message)
        self.status_code = status_code


# --- provider calls ------------------------------------------------------------------------------------------

def test_a_provider_failure_is_counted_with_its_category():
    before = _value("revclyra_llm_failures_total", provider="groq", model="openai/gpt-oss-120b", error="rate_limited")
    ModelCooldowns().record_failure("groq#2", "openai/gpt-oss-120b", _Status(429, "rate limit"))
    assert _value("revclyra_llm_failures_total", provider="groq", model="openai/gpt-oss-120b",
                  error="rate_limited") == before + 1


def test_a_deadline_while_streaming_is_counted_as_deadline():
    before = _value("revclyra_llm_failures_total", provider="gemini", model="gemini-2.5-flash", error="deadline")
    ModelCooldowns().record_failure("gemini", "gemini-2.5-flash", LLMStreamInterrupted(category="deadline"))
    assert _value("revclyra_llm_failures_total", provider="gemini", model="gemini-2.5-flash",
                  error="deadline") == before + 1


def _groq_only(monkeypatch, models, replies):
    """Groq as the only provider, its models in order, and a fake client answering `replies` one call at a time
    (the fake-client pattern of test_llm_egress_controls.py)."""
    monkeypatch.setattr(settings, "LLM_ALLOWED_PROVIDERS", "groq")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_MODEL", models[0])
    monkeypatch.setattr(settings, "LLM_GROQ_MODELS", ",".join(models))
    monkeypatch.setattr(settings, "LLM_ALLOW_FREE_TIER", False)
    monkeypatch.setattr(audit_log, "record", lambda *args, **kwargs: None)
    queue = list(replies)

    class FakeGroq:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        @staticmethod
        def create(**kwargs):
            choice = SimpleNamespace(message=SimpleNamespace(content=queue.pop(0)), finish_reason="stop")
            return SimpleNamespace(choices=[choice], usage=None)

    monkeypatch.setattr("groq.Groq", FakeGroq)
    service = LLMService()
    service.groq_api_key = "test-key"
    return service


def test_a_successful_groq_answer_records_its_time(monkeypatch):
    service = _groq_only(monkeypatch, ["obs-groq-ok"], ["ok"])
    before = _value("revclyra_llm_request_seconds_count", provider="groq", model="obs-groq-ok")
    assert service.generate_completion("Summarise the evidence.", "system")
    assert _value("revclyra_llm_request_seconds_count", provider="groq", model="obs-groq-ok") == before + 1


def test_an_empty_groq_reply_is_counted_as_empty_response(monkeypatch):
    service = _groq_only(monkeypatch, ["obs-groq-empty", "obs-groq-next"], ["", "ok"])
    before = _value("revclyra_llm_failures_total", provider="groq", model="obs-groq-empty", error="empty_response")
    assert service.generate_completion("Summarise the evidence.", "system")
    assert _value("revclyra_llm_failures_total", provider="groq", model="obs-groq-empty",
                  error="empty_response") == before + 1


# --- answer stages and searches -----------------------------------------------------------------------------

def test_stage_timings_are_observed_even_when_the_trace_is_off(monkeypatch):
    monkeypatch.setattr(settings, "RAG_STAGE_TRACE_ENABLED", False)
    metrics.WINDOW.clear()
    trace = StageTrace()
    trace.record_ms("retrieval", 1500.0)
    trace.record_ms("generation", 900.0)
    before = _value("revclyra_answer_stage_seconds_count", stage="retrieval")
    RAGService._attach_stage_trace(trace, {}, {})
    assert _value("revclyra_answer_stage_seconds_count", stage="retrieval") == before + 1
    assert metrics.WINDOW.samples("retrieval_seconds", 1) == [1.5]


def test_an_abstention_observes_its_stage_timings_when_the_trace_is_off(monkeypatch):
    monkeypatch.setattr(settings, "RAG_STAGE_TRACE_ENABLED", False)
    trace = StageTrace()
    trace.record_ms("retrieval", 800.0)
    before = _value("revclyra_answer_stage_seconds_count", stage="retrieval")
    payload = RAGService._abstain_payload("knowledge_base", 0.0, 0.0, trace)
    assert _value("revclyra_answer_stage_seconds_count", stage="retrieval") == before + 1
    assert "diagnostics" not in payload and "validation_audit" not in payload  # the trace itself stays off


def test_searches_are_timed_by_kind_and_cache():
    before = _value("revclyra_search_seconds_count", kind="batch", cache="hit")
    retrieval_service._set_last_metrics({"cache_hit": True, "total_ms": 12.0}, kind="batch")
    assert _value("revclyra_search_seconds_count", kind="batch", cache="hit") == before + 1


# --- the inference queue ------------------------------------------------------------------------------------

def _blocking_encoder(gate):
    def encode(texts):
        gate.wait(5)
        return np.ones((len(texts), 4), dtype=np.float32)
    return encode


def test_the_inference_queue_records_encode_time():
    sched = InferenceScheduler("obs-test", lambda texts: np.ones((len(texts), 4), dtype=np.float32), SchedulerConfig())
    before = _value("revclyra_embedding_encode_seconds_count", scheduler="obs-test")
    sched.submit(["q"])
    sched.shutdown()
    assert _value("revclyra_embedding_encode_seconds_count", scheduler="obs-test") == before + 1


def test_an_interactive_embedding_timeout_enters_the_window():
    metrics.WINDOW.clear()
    gate = threading.Event()
    sched = InferenceScheduler("obs-timeout", _blocking_encoder(gate), SchedulerConfig(interactive_timeout_s=0.2))
    holder = threading.Thread(target=lambda: pytest.raises(Exception, sched.submit, ["busy"]))
    holder.start()
    time.sleep(0.05)
    with pytest.raises(EmbeddingTimeout):
        sched.submit(["waits"])
    gate.set()
    holder.join(2)
    sched.shutdown()
    assert metrics.WINDOW.total("embedding_timeouts", 1) >= 1


# --- finished answers ---------------------------------------------------------------------------------------

@pytest.fixture
def fx(monkeypatch):
    monkeypatch.setattr(conversation_memory_service, "embed_message_content", lambda *a, **k: None)
    monkeypatch.setattr(token_wallet, "random_cost", lambda: 1_234)
    fixtures = OrgFixtures()
    yield fixtures
    fixtures.cleanup()


def _result(status="verified", **extra):
    return {
        "answer": ANSWER, "source_type": "knowledge_base", "grounding_score": 0.9, "citations": [], "web_sources": [],
        "images": [], "follow_up_questions": [], "verification_status": status, **extra,
    }


def _stream(*args, **kwargs):
    yield {"type": "token", "content": ANSWER}
    yield {"type": "done", **_result("verified")}


def _new_chat(user):
    return client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()


def test_a_chat_answer_is_counted_once(fx, monkeypatch):
    monkeypatch.setattr(messages_api, "_invoke_rag_process", lambda *a, **k: _result("verified"))
    user = fx.user()
    chat = _new_chat(user)
    before = _value("revclyra_questions_total", endpoint="chat", mode="scholar", outcome="verified")

    response = client.post(f"/api/chats/{chat['id']}/messages", headers=headers_for(user.id),
                           json={"content": "What is FI-CA?"})

    assert response.status_code == 200, response.text
    assert _value("revclyra_questions_total", endpoint="chat", mode="scholar", outcome="verified") == before + 1


def test_a_keyword_only_chat_answer_is_counted_as_degraded(fx, monkeypatch):
    monkeypatch.setattr(messages_api, "_invoke_rag_process",
                        lambda *a, **k: _result("verified", retrieval_mode={"mode": "lexical_only"}))
    user = fx.user()
    chat = _new_chat(user)
    before = _value("revclyra_answers_degraded_total", endpoint="chat")

    response = client.post(f"/api/chats/{chat['id']}/messages", headers=headers_for(user.id),
                           json={"content": "What is FI-CA?"})

    assert response.status_code == 200, response.text
    assert _value("revclyra_answers_degraded_total", endpoint="chat") == before + 1


def test_streamed_and_direct_rag_answers_are_counted(fx, monkeypatch):
    monkeypatch.setattr(messages_api, "_invoke_rag_stream", _stream)
    monkeypatch.setattr(rag_api.rag_service, "process_query", lambda *a, **k: _result("verified"))
    monkeypatch.setattr(rag_api.rag_service, "stream_query", _stream)
    user = fx.user()
    chat = _new_chat(user)
    endpoints = ("chat_stream", "rag", "rag_stream")
    before = {e: _value("revclyra_questions_total", endpoint=e, mode="scholar", outcome="verified") for e in endpoints}

    responses = [
        client.post(f"/api/chats/{chat['id']}/messages/stream", headers=headers_for(user.id),
                    json={"content": "What is FI-CA?", "mode": "scholar"}),
        client.post("/api/rag/query", headers=headers_for(user.id), json={"query": "What is FI-CA?"}),
        client.post("/api/rag/query/stream", headers=headers_for(user.id), json={"query": "What is FI-CA?"}),
    ]

    assert [r.status_code for r in responses] == [200, 200, 200], [r.text[:200] for r in responses]
    after = {e: _value("revclyra_questions_total", endpoint=e, mode="scholar", outcome="verified") for e in endpoints}
    assert after == {e: before[e] + 1 for e in endpoints}


STREAM_ROUTE = "/api/chats/{chat_id}/messages/stream"


def _failing_rag_stream(*args, **kwargs):
    yield {"type": "token", "content": "Partial answer"}
    raise RuntimeError("pipeline failed mid-stream")


def _failing(*args, **kwargs):
    raise RuntimeError("sprint failed")


@pytest.mark.parametrize("mode", ["scholar", "sprint"])
def test_a_failed_stream_is_an_error_answer_and_a_recent_error(fx, monkeypatch, mode):
    # The UI asks every question through the stream. A failure there still answers 200, with an error event, so
    # without these records a broken answer path would look like a quiet system.
    if mode == "scholar":
        monkeypatch.setattr(messages_api, "_invoke_rag_stream", _failing_rag_stream)
    else:
        monkeypatch.setattr(messages_api, "classify_identity", _failing)
    user = fx.user()
    chat = _new_chat(user)
    before = _value("revclyra_questions_total", endpoint="chat_stream", mode=mode, outcome="error")
    errors = _value("revclyra_unhandled_errors_total", route=STREAM_ROUTE, error="RuntimeError")

    response = client.post(f"/api/chats/{chat['id']}/messages/stream", headers=headers_for(user.id),
                           json={"content": "What is FI-CA?", "mode": mode})

    assert response.status_code == 200 and "Generation interrupted" in response.text, response.text[:300]
    assert _value("revclyra_questions_total", endpoint="chat_stream", mode=mode, outcome="error") == before + 1
    assert _value("revclyra_unhandled_errors_total", route=STREAM_ROUTE, error="RuntimeError") == errors + 1
    latest = metrics.recent_errors()[0]
    assert {key: latest[key] for key in ("route", "error", "request_id")} == {
        "route": STREAM_ROUTE, "error": "RuntimeError", "request_id": response.headers["X-Request-ID"]}
