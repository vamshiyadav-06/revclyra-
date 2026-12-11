import pytest
from unittest.mock import patch
from importlib import import_module
from types import SimpleNamespace

from backend.app.schemas.intelligent_routing import IntelligentRoutingDecision, QueryIntent
rag_service_module = import_module("backend.app.services.rag_service")
router_module = import_module("backend.app.services.intelligent_query_router")
sap_identifier_validator = import_module("backend.app.services.sap_identifier_validator")
from backend.app.api import messages as messages_api
from backend.app.services.intent_analyzer import IntentAnalysis
from backend.app.services.query_router import QueryRoute
from backend.app.services.intent_analyzer import intent_analyzer
from backend.app.services.web_search_service import WebSearchService
from backend.app.config import settings
from backend.tests.test_chat_modes import FakeSession, _sse_events


@pytest.fixture(autouse=True)
def enable_intelligent_router(monkeypatch):
    monkeypatch.setattr(settings, "INTELLIGENT_ROUTER_ENABLED", True)


@pytest.mark.parametrize(
    "query,primary,web,secondary",
    [
        ("What is SAP BRIM?", QueryIntent.GENERAL_SAP_KNOWLEDGE, False, []),
        ("Which T-Code displays a billing document in SAP BRIM?", QueryIntent.SAP_TCODE_LOOKUP, True, []),
        ("What are the latest SAP S/4HANA SOM changes?", QueryIntent.RECENT_SAP_INFORMATION, True, []),
        ("Which SOM transactions changed in recent SAP releases?", QueryIntent.SAP_TCODE_LOOKUP, True,
         [QueryIntent.RECENT_SAP_INFORMATION]),
        ("Is CRMD_ORDER a T-Code or database table?", QueryIntent.SAP_TCODE_LOOKUP, True,
         [QueryIntent.SAP_TECHNICAL_IDENTIFIER]),
        ("Explain CRMD_ORDER", QueryIntent.SAP_TECHNICAL_IDENTIFIER, True, []),
        ("In the attached SAP BRIM document, where is dunning configured?", QueryIntent.DOCUMENT_SPECIFIC_QUERY, False, []),
        ("Compare the end-to-end SAP BRIM billing architecture", QueryIntent.COMPLEX_SAP_REASONING, False, []),
        ("What is the latest football score?", QueryIntent.GENERAL_SAP_KNOWLEDGE, False, []),
    ],
)
def test_router_returns_valid_typed_multilabel_decisions(query, primary, web, secondary):
    decision = router_module.intelligent_query_router.route(query, query)
    assert isinstance(decision, IntelligentRoutingDecision)
    assert decision.primary_intent == primary
    assert decision.requires_web_search is web
    assert decision.secondary_intents == secondary
    assert 0 <= decision.confidence <= 1


def _analysis(query, *, about_sap=True, needs_clarification=False):
    return IntentAnalysis(
        category="sap_brim", corrected_question=query, standalone_question=query,
        about_sap=about_sap, needs_clarification=needs_clarification,
    )


def test_scholar_tcode_routing_forces_existing_rag_web_path_after_scope(monkeypatch):
    query = "Which T-Code displays a billing document in SAP BRIM?"
    monkeypatch.setattr(intent_analyzer, "analyze", lambda *_a, **_k: _analysis(query))
    _, _, decision = rag_service_module.rag_service._route_with_intent(query, [], False)
    assert decision.route == QueryRoute.COMPLEX_SAP
    assert decision.requires_retrieval is True
    assert decision.intelligent_decision.requires_web_search is True
    assert decision.intelligent_decision.requires_kb_retrieval is True


def test_non_sap_scope_rejection_happens_before_web_routing(monkeypatch):
    query = "Who won yesterday's football match?"
    monkeypatch.setattr(intent_analyzer, "analyze", lambda *_a, **_k: _analysis(query, about_sap=False))
    _, _, decision = rag_service_module.rag_service._route_with_intent(query, [], False)
    assert decision.route == QueryRoute.OUT_OF_DOMAIN
    assert decision.intelligent_decision is None


def test_ambiguous_intent_is_recorded_without_an_additional_model_call():
    query = "What about that transaction?"
    analysis = _analysis(query, needs_clarification=True)
    decision = router_module.intelligent_query_router.route(query, query, analysis)
    assert decision.primary_intent == QueryIntent.AMBIGUOUS_SAP_QUERY
    assert decision.requires_web_search is False


def test_exact_identifier_from_original_survives_rewrite():
    original = "What is CRMD_ORDER?"
    rewritten = "What is the SAP business object used for customer orders?"
    decision = router_module.intelligent_query_router.route(original, rewritten)
    assert QueryIntent.SAP_TECHNICAL_IDENTIFIER in (decision.primary_intent, *decision.secondary_intents)
    assert decision.requires_identifier_verification is True
    assert decision.requires_web_search is True


def test_feature_flag_off_restores_legacy_routing_without_forced_web(monkeypatch):
    monkeypatch.setattr(settings, "INTELLIGENT_ROUTER_ENABLED", False)
    query = "Which T-Code displays a billing document in SAP BRIM?"
    decision = router_module.intelligent_query_router.route(query, query)
    assert decision.requires_web_search is False
    assert "disabled" in decision.reason


def test_sprint_verifies_transaction_codes_even_with_the_router_flag_off(monkeypatch):
    # Live 2026-12-10: with INTELLIGENT_ROUTER_ENABLED=False (the default) Sprint stated an invented
    # transaction (/BIC/CI_INVOICE_CREATE). Sprint has no knowledge base, so ROUTER_WEB_FOR_TCODES alone decides.
    monkeypatch.setattr(settings, "INTELLIGENT_ROUTER_ENABLED", False)
    query = "Which transaction starts an invoicing run in SAP Convergent Invoicing?"
    decision = router_module.intelligent_query_router.route(query, query, mode="sprint")
    assert decision.requires_web_search is True
    assert decision.requires_identifier_verification is True
    assert decision.requires_kb_retrieval is False
    # Scholar keeps the operator's flag: it already verifies identifiers against the knowledge base.
    assert router_module.intelligent_query_router.route(query, query).requires_web_search is False


def test_sprint_tcode_verification_follows_its_own_flag_when_the_router_is_off(monkeypatch):
    monkeypatch.setattr(settings, "INTELLIGENT_ROUTER_ENABLED", False)
    monkeypatch.setattr(settings, "ROUTER_WEB_FOR_TCODES", False)
    query = "Which transaction starts an invoicing run in SAP Convergent Invoicing?"
    assert router_module.intelligent_query_router.route(query, query, mode="sprint").requires_web_search is False


def test_sprint_without_router_flag_withholds_an_unverifiable_tcode_answer(monkeypatch):
    monkeypatch.setattr(settings, "INTELLIGENT_ROUTER_ENABLED", False)
    query = "Which transaction starts an invoicing run in SAP Convergent Invoicing?"
    monkeypatch.setattr(messages_api.intent_analyzer, "analyze", lambda *_a, **_k: _analysis(query))
    monkeypatch.setattr(messages_api.web_search_service, "search_sap_authoritative", lambda *_a, **_k: [])
    monkeypatch.setattr(messages_api.llm_service, "generate_sprint_reply", lambda *_a, **_k: pytest.fail("must not answer without web evidence"))
    result = messages_api._sprint_result(query, [], [])
    assert result["source_type"] == "insufficient_evidence"


def test_sprint_ordinary_question_stays_direct_with_the_router_flag_off(monkeypatch):
    monkeypatch.setattr(settings, "INTELLIGENT_ROUTER_ENABLED", False)
    query = "How does convergent invoicing differ from SD billing?"
    assert router_module.intelligent_query_router.route(query, query, mode="sprint").requires_web_search is False


def test_sprint_forced_web_failure_fails_closed_without_llm_or_kb(monkeypatch):
    query = "Which T-Code displays a billing document in SAP BRIM?"
    monkeypatch.setattr(messages_api.intent_analyzer, "analyze", lambda *_a, **_k: _analysis(query))
    monkeypatch.setattr(messages_api.web_search_service, "search_sap_authoritative", lambda *_a, **_k: [])
    monkeypatch.setattr(messages_api.llm_service, "generate_sprint_reply", lambda *_a, **_k: pytest.fail("must not answer without web evidence"))
    result = messages_api._sprint_result(query, [], [])
    assert result["source_type"] == "insufficient_evidence"
    assert "couldn't verify" in result["answer"]
    assert result["external_search_used"] is True


def test_sprint_stream_buffers_and_verifies_web_grounded_tcode_answer(monkeypatch):
    query = "Which T-Code displays a billing document in SAP BRIM?"
    # The web search below is stubbed; CI sets WEB_FALLBACK_ENABLED=False, which would skip it entirely.
    monkeypatch.setattr(settings, "WEB_FALLBACK_ENABLED", True)
    monkeypatch.setattr(messages_api.intent_analyzer, "analyze", lambda *_a, **_k: _analysis(query))
    monkeypatch.setattr(messages_api.web_search_service, "search_sap_authoritative", lambda *_a, **_k: [{
        "source_id": "web_1_help.sap.com", "title": "SAP Help", "url": "https://help.sap.com/example",
        "domain": "help.sap.com", "snippet": "SAP Help documents transaction codes.",
        "chunk_text": "SAP Help documents transaction codes, but does not list XYZ_NONEXISTENT_TCODE.",
        "published_date": "2026-01-01", "release": "SAP S/4HANA 2023", "source_type": "web",
    }])
    monkeypatch.setattr(messages_api.llm_service, "stream_sprint_reply",
                        lambda *_a, **_k: iter(["XYZ_NONEXISTENT_TCODE displays billing documents."]))
    monkeypatch.setattr(messages_api.conversation_memory_service, "update_rolling_summary", lambda *_a, **_k: None)
    session = FakeSession()
    monkeypatch.setattr(messages_api, "SessionLocal", lambda: session)
    monkeypatch.setattr(messages_api, "issue_stream_token", lambda *_args: "signed-stream")

    response = messages_api.handle_sprint_streaming_response(
        "chat-id", query, chat_history=[], current_user=SimpleNamespace(id="user-id", is_admin=True),
        attachments=[], user_message_id="m1",
    )
    events = _sse_events(response)
    done = next(event for event in events if event["type"] == "done")
    visible_tokens = "".join(event.get("content", "") for event in events if event["type"] == "token")
    assert "XYZ_NONEXISTENT_TCODE" not in visible_tokens
    assert done["external_search_used"] is True and done["is_in_rag_pipeline"] is False
    assert done["source_type"] == "sprint_insufficient"
    assert done["verification_status"] == "insufficient"
    assert session.added[0].web_sources[0].url == done["web_sources"][0]["url"]


@pytest.mark.parametrize("stream", [True, False])
def test_sprint_keeps_supported_troubleshooting_claims_and_omits_unsupported_codes(monkeypatch, stream):
    question = "Which troubleshooting steps and transaction codes apply to missing billable items in SAP Convergent Invoicing?"
    fact = "Convergent Invoicing receives billable items from SAP Convergent Charging."
    draft = f"### Unsupported heading XYZ_NONEXISTENT_TCODE\n\n{fact} [E1]\n\nXYZ_NONEXISTENT_TCODE displays billing documents."
    monkeypatch.setattr(settings, "WEB_FALLBACK_ENABLED", True)
    monkeypatch.setattr(messages_api.intent_analyzer, "analyze", lambda *_a, **_k: _analysis(question))
    monkeypatch.setattr(messages_api.web_search_service, "search_sap_authoritative", lambda *_a, **_k: [{
        "source_id": "test", "title": "SAP Help", "url": "https://help.sap.com/example",
        "domain": "help.sap.com", "chunk_text": fact, "source_type": "web",
    }])
    monkeypatch.setattr(messages_api.llm_service, "generate_sprint_reply", lambda *_a, **_k: draft)
    monkeypatch.setattr(messages_api.llm_service, "stream_sprint_reply", lambda *_a, **_k: iter([draft]))
    monkeypatch.setattr(messages_api.conversation_memory_service, "update_rolling_summary", lambda *_a, **_k: None)
    session = FakeSession()
    monkeypatch.setattr(messages_api, "SessionLocal", lambda: session)
    monkeypatch.setattr(messages_api, "issue_stream_token", lambda *_args: "signed-stream")

    if stream:
        response = messages_api.handle_sprint_streaming_response(
            "chat-id", question, chat_history=[], current_user=SimpleNamespace(id="user-id", is_admin=True),
            attachments=[], user_message_id="m1",
        )
        events = _sse_events(response)
        result = next(event for event in events if event["type"] == "done")
        assert "".join(event.get("content", "") for event in events if event["type"] == "token") == result["answer"]
        assert session.added[0].web_sources[0].url == result["web_sources"][0]["url"]
    else:
        result = messages_api._sprint_result(question, [], [])
    assert result["source_type"] == "sprint_partial"
    assert result["verification_status"] == "partial"
    assert fact in result["answer"]
    assert "could not be verified" in result["answer"]
    assert "XYZ_NONEXISTENT_TCODE" not in result["answer"]
    assert "[E1]" not in result["answer"]


def test_sprint_preserves_provider_unavailable_status_when_web_evidence_exists():
    answer, status, _score = messages_api._verify_sprint_web_answer(
        "Which transaction codes are supported?", messages_api.UNAVAILABLE_RESPONSE, [{"evidence_id": "E1"}],
    )
    assert answer == messages_api.UNAVAILABLE_RESPONSE and status == "unavailable"


def test_identifier_types_include_bapi_function_module_fiori_business_and_config_objects():
    rows = {row.value: row.id_type for row in sap_identifier_validator.extract_identifiers(
        "BAPI BAPI_BUPA_CENTRAL_CHANGE; function module BUPA_CENTRAL_CHANGE; "
        "Fiori app F1234; business object BUS2032; configuration object V_T681F"
    )}
    assert rows["BAPI_BUPA_CENTRAL_CHANGE"] == "bapi"
    assert rows["BUPA_CENTRAL_CHANGE"] == "function_module"
    assert rows["F1234"] == "fiori_app"
    assert rows["BUS2032"] == "business_object"
    assert rows["V_T681F"] == "configuration_object"


def test_identifier_object_type_must_be_established_by_the_same_evidence():
    supported = sap_identifier_validator.sap_identifier_validator.validate_sentence(
        "CRMD_ORDER is a database table.",
        [{"evidence_id": "E1", "chunk_text": "Database table CRMD_ORDER contains order data."}],
    )
    type_check = next(check for check in supported if check.claim_type == "object_type")
    assert type_check.status == "verified"

    contradicted_context = sap_identifier_validator.sap_identifier_validator.validate_sentence(
        "CRMD_ORDER is a database table.",
        [{"evidence_id": "E1", "chunk_text": "Transaction code CRMD_ORDER is used in SAP."}],
    )
    type_check = next(check for check in contradicted_context if check.claim_type == "object_type")
    assert type_check.status == "object_type_unverified" and type_check.critical is True


def test_external_sap_search_redacts_credentials_and_contact_data(tavily_client):
    service = WebSearchService()
    tavily_client.search.return_value = {"results": []}
    query = "SAP BRIM help user alice@example.com API_KEY=super_secret_value 123-456-7890"
    with patch.object(settings, "WEB_FALLBACK_ENABLED", True):
        service.search_sap_authoritative(query)
    sent = tavily_client.search.call_args_list[0].kwargs["query"]
    assert "alice@example.com" not in sent
    assert "super_secret_value" not in sent
    assert "123-456-7890" not in sent
