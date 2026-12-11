from unittest.mock import MagicMock
import pytest

pytestmark = pytest.mark.usefixtures("baseline_dense_profile")

from backend.app.config import settings
from backend.app.services.embedding_service import embedding_service
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.grounding_service import grounding_service
from backend.app.services.rag_service import rag_service
from backend.app.services.reranking_service import reranking_service
from backend.app.services.retrieval_service import RetrievalService
from backend.app.services.sap_classifier import sap_classifier
from backend.app.services.sap_entity_service import sap_entity_service


def test_phase7_sap_scope_guardrail_verified_vs_unknown_and_out_of_scope():
    # All 5 required verified identifiers must be in SAP scope
    for q in (
        "What is FKKBIX_S used for?",
        "What is FKKINV_REV_S used for?",
        "How do I check account balance with FPL9?",
        "What is FPE1 used for?",
        "What is FPE3 used for?",
    ):
        allowed, _ = sap_classifier.classify(q)
        assert allowed is True, f"Valid SAP identifier query incorrectly rejected: {q}"

    # Unknown SAP-looking strings must NOT be auto-accepted as verified identifiers
    for bad in ("CITM01", "BITM01", "FKKBIXREP"):
        assert not sap_entity_service.is_known_sap_identifier(bad)
        allowed, _ = sap_classifier.classify(f"What is {bad}?")
        assert allowed is False, f"Unknown identifier {bad} should not be auto-accepted without SAP context"

    # Unrelated and non-BRIM SAP areas remain out of scope
    assert sap_classifier.classify("How do I bake a chocolate cake?")[0] is False
    assert sap_classifier.classify("How do I create a plant maintenance order in PM?")[0] is False


def test_phase7_q8_unsupported_identifiers_rejected_never_verified():
    ev = [{"evidence_id": "E1", "source_id": "s1", "chunk_text": "FKKBIXBIT_MON displays billable items in CI."}]
    for bad_id in ("CITM01", "BITM01", "FKKBIXREP"):
        res = grounding_service.verify_answer(
            query=f"What does {bad_id} do?",
            answer=f"Use {bad_id} to monitor billable items in Convergent Invoicing [E1].",
            evidence_passages=ev,
        )
        assert res["passes_grounding_gate"] is False
        assert res["claims"][0]["status"] in ("unverified_procedure", "unverified", "unsupported", "operation_not_evidenced")
        assert any(bad_id.lower() in (c.get("identifier") or "").lower() for c in res.get("critical_failures", [])) or bad_id.lower() in res["critical_unsupported_claims"]


def test_phase7_q10_selected_evidence_score_consistent_with_fallback_passages(monkeypatch):
    monkeypatch.setattr(settings, "MULTI_SOURCE_COMPARE_ENABLED", False)
    monkeypatch.setattr(settings, "ADAPTIVE_RAG_ROUTER_ENABLED", False)
    monkeypatch.setattr(settings, "THIN_EVIDENCE_POLICY_ENABLED", False)
    monkeypatch.setattr(settings, "WEB_FALLBACK_ENABLED", False)

    kb_chunk = {
        "chunk_id": "c-q10",
        "document_id": "d-q10",
        "document_name": "SAP_BRIM_CI_Guide.pdf",
        "page_number": 5,
        "chunk_text": "FKKBIX_S executes individual billing for selected billable items in Convergent Invoicing.",
        "score": 0.90,
        "rerank_score": 0.90,
        "provenance_tier": "official_sap",
        "source_type": "knowledge_base",
    }
    monkeypatch.setattr(
        rag_service,
        "_retrieve_aspect_evidence",
        lambda *a, **kw: ([kb_chunk], 0.90, [{"aspect": "What is FKKBIX_S?", "score": 0.90, "evidence_count": 1}]),
    )
    monkeypatch.setattr(
        evidence_selection_service,
        "select_strongest_evidence",
        lambda **kw: {
            "selected_passages": [],
            "source_type": "insufficient",
            "internal_evidence_confidence": 0.65,
            "selected_evidence_quality": 0.0,
            "external_search_triggered": False,
            "selection_summary": "Insufficient",
        },
    )
    from backend.app.services.llm_service import llm_service
    monkeypatch.setattr(
        llm_service,
        "generate_answer",
        lambda *a, **kw: "FKKBIX_S executes individual billing for billable items [E1].",
    )

    res = rag_service.process_query(db=MagicMock(), query="What is FKKBIX_S?")
    # Fallback populated selected_passages with kb_chunk, so selected_evidence_quality must NOT be 0.0!
    assert res["selected_evidence_quality"] > 0.50
    assert res["kb_score"] == 0.90


def test_phase7_repeated_query_consistency_cache_invalidation_and_auth_isolation(monkeypatch):
    dim = settings.EMBEDDING_DIM
    vec = [1.0] + [0.0] * (dim - 1)
    monkeypatch.setattr(embedding_service, "embed_text", lambda q: list(vec))

    c_pub = MagicMock(
        id="c_pub", document_id="d_pub", document_name="SAP_BRIM_FICA.pdf", page_number=1,
        section="FPE3", chunk_text="FPE3 displays an FI-CA document with OPBEL and AUGST.",
        embedding=vec, embedding_model=embedding_service.embedding_model,
        embedding_version=embedding_service.embedding_version, insertion_order=1,
    )
    c_priv = MagicMock(
        id="c_priv", document_id="d_priv", document_name="SAP_BRIM_Private.pdf", page_number=2,
        section="FP03", chunk_text="FP03 manages receivables submitted to collection agencies.",
        embedding=vec, embedding_model=embedding_service.embedding_model,
        embedding_version=embedding_service.embedding_version, insertion_order=2,
    )
    db = MagicMock()
    db.query.side_effect = [
        MagicMock(count=lambda: 2),
        MagicMock(scalar=lambda: 2),
        MagicMock(scalar=lambda: None),  # newest knowledge version
        MagicMock(order_by=lambda *a: MagicMock(all=lambda: [c_pub, c_priv])),
        MagicMock(all=lambda: [("d_pub", ["public"]), ("d_priv", ["finance_only"])]),
        MagicMock(filter=lambda *a: MagicMock(all=lambda: [])),  # unpublished documents
        MagicMock(all=lambda: [("d_pub", "official_sap"), ("d_priv", "official_sap")]),
        MagicMock(all=lambda: [("d_pub", "2023"), ("d_priv", "2023")]),
    ]

    svc = RetrievalService()
    r1 = svc.hybrid_search(db, "What is FPE3?", top_k=2, allowed_groups=frozenset({"public"}))
    # Semantically equivalent punctuation/whitespace variant hits cache and returns identical order
    r2 = svc.hybrid_search(db, "What is   FPE3  ", top_k=2, allowed_groups=frozenset({"public"}))
    assert [x["chunk_id"] for x in r1] == [x["chunk_id"] for x in r2] == ["c_pub"]
    assert svc.get_last_metrics()["cache_hit"] is True

    # Different user group cannot receive unauthorized cached result
    r_priv = svc.hybrid_search(db, "What is FPE3?", top_k=2, allowed_groups=frozenset({"finance_only"}))
    assert [x["chunk_id"] for x in r_priv] == ["c_priv"]

    # Deterministic tie-breaking in reranking
    reranked_a, _, _ = reranking_service.rerank_kb(
        "FPE3",
        [
            {"chunk_id": "b", "chunk_text": "FPE3 displays FI-CA document.", "score": 0.8},
            {"chunk_id": "a", "chunk_text": "FPE3 displays FI-CA document.", "score": 0.8},
        ],
        top_n=2,
    )
    assert [x["chunk_id"] for x in reranked_a] == ["a", "b"]

    # Cache invalidation clears query cache
    svc.invalidate_cache()
    assert svc._query_result_cache == {}


def test_phase7_ci_and_fica_identifiers_and_table_fields():
    for ident in (
        "fkkbixbit_mon", "fkkbixcit_mon", "fkkbix_s", "fkkbix_m",
        "fkkinv_s", "fkkinv_m", "fkkinv_rev_s", "dfkkko", "dfkkop", "dfkkopk",
        "fpl9", "fpe1", "fpe3",
    ):
        assert sap_entity_service.is_known_sap_identifier(ident), f"Missing from SAP entity catalogue: {ident}"


def test_unverified_item_classes_and_fkk_codes_fail_grounding_and_strip():
    from backend.app.services.grounding_service import grounding_service
    from backend.app.services.rag_service import rag_service
    from backend.app.services.sap_identifier_validator import extract_identifiers
    from backend.app.services.sap_technical_patterns import extract_sap_identifiers

    evidence = [
        {
            "evidence_id": "E1",
            "source_id": "s1",
            "source_type": "knowledge_base",
            "document_name": "SAP_BRIM_Volume_07.pdf",
            "page_number": 6,
            "chunk_text": "Purpose - FKKBIX_S: Group selected BITs and create billing documents in dialog mode.",
        },
    ]
    draft = (
        "CITM01 is a consumption item class used to store consumption items in Convergent Invoicing [E1].\n"
        "BITM01 is a billable item class used to store billable items in Convergent Invoicing [E1].\n"
        "FKKBIXREP is an unrecognized standard transaction [E1]."
    )
    query = "In SAP BRIM Convergent Invoicing, explain the functional purposes of CITM01, BITM01 and FKKBIXREP."

    extracted = {i.value for i in extract_identifiers(draft)}
    assert {"CITM01", "BITM01", "FKKBIXREP"}.issubset(extracted)
    assert {"citm01", "bitm01", "fkkbixrep"}.issubset(set(extract_sap_identifiers(draft)))

    ver = grounding_service.verify_answer(query=query, answer=draft, evidence_passages=evidence)
    assert ver["passes_grounding_gate"] is False
    assert {"citm01", "bitm01", "fkkbixrep"}.issubset(set(ver["critical_unsupported_claims"]))
    fail_ids = {f["identifier"]: f["status"] for f in ver["critical_failures"]}
    assert fail_ids.get("CITM01") == "meaning_not_evidenced"
    assert fail_ids.get("BITM01") == "meaning_not_evidenced"

    pub_ans, _, _ = rag_service._publish_unverified(query, draft, ver, evidence, "knowledge_base", None)
    assert "CITM01 is a consumption item class" not in pub_ans
    assert "BITM01 is a billable item class" not in pub_ans
    assert "FKKBIXREP is an unrecognized standard transaction" not in pub_ans


def test_operation_support_isolates_adjacent_table_rows():
    from backend.app.services.sap_identifier_validator import sap_identifier_validator

    passages = [
        {
            "evidence_id": "E1",
            "chunk_text": "FKKBIX_S\nIndividual billing\nexecute\nFKKBIXBIT_MON\nDisplay billable items\ndisplay",
        }
    ]
    bad = sap_identifier_validator.validate_sentence(
        "Use FKKBIX_S as an individual display and maintenance transaction for billable items [E1].",
        passages,
    )
    assert len(bad) == 1
    assert bad[0].status == "operation_not_evidenced"
    assert bad[0].critical is True

    good_mon = sap_identifier_validator.validate_sentence(
        "Use FKKBIXBIT_MON to display billable items [E1].",
        passages,
    )
    assert len(good_mon) == 1
    assert good_mon[0].status == "verified"


def test_generation_guidance_warns_on_unverified_requested_ids_and_states_verified_definitions():
    from backend.app.services.rag_service import rag_service

    passages = [
        {
            "evidence_id": "E1",
            "chunk_text": "FKKBIX_S\nIndividual billing\nexecute\nFKKBIXBIT_MON\nDisplay billable items\ndisplay",
        }
    ]
    guidance = rag_service._generation_guidance(
        None,
        passages,
        query="In SAP BRIM Convergent Invoicing, explain the functional purposes of CITM01, BITM01 and FKKBIXREP.",
    )
    assert guidance is not None
    assert "UNVERIFIED REQUESTED IDENTIFIERS" in guidance
    assert "CITM01" in guidance and "BITM01" in guidance and "FKKBIXREP" in guidance
    assert "VERIFIED SAP OBJECT DEFINITIONS" in guidance
    assert "FKKBIX_S: Execute Individual Billing in Convergent Invoicing" in guidance
