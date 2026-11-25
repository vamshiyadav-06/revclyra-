"""Knowledge-base scope audit: verdicts, integration material stays eligible, only unrelated documents are proposed
for exclusion, the report holds no passage text, and the script is read-only. Pure logic, no database."""

import re
from pathlib import Path

from backend.app.services import kb_scope_audit as audit

BRIM = "Convergent Invoicing creates invoicing documents from billable items and posts them to FI-CA."
INTEGRATION = "A goods receipt in MM can create a consumption item that Convergent Invoicing bills later."
OTHER = "Use ME21N to create a purchase order and check the material master in MM."
NEUTRAL = "This chapter describes the table of contents and the revision history."


def _doc(chunks, filename="doc.pdf", title="Doc", pages=40, total=None):
    stats = audit.score_chunks(chunks)
    return audit.classify_document(
        filename=filename, title=title, source_tier="self_authored", pages=pages,
        chunks_total=total if total is not None else len(chunks), stats=stats,
    )


def test_score_counts_brim_other_only_and_integration_chunks():
    stats = audit.score_chunks([BRIM, INTEGRATION, OTHER, NEUTRAL, ""])
    assert stats.sampled == 4  # an empty chunk is not counted
    assert (stats.brim_chunks, stats.integration_chunks, stats.other_only_chunks) == (2, 1, 1)
    assert stats.brim_share == 0.5
    assert "convergent invoicing" in stats.brim_terms and "mm" in stats.other_terms


def test_a_brim_document_is_relevant():
    v = _doc([BRIM] * 8 + [NEUTRAL] * 2)
    assert v.verdict == audit.BRIM_RELEVANT and not v.propose_exclusion


def test_a_document_that_mixes_brim_with_other_material_is_mixed_and_never_proposed():
    v = _doc([BRIM] * 2 + [OTHER] * 6 + [NEUTRAL] * 2)
    assert v.verdict == audit.MIXED_SCOPE and not v.propose_exclusion


def test_an_unrelated_document_is_proposed_for_exclusion_with_a_reason():
    v = _doc([OTHER] * 8 + [NEUTRAL] * 2, filename="ABAP_RAP_Guide.pdf", title="ABAP RESTful Programming")
    assert v.verdict == audit.UNRELATED and v.propose_exclusion
    assert "BRIM" in v.reason


def test_a_large_other_document_with_some_brim_chapters_is_uncertain_not_unrelated():
    v = _doc([OTHER] * 300 + [BRIM] * 6, filename="Simplification_List.pdf", title="Simplification list", total=1565)
    assert v.verdict == audit.UNCERTAIN and not v.propose_exclusion
    assert "BRIM chapters" in v.reason
    few = _doc([OTHER] * 300 + [BRIM] * 2, filename="Catalog.pdf", title="Catalog")
    assert few.verdict == audit.UNRELATED and few.propose_exclusion


def test_brim_integration_material_stays_eligible_and_is_not_proposed_for_exclusion():
    chunks = [INTEGRATION] * 2 + [OTHER] * 20 + [NEUTRAL] * 3  # 8% BRIM, all of it integration
    v = _doc(chunks, filename="O2C_Integration.pdf", title="Order to cash")
    assert v.keep_integration is True
    assert v.propose_exclusion is False


def test_too_little_text_is_uncertain_not_unrelated():
    v = _doc([OTHER, NEUTRAL], pages=1)
    assert v.verdict == audit.UNCERTAIN and not v.propose_exclusion


def test_a_brim_name_with_little_brim_content_is_uncertain_not_unrelated():
    v = _doc([NEUTRAL] * 10, filename="SAP_BRIM_Notes.pdf", title="SAP BRIM notes")
    assert v.verdict == audit.UNCERTAIN and not v.propose_exclusion


def test_a_brim_name_with_some_content_is_relevant():
    v = _doc([BRIM] * 2 + [NEUTRAL] * 8, filename="SAP_BRIM_Guide.pdf", title="SAP BRIM guide")
    assert v.verdict == audit.BRIM_RELEVANT


def test_only_unrelated_documents_can_be_proposed():
    docs = [
        _doc([BRIM] * 10), _doc([BRIM] * 2 + [OTHER] * 6 + [NEUTRAL] * 2), _doc([OTHER] * 10),
        _doc([OTHER, NEUTRAL]), _doc([INTEGRATION] * 3 + [OTHER] * 20),
    ]
    for v in docs:
        assert v.propose_exclusion == (v.verdict == audit.UNRELATED and not v.keep_integration)


def test_the_report_groups_documents_and_copies_no_passage_text():
    verdicts = [
        _doc([BRIM] * 8 + [NEUTRAL] * 2, filename="CI.pdf", title="Convergent Invoicing"),
        _doc([OTHER] * 10, filename="ABAP.pdf", title="ABAP guide"),
    ]
    report = audit.render_report(verdicts, generated_on="2026-11-17", sample_limit=300)
    for heading in ("BRIM-relevant (1)", "Mixed scope (0)", "Unrelated to BRIM (1)", "Uncertain (0)"):
        assert heading in report
    assert "Proposed exclusions for review: 1" in report and "**propose**" in report
    assert "Read-only" in report
    for passage in (BRIM, INTEGRATION, OTHER, NEUTRAL):
        assert passage not in report  # terms and counts only, never knowledge-base text


def test_sampling_reads_at_most_about_the_limit():
    assert audit.sample_stride(0, 300) == 1 and audit.sample_stride(300, 300) == 1
    assert audit.sample_stride(301, 300) == 2 and audit.sample_stride(32000, 300) == 107


def test_the_audit_script_is_read_only():
    source = (Path(__file__).resolve().parents[1] / "scripts" / "audit_kb_scope.py").read_text(encoding="utf-8")
    assert "SET TRANSACTION READ ONLY" in source
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|DROP|TRUNCATE|ALTER)\b", source)
    assert "commit(" not in source and ".add(" not in source and ".delete(" not in source
