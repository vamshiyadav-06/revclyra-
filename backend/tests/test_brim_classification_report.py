"""BRIM knowledge folders, Task 7: helpers of the read-only classification report script (no database)."""

from backend.scripts.brim_classification_report import ci_content_verdict, read_only_engine, strong_evidence


def test_cloud_integration_text_is_recognised():
    texts = ["Design the integration flow (iFlow) in SAP Cloud Integration; deploy it to the CPI tenant.",
             "Configure the SOAP adapter and message mapping in Cloud Integration."]
    assert ci_content_verdict(texts)["verdict"] == "cloud_integration"


def test_convergent_invoicing_text_is_recognised():
    texts = ["Convergent Invoicing creates billable items and the invoicing process posts invoicing documents.",
             "Billable item classes and FKKBIX tables."]
    assert ci_content_verdict(texts)["verdict"] == "convergent_invoicing"


def test_strong_evidence_lists_specific_matches_only():
    found = strong_evidence(["CI CI billing document; billable item class and convergent invoicing."])
    assert ("CI", "convergent invoicing") in found and all(term.lower() != "ci" for _, term in found)
    assert all(term.lower() != "billing document" for _, term in found)


def test_engine_is_read_only():
    engine = read_only_engine("postgresql+psycopg2://u:p@127.0.0.1:1/db_test")
    options = engine.dialect.create_connect_args(engine.url)[1].get("options", "")
    assert "default_transaction_read_only=on" in options
