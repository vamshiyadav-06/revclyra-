import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.app.config import settings
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.rag_service import rag_service
from backend.app.services.rag_stages import corrective_retrieval
from backend.app.services.rag_stages.corrective_retrieval import corrective_queries, run_corrective_round
from backend.app.services.rag_stages.evidence_quality import EvidenceAssessment, MissingItem
from backend.app.services.rag_stages.trace import StageTrace
from backend.tests.offline_rag import KB_ROWS, RAG_QUESTION, offline_rag

LIMIT = 3


def _weak_confidence(query, passages):
    return {"confidence": 0.0, "should_trigger_tavily": True, "reason": "stub"}


def _confidence_by_evidence(query, passages):
    """Offline scoring depends on the local model; pin it: no passages is weak, any passage is strong."""
    if not passages:
        return _weak_confidence(query, passages)
    return {"confidence": max(0.9, settings.INTERNAL_EVIDENCE_THRESHOLD), "should_trigger_tavily": False,
            "reason": "stub"}


def _rows_for_follow_ups_only(calls):
    """Retrieval is deterministic per query (hybrid_search caches by the normalised query), so the fake answers by
    query, not by call count: the question itself finds nothing, a follow-up that differs from it finds the rows.
    RAG_QUESTION has one part, and its follow-ups are "<module> <question>" (CI and FI-CA are missing)."""
    def retrieve(db, q, top_k=None, **kwargs):
        calls.append({"query": q, "top_k": top_k, **kwargs})
        return [] if q == RAG_QUESTION else [dict(r) for r in KB_ROWS]
    return retrieve


# ---------- corrective_queries ----------

# A two-part question and the queries its first round issued (split_question_aspects splits on ";").
TWO_PART_QUERY = "How is the posting area configured; what does table DFKKOP store?"
TWO_PART_FIRST_ROUND = ["How is the posting area configured", "what does table DFKKOP store"]


def test_corrective_queries_deterministic_and_capped():
    query = TWO_PART_QUERY
    missing = [
        MissingItem("aspect", "what does table DFKKOP store"),  # its keyword variant comes after identifiers/modules
        MissingItem("identifier", "DFKKOP"),
        MissingItem("module", "FI-CA"),
        MissingItem("module", "Contract Accounting"),
        MissingItem("module", "Convergent Invoicing"),
    ]
    first = corrective_queries(query, missing, max_queries=3, first_round=TWO_PART_FIRST_ROUND)
    assert first == corrective_queries(query, list(missing), max_queries=3, first_round=TWO_PART_FIRST_ROUND)
    assert first == [f"DFKKOP {query}", f"FI-CA {query}", f"Contract Accounting {query}"]
    assert all(q != query and q not in TWO_PART_FIRST_ROUND for q in first)
    assert len(set(first)) == len(first)
    assert len(corrective_queries(query, missing, max_queries=1, first_round=TWO_PART_FIRST_ROUND)) == 1
    assert corrective_queries(query, missing, max_queries=0, first_round=TWO_PART_FIRST_ROUND) == []
    assert corrective_queries(query, [], max_queries=3, first_round=TWO_PART_FIRST_ROUND) == []


def test_corrective_queries_never_repeat_a_first_round_query():
    """Final review I3: asking a zero-passage part again with its own text repeats the first-round query exactly
    (hybrid_search normalises whitespace, so even its cache key matches) and can never add evidence. Since
    gap-closure Task 7 the uncovered part is asked as its keyword variant, which really differs."""
    query = TWO_PART_QUERY
    part = MissingItem("aspect", "what does table DFKKOP store")
    variant = "table DFKKOP store FI-CA"  # content terms plus the module detected from DFKKOP
    assert corrective_queries(query, [part], first_round=TWO_PART_FIRST_ROUND) == [variant]
    # A variant the first round already issued is never sent again (compared by _query_key).
    assert corrective_queries(query, [part], first_round=[*TWO_PART_FIRST_ROUND, " Table  dfkkop STORE fi-ca"]) == []
    # Equal after RetrievalService.preprocess_query (runs of spaces and tabs collapse, ends stripped).
    spaced = MissingItem("aspect", " what  does\ttable DFKKOP   store ")
    assert corrective_queries(query, [spaced], first_round=TWO_PART_FIRST_ROUND) == [variant]
    # A missing identifier still gets its "<identifier> <question>" follow-up, first, then the part's variant.
    with_identifier = [part, MissingItem("identifier", "DFKKOP")]
    assert corrective_queries(query, with_identifier, first_round=TWO_PART_FIRST_ROUND) == [
        f"DFKKOP {query}", variant]


def test_corrective_queries_never_equal_to_the_question():
    query = "What is a posting area"
    # Its keyword variant is a different query ("posting area"): sent. A question with no filler has none.
    assert corrective_queries(query, [MissingItem("aspect", query)]) == ["posting area"]
    assert corrective_queries("posting area", [MissingItem("aspect", "posting area")]) == []
    queries = corrective_queries(query, [MissingItem("aspect", query), MissingItem("identifier", "DFKKOP")])
    assert queries and all(q != query for q in queries)
    assert any("DFKKOP" in q for q in queries)


# ---------- run_corrective_round (unit) ----------

def _unit_round(retrieve, **overrides):
    def rerank(q, candidates, top_n=4):
        return [dict(c) for c in candidates][:top_n], 0.86, True

    assessment = EvidenceAssessment(passages=[], sufficient=False, missing=[MissingItem("module", "FI-CA")])
    args = dict(retrieve=retrieve, rerank=rerank, db=MagicMock(), query=RAG_QUESTION, assessment=assessment,
                passages=[], allowed_groups=frozenset({"g1"}), trace=StageTrace(optional_budget_ms=10_000))
    args.update(overrides)
    return run_corrective_round(**args)


def test_round_merges_by_chunk_and_tags_new_passages():
    existing = {"chunk_id": "chunk-ci-1", "chunk_text": "kept", "rerank_score": 0.5, "question_aspect": RAG_QUESTION}

    def retrieve(db, q, top_k=None, **kwargs):
        return [dict(r) for r in KB_ROWS]

    merged = _unit_round(retrieve, passages=[existing])
    by_id = {p["chunk_id"]: p for p in merged}
    assert set(by_id) == {"chunk-ci-1", "chunk-ci-2"}
    assert by_id["chunk-ci-2"]["corrective"] is True
    # The higher-scored copy wins, but it keeps the aspect the first retrieval gave it.
    assert by_id["chunk-ci-1"]["score"] == 0.86
    assert by_id["chunk-ci-1"]["question_aspect"] == RAG_QUESTION
    assert "corrective" in by_id["chunk-ci-1"]


def test_round_survives_a_failing_query():
    seen = []

    def retrieve(db, q, top_k=None, **kwargs):
        seen.append(q)
        if len(seen) == 1:
            raise RuntimeError("boom")
        return [dict(r) for r in KB_ROWS]

    merged = _unit_round(retrieve, assessment=EvidenceAssessment(
        passages=[], sufficient=False,
        missing=[MissingItem("module", "FI-CA"), MissingItem("module", "Contract Accounting")]))
    assert len(seen) == 2
    assert {p["chunk_id"] for p in merged} == {"chunk-ci-1", "chunk-ci-2"}


# ---------- pipeline ----------

def test_round_runs_once_and_is_capped(rag_stages_on):
    calls = []
    with offline_rag(), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=_rows_for_follow_ups_only(calls)):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    corrective_calls = calls[1:]
    assert 1 <= len(corrective_calls) <= LIMIT
    assert all(c["query"] != RAG_QUESTION for c in corrective_calls)
    assert len({c["query"] for c in calls}) == len(calls)  # no query is ever issued twice
    notes = result["diagnostics"]["stage_trace"]["notes"]
    assert notes["corrective_rounds"] == 1
    assert "corrective_skipped" not in notes
    assert "corrective" in result["diagnostics"]["stage_trace"]["stages_ms"]
    # No query text in the trace.
    assert RAG_QUESTION not in str(result["diagnostics"]["stage_trace"])


def test_retry_evidence_clears_web_trigger(rag_stages_on):
    """The offline reranker scores every query 0.86, so the first-round document match is already above
    DOCUMENT_MATCH_THRESHOLD; what the retry clears is the confidence part of the trigger (no passages -> weak,
    passages -> strong). Here the retry does not raise the document match itself (it is already 0.86; see
    test_retry_passages_scored_no_better_against_the_question_keep_the_score_and_the_web_fallback)."""
    calls = []
    with offline_rag(), \
            patch.object(settings, "WEB_FALLBACK_ENABLED", True), \
            patch.object(settings, "AUTO_MULTI_SOURCE_FALLBACK", True), \
            patch.object(evidence_selection_service, "compute_internal_confidence",
                         side_effect=_confidence_by_evidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=_rows_for_follow_ups_only(calls)), \
            patch("backend.app.services.rag_service.web_search_service.search_sap_authoritative",
                  return_value=[]) as web:
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert len(calls) >= 2
    web.assert_not_called()
    notes = result["diagnostics"]["stage_trace"]["notes"]
    assert notes["corrective_rounds"] == 1
    assert notes["evidence_sufficient"] is True


def test_without_retry_evidence_the_web_fallback_still_runs(rag_stages_on):
    """Control for the test above: when the round finds nothing, the web fallback behaves as before."""
    with offline_rag(), \
            patch.object(settings, "WEB_FALLBACK_ENABLED", True), \
            patch.object(settings, "AUTO_MULTI_SOURCE_FALLBACK", True), \
            patch.object(evidence_selection_service, "compute_internal_confidence",
                         side_effect=_confidence_by_evidence), \
            patch.object(rag_service.retrieval, "retrieve", return_value=[]), \
            patch("backend.app.services.rag_service.web_search_service.search_sap_authoritative",
                  return_value=[]) as web:
        rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    web.assert_called()


def test_corrective_retries_pass_allowed_groups(rag_stages_on):
    calls = []
    user = SimpleNamespace(id="u1", is_admin=False, groups=["g1"], role="user")
    with offline_rag(), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=_rows_for_follow_ups_only(calls)):
        rag_service.process_query(db=MagicMock(), query=RAG_QUESTION, user=user)
    assert len(calls) >= 2  # the first retrieval plus at least one corrective retry
    assert [c["allowed_groups"] for c in calls] == [frozenset({"g1"})] * len(calls)


def test_corrective_skipped_when_budget_spent(rag_stages_on):
    calls = []
    with offline_rag(), \
            patch.object(settings, "RAG_OPTIONAL_STAGE_BUDGET_MS", 0), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=_rows_for_follow_ups_only(calls)):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert len(calls) == 1
    notes = result["diagnostics"]["stage_trace"]["notes"]
    assert notes["corrective_skipped"] == "budget"
    assert "corrective_rounds" not in notes


def test_sufficient_evidence_makes_no_corrective_call(rag_stages_on):
    with offline_rag() as seen, \
            patch.object(evidence_selection_service, "compute_internal_confidence",
                         side_effect=_confidence_by_evidence):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert seen["retrieve"] == 1
    notes = result["diagnostics"]["stage_trace"]["notes"]
    assert "corrective_rounds" not in notes and "corrective_skipped" not in notes


def test_flag_off_makes_no_extra_retrieve_calls(rag_stages_on):
    calls = []
    with offline_rag(), \
            patch.object(settings, "CORRECTIVE_RETRIEVAL_ENABLED", False), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=_rows_for_follow_ups_only(calls)):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert len(calls) == 1
    notes = result["diagnostics"]["stage_trace"]["notes"]
    assert "corrective_rounds" not in notes and "corrective_skipped" not in notes
    assert "corrective" not in result["diagnostics"]["stage_trace"]["stages_ms"]


def test_no_corrective_round_without_evidence_assessment(rag_stages_on):
    calls = []
    with offline_rag(), \
            patch.object(settings, "EVIDENCE_QUALITY_ENABLED", False), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=_rows_for_follow_ups_only(calls)):
        rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert len(calls) == 1


# ---------- fix round 1: no work without a follow-up query; the budget can stop a round ----------

NO_FOLLOW_UP_QUESTION = "How do I handle late customer payments in SAP step by step?"


def test_weak_single_part_question_without_identifier_gets_one_keyword_followup(rag_stages_on):
    """An insufficient single-part question with no identifier or module used to have nothing to retry with.
    Since gap-closure Task 7 weak confidence alone yields ONE keyword follow-up (the variant of the question):
    one corrective stage and a second scoring pass over the merged passages."""
    confidence_calls = []

    def weak(query, passages):
        confidence_calls.append(len(passages))
        return _weak_confidence(query, passages)

    retrieve_calls = []

    def retrieve(db, q, top_k=None, **kwargs):
        retrieve_calls.append(q)
        return [dict(r) for r in KB_ROWS]

    with offline_rag(), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=weak), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve):
        result = rag_service.process_query(db=MagicMock(), query=NO_FOLLOW_UP_QUESTION)
    trace = result["diagnostics"]["stage_trace"]
    assert trace["notes"]["evidence_sufficient"] is False  # the assessment really was insufficient
    assert retrieve_calls == [NO_FOLLOW_UP_QUESTION, corrective_retrieval.keyword_variant(NO_FOLLOW_UP_QUESTION)]
    assert "corrective" in trace["stages_ms"]
    assert trace["notes"]["corrective_rounds"] == 1 and "corrective_skipped" not in trace["notes"]
    assert len(confidence_calls) == 2  # the second scoring pass runs over the merged passages


# No filler words: its keyword variant is the question itself, so there is nothing different to retry with.
BARE_QUESTION = "late customer payments"


def test_corrective_retrieval_returns_state_untouched_without_follow_up_queries():
    assessment = EvidenceAssessment(passages=[], sufficient=False, missing=[MissingItem("aspect", BARE_QUESTION)])
    passages = [{"chunk_id": "a", "chunk_text": "x", "rerank_score": 0.4, "question_aspect": BARE_QUESTION}]
    aspects = [{"aspect": BARE_QUESTION, "score": 0.4, "evidence_count": 1}]
    confidence = {"confidence": 0.1, "should_trigger_tavily": True}
    trace = StageTrace(optional_budget_ms=10_000)
    with patch.object(evidence_selection_service, "compute_internal_confidence") as scoring:
        out = rag_service._corrective_retrieval(
            MagicMock(), BARE_QUESTION, assessment, passages, aspects, confidence, 0.4, None, trace
        )
    scoring.assert_not_called()
    assert out[0] is passages and out[1] is assessment and out[2] is confidence and out[3] == 0.4
    assert trace.as_dict()["stages_ms"] == {} and trace.as_dict()["notes"] == {}


def test_budget_exhausted_partway_stops_the_round_and_records_the_stage():
    """Since the hard deadline (gap-closure Task 6, AC2) the round stops waiting for the first query when the
    10 ms budget ends: that query's late rows are dropped (before, the soft budget let the query finish and kept
    them) and no further query starts."""
    seen = []
    first_started = threading.Event()

    def slow_retrieve(db, q, top_k=None, **kwargs):
        seen.append(q)
        first_started.set()
        time.sleep(0.03)
        return [dict(r) for r in KB_ROWS]

    assessment = EvidenceAssessment(passages=[], sufficient=False, missing=[
        MissingItem("module", "FI-CA"), MissingItem("module", "Contract Accounting"),
        MissingItem("module", "Convergent Invoicing"),
    ])
    trace = StageTrace(optional_budget_ms=10)
    queried = set()
    merged = _unit_round(slow_retrieve, assessment=assessment, trace=trace, queried=queried)
    assert first_started.wait(5)
    assert len(seen) == 1  # the first query reached the deadline; the other two never ran
    assert queried == set(seen)
    assert "corrective" in trace.as_dict()["stages_ms"]
    assert trace.optional_budget_left() is False
    assert trace.as_dict()["notes"]["deadline_exceeded"] is True
    assert merged == []  # the late result is never merged


def test_pipeline_budget_spent_by_first_follow_up_query_stops_the_round(rag_stages_on):
    calls = []

    def retrieve(db, q, top_k=None, **kwargs):
        calls.append(q)
        if q == RAG_QUESTION:  # by query, like the real retrieval; the follow-ups differ from the question
            return []
        time.sleep(0.03)
        return [dict(r) for r in KB_ROWS]

    with offline_rag(), \
            patch.object(settings, "RAG_OPTIONAL_STAGE_BUDGET_MS", 10), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert len(calls) == 2  # the initial retrieval and ONE follow-up
    assert calls[1] != RAG_QUESTION
    trace = result["diagnostics"]["stage_trace"]
    assert trace["notes"]["corrective_rounds"] == 1
    assert "corrective" in trace["stages_ms"]


# ---------- final review: I3 (no first-round query repeated) and I1 (no part score raised) ----------

# Two clear parts; both name Convergent Invoicing and the first FI-CA, which KB_ROWS cover, so with KB_ROWS in
# the evidence no identifier or module is missing.
TWO_PART_QUESTION = (
    "How do I configure the posting area for Convergent Invoicing to FI-CA step by step? "
    "How do I restart failed billing runs in Convergent Invoicing?"
)


def _realistic_rerank(scores):
    """Like rerank_kb: nothing to rank scores 0.0; otherwise the score this query earns (default 0.95)."""
    def rerank(query, candidates, top_n=4):
        if not candidates:
            return [], 0.0, False
        score = scores.get(query, 0.95)
        return [dict(c, rerank_score=score) for c in candidates][:top_n], score, score >= 0.5
    return rerank


def test_zero_passage_part_is_not_requeried_with_its_own_text(rag_stages_on):
    """The second part finds nothing and the question names no identifier or module missing from the passages:
    a follow-up with the part's own text would be the first-round query again and is never sent. Since gap-closure
    Task 7 the round asks the keyword variant of the part instead, and, because the empty part also makes the
    confidence weak, the keyword variant of the question (two extra, different queries)."""
    part_a, part_b = rag_service.split_question_aspects(TWO_PART_QUESTION)
    queries = []

    def retrieve(db, q, top_k=None, **kwargs):
        queries.append(q)
        return [dict(r) for r in KB_ROWS] if q == part_a else []

    with offline_rag(), \
            patch.object(evidence_selection_service, "compute_internal_confidence",
                         side_effect=_confidence_by_evidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve), \
            patch("backend.app.services.rag_service.reranking_service.rerank_kb",
                  side_effect=_realistic_rerank({part_a: 0.86})):
        result = rag_service.process_query(db=MagicMock(), query=TWO_PART_QUESTION)
    trace = result["diagnostics"]["stage_trace"]
    assert trace["notes"]["route_mode"] == "multi_hop"
    assert trace["notes"]["evidence_sufficient"] is False  # the empty part keeps the evidence insufficient
    assert queries[:2] == [part_a, part_b]  # each part retrieved once in the first round
    assert queries[2:] == [  # then the part's variant and the question's variant, never part_b again
        corrective_retrieval.keyword_variant(part_b), corrective_retrieval.keyword_variant(TWO_PART_QUESTION)]
    assert queries.count(part_b) == 1 and len(set(queries)) == len(queries)
    assert trace["notes"]["corrective_rounds"] == 1


# One part, retrieved weakly; its passage names neither Convergent Invoicing nor FI-CA, so both modules of
# RAG_QUESTION are missing and the round asks "CI <question>" and "FI-CA <question>".
WEAK_ROW = {
    "chunk_id": "chunk-weak-1", "document_id": "doc-3", "document_name": "Posting notes.pdf",
    "source_type": "knowledge_base", "page_number": 3, "section": "Posting",
    "chunk_text": "Posting areas group account determination settings that are maintained in Customizing.",
    "snippet": "Posting areas group account determination settings.", "score": 0.4,
}


def _run_weak_single_part(corrective):
    """process_query for RAG_QUESTION: the question itself scores 0.3; a follow-up ("<module> <question>") finds
    KB_ROWS scored 0.95. Returns (result, retrieval queries, per-part rows seen by the LAST confidence call,
    web-search mock)."""
    queries, parts = [], []

    def retrieve(db, q, top_k=None, **kwargs):
        queries.append(q)
        return [dict(WEAK_ROW)] if q == RAG_QUESTION else [dict(r) for r in KB_ROWS]

    def spy(query, passages, aspect_results):
        parts.append([dict(row) for row in aspect_results])
        return type(rag_service)._internal_confidence(query, passages, aspect_results)

    middling = {"confidence": 0.5, "should_trigger_tavily": False, "signals": {}, "reason": "stub"}
    with offline_rag(), \
            patch.object(settings, "REFERENCE_MODE_ENABLED", True), \
            patch.object(settings, "CORRECTIVE_RETRIEVAL_ENABLED", corrective), \
            patch.object(settings, "WEB_FALLBACK_ENABLED", True), \
            patch.object(settings, "AUTO_MULTI_SOURCE_FALLBACK", True), \
            patch.object(settings, "INTERNAL_EVIDENCE_THRESHOLD", 0.7), \
            patch.object(settings, "DOCUMENT_MATCH_THRESHOLD", 0.8), \
            patch.object(settings, "RAG_OPTIONAL_STAGE_BUDGET_MS", 10_000), \
            patch.object(evidence_selection_service, "compute_internal_confidence",
                         side_effect=lambda q, p: dict(middling)), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve), \
            patch("backend.app.services.rag_service.reranking_service.rerank_kb",
                  side_effect=_realistic_rerank({RAG_QUESTION: 0.3})), \
            patch.object(rag_service, "_internal_confidence", side_effect=spy), \
            patch("backend.app.services.rag_service.web_search_service.search_sap_authoritative",
                  return_value=[]) as web:
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    return result, queries, parts[-1], web


def test_retry_passages_scored_no_better_against_the_question_keep_the_score_and_the_web_fallback(rag_stages_on):
    """A single-part question whose retry passages rank no better against the ORIGINAL question than the first
    round: the round adds passages, but the part score, the document match, the confidence and the web fallback stay
    as without the retry. (Renamed in the final fix wave: the old name, "...never_raises_a_part_score...", overstated
    it. Since Task 7 a single part, or an uncovered part, may rise to its own rerank score against the question
    (test_uncovered_part_score_rises_from_its_own_rerank_score); only a covered part of a multi-part question never
    rises.) The stub reranker scores by query alone; the real rerank_kb adds its boosts to each candidate's
    retrieval score, which was computed for the follow-up query, so there the follow-up's wording has a small,
    nonzero effect."""
    retried, retried_queries, retried_parts, retried_web = _run_weak_single_part(corrective=True)
    plain, plain_queries, plain_parts, plain_web = _run_weak_single_part(corrective=False)

    # The round really ran and added the follow-ups' higher-scored passages to the part.
    assert retried["diagnostics"]["stage_trace"]["notes"]["corrective_rounds"] == 1
    assert plain_queries == [RAG_QUESTION]
    assert retried_queries[0] == RAG_QUESTION and len(retried_queries) > 1
    assert all(q != RAG_QUESTION for q in retried_queries[1:])
    assert retried_parts[0]["evidence_count"] > plain_parts[0]["evidence_count"]

    # The follow-ups are identifier/module ones (and the question's keyword variant): their passages are reranked
    # against the ORIGINAL question, which scores 0.3 here, no better than the first round, so the part keeps its
    # first-round score, and the document match and confidence match the run without retry.
    assert retried_parts[0]["score"] == plain_parts[0]["score"] == 0.3
    assert retried["kb_score"] == plain["kb_score"] == 0.3
    assert retried["internal_evidence_confidence"] == plain["internal_evidence_confidence"]
    # So the weak first round still triggers the approved web search before generation.
    retried_web.assert_called()
    plain_web.assert_called()
    assert retried["external_search_used"] is True and plain["external_search_used"] is True


# ---------- gap-closure Task 7: the round also fires on weak confidence or an uncovered part ----------

WEAK_VARIANT = "handle late customer payments step"  # keyword variant of NO_FOLLOW_UP_QUESTION


def _strong_once_corrective(query, passages):
    """Weak until a corrective passage is part of the evidence, then strong (the retry 'worked')."""
    if any(p.get("corrective") for p in passages):
        return {"confidence": max(0.9, settings.INTERNAL_EVIDENCE_THRESHOLD), "should_trigger_tavily": False,
                "signals": {}, "reason": "stub"}
    return {"confidence": 0.0, "should_trigger_tavily": True, "signals": {}, "reason": "stub"}


def _recording_rerank(seen, score=0.8):
    def rerank(q, candidates, top_n=4):
        seen.append(q)
        return [dict(c, rerank_score=score) for c in candidates][:top_n], score, True
    return rerank


def test_keyword_variant_rules():
    variant = corrective_retrieval.keyword_variant
    assert variant(NO_FOLLOW_UP_QUESTION) == WEAK_VARIANT  # stop words, "SAP" and one-letter words dropped
    # Order and case kept, duplicates dropped (case-insensitively), then detected module names that are not terms.
    assert variant("posting area, posting AREA and area") == "posting area"
    assert variant("What does FI-CA do for Convergent Invoicing?") == "FI-CA Convergent Invoicing CI"
    assert variant("what is the") == "" and variant("") == "" and variant(None) == ""


def test_weak_confidence_alone_produces_a_keyword_followup(rag_stages_on):
    query = NO_FOLLOW_UP_QUESTION
    # Unit: nothing missing, so only weak confidence yields the variant of the question.
    assert corrective_queries(query, [], first_round=[query]) == []
    assert corrective_queries(query, [], first_round=[query], weak_confidence=True) == [WEAK_VARIANT]
    # Identifier/module follow-ups come first, then the question's variant.
    module = [MissingItem("module", "FI-CA")]
    assert corrective_queries(query, module, first_round=[query], weak_confidence=True) == [
        f"FI-CA {query}", WEAK_VARIANT]
    # Pipeline: a weak single-part question with no identifier or module sends exactly that variant.
    calls = []
    with offline_rag(), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=_rows_for_follow_ups_only(calls)):
        result = rag_service.process_query(db=MagicMock(), query=query)
    assert [c["query"] for c in calls] == [query, WEAK_VARIANT]
    assert result["diagnostics"]["stage_trace"]["notes"]["corrective_rounds"] == 1


def test_uncovered_part_produces_a_keyword_variant_of_that_part():
    query = TWO_PART_QUERY
    part = "what does table DFKKOP store"
    assert corrective_queries(query, [MissingItem("aspect", part)], first_round=TWO_PART_FIRST_ROUND) == [
        corrective_retrieval.keyword_variant(part)]
    # Part variants come after identifier/module follow-ups and before the question's variant, within the cap.
    missing = [MissingItem("aspect", part), MissingItem("module", "FI-CA")]
    assert corrective_queries(query, missing, first_round=TWO_PART_FIRST_ROUND, weak_confidence=True) == [
        f"FI-CA {query}", "table DFKKOP store FI-CA", corrective_retrieval.keyword_variant(query)]
    assert len(corrective_queries(query, missing, max_queries=2, first_round=TWO_PART_FIRST_ROUND,
                                  weak_confidence=True)) == 2


def test_followup_equal_to_a_first_round_query_is_never_sent():
    query = NO_FOLLOW_UP_QUESTION
    # Same key as the variant after whitespace and case folding (_query_key).
    issued = [query, "  HANDLE late  customer payments STEP "]
    assert corrective_queries(query, [], first_round=issued, weak_confidence=True) == []
    # The round itself sends nothing either: no retrieval, no stage.
    retrieve = MagicMock(return_value=[dict(r) for r in KB_ROWS])
    assessment = EvidenceAssessment(passages=[], sufficient=False, missing=[])
    trace = StageTrace(optional_budget_ms=10_000)
    merged = run_corrective_round(
        retrieve, _recording_rerank([]), MagicMock(), query, assessment, [], None, trace,
        first_round=issued, weak_confidence=True,
    )
    retrieve.assert_not_called()
    assert merged == [] and trace.as_dict()["stages_ms"] == {}


def test_followups_carry_the_callers_allowed_groups(rag_stages_on):
    user = SimpleNamespace(id="u1", is_admin=False, groups=["g1"], role="user")
    # Trigger 1: weak confidence alone.
    weak_calls = []
    with offline_rag(), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=_rows_for_follow_ups_only(weak_calls)):
        rag_service.process_query(db=MagicMock(), query=NO_FOLLOW_UP_QUESTION, user=user)
    assert [c["query"] for c in weak_calls][1:] == [WEAK_VARIANT]
    assert [c["allowed_groups"] for c in weak_calls] == [frozenset({"g1"})] * len(weak_calls)

    # Trigger 2: an uncovered question part.
    part_a, part_b = rag_service.split_question_aspects(TWO_PART_QUESTION)
    part_calls = []

    def retrieve(db, q, top_k=None, **kwargs):
        part_calls.append({"query": q, **kwargs})
        return [dict(r) for r in KB_ROWS] if q == part_a else []

    with offline_rag(), \
            patch.object(evidence_selection_service, "compute_internal_confidence",
                         side_effect=_confidence_by_evidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve), \
            patch("backend.app.services.rag_service.reranking_service.rerank_kb",
                  side_effect=_realistic_rerank({part_a: 0.86})):
        rag_service.process_query(db=MagicMock(), query=TWO_PART_QUESTION, user=user)
    assert [c["query"] for c in part_calls][2:] == [
        corrective_retrieval.keyword_variant(part_b), corrective_retrieval.keyword_variant(TWO_PART_QUESTION)]
    assert [c["allowed_groups"] for c in part_calls] == [frozenset({"g1"})] * len(part_calls)


def test_followup_is_reranked_against_the_original_question_not_the_followup():
    # Weak confidence: the variant is retrieved, but ranked against the question.
    retrieved, ranked_against = [], []

    def retrieve(db, q, top_k=None, **kwargs):
        retrieved.append(q)
        return [dict(r) for r in KB_ROWS]

    def run(query, missing, **kwargs):
        retrieved.clear()
        ranked_against.clear()
        assessment = EvidenceAssessment(passages=[], sufficient=False, missing=missing)
        run_corrective_round(retrieve, _recording_rerank(ranked_against), MagicMock(), query, assessment, [],
                             None, StageTrace(optional_budget_ms=10_000), **kwargs)

    run(NO_FOLLOW_UP_QUESTION, [], first_round=[NO_FOLLOW_UP_QUESTION], weak_confidence=True)
    assert retrieved == [WEAK_VARIANT] and ranked_against == [NO_FOLLOW_UP_QUESTION]
    # An uncovered part: ranked against the part's own text.
    part = "what does table DFKKOP store"
    run(TWO_PART_QUERY, [MissingItem("aspect", part)], first_round=TWO_PART_FIRST_ROUND)
    assert retrieved == ["table DFKKOP store FI-CA"] and ranked_against == [part]
    # An identifier/module follow-up: ranked against the question.
    run(RAG_QUESTION, [MissingItem("module", "FI-CA")], first_round=[RAG_QUESTION])
    assert retrieved == [f"FI-CA {RAG_QUESTION}"] and ranked_against == [RAG_QUESTION]


def test_pipeline_reranks_the_retry_against_the_question(rag_stages_on):
    retrieved, ranked_against = [], []

    def retrieve(db, q, top_k=None, **kwargs):
        retrieved.append(q)
        return [dict(r) for r in KB_ROWS]

    with offline_rag(), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve), \
            patch("backend.app.services.rag_service.reranking_service.rerank_kb",
                  side_effect=_recording_rerank(ranked_against, 0.86)):
        rag_service.process_query(db=MagicMock(), query=NO_FOLLOW_UP_QUESTION)
    assert retrieved == [NO_FOLLOW_UP_QUESTION, WEAK_VARIANT]
    assert ranked_against == [NO_FOLLOW_UP_QUESTION, NO_FOLLOW_UP_QUESTION]


def test_round_records_the_best_rerank_score_per_part():
    part_b = "what does table DFKKOP store"
    scores = iter([0.4, 0.7, 0.55])

    def rerank(q, candidates, top_n=4):
        score = next(scores)
        return [dict(c, rerank_score=score) for c in candidates][:top_n], score, True

    assessment = EvidenceAssessment(passages=[], sufficient=False, missing=[
        MissingItem("aspect", part_b), MissingItem("module", "FI-CA"), MissingItem("module", "Contract Accounting")])
    part_scores = {}
    run_corrective_round(
        lambda db, q, top_k=None, **kw: [dict(r) for r in KB_ROWS], rerank, MagicMock(), TWO_PART_QUERY, assessment,
        [], None, StageTrace(optional_budget_ms=10_000), first_round=TWO_PART_FIRST_ROUND, part_scores=part_scores,
    )
    # Two module follow-ups (0.4, 0.7) are scored against the question; the part's variant (0.55) against the part.
    assert part_scores == {TWO_PART_QUERY: 0.7, part_b: 0.55}


def test_uncovered_part_score_rises_from_its_own_rerank_score(rag_stages_on):
    part_a, part_b = rag_service.split_question_aspects(TWO_PART_QUESTION)
    variant = corrective_retrieval.keyword_variant(part_b)
    parts = []

    def retrieve(db, q, top_k=None, **kwargs):
        if q == part_a:
            return [dict(r) for r in KB_ROWS]
        # Chunks of their own: a chunk shared with another part stays tagged with the part that found it first.
        return [dict(r, chunk_id=f"restart-{r['chunk_id']}") for r in KB_ROWS] if q == variant else []

    def spy(query, passages, aspect_results):
        parts.append([dict(row) for row in aspect_results])
        return type(rag_service)._internal_confidence(query, passages, aspect_results)

    with offline_rag(), \
            patch.object(evidence_selection_service, "compute_internal_confidence",
                         side_effect=_confidence_by_evidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve), \
            patch("backend.app.services.rag_service.reranking_service.rerank_kb",
                  side_effect=_realistic_rerank({part_a: 0.86, part_b: 0.9})), \
            patch.object(rag_service, "_internal_confidence", side_effect=spy):
        result = rag_service.process_query(db=MagicMock(), query=TWO_PART_QUESTION)
    first, last = parts[0], parts[-1]
    assert (first[1]["score"], first[1]["evidence_count"]) == (0.0, 0)  # the part had nothing
    # Ranked against its own text (0.9), not against the variant (the stub would give 0.95).
    assert last[1]["score"] == 0.9 and last[1]["evidence_count"] > 0
    assert last[0]["score"] == first[0]["score"] == 0.86  # a covered part never changes
    assert result["kb_score"] == 0.86  # the document match is the weakest part


def _run_single_part(later_scores):
    """RAG_QUESTION retrieved weakly (0.3); the retry's rerank scores follow `later_scores`."""
    scores = iter([0.3, *later_scores])
    queries, parts = [], []

    def retrieve(db, q, top_k=None, **kwargs):
        queries.append(q)
        return [dict(WEAK_ROW)] if q == RAG_QUESTION else [dict(r) for r in KB_ROWS]

    def rerank(q, candidates, top_n=4):
        score = next(scores)
        return [dict(c, rerank_score=score) for c in candidates][:top_n], score, score >= 0.5

    def spy(query, passages, aspect_results):
        parts.append([dict(row) for row in aspect_results])
        return type(rag_service)._internal_confidence(query, passages, aspect_results)

    middling = {"confidence": 0.5, "should_trigger_tavily": False, "signals": {}, "reason": "stub"}
    with offline_rag(), \
            patch.object(settings, "REFERENCE_MODE_ENABLED", True), \
            patch.object(settings, "INTERNAL_EVIDENCE_THRESHOLD", 0.7), \
            patch.object(settings, "RAG_OPTIONAL_STAGE_BUDGET_MS", 10_000), \
            patch.object(evidence_selection_service, "compute_internal_confidence",
                         side_effect=lambda q, p: dict(middling)), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve), \
            patch("backend.app.services.rag_service.reranking_service.rerank_kb", side_effect=rerank), \
            patch.object(rag_service, "_internal_confidence", side_effect=spy):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    return result, parts[-1]


def test_single_part_document_match_is_the_better_of_first_round_and_best_rerank_against_the_question(
        rag_stages_on):
    risen, risen_parts = _run_single_part([0.75, 0.6, 0.5])
    assert risen["diagnostics"]["stage_trace"]["notes"]["corrective_rounds"] == 1
    assert risen["kb_score"] == 0.75 and risen_parts[0]["score"] == 0.75
    kept, kept_parts = _run_single_part([0.2, 0.1, 0.1])
    assert kept["kb_score"] == 0.3 and kept_parts[0]["score"] == 0.3  # never lowered


def test_confidence_is_recomputed_from_merged_passages_and_assessed_against_the_original_question(rag_stages_on):
    from backend.app.services.rag_stages.evidence_quality import assess_evidence as real_assess

    scored, assessed = [], []

    def confidence(query, passages):
        scored.append((query, [p.get("chunk_id") for p in passages]))
        return _strong_once_corrective(query, passages)

    def assess(query, passages, aspects, confidence_data):
        assessed.append(query)
        return real_assess(query, passages, aspects, confidence_data)

    def retrieve(db, q, top_k=None, **kwargs):
        return [dict(WEAK_ROW)] if q == NO_FOLLOW_UP_QUESTION else [dict(r) for r in KB_ROWS]

    with offline_rag(), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve), \
            patch("backend.app.services.rag_service.assess_evidence", side_effect=assess):
        result = rag_service.process_query(db=MagicMock(), query=NO_FOLLOW_UP_QUESTION)
    assert len(scored) == 2 and len(assessed) == 2
    assert scored[0] == (NO_FOLLOW_UP_QUESTION, ["chunk-weak-1"])
    last_query, last_ids = scored[-1]
    assert last_query == NO_FOLLOW_UP_QUESTION  # the original question, not the follow-up
    assert {"chunk-weak-1", "chunk-ci-1", "chunk-ci-2"} <= set(last_ids)  # the merged passages
    assert assessed[-1] == NO_FOLLOW_UP_QUESTION and assessed[0] == NO_FOLLOW_UP_QUESTION
    assert result["diagnostics"]["stage_trace"]["notes"]["evidence_sufficient"] is True


def test_at_most_one_round_and_three_queries(rag_stages_on):
    # Three follow-ups are possible (two modules and the question's variant); two rounds are allowed, yet the
    # three-query cap is spent in round one.
    calls = []

    def retrieve(db, q, top_k=None, **kwargs):
        calls.append(q)
        return []

    with offline_rag(), \
            patch.object(settings, "RAG_MAX_CORRECTIVE_ROUNDS", 2), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve):
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert 1 < len(calls) <= 1 + LIMIT
    assert len(set(calls)) == len(calls)
    assert result["diagnostics"]["stage_trace"]["notes"]["corrective_rounds"] == 1

    # One possible follow-up and a second round allowed: the variant is asked once, never again.
    again = []

    def retrieve_again(db, q, top_k=None, **kwargs):
        again.append(q)
        return []

    with offline_rag(), \
            patch.object(settings, "RAG_MAX_CORRECTIVE_ROUNDS", 2), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_weak_confidence), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve_again):
        rag_service.process_query(db=MagicMock(), query=NO_FOLLOW_UP_QUESTION)
    assert again == [NO_FOLLOW_UP_QUESTION, WEAK_VARIANT]


def test_sufficient_evidence_runs_no_round(rag_stages_on):
    with offline_rag() as seen, \
            patch.object(evidence_selection_service, "compute_internal_confidence",
                         side_effect=_confidence_by_evidence):
        result = rag_service.process_query(db=MagicMock(), query=TWO_PART_QUESTION)
    assert seen["retrieve"] == 2  # one retrieval per part, no follow-up
    notes = result["diagnostics"]["stage_trace"]["notes"]
    assert notes["evidence_sufficient"] is True
    assert "corrective_rounds" not in notes and "corrective_skipped" not in notes
    assert "corrective" not in result["diagnostics"]["stage_trace"]["stages_ms"]


def test_corrective_off_restores_todays_behavior(monkeypatch):
    """Task 7 changes the default routing only: with the corrective flag off (evidence assessment and trace on) the
    weak scenarios of the flag-off golden project exactly as the golden says and never send a follow-up."""
    from backend.tests.test_rag_flag_off_compat import SCENARIOS, _load_golden, _project

    monkeypatch.setattr(settings, "RAG_STAGE_TRACE_ENABLED", True)
    monkeypatch.setattr(settings, "EVIDENCE_QUALITY_ENABLED", True)
    assert settings.CORRECTIVE_RETRIEVAL_ENABLED is False
    golden = _load_golden()
    for name in ("no_passages", "off_topic_passages", "two_part_question"):
        scenario = SCENARIOS[name]
        with patch.multiple(settings, **scenario["overrides"]), offline_rag(**scenario["offline"]) as seen:
            result = rag_service.process_query(db=MagicMock(), query=scenario["query"])
        assert _project(result) == golden[name], name
        trace = result["diagnostics"]["stage_trace"]
        assert "corrective" not in trace["stages_ms"] and "corrective_rounds" not in trace["notes"], name
        assert seen["retrieve"] == len(rag_service.split_question_aspects(scenario["query"])), name
