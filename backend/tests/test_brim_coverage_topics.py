"""BRIM knowledge folders, Task 2: the preliminary topic inventory (keyword evidence, not verified knowledge).

Spec §5.3 and §10.7: four statuses (matching / requires_verification / limited / none).
"""

from backend.app.knowledge.brim_classifier import CATEGORY_IDS
from backend.app.knowledge.brim_coverage_topics import (
    CHECKLIST,
    TAXONOMY_VERSION,
    count_topic_hits,
    topic_status,
    topics_by_id,
)


def test_every_category_but_unclassified_has_8_to_15_topics():
    assert set(CHECKLIST) == set(CATEGORY_IDS) - {"unclassified"}
    assert all(8 <= len(topics) <= 15 for topics in CHECKLIST.values())


def test_topic_ids_unique_and_prefixed():
    ids = [t.id for ts in CHECKLIST.values() for t in ts]
    assert len(ids) == len(set(ids))
    assert all(t.id.startswith(f"{cat}.") for cat, ts in CHECKLIST.items() for t in ts)
    assert set(topics_by_id()) == set(ids)


def test_no_topic_matches_a_bare_abbreviation():
    for abbr in ["CI", "CC", "CM", "SOM", "RAR", "ODI", "BIT", "CIT", "FICA", "FI-CA", "POB", "SSP", "RAI", "CDR"]:
        assert count_topic_hits([f"See {abbr} for details."]) == {}, abbr


def test_hits_count_chunks_not_occurrences():
    hits = count_topic_hits(["dunning dunning procedure for each contract account",
                             "contract account dunning level 2", "nothing here"])
    assert hits["fica.dunning"] == 2


def test_generic_text_produces_no_topic_evidence():
    # Checkpoint 1 review M2: broad patterns must not inflate evidence.
    generic = [
        "Allowances for doubtful accounts are reviewed.",
        "We top up the budget each quarter.",
        "Inter-rater reliability was measured.",
        "Sales products are listed in the catalogue.",
        "The change process for documents is described.",
        "Technical resources were assigned to the project.",
        "This business agreement is confidential.",
        "Open items in the general ledger.",
        "Usage records of the API are retained.",
        "Master data deduplication removes duplicates.",
        "The posting run in the general ledger.",
        "Price allocation by the vendor.",
        "Business partner data is replicated to S/4HANA.",
        "Order-to-cash in SD.",
        "The dunning run F150 in S/4HANA Finance.",
        "Define a range table in ABAP.",
        # Checkpoint 3 review M3: phrases the classifier itself treats as generic.
        "Create the billing document in SD with VF01.",
        "The billing process runs nightly in SD.",
        "The invoicing process in S/4HANA Finance.",
        "Invoicing documents are archived after ten years.",
        "Billing cycles and billing orders in SD.",
        "The master agreement between SAP and the customer applies.",
        "Revenue recognition under the cost method in CO.",
        "Performance obligations are disclosed in the annual report.",
        "IFRS 15 disclosure requirements.",
        "Contract liabilities in the balance sheet.",
        "The standalone selling price is set by marketing.",
    ]
    for text in generic:
        assert count_topic_hits([text]) == {}, (text, count_topic_hits([text]))


def test_cross_module_patterns_match_either_word_order():
    # Checkpoint 1 review M3.
    assert "cross_module.rar_integration" in count_topic_hits(
        ["Revenue Accounting and Reporting integrates with Convergent Invoicing."])
    assert "cross_module.som_cc_replication" in count_topic_hits(
        ["Convergent Charging receives the provider contract."])
    assert "cross_module.cm_cc_events" in count_topic_hits(
        ["Convergent Charging rates events delivered by Convergent Mediation."])


def test_qualified_generic_phrases_still_match_in_brim_context():
    hits = count_topic_hits([
        "Convergent Invoicing creates the billing document from billable items.",
        "SAP Revenue Accounting applies revenue recognition to each performance obligation.",
        "The provider contract references a master agreement.",
        "Offer-to-cash with subscriptions and Convergent Charging.",
    ])
    assert {"ci.billing_document", "rar.revenue_recognition", "rar.performance_obligation",
            "som.master_agreement", "cross_module.order_to_cash"} <= set(hits)


def test_topic_status_never_trusts_more_authority_than_matches():
    assert topic_status(3, 0, 3) == "requires_verification"
    assert topic_status(3, 5, 3) == "matching"


def test_cross_module_patterns_span_line_breaks():
    chunk = "The provider contract is replicated\nto SAP Convergent Charging as a charging contract."
    assert count_topic_hits([chunk]).get("cross_module.som_cc_replication") == 1


def test_topic_status_four_levels():
    assert topic_status(0, 0, 3) == "none"
    assert topic_status(2, 2, 3) == "limited"
    assert topic_status(3, 1, 3) == "matching"
    assert topic_status(9, 0, 3) == "requires_verification"


def test_cross_module_has_handoff_topics():
    ids = {t.id for t in CHECKLIST["cross_module"]}
    assert {"cross_module.som_cc_replication", "cross_module.cc_ci_chargeable_items",
            "cross_module.ci_fica_posting", "cross_module.rar_integration", "cross_module.cm_cc_events"} <= ids


def test_taxonomy_version_is_set():
    assert TAXONOMY_VERSION == "3"
