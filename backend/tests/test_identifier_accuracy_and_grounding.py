from backend.app.services.context_packing_service import context_packing_service
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.grounding_service import grounding_service
from backend.app.services.rag_stages import identifier_lookup
from backend.app.services.rag_stages.corrective_retrieval import corrective_plan
from backend.app.services.rag_stages.evidence_quality import assess_evidence
from backend.app.services.reranking_service import reranking_service
from backend.app.services.sap_identifier_validator import sap_identifier_validator
from backend.app.services.sap_technical_patterns import (
    extract_query_sap_identifiers,
    has_explicit_identifier_definition,
    is_boilerplate_only_chunk,
    is_evaluation_question_chunk,
    is_index_or_toc_chunk,
)


def test_eval_question_boilerplate_and_index_chunks_are_demoted_below_definitions():
    query = "What is FP03 used for in SAP FI-CA?"
    eval_chunk = {
        "chunk_id": "eval-1",
        "document_name": "SAP_BRIM_RAG_Retrieval_Evaluation.pdf",
        "chunk_text": "20. Compare FP40N with FP03: which one is intended for transfer items? [Expected T-Code: FP40N]",
        "score": 0.75,
    }
    index_chunk = {
        "chunk_id": "idx-1",
        "document_name": "SAP_BRIM_Master_RAG_Knowledge_Base.pdf",
        "chunk_text": "FI-CA: 55 detailed T-Codes BP; CAA1; CAA2; CAA3; FP03; FP04; FP05; FP06; FP07; FP08",
        "score": 0.74,
    }
    def_chunk = {
        "chunk_id": "def-1",
        "document_name": "SAP_BRIM_Master_RAG_Knowledge_Base.pdf",
        "chunk_text": "FP03 | FI-CA\nChunk 1 - Identity and functional intent\nExact T-Code: FP03\nManage receivables submitted to external collection agencies and recall items.",
        "score": 0.64,
    }

    assert is_evaluation_question_chunk(eval_chunk["chunk_text"], eval_chunk["document_name"])
    assert is_index_or_toc_chunk(index_chunk["chunk_text"])
    assert is_boilerplate_only_chunk("from the T-Code. Use SE11 and the release-specific SAP technical documentation.")
    assert has_explicit_identifier_definition(def_chunk["chunk_text"], "fp03")

    # identifier_lookup must ignore evaluation question rows
    intent = identifier_lookup.parse_lookup_intent(query)
    assert identifier_lookup.best_entry(intent, eval_chunk["chunk_text"]) is None
    assert identifier_lookup.best_entry(intent, def_chunk["chunk_text"]) is not None

    ranked, _, _ = reranking_service.rerank_kb(query, [eval_chunk, index_chunk, def_chunk], top_n=3)
    assert ranked[0]["chunk_id"] == "def-1"


def test_multi_identifier_question_requires_individual_authoritative_coverage():
    query = "Compare FP03 and FPE3 in SAP FI-CA."
    # Only FPE3 has an authoritative entry; FP03 appears only in an index list and eval question.
    chunks = [
        {
            "chunk_id": "fpe3-def",
            "document_name": "SAP_BRIM_Volume_01_FICA_TCodes_and_Tables.pdf",
            "chunk_text": "FPE3 — Display FI-CA document. Inspect an individual document and its items.",
            "score": 0.70,
            "rerank_score": 0.90,
            "identifier_entry": {"identifier": "FPE3", "exact": True, "partial": False, "coverage": 0.5, "strength": 1.0},
        },
        {
            "chunk_id": "fp03-idx",
            "document_name": "SAP_BRIM_Master_RAG_Knowledge_Base.pdf",
            "chunk_text": "FI-CA: 55 detailed T-Codes BP; CAA1; CAA2; CAA3; FP03; FP04; FP05; FP06; FP07; FP08",
            "score": 0.65,
            "rerank_score": 0.65,
        },
    ]

    conf = evidence_selection_service.compute_internal_confidence(query, chunks)
    assert conf["confidence"] < evidence_selection_service.internal_threshold
    assert conf["should_trigger_tavily"] is True

    assess = assess_evidence(query, chunks, [{"aspect": query, "score": 0.90, "evidence_count": 2}], conf)
    assert assess.sufficient is False
    assert any(m.kind == "identifier" and m.value.lower() == "fp03" for m in assess.missing)

    # Corrective retrieval must plan a follow-up for the missing identifier FP03
    plan = corrective_plan(query, assess.missing)
    assert any("FP03" in q for q, _ in plan)


def test_uppercase_field_identifiers_and_unknown_provenance_defaults():
    ids = extract_query_sap_identifiers("What is OPBEL and what are the AUGST status values in DFKKOP?")
    assert {"opbel", "augst", "dfkkop"}.issubset(set(ids))

    # Unknown provenance defaults to tier 3 (not official_sap tier 1)
    norm = evidence_selection_service.normalize_internal_chunk({"chunk_id": "x1", "chunk_text": "Sample text", "score": 0.7})
    assert norm["authority_tier"] == 3


def test_context_packing_uses_rerank_score_when_available():
    chunks = [{
        "chunk_id": "fpe3-1",
        "document_name": "SAP_BRIM_Master_RAG_Knowledge_Base.pdf",
        "page_number": 167,
        "chunk_text": "FPE3 — Display FI-CA document.",
        "score": 0.59,
        "rerank_score": 0.85,
    }]
    packed = context_packing_service.pack_context("Which transaction displays an FI-CA document?", chunks)
    assert packed.is_insufficient is False
    assert [c.chunk_id for c in packed.packed_chunks] == ["fpe3-1"]


def test_validator_rejects_wrong_operation_and_unsupported_field_values_and_weak_mentions():
    evidence = [
        {
            "evidence_id": "E1",
            "source_id": "s1",
            "source_type": "knowledge_base",
            "sap_release": "2021",
            "chunk_text": "FP03 manages receivables submitted to external collection agencies and recalls items.",
        },
        {
            "evidence_id": "E2",
            "source_id": "s2",
            "source_type": "knowledge_base",
            "sap_release": "2023",
            "chunk_text": "DFKKOP stores business partner items with document number OPBEL and clearing status AUGST.",
        },
    ]

    # Wrong operation for FP03 ("displays FI-CA documents") must fail grounding
    bad_op = grounding_service.verify_answer(
        query="What is FP03 used for?",
        answer="FP03 displays FI-CA documents [E1].",
        evidence_passages=evidence,
    )
    assert bad_op["passes_grounding_gate"] is False

    # Unsupported field value for AUGST ("'9'") and wrong field DOCNR must fail grounding
    bad_field = grounding_service.verify_answer(
        query="What is OPBEL and AUGST in DFKKOP?",
        answer="DOCNR is the FI-CA document number, and DFKKOP-AUGST = '9' indicates cleared items [E2].",
        evidence_passages=evidence,
    )
    assert bad_field["passes_grounding_gate"] is False
    assert any(c["status"] in ("unsupported", "meaning_not_evidenced", "unverified") for c in bad_field["claims"])

    # Weakly supported mention alone cannot pass as verified
    checks = sap_identifier_validator.validate_sentence(
        "Field OPBEL controls external collection agency batch reconciliation.",
        evidence,
        query="What is OPBEL?",
    )
    assert any(c.status in ("weakly_supported", "meaning_not_evidenced", "operation_not_evidenced") for c in checks)
    res_weak = grounding_service.verify_answer(
        query="What is OPBEL?",
        answer="Field OPBEL controls external collection agency batch reconciliation [E2].",
        evidence_passages=evidence,
    )
    assert res_weak["passes_grounding_gate"] is False


def test_app_id_multiline_and_purpose_definitions_and_object_type():
    app_text = (
        "Reverse Invoicing Documents - Business Partner\n"
        "App ID: FKKINV_REV_S\n"
        "You can use this app to reverse individual invoicing documents for one or more business partners."
    )
    multiline_text = "FKKBIX_S\nIndividual billing\nexecute"
    purpose_text = "Purpose - FKKBIX_S: Group selected BITs and create billing documents in dialog mode."
    table_text = "FKKBIXCIT_MON — Display Consumption Items\nFKKBIXBIT_MON — Display Billable Items"

    assert has_explicit_identifier_definition(app_text, "fkkinv_rev_s")
    assert has_explicit_identifier_definition(multiline_text, "fkkbix_s")
    assert has_explicit_identifier_definition(purpose_text, "fkkbix_s")
    assert not is_index_or_toc_chunk(table_text)

    intent_app = identifier_lookup.parse_lookup_intent("What is FKKINV_REV_S used for?")
    match_app = identifier_lookup.best_entry(intent_app, app_text)
    assert match_app is not None and match_app.object_type == "fiori_app"

    intent_s = identifier_lookup.parse_lookup_intent("What is FKKBIX_S used for?")
    assert identifier_lookup.best_entry(intent_s, multiline_text) is not None
    assert identifier_lookup.best_entry(intent_s, purpose_text) is not None

    ranked, _, _ = reranking_service.rerank_kb(
        "What is FKKINV_REV_S used for?",
        [{"chunk_id": "app-1", "document_name": "1.pdf", "page_number": 143, "chunk_text": app_text, "score": 0.6}],
        top_n=1,
    )
    assert ranked[0]["object_type"] == "fiori_app"
    norm = evidence_selection_service.normalize_internal_chunk(ranked[0])
    assert norm["object_type"] == "fiori_app"
    packed = context_packing_service.pack_context("What is FKKINV_REV_S used for?", [norm])
    assert packed.packed_chunks[0].object_type == "fiori_app"


def test_multi_identifier_diversity_and_scenario_decomposition_and_generated_id_check():
    from backend.app.services.rag_service import RAGService

    # Scenario decomposition into individual business operations
    aspects = RAGService.scenario_aspects(
        "How do I monitor consumption items, run individual billing, and reverse invoicing documents in SAP CI?"
    )
    assert len(aspects) >= 3
    assert any("monitor consumption items" in a.lower() for a in aspects)
    assert any("reverse invoicing documents" in a.lower() for a in aspects)

    # Multi-identifier reranking diversity: 2 high-scoring chunks for ID1 must not crowd out ID4
    c_a1 = {"chunk_id": "a1", "document_name": "CI.pdf", "chunk_text": "FKKBIXCIT_MON — Display Consumption Items.", "score": 0.85}
    c_a2 = {"chunk_id": "a2", "document_name": "CI2.pdf", "chunk_text": "FKKBIXCIT_MON inspects consumption items.", "score": 0.84}
    c_b = {"chunk_id": "b1", "document_name": "CI.pdf", "chunk_text": "FKKBIXBIT_MON — Display Billable Items.", "score": 0.80}
    c_c = {"chunk_id": "c1", "document_name": "CI.pdf", "chunk_text": "FKKINV_REV_S — Reverse Invoicing Documents.", "score": 0.78}
    c_d = {"chunk_id": "d1", "document_name": "CI.pdf", "chunk_text": "FKKBIX_S — Individual billing.", "score": 0.70}

    ranked, _, _ = reranking_service.rerank_kb(
        "Explain FKKBIXCIT_MON, FKKBIXBIT_MON, FKKINV_REV_S, and FKKBIX_S.",
        [c_a1, c_a2, c_b, c_c, c_d],
        top_n=4,
    )
    ranked_ids = {r["chunk_id"] for r in ranked}
    assert {"a1", "b1", "c1", "d1"} == ranked_ids

    # Newly generated unsupported underscore T-code must be rejected
    res = grounding_service.verify_answer(
        query="How do I reverse invoicing documents?",
        answer="Use FKKINV_FAKE_TRANS to reverse invoicing documents [E1].",
        evidence_passages=[{"evidence_id": "E1", "source_id": "s1", "chunk_text": "FKKINV_REV_S reverses invoicing documents."}],
    )
    assert res["passes_grounding_gate"] is False
    assert "fkkinv_fake_trans" in res["critical_unsupported_claims"]
