import json
import io
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.services import rfp_generation_service as generation
from backend.app.schemas.document_discovery import RfpSectionPlan


SCENARIOS = [
    ("telecommunications", "Create a telco RFP for prepaid and postpaid subscriber billing", "subscriber_lifecycle",
     "SAP BRIM technical architecture for prepaid and postpaid subscriber billing and charging"),
    ("utilities", "Create a utility RFP for meter-to-cash billing and move-in processes", "meter_to_cash",
     "SAP BRIM technical architecture for utility meter-to-cash billing and interfaces"),
    ("subscription", "Create an RFP for recurring digital subscriptions and revenue recognition", "recurring_revenue",
     "SAP BRIM technical architecture for recurring subscription billing and revenue recognition"),
]


def _plan(industry, custom_id, query):
    return {"sections": [
        {"id": "executive_summary", "title": "Executive Summary", "purpose": "Summarize project outcomes and vendor response expectations.",
         "requirement_ids": ["REQ-ORGANIZATION-INDUSTRY"], "technical": False, "generation_instructions": "State the approved project context."},
        {"id": "scope_objectives", "title": "Scope and Objectives", "purpose": "Set the project scope, objectives, and delivery boundaries.",
         "requirement_ids": ["REQ-ORGANIZATION-INDUSTRY"], "technical": False, "generation_instructions": "Use approved scope only."},
        {"id": custom_id, "title": f"{industry.title()} BRIM Solution", "purpose": f"Address {industry} solution needs and interfaces.",
         "requirement_ids": ["REQ-ORGANIZATION-INDUSTRY"], "technical": True, "retrieval_query": query,
         "generation_instructions": "Describe evidence-backed solution needs and ask the vendor to confirm unsupported details."},
        {"id": "requirements", "title": "Approved Requirements", "purpose": "Present approved customer requirements for vendor response.",
         "requirement_ids": ["REQ-ORGANIZATION-INDUSTRY"], "technical": False, "generation_instructions": "Preserve every approved requirement exactly."},
        {"id": "vendor_response", "title": "Vendor Response", "purpose": "Specify a structured and comparable vendor response.",
         "requirement_ids": ["REQ-ORGANIZATION-INDUSTRY"], "technical": False, "generation_instructions": "Ask vendors to identify evidence and exceptions."},
    ]}


def test_plan_normalizer_repairs_mandatory_narrative_sections_and_maps_all_requirements():
    rows = [{"id": f"REQ-FIELD-{index}", "key": f"field_{index}", "requirement": f"Value {index}"} for index in range(43)]
    payload = {"sections": [
        {"id": "executive_summary", "title": "Executive Summary", "purpose": "Summarize the approved project and vendor request.",
         "requirement_ids": [], "technical": True, "generation_instructions": "Summarize confirmed customer requirements."},
        {"id": "solution_architecture", "title": "Solution Architecture", "purpose": "Describe the relevant solution architecture and integrations.",
         "requirement_ids": [], "technical": True, "retrieval_query": "SAP BRIM architecture evidence for this project",
         "generation_instructions": "Use only retrieved SAP evidence and label unsupported details for vendor confirmation."},
    ]}
    normalized = generation._normalize_plan_payload(payload, rows)
    plan = RfpSectionPlan.model_validate(normalized)
    by_id = {section.id: section for section in plan.sections}
    assert {"executive_summary", "scope_objectives", "requirements", "vendor_response"} <= by_id.keys()
    assert by_id["executive_summary"].technical is False
    assert set(row["id"] for row in rows) <= set(by_id["requirements"].requirement_ids)
    assert by_id["solution_architecture"].technical is True


def test_applicable_topics_require_focused_sections_without_arbitrary_section_limit():
    keys = ["organization_industry", "business_objectives", "brim_modules", "sap_landscape", "integrations",
        "migration_scope", "security_compliance", "nonfunctional", "peak_event_throughput", "testing_requirements",
        "timeline", "project_budget", "vendor_evaluation"]
    rows = [{"id": generation.requirement_id(key), "key": key, "requirement": key.replace("_", " ")} for key in keys]
    specifications = [
        ("functional_scope", "Functional Billing Scope", ["business_objectives", "brim_modules"], True, "SAP BRIM billing and charging component responsibilities"),
        ("technical_architecture", "SAP Technical Architecture", ["sap_landscape"], True, "SAP BRIM technical architecture and SAP landscape evidence"),
        ("integration_architecture", "Integration Architecture", ["integrations"], True, "SAP BRIM integration architecture and interfaces evidence"),
        ("migration", "Data Migration and Cutover", ["migration_scope"], True, "SAP BRIM data migration scope and cutover evidence"),
        ("security", "Security and Compliance", ["security_compliance"], True, "SAP BRIM security and compliance evidence"),
        ("performance", "Performance and Scalability", ["nonfunctional", "peak_event_throughput"], True, "SAP BRIM performance scalability and throughput evidence"),
        ("testing", "Testing and Acceptance", ["testing_requirements"], True, "SAP BRIM testing strategy and acceptance evidence"),
        ("implementation", "Implementation Delivery Plan", ["timeline"], False, None),
        ("commercial", "Commercial and Pricing", ["project_budget"], False, None),
        ("vendor_evaluation", "Vendor Evaluation", ["vendor_evaluation"], False, None),
    ]
    sections = [
        {"id": "executive_summary", "title": "Executive Summary", "purpose": "Summarize the project and procurement request.",
         "generation_instructions": "Use approved project facts only.", "requirement_ids": [], "technical": False},
        {"id": "scope_objectives", "title": "Scope and Objectives", "purpose": "Set the approved project scope and objectives.",
         "generation_instructions": "Describe the approved boundaries.", "requirement_ids": [], "technical": False},
        {"id": "requirements", "title": "Approved Requirements", "purpose": "Present the approved requirements.",
         "generation_instructions": "Preserve approved customer requirements.", "requirement_ids": [generation.requirement_id("organization_industry")], "technical": False},
        {"id": "vendor_response", "title": "Vendor Response Instructions", "purpose": "Describe the expected vendor proposal format.",
         "generation_instructions": "Ask vendors to address each requirement.", "requirement_ids": [], "technical": False},
    ]
    for section_id, title, keys_in_section, technical, query in specifications:
        section = {"id": section_id, "title": title, "purpose": f"Address {title.lower()} for this SAP BRIM project.",
            "generation_instructions": f"Cover approved {title.lower()} requirements and evidence boundaries.",
            "requirement_ids": [generation.requirement_id(key) for key in keys_in_section], "technical": technical}
        if query:
            section["retrieval_query"] = query
        sections.append(section)
    normalized = generation._normalize_plan_payload({"sections": sections}, rows)
    validated = RfpSectionPlan.model_validate(normalized)
    assert len(validated.sections) == 14
    assert generation._topic_coverage_errors(rows, [section.model_dump() for section in validated.sections]) == []


def test_generic_requirements_section_cannot_hide_missing_topic_coverage():
    rows = [{"id": generation.requirement_id(key), "key": key, "requirement": key}
        for key in ("integrations", "security", "peak_event_throughput", "migration_scope")]
    sections = [
        {"id": "executive_summary", "title": "Executive Summary", "requirement_ids": [], "technical": False},
        {"id": "scope_objectives", "title": "Scope and Objectives", "requirement_ids": [], "technical": False},
        {"id": "requirements", "title": "Functional and Technical Requirements",
         "requirement_ids": [row["id"] for row in rows], "technical": False},
        {"id": "vendor_response", "title": "Vendor Response", "requirement_ids": [], "technical": False},
    ]
    errors = generation._topic_coverage_errors(rows, sections)
    assert any("integration" in error for error in errors)
    assert any("security" in error for error in errors)
    assert any("performance" in error for error in errors)
    assert any("migration" in error for error in errors)


def test_technical_retrieval_query_rejects_fabricated_sql_or_schema_names():
    assert "natural-language" in generation._query_focus_error(
        "SELECT * FROM BRIM_EVIDENCE WHERE REQUIREMENT='SECURITY'", "security")
    assert generation._query_focus_error(
        "SAP BRIM security and compliance evidence in S/4HANA Private Cloud", "security") is None


def test_project_context_preserves_core_requirements_independently_of_section_mapping():
    reqs = {f"field_{index}": {"value": f"unrelated customer detail {index}"} for index in range(43)}
    reqs.update({"target_environment": {"value": "SAP S/4HANA Private Cloud"},
        "brim_modules": {"value": ["SAP SOM", "CC", "CI", "FI-CA", "RAR"]},
        "integration_architecture": {"value": "Salesforce and billing platform integration"}})
    snapshot = {"requirements": reqs}
    context = generation._project_context(snapshot)
    assert context["core_requirements"]["target_environment"] == "SAP S/4HANA Private Cloud"
    assert "FI-CA" in context["core_requirements"]["brim_modules"]
    assert "Salesforce" in context["other_confirmed"]["integration_architecture"]


@pytest.mark.parametrize("industry,_request,custom_id,query", SCENARIOS)
def test_dynamic_section_plan_is_context_specific_for_target_industries(monkeypatch, industry, _request, custom_id, query):
    from backend.app.services import llm_service as llm_module

    class StubProvider:
        def __init__(self): self.calls = 0
        def generate_completion(self, prompt, **_kwargs):
            self.calls += 1
            topic = prompt.split("Topic: ", 1)[1].splitlines()[0]
            return json.dumps({"title": f"{industry.title()} {topic.title()}",
                "purpose": f"Address {industry} {topic} scope and procurement needs.",
                "generation_instructions": f"Describe {industry} {topic} scope and evidence boundaries.",
                "retrieval_query": query if topic == "technical" else None})

    provider = StubProvider()
    monkeypatch.setattr(llm_module, "llm_service", provider)
    result = generation.plan_sections({"requirements": {"organization_industry": {"value": industry}}})
    custom = next(section for section in result["sections"] if section["id"] == "topic_technical")
    assert custom["technical"] is True
    assert custom["retrieval_query"] == query
    assert provider.calls == 1


def test_invalid_or_repeated_technical_queries_are_retried_then_rejected(monkeypatch):
    from backend.app.services import llm_service as llm_module

    class StubProvider:
        def __init__(self): self.calls = 0
        def generate_completion(self, prompt, **_kwargs):
            self.calls += 1
            topic = prompt.split("Topic: ", 1)[1].splitlines()[0]
            return json.dumps({"title": f"{topic.title()} technical",
                "purpose": f"Address {topic} scope and procurement requirements.",
                "generation_instructions": f"Describe {topic} evidence and response requirements.",
                "retrieval_query": "SAP BRIM integration and security technical evidence"})

    provider = StubProvider()
    monkeypatch.setattr(llm_module, "llm_service", provider)
    with pytest.raises(generation.RfpGenerationError):
        generation.plan_sections({"requirements": {"integrations": {"value": "Salesforce APIs"},
            "security_compliance": {"value": "SOC 2 and role-based access"}}})
    assert provider.calls == 2


def test_mandatory_narrative_sections_cannot_trigger_broad_retrieval(monkeypatch):
    from backend.app.services import llm_service as llm_module

    class StubProvider:
        def generate_completion(self, prompt, **_kwargs):
            return json.dumps({"title": "Utilities SAP Architecture",
                "purpose": "Address SAP technical architecture and evidence boundaries.",
                "generation_instructions": "Describe verified SAP architecture evidence and customer scope.",
                "retrieval_query": "SAP utilities BRIM technical architecture"})
    monkeypatch.setattr(llm_module, "llm_service", StubProvider())
    plan = generation.plan_sections({"requirements": {"organization_industry": {"value": "utilities"}}})
    requirements_section = next(section for section in plan["sections"] if section["id"] == "requirements")
    assert requirements_section["technical"] is False
    assert any(section["technical"] for section in plan["sections"] if section["id"] != "requirements")


def test_section_retrieval_is_scoped_and_invalid_evidence_markers_fail_grounding(monkeypatch):
    rag_calls = []

    def rag(_db, query, **kwargs):
        rag_calls.append(query)
        return {"answer": "SAP supports invented capability ZZZ123 [E9].", "citations": [
            {"ref": "E1", "snippet": "SAP BRIM billing evidence", "document": "SAP guide", "page": 4}],
            "web_sources": [], "grounding_score": 0.2, "verification_status": "unverified"}

    monkeypatch.setattr(generation.rag_service, "process_query", rag)
    monkeypatch.setattr(generation.grounding_service, "verify_answer", lambda *_args, **_kwargs: {
        "unsupported_claims": [], "contradicted_claims": [], "critical_unsupported_claims": [],
        "verification_status": "verified"})
    section = {"id": "subscriber_lifecycle", "title": "Subscriber lifecycle", "purpose": "Address subscriber lifecycle requirements.",
        "generation_instructions": "Draft only this section.", "requirement_ids": ["REQ-ORGANIZATION-INDUSTRY"],
        "technical": True, "retrieval_query": "SAP BRIM subscriber lifecycle evidence"}
    result = generation._run_section(None, SimpleNamespace(), "chat-1",
        {"requirements": {"organization_industry": {"value": "telecommunications"}}}, section)
    assert len(rag_calls) == 1
    assert rag_calls == ["SAP BRIM subscriber lifecycle evidence"]
    assert any("Invalid evidence markers" in failure["reason"] for failure in result["verification_failures"])
    assert "Vendor response requested" in result["content"]
    assert "invented capability" not in result["content"]


def test_nontechnical_section_uses_global_context_without_scholar_retrieval(monkeypatch):
    rag_calls = []
    monkeypatch.setattr(generation.rag_service, "process_query",
        lambda *_args, **_kwargs: rag_calls.append(True) or {})
    monkeypatch.setattr(generation.grounding_service, "verify_answer", lambda *_args, **_kwargs: {
        "unsupported_claims": [], "contradicted_claims": [], "critical_unsupported_claims": [],
        "verification_status": "verified"})

    section = {"id": "scope_objectives", "title": "Scope and objectives",
        "purpose": "Describe approved objectives.", "generation_instructions": "Use approved scope.",
        "requirement_ids": [], "technical": False}
    snapshot = {"requirements": {"business_objectives": {"value": "Reduce billing disputes"}}}

    result = generation._run_section(None, SimpleNamespace(), "chat-1", snapshot, section)

    assert not rag_calls
    assert result["citations"] == []
    assert result["rag_verification_status"] == "not_applicable"
    assert "billing disputes" in result["content"]


def test_traceability_covers_approved_requirements_and_quality_checks_duplicates():
    snapshot = {"requirements": {
        "organization_industry": {"value": "utilities"},
        "billing_models": {"value": ["move-in billing", "meter-to-cash"]},
        "deployment": {"value": "Private cloud"},
        "business_objectives": {"value": "Reduce billing disputes"},
    }, "assumptions": ["Peak volume needs confirmation"]}
    plan = {"sections": [
        {"id": "executive_summary", "title": "Executive Summary", "requirement_ids": ["REQ-ORGANIZATION-INDUSTRY"]},
        {"id": "scope_objectives", "title": "Scope", "requirement_ids": ["REQ-BUSINESS-OBJECTIVES"]},
        {"id": "technical", "title": "Technical Approach", "requirement_ids": ["REQ-BILLING-MODELS"], "technical": True},
        {"id": "requirements", "title": "Requirements", "requirement_ids": ["REQ-DEPLOYMENT"]},
        {"id": "vendor_response", "title": "Vendor Response", "requirement_ids": []},
    ]}
    sections = {item["id"]: {**item, "content": "Included.", "verification_status": "verified" if item.get("technical") else None}
                for item in plan["sections"]}
    primary = {req_id: item["id"] for item in plan["sections"] for req_id in item["requirement_ids"]}
    traceability = generation._traceability(snapshot, plan, sections, primary)
    assert len(traceability) == 4
    assert all(item["coverage_status"] == "recorded_only" for item in traceability)
    assert traceability[1]["document_section"] == "Technical Approach"
    assert traceability[1]["evidence_reference"] == "snapshot"
    snapshot["requirements"]["deployment"]["value"] = "Private cloud"
    snapshot["requirements"]["business_objectives"]["value"] = "utilities"
    quality = generation._combined_quality(snapshot, plan, sections, {"issues": [], "consistency_summary": "Consistent", "readability_summary": "Readable"})
    assert len(quality["duplicate_requirements"]) == 1
    assert quality["unresolved_assumptions"] == ["Peak volume needs confirmation"]


def test_corrective_generation_targets_are_bounded():
    sections = {f"technical_{index}": {"verification_failures": [{"claim": f"Claim {index}", "reason": "Needs evidence"}]}
                for index in range(5)}
    targets = generation._quality_targets({"issues": []}, sections)
    assert len(targets) == generation.MAX_CORRECTIVE_SECTIONS == 3
    assert generation.MAX_CORRECTIVE_ROUNDS == 1


def test_reference_rewrite_drops_model_invented_document_references():
    rendered = generation._rewrite_markers("Grounded statement [E1]. Invented statement [R99].", {"E1": "R1"})
    assert rendered == "Grounded statement [R1]. Invented statement ."
    assert generation._rewrite_markers("Grounded [E1][E2, E3].", {"E1": "R1", "E2": "R1", "E3": "R2"}) == "Grounded [R1, R2]."


@pytest.mark.parametrize("industry,implementation,migration", [
    ("Utilities", "Migration", True),
    ("Media and entertainment", "New implementation", False),
    ("Transportation", "Upgrade", False),
    ("Software subscriptions", "Expansion", False),
    ("Manufacturing", "Conversion", True),
])
def test_fallback_plan_adapts_to_industry_and_implementation(industry, implementation, migration):
    snapshot = {"requirements": {
        "organization_industry": {"value": industry},
        "implementation_type": {"value": implementation},
        "brim_modules": {"value": ["Convergent Invoicing"]},
    }}
    plan = generation._fallback_plan(snapshot)
    ids = {section["id"] for section in plan["sections"]}
    assert ("topic_migration" in ids) is migration
    executive = next(section for section in plan["sections"] if section["id"] == "executive_summary")
    content = generation._procurement_section(snapshot, executive)
    assert industry in content and implementation in content and "Convergent Invoicing" in content
    assert "Telecommunications" not in content


@pytest.mark.parametrize("industry,_request,custom_id,query", SCENARIOS)
def test_generation_persists_progress_traceability_citations_and_export_link(monkeypatch, industry, _request, custom_id, query):
    from backend.app.models.document_discovery import DocumentDiscoverySession
    from backend.app.models.message import Message
    from backend.app.models.user import User

    snapshot = {"requirements": {"organization_industry": {"value": industry}}, "assumptions": []}
    snapshot_json = generation.canonical_json(snapshot)
    row = SimpleNamespace(id="session-1", user_id="user-1", chat_id="chat-1", status="generating",
        approved_snapshot_json=snapshot_json, approved_snapshot_sha256=generation.snapshot_digest(snapshot_json),
        generation_json=json.dumps({"state": "generating", "sections": {}}), updated_at=None, version=2)
    assistant = SimpleNamespace(id="assistant-1", chat_id="chat-1", role="assistant", content="", source_type=None,
        grounding_score=None, citations=[], web_sources=[])
    owner = SimpleNamespace(id="user-1", is_admin=False)

    class Query:
        def __init__(self, model): self.model = model
        def filter(self, *_args): return self
        def with_for_update(self): return self
        def first(self):
            return {DocumentDiscoverySession: row, Message: assistant, User: owner}[self.model]

    class FakeDB:
        def query(self, model): return Query(model)
        def add_all(self, _values): pass
        def commit(self): pass
        def close(self): pass

    plan = _plan(industry, custom_id, query)
    monkeypatch.setattr(generation, "plan_sections", lambda _snapshot, **_kwargs: plan)
    def draft(_db, _user, _chat_id, _snapshot, section, *_args, **_kwargs):
        is_technical = section["technical"]
        return {**section, "status": "generated", "content": "Subscriber billing requirements. [E1]" if is_technical else "Vendor response instructions.",
            "citations": ([{"ref": "E1", "snippet": "SAP BRIM billing evidence", "document": "SAP BRIM Guide", "page": 12,
                            "source_type": "knowledge_base"}] if is_technical else []),
            "internal_release_by_ref": {"E1": "s4hana 2023"} if is_technical else {},
            "web_sources": [], "verification_failures": [], "verification_status": "verified" if is_technical else None,
            "grounding_score": 0.93}
    monkeypatch.setattr(generation, "_run_section", draft)
    monkeypatch.setattr(generation, "_quality_review", lambda *_args: {"issues": [], "consistency_summary": "Sections are consistent.",
        "readability_summary": "The document is readable."})
    from backend.app import database as database_module
    monkeypatch.setattr(database_module, "SessionLocal", FakeDB)
    exported = SimpleNamespace(id="a" * 32, filename="SAP-BRIM-RFP.docx", fmt="docx", size=512)
    monkeypatch.setattr(generation, "create_documents", lambda *_args, **_kwargs:
        (f"I've created [SAP-BRIM-RFP.docx](/generated-files/{exported.id})", [exported]))
    from backend.app.api import messages as message_api
    monkeypatch.setattr(message_api, "source_rows", lambda *_args: [])

    events = list(generation.run_generation("session-1", "user-1", "chat-1", "assistant-1"))

    assert any(event["type"] == "status" and "Planned" in event["message"] for event in events)
    final = next(event for event in events if event["type"] == "done")
    assert final["message_id"] == "assistant-1"
    assert row.status == "completed"
    persisted = json.loads(row.generation_json)
    assert persisted["quality_report"]["citation_validity"]["status"] == "passed"
    assert persisted["quality_report"]["evidence_register"][0]["release"] == "s4hana 2023"
    assert "s4hana 2023" not in str(final)
    assert persisted["quality_report"]["formatting"]["status"] == "passed"
    assert persisted["traceability_matrix"][0]["coverage_status"] == "recorded_only"
    assert persisted["files"][0]["filename"] == "SAP-BRIM-RFP.docx"
    assert "Document quality and verification" not in assistant.content
    assert "/generated-files/" + exported.id in assistant.content
    assert "[R1] SAP BRIM reference R1" in assistant.content
    assert "SAP BRIM Guide" not in assistant.content
    assert "[R1]" in final["answer"]


def test_approved_snapshot_and_generation_state_round_trip_in_postgres(fx):
    from backend.app.database import SessionLocal
    from backend.app.models.chat import Chat
    from backend.app.models.document_discovery import DocumentDiscoverySession

    user = fx.user()
    with SessionLocal() as db:
        chat = Chat(user_id=user.id, title="RFP persistence regression")
        db.add(chat)
        db.flush()
        snapshot_json = generation.canonical_json({"requirements": {"organization_industry": {"value": "utilities"}}})
        row = DocumentDiscoverySession(user_id=user.id, chat_id=chat.id, initial_request="Create a utilities RFP",
            status="awaiting_approval", approved_snapshot_json=snapshot_json,
            approved_snapshot_sha256=generation.snapshot_digest(snapshot_json),
            generation_json=generation.canonical_json({"state": "approved", "sections": {}}))
        db.add(row)
        db.commit()
        session_id = row.id
    with SessionLocal() as db:
        saved = db.get(DocumentDiscoverySession, session_id)
        assert saved is not None
        assert saved.approved_snapshot_sha256 == generation.snapshot_digest(saved.approved_snapshot_json)
        assert json.loads(saved.generation_json)["state"] == "approved"


def test_approval_snapshot_is_immutable_when_editable_state_changes(monkeypatch):
    from backend.app.api import document_discovery as discovery_api
    from backend.app.services.document_discovery import REQUIREMENT_CATALOG
    critical = {key: {"value": f"Approved {key}", "source": "questionnaire", "confirmation": "user_confirmed", "confidence": 1}
                for key, (_label, required) in REQUIREMENT_CATALOG.items() if required}
    row = SimpleNamespace(id="session-immutable", user_id="user-1", chat_id="chat-1", document_type="rfp",
        initial_request="Create an RFP for utilities", status="requirements_review", requirements_json=json.dumps({"values": critical, "metadata": {}}),
        questions_json="[]", answers_json="{}", generation_json="{}", version=4, approved_at=None,
        approved_snapshot_json=None, approved_snapshot_sha256=None, message_id=None)

    class Query:
        def filter(self, *_args): return self
        def with_for_update(self): return self
        def first(self): return row

    class FakeDB:
        def query(self, _model): return Query()
        def commit(self): pass
        def refresh(self, _row): pass

    monkeypatch.setattr(discovery_api.settings, "DOCUMENT_DISCOVERY_ENABLED", True)
    first = discovery_api.approve_requirements("session-immutable", 4, SimpleNamespace(id="user-1"), FakeDB())
    approved_snapshot = row.approved_snapshot_json
    approved_digest = row.approved_snapshot_sha256
    row.requirements_json = json.dumps({"values": critical | {"business_objectives": {"value": "Edited later"}}, "metadata": {}})
    second = discovery_api.approve_requirements("session-immutable", 5, SimpleNamespace(id="user-1"), FakeDB())
    assert first["approved_at"] == second["approved_at"]
    assert row.approved_snapshot_json == approved_snapshot
    assert row.approved_snapshot_sha256 == approved_digest == generation.snapshot_digest(approved_snapshot)


@pytest.mark.parametrize("missing_embedding", [False, True])
def test_telecommunications_review_exports_word_even_without_evidence(monkeypatch, fx, tmp_path, missing_embedding):
    from docx import Document
    from fastapi.testclient import TestClient
    from backend.app.config import settings
    from backend.app.database import SessionLocal
    from backend.app.main import app
    from backend.app.models.chat import Chat
    from backend.app.models.document_discovery import DocumentDiscoverySession
    from backend.app.services.document_discovery import apply_answers
    from backend.tests.org_helpers import headers_for

    answers = [
        {"organization_industry": "Telecommunications", "business_objectives": "Improve revenue recognition",
         "sap_landscape": ["SAP S/4HANA On-Premise", "SAP ECC", "SAP S/4HANA Cloud"],
         "brim_modules": ["Convergent Charging", "Convergent Invoicing", "Contract Accounts Receivable and Payable (FI-CA)"],
         "implementation_type": "Migration"},
        {"billing_models": "Hybrid subscription and usage", "deployment": "Private Cloud (SAP Cloud Platform)",
         "migration_scope": "Migrate last 12 months only", "security": ["ISO 27001", "GDPR"], "nonfunctional": "99.9% availability"},
        {"daily_usage_events": 2, "peak_event_throughput": "Skip", "invoice_processing_volume": "Skip",
         "annual_customer_growth": "Skip", "deliverables": "Data Migration Scripts and Logs"},
    ]

    def unavailable(*_args, **_kwargs):
        raise generation.RfpGenerationError("simulated provider unavailability")

    scholar_calls = []
    def scholar(*_args, **_kwargs):
        scholar_calls.append(True)
        if missing_embedding:
            raise RuntimeError("simulated missing embeddings")
        return {"answer": "Technical details could not be verified.", "verification_status": "abstention"}

    monkeypatch.setattr(settings, "DOCUMENT_DISCOVERY_ENABLED", True)
    monkeypatch.setattr(settings, "DOCUMENT_GENERATION_ENABLED", True)
    monkeypatch.setattr(settings, "GENERATED_FILES_DIR", tmp_path)
    monkeypatch.setattr(generation, "plan_sections", unavailable)
    monkeypatch.setattr(generation.rag_service, "process_query", scholar)

    owner = fx.user()
    foreign = fx.user()
    with SessionLocal() as db:
        chat = Chat(user_id=owner.id, title="Synthetic telecommunications RFP")
        db.add(chat)
        db.flush()
        row = DocumentDiscoverySession(user_id=owner.id, chat_id=chat.id, initial_request="I want to create an RFP.",
                                      status="requirements_review")
        requirements = {}
        for batch in answers:
            requirements = apply_answers(requirements, batch)
        row.requirements_json = generation.canonical_json({"values": requirements})
        db.add(row)
        db.flush()
        session_id = row.id
        db.commit()

    client = TestClient(app)
    root = f"/api/document-discovery/{session_id}"
    headers = headers_for(owner.id)
    approved = client.post(root + "/approve?version=1", headers=headers)
    assert approved.status_code == 200, approved.text
    def generate(version):
        response = client.post(root + "/generate", headers=headers, json={"version": version})
        assert response.status_code == 200
        return [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ")]

    if missing_embedding:
        create_documents = generation.create_documents
        monkeypatch.setattr(generation, "create_documents", lambda _owner, markdown, *_args, **_kwargs: (markdown, []))
        draft_events = generate(approved.json()["version"])
        first = client.get(root, headers=headers).json()
        assert first["quality_report"]["export"]["status"] == "failed"
        calls_before_retry = len(scholar_calls)
        monkeypatch.setattr(generation, "create_documents", create_documents)
        events = generate(first["version"])
        assert len(scholar_calls) == calls_before_retry
        for event_type in ("user_message", "done"):
            assert next(event["message_id"] for event in draft_events if event["type"] == event_type) == next(
                event["message_id"] for event in events if event["type"] == event_type
            )
    else:
        events = generate(approved.json()["version"])
    result = next((event for event in events if event.get("type") == "done"), None)
    assert result is not None, events[-1]
    markdown = result["answer"]
    file_id = re.search(r"/generated-files/([0-9a-f]{32})", markdown)[1]
    download_path = f"/api/files/{file_id}"
    downloaded = client.get(download_path, headers=headers)
    assert downloaded.status_code == 200
    assert client.get(download_path, headers=headers_for(foreign.id)).status_code == 404
    document = Document(io.BytesIO(downloaded.content))
    document_text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    for expected in ("Telecommunications", "Improve revenue recognition", "Convergent Charging", "Convergent Invoicing",
                     "FI-CA", "Hybrid subscription and usage", "Migrate last 12 months only", "99.9% availability",
                     "ISO 27001", "GDPR", "Data Migration Scripts and Logs", "go-live date are open decisions",
                     "Private Cloud (SAP Cloud Platform)", "revenue accounting process",
                     "service boundary", "execution and exception logs"):
        assert expected in document_text
    assert "REQ-TIMELINE" not in document_text
    assert "Technical details could not be verified" not in document_text
    assert "Document quality and verification" not in document_text
    headings = [p.text for p in document.paragraphs if p.style.name.startswith("Heading")]
    assert len(headings) == len(set(headings))
    assert next(p for p in document.paragraphs if p.text == "Contents").paragraph_format.page_break_before
    assert "PAGE" in document.sections[0].footer._element.xml
    assert "TOC" in document._element.xml
    compliance = next(table for table in document.tables if table.rows[0].cells[1].text == "Compliance status")
    assert all(not cell.text.strip() for row in compliance.rows[1:] for cell in row.cells[1:])
    assert {"PR-CC-RATING", "PR-CI-BILLING", "PR-FICA-ACCOUNTS"} <= {row.cells[0].text for row in compliance.rows[1:]}
    stored_ids = re.findall(r"/generated-files/([0-9a-f]{32})", markdown)
    assert len(stored_ids) == 2
    workbook = client.get(f"/api/files/{stored_ids[1]}", headers=headers)
    assert workbook.status_code == 200
    from zipfile import ZipFile
    with ZipFile(io.BytesIO(workbook.content)) as exported:
        assert exported.testzip() is None
        assert b"Vendor compliance matrix" in exported.read("xl/workbook.xml")
        assert b"PR-CC-RATING" in exported.read("xl/sharedStrings.xml")
    assert client.get(root + "/verification", headers=headers).status_code == 403

    completed = client.get(root, headers=headers).json()
    report = completed["quality_report"]
    trace = {item["requirement_id"]: item for item in completed["traceability_matrix"]}
    assert report["technical_evidence"]["status"] == "unverified"
    assert report["citation_validity"]["status"] == "failed"
    assert report["internal_consistency"]["status"] == "not_executed"
    assert report["export"]["status"] == "passed"
    assert "unsupported_claims" not in report["technical_evidence"]
    assert trace["REQ-DAILY-USAGE-EVENTS"]["approved_requirement"] == "2"
    assert trace["REQ-DAILY-USAGE-EVENTS"]["coverage_status"] == "requires_clarification"
    assert trace["REQ-PEAK-EVENT-THROUGHPUT"]["coverage_status"] == "deferred"
    assert trace["REQ-MIGRATION-SCOPE"]["coverage_status"] == "vendor_confirmation_required"
    if not missing_embedding:
        revision = client.post(root + "/revise", headers=headers)
        assert revision.status_code == 201
        revised = revision.json()
        assert revised["id"] != session_id and revised["status"] == "requirements_review"
        assert client.post(root + "/revise", headers=headers).json()["id"] == revised["id"]
        assert client.post(root + "/revise", headers=headers_for(foreign.id)).status_code == 404
        revision_approved = client.post(f"/api/document-discovery/{revised['id']}/approve?version={revised['version']}", headers=headers)
        assert revision_approved.status_code == 200, revision_approved.text
        with SessionLocal() as db:
            original = db.get(DocumentDiscoverySession, session_id)
            following = db.get(DocumentDiscoverySession, revised["id"])
            assert original.approved_snapshot_sha256 == generation.snapshot_digest(original.approved_snapshot_json)
            assert json.loads(following.approved_snapshot_json)["revision_of"]["snapshot_sha256"] == original.approved_snapshot_sha256

    artifact_directory = os.environ.get("RFP_REVIEW_ARTIFACT_DIR")
    if artifact_directory and not missing_embedding:
        output = Path(artifact_directory)
        output.mkdir(parents=True, exist_ok=True)
        (output / "Telecommunications SAP BRIM RFP.docx").write_bytes(downloaded.content)
        (output / "Vendor response workbook.xlsx").write_bytes(workbook.content)
        (output / "requirement-traceability.json").write_text(json.dumps(list(trace.values()), indent=2), encoding="utf-8")
        with SessionLocal() as db:
            state = json.loads(db.get(DocumentDiscoverySession, session_id).generation_json)
        (output / "internal-verification.json").write_text(json.dumps(state["quality_report"], indent=2), encoding="utf-8")


def test_technical_verification_excludes_headers_and_keeps_supported_statements(monkeypatch):
    calls = []
    def verify(_query, statement, evidence, **_kwargs):
        assert evidence[0]["sap_release"] == "s4hana 2023"
        calls.append(statement)
        verified = "unsupported" not in statement
        return {"verification_status": "verified" if verified else "unverified",
                "all_material_claims_cited": verified}

    monkeypatch.setattr(generation.grounding_service, "verify_answer", verify)
    def query(*_args, include_internal_release_metadata, **_kwargs):
        assert include_internal_release_metadata
        return {
            "answer": ("### Component responsibilities\n\n| Module | Purpose |\n|---|---|\n"
                       "| SAP CC | SAP CC handles rating [E1]. |\n\nAn unsupported feature [E1]."),
            "verification_status": "partial",
            "citations": [{"ref": "E1", "snippet": "SAP CC handles rating", "document": "Charging guide"}],
            "internal_release_by_ref": {"E1": "s4hana 2023", "E2": "s4hana 2022"},
        }
    monkeypatch.setattr(generation.rag_service, "process_query", query)
    section = generation._fallback_plan({"requirements": {"brim_modules": {"value": "CC"}}})["sections"][-1]
    draft = generation._run_section(None, SimpleNamespace(), "chat", {"requirements": {}}, section)
    assert len(calls) == 2
    assert all("Purpose" not in statement and "Component responsibilities" not in statement for statement in calls)
    assert "handles rating [E1]" in draft["content"]
    assert "unsupported feature" not in draft["content"]
    assert draft["verification_status"] == "partial"
    assert draft["internal_release_by_ref"] == {"E1": "s4hana 2023"}
    assert "sap_release" not in draft["citations"][0]
