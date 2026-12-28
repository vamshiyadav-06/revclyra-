"""Evidence policy flag THIN_EVIDENCE_POLICY_ENABLED (stages G/H). Since the claim-based policy (spec 2026-11-16
section 1) every non-exempt Scholar request is generated and finalized strictly (verify, repair once, guard) whatever
its retrieval confidence, and with no usable passage, web result or comparator winner it abstains before any model
call. Attachments and conversation memory are exempt; simple SAP questions no longer are. The post-generation claim
decision (full, partial, abstain) is covered by test_rag_claim_policy_pipeline.py. Without the policy, thin evidence
keeps Reference mode. An abstain is free like a declined question (offline)."""

import json
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.app.api import messages as messages_api
from backend.app.config import settings
from backend.app.services.conversation_memory_service import MemoryIntent, conversation_memory_service
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.grounding_service import grounding_service
from backend.app.services.llm_service import (
    REFERENCE_SYSTEM_PROMPT, SYSTEM_PROMPT, answer_system_prompt, llm_service,
)
from backend.app.services.public_payload import public_done_event
from backend.app.services.rag_service import UNVERIFIED_ANSWER_NOTE, rag_service
from backend.app.services.rag_stages.mode import effective_reference_mode, strict_grounding
from backend.app.services.query_router import QueryRoute
from backend.app.services.rag_stages.thin_evidence import (
    FREE_SOURCE_TYPES, INSUFFICIENT_EVIDENCE_RESPONSE, INSUFFICIENT_SOURCE_TYPE, exempt_from_thin_policy, is_thin,
    usable_passages,
)
from backend.app.services.sap_classifier import NON_SAP_REFUSAL_RESPONSE
from backend.tests.offline_rag import RAG_QUESTION, offline_rag

# Routes SIMPLE_SAP offline (rule-based router; same question as test_rag_adaptive_router.py).
OUTSIDE_QUESTION = "How do I grow tomatoes in a greenhouse?"
SIMPLE_QUESTION = "What is Convergent Invoicing?"
from backend.tests.test_chat_modes import FakeSession, _sse_events

WEAK = {"confidence": 0.2, "should_trigger_tavily": True, "signals": {}, "reason": ""}
STRONG = {"confidence": 0.95, "should_trigger_tavily": False, "signals": {}, "reason": ""}

FAILING_VERIFICATION = {
    "grounding_score": 0.3, "verification_status": "unverified", "passes_grounding_gate": False,
    "unsupported_claims": ["The posting area is maintained in transaction FQC0."], "critical_unsupported_claims": [],
    "critical_failures": [], "contradicted_claims": [], "claims": [],
}
REPAIRED_ANSWER = (
    "Convergent Invoicing transfers invoicing documents to FI-CA [E1]. "
    "Configure the posting area in Customizing before running invoicing for the first time [E2]."
)
WEB_PASSAGE = {
    "source_type": "web",
    "url": "https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE/posting-areas",
    "domain": "help.sap.com",
    "title": "Posting Areas in Convergent Invoicing",
    "chunk_text": (
        "The posting area for Convergent Invoicing defines the account determination used when invoicing "
        "documents are posted to FI-CA. Configure the posting area in Customizing for Contract Accounting."
    ),
    "snippet": "The posting area for Convergent Invoicing defines the account determination.",
    "score": 0.82,
}


@pytest.fixture(autouse=True)
def _reference_mode_on(monkeypatch):
    """This module is not a strict-grounding module: Reference mode is the global default it starts from."""
    monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", True)


def _confidence(data):
    """Offline scoring depends on the local model; pin it (a fresh copy each call: callers add keys)."""
    return patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=lambda q, p: dict(data))


def _record_generation_modes(seen):
    """Wrap the offline fake model so each generation records the mode in force and the system prompt."""
    fake = llm_service.generate_answer.side_effect

    def recording(*args, **kwargs):
        seen.append((effective_reference_mode(), answer_system_prompt()))
        return fake(*args, **kwargs)

    llm_service.generate_answer.side_effect = recording


@contextmanager
def _recording_finalize(seen):
    original = rag_service._finalize_answer

    def wrapper(*args, **kwargs):
        seen.append(effective_reference_mode())
        return original(*args, **kwargs)

    with patch.object(rag_service, "_finalize_answer", side_effect=wrapper):
        yield


# ---------- units -----------------------------------------------------------------------------------

def test_effective_reference_mode_follows_the_setting_and_the_strict_override(monkeypatch):
    assert effective_reference_mode() is True
    with strict_grounding(True):
        assert effective_reference_mode() is False
        with strict_grounding(False):  # an inactive inner block keeps the outer override
            assert effective_reference_mode() is False
        assert effective_reference_mode() is False
    assert effective_reference_mode() is True
    with strict_grounding(False):
        assert effective_reference_mode() is True
    monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", False)  # what the strict-grounding test modules pin
    assert effective_reference_mode() is False
    with strict_grounding(False):
        assert effective_reference_mode() is False


def test_strict_override_is_reset_after_an_error():
    with pytest.raises(RuntimeError):
        with strict_grounding(True):
            raise RuntimeError("generation failed")
    assert effective_reference_mode() is True


def test_strict_override_does_not_leak_into_another_thread():
    seen = []
    with strict_grounding(True):
        worker = threading.Thread(target=lambda: seen.append(effective_reference_mode()))
        worker.start()
        worker.join()
    assert seen == [True]


def test_answer_prompts_follow_the_per_request_mode():
    evidence = [{"evidence_id": "E1", "chunk_text": "A billable item is invoiced.", "source_type": "knowledge_base"}]
    assert answer_system_prompt() is REFERENCE_SYSTEM_PROMPT
    with strict_grounding(True):
        assert answer_system_prompt() is SYSTEM_PROMPT
        prompt = llm_service._build_answer_prompt("How is a billable item processed?", evidence, "knowledge_base")
        assert "using only the evidence above" in prompt and "REFERENCE MATERIAL" not in prompt
    assert answer_system_prompt() is REFERENCE_SYSTEM_PROMPT


@pytest.mark.parametrize("sufficient,attachments,web,winner,expected", [
    (False, False, False, False, True),
    (True, False, False, False, False),
    (False, True, False, False, False),
    (False, False, True, False, False),
    (False, False, False, True, False),
])
def test_is_thin_only_without_any_supporting_evidence(sufficient, attachments, web, winner, expected):
    assert is_thin(sufficient, attachments, web, winner) is expected


@pytest.mark.parametrize("route,technical_route", [
    (QueryRoute.SIMPLE_SAP, None),
    (QueryRoute.MIXED_QUERY, QueryRoute.SIMPLE_SAP),
    (QueryRoute.MIXED_QUERY, QueryRoute.COMPLEX_SAP),
    (QueryRoute.MIXED_QUERY, None),
    (QueryRoute.COMPLEX_SAP, None),
    (QueryRoute.COMPLEX_SAP, QueryRoute.SIMPLE_SAP),
])
def test_no_route_is_exempt_from_the_policy_any_more(route, technical_route):
    """Updated deliberately (spec 2026-11-16 section 1): SIMPLE_SAP and a mixed message whose technical part is
    SIMPLE_SAP used to be exempt; a lookup miss must now follow the policy like any other question."""
    assert exempt_from_thin_policy(route, technical_route) is False


def test_usable_passages_drop_retrieval_gap_markers():
    gap = {"source_type": "retrieval_gap", "retrieval_gap": True, "question_aspect": "q",
           "chunk_text": "No relevant internal evidence was retrieved for this question part."}
    real = {"chunk_id": "c1", "chunk_text": "Posting areas define account determination.", "source_type": "knowledge_base"}
    assert usable_passages([gap, real]) == [real]
    assert usable_passages([gap]) == []
    assert usable_passages([]) == [] and usable_passages(None) == []


def test_abstain_wording_and_free_source_types():
    assert INSUFFICIENT_SOURCE_TYPE == "insufficient_evidence"
    assert FREE_SOURCE_TYPES == frozenset({"refusal", "insufficient_evidence", "product_profile"})
    assert "reliable SAP answer" in INSUFFICIENT_EVIDENCE_RESPONSE
    assert "[E" not in INSUFFICIENT_EVIDENCE_RESPONSE and "http" not in INSUFFICIENT_EVIDENCE_RESPONSE


# ---------- pipeline ---------------------------------------------------------------------------------

def test_policy_request_generates_and_finalizes_strictly_whatever_the_confidence(rag_stages_on):
    """Updated deliberately (spec 2026-11-16 section 1): a well-supported request used to keep Reference mode; under
    the claim policy every non-exempt request is strict regardless of retrieval confidence. The thin_evidence trace
    note stays as an admin diagnostic only."""
    generation, finalize = [], []
    with offline_rag(), _confidence(WEAK), _recording_finalize(finalize):
        _record_generation_modes(generation)
        thin = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert thin["route"] == QueryRoute.COMPLEX_SAP.value
    assert generation == [(False, SYSTEM_PROMPT)]
    assert finalize == [False]
    assert thin["source_type"] != INSUFFICIENT_SOURCE_TYPE
    assert thin["diagnostics"]["stage_trace"]["notes"]["thin_evidence"] is True
    assert effective_reference_mode() is True  # the strict override ends with the request

    generation, finalize = [], []
    with offline_rag(), _confidence(STRONG), _recording_finalize(finalize):
        _record_generation_modes(generation)
        supported = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert generation == [(False, SYSTEM_PROMPT)]
    assert finalize == [False]
    assert supported["source_type"] != INSUFFICIENT_SOURCE_TYPE
    assert supported["diagnostics"]["stage_trace"]["notes"]["thin_evidence"] is False
    assert effective_reference_mode() is True


def test_abstain_when_no_usable_evidence(rag_stages_on):
    with offline_rag(rows=[]) as calls, _confidence(WEAK):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert result["route"] == QueryRoute.COMPLEX_SAP.value
    assert result["source_type"] == INSUFFICIENT_SOURCE_TYPE
    assert result["verification_status"] == "insufficient"
    assert result["answer"] == INSUFFICIENT_EVIDENCE_RESPONSE
    assert result["citations"] == [] and result["web_sources"] == []
    assert calls["generate"] == 0 and calls["stream"] == 0 and calls["repair"] == 0
    trace = result["diagnostics"]["stage_trace"]
    assert trace["notes"]["outcome"] == "abstain"
    assert result["validation_audit"]["stage_trace"]["trace_id"] == trace["trace_id"]
    assert "Convergent Invoicing" not in json.dumps(trace)


def test_abstain_payload_has_the_shape_of_the_other_early_returns(rag_stages_on):
    with offline_rag(rows=[]), _confidence(WEAK), patch.object(settings, "RAG_STAGE_TRACE_ENABLED", False):
        abstain = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    with offline_rag() as calls:
        refusal = rag_service.process_query(db=MagicMock(), query=OUTSIDE_QUESTION)
        assert calls["generate"] == calls["retrieve"] == 0
    assert refusal["source_type"] == "refusal"
    assert set(refusal) | {"route"} == set(abstain)
    assert abstain["grounding_score"] is None and abstain["is_in_rag_pipeline"] is False
    assert abstain["external_search_used"] is False and abstain["follow_up_questions"] == []
    assert "diagnostics" not in abstain and "validation_audit" not in abstain  # no trace when the flag is off


def test_simple_question_is_no_longer_exempt_from_the_policy(rag_stages_on):
    """Updated deliberately (spec 2026-11-16 section 1): a simple definition with no evidence and no web used to get
    a Reference-mode answer (SIMPLE_SAP exemption). Now it follows the policy: the free abstain before any model call,
    and strict generation when evidence exists. Defaults: simple-question fast path off (full pipeline)."""
    with patch.object(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", False), offline_rag(rows=[]) as calls, \
            _confidence(WEAK):
        result = rag_service.process_query(db=MagicMock(), query=SIMPLE_QUESTION)
    assert result["route"] == QueryRoute.SIMPLE_SAP.value
    assert result["source_type"] == INSUFFICIENT_SOURCE_TYPE
    assert result["answer"] == INSUFFICIENT_EVIDENCE_RESPONSE
    assert calls["generate"] == 0 and calls["repair"] == 0
    assert result["diagnostics"]["stage_trace"]["notes"]["thin_evidence"] is True

    generation, finalize = [], []
    with patch.object(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", False), offline_rag() as calls, \
            _confidence(WEAK), _recording_finalize(finalize):
        _record_generation_modes(generation)
        answered = rag_service.process_query(db=MagicMock(), query=SIMPLE_QUESTION)
    assert answered["route"] == QueryRoute.SIMPLE_SAP.value
    assert calls["generate"] == 1
    assert generation == [(False, SYSTEM_PROMPT)]
    assert finalize == [False]


def test_attachments_never_thin_or_abstained(rag_stages_on):
    attachments = [{"name": "notes.txt", "text": "The posting area for Convergent Invoicing is set in FI-CA Customizing."}]
    generation = []
    with offline_rag(rows=[]) as calls, _confidence(WEAK):
        _record_generation_modes(generation)
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION, attachments=attachments)
    assert calls["generate"] == 1
    assert result["source_type"] == "attached_document"
    assert generation == [(True, REFERENCE_SYSTEM_PROMPT)]


def test_web_evidence_fills_gap_so_no_abstain(rag_stages_on):
    """Updated deliberately (spec 2026-11-16 section 1): web evidence used to put the request back in Reference mode;
    now it only prevents the pre-generation abstain, and the answer is generated strictly and judged by its claims."""
    generation = []
    with offline_rag(rows=[]) as calls, _confidence(WEAK), \
            patch.object(settings, "WEB_FALLBACK_ENABLED", True), \
            patch.object(settings, "AUTO_MULTI_SOURCE_FALLBACK", True), \
            patch("backend.app.services.rag_service.web_search_service.search_sap_authoritative",
                  return_value=[dict(WEB_PASSAGE)]) as web:
        _record_generation_modes(generation)
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    web.assert_called()
    assert calls["generate"] == 1
    assert generation == [(False, SYSTEM_PROMPT)]
    assert result["source_type"] != INSUFFICIENT_SOURCE_TYPE
    assert result["diagnostics"]["stage_trace"]["notes"]["thin_evidence"] is False


def test_failing_strict_gate_abstains_under_the_policy_and_is_evidence_limited_without_it(rag_stages_on):
    """Updated deliberately (spec 2026-11-16 section 1): under the policy a failed gate with no supported claim (here
    zero claims) is no longer published with the evidence-limited notice: it is the free abstain, decided after the
    one repair. The strict mode through REFERENCE_MODE_ENABLED=False without the policy keeps _publish_unverified."""
    with offline_rag(repair=REPAIRED_ANSWER) as calls, _confidence(WEAK), \
            patch.object(grounding_service, "verify_answer", side_effect=lambda *a, **k: dict(FAILING_VERIFICATION)):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert calls["generate"] == 1 and calls["repair"] == 1
    assert result["source_type"] == INSUFFICIENT_SOURCE_TYPE
    assert result["answer"] == INSUFFICIENT_EVIDENCE_RESPONSE
    assert result["citations"] == []
    assert result["diagnostics"]["stage_trace"]["notes"]["outcome"] == "abstain"

    with patch.object(settings, "THIN_EVIDENCE_POLICY_ENABLED", False), \
            patch.object(settings, "REFERENCE_MODE_ENABLED", False), \
            offline_rag(repair=REPAIRED_ANSWER) as calls, _confidence(WEAK), \
            patch.object(grounding_service, "verify_answer", side_effect=lambda *a, **k: dict(FAILING_VERIFICATION)):
        limited = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert calls["generate"] == 1 and calls["repair"] == 1
    assert UNVERIFIED_ANSWER_NOTE not in limited["answer"]
    assert limited["verification_status"] != "verified"
    assert limited["source_type"] == "knowledge_base"  # generated content: metered like any answer
    assert limited["citations"]
    assert limited["diagnostics"]["stage_trace"]["notes"]["outcome"] == "evidence_limited"


def test_grounding_retry_of_a_thin_request_also_runs_strictly(rag_stages_on):
    """Weak confidence without the web trigger (document match above its threshold): no pre-generation web search,
    so the request is thin; the failed gate then reaches the existing web retry, which must stay strict too."""
    generation, finalize = [], []
    middling = {"confidence": 0.5, "should_trigger_tavily": False, "signals": {}, "reason": ""}
    with offline_rag(repair=REPAIRED_ANSWER) as calls, _confidence(middling), _recording_finalize(finalize), \
            patch.object(settings, "INTERNAL_EVIDENCE_THRESHOLD", 0.7), \
            patch.object(settings, "DOCUMENT_MATCH_THRESHOLD", 0.8), \
            patch.object(settings, "WEB_FALLBACK_ENABLED", True), \
            patch.object(settings, "AUTO_MULTI_SOURCE_FALLBACK", True), \
            patch.object(grounding_service, "verify_answer", side_effect=lambda *a, **k: dict(FAILING_VERIFICATION)), \
            patch("backend.app.services.rag_service.web_search_service.search_sap_authoritative",
                  return_value=[dict(WEB_PASSAGE)]) as web:
        _record_generation_modes(generation)
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert web.call_count == 1  # only the grounding-failure retry searched
    assert calls["generate"] == 2
    # Pinned (final review I6): one strict repair per finalize pass, the first answer and the web retry; at most two.
    assert calls["repair"] == 2
    assert generation == [(False, SYSTEM_PROMPT), (False, SYSTEM_PROMPT)]
    assert finalize == [False, False]
    assert result["diagnostics"]["stage_trace"]["notes"]["thin_evidence"] is True
    # The final (post-retry) verification still has no supported claim: the claim policy abstains.
    assert result["source_type"] == INSUFFICIENT_SOURCE_TYPE
    assert effective_reference_mode() is True


def test_flag_off_keeps_reference_mode_for_thin_evidence(rag_stages_on):
    generation = []
    with patch.object(settings, "THIN_EVIDENCE_POLICY_ENABLED", False), \
            offline_rag(repair=REPAIRED_ANSWER) as calls, _confidence(WEAK), \
            patch.object(grounding_service, "verify_answer", side_effect=lambda *a, **k: dict(FAILING_VERIFICATION)):
        _record_generation_modes(generation)
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert generation == [(True, REFERENCE_SYSTEM_PROMPT)]
    assert calls["repair"] == 0 and UNVERIFIED_ANSWER_NOTE not in result["answer"]
    assert "thin_evidence" not in result["diagnostics"]["stage_trace"]["notes"]

    with patch.object(settings, "THIN_EVIDENCE_POLICY_ENABLED", False), offline_rag(rows=[]) as calls, \
            _confidence(WEAK):
        empty = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert calls["generate"] == 1
    assert empty["source_type"] != INSUFFICIENT_SOURCE_TYPE


def test_is_thin_never_with_conversation_memory():
    assert is_thin(False, False, False, False, has_memory=True) is False
    assert is_thin(False, False, False, False, has_memory=False) is True
    assert is_thin(False, False, False, False) is True  # existing callers: no memory unless they say so


def test_memory_question_is_never_thin_or_abstained(rag_stages_on):
    """Final review I5: a MIXED memory question carries earlier conversation turns (historical_memory). Like an
    attachment, that is something the answer rests on, so the request is never thin and never abstained, even
    with an empty knowledge base and no web."""
    memory = [{"id": "m-1", "role": "user", "content": "Our posting area for invoicing documents is 1000.",
               "chat_id": "chat-1", "similarity": 0.9}]
    generation = []
    with offline_rag(rows=[]) as calls, _confidence(WEAK), \
            patch.object(conversation_memory_service, "classify_intent", return_value=MemoryIntent.MIXED), \
            patch.object(conversation_memory_service, "search_history", return_value=memory) as history:
        _record_generation_modes(generation)
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    history.assert_called_once()
    assert result["source_type"] != INSUFFICIENT_SOURCE_TYPE
    assert result["answer"] != INSUFFICIENT_EVIDENCE_RESPONSE
    assert calls["generate"] == 1
    assert generation == [(True, REFERENCE_SYSTEM_PROMPT)]
    assert result["diagnostics"]["stage_trace"]["notes"]["thin_evidence"] is False


def _comparison(winner):
    return {
        "winning_candidate": winner,
        "eligible_candidates": [winner] if winner else [],
        "all_candidates": [winner] if winner else [],
        "comparison": {"selection_reason": "stub comparison"},
    }


def test_comparator_winner_keeps_a_request_from_abstaining_before_generation(rag_stages_on):
    """Final review I6: empty knowledge base and weak confidence, but the multi-source comparator found an eligible
    winner: the answer is generated from it, never abstained before generation. Without a winner the same request
    abstains (control). Updated deliberately (spec 2026-11-16 section 1): the generation is strict under the policy
    (it used to be Reference mode)."""
    from backend.app.retrieval.multi_source_compare import multi_source_comparator

    winner = dict(WEB_PASSAGE, candidate_id="web-1", final_score=0.82, calibrated_relevance_score=0.82,
                  is_eligible=True)
    generation = []
    with offline_rag(rows=[]) as calls, _confidence(WEAK), \
            patch.object(settings, "MULTI_SOURCE_COMPARE_ENABLED", True), \
            patch.object(multi_source_comparator, "execute_multi_source_comparison",
                         return_value=_comparison(winner)) as compare:
        _record_generation_modes(generation)
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    compare.assert_called_once()
    assert calls["generate"] == 1
    assert generation == [(False, SYSTEM_PROMPT)]
    assert result["source_type"] == "web"
    assert result["answer"] != INSUFFICIENT_EVIDENCE_RESPONSE
    assert result["diagnostics"]["stage_trace"]["notes"]["thin_evidence"] is False

    with offline_rag(rows=[]) as calls, _confidence(WEAK), \
            patch.object(settings, "MULTI_SOURCE_COMPARE_ENABLED", True), \
            patch.object(multi_source_comparator, "execute_multi_source_comparison",
                         return_value=_comparison(None)):
        control = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert control["source_type"] == INSUFFICIENT_SOURCE_TYPE and calls["generate"] == 0


def test_document_request_that_abstains_creates_no_file(rag_stages_on):
    """Final review I6: a document request (routing_decision.output_formats) whose evidence is thin with nothing
    usable gets the abstain message and no file; the same request with evidence does create the file (control)."""
    created = ("I've created **Posting areas**: [posting-areas.pdf](/generated-files/abc)", [])
    with patch("backend.app.services.rag_service.document_generator.requested_formats", return_value=["pdf"]), \
            patch("backend.app.services.rag_service.document_generator.create_documents",
                  return_value=created) as create:
        with offline_rag(rows=[]) as calls, _confidence(WEAK):
            abstain = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
        create.assert_not_called()
        assert abstain["answer"] == INSUFFICIENT_EVIDENCE_RESPONSE
        assert abstain["source_type"] == INSUFFICIENT_SOURCE_TYPE
        assert calls["generate"] == 0

        with offline_rag(), _confidence(STRONG):
            made = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    create.assert_called_once()
    assert create.call_args.args[2] == ["pdf"]
    assert made["answer"] == created[0]


def test_pre_generation_abstain_does_not_need_the_evidence_assessment(rag_stages_on):
    """Updated deliberately (controller ruling 4, spec 2026-11-16 section 1): without an evidence assessment
    (EVIDENCE_QUALITY_ENABLED off) a request used to be never thin; the abstain is now decided from the absence of
    usable passages, web results and a comparator winner alone. No trace note is written without an assessment."""
    with patch.object(settings, "EVIDENCE_QUALITY_ENABLED", False), offline_rag(rows=[]) as calls, \
            _confidence(WEAK):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert calls["generate"] == 0
    assert result["source_type"] == INSUFFICIENT_SOURCE_TYPE
    assert "thin_evidence" not in result["diagnostics"]["stage_trace"]["notes"]


def test_stream_query_abstain_parity(rag_stages_on):
    with offline_rag(rows=[]) as calls, _confidence(WEAK):
        events = list(rag_service.stream_query(db=MagicMock(), query=RAG_QUESTION))
    done = [event for event in events if event["type"] == "done"]
    assert len(done) == 1 and events[-1] is done[0]
    assert done[0]["source_type"] == INSUFFICIENT_SOURCE_TYPE
    assert done[0]["answer"] == INSUFFICIENT_EVIDENCE_RESPONSE
    assert "".join(e["content"] for e in events if e["type"] == "token") == INSUFFICIENT_EVIDENCE_RESPONSE
    assert calls["generate"] == 0 and calls["stream"] == 0
    trace_id = done[0]["diagnostics"]["stage_trace"]["trace_id"]

    # A regular user's payload carries no trace, diagnostics or source type.
    public = public_done_event({**done[0], "message_id": "m1"})
    payload = json.dumps(public)
    assert "stage_trace" not in payload and trace_id not in payload and "diagnostics" not in payload
    assert public["source_type"] is None and public["citations"] == [] and "verification_status" not in public


# ---------- Scholar handler: billing -----------------------------------------------------------------

class _ScholarSession(FakeSession):
    """Enough of a session for the Scholar stream handler: no earlier interrupted answer exists."""

    def query(self, *_args, **_kwargs):
        return self

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def first(self):
        return None

    def add_all(self, rows):
        self.added.extend(rows)


def _scholar_stream(monkeypatch, question=RAG_QUESTION):
    """Run the real Scholar stream handler for a regular user; (events, stored assistant rows, charges)."""
    session = _ScholarSession()
    charged = []
    monkeypatch.setattr(messages_api, "SessionLocal", lambda: session)
    monkeypatch.setattr(messages_api, "issue_stream_token", lambda *_args: "signed-stream")
    monkeypatch.setattr(messages_api, "_saved_memory_text", lambda *_a, **_k: "")
    monkeypatch.setattr(messages_api, "_charge_tokens", lambda *a, **k: charged.append(a) or 1.0)
    monkeypatch.setattr(conversation_memory_service, "embed_message_content", lambda *_a, **_k: None)
    monkeypatch.setattr(conversation_memory_service, "update_rolling_summary", lambda *_a, **_k: None)
    response = messages_api.handle_streaming_response(
        "chat-id", question, chat_history=[], current_user=SimpleNamespace(id="user-id", is_admin=False),
        user_message_id="user-message-id", conversation_chars=40000,
    )
    events = _sse_events(response)
    stored = [row for row in session.added if getattr(row, "role", None) == "assistant"]
    return events, stored, charged


@pytest.mark.parametrize("outcome", ["abstain", "refusal"])
def test_scholar_stream_charges_nothing_for_abstain_and_refusal(rag_stages_on, monkeypatch, outcome):
    if outcome == "abstain":
        context, expected_type, expected_answer = offline_rag(rows=[]), INSUFFICIENT_SOURCE_TYPE, INSUFFICIENT_EVIDENCE_RESPONSE
    else:
        context, expected_type, expected_answer = offline_rag(), "refusal", NON_SAP_REFUSAL_RESPONSE
    with context as calls, _confidence(WEAK):
        question = OUTSIDE_QUESTION if outcome == "refusal" else RAG_QUESTION
        events, stored, charged = _scholar_stream(monkeypatch, question)
        assert calls["generate"] == calls["stream"] == 0
    done = events[-1]
    assert done["type"] == "done" and done["answer"] == expected_answer, events
    assert "token_usage" not in done and "token_balance" not in done  # no popup, no wallet change
    assert not charged
    assert len(stored) == 1 and stored[0].source_type == expected_type
    assert stored[0].tokens_used is None and stored[0].tokens_baseline is None
    assert expected_type in FREE_SOURCE_TYPES


def test_scholar_stream_still_charges_an_evidence_limited_answer_without_the_policy(rag_stages_on, monkeypatch):
    """Updated deliberately (spec 2026-11-16 section 1): the evidence-limited notice now only exists without the
    policy (strict mode through REFERENCE_MODE_ENABLED=False); it is still metered. Under the policy a partial answer
    is metered and an abstain is free (test_rag_claim_policy_pipeline.py)."""
    monkeypatch.setattr(settings, "THIN_EVIDENCE_POLICY_ENABLED", False)
    monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", False)
    with offline_rag(repair=REPAIRED_ANSWER), _confidence(WEAK), \
            patch.object(grounding_service, "verify_answer", side_effect=lambda *a, **k: dict(FAILING_VERIFICATION)):
        events, stored, charged = _scholar_stream(monkeypatch)
    done = events[-1]
    assert done["type"] == "done" and "Convergent Invoicing transfers" in done["answer"], events
    assert "could not be confirmed" not in done["answer"]
    assert "token_usage" in done and done["token_balance"] == 1.0
    assert len(charged) == 1
    assert stored[0].source_type == "knowledge_base" and stored[0].tokens_used is not None
