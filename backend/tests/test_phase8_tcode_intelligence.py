"""Phase 8 regression tests: SAP BRIM T-code intelligence, multi-ID retrieval, scenario mapping, and P4 guardrails."""

from backend.app.services.grounding_service import grounding_service
from backend.app.services.rag_service import rag_service
from backend.app.services.reranking_service import reranking_service
from backend.app.services.sap_entity_service import sap_entity_service
from backend.app.services.sap_identifier_validator import extract_identifiers, sap_identifier_validator
from backend.app.services.sap_technical_patterns import detect_sap_modules, extract_sap_identifiers


def test_p1_exact_tcode_distinctions_and_catalogue_prefix_safety():
    # Exact catalogue entries exist and fabricated suffixes do not match via prefix fallback
    assert sap_entity_service.is_known_sap_identifier("FP03") is True
    assert sap_entity_service.is_known_sap_identifier("FPE3") is True
    assert sap_entity_service.is_known_sap_identifier("FP08_FAKE") is False
    assert sap_entity_service.is_known_sap_identifier("FPE1X") is False
    assert sap_entity_service.is_known_sap_identifier("/1FE/BIT_CREATE") is True

    # Swapped FP03 -> FPE3 claim must fail grounding
    ev = [
        {"evidence_id": "E1", "chunk_text": "FP03 | FI-CA\nExact T-Code: FP03\nProcess collection items and recall receivables."},
        {"evidence_id": "E2", "chunk_text": "FPE3 | FI-CA\nExact T-Code: FPE3\nDisplay FI-CA document headers and line items."},
    ]
    ver = grounding_service.verify_answer("What is FP03 used for?", "FP03 displays an FI-CA document [E1].", ev)
    assert ver["passes_grounding_gate"] is False
    assert any(f["identifier"] == "FP03" and f["status"] == "operation_not_evidenced" for f in ver["critical_failures"])


def test_p1_fpe1_vs_fpe3_and_fp02_vs_fpe2_and_billing_vs_invoicing_reversal():
    ev_fpe = [
        {"evidence_id": "E1", "chunk_text": "FPE1 posts a manual FI-CA document."},
        {"evidence_id": "E2", "chunk_text": "FPE3 displays an existing FI-CA document."},
    ]
    ver_fpe = grounding_service.verify_answer("Compare FPE1 and FPE3", "Use FPE3 to post a new FI-CA document [E1].", ev_fpe)
    assert ver_fpe["passes_grounding_gate"] is False

    # Negated contrast "(not billing document reversal)" must NOT validate billing reversal for FKKINV_REV_S
    ev_rev = [
        {
            "evidence_id": "E1",
            "chunk_text": "App ID: FKKINV_REV_S — Reverse Invoicing Document (Individual Invoicing Reversal) in Convergent Invoicing; reverses a single invoicing document (not billing document reversal).",
        }
    ]
    bad_rev = sap_identifier_validator.validate_sentence(
        "FKKINV_REV_S reverses a billing document before invoicing [E1].",
        ev_rev,
    )
    assert any(c.identifier == "FKKINV_REV_S" and c.status == "operation_not_evidenced" and c.critical for c in bad_rev)

    good_rev = sap_identifier_validator.validate_sentence(
        "FKKINV_REV_S reverses an individual invoicing document [E1].",
        ev_rev,
    )
    assert any(c.identifier == "FKKINV_REV_S" and c.status == "verified" for c in good_rev)


def test_p1_sibling_tcode_demoted_in_reranking():
    candidates = [
        {"chunk_id": "sib", "chunk_text": "FPE3 | Display FI-CA Document.", "score": 0.72},
        {"chunk_id": "exact", "chunk_text": "FP03 | Exact T-Code: FP03 — Process collection items.", "score": 0.65},
    ]
    ranked, _, _ = reranking_service.rerank_kb("What does FP03 do?", candidates, top_n=2)
    assert ranked[0]["chunk_id"] == "exact"


def test_p2_multi_tcode_diversity_and_index_demotion():
    candidates = [
        {
            "chunk_id": "idx",
            "document_name": "SAP_BRIM_Eval.pdf",
            "chunk_text": "FI-CA T-Codes: BP; CAA1; CAA2; CAA3; FP06; FP07; FP08; FPMA",
            "score": 0.85,
        },
        {"chunk_id": "c_fp06", "chunk_text": "Exact T-Code: FP06 — Account Maintenance (Manual Clearing).", "score": 0.60},
        {"chunk_id": "c_fp07", "chunk_text": "Exact T-Code: FP07 — Reset Clearing.", "score": 0.59},
        {"chunk_id": "c_fp08", "chunk_text": "Exact T-Code: FP08 — Reverse Document.", "score": 0.58},
        {"chunk_id": "c_fpma", "chunk_text": "Exact T-Code: FPMA — Automatic Clearing.", "score": 0.57},
    ]
    ranked, _, _ = reranking_service.rerank_kb("Compare FP06, FP07, FP08, and FPMA", candidates, top_n=4)
    ids = [c["chunk_id"] for c in ranked]
    assert "idx" not in ids
    assert set(ids) == {"c_fp06", "c_fp07", "c_fp08", "c_fpma"}


def test_p3_original_scenario_implementation_preserved():
    from backend.app.services.sap_technical_patterns import SAP_MODULE_PATTERNS

    # Original P3 module pattern keys and no added scenario-to-T-code mapper
    assert set(SAP_MODULE_PATTERNS.keys()) == {"SOM", "CC", "CI", "FI-CA", "RAR", "RAP", "Security"}
    assert not hasattr(sap_entity_service, "match_scenario_candidates")
    assert "CI" in detect_sap_modules("Convergent Invoicing billable items")
    assert "SOM" in detect_sap_modules("Subscription Order Management provider order")
    assert "CC" in detect_sap_modules("Convergent Charging charge plan")
    assert "FI-CA" in detect_sap_modules("FI-CA open items on contract account")
    assert "RAR" in detect_sap_modules("Revenue Accounting IFRS 15")

    # Original scenario_aspects decomposition still works unchanged
    aspects = rag_service.scenario_aspects(
        "Explain the end-to-end BRIM architecture covering SOM, CC, CI, and FI-CA."
    )
    assert len(aspects) >= 2


def test_p4_unsupported_tcodes_blocked_and_guidance_uses_standard_abstention():
    for bad_id in ("CITM01", "BITM01", "FKKBIXREP", "FKKINVBILL_REV_S", "FKKBIX_REV_ALL"):
        assert bad_id.lower() in set(extract_sap_identifiers(bad_id))
        assert any(i.value == bad_id for i in extract_identifiers(bad_id))
        assert sap_entity_service.is_known_sap_identifier(bad_id) is False

    ev = [{"evidence_id": "E1", "chunk_text": "FKKBIX_S executes individual billing in Convergent Invoicing."}]
    halluc = "Use FKKINVBILL_REV_S to reverse both billing and invoicing documents simultaneously [E1]."
    ver = grounding_service.verify_answer("What is FKKINVBILL_REV_S?", halluc, ev)
    assert ver["passes_grounding_gate"] is False
    pub, _, _ = rag_service._publish_unverified("What is FKKINVBILL_REV_S?", halluc, ver, ev, "knowledge_base", None)
    assert "Use FKKINVBILL_REV_S" not in pub

    guidance = rag_service._generation_guidance(None, ev, query="Explain CITM01, BITM01, and FKKINVBILL_REV_S.")
    assert guidance is not None
    assert "Not verified in the available SAP BRIM knowledge base." in guidance


def test_p1_p2_fkkbix_s_vs_fkkbixbit_mon_vs_fkkinv_s_functional_mapping():
    """FKKBIX_S (Individual Billing) must not be confused with FKKBIXBIT_MON (monitoring) or FKKINV_S (Individual Invoicing)."""
    ev = [
        {
            "evidence_id": "E1",
            "chunk_text": (
                "FKKBIX_S | Execute Individual Billing in Convergent Invoicing; groups selected billable items.\n"
                "FKKBIXBIT_MON | Billable Item Monitor; displays and monitors billable items across statuses."
            ),
        },
        {
            "evidence_id": "E2",
            "chunk_text": "FKKINV_S | Execute Individual Invoicing in Convergent Invoicing.",
        },
    ]

    # Exact wrong mappings from live regression must fail critically
    ver_disp = grounding_service.verify_answer(
        "Compare FKKBIXBIT_MON, FKKBIX_S, and FKKINV_S",
        "FKKBIX_S — Display/Process Billable Item - Individual [E1].",
        ev,
    )
    assert ver_disp["passes_grounding_gate"] is False
    assert any(f["identifier"] == "FKKBIX_S" and f["status"] == "operation_not_evidenced" for f in ver_disp["critical_failures"])

    ver_proc = grounding_service.verify_answer(
        "Compare FKKBIXBIT_MON, FKKBIX_S, and FKKINV_S",
        "FKKBIX_S: Process Billable Item - Individual [E1].",
        ev,
    )
    assert ver_proc["passes_grounding_gate"] is False
    assert any(f["identifier"] == "FKKBIX_S" and f["status"] == "meaning_not_evidenced" for f in ver_proc["critical_failures"])

    # Accurate distinctions across all three transactions must pass
    good_answer = (
        "FKKBIXBIT_MON monitors and displays billable items across statuses [E1].\n"
        "FKKBIX_S executes individual billing in Convergent Invoicing [E1].\n"
        "FKKINV_S executes individual invoicing in Convergent Invoicing [E2]."
    )
    ver_good = grounding_service.verify_answer(
        "Compare FKKBIXBIT_MON, FKKBIX_S, and FKKINV_S",
        good_answer,
        ev,
    )
    assert ver_good["passes_grounding_gate"] is True
    assert ver_good["critical_failures"] == []
