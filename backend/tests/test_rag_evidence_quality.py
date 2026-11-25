from unittest.mock import MagicMock, patch

from backend.app.config import settings
from backend.app.services.context_packing_service import context_packing_service
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.rag_service import rag_service
from backend.app.services.rag_stages.evidence_quality import (
    RELEASE_CONFLICT_PENALTY,
    EvidenceAssessment,
    MissingItem,
    assess_evidence,
)
from backend.tests.offline_rag import RAG_QUESTION, offline_rag

GOOD_CONF = {"confidence": 0.9, "should_trigger_tavily": False}

_DUP_BASE = (
    "The posting area defines the account determination used when invoicing documents are posted "
    "in FI-CA during billing runs for contract accounts."
)


def _p(text, score=0.8, **extra):
    row = {"chunk_id": text[:12], "chunk_text": text, "score": score, "rerank_score": score}
    row.update(extra)
    return row


def test_near_duplicates_removed_keeping_higher_score():
    text = "The posting area defines the account determination used when invoicing documents are posted in FI-CA."
    low = _p(text, 0.5, chunk_id="low")
    high = _p(text + " ", 0.9, chunk_id="high")
    other = _p("Billing plans are maintained in contract management for subscriptions.", 0.7, chunk_id="other")
    result = assess_evidence("posting area", [low, high, other], [], GOOD_CONF)
    assert isinstance(result, EvidenceAssessment)
    assert result.duplicates_removed == 1
    ids = [p["chunk_id"] for p in result.passages]
    assert "high" in ids and "low" not in ids
    assert ids == ["high", "other"]


def test_release_conflict_downranks_not_drops():
    conflicting = _p("In S/4HANA 1909 the posting area is configured in SPRO.", 0.8, chunk_id="old")
    neutral = _p("Convergent Invoicing transfers documents to FI-CA for further processing.", 0.7, chunk_id="neutral")
    result = assess_evidence("How does this work in S/4HANA 2023?", [conflicting, neutral], [], GOOD_CONF)
    by_id = {p["chunk_id"]: p for p in result.passages}
    assert set(by_id) == {"old", "neutral"}
    assert by_id["old"]["release_conflict"] is True
    assert by_id["old"]["rerank_score"] == 0.8 * RELEASE_CONFLICT_PENALTY
    assert by_id["neutral"]["rerank_score"] == 0.7
    assert "release_conflict" not in by_id["neutral"]
    assert result.release_conflicts == ["old"]
    # The caller's rows are not mutated.
    assert conflicting["rerank_score"] == 0.8


def test_matching_release_is_not_a_conflict():
    ok = _p("In S/4HANA 2023 the posting area is configured in SPRO.", 0.8)
    result = assess_evidence("Explain this in S/4HANA 2023", [ok], [], GOOD_CONF)
    assert result.release_conflicts == []
    assert result.passages[0]["rerank_score"] == 0.8


def test_sufficient_false_when_confidence_signal_weak():
    conf = {"confidence": 0.9, "should_trigger_tavily": True}
    assert assess_evidence("q", [_p("Some evidence text about invoicing.")], [], conf).sufficient is False


def test_sufficient_false_when_confidence_below_threshold():
    conf = {"confidence": settings.INTERNAL_EVIDENCE_THRESHOLD - 0.01, "should_trigger_tavily": False}
    assert assess_evidence("q", [_p("Some evidence text about invoicing.")], [], conf).sufficient is False


def test_sufficient_false_when_aspect_has_zero_passages():
    aspects = [
        {"aspect": "What is a posting area", "score": 0.8, "evidence_count": 2},
        {"aspect": "How are dunning levels set", "score": 0.0, "evidence_count": 0},
    ]
    result = assess_evidence("q", [_p("A posting area groups accounts.")], aspects, GOOD_CONF)
    assert result.sufficient is False
    assert MissingItem("aspect", "How are dunning levels set") in result.missing


def test_sufficient_true_otherwise():
    aspects = [{"aspect": "What is a posting area", "score": 0.8, "evidence_count": 2}]
    result = assess_evidence("What is a posting area", [_p("A posting area groups accounts.")], aspects, GOOD_CONF)
    assert result.sufficient is True
    assert result.missing == []


def test_identifier_gap_is_advisory():
    result = assess_evidence(
        "What does table DFKKOP store?", [_p("Open items are stored in FI-CA tables.")], [], GOOD_CONF
    )
    assert MissingItem("identifier", "DFKKOP") in result.missing
    assert result.sufficient is True


def test_identifier_present_is_not_missing():
    result = assess_evidence(
        "What does table DFKKOP store?", [_p("Table DFKKOP stores open items.")], [], GOOD_CONF
    )
    assert all(m.kind != "identifier" for m in result.missing)


def test_module_gap_is_advisory():
    result = assess_evidence(
        "How does FI-CA handle dunning?", [_p("Generic text about invoices and billing.")], [], GOOD_CONF
    )
    modules = [m for m in result.missing if m.kind == "module"]
    assert modules and result.sufficient is True


def test_input_order_preserved_when_no_release_conflict():
    # The reranker's order is authoritative; the stage must not reshuffle ordinary evidence.
    a = {"chunk_id": "a", "chunk_text": "alpha unique words here", "score": 0.5}
    b = {"chunk_id": "b", "chunk_text": "bravo different content there", "score": 0.4, "rerank_score": 0.95}
    c = {"chunk_id": "c", "chunk_text": "charlie another distinct passage", "score": 0.9, "rerank_score": 0.1}
    result = assess_evidence("q", [a, b, c], [], GOOD_CONF)
    assert [p["chunk_id"] for p in result.passages] == ["a", "b", "c"]


def test_order_preserved_around_a_removed_duplicate():
    text = _DUP_BASE
    first = _p("Alpha unique opening passage about billing plans.", 0.3, chunk_id="first")
    low = _p(text + " Today.", 0.5, chunk_id="low")
    high = _p(text, 0.9, chunk_id="high")
    last = _p("Omega separate closing passage about dunning runs.", 0.2, chunk_id="last")
    result = assess_evidence("q", [first, low, high, last], [], GOOD_CONF)
    assert result.duplicates_removed == 1
    assert [p["chunk_id"] for p in result.passages] == ["first", "high", "last"]


def test_release_conflict_penalised_passage_sinks():
    top = _p("In S/4HANA 1909 the posting area is configured in SPRO.", 0.9, chunk_id="old")
    mid = _p("Convergent Invoicing transfers documents to FI-CA for further processing.", 0.8, chunk_id="mid")
    low = _p("Billing plans are maintained in contract management for subscriptions.", 0.7, chunk_id="low")
    result = assess_evidence("How does this work in S/4HANA 2023?", [top, mid, low], [], GOOD_CONF)
    assert [p["chunk_id"] for p in result.passages] == ["mid", "old", "low"]


def test_empty_passages():
    result = assess_evidence("q", [], [], GOOD_CONF)
    assert result.passages == [] and result.duplicates_removed == 0


def _sufficient_confidence(query, passages):
    return {"confidence": max(0.9, settings.INTERNAL_EVIDENCE_THRESHOLD), "should_trigger_tavily": False,
            "reason": "stub"}


def test_pipeline_notes_sufficiency(rag_stages_on):
    # Offline confidence depends on the local scoring model; pin it so the assertion is deterministic.
    with offline_rag(), patch.object(evidence_selection_service, "compute_internal_confidence",
                                     side_effect=_sufficient_confidence):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    notes = result["diagnostics"]["stage_trace"]["notes"]
    assert notes["evidence_sufficient"] is True
    assert {"missing", "duplicates_removed", "release_conflicts"} <= set(notes)
    assert "evidence_quality" in result["diagnostics"]["stage_trace"]["stages_ms"]


def test_pipeline_answer_unchanged_by_evidence_quality(monkeypatch):
    with offline_rag(), patch.object(evidence_selection_service, "compute_internal_confidence",
                                     side_effect=_sufficient_confidence):
        off = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
        monkeypatch.setattr(settings, "EVIDENCE_QUALITY_ENABLED", True)
        monkeypatch.setattr(settings, "RAG_STAGE_TRACE_ENABLED", True)
        on = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert on["answer"] == off["answer"]
    assert "evidence_sufficient" in on["diagnostics"]["stage_trace"]["notes"]
    assert "stage_trace" not in off["diagnostics"]


def test_cross_aspect_near_duplicates_are_kept():
    # Near-identical but not byte-identical after normalisation, so the Jaccard threshold is what is exercised.
    a = _p(_DUP_BASE, 0.9, chunk_id="a", question_aspect="What is a posting area")
    b = _p(_DUP_BASE + " Today.", 0.6, chunk_id="b", question_aspect="How is account determination set")
    aspects = [
        {"aspect": "What is a posting area", "score": 0.9, "evidence_count": 1},
        {"aspect": "How is account determination set", "score": 0.6, "evidence_count": 1},
    ]
    assert context_packing_service._is_near_duplicate(a["chunk_text"], b["chunk_text"])
    result = assess_evidence("q", [a, b], aspects, GOOD_CONF)
    assert result.duplicates_removed == 0
    assert {p["chunk_id"]: p["question_aspect"] for p in result.passages} == {
        "a": "What is a posting area", "b": "How is account determination set",
    }
    # Pipeline level: aspect coverage finds a passage for each part, so no false retrieval gap is appended.
    covered = rag_service._ensure_aspect_coverage(result.passages, result.passages, aspects)
    assert not any(p.get("retrieval_gap") for p in covered)
    assert result.sufficient is True


def test_same_aspect_near_duplicates_still_removed_keeping_higher_score():
    aspect = "What is a posting area"
    low = _p(_DUP_BASE + " Today.", 0.5, chunk_id="low", question_aspect=aspect)
    high = _p(_DUP_BASE, 0.9, chunk_id="high", question_aspect=aspect)
    result = assess_evidence("q", [low, high], [{"aspect": aspect, "score": 0.9, "evidence_count": 2}], GOOD_CONF)
    assert result.duplicates_removed == 1
    assert [p["chunk_id"] for p in result.passages] == ["high"]


def test_reassessing_does_not_penalise_a_release_conflict_twice():
    # Corrective retrieval assesses the merged passages again; the penalty must apply once.
    conflicting = _p("In S/4HANA 1909 the posting area is configured in SPRO.", 0.8, chunk_id="old")
    first = assess_evidence("How does this work in S/4HANA 2023?", [conflicting], [], GOOD_CONF)
    second = assess_evidence("How does this work in S/4HANA 2023?", first.passages, [], GOOD_CONF)
    assert second.passages[0]["rerank_score"] == 0.8 * RELEASE_CONFLICT_PENALTY
    assert second.release_conflicts == ["old"]


# --- Stored release (Document.sap_release, attached by retrieval) wins over the passage text -------------------

_RELEASE_FREE = "The posting area is configured in SPRO under the contract accounts receivable settings."


def test_stored_release_conflict_flags_and_penalises_release_free_text():
    stale = _p(_RELEASE_FREE, 0.8, chunk_id="stored-old", sap_release="s4hana 2022")
    result = assess_evidence("How does this work in S/4HANA 2023?", [stale], [], GOOD_CONF)
    assert result.release_conflicts == ["stored-old"]
    assert result.passages[0]["release_conflict"] is True
    assert result.passages[0]["rerank_score"] == 0.8 * RELEASE_CONFLICT_PENALTY


def test_stored_release_matching_the_question_is_not_penalised():
    ok = _p(_RELEASE_FREE, 0.8, chunk_id="stored-ok", sap_release="s4hana 2023")
    result = assess_evidence("How does this work in S/4HANA 2023?", [ok], [], GOOD_CONF)
    assert result.release_conflicts == []
    assert "release_conflict" not in result.passages[0]
    assert result.passages[0]["rerank_score"] == 0.8


def test_missing_stored_release_falls_back_to_the_text_regex():
    conflicting = _p("In S/4HANA 1909 the posting area is configured in SPRO.", 0.8, chunk_id="old", sap_release=None)
    free = _p(_RELEASE_FREE, 0.7, chunk_id="free", sap_release=None)
    result = assess_evidence("How does this work in S/4HANA 2023?", [conflicting, free], [], GOOD_CONF)
    by_id = {p["chunk_id"]: p for p in result.passages}
    assert result.release_conflicts == ["old"]
    assert by_id["old"]["rerank_score"] == 0.8 * RELEASE_CONFLICT_PENALTY
    assert "release_conflict" not in by_id["free"]
    assert by_id["free"]["rerank_score"] == 0.7


def test_stored_release_wins_over_a_conflicting_passing_mention_in_the_text():
    # The document is for 2023; the text only mentions 1909 in passing. No conflict.
    mentions_old = _p("This replaces the S/4HANA 1909 behaviour of the posting area.", 0.8,
                      chunk_id="passing", sap_release="s4hana 2023")
    result = assess_evidence("How does this work in S/4HANA 2023?", [mentions_old], [], GOOD_CONF)
    assert result.release_conflicts == []
    assert result.passages[0]["rerank_score"] == 0.8
