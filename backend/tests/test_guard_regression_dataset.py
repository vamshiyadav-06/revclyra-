"""Transaction-guard regression dataset (Phase 4, 2026-12-09) and the evidence-matching rules behind it.

The dataset (backend/evaluation/datasets/transaction_guard_regression_v1.jsonl) holds correct claims the evidence
supports, in several styles and wordings, and wrong ones: wrong purposes, tables presented as transactions,
invented/unsupported codes, unsupported purposes, release and conflict cases, and adversarial cases for each rule.
"""
from backend.app.services.sap_identifier_validator import (
    SAPIdentifierValidator,
    _entry_text,
    _required_objects,
    identifier_windows,
)
from backend.app.services.transaction_guard import guard_transaction_claims
from backend.evaluation.run_guard_regression_eval import evaluate


def _kb(text):
    return [{"chunk_text": text, "document_name": "kb.pdf", "source_type": "knowledge_base"}]


def test_dataset_has_no_false_acceptance():
    summary, rows = evaluate()
    accepted = [r["id"] for r in rows if r["expected"] == "remove" and not r["removed"]]
    assert summary["false_acceptance"]["n"] >= 35
    assert accepted == []


def test_dataset_has_no_false_rejection():
    summary, rows = evaluate()
    rejected = [(r["id"], r["statuses"]) for r in rows if r["expected"] == "keep" and r["removed"]]
    assert summary["false_rejection"]["n"] >= 30
    assert rejected == []


def test_window_clause_is_built_around_its_own_mention():
    text = ("Disambiguation for FP07: FP08 reverses a document; FP06 manually clears. "
            "FP08 — Reverse FI-CA document FI-CA T-code FP08 | Reverse.")
    windows = identifier_windows("FP08", _kb(text))
    assert [text[w.anchor:w.anchor + 4] for w in windows] == ["FP08"] * 3
    assert windows[0].text[windows[0].anchor:].startswith("FP08 reverses")
    assert windows[1].text[windows[1].anchor:].startswith("FP08 — Reverse")


def test_entry_body_stops_at_the_next_identifier():
    window = ("FPL9 — Account balance display FI-CA T-code FPL9 | Display. Review a partner account. "
              "Disambiguation for FPL9: CAA3 displays contract account master data.")
    title, body = _entry_text(window, "FPL9", 0)
    assert title.startswith("Account balance display")
    assert "Review a partner account" in body
    assert "master data" not in body


def test_entry_head_needs_a_separator():
    assert _entry_text("FP08 reverses a document.", "FP08", 0) is None
    assert _entry_text("DFKKOP-AUGST holds the clearing reason.", "DFKKOP", 0) is None


def test_required_objects_expand_abbreviations_and_drop_non_distinguishing_words():
    assert _required_objects(["posted", "fi-ca", "document"]) == (["document"], ["fi-ca"])
    assert _required_objects(["bit"]) == (["billable", "item"], [])
    assert _required_objects(["mass", "run"]) == (["mass"], [])
    # Nothing else names the object: the qualifier stays required.
    assert _required_objects(["run"]) == (["run"], [])
    assert _required_objects(["parked", "document"]) == (["parked", "document"], [])


def test_catalogue_entry_description_after_the_title_supports_the_claim():
    passages = _kb("FPVA — Dunning proposal run\nFI-CA T-code FPVA | Mass processing. Prepare proposed dunning cases.\n"
                   "Query intents → FPVA: select overdue items; generate dunning proposals.")
    out = guard_transaction_claims("q", "Use transaction FPVA to create a dunning proposal.", passages)
    assert out["applied"] is False


def test_negated_entry_clause_never_supports_a_claim():
    passages = _kb("FKKINV_MA — Invoicing - Parallel Mass\nCI T-code FKKINV_MA. Parallel invoicing via mass activity.\n"
                   "Disambiguation for FKKINV_MA: Not parallel billing FKKBIX_MA.")
    out = guard_transaction_claims("q", "Use transaction FKKINV_MA for parallel billing.", passages)
    assert out["applied"] is True


def test_nominalisation_in_an_entry_is_not_the_operation():
    passages = _kb("FKKINV_REV_S — Reverse invoicing document (individual)\nCI T-code FKKINV_REV_S. Reverse a single "
                   "invoicing document. After the reversal the billing documents are available for invoicing again.")
    assert guard_transaction_claims("q", "Use transaction FKKINV_REV_S to reverse billing documents.",
                                    passages)["applied"] is True
    assert guard_transaction_claims("q", "Use transaction FKKINV_REV_S to reverse a single invoicing document.",
                                    passages)["applied"] is False


def test_elliptic_object_borrows_nouns_not_verbs():
    passages = _kb("Disambiguation for FPE1: FPE2 changes an existing FI-CA document; FPE3 displays one.")
    assert guard_transaction_claims("q", "Use transaction FPE3 to display an FI-CA document.",
                                    passages)["applied"] is False
    assert guard_transaction_claims("q", "Use transaction FPE3 to change an FI-CA document.",
                                    passages)["applied"] is True


def test_parenthesised_title_does_not_replace_the_main_claim():
    passages = _kb("FPR1 — Create installment plan\nFI-CA T-code FPR1 | Create. Agree an installment plan.")
    assert guard_transaction_claims("q", "FPR1 (Create Installment Plan) is used to create a dunning proposal.",
                                    passages)["applied"] is True
    assert guard_transaction_claims("q", "FPR1 (Create Installment Plan) is used to create an installment plan.",
                                    passages)["applied"] is False


def test_successor_named_in_an_obsolescence_note_is_not_contradicted():
    passages = _kb("Release note: FKKINV_M is obsolete in SAP S/4HANA and replaced by FKKINV_MA for parallel invoicing.")
    passages += _kb("FKKINV_MA — Invoicing - Parallel Mass\nCI T-code FKKINV_MA. Parallel invoicing via mass activity.")
    query = "How do I run mass invoicing in SAP S/4HANA?"
    assert guard_transaction_claims(query, "In SAP S/4HANA, use transaction FKKINV_MA for parallel invoicing.",
                                    passages)["applied"] is False
    obsolete = _kb("FKKINV_M — Mass invoicing run\nCI T-code FKKINV_M. Start invoicing for many contract accounts.")
    assert guard_transaction_claims(query, "Use transaction FKKINV_M to start invoicing for many contract accounts.",
                                    obsolete + passages)["applied"] is True


def test_negated_advice_is_not_a_successor_reference():
    passages = _kb("Do not use XK02 in SAP S/4HANA; it is obsolete and replaced by BP for supplier maintenance.")
    passages += _kb("In SAP ECC, transaction XK02 changes vendor master data.")
    out = guard_transaction_claims("How do I change a vendor in SAP S/4HANA?", "Use transaction XK02 to change a vendor.",
                                   passages)
    assert out["applied"] is True


def test_module_scope_must_appear_in_the_window():
    passages = _kb("FP08 — Reverse FI-CA document\nFI-CA T-code FP08 | Reverse. Reverse a contract accounting document.")
    assert guard_transaction_claims("q", "Use transaction FP08 to reverse a posted FI-CA document.",
                                    passages)["applied"] is False
    assert guard_transaction_claims("q", "Use transaction FP08 to reverse a RAR document.", passages)["applied"] is True


def test_abbreviations_do_not_merge_different_objects():
    bits = _kb("FKKBIXBIT_MON — Display billable items\nCI T-code FKKBIXBIT_MON. Monitor and display billable items (BITs).")
    assert guard_transaction_claims("q", "Use FKKBIXBIT_MON to display BITs.", bits)["applied"] is False
    assert guard_transaction_claims("q", "Use transaction FKKBIXBIT_MON to display consumption items.",
                                    bits)["applied"] is True


def test_validator_reports_verified_operation_for_entry_support():
    passages = _kb("SAP BRIM | Volume 07\nFARR_RAI_MON\nPurpose - FARR_RAI_MON: Track and investigate RAIs in classic "
                   "Revenue Accounting inbound processing.")
    checks = SAPIdentifierValidator().validate_sentence(
        "Use transaction FARR_RAI_MON to monitor revenue accounting items.", passages)
    farr = [c for c in checks if c.identifier == "FARR_RAI_MON"]
    assert farr and farr[0].status == "verified" and farr[0].operation == "display"
