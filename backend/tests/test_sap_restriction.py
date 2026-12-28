from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.services.sap_classifier import sap_classifier

client = TestClient(app)

def test_sap_classifier_acceptance():
    """Updated deliberately (BRIM-only scope): BRIM questions, and other SAP areas asked together with BRIM, pass."""
    accepted_queries = [
        "What is SAP BRIM?",
        "What is Convergent Invoicing and how does it post to FI-CA?",
        "Explain provider contracts in Subscription Order Management",
        "How does Convergent Charging rate usage-based billing?",
        "What are billable items and consumption items?",
        "How does an MM goods receipt relate to a BRIM consumption item?",
        "How does S/4HANA SD billing integrate with SAP BRIM?",
        "Which ABAP BAdI changes the billable item in Convergent Invoicing?",
    ]
    for q in accepted_queries:
        is_sap, msg = sap_classifier.classify(q)
        assert is_sap is True, f"Query '{q}' should be accepted as SAP BRIM-related"


def test_connected_sap_areas_are_answered_from_the_brim_angle():
    """Other SAP areas that can take part in a BRIM process stay in scope; the answer is framed for BRIM."""
    for q in [
        "What is SAP MM?",
        "Explain the 3-way match in purchasing",
        "How do I create a purchase order with ME21N?",
        "What is the difference between table MARA and MARC?",
        "Explain Universal Journal table ACDOCA in S/4HANA",
        "How does F110 automatic payment program work in SAP FI?",
        "Describe SAP Fiori launchpad architecture",
        "Explain CDS views and RAP in modern ABAP",
    ]:
        assert sap_classifier.classify(q)[0] is True, f"Query '{q}' connects to SAP BRIM"


def test_sap_areas_with_no_brim_link_are_declined_by_the_brim_scope():
    declined_queries = [
        "What are Infotypes in SAP HCM?",
        "How do I run payroll in SAP HR?",
        "How do I create a production order in SAP PP?",
        "How is an inspection lot created in SAP QM?",
        "How do I confirm a warehouse task in SAP EWM?",
    ]
    for q in declined_queries:
        is_sap, msg = sap_classifier.classify(q)
        assert is_sap is False, f"Query '{q}' is outside the SAP BRIM scope"
        assert "I can only assist with SAP BRIM" in msg

def test_sap_classifier_refusal():
    rejected_queries = [
        "What is Python?",
        "Write me a birthday message for my sister.",
        "What is cricket?",
        "Who is Elon Musk?",
        "Give me a chocolate cake recipe.",
        "How is the weather today?",
        "Tell me a joke about cats."
    ]
    for q in rejected_queries:
        is_sap, msg = sap_classifier.classify(q)
        assert is_sap is False, f"Query '{q}' should be rejected"
        assert "I can only assist with SAP BRIM" in msg

def test_rag_endpoint_refusal():
    # Register/login user
    client.post("/api/auth/register", json={"email": "tester_rag@sap.com", "name": "RAG Tester", "password": "Password123!"})
    login_resp = client.post("/api/auth/login", json={"email": "tester_rag@sap.com", "password": "Password123!"}).json()
    token = login_resp["access_token"]

    resp = client.post(
        "/api/rag/query",
        json={"query": "Write me a birthday poem."},
        headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    data = resp.json()
    # Retrieval internals are admin-only: a regular user gets the neutral legacy values (2026-12-24 audit).
    assert data["source_type"] is None
    assert data["grounding_score"] is None
    assert data["external_search_used"] is False
    assert "verification_status" not in data
    assert "I can only assist with SAP BRIM" in data["answer"]
    # Regular users never receive citations (the key is stripped), and a refusal has none anyway.
    assert not data.get("citations")
