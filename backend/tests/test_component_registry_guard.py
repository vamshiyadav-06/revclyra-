"""Registry components in the transaction guard: an SD table cannot be presented as part of SAP BRIM/CI.

Reported on 2026-12-10: a BRIM answer said billable items "are written to the CI staging tables (e.g.,
VBRK/VBRP-like structures in the CI schema)". VBRK/VBRP are the SD billing document header/item tables; CI keeps
billable items in its own billable item tables. The guard never saw the claim because all-letter names count as
identifiers only when registered, and the reference-mode guard removed only transaction/operation claims.
"""
import pytest

from backend.app.services.answer_guard import UNRESOLVED_HEADING
from backend.app.services.sap_entity_service import SAP_TECHNICAL_ENTITIES
from backend.app.services.sap_identifier_validator import (
    CRITICAL_STATUSES, extract_identifiers, sap_identifier_validator)
from backend.app.services.transaction_guard import guard_transaction_claims

EVIDENCE = [
    {"evidence_id": "E1", "chunk_text": "Convergent Invoicing: upstream systems transfer billable items to CI, where "
                                        "they are stored in the billable item tables of their billable item class "
                                        "until an invoicing run bills them."},
]
QUERY = "How does convergent invoicing work in SAP BRIM?"
REPORTED = ("1. **Data collection** — Billing‑relevant items are written to the CI staging tables (e.g., "
            "**VBRK/VBRP**‑like structures in the CI schema) by the upstream components.")


def _statuses(sentence):
    return {(c.identifier, c.status) for c in sap_identifier_validator.validate_sentence(sentence, EVIDENCE, query=QUERY)}


def test_sd_billing_and_sales_tables_are_registered_with_their_module():
    for code in ("vbrk", "vbrp", "vbak", "vbap"):
        entity = SAP_TECHNICAL_ENTITIES[code]
        assert entity["type"] == "table"
        assert entity["component"] == "SAP Sales and Distribution (SD)"
    found = {(i.value, i.id_type) for i in extract_identifiers("CI stores billable items in tables VBRK and VBRP.")}
    assert {("VBRK", "table"), ("VBRP", "table")} <= found


@pytest.mark.parametrize("sentence", [
    REPORTED,
    "CI stores billable items in tables VBRK and VBRP.",
    "In SAP BRIM, invoicing documents are saved in VBRK and VBRP.",
    "Billable items from Convergent Charging are written to VBRP before the invoicing run.",
    "The FI-CA contract account items are kept in VBAP.",
])
def test_an_sd_table_presented_as_part_of_brim_is_a_critical_conflict_and_removed(sentence):
    conflicts = {identifier for identifier, status in _statuses(sentence) if status == "component_conflict"}
    assert conflicts
    assert "component_conflict" in CRITICAL_STATUSES
    out = guard_transaction_claims(QUERY, sentence, EVIDENCE)
    assert out["applied"] is True
    assert len(out["removed_claims"]) == 1 and sentence.endswith(out["removed_claims"][0])  # list prefix dropped
    body, _, notes = out["answer"].partition(UNRESOLVED_HEADING)
    assert not any(code in body for code in conflicts)
    assert "belongs to a different SAP module, not to SAP BRIM / Convergent Invoicing" in notes


def test_the_reported_answer_keeps_its_other_steps():
    answer = ("Convergent Invoicing (CI) consolidates billable items into a single invoice.\n\n" + REPORTED)
    out = guard_transaction_claims(QUERY, answer, EVIDENCE)
    assert out["applied"] is True
    body, _, notes = out["answer"].partition(UNRESOLVED_HEADING)
    assert "VBRK" not in body and "VBRP" not in body
    assert "consolidates billable items into a single invoice" in body
    assert "`VBRK` belongs to a different SAP module" in notes


@pytest.mark.parametrize("sentence", [
    "In SAP SD, billing documents are stored in VBRK (header) and VBRP (items).",
    "CI invoicing documents are not stored in VBRK or VBRP.",
    "Unlike SD, where billing documents live in VBRK, CI keeps invoicing documents in its own tables.",
    "CI can create SD billing documents (VBRK/VBRP) through the SD integration.",
    "Convergent Invoicing does not use the Sales and Distribution tables VBRK and VBRP.",
    "Sales orders are stored in VBAK and VBAP.",
])
def test_correct_mentions_of_sd_tables_are_not_conflicts(sentence):
    assert not any(status == "component_conflict" for _, status in _statuses(sentence))
    assert guard_transaction_claims(QUERY, sentence, EVIDENCE)["applied"] is False


def test_strict_grounding_reports_the_conflict_as_a_critical_failure():
    from backend.app.services.grounding_service import grounding_service

    result = grounding_service.verify_answer(QUERY, "CI stores billable items in tables VBRK and VBRP.", EVIDENCE)
    statuses = {(f.get("identifier"), f.get("status")) for f in result["critical_failures"]}
    assert ("VBRK", "component_conflict") in statuses
    assert result["passes_grounding_gate"] is False


def test_limitation_statements_are_not_conflicts():
    sentence = "It is not confirmed by the retrieved documentation whether CI uses VBRK."
    assert not any(status == "component_conflict" for _, status in _statuses(sentence))
