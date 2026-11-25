"""BRIM knowledge folders, Task 1: the pure document classifier (no database).

Spec: docs/superpowers/specs/2026-11-24-brim-knowledge-folders-design.md §5.2 and §10.1 (content first;
filename priors are supporting evidence only).
"""

from backend.app.knowledge.brim_classifier import (
    CATEGORY_IDS,
    CATEGORY_NAMES,
    classify_chunks,
    normalise_filename,
)

SOM = ("The provider contract is created from the solution quotation and distributed through "
       "order distribution infrastructure.")
CC = ("Convergent Charging rates usage with the charge plan; the chargeable item is passed on after "
      "rating logic.")
CI = "Convergent Invoicing groups billable items into a billing document during the billing process."
FICA = ("In contract accounts receivable and payable the dunning procedure works on open items of the "
        "contract account.")
INTEG = CC + " " + CI  # two modules of comparable strength in one chunk
WEAK = "This chapter describes the configuration steps."


def test_category_order_and_names():
    assert CATEGORY_IDS == ("som", "cc", "ci", "fica", "cm", "rar", "cross_module", "unclassified")
    assert CATEGORY_NAMES["fica"] == "FI-CA: Contract Accounts Receivable & Payable"
    assert CATEGORY_NAMES["unclassified"] == "Unclassified Documents"


def test_no_chunks_is_not_chunked():
    r = classify_chunks([], "x.pdf")
    assert (r.category, r.reason, r.confidence) == ("unclassified", "not_chunked", 0.0)


def test_single_module_document():
    r = classify_chunks([SOM] * 8 + ["Intro page."] * 2, "som_guide.pdf")
    assert r.category == "som" and r.reason == "classified" and r.confidence >= 0.6


def test_abbreviations_alone_never_classify():
    text = "CI CI CI CC CC RAR RAR ODI FI-CA FICA SOM CM BIT CIT POB SSP RAI CDR"
    r = classify_chunks([text] * 10, "notes.pdf")
    assert (r.category, r.reason) == ("unclassified", "weak_evidence")


def test_cloud_integration_manual_is_not_ci():
    ci_cloud = ("SAP Cloud Integration (CI) iFlow design: configure the integration flow, CPI adapters, "
                "message mapping and the CI tenant. CI monitoring shows message processing logs.")
    r = classify_chunks([ci_cloud] * 20, "SAP CI1.pdf")
    assert (r.category, r.reason) == ("unclassified", "weak_evidence")


def test_integration_document_is_cross_module():
    r = classify_chunks([INTEG] * 6 + [CC] * 2 + [CI] * 2, "flow.pdf")
    assert r.category == "cross_module"
    assert {"CC", "CI"} <= set(r.secondary_modules)


def test_brim_overview_goes_to_cross_module():
    overview = ("SAP Billing and Revenue Innovation Management (SAP BRIM) covers the end-to-end "
                "order-to-cash process for subscriptions.")
    assert classify_chunks([overview] * 10, "overview.pdf").category == "cross_module"


def test_filename_prior_is_supporting_only():
    # 'SAP CC.pdf' is a known CC document, but content without CC evidence is never filed by name (§10.1).
    assert classify_chunks([WEAK] * 10, "SAP CC.pdf").category == "unclassified"


def test_wrong_filename_does_not_override_content():
    # A FI-CA handbook uploaded under a CC document's name is filed by its content.
    assert classify_chunks([FICA] * 10, "SAP CC.pdf").category == "fica"


def test_filename_prior_tips_balanced_content():
    # Equal CC and CI evidence; the renamed upload of a known CC document tips it to CC.
    balanced = [CC] * 5 + [CI] * 5
    assert classify_chunks(balanced, "unknown.pdf").category == "cross_module"
    assert classify_chunks(balanced, "SAP_CC_3fa9c1.pdf").category == "cc"


def test_normalise_filename_strips_upload_rewrites():
    original = "SAP Revenue Recognition (RAR) Processing Flow, Exemptions, Reversals & System Integration.pdf"
    uploaded = "SAP Revenue Recognition _RAR_ Processing Flow_ Exemptions_ Reversals _ System Integration_a1b2c3.pdf"
    assert normalise_filename(original) == normalise_filename(uploaded)
    assert normalise_filename("SAP_CC_3fa9c1.pdf") == normalise_filename("SAP CC.pdf") == "sap cc"


def test_secondary_modules_listed():
    r = classify_chunks([SOM] * 7 + [CC] * 2 + ["x"], "som.pdf")
    assert r.category == "som" and r.secondary_modules == ["CC"]


def test_module_shares_are_fractions_of_all_chunks():
    r = classify_chunks([SOM] * 6 + [FICA] * 2 + [WEAK] * 2, "doc.pdf")
    assert r.module_shares["SOM"] == 0.6 and r.module_shares["FI-CA"] == 0.2
    assert r.module_shares["integration"] == 0.0 and r.module_shares["general"] == 0.0


TOC = "Table of contents. Chapter 1 ......... 3"


def test_documents_without_module_evidence_are_never_filed_in_som():
    # Checkpoint 1 review H1: a zero top share used to fall through to the first module (SOM).
    general = "SAP BRIM overview of the solution."
    assert classify_chunks([general] * 2 + [TOC] * 8, "a.pdf").category == "cross_module"
    assert classify_chunks([INTEG] * 2 + [TOC] * 8, "b.pdf").category == "cross_module"


def test_generic_business_words_are_not_module_evidence():
    # Checkpoint 1 review H2: off-domain SAP and plain English must not land in a module folder.
    off_domain = [
        "The allowance for doubtful accounts is posted at month end.",
        "A daily travel allowance applies.",
        "Define a range table in ABAP for the selection.",
        "Use a value mapping table in the Cloud Integration iFlow.",
        "Create the billing document with VF01 in the billing process of SD.",
        "The dunning run F150 selects open items in S/4HANA Finance.",
        "This document is subject to the master agreement between SAP and the customer.",
        "IFRS 15 disclosure requirements.",
    ]
    for text in off_domain:
        r = classify_chunks([text] * 5, "SAP CI1.pdf")
        assert r.category == "unclassified", (text, r.category)


def test_brim_specific_terms_still_classify():
    assert classify_chunks(["Each billable item class defines the billable items."] * 5, "x.pdf").category == "ci"
    assert classify_chunks(["Configure the allowance package in the charge plan."] * 5, "x.pdf").category == "cc"
    assert classify_chunks(["Dunning for the contract account uses the dunning procedure."] * 5, "x.pdf").category == "fica"


def test_filename_prior_does_not_move_unequal_documents():
    # Checkpoint 1 review M1: the prior breaks exact ties only.
    assert classify_chunks([CC] * 5 + [CI] * 4 + [WEAK], "SAP CC.pdf").category == "cross_module"
    assert classify_chunks([INTEG] * 10, "SAP CC.pdf").category == "cross_module"


def test_overview_confidence_reflects_missing_module_evidence():
    # Checkpoint 1 review M4: spec formula (integration + two largest module shares), no credit for "general".
    overview = "SAP Billing and Revenue Innovation Management (SAP BRIM) overview."
    assert classify_chunks([overview] * 10, "o.pdf").confidence == 0.0


def test_equal_module_shares_are_cross_module_not_first_module():
    # Checkpoint 1 review L1: no silent tie-break by module order.
    r = classify_chunks([SOM] + [CC] + [WEAK] * 4, "t.pdf")
    assert r.category == "cross_module"


def test_no_clear_leading_module_is_cross_module():
    # Task 7 real-data finding: mixed Q&A documents were filed by a marginal lead (e.g. FI-CA 12% vs CC 12%).
    r = classify_chunks([SOM] * 6 + [CC] * 5 + [WEAK] * 39, "qa.pdf")  # SOM 12% vs CC 10%: no clear lead
    assert r.category == "cross_module"
    clear = classify_chunks([SOM] * 6 + [CC] * 2 + [WEAK] * 42, "som-notes.pdf")  # 12% vs 4%: clear lead
    assert clear.category == "som"


def test_a_module_needs_most_of_the_module_evidence():
    # Checkpoint 3 review M1 ('100 4 ans.pdf': FI-CA 13% vs SOM/CC 6% each was filed under FI-CA).
    r = classify_chunks([SOM] * 6 + [CC] * 3 + [CI] * 3 + [FICA] * 1 + [WEAK] * 37, "mixed-qa.pdf")
    assert r.category == "cross_module"


def test_integration_heavy_document_without_dominant_module_is_cross_module():
    # Checkpoint 3 review M2 ('Integration Guide O2C S4HANA.pdf': CC 30%, integration 22%).
    r = classify_chunks([CC] * 6 + [INTEG] * 4 + [CI] * 2 + [SOM] * 2 + [WEAK] * 6, "o2c-guide.pdf")
    assert r.category == "cross_module"


def test_offer_to_cash_overview_is_cross_module():
    # Checkpoint 3 review M2: SAP's Offer-to-Cash wording for end-to-end BRIM.
    text = "This guide is the central starting point for the Offer-to-Cash end-to-end process."
    assert classify_chunks([text] * 10, "o2c.pdf").category == "cross_module"


def test_specific_identifiers_count_as_evidence():
    # Alphanumeric codes are specific even though they are short.
    text = "Run FPL9 and check DFKKOP; reconciliation key closed with FP05."
    assert classify_chunks([text] * 5, "codes.pdf").category == "fica"
