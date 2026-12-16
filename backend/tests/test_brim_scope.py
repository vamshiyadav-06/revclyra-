"""SAP BRIM-only scope: BRIM questions, BRIM follow-ups and SAP areas that connect to BRIM (MM, SD, FI, ABAP, answered
from the BRIM angle) are answered; SAP areas with no BRIM link (HR payroll, PP, QM, PM, EWM) and unrelated questions
are declined for free; the scope reaches the rule-based fallback, the web query and the LLM prompts; an
answer with no supporting source is labelled. Offline: every model, retrieval and web call is faked."""

from unittest.mock import MagicMock, patch

import pytest

from backend.app.api import messages as messages_api
from backend.app.config import settings
from backend.app.services import brim_scope
from backend.app.services import intent_analyzer as ia
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.llm_service import REFERENCE_SYSTEM_PROMPT, SPRINT_SYSTEM_PROMPT, SYSTEM_PROMPT, llm_service
from backend.app.services.query_router import QueryRoute
from backend.app.services.rag_service import rag_service
from backend.app.services.rag_stages.thin_evidence import FREE_SOURCE_TYPES
from backend.app.services.sap_classifier import NON_SAP_REFUSAL_RESPONSE, sap_classifier
from backend.app.services.search.unified_service import UnifiedSearchService
from backend.tests.offline_rag import DEFAULT_ANSWER, KB_ROWS, RAG_QUESTION, offline_rag
from backend.tests.test_intent_analysis import SAP_HISTORY, _fake_model, _forbid, _process, _reply, _route

LLM_ANSWER = "Convergent Invoicing bills usage that Convergent Charging has rated, per contract account."
WEB_PASSAGE = {
    "source_type": "web", "url": "https://help.sap.com/docs/sap-brim/ci", "title": "SAP Help: Convergent Invoicing",
    "domain": "help.sap.com", "snippet": "Convergent Invoicing bills the consumption items of a contract account.",
    "chunk_text": "Convergent Invoicing bills the consumption items of a contract account.", "score": 0.8,
    "rerank_score": 0.8,
}


# ---- the scope is on by default ---------------------------------------------------------------------------------

def test_the_scope_is_brim_only_by_default():
    assert settings.SAP_ONLY_SCOPE is True and settings.BRIM_ONLY_SCOPE is True
    assert brim_scope.brim_scope_active() is True


def test_the_scope_switches_off_with_either_flag():
    with patch.object(settings, "BRIM_ONLY_SCOPE", False):
        assert brim_scope.brim_scope_active() is False
    with patch.object(settings, "SAP_ONLY_SCOPE", False):
        assert brim_scope.brim_scope_active() is False


def test_short_module_names_do_not_match_inside_hyphenated_terms():
    assert brim_scope.contains_term("post it to FI-CA", "fi") is False  # FI-CA is BRIM, not the FI module
    assert brim_scope.contains_term("our CI/CD pipeline", "ci") is False
    assert brim_scope.contains_term("the FI module", "fi") is True
    assert brim_scope.contains_term("post it to FI-CA", "fi-ca") is True
    assert brim_scope.contains_term("a capital city", "cap") is False


# ---- rule-based fallback (no model): BRIM and connected SAP areas in scope, SAP areas with no BRIM link not -----

@pytest.mark.parametrize("question", [
    "How does Convergent Invoicing post invoicing documents to FI-CA?",
    "What are provider contracts in Subscription Order Management?",
    "Explain usage-based billing in SAP BRIM",
    "How is rating done in Convergent Charging?",
    "What is SAP?",
    "what is dunning?",  # BRIM subject matter without the word SAP
    "how does usage-based billing work",
    "How are payments allocated to a contract account?",
])
def test_brim_questions_are_in_scope_without_a_model(question):
    assert sap_classifier.classify(question)[0] is True


@pytest.mark.parametrize("question", [
    "How does an MM goods receipt trigger billing in SAP BRIM?",
    "How does an SD sales order integrate with Subscription Order Management?",
    "Which ABAP BAdI changes the billable item in Convergent Invoicing?",
    "How is a purchase order from MM linked to a provider contract?",
])
def test_integration_questions_stay_in_scope(question):
    assert sap_classifier.classify(question)[0] is True


@pytest.mark.parametrize("question", [
    "How do I create a purchase order with ME21N?",
    "Explain ABAP internal tables",
    "How to configure MM movement types?",
    "What is the SD pricing procedure for sales orders?",
    "How do I post a document with FB01 in the general ledger?",
])
def test_connected_sap_areas_are_answered_from_the_brim_angle_without_a_model(question):
    assert sap_classifier.classify(question)[0] is True


@pytest.mark.parametrize("question", [
    # "What is stored in VBRK?" was declined by the fallback before VBRK/VBRP were registered (2026-12-10): an
    # all-letter table name counts only when it is in the SAP entity registry.
    "What is stored in VBRK?",
    "What does table VBRP contain?",
    "Can SAP CI create SD billing documents (VBRK/VBRP)?",
    "How does VBRP connect to convergent invoicing?",
])
def test_sd_billing_tables_are_answered_from_the_brim_angle_without_a_model(question):
    assert sap_classifier.classify(question)[0] is True


@pytest.mark.parametrize("question", [
    "How do I run payroll in SAP HCM?",
    "How do I create a production order in SAP PP?",
    "How is an inspection lot created in SAP QM?",
    "How do I create a maintenance order in SAP PM?",
    "How do I confirm a warehouse task in SAP EWM?",
])
def test_sap_areas_with_no_brim_link_are_declined_without_a_model(question):
    allowed, message = sap_classifier.classify(question)
    assert allowed is False and message == NON_SAP_REFUSAL_RESPONSE


def test_an_unlinked_area_named_next_to_a_brim_or_connected_term_stays_in_scope():
    assert sap_classifier.classify("How do PP production costs reach FI-CA invoicing?")[0] is True
    assert sap_classifier.classify("How does SAP HR payroll post to FI?")[0] is True


@pytest.mark.parametrize("question", [
    "Who won the cricket match yesterday?", "Write a python function to sort a list", "How do I bake a cake?",
])
def test_non_sap_questions_are_declined_without_a_model(question):
    assert sap_classifier.classify(question)[0] is False


def test_unrelated_questions_are_still_declined_without_a_model():
    assert sap_classifier.classify("Who won the cricket match yesterday?")[0] is False


def test_the_sap_wide_scope_is_restored_by_the_flag():
    assert sap_classifier.classify("How do I run payroll in SAP HCM?")[0] is False
    with patch.object(settings, "BRIM_ONLY_SCOPE", False):
        assert sap_classifier.classify("How do I run payroll in SAP HCM?")[0] is True


def test_the_decline_message_names_the_brim_scope_and_integration():
    assert "SAP BRIM" in NON_SAP_REFUSAL_RESPONSE
    assert "integrat" in NON_SAP_REFUSAL_RESPONSE.lower()
    assert "[E" not in NON_SAP_REFUSAL_RESPONSE and "http" not in NON_SAP_REFUSAL_RESPONSE


def test_a_declined_question_is_free():
    assert "refusal" in FREE_SOURCE_TYPES


# ---- intent analysis: scope field --------------------------------------------------------------------------------

def _parse(**fields):
    return ia.parse_analysis(_reply(**fields), "question")


def test_other_sap_area_is_out_of_scope_even_when_the_model_says_sap():
    a = _parse(category="sap_brim", about_sap=True, scope="other_sap")
    assert a.scope == "other_sap" and a.about_sap is False


@pytest.mark.parametrize("scope", ["brim", "brim_integration"])
def test_brim_and_integration_scopes_are_about_the_assistants_subject(scope):
    assert _parse(category="sap_brim", about_sap=True, scope=scope).about_sap is True


def test_unrelated_scope_is_out_of_scope():
    assert _parse(category="general", about_sap=False, scope="unrelated").about_sap is False


def test_a_reply_without_a_scope_keeps_the_models_about_sap_judgement():
    a = _parse(category="sap_brim", about_sap=True)
    assert a.scope == "" and a.about_sap is True


def test_an_unknown_scope_value_is_ignored():
    a = _parse(category="sap_brim", about_sap=True, scope="banana")
    assert a.scope == "" and a.about_sap is True


@pytest.mark.parametrize("category", ["general", "sap_brim", "follow_up"])
def test_a_connected_sap_area_is_in_scope_even_when_the_model_files_it_under_general(category):
    a = _parse(category=category, about_sap=False, scope="brim_integration")
    assert a.about_sap is True


def test_small_talk_wins_over_a_brim_scope():
    assert _parse(category="general", about_sap=False, scope="brim", small_talk=True).about_sap is False


def test_the_analyzer_prompt_checks_every_way_a_question_can_be_brim():
    prompt = ia._SYSTEM
    for needle in ("check every way", "BRIM angle", "Continuation", "Connected SAP area",
                   "choose the SAP BRIM reading", "purchase order in MM", "payroll", "production orders in PP",
                   "The BRIM profession", "what is SAP", "Never use it for a general question about SAP itself"):
        assert needle in prompt, needle


def test_the_sap_wide_scope_ignores_the_other_sap_verdict():
    with patch.object(settings, "BRIM_ONLY_SCOPE", False):
        assert _parse(category="sap_brim", about_sap=True, scope="other_sap").about_sap is True


def test_the_analyzer_prompt_defines_the_brim_scope_integration_and_ambiguity():
    prompt = ia._SYSTEM
    for needle in ("Convergent Invoicing", "Convergent Charging", "Subscription Order Management", "FI-CA",
                   "usage-based", "integration", "other_sap", "unrelated", "ambiguous", "clarification_question"):
        assert needle in prompt, needle
    assert "MM" in prompt and "ABAP" in prompt


# ---- Scholar routing ----------------------------------------------------------------------------------------------

def test_scholar_answers_a_brim_question(monkeypatch):
    _fake_model(monkeypatch, category="sap_brim", about_sap=True, scope="brim",
                corrected_question="How does Convergent Invoicing work?")
    query, _, decision = _route("how dose convergnt invoising work")
    assert decision.route != QueryRoute.OUT_OF_DOMAIN
    assert query == "How does Convergent Invoicing work?"  # the corrected spelling is what is processed


def test_scholar_answers_a_brim_integration_question(monkeypatch):
    _fake_model(monkeypatch, category="sap_brim", about_sap=True, scope="brim_integration",
                corrected_question="How does MM goods receipt trigger billing in SAP BRIM?")
    assert _route("how does mm goods receipt trigger brim billing")[2].route != QueryRoute.OUT_OF_DOMAIN


def test_scholar_declines_a_standalone_other_sap_question_without_retrieval(monkeypatch):
    _fake_model(monkeypatch, category="sap_brim", about_sap=True, scope="other_sap",
                corrected_question="How do I run payroll in SAP HCM?")
    monkeypatch.setattr(rag_service, "_retrieve_aspect_evidence", _forbid)
    monkeypatch.setattr(llm_service, "generate_general_reply", _forbid)
    assert _route("how do i run payroll in hcm")[2].route == QueryRoute.OUT_OF_DOMAIN
    result = _process("how do i run payroll in hcm")
    assert result["answer"] == NON_SAP_REFUSAL_RESPONSE and result["source_type"] == "refusal"
    assert result["citations"] == [] and result["is_in_rag_pipeline"] is False


def test_scholar_answers_a_connected_sap_area_the_model_filed_under_general(monkeypatch):
    _fake_model(monkeypatch, category="general", about_sap=False, scope="brim_integration",
                corrected_question="How do I create a purchase order in MM?")
    assert _route("how do i create a purchase order in mm")[2].route != QueryRoute.OUT_OF_DOMAIN


def test_scholar_declines_an_unrelated_question(monkeypatch):
    _fake_model(monkeypatch, category="general", about_sap=False, scope="unrelated")
    assert _route("capital of france")[2].route == QueryRoute.OUT_OF_DOMAIN


def test_scholar_follow_up_inherits_the_brim_topic_from_the_conversation(monkeypatch):
    seen = _fake_model(monkeypatch, category="follow_up", about_sap=True, scope="brim",
                       corrected_question="Explain it in more detail.",
                       standalone_question="Explain dunning in FI-CA in more detail.")
    query, analysis, decision = _route("explan it more", history=SAP_HISTORY)
    assert decision.route != QueryRoute.OUT_OF_DOMAIN and analysis.is_follow_up
    assert decision.cleaned_query == "Explain dunning in FI-CA in more detail."
    assert "FI-CA" in seen["prompt"]  # the conversation reaches the model


def test_scholar_follow_up_that_starts_another_sap_subject_is_declined(monkeypatch):
    _fake_model(monkeypatch, category="follow_up", about_sap=True, scope="other_sap",
                corrected_question="And how do I run payroll in HCM?")
    assert _route("and how do i run payroll in hcm", history=SAP_HISTORY)[2].route == QueryRoute.OUT_OF_DOMAIN


def test_scholar_follow_up_that_reaches_a_connected_sap_area_is_answered(monkeypatch):
    _fake_model(monkeypatch, category="follow_up", about_sap=True, scope="brim_integration",
                corrected_question="How is that posted to the general ledger?",
                standalone_question="How is FI-CA dunning posted to the general ledger?")
    assert _route("how is that posted to the GL", history=SAP_HISTORY)[2].route != QueryRoute.OUT_OF_DOMAIN


def test_scholar_asks_when_the_scope_is_ambiguous(monkeypatch):
    _fake_model(monkeypatch, category="sap_brim", about_sap=True, scope="brim", needs_clarification=True,
                clarification_question="Do you mean billing documents in SAP BRIM, or in SD billing?")
    decision = _route("how do I post a billing document")[2]
    assert decision.route == QueryRoute.CLARIFICATION


def test_scholar_still_answers_small_talk(monkeypatch):
    _fake_model(monkeypatch, category="general", small_talk=True, about_sap=False, scope="unrelated")
    assert _route("how was your day")[2].route == QueryRoute.EMOTIONAL_CASUAL


# ---- Sprint -------------------------------------------------------------------------------------------------------

def test_sprint_declines_a_standalone_other_sap_question_for_free(monkeypatch):
    _fake_model(monkeypatch, category="sap_brim", about_sap=True, scope="other_sap")
    monkeypatch.setattr(llm_service, "generate_sprint_reply", _forbid)
    result = messages_api._sprint_result("how do I run payroll in HCM", [], [])
    assert result["answer"] == NON_SAP_REFUSAL_RESPONSE and result["source_type"] == "refusal"


def test_sprint_answers_a_brim_integration_question(monkeypatch):
    _fake_model(monkeypatch, category="sap_brim", about_sap=True, scope="brim_integration")
    assert messages_api._sprint_route("q", [], [], {}, analysis=ia.parse_analysis(
        _reply(category="sap_brim", about_sap=True, scope="brim_integration"), "q")) == "sprint"


def test_sprint_without_a_model_declines_an_sap_area_with_no_brim_link():
    assert messages_api._sprint_route("How do I run payroll in SAP HCM?", [], [], {}) == "refusal"


def test_sprint_without_a_model_answers_a_connected_sap_area():
    assert messages_api._sprint_route("How do I create a purchase order with ME21N?", [], [], {}) == "sprint"


# ---- the scope reaches the web search and the LLM prompts ---------------------------------------------------------

def test_web_query_is_anchored_to_brim():
    assert brim_scope.anchor_web_query("How are the documents posted") == "SAP BRIM How are the documents posted"
    assert brim_scope.anchor_web_query("SAP posting areas") == "SAP BRIM posting areas"
    assert brim_scope.anchor_web_query("dunning in FI-CA") == "SAP dunning in FI-CA"
    assert brim_scope.anchor_web_query("SAP BRIM provider contracts") == "SAP BRIM provider contracts"


def test_the_web_search_uses_the_anchored_query_and_the_old_one_when_the_scope_is_off():
    assert UnifiedSearchService.build_search_query("How are the documents posted").startswith("SAP BRIM ")
    with patch.object(settings, "BRIM_ONLY_SCOPE", False):
        built = UnifiedSearchService.build_search_query("How are the documents posted")
    assert built.startswith("SAP How are") and "BRIM" not in built


@pytest.mark.parametrize("prompt", [REFERENCE_SYSTEM_PROMPT, SYSTEM_PROMPT, SPRINT_SYSTEM_PROMPT])
def test_every_answer_prompt_keeps_the_model_inside_sap_brim(prompt):
    assert "SCOPE" in prompt and "SAP BRIM" in prompt
    assert "integration" in prompt.lower() and "outside the SAP BRIM scope" in prompt
    assert "from the BRIM angle" in prompt and "no connection to any BRIM process" in prompt


# ---- RAG -> web -> LLM, and the label for an answer no source supports ---------------------------------------------

def _run(rows, web=None, answer=LLM_ANSWER, stream=False, notice=True):
    """One Scholar question with the given KB rows and web results. An empty KB scores 0.0 (below the 0.70 web
    threshold); a KB with rows keeps the harness's strong score."""
    weak = {"confidence": 0.2, "should_trigger_tavily": True, "signals": {}, "reason": ""}
    strong = {"confidence": 0.95, "should_trigger_tavily": False, "signals": {}, "reason": ""}
    with offline_rag(answer=answer, rows=rows) as calls:
        with patch.object(settings, "UNSUPPORTED_ANSWER_NOTICE_ENABLED", notice), \
                patch.object(settings, "AUTO_MULTI_SOURCE_FALLBACK", True), \
                patch.object(settings, "WEB_FALLBACK_ENABLED", True), \
                patch("backend.app.services.rag_service.reranking_service.rerank_kb",
                      side_effect=lambda q, c, top_n=4: ([dict(x) for x in c][:top_n or 4], 0.86 if c else 0.0, True)), \
                patch.object(evidence_selection_service, "compute_internal_confidence",
                             side_effect=lambda q, p: dict(strong if p else weak)), \
                patch("backend.app.services.rag_service.web_search_service.search_sap_authoritative",
                      return_value=list(web or [])) as web_search:
            if stream:
                events = list(rag_service.stream_query(
                    MagicMock(), RAG_QUESTION, chat_history=[], user=None, attachments=None
                ))
                result = events[-1]
                assert result["type"] == "done"
            else:
                result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    return result, calls, web_search


def test_a_knowledge_base_answer_is_not_labelled_unsupported():
    result, _, _ = _run(KB_ROWS, answer=DEFAULT_ANSWER)
    assert result["source_type"] != "llm_knowledge"
    assert "no supporting source" not in result["answer"].lower()


def test_without_kb_the_web_is_searched_before_the_llm_answers_alone():
    result, calls, web_search = _run([], web=[WEB_PASSAGE])
    web_search.assert_called()
    assert result["source_type"] != "llm_knowledge"
    assert "no supporting source" not in result["answer"].lower()


def test_without_kb_and_web_the_llm_answers_and_the_answer_says_it_has_no_source():
    result, calls, web_search = _run([], web=[])
    web_search.assert_called()  # the web was tried first
    assert calls["generate"] >= 1  # then the LLM answered
    assert result["source_type"] == "llm_knowledge"
    assert LLM_ANSWER in result["answer"]
    assert "no supporting source" in result["answer"].lower()
    assert result["citations"] == [] and result["web_sources"] == []


def test_the_streamed_answer_carries_the_same_label_and_search_order():
    result, calls, web_search = _run([], web=[], stream=True)
    web_search.assert_called()
    assert result["source_type"] == "llm_knowledge"
    assert "no supporting source" in result["answer"].lower()
    supported, _, _ = _run(KB_ROWS, answer=DEFAULT_ANSWER, stream=True)
    assert supported["source_type"] != "llm_knowledge"
    assert "no supporting source" not in supported["answer"].lower()


def test_the_unsupported_notice_can_be_switched_off():
    result, _, _ = _run([], web=[], notice=False)
    assert result["source_type"] != "llm_knowledge"
    assert "no supporting source" not in result["answer"].lower()


def test_the_unsupported_answer_is_still_billed_unlike_a_decline():
    assert "llm_knowledge" not in FREE_SOURCE_TYPES
