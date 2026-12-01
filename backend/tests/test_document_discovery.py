import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.app.schemas.document_discovery import DiscoveryLLMAnalysis
from backend.app.schemas.document_discovery import DiscoveryAnswerBatch
from backend.app.services import document_discovery as discovery
from backend.app.api import document_discovery as discovery_api
from backend.app.models.document_discovery import DocumentDiscoverySession
from backend.app.models.message import Message


@pytest.mark.parametrize("text", [
    "Create an SAP BRIM RFP",
    "Please prepare a request for proposal for subscription billing",
])
def test_rfp_creation_intent(text):
    assert discovery.is_rfp_request(text)


@pytest.mark.parametrize("text", ["What is an RFP?", "How do I write a request for proposal?"])
def test_general_rfp_questions_do_not_start_discovery(text):
    assert not discovery.is_rfp_request(text)


def test_llm_schema_rejects_unexpected_fields_and_unknown_input_types():
    with pytest.raises(ValidationError):
        DiscoveryLLMAnalysis.model_validate({"requirements": [], "questions": [], "extra": "bad"})
    with pytest.raises(ValidationError):
        DiscoveryLLMAnalysis.model_validate({"questions": [{"id": "q1", "requirement_key": "deployment",
            "category": "Hosting", "title": "Hosting choice", "text": "Which hosting approach is preferred?",
            "input_type": "dropdown", "required": True, "allow_custom": True}]})


def test_only_source_quoted_facts_become_confirmed_requirements():
    analysis = DiscoveryLLMAnalysis.model_validate({"requirements": [{"key": "organization_industry",
        "value": "telecommunications", "source": "initial_request", "evidence": "telecommunications",
        "confidence": 0.99}], "assumptions": ["Could have high transaction peaks"], "questions": []})
    requirements, result = discovery.validate_analysis(analysis, source_texts={"initial_request": "Create a telecommunications RFP"},
        current_requirements={}, asked=[], answer_keys=[])
    assert requirements["organization_industry"]["confirmation"] == "explicit"
    assert requirements["organization_industry"]["evidence"] == "telecommunications"
    assert result["assumptions"] == ["Could have high transaction peaks"]
    assert "transaction" not in requirements


def test_unverifiable_fact_is_never_promoted_to_confirmed_requirement():
    analysis = DiscoveryLLMAnalysis.model_validate({"requirements": [{"key": "business_objectives", "value": "reduce churn",
        "source": "initial_request", "evidence": "increase revenue", "confidence": 1.0}]})
    requirements, result = discovery.validate_analysis(analysis, source_texts={"initial_request": "Create an RFP to reduce churn"},
        current_requirements={}, asked=[], answer_keys=[])
    assert requirements == {}
    assert "Unverified extraction" in result["assumptions"][0]


def test_evidence_matching_accepts_typographic_normalization_but_not_paraphrases():
    analysis = DiscoveryLLMAnalysis.model_validate({"requirements": [{"key": "organization_industry",
        "value": "subscription services", "source": "initial_request",
        "evidence": "Customers’ subscriptions — across 12 countries", "confidence": 0.95}]})
    requirements, _ = discovery.validate_analysis(analysis,
        source_texts={"initial_request": 'Customers\' subscriptions - across 12 countries'},
        current_requirements={}, asked=[], answer_keys=[])
    assert requirements["organization_industry"]["confirmation"] == "explicit"

    paraphrase = DiscoveryLLMAnalysis.model_validate({"requirements": [{"key": "organization_industry",
        "value": "subscription services", "source": "initial_request",
        "evidence": "Users subscribe in twelve countries", "confidence": 0.95}]})
    requirements, _ = discovery.validate_analysis(paraphrase,
        source_texts={"initial_request": 'Customers\' subscriptions - across 12 countries'},
        current_requirements={}, asked=[], answer_keys=[])
    assert requirements == {}


def test_exact_subscription_rfp_request_retains_each_explicit_requirement():
    request = ("Create a comprehensive RFP for a global digital subscription and streaming services company migrating from a legacy billing platform to SAP BRIM. "
        "The company serves 8 million subscribers across India, the USA and Germany. We require subscription billing, usage-based charging, promotional pricing, "
        "automated invoicing, multi-currency billing and Salesforce CRM integration. The proposed implementation should include SAP SOM, CC, CI, FI-CA and RAR "
        "on SAP S/4HANA Private Cloud. The implementation must be completed within 18 months, with minimal disruption to existing customers. Include functional and "
        "technical requirements, integration architecture, data migration, security, scalability, testing, vendor evaluation, acceptance criteria and a requirement "
        "traceability matrix. Generate the final RFP as a downloadable DOCX document.")
    facts = {item["key"]: item for item in discovery._literal_facts({"initial_request": request})}
    expected = {"organization_industry", "organization_type", "subscriber_count", "operating_countries", "business_objectives",
        "implementation_type", "subscription_billing", "usage_based_charging", "promotional_pricing", "automated_invoicing",
        "multi_currency_billing", "salesforce_integration", "target_environment", "timeline", "customer_disruption",
        "scope_coverage", "integration_architecture", "migration", "security", "nonfunctional", "testing_requirements",
        "vendor_evaluation", "acceptance_criteria", "traceability_matrix", "deliverables", "output_format"}
    assert expected <= facts.keys()
    assert facts["subscriber_count"]["value"] == 8_000_000
    assert facts["operating_countries"]["value"] == "India, the USA and Germany"
    assert facts["target_environment"]["value"] == "SAP S/4HANA Private Cloud"
    assert all(item["evidence"] in request for item in facts.values())
    assert discovery.unresolved_critical({key: {"value": item["value"]} for key, item in facts.items()}) == ["sap_landscape", "migration_scope"]


def test_reanalysis_filters_stored_facts_before_schema_limit_and_keeps_verified_conflicts():
    source = "The customer now requests SAP S/4HANA Public Cloud."
    known = {key: {"value": "previous value"} for key in discovery.REQUIREMENT_CATALOG}
    raw = {"requirements": [{"key": key, "value": "previous value", "source": "initial_request",
        "evidence": "previous value", "confidence": 0.9} for key in discovery.REQUIREMENT_CATALOG]}
    filtered = discovery._filter_known_facts(raw, known, {}, {"initial_request": "previous value"})
    assert filtered["requirements"] == []
    changed = {"requirements": [{"key": "deployment", "value": "SAP S/4HANA Public Cloud",
        "source": "initial_request", "evidence": "SAP S/4HANA Public Cloud", "confidence": 0.95}]}
    filtered = discovery._filter_known_facts(changed, {"deployment": {"value": "SAP S/4HANA Private Cloud"}}, {},
        {"initial_request": source})
    assert filtered["requirements"] == []
    assert filtered["conflicts"][0]["requirement_key"] == "deployment"


def test_contextual_questions_need_distinct_options_and_known_keys():
    analysis = DiscoveryLLMAnalysis.model_validate({"questions": [{"id": "telco.billing", "requirement_key": "billing_models",
        "category": "Charging", "title": "Charging scope", "text": "Which subscriber charging patterns should vendors cover?",
        "input_type": "multi_select", "options": ["Prepaid", "Postpaid", "Prepaid"], "required": True}]})
    _, normalized = discovery.validate_analysis(analysis, source_texts={}, current_requirements={}, asked=[], answer_keys=[])
    assert normalized["questions"][0]["options"] == ["Prepaid", "Postpaid"]


def test_select_options_collapse_duplicate_open_ended_aliases():
    analysis = DiscoveryLLMAnalysis.model_validate({"questions": [{"id": "telco.scope", "requirement_key": "brim_modules",
        "category": "Customer scope", "title": "BRIM capabilities", "text": "Which capabilities should the vendors include for your subscriber business?",
        "input_type": "multi_select", "options": ["Subscription billing", "Other", "Other (specify)", "Not decided", "Undecided"]}]})
    _, result = discovery.validate_analysis(analysis, source_texts={}, current_requirements={}, asked=[], answer_keys=[])
    assert result["questions"][0]["options"] == ["Subscription billing", "Other", "Not decided"]


def test_empty_generic_question_template_is_rejected_for_regeneration():
    analysis = DiscoveryLLMAnalysis.model_validate({"questions": [{"id": "q.sap", "requirement_key": "sap_landscape",
        "category": "Landscape", "title": "SAP landscape", "text": "What should the RFP specify for existing SAP landscape?",
        "input_type": "short_text"}]})
    with pytest.raises(ValueError, match="generic template"):
        discovery.validate_analysis(analysis, source_texts={}, current_requirements={}, asked=[], answer_keys=[])
    unknown = DiscoveryLLMAnalysis.model_validate({"questions": [{"id": "q.unknown", "requirement_key": "private_data",
        "category": "Other", "title": "Private data", "text": "What is the private data field?", "input_type": "short_text"}]})
    with pytest.raises(ValueError, match="Unknown question requirement"):
        discovery.validate_analysis(unknown, source_texts={}, current_requirements={}, asked=[], answer_keys=[])


def test_duplicate_questions_are_removed_unless_resolving_conflict():
    raw = {"questions": [{"id": "q.deployment", "requirement_key": "deployment", "category": "Hosting",
        "title": "Deployment", "text": "Which deployment model should vendors price?", "input_type": "single_select",
        "options": ["Private cloud", "Customer cloud"], "resolves_conflict": False}]}
    analysis = DiscoveryLLMAnalysis.model_validate(raw)
    args = {"source_texts": {}, "current_requirements": {}, "asked": [{"id": "q.deployment", "text": "Which deployment model should vendors price?"}], "answer_keys": []}
    assert discovery.validate_analysis(analysis, **args)[1]["questions"] == []
    raw["questions"][0]["resolves_conflict"] = True
    raw["conflicts"] = [{"requirement_key": "deployment", "description": "Cloud preferences conflict", "values": ["Private", "Hybrid"],
        "source": "conversation_history", "evidence": "We prefer private cloud, but later requested hybrid hosting."}]
    assert discovery.validate_analysis(DiscoveryLLMAnalysis.model_validate(raw), **args)[1]["questions"][0]["resolves_conflict"]


def test_latest_questionnaire_answer_resolves_conflicting_extracted_fact():
    analysis = DiscoveryLLMAnalysis.model_validate({"requirements": [{"key": "deployment", "value": "Private cloud",
        "source": "conversation_history", "evidence": "We initially prefer private cloud.", "confidence": 0.9}],
        "conflicts": [{"requirement_key": "deployment", "description": "Earlier preference differs", "values": ["Private cloud", "Hybrid"],
            "source": "conversation_history", "evidence": "We initially prefer private cloud."}]})
    requirements, result = discovery.validate_analysis(analysis,
        source_texts={"conversation_history": "We initially prefer private cloud."},
        current_requirements={"deployment": {"value": "Hybrid", "source": "questionnaire", "confirmation": "user_confirmed", "confidence": 1}},
        asked=[], answer_keys=["deployment"])
    assert requirements["deployment"]["value"] == "Hybrid"
    assert result["conflicts"] == []


def test_questionnaire_answers_are_user_confirmed_and_bounded():
    reqs = discovery.apply_answers({}, {"business_objectives": "Reduce billing disputes", "commercial": "Skip"})
    assert reqs["business_objectives"]["confirmation"] == "user_confirmed"
    assert reqs["commercial"]["value"] == "Deferred (TBD)"
    assert reqs["commercial"]["confirmation"] == "deferred"
    with pytest.raises(ValueError, match="cannot be skipped"):
        discovery.apply_answers({}, {"migration_scope": "Skip"})
    with pytest.raises(ValueError, match="Unknown requirement"):
        discovery.apply_answers({}, {"private_data": "x"})
    with pytest.raises(ValueError, match="too long"):
        discovery.apply_answers({}, {"business_objectives": "x" * 4001})


def test_provider_retries_are_bounded_and_validate_before_return(monkeypatch):
    class StubProvider:
        def __init__(self): self.calls = 0
        def generate_completion(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 1: return "not json"
            return json.dumps({"questions": [{"id": "utilities.objectives", "requirement_key": "business_objectives",
                "category": "Outcomes", "title": "Operational outcomes", "text": "Which utility billing outcomes matter most?",
                "input_type": "multi_select", "options": ["Fewer billing adjustments", "Faster move-in billing", "Improved meter-to-cash"],
                "required": True}]})
    from backend.app.services import llm_service as llm_module
    stub = StubProvider()
    monkeypatch.setattr(llm_module, "llm_service", stub)
    existing = {key: {"value": "already stated"} for key in discovery.REQUIREMENT_CATALOG if key != "business_objectives"}
    requirements, result = discovery.analyze("Create an RFP for a utility provider", history=[], requirements=existing, values={})
    assert stub.calls == 2
    assert "business_objectives" not in requirements
    assert result["questions"][0]["options"][0] == "Fewer billing adjustments"


def test_analysis_failure_does_not_fall_back_to_static_questions(monkeypatch):
    class EmptyProvider:
        def __init__(self): self.calls = 0
        def generate_completion(self, *_args, **_kwargs): self.calls += 1; return ""
    from backend.app.services import llm_service as llm_module
    stub = EmptyProvider()
    monkeypatch.setattr(llm_module, "llm_service", stub)
    with pytest.raises(discovery.DiscoveryAnalysisError):
        discovery.analyze("Create an RFP for subscription billing")
    assert stub.calls == discovery.MAX_ANALYSIS_ATTEMPTS


def test_answer_batch_is_reanalysed_and_saved_as_one_consolidated_chat_message(monkeypatch):
    row = SimpleNamespace(id="session-1", user_id="user-1", chat_id="chat-1", document_type="rfp",
        initial_request="Create an RFP for a telecommunications company", status="awaiting_user_input",
        requirements_json="{}", questions_json=json.dumps([{"id": "q1", "requirement_key": "business_objectives", "text": "What outcome matters?"}]),
        answers_json=json.dumps({"values": {}, "asked_questions": [], "round": 1, "active_question_batch_id": "batch-1", "completed_question_batch_ids": []}), version=1, approved_at=None,
        updated_at=datetime.now(timezone.utc))
    class Query:
        def filter(self, *_args, **_kwargs): return self
        def with_for_update(self): return self
        def first(self): return row
    class FakeDB:
        def __init__(self): self.added = []
        def query(self, model):
            assert model is DocumentDiscoverySession
            return Query()
        def add(self, value): self.added.append(value)
        def flush(self):
            for value in self.added:
                if isinstance(value, Message) and not value.id: value.id = str(uuid4())
        def commit(self): pass
        def refresh(self, _value): pass
        def rollback(self): pass
    db = FakeDB()
    observed = {}
    analysis_calls = []
    monkeypatch.setattr(discovery_api.settings, "DOCUMENT_DISCOVERY_ENABLED", True)
    monkeypatch.setattr(discovery_api, "_context", lambda *_args: ([{"role": "user", "content": "Create an RFP"}], []))
    def fake_analyze(_request, **kwargs):
        analysis_calls.append(1)
        observed.update(kwargs)
        return {"business_objectives": {"value": "Reduce disputes", "source": "questionnaire", "confirmation": "user_confirmed", "confidence": 1}}, {
            "questions": [], "assumptions": [], "ambiguities": [], "conflicts": []}
    monkeypatch.setattr(discovery, "analyze", fake_analyze)
    result = discovery_api.submit_answers("session-1", DiscoveryAnswerBatch(version=1,
        answers={"business_objectives": "Reduce disputes", "deployment": "Hybrid"}),
        current_user=SimpleNamespace(id="user-1"), db=db)
    assert observed["values"] == {"business_objectives": "Reduce disputes", "deployment": "Hybrid"}
    messages = [item for item in db.added if isinstance(item, Message)]
    assert len(messages) == 1
    assert "Business objectives: Reduce disputes" in messages[0].content
    assert "Deployment architecture and hosting model" in messages[0].content
    assert result["answer_message_id"] == messages[0].id
    assert result["active_question_batch_id"] is None
    assert result["completed_question_batch_ids"] == ["batch-1"]
    repeated = discovery_api.submit_answers("session-1", DiscoveryAnswerBatch(version=1,
        answers={"business_objectives": "Reduce disputes", "deployment": "Hybrid"}),
        current_user=SimpleNamespace(id="user-1"), db=db)
    assert len(analysis_calls) == 1
    assert len([item for item in db.added if isinstance(item, Message)]) == 1
    assert repeated["answer_message_id"] == result["answer_message_id"]
