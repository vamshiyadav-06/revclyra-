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
    # The selected components are listed by their abbreviation (Convergent Invoicing -> CI).
    assert industry in content and implementation in content and "The selected BRIM components are CI." in content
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
        def join(self, *_args): return self
        def order_by(self, *_args): return self
        def all(self): return []  # no attached documents in this chat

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
    # Every approved value and the provenance discovery recorded for it reach the Word file.
    with SessionLocal() as db:
        approved_snapshot = json.loads(db.get(DocumentDiscoverySession, session_id).approved_snapshot_json)
    everything = document_text + "\n" + "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
    for row in generation._requirement_rows(approved_snapshot):
        if row["key"] != "timeline":
            assert row["id"] in everything and row["requirement"] in everything, row
    assert "Source: questionnaire response." in document_text
    assert next(p for p in document.paragraphs if p.text == "Contents").paragraph_format.page_break_before
    assert "PAGE" in document.sections[0].footer._element.xml
    assert "TOC" in document._element.xml
    compliance = next(table for table in document.tables if table.rows[0].cells[1].text == "Compliance status")
    # Vendor response cells are not invented: they are marked TBD for the vendor, never left blank.
    assert all(cell.text == "TBD" for row in compliance.rows[1:] for cell in row.cells[1:])
    # Only the vendor/evaluator response tables carry TBD; tables built from approved data or generated content do not.
    response_tables = {"Compliance status", "Vendor interface response", "Evaluator score (0–5)", "One-time"}
    for table in document.tables:
        if not response_tables & {cell.text for cell in table.rows[0].cells}:
            assert all(cell.text != "TBD" for row in table.rows for cell in row.cells), table.rows[0].cells[0].text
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
                       "| SAP CC | SAP CC handles rating [E1]. |\n\nAn unsupported feature [E1].\n\n"
                       "Claim validation failed."),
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
    assert "Claim validation failed" not in draft["content"]
    assert draft["verification_status"] == "partial"
    assert draft["internal_release_by_ref"] == {"E1": "s4hana 2023"}
    assert "sap_release" not in draft["citations"][0]


def test_procurement_matrices_mark_only_vendor_and_evaluator_cells_tbd():
    from backend.app.services import rfp_procurement
    rows = [{"key": "brim_modules", "id": "REQ-BRIM-MODULES", "status": "approved",
             "requirement": "Convergent Charging, Convergent Invoicing, FI-CA"},
            {"key": "security", "id": "REQ-SECURITY", "status": "approved", "requirement": "ISO 27001"}]
    model = rfp_procurement.build_procurement(rows)
    response_columns = {"Compliance status", "Approach", "Supporting evidence", "Deviations", "Standard or customization",
                        "Dependencies", "Commercial impact", "Comments", "Vendor interface response", "Frequency", "Owner",
                        "Error handling and reconciliation", "Security", "Proposed technology", "Release dependencies",
                        "Evaluator score (0–5)", "One-time", "Recurring", "Currency and assumptions"}
    for workbook in (False, True):
        markdown = rfp_procurement.render_matrices(model, workbook=workbook)
        for block in markdown.split("\n\n## "):
            lines = [line for line in block.splitlines() if line.startswith("|")]
            header = [cell.strip() for cell in re.split(r"(?<!\\)\|", lines[0])[1:-1]]
            for line in lines[2:]:
                cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]]
                for column, value in zip(header, cells):
                    assert (value == "TBD") == (column in response_columns), (column, value)
        assert "| PR-CC-RATING | TBD | TBD | TBD | TBD |" in markdown or workbook
        assert "| Licensing | TBD | TBD | TBD |" in markdown
        # Values built from approved data are kept.
        assert "REQ-BRIM-MODULES" in markdown and "Scenario results, exception records" in markdown
    # A parent requirement that was not approved is neither invented nor marked TBD: it is not a vendor response.
    orphan = rfp_procurement.render_matrices(rfp_procurement.build_procurement([]))
    assert re.search(r"\| PR-SCOPE-RESPONSE – Project scope \| [^|]+ \|  \| ", orphan)



def _rich_snapshot():
    return {
        "review_version": 3, "approved_at": "2026-12-20T10:00:00+00:00",
        "requirements": {
            "organization_industry": {"value": "Utilities", "source": "questionnaire", "confirmation": "user_confirmed",
                                      "approval_status": "approved"},
            "brim_modules": {"value": ["Convergent Charging", "Convergent Invoicing"], "source": "attachment",
                             "confirmation": "explicit", "approval_status": "approved",
                             "evidence": "Scope covers Convergent Charging and Convergent Invoicing"},
            "timeline": {"value": {"start": "2027-01", "end": "2027-12", "milestones": "Go-live in Q4 2027"},
                         "source": "questionnaire", "confirmation": "user_confirmed", "approval_status": "approved"},
            "deployment": {"value": "SAP S/4HANA hybrid", "source": "questionnaire", "confirmation": "user_confirmed",
                           "approval_status": "approved", "clarification_status": "required",
                           "validation_issue": "Confirm the ERP edition and hosting responsibilities."},
            "peak_event_throughput": {"value": "50000 events per second", "source": "questionnaire", "confirmation": "user_confirmed",
                                      "approval_status": "approved", "clarification_status": "required",
                                      "validation_issue": "The stated peak is 2,160x the daily average.",
                                      "sizing_analysis": {"daily_events": "2000000", "peak_events_per_second": "50000",
                                                          "average_events_per_second": "23.15", "peak_to_average_ratio": "2160.00",
                                                          "seconds_for_daily_volume_at_peak": "40.0000", "review_ratio": "20"}},
            "support_expectations": {"value": "24x7 hypercare for 3 months", "source": "conversation_history",
                                     "confirmation": "legacy", "approval_status": "not_approved"},
            "project_budget": {"value": "Deferred (TBD)", "source": "questionnaire", "confirmation": "deferred",
                               "approval_status": "not_approved"},
            "traceability_matrix": {"value": "Requirement traceability matrix", "source": "initial_request",
                                    "confirmation": "explicit", "approval_status": "approved",
                                    "evidence": "include a requirement traceability matrix"},
        },
        "assumptions": ["Unverified extraction for invoice_processing_volume: 3 million invoices per month",
                        "Existing ECC remains the system of record during cutover"],
        "ambiguities": [{"requirement_key": "availability_target", "explanation": "We detected 99.5% with low confidence. Please confirm.",
                         "source": "attachment", "evidence": "target 99.5% uptime"}],
    }


def _render_rich(snapshot):
    rows = generation._requirement_rows(snapshot)
    plan = generation._normalize_plan_payload({"sections": [
        {"id": key, **defaults, "requirement_ids": [], "technical": False, "retrieval_query": None}
        for key, defaults in generation.MANDATORY_SECTION_DEFAULTS.items()]}, rows)
    sections = {item["id"]: {"content": f"Body of {item['title']}."} for item in plan["sections"]}
    primary = generation._append_approved_requirements(plan, snapshot, sections)
    for section in sections.values():
        section["rendered_content"] = section["content"]
    traceability = generation._traceability(snapshot, plan, sections, primary)
    procurement = generation.rfp_procurement.build_procurement(rows)
    for entry in traceability:
        entry["detailed_requirement_ids"] = [item["id"] for item in procurement["requirements"] if entry["requirement_id"] in item["parents"]]
        entry["acceptance_ids"] = [item["id"] for item in procurement["acceptance"] if item["requirement_id"] in entry["detailed_requirement_ids"]]
    references = {"R1": {"document": "CI Configuration Guide", "page": 12, "section": "Billing", "sap_release": "2023",
                         "url": "https://help.sap.com/ci"}}
    markdown = generation._render_document(snapshot, plan, sections, references, "Review required", procurement, traceability)
    return markdown, rows, procurement, traceability


def test_every_recorded_piece_of_information_reaches_the_document_word_and_pdf():
    import unicodedata
    import pymupdf as fitz
    from docx import Document
    from backend.app.services import document_generator as dg

    snapshot = _rich_snapshot()
    markdown, rows, procurement, traceability = _render_rich(snapshot)
    expected = [
        # every requirement value, with its status, including the one recorded without customer confirmation
        "Utilities", "Convergent Charging, Convergent Invoicing", "SAP S/4HANA hybrid", "50000 events per second",
        "24x7 hypercare for 3 months", "recorded, not confirmed by the customer", "Deferred (TBD)",
        # the whole timeline, not only start and end
        "2027-01 through 2027-12", "Go-live in Q4 2027",
        # provenance, quoted source text, clarification findings and the sizing calculation
        "Source: questionnaire response.", "Source: uploaded document", "Scope covers Convergent Charging and Convergent Invoicing",
        "Source: conversation.", "Clarification needed: Confirm the ERP edition and hosting responsibilities.",
        "The stated peak is 2,160x the daily average.", "peak-to-average ratio 2160.00", "average events per second 23.15",
        # assumptions and ambiguities
        "Assumptions and unresolved items", "3 million invoices per month", "Existing ECC remains the system of record during cutover",
        "We detected 99.5% with low confidence. Please confirm.", "target 99.5% uptime",
        # references with every recorded attribute
        "CI Configuration Guide, p. 12, Billing, release 2023", "https://help.sap.com/ci",
        # requested traceability matrix
        "Requirement traceability matrix",
        # document metadata
        "Requirements review version:", "2026-12-20",
    ]
    expected += [row["id"] for row in rows]
    expected += [item["justification"] for item in procurement["requirements"]]
    expected += [item["approver"] for item in procurement["acceptance"]]
    plain = dg._clean_markdown(markdown).replace("\\", "")
    for value in expected:
        assert value in plain, value

    word = Document(io.BytesIO(dg.render_docx(markdown, "RFP", rfp=True)))
    word_text = "\n".join(p.text for p in word.paragraphs) + "\n" + "\n".join(
        cell.text for table in word.tables for row in table.rows for cell in row.cells)
    pdf = fitz.open("pdf", dg.render_pdf(markdown, "RFP"))
    # NFKC folds the typographic ligatures (fi, fl) that PDF text extraction returns.
    # Compared without whitespace: table cells wrap lines, also after hyphens.
    pdf_text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", " ".join(page.get_text() for page in pdf)))
    for value in expected:
        if value == "https://help.sap.com/ci":
            assert value in word._element.xml or value in word.part.rels.__repr__() or any(
                rel.target_ref == value for rel in word.part.rels.values())
            continue
        assert value in word_text, value
        assert re.sub(r"\s+", "", value) in pdf_text, value
    trace_table = next(t for t in word.tables if t.rows[0].cells[-1].text == "Acceptance criteria")
    assert {row.cells[0].text for row in trace_table.rows[1:]} == {row["requirement_id"] for row in traceability}
    assert all(cell.text.strip() for row in trace_table.rows for cell in row.cells)
    # No value that exists is replaced by TBD: TBD appears only for the deferred budget and the vendor/evaluator cells.
    lines = [line for line in plain.splitlines() if "TBD" in line and not line.startswith("|")]
    assert lines == [line for line in lines if "Deferred (TBD)" in line or "REQ-PROJECT-BUDGET" in line], lines


def test_traceability_matrix_is_always_rendered_from_objectives_to_acceptance():
    # Every RFP traces objectives -> requirements -> deliverables -> vendor response -> acceptance criteria, whether or
    # not the customer named the matrix.
    snapshot = _rich_snapshot()
    snapshot["requirements"].pop("traceability_matrix")
    markdown, rows, *_ = _render_rich(snapshot)
    assert "## Requirement traceability matrix" in markdown
    assert ("| Requirement ID | Requirement and RFP section | Business objectives | Deliverables and vendor response | "
            "Acceptance criteria |") in markdown
    assert all(f"| {row['id']} |" in markdown for row in rows)


def test_plain_value_keeps_every_part_of_a_value_and_marks_only_missing_values_tbd():
    assert generation._plain_value({"start": "2027-01", "end": "2027-12", "milestones": "Go-live Q4"}) == "2027-01 through 2027-12; milestones: Go-live Q4"
    assert generation._plain_value({"start": "2027-01"}) == "2027-01"
    assert generation._plain_value(None) == "TBD"
    assert generation._plain_value(["A", "B"]) == "A, B"


def test_rfp_docx_table_cells_keep_link_targets():
    from docx import Document
    from backend.app.services import document_generator as dg

    word = Document(io.BytesIO(dg.render_docx("| Ref | Source |\n|---|---|\n| R1 | [Guide](https://help.sap.com/x) |", "RFP", rfp=True)))
    assert word.tables[0].rows[1].cells[1].text == "Guide" or "Guide" in word.tables[0].rows[1].cells[1]._tc.xml
    assert any(rel.target_ref == "https://help.sap.com/x" for rel in word.part.rels.values())


# ---- generated RFP text: separators, summaries and evidence ------------------------------------------------------

LANDSCAPE = ("The current ERP is SAP ECC. The exact SAP ECC version and Enhancement Package level have not yet been "
             "confirmed and should be treated as an open item for the discovery phase. SAP ECC must integrate with the new "
             "SAP BRIM solution. Other relevant systems, such as SAP CRM, SAP BW, SAP PI/PO or SAP Integration Suite, should "
             "be assessed during discovery to confirm whether they are part of the existing landscape.")


def _summary_snapshot():
    snapshot = _rich_snapshot()
    snapshot["requirements"].update({
        "sap_landscape": {"value": LANDSCAPE, "source": "questionnaire", "confirmation": "user_confirmed",
                          "approval_status": "approved"},
        "business_objectives": {"value": ["Reduce billing errors", "Reduce billing cycle time"], "source": "questionnaire",
                                "confirmation": "user_confirmed", "approval_status": "approved"},
    })
    return snapshot


def test_rfp_text_uses_no_middle_dot_and_inserts_no_formatting_characters():
    """A literal middle dot (U+00B7) separated requirement IDs from their labels; in Word it looks like the space
    mark shown with formatting marks on. The generated DOCX and PDF contain no middle dot or pilcrow (U+00B6)."""
    import zipfile
    import pymupdf as fitz
    from backend.app.services import document_generator as dg

    markdown, *_ = _render_rich(_summary_snapshot())
    assert "\u00b7" not in markdown and "\u00b6" not in markdown
    assert "- **REQ-ORGANIZATION-INDUSTRY – Organization and industry (customer-approved):** Utilities" in markdown
    assert "| PR-CC-RATING – Convergent Charging |" in markdown
    title = dg.title_of(markdown)
    xml = zipfile.ZipFile(io.BytesIO(dg.render_docx(markdown, title, rfp=True))).read("word/document.xml").decode()
    text = "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", xml))
    assert "\u00b7" not in text and "\u00b6" not in text
    assert "REQ-ORGANIZATION-INDUSTRY – Organization and industry" in text
    pdf = "".join(page.get_text() for page in fitz.open("pdf", dg.render_pdf(markdown, title)))
    assert "\u00b7" not in pdf and "\u00b6" not in pdf


def test_scope_summary_shortens_long_values_at_a_sentence_end_and_points_to_the_full_requirement():
    snapshot = _summary_snapshot()
    scope = generation._procurement_section(snapshot, {"id": "scope_objectives", "title": "Project Scope and Objectives"})
    line = next(item for item in scope.splitlines() if item.startswith("- **Existing SAP landscape:**"))
    assert line.endswith("integrate with the new SAP BRIM solution. Full requirement: REQ-SAP-LANDSCAPE.")
    assert "assessed during discover" not in line  # was cut mid-word at 350 characters
    markdown, *_ = _render_rich(snapshot)
    assert generation._markdown_value(LANDSCAPE) in markdown  # the full value is still in the document
    assert generation._summary_value("Short value", "REQ-X") == "Short value"
    assert generation._summary_value("x" * 400, "REQ-X") == "x" * 400  # no sentence end: kept whole, never cut


def test_executive_summary_lists_objectives_and_omits_an_all_of_the_above_industry():
    snapshot = _summary_snapshot()
    summary = generation._procurement_section(snapshot, {"id": "executive_summary", "title": "Executive Summary"})
    assert "The customer operates in Utilities." in summary
    assert "The stated business objectives are: Reduce billing errors; Reduce billing cycle time." in summary
    snapshot["requirements"]["organization_industry"]["value"] = "All of the above"
    summary = generation._procurement_section(snapshot, {"id": "executive_summary", "title": "Executive Summary"})
    assert "The customer operates in" not in summary
    markdown, *_ = _render_rich(snapshot)
    assert markdown.startswith("# SAP BRIM Request for Proposal\n")


def test_open_quantities_are_listed_as_a_sentence():
    snapshot = {"requirements": {key: {"value": 5, "source": "questionnaire", "confirmation": "user_confirmed",
                                       "approval_status": "approved"}
                                 for key in ("daily_usage_events", "annual_customer_growth")}}
    text = generation._procurement_section(snapshot, {"id": "topic_performance", "title": "Performance"})
    assert "Confirm the unit and scale for daily usage-event volume and annual customer growth before sizing" in text


@pytest.mark.parametrize("statement", [
    "Unrelated Products: Other sources refer to security guides for SAP Cloud for Customer [R1].",
    "The source evidence does not specify a single global SAP release [R1].",
    "SAP Help Portal web sources outline specific documentation pathways for SAP BRIM data migration [R1].",
    "Generic Security Content: a final source lists general SAP security webcasts [R1].",
])
def test_statements_about_the_sources_are_not_printed_as_sap_evidence(statement, monkeypatch):
    called = []
    monkeypatch.setattr(generation.grounding_service, "verify_answer", lambda *a, **k: called.append(a) or {})
    accepted, _checks, _failures = generation._supported_section_claims(
        "query", statement, [{"evidence_id": "R1", "snippet": "text"}], "general")
    assert accepted == [] and called == []


def _brd_snapshot():
    from backend.tests.test_rfp_source import BRD
    from backend.app.services import rfp_source
    register = rfp_source.build_register([{"name": "brd.docx", "text": BRD, "file_type": "docx"}])
    snapshot = _rich_snapshot()
    snapshot["requirements"].pop("traceability_matrix")
    for key, fact in rfp_source.catalog_facts(register).items():
        snapshot["requirements"].setdefault(key, {**fact, "approval_status": "approved"})
    snapshot["source_documents"] = register
    return snapshot, register


def _render_brd(snapshot):
    rows = generation._requirement_rows(snapshot)
    plan = generation._normalize_plan_payload({"sections": [
        {"id": key, **defaults, "requirement_ids": [], "technical": False, "retrieval_query": None}
        for key, defaults in generation.MANDATORY_SECTION_DEFAULTS.items()]}, rows)
    sections = {item["id"]: {"content": f"Body of {item['title']}."} for item in plan["sections"]}
    primary = generation._append_approved_requirements(plan, snapshot, sections)
    for section in sections.values():
        section["rendered_content"] = section["content"]
    traceability = generation._traceability(snapshot, plan, sections, primary)
    procurement = generation.rfp_procurement.build_procurement(
        rows, None, [item for item in generation._customer_statements(snapshot)
                     if not item.get("from_snapshot") or item["category"] == "acceptance"])
    traceability += generation._source_traceability(snapshot)
    generation._link_traceability(traceability, snapshot, procurement)
    markdown = generation._render_document(snapshot, plan, sections, {}, "Review required", procurement, traceability)
    return markdown, procurement, traceability


def test_workflow_2_every_statement_of_the_customers_document_reaches_the_rfp_word_and_pdf():
    import unicodedata
    import pymupdf as fitz
    from docx import Document
    from backend.app.services import document_generator as dg
    from backend.app.services import rfp_source

    snapshot, register = _brd_snapshot()
    markdown, procurement, traceability = _render_brd(snapshot)
    plain = dg._clean_markdown(markdown).replace("\\", "")
    statements = [item["text"] for item in register["items"]]
    assert "## Customer Requirements Baseline" in markdown
    for text in ["Contoso Energy serves 2 million customers in three countries.", "Meter data management",
                 "The system must rate time-of-use tariffs", "99.5% of invoices correct in UAT"] + [
                     line for line in statements if "|" not in line and ";" not in line]:
        assert text in plain, text
    # Every customer requirement is a row of the vendor compliance matrix, under its own ID.
    ids = [item["id"] for item in rfp_source.statements(register, "requirement")]
    assert "FR-1" in ids and all(re.search(rf"\| {re.escape(i)} \|", markdown) for i in ids)
    # Acceptance criteria and deliverables that name a requirement are linked to it as stated by the customer.
    by_id = {entry["requirement_id"]: entry for entry in traceability}
    acceptance = next(item for item in register["items"] if item["category"] == "acceptance" and item["id"])
    deliverable = next(item for item in register["items"] if item["text"] == "Data migration scripts for FR-2")
    assert [acceptance["id"], "stated"] in by_id["FR-1"]["links"]["acceptance"]
    assert [deliverable["id"], "stated"] in by_id["FR-2"]["links"]["deliverables"]
    assert "Stated by the customer" in markdown  # customer acceptance rows in the deliverables and acceptance table

    word = Document(io.BytesIO(dg.render_docx(markdown, "RFP", rfp=True)))
    word_text = "\n".join(p.text for p in word.paragraphs) + "\n" + "\n".join(
        cell.text for table in word.tables for row in table.rows for cell in row.cells)
    pdf_text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", " ".join(
        page.get_text() for page in fitz.open("pdf", dg.render_pdf(markdown, "RFP")))))
    for text in ("Contoso Energy serves 2 million customers in three countries.", "Prepaid balances must update within 5 minutes.",
                 "All customer data must be stored in the EU.", "The system must rate time-of-use tariffs",
                 "99.5% of invoices correct in UAT", "Meter data management", "Customer Requirements Baseline"):
        assert text in word_text, text
        assert re.sub(r"\s+", "", text) in pdf_text, text
    headings = [p.text for p in word.paragraphs if p.style.name.startswith("Heading")]
    assert len(headings) == len(set(headings))
    trace_table = next(t for t in word.tables if t.rows[0].cells[-1].text == "Acceptance criteria")
    assert {row.cells[0].text for row in trace_table.rows[1:]} == {row["requirement_id"] for row in traceability}


def test_requested_topics_are_labelled_and_become_open_questions_with_recommendations_kept_apart():
    snapshot = _rich_snapshot()
    snapshot["requirements"]["security"] = {
        "value": "Security: requested RFP topic (include security); customer-specific requirements not stated",
        "source": "initial_request", "confirmation": "explicit", "approval_status": "approved", "topic_only": True}
    markdown, rows, procurement, _ = _render_rich(snapshot)
    security = next(row for row in rows if row["key"] == "security")
    assert security["status"] == "requested_topic"
    assert "requested RFP topic; vendors propose the specific requirements" in markdown
    assert "## Recommendations and Open Questions" in markdown
    assert f"**Open question – {security['id']} Security" in markdown
    assert "**Open question – Procurement timetable:**" in markdown
    assert "- **Recommendation:**" in markdown
    # Recommendations are kept apart from the customer's values: none is printed inside the requirement sections.
    head = markdown.split("## Recommendations and Open Questions")[0]
    assert "**Recommendation:**" not in head and "**Open question" not in head


def test_questionnaire_answers_are_cleaned_worded_as_requirements_and_close_their_open_items():
    from backend.app.services.rfp_output_cleanup import finalize_document

    snapshot = _rich_snapshot()
    answered = {"value": '> A realistic customer response would be: "We need **real-time** rating for prepaid customers."',
                "source": "questionnaire", "confirmation": "user_confirmed", "approval_status": "approved"}
    snapshot["requirements"]["billing_models"] = answered
    snapshot["requirements"]["invoice_processing_volume"] = {
        "value": "3 million invoices per month", "source": "questionnaire", "confirmation": "user_confirmed",
        "approval_status": "approved"}
    snapshot["ambiguities"].append({"requirement_key": "billing_models", "explanation": "Billing model unclear."})
    markdown, rows, *_ = _render_rich(snapshot)
    billing = next(row for row in rows if row["key"] == "billing_models")
    assert billing["status"] == "approved"
    assert billing["requirement"] == "We need real-time rating for prepaid customers."
    assert f"**{billing['id']} – " in markdown
    assert "The solution shall provide real-time rating for prepaid customers." in markdown
    assert "realistic" not in markdown and "\\*\\*" not in markdown and "\\>" not in markdown
    # Answered in the questionnaire: neither the unverified extraction nor the ambiguity is still open.
    assert "Unverified extraction" not in markdown and "detected but not verified" not in markdown
    assert "Billing model unclear." not in markdown
    # Still unanswered: kept.
    assert "We detected 99.5% with low confidence. Please confirm." in markdown
    assert "Existing ECC remains the system of record during cutover" in markdown
    approved = {row["id"] for row in rows if row["status"] == "approved"}
    text, report = finalize_document(markdown, approved)
    assert report["status"] == "passed" and not report["reverted"], report
    assert [line for line in text.splitlines() if line.startswith("## ")] == \
        [line for line in markdown.splitlines() if line.startswith("## ")]
    assert set(re.findall(r"REQ-[A-Z0-9-]+", text)) == set(re.findall(r"REQ-[A-Z0-9-]+", markdown))
    assert all(f"Open question – {req}" not in text for req in approved)
    # The skipped budget is still the only deferred value and still an open question.
    assert "Deferred (TBD)" in text and "Open question – REQ-PROJECT-BUDGET" in text


def test_executive_summary_uses_business_information_company_name_and_module_abbreviations():
    snapshot = _rich_snapshot()
    snapshot["requirements"]["organization_industry"]["organization_name"] = "Acme Telecom plc"
    snapshot["requirements"]["brim_modules"]["value"] = [
        "Subscription Order Management (SOM)", "Convergent Charging", "Convergent Mediation", "Convergent Invoicing",
        "FI-CA", "RAR", "Convergent Charging must rate prepaid usage in real time"]
    snapshot["requirements"]["business_objectives"] = {
        "value": ["Reduce revenue leakage", "Vendor response requested: Describe the approach."],
        "source": "questionnaire", "confirmation": "user_confirmed", "approval_status": "approved"}
    snapshot["requirements"]["implementation_type"] = {
        "value": "Vendor response requested: Propose phases.", "source": "attachment", "confirmation": "explicit",
        "approval_status": "approved"}
    text = generation._procurement_section(snapshot, {"id": "executive_summary", "title": "Executive Summary"})
    assert "Acme Telecom plc operates in Utilities." in text
    assert "The selected BRIM components are SOM, CC, CM, CI, FI-CA, and RAR." in text
    assert "Special considerations for these components: Convergent Charging must rate prepaid usage in real time." in text
    assert "The stated business objective is Reduce revenue leakage." in text
    for instructional in ("Vendor response requested", "Recommendation", "Open question", "Evidence reference"):
        assert instructional not in text
    # Compliance text is never printed as the industry; without a company name the generic wording stays.
    snapshot["requirements"]["organization_industry"] = {
        "value": "In addition to ISO 27001 and GDPR, the solution must comply with PCI DSS.", "source": "attachment",
        "confirmation": "explicit", "approval_status": "approved"}
    text = generation._procurement_section(snapshot, {"id": "executive_summary", "title": "Executive Summary"})
    assert "operates in" not in text and "ISO 27001" not in text
    snapshot["requirements"]["organization_industry"] = {"value": "Telecommunications", "source": "questionnaire",
                                                         "confirmation": "user_confirmed", "approval_status": "approved"}
    text = generation._procurement_section(snapshot, {"id": "executive_summary", "title": "Executive Summary"})
    assert "The customer operates in Telecommunications." in text


def test_deferred_notice_is_dropped_when_nothing_was_deferred():
    snapshot = _rich_snapshot()
    snapshot["requirements"].pop("project_budget")
    snapshot["assumptions"].append("Unanswered optional details are deferred for vendor response and will be marked TBD.")
    assert not any("deferred for vendor response" in line for line in generation._open_items(snapshot))
    snapshot = _rich_snapshot()
    snapshot["assumptions"].append("Unanswered optional details are deferred for vendor response and will be marked TBD.")
    assert any("deferred for vendor response" in line for line in generation._open_items(snapshot))


def test_vendor_response_section_gives_every_vendor_the_same_proposal_structure():
    structure = generation.VENDOR_PROPOSAL_STRUCTURE
    text = generation._procurement_section(_rich_snapshot(), {"id": "vendor_response", "title": "Vendor Response"})
    assert text.startswith("**Vendor response requested:**") and text.endswith(structure)
    assert "9. Assumptions, exclusions and deviations" in structure
    assert "including the IDs of the Customer Requirements Baseline" in structure
    other = generation._procurement_section(_rich_snapshot(), {"id": "scope_objectives", "title": "Scope"})
    assert structure not in other


def test_paragraphs_repeated_word_for_word_are_printed_once():
    seen = set()
    paragraph = "The vendor shall describe its approach to the delivery of every in-scope capability in full detail."
    first = generation._without_repeats(f"Intro.\n\n{paragraph}", seen)
    second = generation._without_repeats(f"{paragraph}\n\n| a | b |\n\n- {paragraph}", seen)
    assert paragraph in first and second == f"| a | b |\n\n- {paragraph}"


def test_approval_records_every_document_attached_in_the_chat_as_the_source_register(fx, monkeypatch):
    from backend.app.api import document_discovery as discovery_api
    from backend.app.database import SessionLocal
    from backend.app.models.chat import Chat
    from backend.app.models.document_discovery import DocumentDiscoverySession
    from backend.app.models.message import Message
    from backend.app.models.uploaded_attachment import UploadedAttachment
    from backend.app.services.document_discovery import REQUIREMENT_CATALOG
    from backend.tests.test_rfp_source import BRD

    monkeypatch.setattr(discovery_api.settings, "DOCUMENT_DISCOVERY_ENABLED", True)
    critical = {key: {"value": f"Approved {key}", "source": "questionnaire", "confirmation": "user_confirmed", "confidence": 1}
                for key, (_label, required) in REQUIREMENT_CATALOG.items() if required}
    user = fx.user()
    big = BRD + "\n\n## 8. Appendix\n\n" + "\n".join(f"- The vendor shall support appendix item {n}." for n in range(4000))
    assert len(big) > 150_000  # longer than the plain attachment limit: kept whole
    with SessionLocal() as db:
        chat = Chat(user_id=user.id, title="BRD to RFP")
        db.add(chat)
        db.flush()
        first = Message(chat_id=chat.id, role="user", content="Create an RFP from this BRD")
        db.add(first)
        db.flush()
        second = Message(chat_id=chat.id, role="user", content="Here are my answers, and the BRD again")
        db.add(second)
        db.flush()
        db.add_all([UploadedAttachment(message_id=first.id, name="brd.docx", file_type="docx", extracted_text=big),
                    UploadedAttachment(message_id=second.id, name="brd.docx", file_type="docx", extracted_text=big),
                    UploadedAttachment(message_id=second.id, name="security.pdf", file_type="pdf",
                                       extracted_text="## Security\n\n- Access must use single sign-on.")])
        row = DocumentDiscoverySession(user_id=user.id, chat_id=chat.id, document_type="rfp",
                                       initial_request="Create an RFP from this BRD", status="requirements_review",
                                       requirements_json=json.dumps({"values": critical, "metadata": {}}),
                                       questions_json="[]", answers_json="{}", generation_json="{}", version=1)
        db.add(row)
        db.commit()
        session_id, chat_id = row.id, chat.id
    with SessionLocal() as db:
        documents = discovery_api._chat_documents(db, chat_id)
        assert [document["name"] for document in documents] == ["brd.docx", "security.pdf"]  # repeated upload once
        assert documents[0]["text"] == big
        discovery_api.approve_requirements(session_id, 1, SimpleNamespace(id=user.id), db)
    with SessionLocal() as db:
        saved = db.get(DocumentDiscoverySession, session_id)
        snapshot = json.loads(saved.approved_snapshot_json)
        assert saved.approved_snapshot_sha256 == generation.snapshot_digest(saved.approved_snapshot_json)
    register = snapshot["source_documents"]
    assert [document["name"] for document in register["documents"]] == ["brd.docx", "security.pdf"]
    texts = {item["text"] for item in register["items"]}
    assert {"The vendor shall support appendix item 3999.", "Access must use single sign-on.",
            "Prepaid balances must update within 5 minutes."} <= texts
    assert all(document["coverage"]["found"] == document["coverage"]["distinct_words"] for document in register["documents"])


def test_a_requirement_that_states_an_objective_word_for_word_is_traced_to_it():
    from backend.app.services import rfp_source

    register = rfp_source.build_register([{"name": "brief.docx", "file_type": "docx", "text":
        "# Brief\n\n## Business Objectives\n\n- Reduce revenue leakage\n- Improve billing accuracy\n"}])
    objectives = [item["id"] for item in rfp_source.statements(register) if item["category"] == "objective"]
    traceability = [
        {"requirement_id": "REQ-BUSINESS-OBJECTIVES", "approved_requirement": "Reduce revenue leakage, Improve billing accuracy"},
        {"requirement_id": "REQ-AVAILABILITY-TARGET", "approved_requirement": "99.9% availability"},
        {"requirement_id": "REQ-BILLING-MODELS", "approved_requirement": "Billing accuracy reporting"}]
    generation._link_traceability(traceability, {"requirements": {}, "source_documents": register}, {})
    assert len(objectives) == 2
    assert traceability[0]["links"]["objectives"] == [[item, "stated"] for item in objectives]
    # Unrelated requirements, and a partial overlap of words, stay unmapped for review.
    assert traceability[1]["links"]["objectives"] == [] and traceability[2]["links"]["objectives"] == []
