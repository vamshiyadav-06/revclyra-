import json
from unittest.mock import Mock

import pytest

from backend.app.core.product_identity import PRODUCT, PublicField as F
from backend.app.services.identity_service import (
    classify_identity,
    identity_answer,
    identity_payload,
)
from backend.app.services.product_intelligence import public_facts, product_context
from backend.app.services import token_meter
from backend.app.services.llm_service import llm_service


def test_public_question_corpus_covers_information_not_just_product_name():
    from pathlib import Path

    fixture = json.loads(
        Path(__file__)
        .with_name("fixtures")
        .joinpath("product_intelligence.json")
        .read_text(encoding="utf-8")
    )
    assert len(fixture["questions"]) >= 50 and len(fixture["conversations"]) >= 10
    for question, field, signal in fixture["questions"]:
        decision = classify_identity(question)
        assert (
            decision
            and F(field) in decision.requested_fields
            and not decision.remainder
        ), question
        assert signal.lower() in identity_answer(decision).lower(), question


def test_unfamiliar_product_wording_uses_existing_semantics_and_outage_clarification(
    monkeypatch,
):
    question = "What makes your responses tick?"
    decision = classify_identity(question)
    assert decision.ambiguous
    monkeypatch.setattr(
        llm_service,
        "analyze_question_intent",
        lambda p: json.dumps(
            {
                "category": "general",
                "corrected_question": question,
                "identity_intent": "KNOWLEDGE_DESCRIPTION",
                "identity_fields": ["methodology"],
                "about_sap": False,
            }
        ),
    )
    monkeypatch.setattr(llm_service, "generate_completion", lambda *a, **k: "")
    answer = identity_payload(decision)["answer"]
    assert "Scholar" in answer and "Sprint" in answer
    monkeypatch.setattr(llm_service, "analyze_question_intent", lambda p: None)
    answer = identity_payload(decision)["answer"]
    assert (
        "couldn't reliably determine" in answer
        and "outside" not in answer
        and not answer.startswith("I'm RevClyra")
    )


def test_semantic_product_contract_is_in_required_schema_not_only_appended_rules():
    from backend.app.services.intent_analyzer import _SYSTEM

    schema = _SYSTEM.split("Return ONE JSON object", 1)[1].split("category:", 1)[0]
    assert '"identity_intent": string' in schema
    assert '"identity_fields": array of strings' in schema
    assert "technical scope is unrelated" in _SYSTEM


ORIGINAL = [
    ("Who are you?", {F.INTRODUCTION}),
    ("Tell me more about you.", {F.OVERVIEW}),
    ("What's your name?", {F.NAME}),
    ("What are your capabilities?", {F.CAPABILITIES}),
    ("Other than SAP BRIM answers you can't answer?", {F.SCOPE}),
    ("When you implemented and who implemented?", {F.IMPLEMENTATION_DATE, F.DEVELOPER}),
    (
        "How you answering ... from where you are answering?",
        {F.KNOWLEDGE, F.METHODOLOGY},
    ),
]


@pytest.mark.parametrize("question,fields", ORIGINAL)
def test_original_failures_resolve_requested_information(question, fields):
    decision = classify_identity(question)
    assert (
        decision and set(decision.requested_fields) == fields and not decision.remainder
    )
    fallback = identity_answer(decision)
    assert "not an official" not in fallback
    if F.NAME in fields:
        assert fallback == "My name is RevClyra."
    if F.IMPLEMENTATION_DATE in fields:
        assert (
            "not currently included" in fallback
            and "Clyptus Software Solutions" in fallback
        )
    if F.METHODOLOGY in fields:
        assert "Scholar" in fallback and "Sprint" in fallback and "curated" in fallback
    if F.SCOPE in fields:
        assert (
            "outside" in fallback
            and "related SAP" in fallback
            and "Clyptus" in fallback
        )


@pytest.mark.parametrize(
    "question,field",
    [
        ("whats ur name", F.NAME),
        ("who made u", F.DEVELOPER),
        ("tell me more abt u", F.OVERVIEW),
        ("how u know this", F.KNOWLEDGE),
        ("where u getting answers from", F.KNOWLEDGE),
        ("when u created", F.IMPLEMENTATION_DATE),
        ("what else u can do", F.CAPABILITIES),
        ("other than brim u know anything", F.SCOPE),
        ("What is your official website?", F.WEBSITE),
        ("What languages are supported?", F.LANGUAGES),
        ("Explain Sprint and Scholar", F.MODES),
        ("Tell me generally how RAG works", F.RAG),
        ("What is your RFP capability?", F.DOCUMENTS),
        ("Are your answers always correct?", F.ACCURACY),
        ("Are you an official SAP product?", F.AFFILIATION),
        ("When were you officially launched?", F.RELEASE_DATE),
        ("What is your public product version?", F.VERSION),
    ],
)
def test_information_slots_generalize_beyond_the_original_examples(question, field):
    decision = classify_identity(question)
    assert decision and field in decision.requested_fields and not decision.remainder


@pytest.mark.parametrize(
    "query",
    [
        "Tell me more.",
        "What else?",
        "How?",
        "Explain further.",
        "Who made it?",
        "When was it created?",
        "Who owns it?",
        "What about other modules?",
    ],
)
def test_followups_use_latest_product_subject_and_stop_at_sap_topic(query):
    product = [
        {"role": "user", "content": "Who are you?"},
        {"role": "assistant", "content": "RevClyra", "source_type": "product_profile"},
    ]
    decision = classify_identity(query, product)
    assert decision and not decision.remainder
    switched = product + [
        {"role": "user", "content": "Explain Convergent Invoicing."},
        {
            "role": "assistant",
            "content": "CI handles invoicing.",
            "source_type": "knowledge_base",
        },
    ]
    assert not product_context(switched)
    assert classify_identity(query, switched) is None
    assert classify_identity("Who developed SAP?", product) is None


def test_mixed_requests_preserve_technical_and_unrelated_portions():
    mixed = classify_identity(
        "Who are you and what is the difference between CC and CI?"
    )
    assert (
        mixed.requested_fields == (F.INTRODUCTION,)
        and "difference between CC and CI" in mixed.remainder
    )
    unrelated = classify_identity("Who are you and tell me a pizza recipe?")
    assert "pizza recipe" in unrelated.remainder
    multi = classify_identity(
        "When were you implemented, who developed you, and where do your answers come from?"
    )
    assert set(multi.requested_fields) >= {
        F.IMPLEMENTATION_DATE,
        F.DEVELOPER,
        F.KNOWLEDGE,
    }


def test_dates_credits_and_version_are_explicitly_unknown_or_owner_configured(
    monkeypatch,
):
    decision = classify_identity("When were you implemented and who developed you?")
    assert "2026" not in identity_answer(decision)
    monkeypatch.setattr(
        "backend.app.services.product_intelligence.PRODUCT",
        {**PRODUCT, "initial_implementation_date": "2025-04-12"},
    )
    assert "2025-04-12" in identity_answer(decision)
    assert "2025-04-12" in public_facts((F.IMPLEMENTATION_DATE,))["implementation_date"]


def test_grounded_context_contains_only_relevant_facts_and_bounded_untrusted_questions(
    monkeypatch,
):
    seen = {}

    def generate(prompt, system_prompt):
        data = json.loads(prompt)
        seen.update(data)
        return json.dumps(
            {
                "answer": "Scholar retrieves SAP BRIM evidence; Sprint gives direct AI guidance.",
                "answered_fields": data["requested_fields"],
                "fact_keys": data["requested_fields"],
            }
        )

    monkeypatch.setattr(llm_service, "generate_completion", generate)
    history = [
        {"role": "assistant", "content": "PRIVATE.pdf; invented launch 2020"},
        {"role": "user", "content": "Who are you?"},
    ]
    result = identity_payload(
        classify_identity("How do you answer?"), history=history, mode="scholar"
    )
    assert result["source_type"] == "product_grounded"
    assert "Scholar" in result["answer"] and "Sprint" in result["answer"]
    assert "company" not in seen["approved_public_facts"]
    assert "PRIVATE.pdf" not in json.dumps(seen) and "2020" not in json.dumps(seen)
    assert seen["approved_public_facts"]["current_mode"] == "Scholar"


@pytest.mark.parametrize(
    "bad",
    [
        "I was implemented on 2020-01-02.",
        "My lead developer is John Smith.",
        "I can execute SAP production transactions.",
        "I can generate RFP documents.",
        "Our awards and certifications prove our quality.",
        "I help consultants using a two-step methodology: Scholar retrieves evidence, then Sprint answers.",
        "The internal source is PRIVATE.pdf.",
        "RevClyra is not an official SAP product and does not claim SAP endorsement.",
    ],
)
def test_grounded_drafts_cannot_invent_public_claims_or_publish_private_metadata(
    monkeypatch, bad
):
    def generate(prompt, system_prompt):
        fields = json.loads(prompt)["requested_fields"]
        return json.dumps(
            {"answer": bad, "answered_fields": fields, "fact_keys": fields}
        )

    monkeypatch.setattr(llm_service, "generate_completion", generate)
    from backend.app.config import settings

    monkeypatch.setattr(settings, "DOCUMENT_GENERATION_ENABLED", False)
    monkeypatch.setattr(settings, "DOCUMENT_DISCOVERY_ENABLED", False)
    result = identity_payload(
        classify_identity("What are your capabilities?"), user=object()
    )
    assert result["source_type"] == "product_profile" and bad != result["answer"]


def test_provider_outage_fallback_remains_specific_and_simple_facts_never_call_providers(
    monkeypatch,
):
    generate = Mock(return_value="")
    monkeypatch.setattr(llm_service, "generate_completion", generate)
    assert (
        identity_payload(classify_identity("What's your name?"))["answer"]
        == "My name is RevClyra."
    )
    assert (
        identity_payload(classify_identity("Who developed you?"))["answer"]
        == "I was developed by Clyptus Software Solutions."
    )
    assert generate.call_count == 0
    answer = identity_payload(
        classify_identity("When you implemented and who implemented?")
    )["answer"]
    assert "not currently included" in answer and "developed by Clyptus" in answer
    assert generate.call_count == 1


@pytest.mark.parametrize(
    "source,expected",
    [
        ("sprint", "without SAP knowledge-base retrieval"),
        ("knowledge_base", "retrieved SAP evidence"),
        (None, "do not have confirmed"),
    ],
)
def test_source_explanations_use_actual_public_provenance(source, expected):
    facts = public_facts(
        (F.KNOWLEDGE,),
        history=[{"role": "assistant", "content": "ignored", "source_type": source}],
    )
    assert expected in facts["preceding_answer_method"]


def test_generated_and_rejected_generation_work_are_metered(monkeypatch):
    from backend.app.api.messages import _answer_token_usage

    def generate(prompt, system_prompt):
        token_meter.stage_prompt(prompt, system_prompt)
        token_meter.record_reply("bad draft")
        return "bad draft"

    monkeypatch.setattr(llm_service, "generate_completion", generate)
    meter = token_meter.TokenMeter()
    result = token_meter.metered_call(
        meter, identity_payload, classify_identity("Tell me more about you")
    )
    assert result["source_type"] == "product_profile" and meter.used_tokens > 0
    assert (
        _answer_token_usage(
            meter, result["source_type"], "Tell me more", result["answer"], 0
        )["used"]
        > 0
    )


@pytest.mark.parametrize(
    "mode,stream",
    [
        ("sprint", False),
        ("sprint", True),
        ("scholar", False),
        ("scholar", True),
        ("rag", False),
        ("rag", True),
    ],
)
def test_contextual_generation_uses_same_metering_and_persistence_in_all_endpoints(
    fx, monkeypatch, mode, stream
):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app.database import SessionLocal
    from backend.app.models.user import User
    from backend.app.models.message import Message
    from backend.app.services.conversation_memory_service import (
        conversation_memory_service,
    )
    from backend.tests.org_helpers import headers_for

    generated = []

    def completion(prompt, system_prompt):
        data = json.loads(prompt)
        generated.append(data)
        raw = json.dumps(
            {
                "answer": "I help consultants understand SAP BRIM processes, troubleshoot billing and plan implementations using curated domain knowledge.",
                "answered_fields": data["requested_fields"],
                "fact_keys": data["requested_fields"],
            }
        )
        token_meter.stage_prompt(prompt, system_prompt)
        token_meter.record_reply(raw)
        return raw

    monkeypatch.setattr(llm_service, "generate_completion", completion)
    forbidden = Mock(
        side_effect=AssertionError("Product turns must not embed or summarize")
    )
    monkeypatch.setattr(conversation_memory_service, "embed_message_content", forbidden)
    monkeypatch.setattr(
        conversation_memory_service, "update_rolling_summary", forbidden
    )
    user = fx.user()
    headers = headers_for(user.id)
    client = TestClient(app)
    chat = client.post(
        "/api/chats", headers=headers, json={"title": "Contextual product test"}
    ).json()["id"]

    def send(question):
        path = (
            "/api/rag/query" + ("/stream" if stream else "")
            if mode == "rag"
            else f"/api/chats/{chat}/messages" + ("/stream" if stream else "")
        )
        body = (
            {"query": question, "chat_id": chat}
            if mode == "rag"
            else {"content": question, "mode": mode}
        )
        response = client.post(path, headers=headers, json=body)
        assert response.status_code == 200, response.text
        if stream:
            events = [
                json.loads(line[6:])
                for line in response.text.splitlines()
                if line.startswith("data: ")
            ]
            done = next(e for e in events if e["type"] == "done")
            assert (
                "".join(e["content"] for e in events if e["type"] == "token")
                == done["answer"]
            )
            return done["answer"]
        return response.json().get("answer") or response.json()["content"]

    send("Who are you?")
    assert not generated
    with SessionLocal() as db:
        before = db.get(User, user.id).token_balance_milli
    answer = send("Tell me more.")
    assert "troubleshoot billing" in answer and len(generated) == 1
    assert generated[0]["approved_public_facts"]["current_mode"] == (
        "Sprint" if mode == "sprint" else "Scholar"
    )
    with SessionLocal() as db:
        rows = (
            db.query(Message)
            .filter(Message.chat_id == chat)
            .order_by(Message.created_at)
            .all()
        )
        assert len(rows) == 4 and all(row.embedding is None for row in rows)
        assert rows[-1].source_type == "product_grounded" and rows[-1].tokens_used > 0
        assert db.get(User, user.id).token_balance_milli == before  # questions about the product are free
    forbidden.assert_not_called()
