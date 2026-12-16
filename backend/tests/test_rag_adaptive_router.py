from unittest.mock import MagicMock, patch

import pytest

from backend.app.config import settings
from backend.app.services.query_router import QueryRoute, QueryRoutingDecision
from backend.app.services.rag_service import RAGService, rag_service
from backend.app.services.rag_stages.adaptive_router import (
    RetrievalMode,
    choose_mode,
    plan_extra_hop,
    simple_has_evidence,
)
from backend.app.services.rag_stages.trace import StageTrace
from backend.app.services.reranking_service import reranking_service
from backend.tests.offline_rag import KB_ROWS, offline_rag

SIMPLE_QUESTION = "What is Convergent Invoicing?"
GROUPS = frozenset({"g1"})
ASPECTS = [
    "How does Convergent Invoicing post documents to FI-CA",
    "How are failed billing runs restarted",
]
IDENTIFIER_TEXT = "Check DFKKOP, DFKKKO, ERDK, BUT000 and VKONT after the run; also FP04 and FPE1 monitor it."


# --- choose_mode / plan_extra_hop -------------------------------------------------------------


@pytest.mark.parametrize("route, aspects, expected", [
    (QueryRoute.SIMPLE_SAP, ["What is CI?"], RetrievalMode.LIGHTWEIGHT),
    (QueryRoute.SIMPLE_SAP, ["a" * 10, "b" * 10], RetrievalMode.LIGHTWEIGHT),
    (QueryRoute.COMPLEX_SAP, ["one part"], RetrievalMode.HYBRID),
    (QueryRoute.COMPLEX_SAP, ["part one here", "part two here"], RetrievalMode.MULTI_HOP),
    (QueryRoute.COMPLEX_SAP, ["How to run FPE1 for DFKKOP"], RetrievalMode.HYBRID),
    (QueryRoute.MIXED_QUERY, ["one part"], RetrievalMode.HYBRID),
    (QueryRoute.GENERAL, [], RetrievalMode.HYBRID),
])
def test_choose_mode_table(route, aspects, expected):
    assert choose_mode(route, aspects) is expected


def _passage(text, chunk_id="c"):
    return {"chunk_id": chunk_id, "chunk_text": text, "score": 0.8, "rerank_score": 0.8}


def test_plan_extra_hop_caps_and_dedupes():
    passages = [_passage(IDENTIFIER_TEXT)]
    queries = plan_extra_hop("billing run recovery", passages, set(), 3)
    assert len(queries) == 3
    assert all(q.endswith(" billing run recovery") for q in queries)
    assert len({q.split(" ", 1)[0] for q in queries}) == 3

    first = queries[0].split(" ", 1)[0]
    again = plan_extra_hop("billing run recovery", passages, {first}, 10)
    assert first not in {q.split(" ", 1)[0] for q in again}

    # An identifier already in the aspect is not worth a follow-up.
    assert not any(q.startswith("dfkkop ") for q in plan_extra_hop("what is DFKKOP", passages, set(), 10))

    assert plan_extra_hop("billing run recovery", [_passage("Nothing technical here.")], set(), 3) == []
    assert plan_extra_hop("billing run recovery", passages, set(), 0) == []


# --- bounded hop inside _retrieve_aspect_evidence ----------------------------------------------


@pytest.fixture
def hop_env(monkeypatch):
    service = RAGService()
    calls = []

    def retrieve(_db, query, top_k=None, allowed_groups=None):
        calls.append({"query": query, "groups": allowed_groups})
        return [_passage(IDENTIFIER_TEXT, chunk_id=f"row-{len(calls)}")]

    def rerank(_query, rows, top_n=4):
        return [dict(r) for r in rows][:top_n], 0.8, True

    monkeypatch.setattr(RAGService, "split_question_aspects", staticmethod(lambda q: list(ASPECTS)))
    monkeypatch.setattr(service.retrieval, "retrieve", retrieve)
    monkeypatch.setattr(reranking_service, "rerank_kb", rerank)
    monkeypatch.setattr(settings, "RAG_MAX_EXTRA_HOPS", 1)
    monkeypatch.setattr(settings, "RAG_MAX_HOP_QUERIES", 3)
    return service, calls


def test_extra_hop_passes_allowed_groups(hop_env):
    service, calls = hop_env
    trace = StageTrace(optional_budget_ms=3000)
    service._retrieve_aspect_evidence(
        None, "q", 5, allowed_groups=GROUPS, mode=RetrievalMode.MULTI_HOP, trace=trace
    )
    assert len(calls) > len(ASPECTS)  # the hop ran
    assert all(call["groups"] == GROUPS for call in calls)
    assert trace.as_dict()["notes"]["hops"] == 1


def test_hop_skipped_when_budget_spent(hop_env):
    service, calls = hop_env
    trace = StageTrace(optional_budget_ms=0)
    service._retrieve_aspect_evidence(
        None, "q", 5, allowed_groups=GROUPS, mode=RetrievalMode.MULTI_HOP, trace=trace
    )
    assert len(calls) == len(ASPECTS)
    assert trace.as_dict()["notes"]["hops"] == 0


@pytest.mark.parametrize("rounds", [1, 2, 5])
def test_hop_queries_never_exceed_cap_with_many_identifiers(hop_env, monkeypatch, rounds):
    service, calls = hop_env
    monkeypatch.setattr(settings, "RAG_MAX_EXTRA_HOPS", rounds)
    trace = StageTrace(optional_budget_ms=3000)
    service._retrieve_aspect_evidence(
        None, "q", 5, allowed_groups=GROUPS, mode=RetrievalMode.MULTI_HOP, trace=trace
    )
    assert len(calls) <= len(ASPECTS) + settings.RAG_MAX_HOP_QUERIES
    assert len({c["query"] for c in calls}) == len(calls)  # never the same query twice


def test_no_hop_without_mode_or_trace(hop_env):
    service, calls = hop_env
    service._retrieve_aspect_evidence(None, "q", 5, allowed_groups=GROUPS)
    service._retrieve_aspect_evidence(None, "q", 5, allowed_groups=GROUPS, mode=RetrievalMode.MULTI_HOP)
    assert len(calls) == 2 * len(ASPECTS)


def _scored_hop_service(monkeypatch, first_round, follow_up):
    """first_round / follow_up: (chunk_id, rerank score) rows for the part queries and for the hop's queries."""
    service = RAGService()

    def retrieve(_db, query, top_k=None, allowed_groups=None):
        rows = first_round if query in ASPECTS else follow_up
        return [dict(_passage(IDENTIFIER_TEXT, chunk_id=cid), score=score, rerank_score=score) for cid, score in rows]

    def rerank(_query, rows, top_n=4):
        ranked = sorted((dict(r) for r in rows), key=lambda r: -r["rerank_score"])[:top_n]
        return ranked, ranked[0]["rerank_score"] if ranked else 0.0, True

    monkeypatch.setattr(RAGService, "split_question_aspects", staticmethod(lambda q: list(ASPECTS)))
    monkeypatch.setattr(service.retrieval, "retrieve", retrieve)
    monkeypatch.setattr(reranking_service, "rerank_kb", rerank)
    monkeypatch.setattr(settings, "RAG_MAX_EXTRA_HOPS", 1)
    monkeypatch.setattr(settings, "RAG_MAX_HOP_QUERIES", 3)
    kept, _, _ = service._retrieve_aspect_evidence(
        None, "q", 5, mode=RetrievalMode.MULTI_HOP, trace=StageTrace(optional_budget_ms=3000)
    )
    return kept


def test_hop_passages_never_outrank_the_first_round(monkeypatch):
    """A follow-up ("<identifier> <part>") earns identifier bonuses, so its scores are not comparable with the
    question's. They used to push the passage documenting the asked transaction out of the evidence, and the
    transaction guard then removed the correct T-code from the answer."""
    kept = _scored_hop_service(
        monkeypatch,
        first_round=[("first-a", 0.85), ("first-b", 0.82), ("answer", 0.81)],
        follow_up=[("hop-1", 1.0), ("hop-2", 0.92), ("hop-3", 0.91)],
    )
    ids = [p["chunk_id"] for p in kept]
    assert ids[:3] == ["first-a", "first-b", "answer"]
    assert {"hop-1", "hop-2", "hop-3"} <= set(ids)   # the hop still adds its passages
    scores = [p["rerank_score"] for p in kept]
    assert scores == sorted(scores, reverse=True)    # later stages sort and slice by this score


def test_hop_does_not_rescore_a_first_round_passage(monkeypatch):
    kept = _scored_hop_service(
        monkeypatch, first_round=[("best", 0.8), ("shared", 0.5)], follow_up=[("shared", 0.9)])
    assert [(p["chunk_id"], p["rerank_score"]) for p in kept] == [("best", 0.8), ("shared", 0.5)]


def test_lightweight_mode_retrieves_once_with_small_top_k(monkeypatch):
    service = RAGService()
    seen = {}

    def retrieve(_db, query, top_k=None, allowed_groups=None):
        seen.setdefault("calls", []).append((query, top_k, allowed_groups))
        return [_passage("Convergent Invoicing bills usage.", "x")]

    def rerank(_query, rows, top_n=4):
        seen["top_n"] = top_n
        return rows, 0.8, True

    monkeypatch.setattr(service.retrieval, "retrieve", retrieve)
    monkeypatch.setattr(reranking_service, "rerank_kb", rerank)
    monkeypatch.setattr(settings, "RAG_LIGHTWEIGHT_TOP_K", 10)
    monkeypatch.setattr(settings, "TOP_K", 25)

    rows, _, aspect_results = service._retrieve_aspect_evidence(
        None, SIMPLE_QUESTION, 25, allowed_groups=GROUPS, mode=RetrievalMode.LIGHTWEIGHT
    )
    assert seen["calls"] == [(SIMPLE_QUESTION, 10, GROUPS)]
    assert seen["top_n"] == 3
    assert len(aspect_results) == 1 and rows


# --- simple_has_evidence ------------------------------------------------------------------------


def test_simple_has_evidence_uses_lightweight_top_k_and_threshold(monkeypatch):
    monkeypatch.setattr(settings, "RAG_LIGHTWEIGHT_TOP_K", 10)
    monkeypatch.setattr(settings, "INTERNAL_EVIDENCE_THRESHOLD", 0.7)
    seen = {}

    def retrieve(db, query, top_k=None, allowed_groups=None):
        seen["retrieve"] = (query, top_k, allowed_groups)
        return [_passage("text")]

    def rerank(query, rows, top_n=4):
        seen["top_n"] = top_n
        return rows, 0.9, True

    assert simple_has_evidence(retrieve, rerank, lambda q, rows: {"confidence": 0.7}, None, "q", GROUPS) is True
    assert seen == {"retrieve": ("q", 10, GROUPS), "top_n": 3}
    assert simple_has_evidence(retrieve, rerank, lambda q, rows: {"confidence": 0.69}, None, "q", GROUPS) is False
    assert simple_has_evidence(lambda *a, **k: [], rerank, lambda q, rows: {"confidence": 1.0}, None, "q", GROUPS) is False

    def boom(*a, **k):
        raise RuntimeError("db down")

    assert simple_has_evidence(boom, rerank, lambda q, rows: {"confidence": 1.0}, None, "q", GROUPS) is False


# --- fast paths through process_query / stream_query --------------------------------------------


def test_simple_question_with_evidence_retrieves_and_cites(rag_stages_on):
    with patch.object(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", True), offline_rag() as calls:
        result = rag_service.process_query(db=MagicMock(), query=SIMPLE_QUESTION)
    assert calls["retrieve"] >= 1
    assert calls["generate"] == 1
    assert result["citations"]
    assert result["diagnostics"]["stage_trace"]["notes"]["route_mode"] == "lightweight"


def test_simple_question_without_evidence_keeps_direct_answer(rag_stages_on):
    # Legacy flag on, evidence policy off: a probe miss still gets the retrieval-free reply. With the policy on a
    # miss runs the full pipeline instead (test_probe_miss_policy_on_runs_the_full_pipeline_...).
    with patch.object(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", True), \
            patch.object(settings, "THIN_EVIDENCE_POLICY_ENABLED", False), offline_rag(rows=[]) as calls, \
            patch("backend.app.services.rag_service.llm_service.generate_simple_sap_reply", return_value="Direct answer."):
        result = rag_service.process_query(db=MagicMock(), query=SIMPLE_QUESTION)
    assert result["source_type"] == "direct_llm"
    assert result["answer"] == "Direct answer."
    assert calls["generate"] == 0


def test_simple_question_stays_direct_with_flag_off():
    with patch.object(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", True), offline_rag() as calls, \
            patch("backend.app.services.rag_service.llm_service.generate_simple_sap_reply", return_value="Direct answer."):
        result = rag_service.process_query(db=MagicMock(), query=SIMPLE_QUESTION)
    assert calls["retrieve"] == 0
    assert result["source_type"] == "direct_llm"


def test_probe_and_pipeline_share_query_top_k_and_groups(rag_stages_on):
    seen = []

    def spy(db, q, top_k=None, **kwargs):
        seen.append((q, top_k, kwargs.get("allowed_groups")))
        return [dict(r) for r in KB_ROWS]

    with patch.object(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", True), offline_rag(), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=spy):
        result = rag_service.process_query(db=MagicMock(), query=SIMPLE_QUESTION)
    assert result["citations"]
    assert len(seen) == 2 and seen[0] == seen[1]  # one cache key, so hybrid_search's cache serves the second call
    assert seen[0][1] == settings.RAG_LIGHTWEIGHT_TOP_K


def test_attachments_never_take_the_lightweight_path(rag_stages_on):
    attachments = [{"name": "a.txt", "text": "Convergent Invoicing notes."}]
    with patch.object(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", True), offline_rag(),             patch("backend.app.services.rag_service.llm_service.generate_simple_sap_reply", return_value="Direct.") as direct:
        result = rag_service.process_query(db=MagicMock(), query=SIMPLE_QUESTION, attachments=attachments)
    direct.assert_not_called()
    assert result["diagnostics"]["stage_trace"]["notes"]["route_mode"] == "hybrid"


def test_decision_has_no_retrieval_mode_by_default():
    decision = QueryRoutingDecision(
        route=QueryRoute.SIMPLE_SAP, reason="t", cleaned_query=SIMPLE_QUESTION, requires_retrieval=False
    )
    assert decision.retrieval_mode is None


def test_simple_question_with_probe_miss_keeps_full_retrieval(rag_stages_on):
    # Legacy flag off, probe finds nothing: the router must not shrink the retrieval of the full pipeline.
    # (A probe hit now selects lightweight retrieval with the flag off: Task 5, an intentional default change.)
    with patch.object(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", False), offline_rag(rows=[]):
        result = rag_service.process_query(db=MagicMock(), query=SIMPLE_QUESTION)
    assert result["diagnostics"]["stage_trace"]["notes"]["route_mode"] == "hybrid"


def test_stream_query_simple_question_cites(rag_stages_on):
    with patch.object(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", True), offline_rag() as calls:
        events = list(rag_service.stream_query(db=MagicMock(), query=SIMPLE_QUESTION))
    assert events[-1]["type"] == "done"
    assert events[-1]["citations"]
    assert calls["retrieve"] >= 1
    assert calls["stream"] + calls["generate"] >= 1


# --- final review I1: the hop adds passages but never raises a question part's score -------------

# Two clear parts (split on "?"); both name Convergent Invoicing and the first FI-CA, which the passages cover,
# so no identifier or module is missing and no corrective follow-up runs.
TWO_PART_QUESTION = (
    "How do I configure the posting area for Convergent Invoicing to FI-CA step by step? "
    "How do I restart failed billing runs in Convergent Invoicing?"
)
RUN_ROW = {
    "chunk_id": "chunk-run-1", "document_id": "doc-2", "document_name": "SAP CI2.pdf",
    "source_type": "knowledge_base", "page_number": 40, "section": "Billing runs",
    "chunk_text": "Failed billing runs are restarted after the error is corrected; FPE1 shows the posted documents.",
    "snippet": "Failed billing runs are restarted after the error is corrected.", "score": 0.4,
}
HOP_ROW = {
    "chunk_id": "chunk-run-2", "document_id": "doc-2", "document_name": "SAP CI2.pdf",
    "source_type": "knowledge_base", "page_number": 41, "section": "Billing runs",
    "chunk_text": "FPE1 lists the documents posted by a restarted billing run.",
    "snippet": "FPE1 lists the documents posted by a restarted billing run.", "score": 0.9,
}


def _max_rerank_confidence(query, passages):
    """Pinned scoring that DOES see the hop's higher-scored passages; only the part scores can trigger the web."""
    top = max((float(p.get("rerank_score", p.get("score", 0.0)) or 0.0) for p in passages), default=0.0)
    return {"confidence": top, "should_trigger_tavily": False, "signals": {}, "reason": "stub"}


def _run_two_part_question(hops):
    """process_query for TWO_PART_QUESTION: the first part is strong (0.86), the second weak (0.3), and the hop's
    follow-up query for the second part ("fpe1 <part>") scores 0.95 because it carries the identifier.
    Returns (result, retrieval queries, per-part rows seen by the first confidence call, web-search mock)."""
    part_a, part_b = RAGService.split_question_aspects(TWO_PART_QUESTION)
    queries, parts = [], []

    def retrieve(_db, query, top_k=None, **kwargs):
        queries.append(query)
        if query == part_a:
            return [dict(r) for r in KB_ROWS]
        if query == part_b:
            return [dict(RUN_ROW)]
        return [dict(HOP_ROW)] if query.lower().startswith("fpe1 ") else []

    def rerank(query, rows, top_n=4):
        if not rows:
            return [], 0.0, False
        score = {part_a: 0.86, part_b: 0.3}.get(query, 0.95)
        return [dict(r, rerank_score=score) for r in rows][:top_n], score, score >= 0.5

    def spy(query, passages, aspect_results):
        parts.append([dict(row) for row in aspect_results])
        return RAGService._internal_confidence(query, passages, aspect_results)

    from backend.app.services.evidence_selection_service import evidence_selection_service

    with offline_rag(), \
            patch.object(settings, "REFERENCE_MODE_ENABLED", True), \
            patch.object(settings, "WEB_FALLBACK_ENABLED", True), \
            patch.object(settings, "AUTO_MULTI_SOURCE_FALLBACK", True), \
            patch.object(settings, "INTERNAL_EVIDENCE_THRESHOLD", 0.7), \
            patch.object(settings, "DOCUMENT_MATCH_THRESHOLD", 0.8), \
            patch.object(settings, "RAG_MAX_EXTRA_HOPS", hops), \
            patch.object(settings, "RAG_MAX_HOP_QUERIES", 3), \
            patch.object(settings, "RAG_OPTIONAL_STAGE_BUDGET_MS", 10_000), \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve), \
            patch("backend.app.services.rag_service.reranking_service.rerank_kb", side_effect=rerank), \
            patch.object(evidence_selection_service, "compute_internal_confidence", side_effect=_max_rerank_confidence), \
            patch.object(rag_service, "_internal_confidence", side_effect=spy), \
            patch("backend.app.services.rag_service.web_search_service.search_sap_authoritative",
                  return_value=[]) as web:
        result = rag_service.process_query(db=MagicMock(), query=TWO_PART_QUESTION)
    return result, queries, parts, web


def test_hop_never_raises_a_weak_part_score_or_switches_off_the_web_fallback(rag_stages_on):
    part_b = RAGService.split_question_aspects(TWO_PART_QUESTION)[1]
    hop, hop_queries, hop_parts, hop_web = _run_two_part_question(hops=1)
    plain, plain_queries, plain_parts, plain_web = _run_two_part_question(hops=0)

    # The hop really ran (multi-hop mode, one follow-up for the weak part) and added its passage.
    assert hop["route"] == QueryRoute.COMPLEX_SAP.value
    assert hop["diagnostics"]["stage_trace"]["notes"]["route_mode"] == "multi_hop"
    assert hop["diagnostics"]["stage_trace"]["notes"]["hops"] == 1
    assert [q for q in hop_queries if q.lower().startswith("fpe1 ")] == [f"fpe1 {part_b}"]
    assert not any(q.lower().startswith("fpe1 ") for q in plain_queries)
    weak_hop = next(row for row in hop_parts[0] if row["aspect"] == part_b)
    weak_plain = next(row for row in plain_parts[0] if row["aspect"] == part_b)
    assert weak_hop["evidence_count"] > weak_plain["evidence_count"]

    # The part keeps its first-round score; the document match and the confidence are what they are without the hop.
    assert weak_hop["score"] == weak_plain["score"] == 0.3
    assert hop["kb_score"] == plain["kb_score"] == 0.3
    assert hop["internal_evidence_confidence"] == plain["internal_evidence_confidence"] == 0.3
    # So the weak part still triggers the approved web search before generation, exactly as without the hop.
    hop_web.assert_called()
    plain_web.assert_called()
    assert hop["external_search_used"] is True and plain["external_search_used"] is True


# --- Task 5: the router selects the lightweight path on its own; a probe miss follows the evidence policy ----------
# Intentional default-behavior change (router on, legacy SIMPLE_SAP_FAST_PATH_ENABLED off). Verified here with the
# router on; the flag-off golden (router off) stays byte-identical in test_rag_flag_off_compat.py.

DIRECT_REPLY = "Direct answer without retrieval."
DIRECT_PATCH = "backend.app.services.rag_service.llm_service.generate_simple_sap_reply"
DIRECT_STREAM_PATCH = "backend.app.services.rag_service.llm_service.stream_simple_sap_reply"


@pytest.fixture
def routed(rag_stages_on, monkeypatch):
    """Router on, policy off, legacy flag off: the new default. Tests flip the flags they care about."""
    monkeypatch.setattr(settings, "THIN_EVIDENCE_POLICY_ENABLED", False)
    monkeypatch.setattr(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", False)
    monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", True)
    yield


def _decision(route=QueryRoute.SIMPLE_SAP):
    return QueryRoutingDecision(route=route, reason="t", cleaned_query=SIMPLE_QUESTION, requires_retrieval=False)


def _run_entry(entry, query=SIMPLE_QUESTION, **kwargs):
    """Runs process_query or stream_query and returns (final payload, direct-reply mocks)."""
    with patch(DIRECT_PATCH, return_value=DIRECT_REPLY) as direct, \
            patch(DIRECT_STREAM_PATCH, side_effect=lambda *a, **k: iter([DIRECT_REPLY])) as direct_stream:
        if entry == "process":
            payload = rag_service.process_query(db=MagicMock(), query=query, **kwargs)
        else:
            events = list(rag_service.stream_query(db=MagicMock(), query=query, **kwargs))
            assert events[-1]["type"] == "done"
            payload = events[-1]
    return payload, direct, direct_stream


def _direct_called(direct, direct_stream):
    return direct.called or direct_stream.called


ENTRIES = ["process", "stream"]


@pytest.mark.parametrize("entry", ENTRIES)
def test_probe_hit_uses_lightweight_retrieval_with_the_legacy_flag_off(routed, entry):
    with offline_rag() as calls:
        payload, direct, direct_stream = _run_entry(entry)
    assert not _direct_called(direct, direct_stream)
    assert payload["source_type"] != "direct_llm"
    assert payload["citations"]
    assert calls["retrieve"] >= 1
    if entry == "process":
        assert payload["diagnostics"]["stage_trace"]["notes"]["route_mode"] == "lightweight"


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("legacy_flag", [True, False])
def test_probe_miss_policy_on_runs_the_full_pipeline_and_never_the_direct_reply(routed, monkeypatch, entry, legacy_flag):
    from backend.app.services.rag_stages.thin_evidence import FREE_SOURCE_TYPES, INSUFFICIENT_SOURCE_TYPE

    monkeypatch.setattr(settings, "THIN_EVIDENCE_POLICY_ENABLED", True)
    monkeypatch.setattr(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", legacy_flag)
    with offline_rag(rows=[]) as calls:
        payload, direct, direct_stream = _run_entry(entry)
    assert not _direct_called(direct, direct_stream)
    assert calls["generate"] == 0 and calls["stream"] == 0  # nothing answered: no model call
    assert payload["source_type"] == INSUFFICIENT_SOURCE_TYPE
    assert payload["source_type"] in FREE_SOURCE_TYPES
    assert payload["citations"] == [] and payload["web_sources"] == []


@pytest.mark.parametrize("entry", ENTRIES)
def test_probe_miss_policy_off_legacy_flag_on_still_gives_the_direct_reply(routed, monkeypatch, entry):
    monkeypatch.setattr(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", True)
    with offline_rag(rows=[]) as calls:
        payload, direct, direct_stream = _run_entry(entry)
    assert _direct_called(direct, direct_stream)
    assert payload["source_type"] == "direct_llm"
    assert payload["answer"] == DIRECT_REPLY
    assert calls["generate"] == 0


@pytest.mark.parametrize("entry", ENTRIES)
def test_probe_miss_policy_off_legacy_flag_off_runs_the_full_pipeline(routed, entry):
    with offline_rag(rows=[]):
        payload, direct, direct_stream = _run_entry(entry)
    assert not _direct_called(direct, direct_stream)
    assert payload["source_type"] != "direct_llm"


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("legacy_flag", [True, False])
def test_router_off_keeps_todays_behavior(routed, monkeypatch, entry, legacy_flag):
    monkeypatch.setattr(settings, "ADAPTIVE_RAG_ROUTER_ENABLED", False)
    monkeypatch.setattr(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", legacy_flag)
    with offline_rag() as calls:
        payload, direct, direct_stream = _run_entry(entry)
    if legacy_flag:
        assert _direct_called(direct, direct_stream)
        assert payload["source_type"] == "direct_llm"
        assert calls["retrieve"] == 0  # no probe with the router off
    else:
        assert not _direct_called(direct, direct_stream)
        assert payload["citations"]
        assert calls["retrieve"] >= 1
        if entry == "process":  # the router is off: no route mode is chosen, the full path runs
            assert "route_mode" not in payload["diagnostics"]["stage_trace"]["notes"]


def test_router_off_matches_the_golden_scenarios():
    from backend.tests.test_rag_flag_off_compat import SCENARIOS, _load_golden, _run

    golden = _load_golden()
    for name in ("simple_sap_fast_path_off", "simple_sap_fast_path_on"):
        assert _run(SCENARIOS[name]) == golden[name]


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("legacy_flag", [True, False])
def test_attachments_skip_the_probe(routed, monkeypatch, entry, legacy_flag):
    monkeypatch.setattr(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", legacy_flag)
    attachments = [{"name": "a.txt", "text": "Convergent Invoicing notes."}]
    with offline_rag(), patch.object(RAGService, "_lightweight_has_evidence", return_value=True) as probe:
        payload, direct, direct_stream = _run_entry(entry, attachments=attachments)
    probe.assert_not_called()
    assert not _direct_called(direct, direct_stream)
    assert payload["source_type"] != "direct_llm"


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("legacy_flag", [True, False])
def test_probe_uses_the_callers_access_groups(routed, monkeypatch, entry, legacy_flag):
    from types import SimpleNamespace

    monkeypatch.setattr(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", legacy_flag)
    user = SimpleNamespace(id=None, groups=["g1"], is_admin=False)
    seen = []

    def spy(db, q, top_k=None, **kwargs):
        seen.append(kwargs.get("allowed_groups"))
        return [dict(r) for r in KB_ROWS]

    with offline_rag(), patch.object(rag_service.retrieval, "retrieve", side_effect=spy):
        _run_entry(entry, user=user)
    assert seen and all(groups == GROUPS for groups in seen)


# The decision helper itself: one place for both entry points.

@pytest.mark.parametrize("router, legacy, policy, hit, expected", [
    (True, False, False, True, False),
    (True, True, False, True, False),
    (True, False, True, True, False),
    (True, True, True, True, False),
    (True, False, False, False, False),
    (True, True, False, False, True),
    (True, False, True, False, False),
    (True, True, True, False, False),
    (False, True, False, False, True),
    (False, False, False, False, False),
    (False, True, True, False, True),
])
def test_simple_direct_reply_wanted_matrix(monkeypatch, router, legacy, policy, hit, expected):
    monkeypatch.setattr(settings, "ADAPTIVE_RAG_ROUTER_ENABLED", router)
    monkeypatch.setattr(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", legacy)
    monkeypatch.setattr(settings, "THIN_EVIDENCE_POLICY_ENABLED", policy)
    service = RAGService()
    decision = _decision()
    probes = []

    def probe(_db, routing_decision, query, groups):
        probes.append((query, groups))
        if hit:
            routing_decision.retrieval_mode = RetrievalMode.LIGHTWEIGHT.value
        return hit

    monkeypatch.setattr(service, "_lightweight_has_evidence", probe)
    assert service._simple_direct_reply_wanted(None, decision, "q", GROUPS, False) is expected
    assert len(probes) == (1 if router else 0)  # the router-off path never probes
    if router and hit:
        assert decision.retrieval_mode == RetrievalMode.LIGHTWEIGHT.value
    else:
        assert decision.retrieval_mode is None
    if probes:
        assert probes == [("q", GROUPS)]


@pytest.mark.parametrize("router", [True, False])
@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("route, attachments", [
    (QueryRoute.SIMPLE_SAP, True),
    (QueryRoute.COMPLEX_SAP, False),
    (QueryRoute.MIXED_QUERY, False),
    (QueryRoute.GENERAL, False),
])
def test_simple_direct_reply_wanted_is_false_for_attachments_and_other_routes(monkeypatch, router, legacy, route, attachments):
    monkeypatch.setattr(settings, "ADAPTIVE_RAG_ROUTER_ENABLED", router)
    monkeypatch.setattr(settings, "SIMPLE_SAP_FAST_PATH_ENABLED", legacy)
    service = RAGService()
    monkeypatch.setattr(service, "_lightweight_has_evidence", MagicMock(return_value=False))
    assert service._simple_direct_reply_wanted(None, _decision(route), "q", GROUPS, attachments) is False
    service._lightweight_has_evidence.assert_not_called()
