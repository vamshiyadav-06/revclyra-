"""The customer's requirements document as the RFP's source of truth (Workflow 2): nothing is dropped, the customer's
wording and IDs are kept, relationships are recorded and the fields it answers are not asked again."""
import re
import time

from backend.app.services import rfp_source

BRD = """# Billing Transformation BRD

## 1. Background

Contoso Energy serves 2 million customers in three countries.

## 2. Business Objectives

- Reduce billing errors by 30%
- Launch new tariffs within 2 weeks

## 3. Functional Requirements

| ID | Requirement | Priority |
| --- | --- | --- |
| FR-1 | The system must rate time-of-use tariffs | High |
| FR-2 | Invoices must be issued monthly | Medium |

1. The solution shall support prepaid accounts.
   1. Prepaid balances must update within 5 minutes.

## 4. Security

All customer data must be stored in the EU.

## 5. Deliverables

- Solution design document
- Data migration scripts for FR-2

## 6. Acceptance Criteria

| Criterion | Measure |
| --- | --- |
| Billing accuracy for FR-1 | 99.5% of invoices correct in UAT |

## 7. Out of Scope

- Meter data management
"""


def _register(text=BRD, name="brd.docx"):
    return rfp_source.build_register([{"name": name, "text": text, "file_type": "docx"}])


def test_every_word_of_the_document_is_in_the_register_and_in_the_rendered_baseline():
    register = _register()
    document = register["documents"][0]
    assert document["coverage"]["found"] == document["coverage"]["distinct_words"]  # 100%, checked word by word
    assert (document["sections"], document["tables"]) == (8, 2)
    baseline = rfp_source.render_baseline(register)
    words = lambda text: set(re.findall(r"[^\W_]+", rfp_source.plain(text).casefold()))
    assert words(BRD) <= words(baseline)
    # The customer's wording is reproduced as written, line by line.
    for line in ("Contoso Energy serves 2 million customers in three countries.",
                 "| FR-1 | The system must rate time-of-use tariffs | High |",
                 "All customer data must be stored in the EU."):
        assert line in baseline


def test_statements_get_ids_keep_the_documents_own_ids_and_record_relationships():
    items = {item["text"]: item for item in _register()["items"]}
    assert items["ID: FR-1; Requirement: The system must rate time-of-use tariffs; Priority: High"]["id"] == "FR-1"
    prepaid = items["The solution shall support prepaid accounts."]
    child = items["Prepaid balances must update within 5 minutes."]
    assert prepaid["id"].startswith("SR-") and child["parent"] == prepaid["id"]  # nested list item -> its parent
    assert items["Reduce billing errors by 30%"]["category"] == "objective"
    assert items["Solution design document"]["category"] == "deliverable"
    assert items["Meter data management"]["category"] == "out_of_scope"
    assert items["All customer data must be stored in the EU."]["topics"] == ["security"]
    assert items["Contoso Energy serves 2 million customers in three countries."]["id"] is None  # background, no ID
    # The title ("Billing ...") names the whole document, not a billing section.
    assert all("billing_models" not in item["topics"] for item in items.values())


def test_tables_without_ids_get_a_reference_column_and_tables_with_ids_are_unchanged():
    baseline = rfp_source.render_baseline(_register())
    assert "| ID | Requirement | Priority |" in baseline  # own IDs: unchanged
    assert re.search(r"\| Ref \| Criterion \| Measure \|\n\| --- \| --- \| --- \|\n\| SR-\d{3} \| Billing accuracy", baseline)
    assert "- **SR-" in baseline and "##### 2. Business Objectives" in baseline  # headings sit inside the RFP section


def test_the_documents_sections_answer_their_questionnaire_fields_in_the_customers_wording():
    facts = rfp_source.catalog_facts(_register())
    assert facts["business_objectives"]["value"] == ["Reduce billing errors by 30%", "Launch new tariffs within 2 weeks"]
    assert facts["security"]["value"] == "All customer data must be stored in the EU."
    assert facts["deliverables"]["source_items"] and facts["security"]["origin"] == "document_section"
    assert facts["scope_exclusions"]["value"] == "Meter data management"
    assert "billing_models" not in facts and "organization_industry" not in facts  # never guessed


def test_an_existing_sr_id_series_is_not_reused():
    register = _register("## Requirements\n\n- SR-1 The system must export invoices.\n- The system must import payments.")
    ids = [item["id"] for item in register["items"] if item["id"]]
    assert ids[0] == "SR-1" and ids[1].startswith("SRC-")


def test_an_enterprise_sized_document_is_read_whole_and_quickly():
    sections = []
    for section in range(1, 41):
        rows = "\n".join(f"| BR-{section}.{row} | The platform must support capability {section}.{row} for every region. | High |"
                         for row in range(1, 26))
        sections.append(f"## {section}. Capability area {section}\n\n| ID | Requirement | Priority |\n| --- | --- | --- |\n{rows}\n\n"
                        + "\n".join(f"- The vendor shall document process {section}.{item}." for item in range(1, 11)))
    text = "# Enterprise BRD\n\n" + "\n\n".join(sections)
    started = time.perf_counter()
    register = _register(text)
    baseline = rfp_source.render_baseline(register)
    assert time.perf_counter() - started < 10
    assert len(rfp_source.statements(register)) == 40 * 35
    assert register["documents"][0]["coverage"]["found"] == register["documents"][0]["coverage"]["distinct_words"]
    assert "| BR-40.25 | The platform must support capability 40.25 for every region. | High |" in baseline
    assert "The vendor shall document process 40.10." in baseline


def test_a_reused_document_id_gets_its_own_reference_that_the_baseline_shows():
    register = _register("## Requirements\n\n| ID | Requirement |\n| --- | --- |\n| FR-1 | The system must rate usage. |\n"
                         "| FR-1 | The system must bill usage. |\n\n- FR-2 The system must dun.\n- FR-2 The system must collect.")
    ids = [item["id"] for item in register["items"]]
    assert ids == ["FR-1", "SR-001", "FR-2", "SR-002"]
    baseline = rfp_source.render_baseline(register)
    assert "|  | FR-1 | The system must rate usage. |" in baseline
    assert "| SR-001 | FR-1 | The system must bill usage. |" in baseline
    assert "- FR-2 The system must dun." in baseline and "- **SR-002** FR-2 The system must collect." in baseline


# --- Field mapping: customer values only, never vendor guidance or another field ------------------------------------

LABELS = {"Organization and industry": "organization_industry", "Business objectives": "business_objectives",
          "Deployment architecture and hosting model (cloud, customer-managed, on-premises, or hybrid)": "deployment"}

OVERVIEW = """# Project Overview

## Company Information

| Organization/Industry | Telecommunications |
| --- | --- |
| Company name | Acme Telecom plc |
| Regulatory compliance | In addition to ISO 27001 and GDPR, the solution must comply with PCI DSS. |
| Deployment | Hybrid (on-premises + cloud) |
| Integrations | SAP S/4HANA, Salesforce CRM, SAP Integration Suite, Payment Gateway |

## Scope and Objectives

- Organization and industry: Telecommunications
- Reduce revenue leakage
- Automate subscription lifecycle

## Deployment

Vendor response requested: describe the hosting options.

The platform runs hybrid, with charging in the cloud.

## Functional Requirements

- The solution shall rate prepaid usage in real time.
"""


def test_a_key_value_table_keeps_each_value_with_its_own_field():
    register = rfp_source.build_register([{"name": "overview.docx", "text": OVERVIEW}])
    texts = [item["text"] for item in register["items"] if item["kind"] == "table_row"]
    assert texts[0] == "Organization/Industry: Telecommunications"
    assert "Regulatory compliance: In addition to ISO 27001 and GDPR, the solution must comply with PCI DSS." in texts
    assert not any(text.startswith("Organization/Industry: Regulatory") for text in texts)
    facts = rfp_source.catalog_facts(register, LABELS)
    assert facts["organization_industry"]["value"] == "Telecommunications"
    assert facts["security"]["value"].startswith("In addition to ISO 27001 and GDPR")
    assert rfp_source.organization_name(register) == "Acme Telecom plc"


def test_objectives_hold_only_objectives_and_vendor_guidance_is_never_a_customer_value():
    facts = rfp_source.catalog_facts(rfp_source.build_register([{"name": "overview.docx", "text": OVERVIEW}]), LABELS)
    assert facts["business_objectives"]["value"] == ["Reduce revenue leakage", "Automate subscription lifecycle"]
    # The value the review screen shows as evidence is the customer's value, not the vendor instruction.
    assert facts["deployment"]["value"] == facts["deployment"]["evidence"] == "Hybrid (on-premises + cloud)"
    assert facts["integrations"]["evidence"] == "SAP S/4HANA, Salesforce CRM, SAP Integration Suite, Payment Gateway"
    assert not any("Vendor response requested" in str(fact["value"]) + fact["evidence"] for fact in facts.values())


def test_the_key_value_fix_changes_no_reference_id():
    # Reference IDs are those of the register before the fix: the first table row is added without an ID.
    brd_ids = [item["id"] for item in rfp_source.build_register([{"name": "brd.docx", "text": BRD}])["items"]]
    overview = rfp_source.build_register([{"name": "overview.docx", "text": OVERVIEW}])["items"]
    assert [item["id"] for item in overview if item["kind"] == "table_row"] == [None] * 5
    assert [item["id"] for item in overview if item["id"]] == ["SR-001", "SR-002", "SR-003", "SR-004"]
    assert brd_ids == [item["id"] for item in rfp_source.build_register([{"name": "brd.docx", "text": BRD}])["items"]]
    # A table with a real header row is read as before.
    table = "## Requirements\n\n| ID | Requirement |\n|---|---|\n| FR-1 | Rate usage in real time |\n"
    rows = [item for item in rfp_source.build_register([{"name": "t", "text": table}])["items"] if item["kind"] == "table_row"]
    assert [(row["id"], row["text"]) for row in rows] == [("FR-1", "ID: FR-1; Requirement: Rate usage in real time")]


GENERATED = """# Telecommunications SAP BRIM Request for Proposal

**How to read this RFP:** requirements marked customer-approved are the customer's own requirements.

## Executive Summary

This request invites proposals for the approved SAP BRIM scope. Acme Telecom plc operates in Telecommunications.

## Project Scope and Objectives

- **Organization and industry:** Telecommunications

**Vendor response requested:** Describe how the proposed solution meets the stated objectives.

## SAP Landscape and Deployment Architecture

**Vendor response requested:** Identify source, target and retained systems.

### Requirements and open items for SAP Landscape and Deployment Architecture

- **REQ-DEPLOYMENT – Deployment architecture and hosting model (customer-approved):** Hybrid (on-premises + cloud) *Source: questionnaire response.*
- **REQ-ORGANIZATION-INDUSTRY – Organization and industry (customer-approved):** Telecommunications *Source: questionnaire response.*
- **REQ-BUSINESS-OBJECTIVES – Business objectives (customer-approved):** Reduce revenue leakage, Automate subscription lifecycle *Source: questionnaire response.*
- **REQ-PROJECT-BUDGET – Project budget or quotation requirements (deferred):** Deferred (TBD)

## Vendor compliance matrix

| Requirement ID | Compliance status | Approach |
|---|---|---|
| REQ-DEPLOYMENT | TBD | TBD |

## Recommendations and Open Questions

- **Recommendation:** Approve the proposed evaluation weights.
"""


def test_an_uploaded_generated_rfp_yields_its_customer_approved_values_only():
    register = rfp_source.build_register([{"name": "rfp.docx", "text": GENERATED}])
    facts = rfp_source.catalog_facts(register, LABELS)
    assert facts["deployment"]["value"] == "Hybrid (on-premises + cloud)"
    assert facts["organization_industry"]["value"] == "Telecommunications"
    assert facts["business_objectives"]["value"] == ["Reduce revenue leakage", "Automate subscription lifecycle"]
    assert set(facts) == {"deployment", "organization_industry", "business_objectives"}  # nothing from vendor sections
    assert "project_budget" not in facts and "security" not in facts
    assert rfp_source.organization_name(register) == "Acme Telecom plc"
