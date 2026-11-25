from backend.evaluation.answer_quality_evaluator import answer_quality_evaluator
from backend.app.config import settings


def test_missing_claim_records_do_not_synthesize_faithfulness_rates():
    result = answer_quality_evaluator.evaluate_faithfulness({"grounding_score": 0.98})
    assert result == {
        "supported_claim_rate": None,
        "unsupported_claim_rate": None,
        "contradicted_claim_rate": None,
    }


def test_scholar_claim_count_summary_produces_rates_without_fabricated_claims():
    result = answer_quality_evaluator.evaluate_faithfulness({
        "grounding_score": 0.98,
        "validation_audit": {"claim_counts": {
            "supported": 2, "partially_supported": 1, "unsupported": 1,
            "unsupported_causal": 1, "citation_mismatch": 1, "needs_qualification": 1,
            "contradicted": 1, "qualified": 2, "clarification": 1,
        }},
    })
    assert result["supported_claim_rate"] == 0.375
    assert result["unsupported_claim_rate"] == 0.5
    assert result["contradicted_claim_rate"] == 0.125


def test_claim_rates_exclude_limitations_and_count_all_material_failures():
    result = answer_quality_evaluator.evaluate_faithfulness({"claims": [
        {"status": "supported"}, {"status": "qualified"}, {"status": "clarification"},
        {"status": "unsupported_causal"}, {"status": "needs_qualification"}, {"status": "contradicted"},
    ]})
    assert result["supported_claim_rate"] == 0.25
    assert result["unsupported_claim_rate"] == 0.5
    assert result["contradicted_claim_rate"] == 0.25


def test_refusal_rate_excludes_questions_that_do_not_require_refusal():
    assert answer_quality_evaluator.evaluate_correct_refusal(
        category="conceptual", answer="Here is an answer.",
        verification_status="verified", is_refusal_expected=False,
    ) is None


def test_identifier_rates_are_not_perfect_by_default_when_denominator_is_empty():
    result = answer_quality_evaluator.evaluate_identifiers(
        answer="No SAP identifier is mentioned.", expected_ids=[], evidence_text="",
    )
    assert result["identifier_precision"] is None
    assert result["identifier_recall"] is None
    assert result["identifier_precision_denominator"] == 0
    assert result["identifier_recall_denominator"] == 0


def test_known_but_uncited_identifier_does_not_count_as_evidence_supported():
    result = answer_quality_evaluator.evaluate_identifiers(
        answer="Use standard SAP table DFKKOP.", expected_ids=["DFKKOP"], evidence_text="No table is named here.",
    )
    assert result["identifier_precision"] == 0.0
    assert result["identifier_recall"] == 1.0
    assert result["valid_identifiers"] == []


def test_identifier_recall_requires_an_exact_identifier_match():
    result = answer_quality_evaluator.evaluate_identifiers(
        answer="The text contains DFKKOP_FAKE only.", expected_ids=["DFKKOP"], evidence_text="",
    )
    assert result["identifier_recall"] == 0.0


def test_missing_external_judge_is_not_replaced_with_a_fake_correctness_score(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    result = answer_quality_evaluator.evaluate_llm_judge_correctness(
        query="What does CI do?", reference_answer="CI invoicing", must_cover_key_facts=["invoices"],
        candidate_answer="CI creates invoices.", generator_model="qwen",
    )
    assert result["llm_judge_score"] is None
    assert result["judge_model"] is None
