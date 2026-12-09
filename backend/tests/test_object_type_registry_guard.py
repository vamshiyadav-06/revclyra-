"""Registry object types in the transaction guard: a database table can never be presented as a transaction.

Object types and purposes are from public SAP object catalogues (sapdatasheet.org, tcodesearch.com), verified
2026-12-09; see docs/SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md.
"""
import pytest

from backend.app.services import answer_guard
from backend.app.services.sap_entity_service import SAP_TECHNICAL_ENTITIES
from backend.app.services.sap_identifier_validator import (
    CRITICAL_STATUSES, extract_identifiers, sap_identifier_validator)
from backend.app.services.transaction_guard import guard_transaction_claims

# Realistic retrieval: the master T-code list names COMM_PRODUCT in a row next to the word "transaction".
EVIDENCE = [
    {"evidence_id": "E1", "chunk_text": "FP08 Reverse Document: reverses a posted FI-CA document and resets the "
                                        "clearing of the items it cleared."},
    {"evidence_id": "E2", "chunk_text": "Transaction / object list: COMMPR01 Product Workbench maintains products. "
                                        "COMM_PRODUCT transaction data table for products."},
    {"evidence_id": "E3", "chunk_text": "FPVA Dunning Proposal: creates a dunning proposal for overdue items."},
]


def _statuses(sentence, evidence=EVIDENCE):
    return {(c.identifier, c.status) for c in sap_identifier_validator.validate_sentence(sentence, evidence)}


def test_registry_types_match_the_verified_catalogue():
    assert SAP_TECHNICAL_ENTITIES["fkkinv_rev_s"]["type"] == "tcode"  # was mis-typed as a Fiori app
    assert SAP_TECHNICAL_ENTITIES["comm_product"]["type"] == "table"
    for code in ("commpr01", "fpr1", "fkkinv_ma"):
        assert SAP_TECHNICAL_ENTITIES[code]["type"] == "tcode"
    assert extract_identifiers("FKKINV_REV_S reverses invoicing documents.")[0].id_type == "transaction"


@pytest.mark.parametrize("sentence", [
    "Use transaction COMM_PRODUCT to maintain products in SAP Subscription Order Management.",
    "Run the COMM_PRODUCT transaction to maintain products.",
    "Open t-code COMM_PRODUCT and edit the product.",
])
def test_a_table_presented_as_a_transaction_is_a_critical_conflict(sentence):
    assert ("COMM_PRODUCT", "object_type_conflict") in _statuses(sentence)
    assert "object_type_conflict" in CRITICAL_STATUSES
    out = guard_transaction_claims("How do I maintain products?", sentence, EVIDENCE)
    assert out["applied"] is True
    assert "COMM_PRODUCT" not in out["answer"].split("\n\n")[0]


@pytest.mark.parametrize("sentence", [
    "COMM_PRODUCT is a table, not a transaction.",
    "Use SE16 table COMM_PRODUCT to inspect product records.",
    "Product data is stored in table COMM_PRODUCT.",
])
def test_correct_mentions_of_the_table_are_not_conflicts(sentence):
    assert not any(status == "object_type_conflict" for _, status in _statuses(sentence))


def test_a_transaction_named_as_a_table_is_a_conflict_but_a_tcode_followed_by_a_table_is_not():
    assert ("FP08", "object_type_conflict") in _statuses("Read table FP08 for reversed documents.")
    assert not any(s == "object_type_conflict" for _, s in _statuses("Use SE16 table COMM_PRODUCT to view products."))


def test_supported_transaction_is_kept_and_unsupported_claims_are_removed():
    query = "How do I reverse an FI-CA document?"
    kept = guard_transaction_claims(query, "Use transaction FP08 to reverse a posted FI-CA document.", EVIDENCE)
    assert kept["applied"] is False
    assert guard_transaction_claims(query, "Use transaction COMMPR01 to maintain products.", EVIDENCE)["applied"] is False

    wrong_purpose = guard_transaction_claims(query, "Use transaction FP08 to create a dunning proposal.", EVIDENCE)
    assert wrong_purpose["applied"] is True
    invented = guard_transaction_claims(query, "Use transaction FP08_ZZX to reverse a posted FI-CA document.", EVIDENCE)
    assert invented["applied"] is True
    absent = guard_transaction_claims(query, "Use transaction FKKQQ_PRT to print the billable item audit log.", EVIDENCE)
    assert absent["applied"] is True


def test_only_the_conflicting_identifier_is_flagged_among_several():
    statuses = _statuses("Use transaction FP08 to reverse a posted FI-CA document, then run transaction COMM_PRODUCT.")
    conflicts = {identifier for identifier, status in statuses if status == "object_type_conflict"}
    assert conflicts == {"COMM_PRODUCT"}


def test_limitation_statements_are_not_conflicts():
    sentence = "It is unclear whether transaction COMM_PRODUCT exists; this could not be verified."
    assert sap_identifier_validator.is_limitation_statement(sentence)
    assert not any(s == "object_type_conflict" for _, s in _statuses(sentence))


def test_the_user_sees_why_the_step_was_removed():
    assert "object_type_conflict" in answer_guard._USER_MESSAGES
    out = guard_transaction_claims("How do I maintain products?",
                                   "Use transaction COMM_PRODUCT to maintain products.", EVIDENCE)
    assert "is not a transaction" in out["answer"]


# Purpose verbs outside the operation families ("transfer", "process", "start") ------------------------------
PURPOSE_EVIDENCE = [
    {"evidence_id": "E1", "chunk_text": "T-codes on connected SAP systems FKKBIXBIT_MON SAP GUI transaction / CI. "
                                        "Purpose: FKKBIXBIT_MON displays billable items in Convergent Invoicing."},
    {"evidence_id": "E2", "chunk_text": "FP05 Process Payment Lot: processes the payments of a payment lot."},
    {"evidence_id": "E3", "chunk_text": "FKKBIXBIT02_TRANS_MA transfers raw data to billable items (mass run)."},
]


def test_an_unlisted_purpose_verb_must_appear_in_the_evidence_for_that_identifier():
    # Shared nouns ("billable items") used to carry this wrong purpose through word overlap.
    wrong = "Use transaction FKKBIXBIT_MON to transfer raw data to billable items."
    assert ("FKKBIXBIT_MON", "operation_not_evidenced") in _statuses(wrong, PURPOSE_EVIDENCE)
    assert guard_transaction_claims("q", wrong, PURPOSE_EVIDENCE)["applied"] is True


@pytest.mark.parametrize("sentence", [
    "Use transaction FP05 to process a payment lot.",
    "Use transaction FKKBIXBIT02_TRANS_MA to transfer raw data to billable items.",
])
def test_an_unlisted_purpose_verb_documented_for_the_identifier_is_kept(sentence):
    assert guard_transaction_claims("q", sentence, PURPOSE_EVIDENCE)["applied"] is False


def test_the_purpose_verb_is_not_matched_by_a_short_prefix():
    # "transfer" must not be satisfied by "transaction" in the same passage.
    assert "transaction" in PURPOSE_EVIDENCE[0]["chunk_text"]
    wrong = "Use transaction FKKBIXBIT_MON to transfer billable items."
    assert guard_transaction_claims("q", wrong, PURPOSE_EVIDENCE[:1])["applied"] is True
