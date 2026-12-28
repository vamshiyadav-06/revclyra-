"""Every answer endpoint applies the same wallet, ownership and rate-limit rules (audit API-01, API-02, API-03).

Before the cleanup, /api/rag/query and /api/rag/query/stream never checked or charged the token wallet, the
non-streaming POST /chats/{id}/messages checked the balance but never charged, and /api/chats/extract-url
had no rate-limit budget. These tests pin the shared behaviour."""

import json

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.requests import Request

from backend.app import main
from backend.app.api import messages as messages_api
from backend.app.api import rag as rag_api
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models.chat import Chat
from backend.app.models.message import Message
from backend.app.models.user import User
from backend.app.services import token_meter, token_wallet
from backend.app.services.conversation_memory_service import conversation_memory_service
from backend.tests.org_helpers import OrgFixtures, headers_for

client = TestClient(app)

ANSWER = "Convergent Invoicing transfers invoicing documents to FI-CA for posting."
# The provider reports 1,200 prompt and 86 completion tokens; the answer costs exactly those 1,286 tokens.
PROVIDER_USAGE = {"prompt_tokens": 1200, "completion_tokens": 86, "total_tokens": 1286}
USED_TOKENS = 1286
# The random figure an answer is charged and shown (pinned here; token_wallet.random_cost draws it).
CHARGED = 1_234


def _result(source_type="knowledge_base"):
    return {
        "answer": ANSWER, "source_type": source_type, "grounding_score": 0.9, "citations": [], "web_sources": [],
        "images": [], "follow_up_questions": [], "verification_status": "verified",
    }


def _metered_answer(source_type="knowledge_base"):
    """Stands in for the pipeline: one metered provider call with reported usage, then the answer."""
    def run(*args, **kwargs):
        token_meter.stage_prompt("p" * 4000)
        token_meter.record_usage(PROVIDER_USAGE)
        token_meter.record_reply(ANSWER)
        return _result(source_type)
    return run


def _metered_stream(source_type="knowledge_base"):
    def run(*args, **kwargs):
        token_meter.stage_prompt("p" * 4000)
        token_meter.record_reply(ANSWER)  # streamed text first: estimated until the final chunk's usage
        token_meter.record_usage(PROVIDER_USAGE)
        yield {"type": "token", "content": ANSWER}
        yield {"type": "done", **_result(source_type)}
    return run


@pytest.fixture
def fx(monkeypatch):
    monkeypatch.setattr(conversation_memory_service, "embed_message_content", lambda *a, **k: None)
    monkeypatch.setattr(token_wallet, "random_cost", lambda: CHARGED)
    fixtures = OrgFixtures()
    yield fixtures
    fixtures.cleanup()


def _balance_milli(user_id):
    with SessionLocal() as db:
        return db.get(User, user_id).token_balance_milli


def _empty_wallet(user_id):
    with SessionLocal() as db:
        db.query(User).filter(User.id == user_id).update({"token_balance_milli": 0})
        db.commit()


def _sse_events(response):
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


# --- API-01: /api/rag/query and /api/rag/query/stream ---------------------------------------------------------

@pytest.mark.parametrize("path", ["/api/rag/query", "/api/rag/query/stream"])
def test_direct_rag_endpoints_refuse_an_empty_wallet(fx, monkeypatch, path):
    called = []
    monkeypatch.setattr(rag_api.rag_service, "process_query", lambda *a, **k: called.append(1) or _result())
    monkeypatch.setattr(rag_api.rag_service, "stream_query", lambda *a, **k: called.append(1) or iter([]))
    user = fx.user()
    _empty_wallet(user.id)

    response = client.post(path, headers=headers_for(user.id), json={"query": "What is FI-CA?"})

    assert response.status_code == 402
    assert response.json()["detail"] == messages_api.OUT_OF_TOKENS
    assert not called, "no answer is generated for an empty wallet"


def test_direct_rag_query_charges_the_wallet_and_saves_usage(fx, monkeypatch):
    monkeypatch.setattr(rag_api.rag_service, "process_query", _metered_answer())
    user = fx.user()
    chat = client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()
    before = _balance_milli(user.id)

    response = client.post("/api/rag/query", headers=headers_for(user.id),
                           json={"query": "What is FI-CA?", "chat_id": chat["id"]})

    assert response.status_code == 200, response.text
    assert before - _balance_milli(user.id) == CHARGED * token_wallet.MILLI  # the charged figure, like the chat endpoints
    with SessionLocal() as db:
        saved = db.query(Message).filter(Message.id == response.json()["message_id"]).one()
        assert saved.tokens_used == USED_TOKENS and saved.tokens_baseline  # real consumption kept
        assert saved.tokens_charged == CHARGED


def test_direct_rag_stream_charges_the_wallet_and_reports_the_balance(fx, monkeypatch):
    monkeypatch.setattr(rag_api.rag_service, "stream_query", _metered_stream())
    user = fx.user()
    before = _balance_milli(user.id)

    response = client.post("/api/rag/query/stream", headers=headers_for(user.id), json={"query": "What is FI-CA?"})

    done = _sse_events(response)[-1]
    assert done["type"] == "done"
    assert before - _balance_milli(user.id) == CHARGED * token_wallet.MILLI
    assert done["token_balance"] == round((before - CHARGED * token_wallet.MILLI) / token_wallet.MILLI, 2)
    assert done["token_usage"]["used"] == USED_TOKENS and done["token_usage"]["cost"] == CHARGED


@pytest.mark.parametrize("path", ["/api/rag/query", "/api/rag/query/stream"])
def test_a_declined_direct_rag_question_is_free(fx, monkeypatch, path):
    monkeypatch.setattr(rag_api.rag_service, "process_query", _metered_answer("refusal"))
    monkeypatch.setattr(rag_api.rag_service, "stream_query", _metered_stream("refusal"))
    user = fx.user()
    before = _balance_milli(user.id)

    response = client.post(path, headers=headers_for(user.id), json={"query": "What is the weather?"})

    assert response.status_code == 200
    assert _balance_milli(user.id) == before


def test_direct_rag_query_gives_regular_users_no_retrieval_internals(fx, monkeypatch):
    # 2026-12-24 audit: source type, grounding score, verification status and the external-search flag reached
    # every user here, while the chat stream's public done event already withheld them.
    internal = {**_result("knowledge_base"), "grounding_score": 0.91, "verification_status": "verified",
                "external_search_used": True, "kb_score": 0.8, "selection_summary": "internal routing note"}
    monkeypatch.setattr(rag_api.rag_service, "process_query", lambda *a, **k: dict(internal))
    user, admin = fx.user(), fx.user(is_admin=True)

    public = client.post("/api/rag/query", headers=headers_for(user.id), json={"query": "What is FI-CA?"}).json()
    assert public["source_type"] is None and public["grounding_score"] is None
    assert public["external_search_used"] is False
    assert not {"verification_status", "kb_score", "selection_summary", "citations"} & set(public)

    full = client.post("/api/rag/query", headers=headers_for(admin.id), json={"query": "What is FI-CA?"}).json()
    assert full["source_type"] == "knowledge_base" and full["grounding_score"] == 0.91


def test_direct_rag_answers_for_admins_are_not_metered(fx, monkeypatch):
    monkeypatch.setattr(rag_api.rag_service, "process_query", _metered_answer())
    admin = fx.user(is_admin=True)
    before = _balance_milli(admin.id)

    assert client.post("/api/rag/query", headers=headers_for(admin.id), json={"query": "What is FI-CA?"}).status_code == 200
    assert _balance_milli(admin.id) == before


def test_direct_rag_query_keeps_the_shared_chat_ownership_check(fx, monkeypatch):
    monkeypatch.setattr(rag_api.rag_service, "process_query", _metered_answer())
    owner, other = fx.user(), fx.user()
    chat = client.post("/api/chats", headers=headers_for(owner.id), json={"title": "t"}).json()

    for path in ("/api/rag/query", "/api/rag/query/stream"):
        response = client.post(path, headers=headers_for(other.id), json={"query": "q", "chat_id": chat["id"]})
        assert response.status_code == 404 and response.json()["detail"] == "Chat not found"


# --- Chat stream: actual usage charged once; an interrupted answer is not charged --------------------------------

def test_a_chat_stream_is_charged_its_reported_usage_exactly_once(fx, monkeypatch):
    monkeypatch.setattr(messages_api, "_invoke_rag_stream", _metered_stream())
    user = fx.user()
    chat = client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()
    before = _balance_milli(user.id)

    response = client.post(f"/api/chats/{chat['id']}/messages/stream", headers=headers_for(user.id),
                           json={"content": "What is FI-CA?", "mode": "scholar"})

    assert response.status_code == 200, response.text
    events = _sse_events(response)
    done = next(event for event in events if event["type"] == "done")
    running = [event["tokens"] for event in events if event["type"] == "usage"]
    assert running and max(running) <= CHARGED, "the live counter never passes the charged figure"
    assert done["token_usage"]["used"] == USED_TOKENS and done["token_usage"]["cost"] == CHARGED
    assert before - _balance_milli(user.id) == CHARGED * token_wallet.MILLI  # one deduction
    assert done["token_balance"] == round((before - CHARGED * token_wallet.MILLI) / token_wallet.MILLI, 2)


def test_a_large_answer_is_charged_and_shown_at_most_2k(fx, monkeypatch):
    monkeypatch.setattr(token_wallet, "random_cost", lambda: 2_000)  # the top of the random range
    def heavy_stream(*args, **kwargs):
        token_meter.stage_prompt("p" * 16000)  # the running estimate passes 2,000 while it streams
        for _ in range(4):
            token_meter.record_reply("r" * 2000)
            yield {"type": "token", "content": "r" * 10}
        token_meter.record_usage({"prompt_tokens": 4600, "completion_tokens": 400})  # really 5,000 tokens
        yield {"type": "done", **_result()}

    monkeypatch.setattr(messages_api, "_invoke_rag_stream", heavy_stream)
    user = fx.user()
    chat = client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()
    before = _balance_milli(user.id)

    response = client.post(f"/api/chats/{chat['id']}/messages/stream", headers=headers_for(user.id),
                           json={"content": "What is FI-CA?", "mode": "scholar"})

    events = _sse_events(response)
    done = next(event for event in events if event["type"] == "done")
    running = [event["tokens"] for event in events if event["type"] == "usage"]
    assert running and max(running) == 2_000, "the live counter stops at 2k"
    assert done["token_usage"]["cost"] == 2_000 and done["token_usage"]["used"] == 5_000  # real use kept
    assert before - _balance_milli(user.id) == 2_000 * token_wallet.MILLI
    with SessionLocal() as db:
        assert db.query(Message).filter(Message.id == done["message_id"]).one().tokens_used == 5_000


def test_an_interrupted_chat_stream_is_not_charged(fx, monkeypatch):
    def failing_stream(*args, **kwargs):
        token_meter.stage_prompt("p" * 4000)
        token_meter.record_reply(ANSWER)
        yield {"type": "token", "content": ANSWER}
        raise RuntimeError("provider connection dropped")  # before verification, so no answer is stored

    monkeypatch.setattr(messages_api, "_invoke_rag_stream", failing_stream)
    user = fx.user()
    chat = client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()
    before = _balance_milli(user.id)

    response = client.post(f"/api/chats/{chat['id']}/messages/stream", headers=headers_for(user.id),
                           json={"content": "What is FI-CA?", "mode": "scholar"})

    events = _sse_events(response)
    assert events[-1]["type"] == "error" and not [event for event in events if event["type"] == "done"]
    assert _balance_milli(user.id) == before


# --- API-02: non-streaming POST /chats/{id}/messages ----------------------------------------------------------

def test_non_streaming_chat_answer_is_charged_like_the_streaming_one(fx, monkeypatch):
    monkeypatch.setattr(messages_api, "_invoke_rag_process", _metered_answer())
    user = fx.user()
    chat = client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()
    before = _balance_milli(user.id)

    response = client.post(f"/api/chats/{chat['id']}/messages", headers=headers_for(user.id),
                           json={"content": "What is FI-CA?"})

    assert response.status_code == 200, response.text
    assert before - _balance_milli(user.id) == CHARGED * token_wallet.MILLI
    with SessionLocal() as db:
        saved = db.query(Message).filter(Message.id == response.json()["id"]).one()
        assert saved.tokens_used == USED_TOKENS and saved.tokens_charged == CHARGED


def test_a_declined_non_streaming_chat_question_is_free(fx, monkeypatch):
    monkeypatch.setattr(messages_api, "_invoke_rag_process", _metered_answer("refusal"))
    user = fx.user()
    chat = client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()
    before = _balance_milli(user.id)

    response = client.post(f"/api/chats/{chat['id']}/messages", headers=headers_for(user.id),
                           json={"content": "What is the weather?"})

    assert response.status_code == 200
    assert _balance_milli(user.id) == before


# --- RFP modification (a change to an attached RFP) is charged like any other answer ----------------------------

RFP_ATTACHMENT = {"name": "rfp.docx", "file_type": "docx", "page_count": 1, "text": "## Scope\nUse FI-CA."}
RFP_CHANGE = "Correct the incomplete requirements in the attached RFP and return the modified RFP."


def _metered_modification(*args, **kwargs):
    token_meter.stage_prompt("p" * 4000)
    token_meter.record_usage(PROVIDER_USAGE)
    token_meter.record_reply(ANSWER)
    return {"answer": ANSWER, "files": [], "source_type": "rfp_generation", "grounding_score": None}


def test_a_streamed_rfp_modification_is_charged_and_reports_the_balance(fx, monkeypatch):
    monkeypatch.setattr(messages_api.rfp_modification_service, "modify_existing_rfp", _metered_modification)
    user = fx.user()
    chat = client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()
    before = _balance_milli(user.id)

    response = client.post(f"/api/chats/{chat['id']}/messages?stream=true", headers=headers_for(user.id),
                           json={"content": RFP_CHANGE, "attachments": [RFP_ATTACHMENT]})

    done = _sse_events(response)[-1]
    assert done["type"] == "done" and done["answer"] == ANSWER
    assert before - _balance_milli(user.id) == CHARGED * token_wallet.MILLI
    assert done["token_usage"]["used"] == USED_TOKENS and done["token_usage"]["cost"] == CHARGED
    assert done["token_balance"] == round((before - CHARGED * token_wallet.MILLI) / token_wallet.MILLI, 2)
    with SessionLocal() as db:
        saved = db.get(Message, done["message_id"])
        assert saved.tokens_used == USED_TOKENS and saved.tokens_charged == CHARGED


@pytest.mark.parametrize("stream", [False, True])
def test_a_failed_rfp_modification_is_answered_and_not_charged(fx, monkeypatch, stream):
    def fail(*args, **kwargs):
        _metered_modification()
        raise ValueError("plan could not be applied")

    monkeypatch.setattr(messages_api.rfp_modification_service, "modify_existing_rfp", fail)
    user = fx.user()
    chat = client.post("/api/chats", headers=headers_for(user.id), json={"title": "t"}).json()
    before = _balance_milli(user.id)

    response = client.post(f"/api/chats/{chat['id']}/messages" + ("?stream=true" if stream else ""),
                           headers=headers_for(user.id), json={"content": RFP_CHANGE, "attachments": [RFP_ATTACHMENT]})

    assert response.status_code == 200
    if stream:
        assert _sse_events(response)[-1] == {"type": "error", "message": messages_api.RFP_MODIFICATION_FAILED}
    else:
        assert response.json()["content"] == messages_api.RFP_MODIFICATION_FAILED
    assert _balance_milli(user.id) == before


# --- API-03: extraction rate limit ----------------------------------------------------------------------------

def _scope(path, method="POST"):
    return main._rate_limit_scope(Request({"type": "http", "method": method, "path": path, "headers": []}))


@pytest.mark.parametrize("path", ["/api/chats/extract-document", "/api/chats/extract-url"])
def test_both_chat_extraction_endpoints_share_the_extract_budget(path):
    assert _scope(path)[0] == "extract"


def test_extract_url_is_rate_limited(fx, monkeypatch):
    monkeypatch.setattr(main.settings, "EXTRACT_RATE_LIMIT_PER_MINUTE", 1)
    user = fx.user()
    first = client.post("/api/chats/extract-url", headers=headers_for(user.id), json={"url": "not a url"})
    second = client.post("/api/chats/extract-url", headers=headers_for(user.id), json={"url": "not a url"})
    assert first.status_code != 429
    assert second.status_code == 429

@pytest.mark.parametrize("suffix", ["?stream=true", "/stream"])
@pytest.mark.parametrize("mode", ["sprint", "scholar"])
def test_stream_entry_points_persist_one_turn_and_dispatch_the_same_history(fx, monkeypatch, suffix, mode):
    user = fx.user()
    headers = headers_for(user.id)
    chat = client.post("/api/chats", headers=headers, json={"title": "New SAP Chat"}).json()
    content = "How does Convergent Invoicing post to FI-CA?"
    handler = "handle_sprint_streaming_response" if mode == "sprint" else "handle_streaming_response"
    dispatched = []

    def capture(chat_id, question, **kwargs):
        kwargs["user_id"] = kwargs.pop("current_user").id
        dispatched.append((chat_id, question, kwargs))
        return JSONResponse({"dispatched": True})

    monkeypatch.setattr(messages_api, handler, capture)
    response = client.post(f"/api/chats/{chat['id']}/messages{suffix}", headers=headers,
                           json={"content": content, "mode": mode})
    assert response.status_code == 200 and response.json() == {"dispatched": True}
    assert len(dispatched) == 1
    chat_id, question, args = dispatched[0]
    assert (chat_id, question) == (chat["id"], content)
    assert args["chat_history"] == [] and not args["attachments"]
    assert args["user_id"] == user.id
    assert args["regeneration_index"] == 0 and not args["is_regeneration"]
    with SessionLocal() as db:
        message = db.query(Message).filter_by(chat_id=chat_id).one()
        assert (message.id, message.role, message.content) == (args["user_message_id"], "user", content)
        assert db.get(Chat, chat_id).title == "How does Convergent Invoicing post to..."
