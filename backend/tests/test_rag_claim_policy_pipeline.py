"""
Claim policy wired into the Scholar pipeline (AC1, spec 2026-11-16 section 1).

With THIN_EVIDENCE_POLICY_ENABLED on, every non-exempt Scholar request is generated and finalized strictly and the
publish decision is taken from the FINAL verification (after repair, the guard and the strict web retry): FULL and a
genuine clarifying question are published unchanged, PARTIAL is trimmed to its supported sentences, re-verified and
billed, NONE is the free `insufficient_evidence` abstain. Attachments and conversation memory are exempt.

Retrieval, rerank, web search and every LLM call are stubbed by offline_rag; the verifier
(grounding_service.verify_answer) is the real one unless a test says otherwise.
"""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.app.api import messages as messages_api
from backend.app.config import settings
from backend.app.services.conversation_memory_service import MemoryIntent, conversation_memory_service
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.grounding_service import grounding_service
from backend.app.services.llm_service import REFERENCE_SYSTEM_PROMPT, answer_system_prompt, llm_service
from backend.app.services.query_router import QueryRoute
from backend.app.services.rag_service import OPERATIONS_ASPECTS, UNVERIFIED_ANSWER_NOTE, RAGService, rag_service
from backend.app.services.rag_stages import claim_policy
from backend.app.services.rag_stages.claim_policy import PolicyOutcome, classify_outcome
from backend.app.services.rag_stages.mode import effective_reference_mode
from backend.app.services.rag_stages.thin_evidence import (
    FREE_SOURCE_TYPES, INSUFFICIENT_EVIDENCE_RESPONSE, INSUFFICIENT_SOURCE_TYPE,
)
from backend.tests.offline_rag import DEFAULT_ANSWER, KB_ROWS, RAG_QUESTION, offline_rag
from backend.tests.test_chat_modes import _sse_events
from backend.tests.test_rag_flag_off_compat import OFF_TOPIC_ROWS, SCENARIOS, _load_golden, _run
from backend.tests.test_rag_thin_evidence_policy import _ScholarSession

WEAK = {"confidence": 0.2, "should_trigger_tavily": True, "signals": {}, "reason": ""}
STRONG = {"confidence": 0.95, "should_trigger_tavily": False, "signals": {}, "reason": ""}

# Routes SIMPLE_SAP offline (rule-based router).
SIMPLE_QUESTION = "What is Convergent Invoicing?"

HISTORY_ROW = {
    "chunk_id": "chunk-hist-1",
    "document_id": "doc-hist",
    "document_name": "SAP company history.pdf",
    "source_type": "knowledge_base",
    "page_number": 1,
    "section": "Company",
    "chunk_text": (
        "SAP was founded in Walldorf in 1972 by former IBM engineers. "
        "The company grew into a global vendor of enterprise software."
    ),
    "snippet": "SAP was founded in Walldorf in 1972.",
    "vector_score": 0.9,
    "bm25_score": 5.0,
    "score": 0.93,
}
MASS_RUN_ROW = {
    "chunk_id": "chunk-run-1",
    "document_id": "doc-run",
    "document_name": "SAP CI mass runs.pdf",
    "source_type": "knowledge_base",
    "page_number": 4,
    "section": "Mass runs",
    "chunk_text": "Convergent Invoicing transfers invoicing documents to FI-CA in a scheduled mass run.",
    "snippet": "Convergent Invoicing transfers invoicing documents to FI-CA.",
    "vector_score": 0.88,
    "bm25_score": 4.4,
    "score": 0.9,
}
# Off-topic passages that nonetheless score high.
HIGH_SCORING_OFF_TOPIC_ROWS = [dict(row, score=0.93, vector_score=0.91, bm25_score=5.2) for row in OFF_TOPIC_ROWS]

# AC1 regression: a supported but clearly unrelated background sentence (SAP's company history) next to an
# unsupported central answer. (Known limit, not covered here: a sentence sharing 2 of 5 question terms still counts
# as addressing the question; the "addresses" test is lexical.)
BACKGROUND_SENTENCE = "SAP was founded in Walldorf in 1972 by former IBM engineers [E1]."
UNSUPPORTED_CENTRAL = (
    "Set the posting area under Invoicing Processes using the Convergent Invoicing mapping table. "
    "Define the clearing hierarchy per posting area."
)
AC1_DRAFT = f"{BACKGROUND_SENTENCE} {UNSUPPORTED_CENTRAL}"
# Every sentence supported (the gate passes), none of them about the question.
BACKGROUND_ONLY = (
    "SAP was founded in Walldorf in 1972 by former IBM engineers [E1]. "
    "The company grew into a global vendor of enterprise software [E1]."
)
BACKGROUND_UNCITED = (
    "SAP was founded in Walldorf in 1972 by former IBM engineers. "
    "The company grew into a global vendor of enterprise software."
)
# A draft whose only claim is an unsafe procedure with invented identifiers (critical failure).
UNSAFE_DRAFT = "Run transaction ZQQ_FAKE_UNBLOCK and update table ZFAKE_POSTING directly to change the posting area [E1]."

TWO_PART_QUESTION = (
    "Explain how Convergent Invoicing transfers invoicing documents to FI-CA; "
    "describe how the posting area is configured in Customizing."
)
UNANSWERED_PART = "describe how the posting area is configured in Customizing"
SUPPORTED_PART_SENTENCE = "Convergent Invoicing transfers invoicing documents to FI-CA in a scheduled mass run [E1]."
UNSUPPORTED_PART_SENTENCE = (
    "You maintain the posting area through the menu path Financial Accounting, Contract Accounts, Basic Functions [E1]."
)
PARTIAL_DRAFT = f"{SUPPORTED_PART_SENTENCE} {UNSUPPORTED_PART_SENTENCE}"

CLARIFYING_QUESTION = "Which company code and posting area do you want to configure?"


@pytest.fixture
def policy_on(rag_stages_on, monkeypatch):
    """The claim policy on, every other RAG stage on, and Reference mode as the global default, so any strict
    behaviour seen in a test comes from the policy and not from REFERENCE_MODE_ENABLED=False."""
    monkeypatch.setattr(settings, "THIN_EVIDENCE_POLICY_ENABLED", True)
    monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", True)
    yield


def _confidence(data):
    """Offline scoring depends on the local model; pin it (a fresh copy each call: callers add keys)."""
    return patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=lambda q, p: dict(data))


@contextmanager
def _recording_verifier(seen, rewrite=None):
    """The real verifier, recording (answer, result) per call; `rewrite(answer, result)` may replace the result."""
    real = grounding_service.verify_answer

    def wrapper(query, answer, passages, source_type="knowledge_base"):
        result = real(query, answer, passages, source_type=source_type)
        if rewrite is not None:
            result = rewrite(answer, result)
        seen.append((answer, result))
        return result

    with patch.object(grounding_service, "verify_answer", side_effect=wrapper):
        yield


def _record_generation_modes(seen):
    fake = llm_service.generate_answer.side_effect

    def recording(*args, **kwargs):
        seen.append((effective_reference_mode(), answer_system_prompt()))
        return fake(*args, **kwargs)

    llm_service.generate_answer.side_effect = recording


def _assert_free_abstain(result):
    assert result["source_type"] == INSUFFICIENT_SOURCE_TYPE
    assert result["source_type"] in FREE_SOURCE_TYPES
    assert result["answer"] == INSUFFICIENT_EVIDENCE_RESPONSE
    assert result["verification_status"] == "insufficient"
    assert result["citations"] == [] and result["web_sources"] == []


def _assert_billed(result):
    assert result["source_type"] not in FREE_SOURCE_TYPES
    assert result["source_type"] != INSUFFICIENT_SOURCE_TYPE
    assert result["answer"] != INSUFFICIENT_EVIDENCE_RESPONSE


# ---------- AC1: what does not justify a billed answer -----------------------------------------------------

def test_off_topic_passages_with_high_scores_abstain_free(policy_on):
    with offline_rag(rows=HIGH_SCORING_OFF_TOPIC_ROWS) as calls, _confidence(STRONG):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert result["route"] == QueryRoute.COMPLEX_SAP.value
    assert result["kb_score"] >= 0.8  # high retrieval score ...
    assert calls["generate"] == 1  # ... so the answer was generated, then judged by its claims
    _assert_free_abstain(result)
    notes = result["diagnostics"]["stage_trace"]["notes"]
    assert notes["outcome"] == "abstain" and notes["claim_policy"] == PolicyOutcome.NONE.value


def test_irrelevant_supported_background_beside_unsupported_central_answer_abstains_free(policy_on):
    seen = []
    with offline_rag(answer=AC1_DRAFT, rows=[HISTORY_ROW]) as calls, _confidence(STRONG), _recording_verifier(seen):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    # Precondition through the real verifier: the background sentence is supported, the central answer is not.
    final = seen[-1][1]
    statuses = {c["claim"]: c["status"] for c in final["claims"]}
    assert statuses["SAP was founded in Walldorf in 1972 by former IBM engineers."] == "supported"
    assert all(status != "supported" for claim, status in statuses.items() if "posting area" in claim)
    assert calls["generate"] == 1 and calls["repair"] == 1  # the strict path still repaired once
    _assert_free_abstain(result)
    assert "Walldorf" not in result["answer"] and "mapping table" not in result["answer"]


def test_passing_grounding_score_alone_does_not_justify_a_billed_answer(policy_on):
    seen = []
    with offline_rag(answer=BACKGROUND_ONLY, rows=[HISTORY_ROW]) as calls, _confidence(STRONG), \
            _recording_verifier(seen):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert seen, "the answer must have been verified"
    for _answer, verification in seen:
        assert verification["passes_grounding_gate"] is True
        assert verification["grounding_score"] >= settings.ANSWER_GROUNDING_THRESHOLD
    assert calls["repair"] == 0  # nothing to repair: the gate passed
    _assert_free_abstain(result)


# ---------- FULL / PARTIAL / CLARIFICATION -------------------------------------------------------------------

def test_supported_answer_is_unchanged_with_the_policy_on(policy_on, monkeypatch):
    generation = []
    with offline_rag() as calls, _confidence(STRONG):
        _record_generation_modes(generation)
        on = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert generation and all(mode is False for mode, _prompt in generation)  # strict under the policy
    assert calls["repair"] == 0

    monkeypatch.setattr(settings, "THIN_EVIDENCE_POLICY_ENABLED", False)
    with offline_rag(), _confidence(STRONG):
        off = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)

    assert on["answer"] == off["answer"] == DEFAULT_ANSWER
    assert on["answer"] == _load_golden()["supported_answer"]["answer"]
    _assert_billed(on)
    assert on["source_type"] == off["source_type"] == "knowledge_base"
    assert on["verification_status"] == "verified"
    assert [c["chunk_id"] for c in on["citations"]] == [c["chunk_id"] for c in off["citations"]]
    assert on["diagnostics"]["stage_trace"]["notes"]["claim_policy"] == PolicyOutcome.FULL.value


def test_partial_answer_is_billed_trimmed_and_names_the_unanswered_part(policy_on):
    seen = []
    with offline_rag(answer=PARTIAL_DRAFT, rows=[MASS_RUN_ROW]) as calls, _confidence(STRONG), \
            _recording_verifier(seen):
        result = rag_service.process_query(db=MagicMock(), query=TWO_PART_QUESTION)
    assert calls["generate"] == 1 and calls["repair"] == 1
    _assert_billed(result)
    assert result["source_type"] == "knowledge_base"
    assert result["verification_status"] == "partial"
    assert result["citations"]
    answer = result["answer"]
    assert SUPPORTED_PART_SENTENCE in answer
    assert "menu path" not in answer and "Basic Functions" not in answer  # the unsupported sentence is gone
    assert UNANSWERED_PART in answer  # the gap note names the unanswered part
    assert answer.rstrip().endswith("Check the official SAP documentation for them.")
    # The trimmed answer was verified again, and the published payload carries that final verification.
    trimmed_answer, trimmed_verification = seen[-1]
    assert SUPPORTED_PART_SENTENCE in trimmed_answer and "menu path" not in trimmed_answer
    assert result["grounding_score"] == trimmed_verification["grounding_score"]
    assert result["diagnostics"]["stage_trace"]["notes"]["claim_policy"] == PolicyOutcome.PARTIAL.value


def test_decision_uses_the_final_verification_after_repair(policy_on):
    rows = KB_ROWS + [HISTORY_ROW]

    # The draft fails and answers nothing; the single repair fixes the central claim: the repaired answer is published.
    seen = []
    with offline_rag(answer=UNSAFE_DRAFT, rows=rows, repair=DEFAULT_ANSWER) as calls, _confidence(STRONG), \
            _recording_verifier(seen):
        repaired = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    first = seen[0]
    assert first[0] == UNSAFE_DRAFT and first[1]["passes_grounding_gate"] is False
    assert classify_outcome(RAG_QUESTION, [], first[1]) == PolicyOutcome.NONE  # the first verification alone abstains
    assert calls["repair"] == 1
    assert repaired["answer"] == DEFAULT_ANSWER
    assert repaired["verification_status"] == "verified"
    _assert_billed(repaired)

    # Converse: the repair is adopted (it passes the gate) but answers nothing, so the final result abstains.
    seen = []
    with offline_rag(answer=UNSAFE_DRAFT, rows=rows, repair=BACKGROUND_UNCITED) as calls, _confidence(STRONG), \
            _recording_verifier(seen):
        unrepaired = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert calls["repair"] == 1
    assert seen[-1][0] == BACKGROUND_UNCITED and seen[-1][1]["passes_grounding_gate"] is True
    _assert_free_abstain(unrepaired)


def test_decision_uses_the_verification_after_the_strict_web_retry(policy_on):
    """The KB-only answer answers nothing (NONE); the strict web retry adds a web passage that supports the same
    draft, and the published outcome follows the retry's verification, not the first one."""
    web_passage = {
        "source_type": "web",
        "url": "https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE/posting-areas",
        "domain": "help.sap.com",
        "title": "Posting Areas in Convergent Invoicing",
        "chunk_text": (
            "Set the posting area under Invoicing Processes using the Convergent Invoicing mapping table. "
            "Define the clearing hierarchy per posting area."
        ),
        "snippet": "Set the posting area under Invoicing Processes.",
        "score": 0.82,
    }
    seen = []
    with offline_rag(answer=AC1_DRAFT, rows=[HISTORY_ROW]) as calls, _confidence(STRONG), \
            _recording_verifier(seen), \
            patch.object(settings, "WEB_FALLBACK_ENABLED", True), \
            patch.object(settings, "AUTO_MULTI_SOURCE_FALLBACK", True), \
            patch("backend.app.services.rag_service.web_search_service.search_sap_authoritative",
                  return_value=[dict(web_passage)]) as web:
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert web.call_count == 1  # only the grounding-failure retry searched
    assert calls["generate"] == 2
    assert classify_outcome(RAG_QUESTION, [], seen[0][1]) == PolicyOutcome.NONE
    _assert_billed(result)
    assert result["source_type"] == "combined"
    assert "mapping table" in result["answer"]
    assert result["diagnostics"]["stage_trace"]["notes"]["claim_policy"] in (
        PolicyOutcome.FULL.value, PolicyOutcome.PARTIAL.value,
    )


def test_trimmed_answer_is_reverified_and_abstains_if_nothing_answers_after_trimming(policy_on):
    """The first final verification is PARTIAL; the re-verification of the trimmed answer (forced here) supports
    nothing, so the decision taken from that final result is the free abstain."""

    def unsupported_after_trimming(answer, result):
        if answer == PARTIAL_DRAFT:
            return result
        claims = [dict(c, status="unsupported") for c in result.get("claims") or []]
        return dict(result, claims=claims, supported_claims=[], passes_grounding_gate=False)

    seen = []
    with offline_rag(answer=PARTIAL_DRAFT, rows=[MASS_RUN_ROW]), _confidence(STRONG), \
            _recording_verifier(seen, rewrite=unsupported_after_trimming):
        result = rag_service.process_query(db=MagicMock(), query=TWO_PART_QUESTION)
    assert classify_outcome(
        TWO_PART_QUESTION, rag_service.split_question_aspects(TWO_PART_QUESTION), seen[0][1]
    ) == PolicyOutcome.PARTIAL
    trimmed_answers = [answer for answer, _result in seen if answer != PARTIAL_DRAFT]
    assert len(trimmed_answers) == 1
    assert SUPPORTED_PART_SENTENCE in trimmed_answers[0] and "menu path" not in trimmed_answers[0]
    _assert_free_abstain(result)


def test_a_partial_that_keeps_no_sentence_abstains_instead_of_publishing_a_note_only_reply(policy_on):
    """Empty-body guard (final review I3c): the trimmed answer still "answers" a part by its verification, but no
    sentence of it can be kept (here the re-verification's supported claim matches no sentence). A note alone is
    never published or billed: the outcome is the free abstain."""

    def unmatched_after_trimming(answer, result):
        if answer == PARTIAL_DRAFT:
            return result
        claims = [{"claim": "Convergent Invoicing transfers invoicing documents to FI-CA in a mass run, reworded.",
                   "status": "supported", "supporting_source_ids": [], "reason": ""}]
        return dict(result, claims=claims, supported_claims=[claims[0]["claim"]], passes_grounding_gate=False)

    seen = []
    with offline_rag(answer=PARTIAL_DRAFT, rows=[MASS_RUN_ROW]), _confidence(STRONG), \
            _recording_verifier(seen, rewrite=unmatched_after_trimming):
        result = rag_service.process_query(db=MagicMock(), query=TWO_PART_QUESTION)
    assert any(answer != PARTIAL_DRAFT for answer, _result in seen)  # the trimmed answer was verified again
    _assert_free_abstain(result)
    assert "> **Note:**" not in result["answer"]


# ---------- question parts are what the user wrote, never synthetic retrieval aspects (final review I1) ------

# A broad design question: retrieval adds the whole question plus the hard-coded OPERATIONS_ASPECTS queries
# ("monitoring" asks for operations), none of which the user wrote.
DESIGN_QUESTION = "Design an end-to-end posting area setup for Convergent Invoicing and FI-CA with monitoring."
DESIGN_ROW = {
    "chunk_id": "chunk-design-1",
    "document_id": "doc-design",
    "document_name": "SAP CI design guide.pdf",
    "source_type": "knowledge_base",
    "page_number": 7,
    "section": "Posting area design",
    "chunk_text": (
        "The end-to-end design sets up the posting area for Convergent Invoicing and FI-CA. "
        "Monitoring of the posting area setup runs in the Convergent Invoicing monitor. "
        "Performance tuning of high-volume billing mass runs uses parallel processing."
    ),
    "snippet": "The end-to-end design sets up the posting area.",
    "vector_score": 0.9,
    "bm25_score": 5.0,
    "score": 0.92,
}
DESIGN_ANSWER = (
    "The end-to-end design sets up the posting area for Convergent Invoicing and FI-CA [E1]. "
    "Monitoring of the posting area setup runs in the Convergent Invoicing monitor [E1]."
)
# Supported, and it addresses a synthetic OPERATIONS_ASPECTS query, but not the question the user asked.
SYNTHETIC_ONLY_ANSWER = "Performance tuning of high-volume billing mass runs uses parallel processing [E1]."
DESIGN_UNSUPPORTED_SENTENCE = "Credit scoring thresholds are maintained per business partner in the CRM system [E1]."

# A month-end production incident: retrieval adds the whole question plus hard-coded incident queries.
INCIDENT_QUESTION = (
    "During a month-end production incident our Convergent Invoicing run posted invoicing documents to FI-CA twice, "
    "how do we reverse the duplicate postings?"
)
INCIDENT_ROW = dict(
    DESIGN_ROW, chunk_id="chunk-incident-1", document_id="doc-incident", document_name="SAP CI incidents.pdf",
    section="Duplicate postings",
    chunk_text=(
        "In the month-end production incident Convergent Invoicing posted the invoicing documents of the run to "
        "FI-CA twice. You reverse the duplicate postings in FI-CA with the mass reversal."
    ),
    snippet="Convergent Invoicing posted the invoicing documents of the run to FI-CA twice.",
)
INCIDENT_ANSWER = (
    "In the month-end production incident Convergent Invoicing posted the invoicing documents of the run to FI-CA "
    "twice [E1]. You reverse the duplicate postings in FI-CA with the mass reversal [E1]."
)


def _synthetic_aspects(question):
    """The retrieval aspects of a scenario/incident question that the user did not write."""
    return [aspect for aspect in RAGService.split_question_aspects(question) if aspect != question]


def test_scenario_questions_carry_synthetic_retrieval_aspects():
    """Precondition of the tests below: both questions are retrieved per synthetic aspect, not split by the user."""
    design = _synthetic_aspects(DESIGN_QUESTION)
    assert set(OPERATIONS_ASPECTS) <= set(design)
    assert len(_synthetic_aspects(INCIDENT_QUESTION)) >= 2
    # The policy's parts are only what the user wrote: the question itself here, the explicit split otherwise.
    assert RAGService.user_question_parts(DESIGN_QUESTION) == [DESIGN_QUESTION]
    assert RAGService.user_question_parts(INCIDENT_QUESTION) == [INCIDENT_QUESTION]
    assert RAGService.user_question_parts(TWO_PART_QUESTION) == RAGService.split_question_aspects(TWO_PART_QUESTION)
    assert len(RAGService.user_question_parts(TWO_PART_QUESTION)) == 2
    assert RAGService.user_question_parts(RAG_QUESTION) == [RAG_QUESTION]


@pytest.mark.parametrize("question,row,answer", [
    (DESIGN_QUESTION, DESIGN_ROW, DESIGN_ANSWER),
    (INCIDENT_QUESTION, INCIDENT_ROW, INCIDENT_ANSWER),
], ids=["design", "incident"])
def test_scenario_question_with_every_sentence_supported_is_full(policy_on, question, row, answer):
    seen = []
    with offline_rag(answer=answer, rows=[row]) as calls, _confidence(STRONG), _recording_verifier(seen):
        result = rag_service.process_query(db=MagicMock(), query=question)
    # Precondition through the real verifier: every sentence supported, the gate passed.
    final = seen[-1][1]
    assert final["claims"] and all(c["status"] == "supported" for c in final["claims"])
    assert final["passes_grounding_gate"] is True
    assert calls["repair"] == 0
    assert result["diagnostics"]["stage_trace"]["notes"]["claim_policy"] == PolicyOutcome.FULL.value
    assert result["answer"] == answer  # unchanged: no trimming, no gap note
    assert "> **Note:**" not in result["answer"]
    _assert_billed(result)
    assert result["verification_status"] == "verified"


def test_design_answer_that_only_answers_a_synthetic_aspect_abstains_free(policy_on):
    """The answer's one supported claim speaks to a hard-coded OPERATIONS_ASPECTS query, not to the question the
    user asked: no part of the user's question is answered, so the reply is the free abstain."""
    with offline_rag(answer=SYNTHETIC_ONLY_ANSWER, rows=[DESIGN_ROW]), _confidence(STRONG):
        result = rag_service.process_query(db=MagicMock(), query=DESIGN_QUESTION)
    _assert_free_abstain(result)
    assert result["diagnostics"]["stage_trace"]["notes"]["claim_policy"] == PolicyOutcome.NONE.value


def test_design_partial_note_never_names_a_synthetic_aspect_or_the_whole_question(policy_on):
    draft = f"{DESIGN_ANSWER} {DESIGN_UNSUPPORTED_SENTENCE}"
    with offline_rag(answer=draft, rows=[DESIGN_ROW]), _confidence(STRONG):
        result = rag_service.process_query(db=MagicMock(), query=DESIGN_QUESTION)
    assert result["diagnostics"]["stage_trace"]["notes"]["claim_policy"] == PolicyOutcome.PARTIAL.value
    _assert_billed(result)
    answer = result["answer"]
    assert "Credit scoring" not in answer and "business partner" not in answer  # the unsupported sentence is gone
    assert "The end-to-end design sets up the posting area" in answer
    note = answer[answer.index("> **Note:**"):]
    # The only part (the question) is answered, so the note says statements were removed, never "not covered".
    assert note == claim_policy.PARTIAL_REMOVED_NOTE
    for synthetic in _synthetic_aspects(DESIGN_QUESTION):
        assert synthetic not in answer
        assert synthetic.rstrip(" .;:,") not in answer
    assert DESIGN_QUESTION.rstrip(" .") not in note


def test_genuine_clarifying_question_is_preserved(policy_on):
    with offline_rag(answer=CLARIFYING_QUESTION), _confidence(STRONG):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert result["answer"] == CLARIFYING_QUESTION
    assert UNVERIFIED_ANSWER_NOTE not in result["answer"]
    _assert_billed(result)
    assert result["diagnostics"]["stage_trace"]["notes"]["claim_policy"] == PolicyOutcome.CLARIFICATION.value


# ---------- before generation and exemptions ---------------------------------------------------------------

@pytest.mark.parametrize("evidence_quality", [True, False])
@pytest.mark.parametrize("query,route", [(RAG_QUESTION, QueryRoute.COMPLEX_SAP), (SIMPLE_QUESTION, QueryRoute.SIMPLE_SAP)])
def test_abstain_before_generation_when_no_usable_passage_calls_no_model(
    policy_on, monkeypatch, evidence_quality, query, route,
):
    """No usable passage, no web result, no comparator winner: abstain with no model call. The decision does not
    depend on the evidence assessment (EVIDENCE_QUALITY_ENABLED), and simple SAP questions are no longer exempt."""
    monkeypatch.setattr(settings, "EVIDENCE_QUALITY_ENABLED", evidence_quality)
    monkeypatch.setattr(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", False)
    with offline_rag(rows=[]) as calls, _confidence(WEAK):
        result = rag_service.process_query(db=MagicMock(), query=query)
    assert result["route"] == route.value
    _assert_free_abstain(result)
    assert calls["generate"] == 0 and calls["stream"] == 0 and calls["repair"] == 0


def test_attachment_and_memory_requests_are_exempt(policy_on):
    """The answer rests on the attachment or the conversation memory: Reference mode, no claim-policy trimming and
    no abstain, even for a draft that the policy would abstain on."""
    attachments = [{"name": "notes.txt", "text": "The posting area for Convergent Invoicing is set in FI-CA Customizing."}]
    generation = []
    with offline_rag(answer=AC1_DRAFT, rows=[]) as calls, _confidence(WEAK):
        _record_generation_modes(generation)
        attached = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION, attachments=attachments)
    assert calls["generate"] == 1 and calls["repair"] == 0
    assert generation == [(True, REFERENCE_SYSTEM_PROMPT)]
    assert attached["source_type"] == "attached_document"
    assert "mapping table" in attached["answer"]
    assert "claim_policy" not in attached["diagnostics"]["stage_trace"]["notes"]

    memory = [{"id": "m-1", "role": "user", "content": "Our posting area for invoicing documents is 1000.",
               "chat_id": "chat-1", "similarity": 0.9}]
    generation = []
    with offline_rag(answer=AC1_DRAFT, rows=[]) as calls, _confidence(WEAK), \
            patch.object(conversation_memory_service, "classify_intent", return_value=MemoryIntent.MIXED), \
            patch.object(conversation_memory_service, "search_history", return_value=memory):
        _record_generation_modes(generation)
        remembered = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert calls["generate"] == 1 and calls["repair"] == 0
    assert generation == [(True, REFERENCE_SYSTEM_PROMPT)]
    _assert_billed(remembered)
    assert "mapping table" in remembered["answer"]
    assert "claim_policy" not in remembered["diagnostics"]["stage_trace"]["notes"]


# ---------- both Scholar entry points ------------------------------------------------------------------------

# name -> (query, offline_rag kwargs, pinned confidence, expected claim-policy outcome or None for the pre-generation abstain)
OUTCOMES = {
    "full": (RAG_QUESTION, {}, STRONG, PolicyOutcome.FULL),
    "partial": (TWO_PART_QUESTION, {"answer": PARTIAL_DRAFT, "rows": [MASS_RUN_ROW]}, STRONG, PolicyOutcome.PARTIAL),
    "abstain_after_generation": (RAG_QUESTION, {"answer": AC1_DRAFT, "rows": [HISTORY_ROW]}, STRONG, PolicyOutcome.NONE),
    "abstain_before_generation": (RAG_QUESTION, {"rows": []}, WEAK, None),
    "clarification": (RAG_QUESTION, {"answer": CLARIFYING_QUESTION}, STRONG, PolicyOutcome.CLARIFICATION),
}


def _project(payload):
    projected = {key: payload.get(key) for key in (
        "answer", "source_type", "verification_status", "grounding_score", "route", "external_search_used",
        "follow_up_questions",
    )}
    projected["citation_chunk_ids"] = [c.get("chunk_id") for c in payload.get("citations") or []]
    return projected


@pytest.mark.parametrize("name", sorted(OUTCOMES))
def test_both_entry_points_agree(policy_on, name):
    query, offline, confidence, expected = OUTCOMES[name]
    with offline_rag(**offline), _confidence(confidence):
        processed = rag_service.process_query(db=MagicMock(), query=query)
    with offline_rag(**offline), _confidence(confidence):
        events = list(rag_service.stream_query(db=MagicMock(), query=query))
    done = [event for event in events if event["type"] == "done"]
    assert len(done) == 1 and events[-1] is done[0]
    assert _project(done[0]) == _project(processed)

    streamed = "".join(event["content"] for event in events if event["type"] == "token")
    assert streamed == done[0]["answer"]  # only the published (verified) text is streamed
    notes = done[0]["diagnostics"]["stage_trace"]["notes"]
    if expected in (None, PolicyOutcome.NONE):
        _assert_free_abstain(processed)
        # The whole stream is the abstain text: no token carries the unverified draft.
        assert streamed == INSUFFICIENT_EVIDENCE_RESPONSE
        assert "Walldorf" not in streamed and "mapping table" not in streamed
    else:
        _assert_billed(processed)
    if expected is not None:
        assert notes["claim_policy"] == expected.value
    if expected == PolicyOutcome.PARTIAL:
        assert "menu path" not in streamed and UNANSWERED_PART in streamed


# ---------- billing in the Scholar stream handler -----------------------------------------------------------

def _scholar_stream(monkeypatch, query):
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
        "chat-id", query, chat_history=[], current_user=SimpleNamespace(id="user-id", is_admin=False),
        user_message_id="user-message-id", conversation_chars=40000,
    )
    events = _sse_events(response)
    stored = [row for row in session.added if getattr(row, "role", None) == "assistant"]
    return events, stored, charged


def test_scholar_stream_charges_a_partial_answer(policy_on, monkeypatch):
    with offline_rag(answer=PARTIAL_DRAFT, rows=[MASS_RUN_ROW]), _confidence(STRONG):
        events, stored, charged = _scholar_stream(monkeypatch, TWO_PART_QUESTION)
    done = events[-1]
    assert done["type"] == "done" and UNANSWERED_PART in done["answer"], events
    assert "menu path" not in done["answer"]
    assert "token_usage" in done and done["token_balance"] == 1.0
    assert len(charged) == 1
    assert len(stored) == 1 and stored[0].source_type == "knowledge_base"
    assert stored[0].source_type not in FREE_SOURCE_TYPES and stored[0].tokens_used is not None


def test_scholar_stream_charges_nothing_for_an_abstain_after_generation(policy_on, monkeypatch):
    with offline_rag(answer=AC1_DRAFT, rows=[HISTORY_ROW]), _confidence(STRONG):
        events, stored, charged = _scholar_stream(monkeypatch, RAG_QUESTION)
    done = events[-1]
    assert done["type"] == "done" and done["answer"] == INSUFFICIENT_EVIDENCE_RESPONSE, events
    streamed = "".join(event.get("content", "") for event in events if event["type"] == "token")
    assert "Walldorf" not in streamed and "mapping table" not in streamed
    assert "token_usage" not in done and "token_balance" not in done
    assert not charged
    assert len(stored) == 1 and stored[0].source_type == INSUFFICIENT_SOURCE_TYPE
    assert stored[0].tokens_used is None and stored[0].tokens_baseline is None


# ---------- AC4: policy off ---------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["off_topic_passages", "supported_answer", "unsupported_answer_strict_mode"])
def test_policy_off_still_matches_the_golden_baseline(name):
    """Task 1's projection with every behaviour-changing stage off (conftest pins them off): unchanged, including
    the strict REFERENCE_MODE_ENABLED=False path that still publishes through _publish_unverified."""
    assert settings.THIN_EVIDENCE_POLICY_ENABLED is False
    assert _run(SCENARIOS[name]) == _load_golden()[name]
