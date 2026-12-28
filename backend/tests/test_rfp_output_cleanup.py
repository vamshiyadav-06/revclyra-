import pytest

from backend.app.services.rfp_output_cleanup import clean_value, finalize_document, procurement_wording


@pytest.mark.parametrize("raw, expected", [
    ('> A realistic customer response would be: "**We need** real-time rating for 2 million subscribers."',
     "We need real-time rating for 2 million subscribers."),
    ("Sure! Here is a sample answer:\n- Convergent Charging\n- Convergent Invoicing",
     "Convergent Charging; Convergent Invoicing"),
    ("As an AI, I cannot know your budget. We need monthly invoicing. I hope this helps!", "We need monthly invoicing."),
    ("## Billing\n\nWe   want   the vendor to report weekly.", "Billing: We want the vendor to report weekly."),
    ("\u201cTelecommunications\u201d", "Telecommunications"),
    ("See [SAP Help](https://help.sap.com/x) for _details_", "See SAP Help (https://help.sap.com/x) for details"),
])
def test_clean_value_removes_ai_artifacts_markdown_and_quotes(raw, expected):
    assert clean_value(raw) == expected


@pytest.mark.parametrize("value", [
    "> 99.9% availability", "SAP S/4HANA 2023", "C# and Java", "Response: within 4 hours", "Deferred (TBD)",
    "2027-01 through 2027-12", "Convergent Charging, Convergent Invoicing", "ISO 27001",
])
def test_clean_value_keeps_ordinary_values_unchanged(value):
    assert clean_value(value) == value
    assert procurement_wording(value) == value


@pytest.mark.parametrize("raw, expected", [
    ("We need real-time rating for 2 million subscribers", "The solution shall provide real-time rating for 2 million subscribers."),
    ("We want the vendor to provide hypercare for our team.", "The vendor shall provide hypercare for the customer's team."),
    ("The system should support prepaid and postpaid billing.", "The solution shall support prepaid and postpaid billing."),
    ("Yes, the implementation must be completed in two phases.", "The implementation shall be completed in two phases."),
    ("We need to bill customers monthly. Invoices are in EUR.",
     "The solution shall enable the customer to bill customers monthly. Invoices are in EUR."),
])
def test_conversational_responses_become_procurement_requirements_with_the_same_content(raw, expected):
    assert procurement_wording(raw) == expected


DOCUMENT = """# SAP BRIM Request for Proposal

## Scope

Here is the section you asked for:

* Billing scope
> A realistic customer response would be: weekly reports

- **REQ-INDUSTRY – Industry (customer-approved):** Utilities
- **REQ-INDUSTRY – Industry (customer-approved):** Utilities

| Requirement ID | Compliance status |
|---|---|
| REQ-INDUSTRY | TBD |

## Recommendations and Open Questions

### Open questions

- **Open question – REQ-INDUSTRY Industry:** Confirm this recorded value or correct it.
- **Open question – REQ-PROJECT-BUDGET Budget:** Provide the budget.
- **Open question – Procurement timetable:** Set the RFP issue date.
"""


def test_final_validation_cleans_and_verifies_without_changing_sections_or_ids():
    text, report = finalize_document(DOCUMENT, {"REQ-INDUSTRY"})
    assert report["status"] == "passed" and not report["reverted"], report
    assert report["removed"] == {"ai_filler_lines": 1, "resolved_open_questions": 1, "duplicate_requirement_lines": 1}
    assert "Here is the section" not in text and "realistic" not in text and "\n> " not in text
    assert "- Billing scope" in text and "Weekly reports" in text
    assert text.count("- **REQ-INDUSTRY – Industry (customer-approved):** Utilities") == 1
    assert "Open question – REQ-INDUSTRY" not in text
    assert "Open question – REQ-PROJECT-BUDGET" in text and "Open question – Procurement timetable" in text
    # Table rows (vendor response cells) are kept exactly.
    assert "| REQ-INDUSTRY | TBD |" in text
    headings = [line for line in text.splitlines() if line.startswith(("# ", "## "))]
    assert headings == ["# SAP BRIM Request for Proposal", "## Scope", "## Recommendations and Open Questions"]


def test_final_validation_is_idempotent_and_reports_remaining_answered_tbd():
    text, _ = finalize_document(DOCUMENT, {"REQ-INDUSTRY"})
    assert finalize_document(text, {"REQ-INDUSTRY"})[0] == text
    _, report = finalize_document("# T\n\n## S\n\n- **REQ-A – A (customer-approved):** Deferred (TBD)\n", {"REQ-A"})
    assert report["status"] == "requires_manual_review" and "answered_marked_tbd: 1" in report["issues"]


def test_final_validation_never_exports_a_document_whose_structure_it_changed():
    # A requirement ID that only occurs on a filler line would disappear: the original text is exported unchanged.
    document = "# T\n\n## S\n\nHere is the summary of REQ-ONLY-HERE:\n"
    text, report = finalize_document(document)
    assert text == document and report["reverted"] and report["status"] == "failed"
