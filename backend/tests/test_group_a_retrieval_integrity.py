import uuid
import pytest
from unittest.mock import MagicMock

pytestmark = pytest.mark.usefixtures("baseline_dense_profile")


from backend.app.ingestion.task_queue import _fail_task_rows, TASK_FAILED
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.models.ingestion import IngestionStagedChunk, IngestionTask
from backend.app.services.context_packing_service import context_packing_service
from backend.app.services.embedding_service import embedding_service
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.query_terms import contains_exact_word
from backend.app.services.reranking_service import reranking_service
from backend.app.services.retrieval_service import RetrievalService
from backend.app.services.sap_technical_patterns import detect_sap_modules, extract_sap_identifiers


# ---------------------------------------------------------------------------
# Critical Fix: task_queue._fail_task_rows() data-loss protection
# ---------------------------------------------------------------------------

def test_fail_task_rows_preserves_previous_chunks_for_completed_document():
    doc_id = str(uuid.uuid4())
    task = IngestionTask(
        id=str(uuid.uuid4()),
        job_id=str(uuid.uuid4()),
        document_id=doc_id,
        status="running",
        previous_status="completed",
    )
    doc = Document(
        id=doc_id,
        filename="SAP_BRIM_CC.pdf",
        status="processing",
        vector_indexed=True,
    )

    db = MagicMock()
    db.get.return_value = doc
    staged_query = MagicMock()
    db.query.return_value = staged_query
    staged_query.filter.return_value = staged_query

    _fail_task_rows(db, task, "PERMANENT_FAILURE")

    assert task.status == TASK_FAILED
    assert task.error_code == "PERMANENT_FAILURE"
    assert doc.status == "completed"
    assert doc.stage == "Indexed"
    assert doc.vector_indexed is True
    assert doc.error_message is None
    # Only IngestionStagedChunk should be queried/deleted; DocumentChunk must NOT be deleted.
    queried_models = [call.args[0] for call in db.query.call_args_list]
    assert IngestionStagedChunk in queried_models
    assert DocumentChunk not in queried_models


def test_fail_task_rows_deletes_chunks_for_first_time_document():
    doc_id = str(uuid.uuid4())
    task = IngestionTask(
        id=str(uuid.uuid4()),
        job_id=str(uuid.uuid4()),
        document_id=doc_id,
        status="running",
        previous_status="pending",
    )
    doc = Document(
        id=doc_id,
        filename="New_Doc.pdf",
        status="processing",
        vector_indexed=False,
    )

    db = MagicMock()
    db.get.return_value = doc
    q = MagicMock()
    db.query.return_value = q
    q.filter.return_value = q

    _fail_task_rows(db, task, "PARSE_ERROR")

    assert task.status == TASK_FAILED
    assert doc.status == "failed"
    assert doc.vector_indexed is False
    queried_models = [call.args[0] for call in db.query.call_args_list]
    assert IngestionStagedChunk in queried_models
    assert DocumentChunk in queried_models


# ---------------------------------------------------------------------------
# Issue #1: Unified SAP T-code and technical identifier detection
# ---------------------------------------------------------------------------

def test_unified_sap_identifier_detection_across_services():
    text = (
        "Run FPE1, FPCJ, CAA3, FP06, ME21N, or /1FE/BIT_CREATE; "
        "check DFKKOP, FKKBIX_BIT_MON, and KNB1-SPERR. Ignore 2020, B2B, HTTP400, P95, S4H, IFRS15."
    )
    ids = set(extract_sap_identifiers(text))
    for expected in ("fpe1", "fpcj", "caa3", "fp06", "me21n", "/1fe/bit_create", "dfkkop", "fkkbix_bit_mon", "knb1-sperr"):
        assert expected in ids, f"Missing expected identifier {expected}"
    for excluded in ("2020", "b2b", "http400", "p95", "s4h", "ifrs15"):
        assert excluded not in ids, f"False positive identifier {excluded}"

    ret_ids = set(RetrievalService.extract_technical_identifiers(text))
    ev_ids = set(evidence_selection_service._extract_technical_identifiers(text))
    assert {"fpe1", "fpcj", "/1fe/bit_create", "dfkkop"}.issubset(ret_ids)
    assert {"fpe1", "fpcj", "/1fe/bit_create", "dfkkop"}.issubset(ev_ids)


# ---------------------------------------------------------------------------
# Issue #6: Accurate exact-word matching
# ---------------------------------------------------------------------------

def test_exact_word_matching_rejects_substring_false_positives():
    text = "this account has specific access to debit and credit items"
    assert not contains_exact_word(text, "cc")
    assert not contains_exact_word(text, "ci")
    assert not contains_exact_word(text, "bit")
    assert contains_exact_word(text, "account")

    # Filename underscore normalization still detects module acronym CC
    assert "CC" in detect_sap_modules("SAP_BRIM_CC_RAG_Knowledge_Base.pdf")

    # Confidence scoring should not treat "account" as "cc" domain alignment or "bit" in "debit"
    conf = evidence_selection_service.compute_internal_confidence(
        "What is CC bit?",
        [{
            "chunk_id": "c1",
            "document_name": "Generic_Account_Manual.pdf",
            "section": "Debit Access",
            "chunk_text": "This account has access to debit entries.",
            "score": 0.70,
        }],
    )
    assert conf["signals"]["term_coverage"] == 0.0
    assert conf["signals"]["domain_alignment"] == 0.0


# ---------------------------------------------------------------------------
# Issue #2: Module-aware retrieval ranking
# ---------------------------------------------------------------------------

def test_module_aware_ranking_in_retrieval_and_reranking(monkeypatch):
    from backend.app.config import settings
    dim = settings.EMBEDDING_DIM
    vec = [1.0] + [0.0] * (dim - 1)
    monkeypatch.setattr(embedding_service, "embed_text", lambda q: list(vec))

    service = RetrievalService()
    c_other = MagicMock(
        id="c_other",
        document_id="d1",
        document_name="SAP_BRIM_FICA_Guide.pdf",
        page_number=1,
        section="FI-CA Overview",
        chunk_text="Configure rating logic and billing rules for FI-CA open item dunning.",
        embedding=vec,
        embedding_model=embedding_service.embedding_model,
        embedding_version=embedding_service.embedding_version,
        insertion_order=1,
    )
    c_cc = MagicMock(
        id="c_cc",
        document_id="d2",
        document_name="SAP_BRIM_CC_Guide.pdf",
        page_number=2,
        section="Convergent Charging Rating",
        chunk_text="Configure rating logic and billing rules for enterprise price tables.",
        embedding=vec,
        embedding_model=embedding_service.embedding_model,
        embedding_version=embedding_service.embedding_version,
        insertion_order=2,
    )

    doc_rows = [("d1", None), ("d2", None)]
    tier_rows = [("d1", "official_sap"), ("d2", "official_sap")]
    rel_rows = [("d1", "2023"), ("d2", "2023")]

    db = MagicMock()
    db.query.side_effect = [
        MagicMock(count=lambda: 2),
        MagicMock(scalar=lambda: 2),
        MagicMock(scalar=lambda: None),  # newest knowledge version
        MagicMock(order_by=lambda *a: MagicMock(all=lambda: [c_other, c_cc])),
        MagicMock(all=lambda: doc_rows),
        MagicMock(filter=lambda *a: MagicMock(all=lambda: [])),  # unpublished documents
        MagicMock(all=lambda: tier_rows),
        MagicMock(all=lambda: rel_rows),
    ]

    results = service.hybrid_search(db, "Convergent Charging rating logic", top_k=2)
    assert len(results) == 2
    assert results[0]["chunk_id"] == "c_cc"
    assert results[0]["module"] == "CC"

    reranked, _, _ = reranking_service.rerank_kb(
        "Convergent Charging rating logic",
        [
            {"chunk_id": "c_other", "document_name": "SAP_BRIM_FICA_Guide.pdf", "section": "FI-CA", "chunk_text": "Rating logic.", "score": 0.70},
            {"chunk_id": "c_cc", "document_name": "SAP_BRIM_CC_Guide.pdf", "section": "CC", "chunk_text": "Rating logic.", "score": 0.70},
        ],
        top_n=2,
    )
    assert reranked[0]["chunk_id"] == "c_cc"


# ---------------------------------------------------------------------------
# Issue #7: Preserve SAP release, document and source metadata
# ---------------------------------------------------------------------------

def test_metadata_preserved_across_normalization_and_packing():
    raw_chunk = {
        "chunk_id": "ch-1",
        "document_id": "doc-42",
        "document_name": "SAP_BRIM_CC_2023.pdf",
        "provenance_tier": "official_sap",
        "sap_release": "2023 FPS01",
        "source_type": "knowledge_base",
        "page_number": 5,
        "section": "Charge Plan",
        "chunk_text": "Convergent Charging uses charge plans for rating.",
        "score": 0.85,
        "rerank_score": 0.88,
    }
    norm = evidence_selection_service.normalize_internal_chunk(raw_chunk)
    assert norm["document_id"] == "doc-42"
    assert norm["sap_release"] == "2023 FPS01"
    assert norm["provenance_tier"] == "official_sap"
    assert norm["source_type"] == "knowledge_base"

    packed = context_packing_service.pack_context("charge plan", [norm])
    assert len(packed.packed_chunks) == 1
    pc = packed.packed_chunks[0]
    assert pc.document_id == "doc-42"
    assert pc.sap_release == "2023 FPS01"
    assert pc.source_type == "knowledge_base"


# ---------------------------------------------------------------------------
# Issue #4: Remove duplicate evidence without removing distinct useful chunks
# ---------------------------------------------------------------------------

def test_dedup_preserves_distinct_tcodes_releases_and_shared_headers():
    # Shared 80-char header prefix must not cause distinct chunks to be dropped in evidence selection
    shared_header = "SAP S/4HANA Convergent Invoicing Administration Guide - Chapter 4 Configuration: "
    c1 = {
        "chunk_id": "c1",
        "document_name": "SAP_CI_2021.pdf",
        "sap_release": "2021",
        "chunk_text": shared_header + "Use transaction FP06 to clear open items on the contract account.",
        "score": 0.85,
    }
    c2 = {
        "chunk_id": "c2",
        "document_name": "SAP_CI_2023.pdf",
        "sap_release": "2023",
        "chunk_text": shared_header + "Use transaction FP08 to reverse a cleared FI-CA document.",
        "score": 0.84,
    }
    # Context packing must keep both because they differ in SAP release and T-code (FP06 vs FP08)
    packed = context_packing_service.pack_context("clearing and reversal", [c1, c2])
    assert len(packed.packed_chunks) == 2

    # Evidence selection combined set must keep both distinct chunks even with identical 80-char prefix
    sel = evidence_selection_service.select_strongest_evidence(
        "FP06 and FP08",
        [c1, c2],
        [{"title": "SAP Help", "domain": "help.sap.com", "chunk_text": "FP06 clearing and FP08 reversal.", "score": 0.8}],
        {"confidence": 0.5, "should_trigger_tavily": True},
    )
    texts = " ".join(p["chunk_text"] for p in sel["selected_passages"])
    assert "FP06" in texts and "FP08" in texts
