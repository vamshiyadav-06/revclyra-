"""Phase 2: when the embedding model fails, chat answers from keyword search and says so.

Before, only RFP generation searched inside retrieval_service.lexical_fallback_on_embedding_error; a chat question
asked while the embedding model was down failed outright. Now every chat entry point (the chat stream and JSON
endpoints, /api/rag/query and its stream) searches inside the scope, and an answer built from keyword-only evidence
carries a visible note, an admin-only search mode, and never a "verified" status.

The pipeline is stubbed; the stubs search through the real RetrievalService._query_vectors_or_fallback, so the
scope each endpoint opens is what is under test.
"""

import contextvars
import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.app.api import messages as messages_api
from backend.app.api import rag as rag_api
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models.message import Message
from backend.app.services import token_wallet
from backend.app.services.conversation_memory_service import conversation_memory_service
from backend.app.services.llm_service import UNAVAILABLE_RESPONSE
from backend.app.services.public_payload import public_done_event
from backend.app.services.retrieval_notice import DEGRADED_RETRIEVAL_NOTICE, label_degraded_result
from backend.app.services.retrieval_service import (
    RetrievalModeTracker, lexical_fallback_on_embedding_error, retrieval_service, with_lexical_fallback,
)
from backend.tests.org_helpers import OrgFixtures, headers_for

client = TestClient(app)
ANSWER = "Convergent Invoicing transfers invoicing documents to FI-CA for posting."


def _result(**overrides):
    return {"answer": ANSWER, "source_type": "knowledge_base", "grounding_score": 0.9, "citations": [],
            "web_sources": [], "images": [], "follow_up_questions": [], "verification_status": "verified",
            **overrides}


def _search():
    """What the pipeline does when it retrieves: ask for query vectors (None means keyword-only)."""
    vectors, _hits = retrieval_service._query_vectors_or_fallback("minilm", ["fi-ca posting"])
    return vectors


def _answer(*args, **kwargs):
    _search()
    return _result()


def _stream(*args, **kwargs):
    yield {"type": "status", "stage": "retrieving", "message": "Searching"}
    _search()  # in a later step than the first, as in the real pipeline
    yield {"type": "token", "content": ANSWER}
    yield {"type": "done", **_result()}


@pytest.fixture
def fx(monkeypatch):
    monkeypatch.setattr(conversation_memory_service, "embed_message_content", lambda *a, **k: None)
    monkeypatch.setattr(token_wallet, "random_cost", lambda: 1_000)
    fixtures = OrgFixtures()
    yield fixtures
    fixtures.cleanup()


@pytest.fixture
def model_down(monkeypatch):
    def fail(profile_key, queries):
        raise RuntimeError("embedding model crashed")
    monkeypatch.setattr(retrieval_service, "_get_query_vectors", fail)


@pytest.fixture
def model_up(monkeypatch):
    monkeypatch.setattr(retrieval_service, "_get_query_vectors",
                        lambda profile_key, queries: ([np.ones(4, dtype=np.float32) for _ in queries], 0))


def _sse_done(response):
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
    return next(event for event in events if event["type"] == "done")


def _saved(message_id):
    with SessionLocal() as db:
        return db.get(Message, message_id).content


def _chat(user):
    return client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()["id"]


# ----------------------------------------------------------------------------- the chat endpoints

def test_a_chat_stream_answers_from_keyword_search_and_says_so_when_the_model_fails(fx, monkeypatch, model_down):
    monkeypatch.setattr(messages_api, "_invoke_rag_stream", _stream)
    user, admin = fx.user(), fx.user(is_admin=True)

    response = client.post(f"/api/chats/{_chat(user)}/messages/stream", headers=headers_for(user.id),
                           json={"content": "What is FI-CA?", "mode": "scholar"})
    assert response.status_code == 200, response.text
    done = _sse_done(response)
    assert done["answer"].startswith(ANSWER) and done["answer"].endswith(DEGRADED_RETRIEVAL_NOTICE)
    assert "retrieval_mode" not in done and "verification_status" not in done  # internals stay admin-only
    assert _saved(done["message_id"]).endswith(DEGRADED_RETRIEVAL_NOTICE)  # also when the chat is reopened

    response = client.post(f"/api/chats/{_chat(admin)}/messages/stream", headers=headers_for(admin.id),
                           json={"content": "What is FI-CA?", "mode": "scholar"})
    done = _sse_done(response)
    assert done["answer"].endswith(DEGRADED_RETRIEVAL_NOTICE)
    assert done["verification_status"] == "partial"  # never "verified" on keyword-only evidence
    assert done["retrieval_mode"]["mode"] == "lexical_only"
    assert done["retrieval_mode"]["failure_types"] == ["RuntimeError"]


def test_a_chat_stream_is_unchanged_when_the_model_works(fx, monkeypatch, model_up):
    monkeypatch.setattr(messages_api, "_invoke_rag_stream", _stream)
    admin = fx.user(is_admin=True)
    response = client.post(f"/api/chats/{_chat(admin)}/messages/stream", headers=headers_for(admin.id),
                           json={"content": "What is FI-CA?", "mode": "scholar"})
    done = _sse_done(response)
    assert done["answer"] == ANSWER and done["verification_status"] == "verified"
    assert "retrieval_mode" not in done


def test_the_json_chat_endpoint_labels_a_keyword_only_answer(fx, monkeypatch, model_down):
    monkeypatch.setattr(messages_api, "_invoke_rag_process", _answer)
    user = fx.user()
    response = client.post(f"/api/chats/{_chat(user)}/messages", headers=headers_for(user.id),
                           json={"content": "What is FI-CA?"})
    assert response.status_code == 200, response.text
    assert response.json()["content"].endswith(DEGRADED_RETRIEVAL_NOTICE)
    assert _saved(response.json()["id"]).endswith(DEGRADED_RETRIEVAL_NOTICE)


def test_rag_query_labels_a_keyword_only_answer(fx, monkeypatch, model_down):
    monkeypatch.setattr(rag_api.rag_service, "process_query", _answer)
    user, admin = fx.user(), fx.user(is_admin=True)

    public = client.post("/api/rag/query", headers=headers_for(user.id), json={"query": "What is FI-CA?"}).json()
    assert public["answer"].endswith(DEGRADED_RETRIEVAL_NOTICE)
    assert "retrieval_mode" not in public

    full = client.post("/api/rag/query", headers=headers_for(admin.id), json={"query": "What is FI-CA?"}).json()
    assert full["answer"].endswith(DEGRADED_RETRIEVAL_NOTICE)
    assert full["verification_status"] == "partial" and full["retrieval_mode"]["mode"] == "lexical_only"


def test_rag_query_stream_labels_a_keyword_only_answer(fx, monkeypatch, model_down):
    monkeypatch.setattr(rag_api.rag_service, "stream_query", _stream)
    user = fx.user()
    response = client.post("/api/rag/query/stream", headers=headers_for(user.id), json={"query": "What is FI-CA?"})
    assert response.status_code == 200, response.text
    done = _sse_done(response)
    assert done["answer"].endswith(DEGRADED_RETRIEVAL_NOTICE) and "retrieval_mode" not in done


def test_rag_query_is_unchanged_when_the_model_works(fx, monkeypatch, model_up):
    monkeypatch.setattr(rag_api.rag_service, "process_query", _answer)
    admin = fx.user(is_admin=True)
    full = client.post("/api/rag/query", headers=headers_for(admin.id), json={"query": "What is FI-CA?"}).json()
    assert full["answer"] == ANSWER and full["verification_status"] == "verified"
    assert full["retrieval_mode"] is None


# ----------------------------------------------------------------------------- the label

def _degraded():
    tracker = RetrievalModeTracker()
    tracker.lexical_only_searches = 1
    tracker.failure_types.append("RuntimeError")
    return tracker


def test_the_label_needs_a_keyword_only_search():
    assert label_degraded_result(_result(), None) == _result()
    assert label_degraded_result(_result(), RetrievalModeTracker()) == _result()
    partly = _degraded()
    partly.dense_searches = 2
    labelled = label_degraded_result(_result(), partly)
    assert labelled["retrieval_mode"]["mode"] == "partially_lexical"
    assert labelled["answer"].endswith(DEGRADED_RETRIEVAL_NOTICE)


def test_fixed_answers_refusals_and_errors_get_no_note():
    # UNAVAILABLE_RESPONSE is compared by exact text in many places; a note would break them.
    unavailable = label_degraded_result(_result(answer=UNAVAILABLE_RESPONSE, source_type="unavailable",
                                                verification_status="unavailable"), _degraded())
    assert unavailable["answer"] == UNAVAILABLE_RESPONSE and unavailable["verification_status"] == "unavailable"
    assert unavailable["retrieval_mode"]["mode"] == "lexical_only"  # an admin still sees why
    plain = label_degraded_result(_result(answer=UNAVAILABLE_RESPONSE, source_type="knowledge_base"), _degraded())
    assert plain["answer"] == UNAVAILABLE_RESPONSE
    for source_type in ("refusal", "error"):
        assert label_degraded_result(_result(source_type=source_type), _degraded())["answer"] == ANSWER


def test_an_insufficient_evidence_answer_gets_the_note():
    # Nothing found by keyword search alone may well be found by a full search later.
    result = label_degraded_result(_result(answer="No passage covers this.", source_type="insufficient_evidence",
                                           verification_status="insufficient"), _degraded())
    assert result["answer"].endswith(DEGRADED_RETRIEVAL_NOTICE) and result["verification_status"] == "insufficient"


def test_the_label_is_added_once_and_survives_the_public_payload():
    once = label_degraded_result(label_degraded_result(_result(), _degraded()), _degraded())
    assert once["answer"].count(DEGRADED_RETRIEVAL_NOTICE) == 1
    public = public_done_event({"type": "done", **once})
    assert public["answer"].endswith(DEGRADED_RETRIEVAL_NOTICE)
    assert "retrieval_mode" not in public and "verification_status" not in public


# ----------------------------------------------------------------------------- the scope across stream steps

def test_the_fallback_scope_holds_in_every_step_even_when_each_runs_in_another_context(model_down):
    # Starlette may run each step of a StreamingResponse in a different thread and context.
    def pipeline():
        yield _search()
        yield _search()

    tracker = RetrievalModeTracker()
    steps = with_lexical_fallback(pipeline(), tracker)
    outputs = [contextvars.copy_context().run(next, steps) for _ in range(2)]
    assert outputs == [None, None]  # keyword-only, not an exception
    assert tracker.lexical_only_searches == 2
    with pytest.raises(RuntimeError, match="crashed"):
        _search()  # outside the scope a failure still propagates


def test_a_nested_scope_records_on_its_own_tracker(model_down):
    outer = RetrievalModeTracker()

    def pipeline():
        with lexical_fallback_on_embedding_error() as inner:  # as RFP generation does, within one step
            _search()
        yield inner

    inner = next(with_lexical_fallback(pipeline(), outer))
    assert inner.lexical_only_searches == 1 and outer.lexical_only_searches == 0
