"""Phase 6B tests for opt-in structure-aware token-bounded chunking."""
import re
from backend.app.config import settings
from backend.app.ingestion.incremental import current_processing_signature
from backend.app.services.document_service import DocumentService, _get_minilm_tokenizer


def test_token_aware_chunking_disabled_by_default_preserves_baseline():
    assert settings.INGESTION_TOKEN_AWARE_CHUNKING_ENABLED is False
    assert settings.INGESTION_TOKEN_CHUNK_TARGET == 230
    assert settings.INGESTION_TOKEN_MAX_CONTENT == 254

    sample = (
        "Section 1: Overview\n\n"
        + ("SAP Convergent Invoicing processes FKKBIX_BILL_M and FKKBIX_INV_M using ERDK and ERDZ. " * 22)
    )
    default_chunks = DocumentService.chunk_page_text(
        sample,
        page_number=7,
        document_name="SAP_BRIM_Convergent_Invoicing_CIT_BIT_Master_Architecture.pdf",
        active_section="Section 1",
    )
    explicit_off = DocumentService.chunk_page_text(
        sample,
        page_number=7,
        document_name="SAP_BRIM_Convergent_Invoicing_CIT_BIT_Master_Architecture.pdf",
        active_section="Section 1",
        token_aware=False,
    )
    assert [c["chunk_text"] for c in default_chunks] == [c["chunk_text"] for c in explicit_off]
    assert all("token_count" not in c["metadata"] for c in default_chunks)


def test_token_aware_chunking_zero_truncation_and_sap_identifier_preservation():
    tok = _get_minilm_tokenizer()
    sap_ids = [
        "FKK_BIX_BIT_CREATE_API",
        "DFKKBIXBIT4",
        "POSTPAID_CIT_WRITER_01",
        "/PREPAID/Instance",
        "MTS_DEFITEM_LATEST_NSTAT_PRICE",
        "FKKBIX_BIT_EXCP",
        "FARR_RAI_MON",
    ]
    dense_page = (
        "1. Configure FKK_BIX_BIT_CREATE_API and verify DFKKBIXBIT4 before running FKKBIX_BIT_EXCP.\n"
        "2. Check POSTPAID_CIT_WRITER_01 on /PREPAID/Instance and monitor FARR_RAI_MON.\n\n"
        + ("Validate MTS_DEFITEM_LATEST_NSTAT_PRICE, DFKKOP, ERDK, ERDZ, and FKKBIX_BILL_M across intervals. " * 18)
    )
    total_toks = len(tok(dense_page, add_special_tokens=False, truncation=False)["input_ids"])
    assert total_toks > 300

    for target in (210, 230):
        chunks = DocumentService.chunk_page_text(
            dense_page,
            page_number=12,
            document_name="SAP_BRIM_Convergent_Invoicing_CIT_BIT_Master_Architecture.pdf",
            active_section="Section 5",
            active_subsection="Mass Billing",
            token_aware=True,
            target_tokens=target,
            overlap_tokens=35,
            max_content_tokens=254,
        )
        assert len(chunks) >= 2
        joined_all = "\n".join(c["chunk_text"] for c in chunks)
        for sid in sap_ids:
            assert sid in joined_all, f"Identifier {sid} missing or split at target={target}"

        for idx, ch in enumerate(chunks):
            assert ch["chunk_index"] == idx
            assert ch["page_number"] == 12
            assert ch["metadata"]["page_number"] == 12
            assert ch["metadata"]["section"] == "Section 5"
            assert ch["metadata"]["subsection"] == "Mass Billing"
            assert ch["metadata"]["filename"] == "SAP_BRIM_Convergent_Invoicing_CIT_BIT_Master_Architecture.pdf"
            actual_toks = len(tok(ch["chunk_text"], add_special_tokens=False, truncation=False)["input_ids"])
            assert actual_toks <= 254, f"Chunk {idx} exceeded 254 content tokens: {actual_toks}"
            assert ch["metadata"]["token_count"] == actual_toks
            # No leading/trailing broken identifier fragments
            assert not re.match(r"^_[A-Z0-9]+", ch["chunk_text"])


def test_incremental_signature_changes_only_when_token_aware_enabled(monkeypatch):
    base_sig = current_processing_signature()
    monkeypatch.setattr(settings, "INGESTION_TOKEN_AWARE_CHUNKING_ENABLED", True)
    ta_sig = current_processing_signature()
    assert ta_sig != base_sig
    monkeypatch.setattr(settings, "INGESTION_TOKEN_AWARE_CHUNKING_ENABLED", False)
    assert current_processing_signature() == base_sig

