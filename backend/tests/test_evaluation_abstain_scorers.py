"""The citation and follow-up scorers must treat the staged-RAG abstain outcome (source_type
"insufficient_evidence") like a refusal: no citations and no follow-ups are expected from it."""
from backend.app.services.rag_stages.thin_evidence import INSUFFICIENT_SOURCE_TYPE
from backend.evaluation.citation_evaluator import citation_evaluator
from backend.evaluation.followup_evaluator import followup_evaluator


def _abstain_response():
    return {
        "answer": "There is not enough in the approved sources to answer this reliably.",
        "source_type": INSUFFICIENT_SOURCE_TYPE,
        "citations": [],
        "web_sources": [],
        "follow_up_questions": [],
    }


def test_citation_scorer_does_not_penalise_insufficient_evidence_abstain():
    assert citation_evaluator.evaluate(_abstain_response()) == {"citation_correctness": 1.0}


def test_followup_scorer_does_not_penalise_insufficient_evidence_abstain():
    assert followup_evaluator.evaluate(_abstain_response()) == {
        "followup_count_accuracy": 1.0,
        "followup_relevance": 1.0,
    }


def test_citation_scorer_still_penalises_an_uncited_normal_answer():
    response = _abstain_response()
    response["source_type"] = "internal"
    assert citation_evaluator.evaluate(response) == {"citation_correctness": 0.0}


def test_followup_scorer_still_penalises_a_normal_answer_without_follow_ups():
    response = _abstain_response()
    response["source_type"] = "internal"
    assert followup_evaluator.evaluate(response)["followup_count_accuracy"] == 0.0
