"""Transaction-guard regression dataset (Phase 4, 2026-12-09) and the evidence-matching rules behind it.

The dataset (backend/evaluation/datasets/transaction_guard_regression_v1.jsonl) holds correct claims the evidence
supports, in several styles and wordings, and wrong ones: wrong purposes, tables presented as transactions,
invented/unsupported codes, unsupported purposes, release and conflict cases, and adversarial cases for each rule.
"""
import pytest

from backend.app.services.sap_identifier_validator import (
    EvidenceWindow,
    SAPIdentifierValidator,
    _entry_text,
    _names_purpose,
    _naming_process_nouns,
    _required_objects,
    _verb_stem,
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


def test_activity_is_generic_only_in_a_mass_activity():
    # A "mass activity" is a mass run; "dunning activities" are what FPVB executes, not FPVA's dunning proposal run.
    # The object words and their thresholds are unchanged; the naming noun is an extra requirement on top.
    assert _required_objects(["mass", "activity"]) == (["mass"], [])
    assert _required_objects(["dunning", "activity"]) == (["dunning"], [])
    assert _naming_process_nouns(["mass", "activity"]) == []
    assert _naming_process_nouns(["dunning", "activity"]) == ["activity"]


def test_a_naming_activity_never_lowers_the_purpose_threshold():
    # Before Phase 4 this needed two of payment/lot/correction; "activity" must not count toward them.
    assert not _names_purpose("fp06 is used to process payment activities", _verb_stem("process"),
                              ["payment", "lot", "correction", "activity"])


def test_a_naming_activity_never_lowers_the_operation_threshold():
    window = EvidenceWindow(0, "E1", "FPXX: create billing document activities for the contract account.",
                            "knowledge_base")
    assert SAPIdentifierValidator._operation_support(
        "FPXX", "create", ["billing", "document", "correction", "activity"], [window]) == []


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


RAI_QUESTION = ("Which transaction code is used to monitor Revenue Accounting Items (RAIs) and check their processing "
                "status and errors in SAP RAR?")
RAI_CARD = ("FARR_RAI_MON\nSAP BRIM RAR / FI-RA | T-code | Source context: S/4HANA\n"
            "Purpose - FARR_RAI_MON: Track and inspect classic inbound RAIs, including processing issues.\n"
            "Distinction: Classic monitor, not the contract master viewer or optimized Fiori RAI management.")


@pytest.mark.parametrize("answer", [
    "**Transaction code:** **`FARR_RAI_MON`**",                      # the knowledge base writes "T-code"
    "Transaction code: FARR_RAI_MON",
    "**T-code:** `FARR_RAI_MON`",
    "**FARR_RAI_MON** is the standard monitor for classic inbound RAIs in SAP RAR (FI-RA).",
    "Run `FARR_RAI_MON` to view RAIs, their processing status and error messages.",
])
def test_documented_rai_monitor_answers_are_kept(answer):
    assert guard_transaction_claims(RAI_QUESTION, answer, _kb(RAI_CARD))["applied"] is False


def test_a_t_code_label_is_kept_when_the_evidence_says_transaction():
    passages = _kb("Use transaction FARR_RAI_MON to monitor revenue accounting items.")
    assert guard_transaction_claims(RAI_QUESTION, "T-code: FARR_RAI_MON", passages)["applied"] is False


@pytest.mark.parametrize("answer", [
    "Transaction code: FP08",                                        # not in the evidence
    "Transaction code FARR_RAI_MON posts customer invoices.",
    "**FARR_RAI_MON** is the standard monitor for dunning notices.",
    "Run `FARR_RAI_MON` to view invoices, their dunning level and payment terms.",
])
def test_unsupported_rai_monitor_answers_are_still_removed(answer):
    assert guard_transaction_claims(RAI_QUESTION, answer, _kb(RAI_CARD))["applied"] is True


# Tables presented as transactions, and plain launch steps ---------------------------------------------------
TABLE_CARD = ("FARR_D_ITEM_PROC\nSAP BRIM RAR / FI-RA | Database table | Source context: S/4HANA 2025 FPS01\n"
              "Purpose - FARR_D_ITEM_PROC: Accounting principles for which a partially processed postponed item "
              "succeeded.")


def _rai_guard(answer):
    """FARR_D_POSTING is a registry table; FARR_D_ITEM_PROC is a table only according to the knowledge base."""
    return guard_transaction_claims(RAI_QUESTION, answer, _kb(RAI_CARD) + _kb(TABLE_CARD))


@pytest.mark.parametrize("code", ["FARR_D_POSTING", "FARR_D_ITEM_PROC"])
@pytest.mark.parametrize("template", [
    "Transaction code: {}",
    "**Transaction code:** **`{}`**",
    "**T-code:** `{}`",
    "- **Transaction** \u2013 `{}`",
    "The transaction code is **{}**.",
    "The transaction code used to monitor RAIs in SAP RAR is **{}**.",
    "Transaction codes: FARR_RAI_MON, {}",
    "Use transaction {}.",
    "Run transaction `{}`.",
    "1. **Access {}**: Navigate to the transaction in your SAP system.",
    "Execute `{}` in the SAP RAR system.",
])
def test_a_table_presented_as_a_transaction_is_removed(template, code):
    result = _rai_guard(template.format(code))
    assert result["applied"] is True
    assert f"`{code}` is not a transaction" in result["answer"]


@pytest.mark.parametrize("answer", ["Transaction code: ZFOO_BAR", "The transaction code is **ZFOO_BAR**."])
def test_a_labelled_transaction_code_absent_from_the_evidence_is_removed(answer):
    assert _rai_guard(answer)["applied"] is True


@pytest.mark.parametrize("answer", [
    "FARR_D_ITEM_PROC is a table, not a transaction.",
    "Related tables for this transaction: FARR_D_ITEM_PROC",
    "**Tables read by the transaction:** FARR_D_POSTING, FARR_D_ITEM_PROC",
    "The transaction data table is FARR_D_ITEM_PROC.",
    "Transaction FARR_RAI_MON reads the table: FARR_D_ITEM_PROC",
    "Transaction FARR_RAI_MON: FARR_D_ITEM_PROC is updated.",
    "Use SE16 to open table FARR_D_ITEM_PROC.",
    "Open table `FARR_D_ITEM_PROC` in the table display transaction.",
])
def test_a_table_named_correctly_next_to_a_transaction_is_not_a_type_conflict(answer):
    checks = SAPIdentifierValidator().validate_sentence(answer, _kb(RAI_CARD) + _kb(TABLE_CARD))
    assert not [c for c in checks if c.status == "object_type_conflict"]


def test_evidence_that_also_calls_the_object_a_transaction_is_not_a_type_conflict():
    passages = _kb(TABLE_CARD) + _kb("Use transaction FARR_D_ITEM_PROC to inspect postponed items.")
    checks = SAPIdentifierValidator().validate_sentence("Use transaction FARR_D_ITEM_PROC.", passages)
    assert not [c for c in checks if c.status == "object_type_conflict"]


@pytest.mark.parametrize("answer", [
    "1.  **Access the Monitor:** Execute `FARR_RAI_MON` in the SAP RAR system.",
    "1.  **Access FARR_RAI_MON**: Navigate to the transaction in your SAP RAR system.",
    "Run transaction `FARR_RAI_MON`.",
    "Launch `FARR_RAI_MON`.",
    "Enter `FARR_RAI_MON` in the command field and press Enter.",
    "Start transaction FARR_RAI_MON from the SAP Easy Access menu.",
    "Log on to the SAP system and open FARR_RAI_MON.",
    "1.  **Access FARR_RAI_MON**: Navigate to the transaction in your SAP RAR environment (S/4HANA or ERP with RAR "
    "add-on).",
])
def test_a_plain_launch_step_for_a_documented_transaction_is_kept(answer):
    assert _rai_guard(answer)["applied"] is False


@pytest.mark.parametrize("answer", [
    "Execute ZFOO_BAR in the SAP RAR system.",                               # invented
    "Run transaction FP08 in the SAP RAR system.",                           # real, not in the evidence
    "Execute FARR_RAI_MON to delete contracts.",                             # wrong purpose
    "Execute `FARR_RAI_MON` in the SAP RAR system and post the invoices.",
    "Run transaction FARR_RAI_MON to dun the customers.",
])
def test_a_launch_step_with_an_unsupported_code_or_purpose_is_still_removed(answer):
    assert _rai_guard(answer)["applied"] is True


def test_a_launch_step_does_not_bypass_the_documented_kind_or_the_release_check():
    reversal = _kb("FP08 - Reverse Document: reverses a posted FI-CA document.")
    assert guard_transaction_claims("q", "Run FP08 to monitor the system.", reversal)["applied"] is True
    obsolete = _kb("Transaction XK02 is not available in SAP S/4HANA; it changed the vendor master.")
    assert guard_transaction_claims("How in SAP S/4HANA?", "Run transaction XK02 in the SAP system.",
                                    obsolete)["applied"] is True


# A noun in the opening words is not the claimed operation -----------------------------------------------------
RECON_CARD = ("FARR_RAI_RECON\nSAP BRIM RAR / FI-RA | T-code | Source context: RAR add-on; RAR 1.3 FP07\n"
              "Purpose - FARR_RAI_RECON: Compare RAIs with the revenue contracts derived from them.\n"
              "Distinction: Internal RAI-to-contract consistency, not sender-to-RAI reconciliation.")


def _recon_guard(answer):
    return guard_transaction_claims(RAI_QUESTION, answer, _kb(RAI_CARD) + _kb(RECON_CARD))


@pytest.mark.parametrize("answer", [
    # The two live answers that lost a correct sentence.
    "**Reference:** The RAI monitor is defined as **FARR_RAI_MON** for tracking and inspecting classic inbound RAIs, "
    "including processing issues [E5].",
    "*   For reconciliation issues between RAIs and revenue contracts, use **FARR_RAI_RECON** to compare RAIs with "
    "the derived revenue contracts [E1].",
    "For posting errors, use transaction FARR_RAI_MON to inspect inbound RAIs.",
    "After the billing run, execute `FARR_RAI_MON` to track inbound RAIs.",
    "During invoicing runs, transaction FARR_RAI_MON is used to inspect RAIs.",
    "The display transaction is called **FARR_RAI_MON** and is used for inspecting RAIs.",
    "*Other related monitors* (e.g., `FARR_RAI_RECON` for RAI\u2011contract reconciliation) exist, but "
    "**`FARR_RAI_MON`** is the primary tool for checking the issues of individual RAIs.",
])
def test_a_noun_before_the_code_does_not_replace_the_stated_purpose(answer):
    assert _recon_guard(answer)["applied"] is False


@pytest.mark.parametrize("answer", [
    "For reconciliation issues between RAIs and revenue contracts, use **FARR_RAI_RECON** to post customer invoices.",
    "For reconciliation issues, use **FARR_RAI_RECON** to compare payments with bank statements.",   # verb only
    "The RAI monitor is defined as **FARR_RAI_MON** for tracking and inspecting dunning notices.",
    "After the billing run, execute `FARR_RAI_MON` to reverse FI-CA documents.",
    "For posting errors, use transaction FARR_RAI_MON to check dunning levels.",
    "Other related monitors exist, but **`FARR_RAI_MON`** is the primary tool for checking dunning levels.",
    "Other related monitors exist, but **`FARR_RAI_MON`** is the primary tool for reversing RAIs.",
    "For reversing invoices, use FARR_RAI_MON to view RAIs.",              # a verb in the opening is still a claim
    "For reconciliation, use FARR_RAI_MON.",                                # no other purpose: the noun is the claim
])
def test_a_wrong_purpose_after_a_noun_is_still_removed(answer):
    assert _recon_guard(answer)["applied"] is True


LOCK_CARD = ("FPF2\nSAP BRIM FI-CA | T-code | Source context: SAP ERP\n"
             "Purpose - FPF2: Close a reconciliation key in the documented SAP Easy Access process.")
INTERFACE_CARD = ("/AIF/ERR\nSAP BRIM RAR / FI-RA | T-code | Source context: S/4HANA\n"
                  "Purpose - /AIF/ERR: Monitor and handle supported inbound interface messages.")


@pytest.mark.parametrize("answer, card, removed", [
    # The guard repeats FP*/FKK* codes in front of the sentence; the mention that states the purpose counts.
    ("After the billing run, execute `FPF2` to close a reconciliation key.", LOCK_CARD, False),
    ("After the billing run, execute `FPF2` to print dunning notices.", LOCK_CARD, True),
    # "monitor and handle messages": the object follows the second verb.
    ("For reconciliation issues, use **/AIF/ERR** to monitor and handle inbound interface messages.",
     INTERFACE_CARD, False),
    ("For reconciliation issues, use **/AIF/ERR** to monitor and handle dunning notices.", INTERFACE_CARD, True),
])
def test_the_mention_and_the_object_of_the_stated_purpose_are_used(answer, card, removed):
    assert guard_transaction_claims("q", answer, _kb(card))["applied"] is removed


@pytest.mark.parametrize("phrase", ["missing document types", "existing entries", "pending items"])
def test_an_adjective_after_for_is_not_a_purpose(phrase):
    passages = _kb("DFKKINVDOC_P\nSAP BRIM CI | Database table\nPurpose - DFKKINVDOC_P: Posting data of invoicing documents.")
    answer = f"After the first check, examine DFKKINVDOC_P for {phrase}."
    assert guard_transaction_claims("q", answer, passages)["applied"] is False


# Codes that only the documentation calls a transaction (none of these is in the registry) ------------------------
REV_POST_CARD = ("FARR_REV_POST\nSAP BRIM RAR / FI-RA | T-code | Source context: S/4HANA\n"
                 "Purpose - FARR_REV_POST: Execute the revenue posting run.")
SARA_CARD = ("SARA\nSAP BRIM RAR / FI-RA | T-code | Source context: S/4HANA\n"
             "Purpose - SARA: Administer archiving of revenue accounting contracts.")
CLOSING_TABLE_CARD = ("FARR_D_ITEM_PROC\nSAP BRIM RAR / FI-RA | Database table | Source context: S/4HANA\n"
                      "Purpose - FARR_D_ITEM_PROC: Accounting principles of a postponed item.")


def _documented_guard(answer):
    cards = (RECON_CARD, REV_POST_CARD, SARA_CARD, INTERFACE_CARD, CLOSING_TABLE_CARD)
    return guard_transaction_claims("q", answer, [p for card in cards for p in _kb(card)])


@pytest.mark.parametrize("answer", [
    "Use FARR_RAI_RECON to compare payments with bank statements.",
    "FARR_RAI_RECON is used to post customer invoices.",
    "**FARR_REV_POST** is used to inspect application logs.",
    "`/AIF/ERR` is used to mark contracts complete.",
    "Use FARR_REV_POST to access the replication configuration.",
    "Use SARA to replicate master data objects.",
    "**SARA** is used to reverse dunning notices.",
    "FARR_REV_POST lets you display dunning notices.",
    "**Transaction:** **`FARR_RAI_RECON`** \u2013 posts customer invoices.",
    "FARR_RAI_RECON posts customer invoices.",                                     # the purpose without "is used to"
    "**FARR_REV_POST** deletes revenue contracts.",
    "SARA transfers dunning notices.",
    "FARR_RAI_RECON executes the dunning run for customers.",
    "`/AIF/ERR` prints inbound interface messages.",
    "FARR_RAI_RECON runs customer invoicing.",
    "Use `/AIF/ERR` to print inbound interface messages.",                         # the right object, another action
    "FARR_RAI_RECON is used to print RAIs and revenue contracts.",
])
def test_a_wrong_purpose_is_removed_when_only_the_documentation_calls_the_code_a_transaction(answer):
    assert _documented_guard(answer)["applied"] is True


@pytest.mark.parametrize("answer", [
    "Use FARR_RAI_RECON to compare RAIs with the revenue contracts.",
    "FARR_RAI_RECON is used to match RAIs with revenue contracts.",               # another verb, the same object
    "**FARR_REV_POST** is used to execute the revenue posting run.",
    "Use FARR_REV_POST to start the revenue posting run.",
    "`/AIF/ERR` is used to monitor inbound interface messages.",
    "Use SARA to administer the archiving of revenue accounting contracts.",
    "FARR_RAI_RECON compares RAIs with the revenue contracts.",
    "**Transaction:** **`FARR_RAI_RECON`** \u2013 compares Revenue Accounting Items (RAIs) with the revenue contracts "
    "derived from them in SAP RAR.",
    "**`/AIF/ERR`** allows you to monitor inbound interface messages.",
    "**FARR_REV_POST** runs the revenue posting run.",
    "After FARR_REV_POST runs, check the log.",                                    # no object: not a purpose
    "FARR_REV_POST runs in the background.",
    "FARR_REV_POST runs are scheduled daily.",
    "SARA is listed for this area.",                                               # no purpose stated
    "FARR_REV_POST and FARR_RAI_RECON are both available in SAP RAR.",
    "FARR_D_ITEM_PROC is used to keep the accounting principles of postponed items.",   # a table, not a transaction
    "BRIM is used to bill customers.",                                             # a product name, not a code
])
def test_a_documented_or_unchecked_statement_about_such_a_code_is_kept(answer):
    assert _documented_guard(answer)["applied"] is False


def _card(code, purpose):
    return _kb(f"{code}\nSAP BRIM RAR / FI-RA | T-code | Source context: S/4HANA\nPurpose - {code}: {purpose}")


@pytest.mark.parametrize("code, purpose, right, wrong", [
    ("FARR_CHECK_CONS", "Check consistency between sender data and RAIs.", "review consistency between sender data and RAIs",
     "review dunning notices"),
    ("FKKCC_MD_COM", "Compare FI-CA master data with its SAP CC data.", "reconcile FI-CA master data with its SAP CC data",
     "reconcile bank statements"),
    ("FARR_PERIOD_IN_CLOSE", "Set multiple revenue accounting periods into closing status.",
     "change multiple revenue accounting periods into closing status", "change customer addresses"),
    ("FP04", "Perform FI-CA write-offs.", "carry out FI-CA write-offs", "carry out dunning runs"),
    ("SLG2", "Remove expired application log entries.", "clean up expired application log entries", "clean up contracts"),
    ("FP_RAI_OL", "Prepare operative load of provider contract data.", "set up operative load of provider contract data",
     "set up bank accounts"),
    ("FARR_RAI_RECON", "Compare RAIs with the revenue contracts.", "check RAIs against the revenue contracts",
     "check dunning levels"),
    ("FPRW", "Execute FI-CA value adjustments.", "perform FI-CA value adjustments", "perform bank transfers"),
])
@pytest.mark.parametrize("template", ["Use {} to {}.", "{} is used to {}.", "**{}** lets you {}."])
def test_the_same_operation_in_other_words_is_kept(template, code, purpose, right, wrong):
    assert guard_transaction_claims("q", template.format(code, right), _card(code, purpose))["applied"] is False
    assert guard_transaction_claims("q", template.format(code, wrong), _card(code, purpose))["applied"] is True


def test_a_registry_transaction_with_the_right_object_but_another_action_is_still_removed():
    assert guard_transaction_claims("q", "Use transaction FARR_RAI_MON to print inbound RAIs.",
                                    _kb(RAI_CARD))["applied"] is True


@pytest.mark.parametrize("answer", [
    "FKKINV_MON monitors the invoicing runs of Convergent Invoicing.",
    "Use transaction FKKINV_MON to monitor the invoicing runs of Convergent Invoicing.",
])
def test_the_product_name_is_not_a_required_object(answer):
    passages = _kb("Run transaction FKKINV_MON to monitor the invoicing runs of Convergent Invoicing.")
    assert guard_transaction_claims("q", answer, passages)["applied"] is False
