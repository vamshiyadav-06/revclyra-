"""Final RAG Reliability & SAP BRIM Technical Accuracy regression tests."""

from backend.app.services.grounding_service import grounding_service
from backend.app.services.rag_service import rag_service
from backend.app.services.sap_entity_service import sap_entity_service
from backend.app.services.sap_identifier_validator import extract_identifiers
from backend.app.services.sap_technical_patterns import detect_corrupted_sap_identifiers, extract_sap_identifiers


def test_unsupported_tcode_generation_and_fp03d_fp03e_fp08mp():
    ev = [
        {"evidence_id": "E1", "chunk_text": "FKKBIX_S executes individual billing in Convergent Invoicing."},
    ]
    # FKKINV_MA (Invoicing, mass run) is a real transaction (sapdatasheet.org/abap/tran/fkkinv_ma.html, verified
    # 2026-12-09) and is now in the registry; a real code still fails the gate when the evidence does not support it.
    for code in ("FKKINVBILL_REV_S", "FP03E", "FP08M", "FP08MP", "FKKBIX_MA", "FKKINV_MA"):
        assert code.lower() in set(extract_sap_identifiers(code))
        assert any(i.value == code for i in extract_identifiers(code))
        assert sap_entity_service.is_known_sap_identifier(code) is (code == "FKKINV_MA")
        ver = grounding_service.verify_answer(f"What is {code}?", f"{code} executes mass processing [E1].", ev)
        assert ver["passes_grounding_gate"] is False

    # FPMA without clearing evidence must still fail and strip
    ver_fpma = grounding_service.verify_answer("What is FPMA?", "FPMA executes parallel mass billing in CI [E1].", ev)
    assert ver_fpma["passes_grounding_gate"] is False
    pub_fpma, _, _ = rag_service._publish_unverified(
        "What is FPMA?", "FPMA executes parallel mass billing in CI [E1].", ver_fpma, ev, "knowledge_base", None
    )
    assert "FPMA executes parallel mass billing" not in pub_fpma

    # FP03D without supporting evidence must not pass unverified deletion claims
    ver_fp03d = grounding_service.verify_answer("What is FP03D?", "FP03D deletes all FI-CA documents [E1].", ev)
    assert ver_fp03d["passes_grounding_gate"] is False


def test_billing_vs_invoicing_and_monitoring_vs_execution_and_fkkinv_rev_s():
    ev = [
        {"evidence_id": "E1", "chunk_text": "FKKBIX_S | Execute Individual Billing in Convergent Invoicing."},
        {"evidence_id": "E2", "chunk_text": "FKKINV_S | Execute Individual Invoicing in Convergent Invoicing."},
        {"evidence_id": "E3", "chunk_text": "FKKBIXBIT_MON | Billable Item Monitor; displays billable items."},
        {"evidence_id": "E4", "chunk_text": "FKKINV_REV_S | Reverse Invoicing Document (Individual Invoicing Reversal) in S/4HANA 2023 (not billing document reversal)."},
    ]
    assert grounding_service.verify_answer("FKKINV_S?", "FKKINV_S executes individual billing [E2].", ev)["passes_grounding_gate"] is False
    assert grounding_service.verify_answer("FKKBIXBIT_MON?", "FKKBIXBIT_MON creates and bills items [E3].", ev)["passes_grounding_gate"] is False
    assert grounding_service.verify_answer("FKKINV_REV_S?", "FKKINV_REV_S reverses a billing document [E4].", ev)["passes_grounding_gate"] is False
    assert grounding_service.verify_answer("FKKINV_REV_S?", "FKKINV_REV_S reverses an individual invoicing document in S/4HANA 2023 [E4].", ev)["passes_grounding_gate"] is True


def test_citation_to_claim_accuracy_rejects_wrong_passage_even_same_module():
    ev = [
        {"evidence_id": "E1", "chunk_text": "FKKBIX_S executes individual billing in Convergent Invoicing."},
        {"evidence_id": "E2", "chunk_text": "FKKINV_REV_S reverses an individual invoicing document in Convergent Invoicing."},
    ]
    # Wrong citation [E1] (same module CI, high vocabulary overlap, but lacks FKKINV_REV_S)
    ver_bad = grounding_service.verify_answer(
        "What does FKKINV_REV_S do?",
        "FKKINV_REV_S reverses an individual invoicing document in Convergent Invoicing [E1].",
        ev,
    )
    assert ver_bad["claims"][0]["citation_status"] == "mismatch"

    ver_good = grounding_service.verify_answer(
        "What does FKKINV_REV_S do?",
        "FKKINV_REV_S reverses an individual invoicing document in Convergent Invoicing [E2].",
        ev,
    )
    assert ver_good["claims"][0]["citation_status"] == "correct"
    assert ver_good["passes_grounding_gate"] is True


def test_fica_tables_fp08_prerequisites_and_bit_lifecycle_statuses():
    ev = [
        {"evidence_id": "E1", "chunk_text": "DFKKKO stores FI-CA document headers, DFKKOP stores partner/subledger items, and DFKKOPK stores G/L items."},
        {"evidence_id": "E2", "chunk_text": "FP07 resets clearing; FP08 reverses a posted FI-CA document after clearing is reset via FP07."},
        {"evidence_id": "E3", "chunk_text": "Status 0 is Raw, Status 1 is Raw excepted, Status 2 is Billable, Status 3 is Billable excepted, Status 4 is Billed."},
    ]
    assert grounding_service.verify_answer("Tables?", "DFKKKO stores G/L line items and DFKKOPK stores document headers [E1].", ev)["passes_grounding_gate"] is False
    assert grounding_service.verify_answer("Tables?", "DFKKKO stores document headers, DFKKOP stores partner/subledger items, and DFKKOPK stores G/L items [E1].", ev)["passes_grounding_gate"] is True

    assert grounding_service.verify_answer("FP08?", "FP08 automatically restores every cleared item without resetting clearing [E2].", ev)["passes_grounding_gate"] is False
    assert grounding_service.verify_answer("BIT status?", "Status 3 means Billed in Convergent Invoicing [E3].", ev)["passes_grounding_gate"] is False
    assert grounding_service.verify_answer("BIT status?", "Status 3 is Billable excepted and Status 4 is Billed [E3].", ev)["passes_grounding_gate"] is True


def test_corrupted_identifier_formatting_and_multi_section_consistency_and_abstention():
    assert detect_corrupted_sap_identifiers("Use F苗06 to clear open items.") == ["F苗06"]
    ev = [{"evidence_id": "E1", "chunk_text": "FP06 performs manual account maintenance clearing in FI-CA."}]

    ver_corrupt = grounding_service.verify_answer("How to clear?", "Use F苗06 to clear open items [E1].", ev)
    assert ver_corrupt["passes_grounding_gate"] is False
    assert "F苗06" in ver_corrupt["critical_unsupported_claims"]

    # Multi-section consistency: table + prose with valid vs invalid T-code
    mixed = (
        "| T-Code | Function |\n|---|---|\n| FP06 | Manual account maintenance clearing [E1] |\n\n"
        "In addition, run FP08MP for parallel mass reversal [E1]."
    )
    ver_mixed = grounding_service.verify_answer("Explain FP06", mixed, ev)
    assert ver_mixed["passes_grounding_gate"] is False
    pub_mixed, _, _ = rag_service._publish_unverified("Explain FP06", mixed, ver_mixed, ev, "knowledge_base", None)
    assert "FP06" in pub_mixed
    assert "FP08MP" not in pub_mixed.split("Not confirmed")[0]

    # Missing evidence abstention guidance
    guidance = rag_service._generation_guidance(None, ev, query="What is FP08MP?")
    assert guidance is not None
    assert "Not verified in the available SAP BRIM knowledge base." in guidance
    assert "exact ASCII SAP identifiers" in guidance
