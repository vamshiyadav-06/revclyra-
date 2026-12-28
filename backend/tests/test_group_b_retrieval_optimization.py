import json
import pytest
from unittest.mock import MagicMock

pytestmark = pytest.mark.usefixtures("baseline_dense_profile")

from backend.app.config import settings
from backend.app.services.context_packing_service import context_packing_service
from backend.app.services.embedding_service import embedding_service
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.rag_service import rag_service
from backend.app.services.rag_stages.trace import StageTrace
from backend.app.services.retrieval_service import RetrievalService
from backend.tests.offline_rag import RAG_QUESTION, offline_rag


# ---------------------------------------------------------------------------
# #5: Context packing & preventing relevant information truncation
# ---------------------------------------------------------------------------

def test_context_packing_skips_oversized_chunk_and_tracks_actual_covered_modules():
    # Budget allows chunk 1 (CC) + chunk 3 (CI), while chunk 2 (FI-CA) is oversized.
    c_cc = {
        "chunk_id": "cc-1",
        "document_name": "SAP_BRIM_CC_Guide.pdf",
        "sap_release": "2023",
        "page_number": 1,
        "chunk_text": "Convergent Charging charge plan rating.",
        "score": 0.90,
    }
    c_fica_huge = {
        "chunk_id": "fica-big",
        "document_name": "SAP_BRIM_FICA_Guide.pdf",
        "sap_release": "2023",
        "page_number": 2,
        "chunk_text": " ".join(["FI-CA open item clearing details"] * 120),
        "score": 0.88,
    }
    c_ci_small = {
        "chunk_id": "ci-small",
        "document_name": "SAP_BRIM_CI_Guide.pdf",
        "sap_release": "2023",
        "page_number": 3,
        "chunk_text": "Convergent Invoicing billable item BIT transfer.",
        "score": 0.82,
    }

    res = context_packing_service.pack_context(
        "How do CC, FI-CA, and CI work together?",
        [c_cc, c_fica_huge, c_ci_small],
        token_limit=80,
    )
    packed_ids = [c.chunk_id for c in res.packed_chunks]
    assert "cc-1" in packed_ids
    assert "ci-small" in packed_ids
    assert "fica-big" not in packed_ids
    assert set(res.covered_question_modules) == {"CC", "CI"}
    assert "FI-CA" in res.uncovered_question_modules


def test_context_packing_prioritizes_requested_identifier_chunks():
    c_generic = {
        "chunk_id": "gen-1",
        "document_name": "SAP_BRIM_FICA_Guide.pdf",
        "page_number": 1,
        "chunk_text": "FI-CA general contract accounting overview and posting concepts.",
        "score": 0.92,
    }
    c_tcode = {
        "chunk_id": "fp08-1",
        "document_name": "SAP_BRIM_FICA_Guide.pdf",
        "page_number": 2,
        "chunk_text": "Use transaction FP08 to reverse a cleared FI-CA document.",
        "score": 0.80,
    }
    res = context_packing_service.pack_context("What does FP08 do?", [c_generic, c_tcode], token_limit=28)
    assert [c.chunk_id for c in res.packed_chunks] == ["fp08-1"]


# ---------------------------------------------------------------------------
# #8: Evidence relevance and sufficiency validation
# ---------------------------------------------------------------------------

def test_evidence_validation_rejects_missing_tech_id_and_low_relevance():
    # Missing requested T-code FP08 must fail sufficiency despite generic word overlap
    missing_id_eval = evidence_selection_service.evaluate_evidence_set(
        "Explain FP08 reversal",
        [{
            "chunk_text": "Explain document reversal in general accounting.",
            "relevance_score": 0.72,
            "authority_tier": 1,
        }],
        "internal",
    )
    assert missing_id_eval["technical_id_match"] == 0.0
    assert missing_id_eval["sufficiency"] is False

    # Very low relevance score must fail sufficiency even if keywords & authority match
    low_rel_eval = evidence_selection_service.evaluate_evidence_set(
        "billing document",
        [{
            "chunk_text": "Billing document overview.",
            "relevance_score": 0.25,
            "authority_tier": 1,
        }],
        "internal",
    )
    assert low_rel_eval["sufficiency"] is False

    # Weak chunks should not get inflated consistency
    weak_conf = evidence_selection_service.compute_internal_confidence(
        "Convergent Charging",
        [
            {"chunk_id": "1", "document_name": "SAP_BRIM_CC.pdf", "chunk_text": "Convergent Charging", "score": 0.20},
            {"chunk_id": "2", "document_name": "SAP_BRIM_CC.pdf", "chunk_text": "Convergent Charging", "score": 0.20},
            {"chunk_id": "3", "document_name": "SAP_BRIM_CC.pdf", "chunk_text": "Convergent Charging", "score": 0.20},
        ],
    )
    assert weak_conf["signals"]["consistency"] < 0.4


# ---------------------------------------------------------------------------
# #3 & #10: Search-result reuse, embedding cache, and batch sequential search
# ---------------------------------------------------------------------------

def test_search_result_reuse_and_batch_sequential_optimization(monkeypatch):
    dim = settings.EMBEDDING_DIM
    vec_a = [1.0] + [0.0] * (dim - 1)
    vec_b = [0.0, 1.0] + [0.0] * (dim - 2)
    embed_calls = {"single": 0, "batch": 0}

    def fake_embed_text(q):
        embed_calls["single"] += 1
        return list(vec_a)

    def fake_embed_batch(qs, **_kw):
        embed_calls["batch"] += 1
        return [list(vec_a) if "fpe1" in q.lower() else list(vec_b) for q in qs]

    monkeypatch.setattr(embedding_service, "embed_text", fake_embed_text)
    monkeypatch.setattr(embedding_service, "embed_batch", fake_embed_batch)

    c1 = MagicMock(
        id="c1", document_id="d1", document_name="SAP_BRIM_FICA.pdf", page_number=1,
        section="FPE1", chunk_text="Use FPE1 to post an individual FI-CA document.",
        embedding=vec_a, embedding_model=embedding_service.embedding_model,
        embedding_version=embedding_service.embedding_version, insertion_order=1,
    )
    c2 = MagicMock(
        id="c2", document_id="d2", document_name="SAP_BRIM_CC.pdf", page_number=2,
        section="CC", chunk_text="Convergent Charging uses charge plans for rating.",
        embedding=vec_b, embedding_model=embedding_service.embedding_model,
        embedding_version=embedding_service.embedding_version, insertion_order=2,
    )
    db = MagicMock()
    db.query.side_effect = [
        MagicMock(count=lambda: 2),
        MagicMock(scalar=lambda: 2),
        MagicMock(scalar=lambda: None),  # newest knowledge version
        MagicMock(order_by=lambda *a: MagicMock(all=lambda: [c1, c2])),
        MagicMock(all=lambda: [("d1", None), ("d2", None)]),
        MagicMock(filter=lambda *a: MagicMock(all=lambda: [])),  # unpublished documents
        MagicMock(all=lambda: [("d1", "official_sap"), ("d2", "official_sap")]),
        MagicMock(all=lambda: [("d1", "2023"), ("d2", "2023")]),
    ]

    svc = RetrievalService()
    res_10 = svc.hybrid_search(db, "FPE1 posting", top_k=10)
    assert len(res_10) == 2
    assert embed_calls["single"] == 1
    assert svc.get_last_metrics()["cache_hit"] is False

    # #3: Smaller top_k for same query reuses cached results without re-embedding or DB queries
    res_1 = svc.hybrid_search(db, "FPE1 posting", top_k=1)
    assert len(res_1) == 1
    assert res_1[0]["chunk_id"] == "c1"
    assert embed_calls["single"] == 1
    assert svc.get_last_metrics()["cache_hit"] is True

    # #10: batch_hybrid_search reuses cached "FPE1 posting" and batch-embeds remaining misses
    batch_res = svc.batch_hybrid_search(db, ["FPE1 posting", "charge plans", "open items", "FPE1 posting"], top_k=2)
    assert len(batch_res) == 4
    assert batch_res[0][0]["chunk_id"] == "c1"
    assert batch_res[1][0]["chunk_id"] == "c2"
    assert embed_calls["single"] == 1  # single embed not called again
    assert embed_calls["batch"] == 1   # uncached queries embedded in one batch


# ---------------------------------------------------------------------------
# #11: Stage-wise performance monitoring
# ---------------------------------------------------------------------------

def test_stage_wise_performance_monitoring_in_trace_and_pipeline(rag_stages_on):
    trace = StageTrace()
    trace.record_ms("custom_stage", 12.345)
    d = trace.as_dict()
    assert d["stages_ms"]["custom_stage"] == 12.35
    assert d["total_ms"] == 12.35

    with offline_rag():
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    st = result["diagnostics"]["stage_trace"]
    assert {"retrieval", "evidence_selection", "generation", "verification"} <= set(st["stages_ms"])
    assert st["total_ms"] >= 0
    assert "Convergent Invoicing" not in json.dumps(st)
