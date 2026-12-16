"""General and simple questions cost no tokens (owner decision 2026-12-16).

The pipelines mark the request's token meter once the question's route is known, before anything is sent, so the
charge, the badge and the live counter all stay at 0. The real consumption is still recorded. Offline."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.app.api import messages as messages_api
from backend.app.services import token_meter, token_wallet
from backend.app.services.conversation_memory_service import conversation_memory_service
from backend.app.services.llm_service import llm_service
from backend.app.services.query_router import QueryRoute, QueryRoutingDecision, is_free_decision, query_router
from backend.app.services.rag_service import rag_service
from backend.tests.offline_rag import DEFAULT_ANSWER, offline_rag
from backend.tests.test_chat_modes import FakeSession, _sse_events

CHARGED = 1_234
SIMPLE = "What is Convergent Invoicing?"
COMPLEX = "How do I troubleshoot failed invoicing documents in Convergent Invoicing?"
USER = SimpleNamespace(id="u1", is_admin=False, preferred_language=None)


@pytest.fixture(autouse=True)
def _pinned_charge(monkeypatch):
    monkeypatch.setattr(token_wallet, "random_cost", lambda: CHARGED)


def _spend(text="r" * 400):
    token_meter.stage_prompt("p" * 2000, "s" * 400)
    token_meter.record_reply(text)
    return text


# --- Which questions are free ---------------------------------------------------------------------------------

@pytest.mark.parametrize("question", [
    "hi", "thanks", "I am sad today", "What is SAP BRIM?", "What does FI-CA stand for?", SIMPLE, "who are you?",
    "what is the capital of France?", "I'm worried, what is SAP BRIM?",
])
def test_general_and_simple_questions_are_free(question):
    assert is_free_decision(query_router.route(question))


@pytest.mark.parametrize("question", [
    COMPLEX, "Compare Convergent Charging and Convergent Invoicing",
    "Which transaction code runs the RAI billing?", "I'm worried, why is my FI-CA posting run failing?",
])
def test_other_sap_questions_are_charged(question):
    assert not is_free_decision(query_router.route(question))


def test_a_question_asking_for_a_file_is_not_a_simple_question():
    decision = QueryRoutingDecision(route=QueryRoute.GENERAL, reason="", cleaned_query="q", requires_retrieval=False,
                                    output_formats=["pdf"])
    assert not is_free_decision(decision)


# --- Scholar --------------------------------------------------------------------------------------------------

def _scholar_stream(question, attachments=None):
    async def collect(response):
        return [chunk async for chunk in response.body_iterator]

    def generate(query, evidence, source_type="knowledge_base", **kwargs):
        return _spend(DEFAULT_ANSWER)

    def small_talk(*args, **kwargs):
        yield _spend("Hello there.")

    with offline_rag(), \
            patch("backend.app.services.rag_service.llm_service.generate_answer", side_effect=generate), \
            patch("backend.app.services.rag_service.llm_service.stream_emotional_casual_reply", side_effect=small_talk), \
            patch.object(messages_api, "SessionLocal", return_value=MagicMock()), \
            patch.object(conversation_memory_service, "embed_message_content", return_value=None), \
            patch.object(conversation_memory_service, "update_rolling_summary", return_value=None):
        response = messages_api.handle_streaming_response(
            "chat-1", question, chat_history=[], current_user=USER, user_message_id="m1", conversation_chars=0,
            attachments=attachments)
        body = "".join(c if isinstance(c, str) else c.decode() for c in asyncio.run(collect(response)))
    events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]
    assert events[-1]["type"] == "done", events
    return events


def _live(events):
    return [event["tokens"] for event in events if event["type"] == "usage"]


@pytest.mark.parametrize("question", [SIMPLE, "hello"])
def test_scholar_stream_of_a_free_question_costs_nothing_and_the_counter_never_moves(question):
    events = _scholar_stream(question)
    usage = events[-1]["token_usage"]
    assert usage["cost"] == 0 and not _live(events)
    assert usage["used"] > 0, "the real consumption is still recorded"
    assert "saved" in usage, "the savings pop-up still has its figures"


def test_scholar_stream_of_a_complex_question_is_charged():
    events = _scholar_stream(COMPLEX)
    assert events[-1]["token_usage"]["cost"] == CHARGED and _live(events)


def test_a_simple_question_about_an_attached_document_is_charged():
    events = _scholar_stream(SIMPLE, attachments=[{"name": "a.pdf", "content": DEFAULT_ANSWER, "page_count": 1}])
    assert events[-1]["token_usage"]["cost"] == CHARGED


SAP_CHAT = [{"role": "user", "content": COMPLEX}, {"role": "assistant", "content": DEFAULT_ANSWER, "source_type": "knowledge_base"}]


@pytest.mark.parametrize("run", ["scholar", "sprint"])
def test_a_follow_up_in_an_sap_conversation_is_charged_like_an_sap_question(monkeypatch, run):
    """Without the intent model "explain me briefly" names no SAP topic, yet it continues the SAP answer."""
    question, meter = "explain me briefly", token_meter.TokenMeter()
    assert query_router.route(question).route == QueryRoute.OUT_OF_DOMAIN
    monkeypatch.setattr(llm_service, "generate_sprint_reply", lambda *a, **k: _spend("SAP answer."))
    if run == "sprint":
        result = token_meter.metered_call(meter, messages_api._sprint_result, question, SAP_CHAT, [])
    else:
        with offline_rag(), patch("backend.app.services.rag_service.llm_service.generate_answer",
                                  side_effect=lambda *a, **k: _spend(DEFAULT_ANSWER)):
            result = token_meter.metered_call(meter, rag_service.process_query, MagicMock(), question, chat_history=SAP_CHAT)
    assert result["source_type"] not in ("refusal", "conversational"), result["answer"]
    assert messages_api._answer_token_usage(meter, result["source_type"], question, result["answer"], 0)["cost"] == CHARGED


@pytest.mark.parametrize("question,free", [(SIMPLE, True), (COMPLEX, False)])
def test_scholar_json_answers_follow_the_same_rule(question, free):
    meter = token_meter.TokenMeter()
    with offline_rag(), patch("backend.app.services.rag_service.llm_service.generate_answer",
                              side_effect=lambda *a, **k: _spend(DEFAULT_ANSWER)):
        result = token_meter.metered_call(meter, rag_service.process_query, MagicMock(), question, chat_history=[])
    usage = messages_api._answer_token_usage(meter, result["source_type"], question, result["answer"], 0)
    assert usage["cost"] == (0 if free else CHARGED) and usage["used"] > 0


# --- Sprint --------------------------------------------------------------------------------------------------

def _sprint_stream(monkeypatch, question, attachments=None):
    def reply(*args, **kwargs):
        yield _spend("SAP answer.")

    session = FakeSession()
    monkeypatch.setattr(messages_api, "SessionLocal", lambda: session)
    monkeypatch.setattr(messages_api, "issue_stream_token", lambda *_args: "signed-stream")
    for name in ("stream_sprint_reply", "stream_emotional_casual_reply", "stream_general_reply"):
        monkeypatch.setattr(llm_service, name, reply)
    monkeypatch.setattr(conversation_memory_service, "update_rolling_summary", lambda *_a, **_k: None)
    return _sse_events(messages_api.handle_sprint_streaming_response(
        "chat-id", question, chat_history=[], current_user=USER, attachments=attachments or [],
        user_message_id="m1", memory=None, conversation_chars=0))


@pytest.mark.parametrize("question", [SIMPLE, "hello"])
def test_sprint_stream_of_a_free_question_costs_nothing(monkeypatch, question):
    events = _sprint_stream(monkeypatch, question)
    assert events[-1]["token_usage"]["cost"] == 0 and not _live(events)
    assert events[-1]["token_usage"]["used"] > 0


def test_sprint_stream_of_a_complex_question_is_charged(monkeypatch):
    events = _sprint_stream(monkeypatch, COMPLEX)
    assert events[-1]["token_usage"]["cost"] == CHARGED and _live(events)


def test_sprint_stream_about_an_attached_document_is_charged(monkeypatch):
    events = _sprint_stream(monkeypatch, SIMPLE, attachments=[{"name": "a.pdf", "content": "text", "page_count": 1}])
    assert events[-1]["token_usage"]["cost"] == CHARGED


@pytest.mark.parametrize("question,free", [(SIMPLE, True), (COMPLEX, False)])
def test_sprint_json_answers_follow_the_same_rule(monkeypatch, question, free):
    monkeypatch.setattr(llm_service, "generate_sprint_reply", lambda *a, **k: _spend("SAP answer."))
    meter = token_meter.TokenMeter()
    result = token_meter.metered_call(meter, messages_api._sprint_result, question, [], [])
    usage = messages_api._answer_token_usage(meter, result["source_type"], question, result["answer"], 0)
    assert usage["cost"] == (0 if free else CHARGED) and usage["used"] > 0


# --- Answers that are general by their source type -------------------------------------------------------------

@pytest.mark.parametrize("source_type", ["conversational", "product_profile", "product_grounded"])
def test_small_talk_and_product_answers_are_free_even_when_a_model_wrote_them(source_type):
    meter = token_meter.TokenMeter(reported_tokens=900)
    assert messages_api._answer_token_usage(meter, source_type, "q", "a", 0, cost=CHARGED)["cost"] == 0
