"""Explicit-only SAP release detection: unknown stays None, a release is returned only when the source says so."""

import time

import pytest

from backend.app.services.rag_stages import evidence_quality
from backend.app.services.sap_release import detect_sap_release, display_release, extract_releases
from backend.app.services.search.unified_service import UnifiedSearchService


# ---- extract_releases (today's evidence_quality._releases behaviour) ----

def test_extract_releases_normalizes_both_vocabularies():
    assert extract_releases("S/4HANA 2023 and ECC 6.0 EHP8") == {"s4hana 2023", "ecc6.0ehp8"}


@pytest.mark.parametrize(
    "text,expected",
    [
        ("SAP S4HANA Cloud 2308 guide", {"s4hana 2308"}),
        ("S/4HANA Public Cloud 2402", {"s4hana 2402"}),
        ("S/4HANA Private Cloud 2023", {"s4hana 2023"}),
        ("ECC 6.0", {"ecc6.0"}),
        ("ECC6 EHP 7", {"ecc6ehp7"}),
        ("S/4HANA without a year", set()),
        ("", set()),
        (None, set()),
    ],
)
def test_extract_releases_cases(text, expected):
    assert extract_releases(text) == expected


def test_evidence_quality_uses_the_shared_extractor():
    assert evidence_quality._releases is extract_releases
    assert evidence_quality._releases("ECC 6.0 EHP8") == {"ecc6.0ehp8"}


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Applies to SAP S/4HANA 2023 FPS01", "SAP S/4HANA 2023 FPS01"),
        ("SAP ERP 6.0 enhancement package", "SAP ECC 6.0"),
        ("S/4HANA overview", "SAP S/4HANA (release not stated)"),
        ("BRIM overview", None),
    ],
)
def test_web_release_display_uses_the_shared_parser(text, expected):
    assert display_release(text) == expected
    assert UnifiedSearchService.extract_release(text) == expected


# ---- detect_sap_release: filename / title ----

def test_filename_with_one_release():
    assert detect_sap_release("SAP_S4HANA_2023_BRIM.pdf", "BRIM guide", "") == "s4hana 2023"


def test_title_with_one_release():
    assert detect_sap_release("guide.pdf", "Billing for S/4HANA 2022", "") == "s4hana 2022"


def test_hyphen_and_underscore_separators_count():
    assert detect_sap_release("sap-s4hana-cloud-2308-brim.pdf", "", "") == "s4hana 2308"
    assert detect_sap_release("ECC_6.0_EHP8_BRIM.pdf", "", "") == "ecc6.0ehp8"
    assert detect_sap_release("sap_ecc_6.0_billing.pdf", "", "") == "ecc6.0"


def test_filename_and_title_agree():
    assert detect_sap_release("S4HANA_2023.pdf", "SAP S/4HANA 2023 BRIM", "") == "s4hana 2023"


def test_filename_and_title_disagree_is_none():
    assert detect_sap_release("S4HANA_2023.pdf", "SAP S/4HANA 2022 BRIM", "") is None


def test_filename_with_two_releases_is_none():
    assert detect_sap_release("ECC_6.0_to_S4HANA_2023_migration.pdf", "Migration", "") is None


def test_two_releases_in_filename_are_not_rescued_by_text():
    text = "Applies to: SAP S/4HANA 2023"
    assert detect_sap_release("ECC_6.0_to_S4HANA_2023_migration.pdf", "", text) is None


# ---- detect_sap_release: explicit applicability statements ----

def test_explicit_applies_to_statement():
    assert detect_sap_release("guide.pdf", "Guide", "Applies to: SAP S/4HANA 2023") == "s4hana 2023"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Release: S/4HANA 2023", "s4hana 2023"),
        ("RELEASE: s/4hana 2023", "s4hana 2023"),
        ("Version: SAP S/4HANA 2022", "s4hana 2022"),
        ("Applicable to: ECC 6.0 EHP8", "ecc6.0ehp8"),
        ("Applicable To - ECC 6.0", "ecc6.0"),
        ("Valid for: S/4HANA Cloud 2308", "s4hana 2308"),
        ("Product version: SAP S/4HANA Public Cloud 2402", "s4hana 2402"),
        ("Release - S/4HANA Cloud 2308", "s4hana 2308"),
        ("Applies to - SAP S/4HANA 2023", "s4hana 2023"),
        ("Title page\nProduct Version:   ECC 6.0 EHP 7\nAuthor: someone", "ecc6.0ehp7"),
        ("Document ID 4711.\nValid for: S4HANA 2021.", "s4hana 2021"),
    ],
)
def test_label_variants(text, expected):
    assert detect_sap_release("guide.pdf", "Guide", text) == expected


def test_same_explicit_release_stated_twice_is_one_release():
    text = "Release: S/4HANA 2023\n...\nApplies to: SAP S/4HANA 2023"
    assert detect_sap_release("guide.pdf", "Guide", text) == "s4hana 2023"


def test_two_different_explicit_releases_is_none():
    text = "Applies to: S/4HANA 2023\nValid for: S/4HANA 2022"
    assert detect_sap_release("guide.pdf", "Guide", text) is None


def test_two_releases_in_one_statement_is_none():
    assert detect_sap_release("guide.pdf", "Guide", "Applies to: ECC 6.0 EHP8 and S/4HANA 2023") is None


def test_label_followed_by_a_non_release_is_none():
    assert detect_sap_release("guide.pdf", "Guide", "Version: 1.2\nRelease: 2023 notes\nValid for: all customers") is None


def test_label_with_a_later_unrelated_release_mention_is_none():
    # The release is not what the label introduces.
    assert detect_sap_release("guide.pdf", "Guide", "Release: see the notes. We also discuss S/4HANA 2023.") is None


def test_release_word_in_other_words_is_not_a_label():
    assert detect_sap_release("guide.pdf", "Guide", "Pre-Release: S/4HANA 2023") is None
    assert detect_sap_release("guide.pdf", "Guide", "Release notes: S/4HANA 2023") is None


def test_label_needs_a_colon_or_dash():
    assert detect_sap_release("guide.pdf", "Guide", "Applies to S/4HANA 2023") is None


# ---- conservative: passing mentions, counts, no match ----

def test_passing_and_repeated_mentions_are_none():
    text = "compare with ECC 6.0 EHP8 ... S/4HANA 2022 ... S/4HANA 2022 ... S/4HANA 2022"
    assert detect_sap_release("guide.pdf", "Guide", text) is None


def test_frequency_count_is_none():
    text = " ".join(["S/4HANA 2023"] * 20)
    assert detect_sap_release("guide.pdf", "Guide", text) is None


def test_no_match_is_none():
    assert detect_sap_release("guide.pdf", "Guide", "Billing basics for contract accounts.") is None


def test_release_stated_only_beyond_what_was_passed_is_none():
    # The caller passes only the first pages; the detector never sees a later statement.
    first_pages = "Introduction\n" + "Billing text. " * 50
    assert detect_sap_release("guide.pdf", "Guide", first_pages) is None


# ---- filename/title vs text ----

def test_filename_and_text_agree():
    assert detect_sap_release("S4HANA_2023.pdf", "Guide", "Release: S/4HANA 2023") == "s4hana 2023"


def test_filename_and_explicit_text_disagree_is_none():
    assert detect_sap_release("S4HANA_2023.pdf", "Guide", "Release: S/4HANA 2022") is None


def test_filename_release_survives_a_passing_text_mention():
    assert detect_sap_release("S4HANA_2023.pdf", "Guide", "Earlier, ECC 6.0 EHP8 was used.") == "s4hana 2023"


def test_text_statement_used_when_filename_has_no_release():
    assert detect_sap_release("brim.pdf", "BRIM", "Valid for: ECC 6.0 EHP8") == "ecc6.0ehp8"


# ---- robustness ----

@pytest.mark.parametrize("args", [(None, None, None), ("", "", ""), (None, "Guide", None), ("a.pdf", None, "")])
def test_none_and_empty_inputs(args):
    assert detect_sap_release(*args) is None


def test_none_inputs_do_not_hide_a_real_release():
    assert detect_sap_release(None, "SAP S/4HANA 2023 BRIM", None) == "s4hana 2023"


@pytest.mark.parametrize(
    "args",
    [
        ("SAP_S4HANA_2023_BRIM.pdf", "BRIM", ""),
        ("ECC_6.0_EHP8.pdf", "", ""),
        ("guide.pdf", "Guide", "Release: S/4HANA Cloud 2308"),
        ("guide.pdf", "Guide", "Valid for: ECC 6.0"),
    ],
)
def test_detected_value_is_always_recognised_by_extract_releases(args):
    found = detect_sap_release(*args)
    assert found is not None
    assert extract_releases(found) == {found}


# ---- fix round 1: label must start the line and end the statement ----

@pytest.mark.parametrize(
    "text",
    [
        "Source release: ECC 6.0 EHP8",
        "Customers on the previous release: ECC 6.0 must migrate.",
        "We migrated from version - ECC 6.0 EHP7 last year",
        "The release - S/4HANA 2023 - introduced new features",
        "Version: S/4HANA 2023 and later",
        "Release: S/4HANA 2023 (on-premise only)",
        "Release: S/4HANA 2023 - 2024",
        "Release: ECC 6.0 EHP8 and S/4HANA 2023",
        "Document ID 4711. Valid for: S4HANA 2021.",
        "Release:\nS/4HANA 2023 notes",
        "Release:\n\nS/4HANA 2023",
    ],
)
def test_mid_line_modified_open_ended_or_split_statements_are_none(text):
    assert detect_sap_release("guide.pdf", "Guide", text) is None


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Release: S/4HANA 2023", "s4hana 2023"),
        ("Release: S/4HANA 2023\n", "s4hana 2023"),
        ("Release: S/4HANA 2023\r\nAuthor: x", "s4hana 2023"),
        ("  Release: S/4HANA 2023.", "s4hana 2023"),
        ("* Applies to: SAP S/4HANA 2023", "s4hana 2023"),
        ("• Valid for: ECC 6.0 EHP8", "ecc6.0ehp8"),
        ("- Version - S/4HANA Cloud 2308", "s4hana 2308"),
        ("| Release: S/4HANA 2023 |", "s4hana 2023"),
        ("Intro\n Release : S/4HANA 2023 )", "s4hana 2023"),
        ("Release – S/4HANA 2023", "s4hana 2023"),
        ("Applies to: (S/4HANA 2023)", None),
    ],
)
def test_line_start_labels_still_detect(text, expected):
    assert detect_sap_release("guide.pdf", "Guide", text) == expected


def test_a_source_release_line_does_not_override_the_filename():
    assert detect_sap_release("S4HANA_2023_migration.pdf", "", "Source release: ECC 6.0 EHP8") == "s4hana 2023"


# ---- fix round 1: filenames, no lossy or less specific release ----

@pytest.mark.parametrize(
    "filename,expected",
    [
        ("ECC_6_0_EHP8.pdf", "ecc6.0ehp8"),
        ("ECC_6_0_EHP_8_billing.pdf", "ecc6.0ehp8"),
        ("sap-ecc-6-0-billing.pdf", "ecc6.0"),
        ("sap_ecc6_billing.pdf", None),
        ("ECC6_EHP8.pdf", None),
        ("ECC_6_01.pdf", None),
        ("BRIM_S4HANA_2021_2023_compare.pdf", None),
        ("S4HANA_2023_01.pdf", None),
        ("S4HANA-2023.1.pdf", None),
        ("ECC_6.0_2023_notes.pdf", None),
        ("S4HANA_2023_v2.pdf", "s4hana 2023"),
        ("S4HANA_2023.pdf", "s4hana 2023"),
    ],
)
def test_filename_ambiguity_is_none_never_a_less_specific_release(filename, expected):
    assert detect_sap_release(filename, "", "") == expected


def test_ambiguous_title_is_none():
    assert detect_sap_release("guide.pdf", "S/4HANA 2021 - 2023 comparison", "") is None
    assert detect_sap_release("guide.pdf", "S/4HANA 2023: 100 tips", "") is None


def test_ambiguous_name_is_not_rescued_by_a_clean_statement():
    assert detect_sap_release("BRIM_S4HANA_2021_2023.pdf", "", "Release: S/4HANA 2023") is None


def test_bare_ecc6_statement_is_none():
    assert detect_sap_release("guide.pdf", "Guide", "Release: ECC 6") is None
    assert detect_sap_release("guide.pdf", "Guide", "Release: ECC6 EHP7") is None


def test_detect_never_returns_a_less_specific_ecc_release():
    for name in ("ECC_6_0_EHP8.pdf", "ecc6.pdf", "ECC 6.0 EHP8.pdf", "ecc_6_0.pdf"):
        found = detect_sap_release(name, "", "")
        assert found is None or found.startswith("ecc6.0")


# ---- performance on pathological input ----

@pytest.mark.parametrize(
    "text",
    [
        "Release: " * 12000,
        "\n- " * 33000,
        " " * 100000 + "Release:",
        "ECC 6.0 EHP" * 9000,
        "S/4HANA " * 12000,
        "Release: S/4HANA 2023 " + "x" * 100000,
        "• " * 50000 + "Version:",
    ],
)
def test_pathological_100k_inputs_are_fast(text):
    started = time.perf_counter()
    detect_sap_release("guide.pdf", "Guide", text)
    assert time.perf_counter() - started < 1.0


# ---- release_for_document (ingestion helper, Task 9) ----

def _page(n, text):
    return {"page_number": n, "text": text}


def test_release_for_document_reads_explicit_release_from_first_three_pages():
    from backend.app.ingestion.ingest import release_for_document

    pages = [_page(1, "Cover"), _page(2, "Applies to: SAP S/4HANA 2023"), _page(3, "Body")]
    assert release_for_document("guide.pdf", "Guide", pages) == "s4hana 2023"


def test_release_for_document_ignores_a_release_stated_only_on_page_four():
    from backend.app.ingestion.ingest import release_for_document

    pages = [_page(1, "Cover"), _page(2, "Intro"), _page(3, "Body"), _page(4, "Applies to: SAP S/4HANA 2023")]
    assert release_for_document("guide.pdf", "Guide", pages) is None


def test_release_for_document_returns_none_for_an_unmarked_document():
    from backend.app.ingestion.ingest import release_for_document

    assert release_for_document("guide.pdf", "Guide", [_page(1, "Billing overview")]) is None
    assert release_for_document("guide.pdf", "Guide", []) is None
