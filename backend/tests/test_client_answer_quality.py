"""Client publication contracts across supported answer paths."""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.app.api import messages
from backend.app.config import settings
from backend.app.services.answer_privacy import public_answer
from backend.app.services.answer_publication import finish_direct_answer
from backend.app.services.answer_style_router import answer_style_router
from backend.app.services.grounding_service import grounding_service
from backend.app.services.intent_analyzer import parse_analysis
from backend.app.services.rag_service import rag_service
from backend.app.services.rag_stages.business_intent import BusinessIntent
from backend.app.services.rag_stages.corrective_retrieval import corrective_plan
from backend.evaluation.quality_eval import aggregate, load_cases
from backend.tests.offline_rag import KB_ROWS, offline_rag


QUESTION = "How are FI-CA posting totals transferred to the general ledger?"
FACT = "FI-CA groups posting totals under reconciliation keys before transfer to the general ledger."
ROWS = [
    dict(KB_ROWS[0], chunk_text=FACT),
    dict(KB_ROWS[1], chunk_text="Subscription offers can include recurring service fees and usage charges."),
]


def test_historical_processing_footer_and_model_chatter_stay_out_of_public_text():
    answer = (
        "## Transfer\n\n" + FACT + " [E1]\n\n"
        "Claim validation failed. Confirm the applicable release before scheduling a transfer.\n\n"
        "```text\nNo matching evidence.\n```\n\n"
        "**Not confirmed by the available SAP documentation**\n"
        "- The documentation found does not confirm the step, so it was removed."
    )
    public = public_answer(answer)
    assert FACT in public and "Confirm the applicable release" in public
    assert "```text\nNo matching evidence.\n```" in public
    assert "Claim validation failed" not in public and "was removed" not in public
    assert "[E1]" not in public


def test_direct_publication_removes_incorrect_math_and_same_scope_contradictions():
    answer = (
        "FI-CA can reopen the cleared receivable.\n"
        "FI-CA cannot reopen the cleared receivable.\n"
        "Illustration: 120 × 60% = 80.\n"
        "A business partner can have several contract accounts.\n"
        "```text\n120 × 60% = 80\n```"
    )
    published = finish_direct_answer(answer)
    assert "reopen" not in published and "Illustration" not in published
    assert "several contract accounts" in published and "```text\n120 × 60% = 80\n```" in published
    assert finish_direct_answer("Illustration: 120 × 60% = 72.") == "Illustration: 120 × 60% = 72."
    scoped = "FI-CA can reopen the cleared receivable if clearing is reset.\nFI-CA cannot reopen the cleared receivable without a reset."
    assert finish_direct_answer(scoped) == scoped


@pytest.mark.parametrize("stream", [False, True])
def test_scholar_revalidates_each_marker_and_never_publishes_a_rejected_sentence(monkeypatch, stream):
    monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", True)
    draft = FACT + " [E1, E2]\n\nClaim validation failed.\n\n120 × 60% = 80."
    checked = grounding_service.verify_answer(QUESTION, draft, [
        dict(ROWS[0], evidence_id="E1"), dict(ROWS[1], evidence_id="E2"),
    ])
    assert checked["claims"][0]["unsupported_citation_ids"] == ["E2"]
    with offline_rag(answer=draft, rows=ROWS, repair=FACT + " [E1]") as calls:
        if stream:
            events = list(rag_service.stream_query(db=MagicMock(), query=QUESTION))
            result = events[-1]
            assert "".join(event.get("content", "") for event in events if event["type"] == "token") == result["answer"]
        else:
            result = rag_service.process_query(db=MagicMock(), query=QUESTION)
    assert calls["repair"] == 1
    assert FACT in result["answer"] and "[E1]" in result["answer"] and "[E2]" not in result["answer"]
    assert "80" not in result["answer"] and "validation failed" not in result["answer"]


def test_semantic_parts_must_be_ordered_spans_and_have_batched_retrieval(monkeypatch):
    query = "Explain CI billing and tell me how FI-CA documents reach the general ledger"
    first, second = "Explain CI billing", "tell me how FI-CA documents reach the general ledger"
    raw = {"category": "sap_brim", "scope": "brim", "business_intent": "integration", "request_parts": [first, second]}
    analysis = parse_analysis(json.dumps(raw), query)
    assert analysis.request_parts == (first, second)
    for bad in ([second, first], [first, "Explain how to invent a posting transaction"], [first, first]):
        raw["request_parts"] = bad
        assert parse_analysis(json.dumps(raw), query).request_parts == ()
    assert rag_service.explicit_question_parts("Explain CI billing? Short please.") == []

    seen = []
    def retrieve(_db, search, **kwargs):
        seen.append((search, kwargs["allowed_groups"]))
        return [dict(ROWS[0])]

    with (
        offline_rag(answer=FACT),
        patch("backend.app.services.rag_service.intent_analyzer.analyze", return_value=analysis),
        patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve),
    ):
        rag_service.process_query(db=MagicMock(), query=query)
    assert (first, frozenset({"all"})) in seen and (second, frozenset({"all"})) in seen


def test_semantic_shape_reuses_the_existing_classifier_and_honors_no_table(monkeypatch):
    monkeypatch.setattr(answer_style_router, "_llm_classify", lambda *_: pytest.fail("already classified"))
    plan = answer_style_router.route("Need the contract charging handoff, no table", intent=BusinessIntent.INTEGRATION)
    assert plan.routed_by in {"rules", "semantic"} and plan.needs_steps and not plan.needs_table
    alternative, original = corrective_plan(QUESTION, [], weak_confidence=True, intent=BusinessIntent.INTEGRATION)[0]
    assert "source target document flow" in alternative and original == QUESTION


def test_sprint_unverified_direct_uses_same_final_language_without_retrieval(monkeypatch):
    query = "What does a reconciliation key do in FI-CA?"
    monkeypatch.setattr(messages.llm_service, "generate_sprint_reply",
                        lambda *_a, **_k: "No matching evidence. " + FACT)
    monkeypatch.setattr(settings, "WEB_FALLBACK_ENABLED", False)
    assert messages._sprint_result(query, [], [])["answer"] == FACT


def test_exact_sap_artifacts_cannot_be_invented_even_when_registry_is_unavailable():
    draft = FACT + " 【E1】\n\nData is stored in tables such as **/BIC/CHARGED_ITEM**.\nThe clearing table (e.g. **FPCLE**) contains the status."
    with offline_rag(answer=draft, rows=[ROWS[0]]) as calls, patch.object(settings, "REFERENCE_MODE_ENABLED", True):
        result = rag_service.process_query(db=MagicMock(), query=QUESTION)
    assert FACT.rstrip(".") in result["answer"] and "[E1]" in result["answer"]
    assert "FPCLE" not in result["answer"] and "/BIC/CHARGED_ITEM" not in result["answer"]
    assert "【E1】" not in public_answer(result["answer"])
    assert calls["repair"] == 0


def test_cloud_followup_with_only_on_premise_sources_asks_for_edition_without_a_draft():
    query = "Does reversing a FI-CA payment work the same in SAP S/4HANA Cloud?"
    older = dict(ROWS[0], chunk_text="In SAP S/4HANA on-premise, use FP08 to reverse a payment document.")
    with offline_rag(answer="It is identical.", rows=[older]) as calls:
        result = rag_service.process_query(db=MagicMock(), query=query)
    assert "Which SAP S/4HANA Cloud edition" in result["answer"]
    assert "identical" not in result["answer"] and calls["generate"] == 0

    exact_query = "Can I reverse this FI-CA payment in SAP S/4HANA Cloud Public Edition 2608?"
    with offline_rag(answer="It is identical.", rows=[older]) as calls:
        exact = rag_service.process_query(db=MagicMock(), query=exact_query)
    assert "edition and release you specified" in exact["answer"]
    assert "?" not in exact["answer"] and calls["generate"] == 0


def test_curated_cases_and_optional_score_fields():
    from pathlib import Path

    cases = load_cases(Path("backend/evaluation/datasets/client_answer_quality_v1.jsonl"))
    assert {module for case in cases for module in case["modules"]} >= {"SOM", "CC", "CI", "FI-CA", "CM", "RAR", "FI-GL"}
    assert all(case["sources"] and all(source["url"].startswith(("https://help.sap.com/", "https://learning.sap.com/"))
                                       for source in case["sources"]) for case in cases)
    score = aggregate([{
        "type": "comparison", "expect": "answer", "judge_ok": True, "correctness": 5, "key_points": [True, True],
        "addresses_question": True, "expected_intent": "functional_concept", "business_intent": "functional_concept",
        "business_usefulness": 4, "clarity": 5, "contradictions": [], "unnecessary_disclaimer": False,
        "citation_correctness": True,
    }])
    assert score["intent_accuracy"] == score["citation_correctness_rate"] == 1
    assert score["contradiction_rate"] == score["unnecessary_disclaimer_rate"] == 0
