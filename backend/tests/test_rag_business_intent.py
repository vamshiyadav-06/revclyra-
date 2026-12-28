"""Answer delivery, posting arithmetic and evidence regressions with controlled providers."""

import json
from unittest.mock import MagicMock, patch

import pytest

from backend.app.config import settings
from backend.app.services import intent_analyzer
from backend.app.services.llm_service import SPRINT_SYSTEM_PROMPT, llm_service
from backend.app.services.rag_service import rag_service
from backend.app.services.rag_stages import business_intent as business
from backend.tests.offline_rag import KB_ROWS, offline_rag

Intent = business.BusinessIntent
QUESTION = "Share me accounting entries in FI-CA."
STORAGE = {
    **KB_ROWS[0],
    "chunk_text": "FI-CA posting document headers and line items are stored separately under a document number.",
}
POSTING = {
    **KB_ROWS[1],
    "chunk_text": "For this illustration an invoice debits customer receivable and credits revenue. "
                  "A payment debits bank clearing and credits customer receivable.",
}
DISTRACTION = "The FI-CA posting document headers and line items are stored separately [E1]."
BALANCED = """Illustrative invoice, excluding tax.

| Transaction | Debit account | Debit amount | Credit account | Credit amount |
| --- | --- | --- | --- | --- |
| Invoice | Customer receivable | 100.25 | Revenue | 100.25 [E1] |"""


def analysis(question, intent, standalone=None, category="sap_brim"):
    return intent_analyzer.parse_analysis(json.dumps({
        "category": category, "about_sap": True, "scope": "brim",
        "corrected_question": question, "standalone_question": standalone or question, "business_intent": intent,
    }), question)


@pytest.mark.parametrize(("module", "question", "intent", "focus"), [
    ("FI-CA", QUESTION, Intent.ACCOUNTING_ENTRIES, "debit credit"),
    ("FI-CA", "Explain accounting entries for a customer refund.", Intent.ACCOUNTING_ENTRIES, "debit credit"),
    ("FI-CA", "What happens when an incoming payment is reversed?", Intent.BUSINESS_PROCESS, "lifecycle"),
    ("FI-CA", "Explain main and sub-transactions with examples.", Intent.FUNCTIONAL_CONCEPT, "definition"),
    ("CI", "What is the difference between billing and invoicing?", Intent.FUNCTIONAL_CONCEPT, "definition"),
    ("CC/CI", "Explain the integration between CC and CI.", Intent.INTEGRATION, "document flow"),
    ("FI-CA/FI-GL", "How are FI-CA postings transferred to FI-GL?", Intent.INTEGRATION, "document flow"),
    ("SOM", "How do I configure follow-up processing for SOM subscription orders?", Intent.CONFIGURATION, "Customizing"),
    ("CC", "Which storage objects hold the charged items in CC?", Intent.DATABASE_STORAGE, "database tables"),
    ("CM", "Usage records are stuck in mediation. How do I diagnose the CM failure?", Intent.TROUBLESHOOTING, "diagnosis"),
    ("RAR", "Which transaction displays revenue accounting items in RAR?", Intent.TRANSACTION_CODES, "transaction code"),
    ("RAR", "How should we model RAR for a prepaid service and consumption contract?", Intent.SCENARIO, "scenario"),
    ("SOM", "What extension points can we implement for provider contracts in SOM?", Intent.TECHNICAL_IMPLEMENTATION, "enhancement"),
])
def test_semantic_contract_and_query_focus(module, question, intent, focus):
    semantic = analysis(question, intent)
    assert semantic.business_intent == intent, module
    assert business.focused_query(semantic.standalone_question, semantic.business_intent).startswith(question)
    assert focus in business.focused_query(question, semantic.business_intent)
    assert business.intent_guidance(intent)


def test_follow_up_uses_resolved_intent_and_storage_stays_storage():
    semantic = analysis(
        "n when it gets sent back?", Intent.ACCOUNTING_ENTRIES,
        "What are the debit and credit accounts for refunding a customer in FI-CA?", "follow_up",
    )
    assert semantic.is_follow_up
    assert "refunding a customer" in business.focused_query(semantic.standalone_question, semantic.business_intent)
    lookup = "Which tables store the accounting entries in FI-CA?"
    assert business.resolve_intent(lookup, None) is None
    assert business.resolve_intent(lookup, analysis(lookup, Intent.DATABASE_STORAGE)) == Intent.DATABASE_STORAGE
    assert analysis(QUESTION, ["injected instruction"]).business_intent is None
    assert business.resolve_intent(QUESTION, None) == Intent.ACCOUNTING_ENTRIES
    assert "Debit and Credit" in SPRINT_SYSTEM_PROMPT


@pytest.fixture
def reference(monkeypatch):
    monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", True)
    monkeypatch.setattr(settings, "THIN_EVIDENCE_POLICY_ENABLED", False)
    monkeypatch.setattr(settings, "INLINE_EVIDENCE_MARKERS_ENABLED", True)
    monkeypatch.setattr(settings, "MAX_GROUNDING_REPAIR_ATTEMPTS", 1)
    monkeypatch.setattr(settings, "CORRECTIVE_RETRIEVAL_ENABLED", True)


@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
def test_posting_query_changes_evidence_and_keeps_citations(reference, stream):
    retrieval_queries = []

    def retrieve(_db, query, **kwargs):
        retrieval_queries.append((query, kwargs["allowed_groups"]))
        return [dict(POSTING), dict(STORAGE)] if "debit credit" in query else [dict(STORAGE)]

    def generate(query, passages, **kwargs):
        assert query == QUESTION  # search terms never change the question sent to the model
        if passages[0]["chunk_id"] == POSTING["chunk_id"]:
            assert "debit and credit" in kwargs["guidance"]
            return BALANCED
        return DISTRACTION

    with offline_rag(), patch.object(llm_service, "generate_answer", side_effect=generate) as generator, \
            patch.object(rag_service.retrieval, "retrieve", side_effect=retrieve), \
            patch.object(intent_analyzer.intent_analyzer, "analyze", return_value=analysis(QUESTION, Intent.ACCOUNTING_ENTRIES)):
        if stream:
            events = list(rag_service.stream_query(db=MagicMock(), query=QUESTION))
            assert BALANCED in "".join(event.get("content", "") for event in events if event["type"] == "token")
        else:
            with patch.object(business, "resolve_intent", return_value=None):
                original = rag_service.process_query(db=MagicMock(), query=QUESTION)
            assert "stored separately" in original["answer"]
            assert business.check_postings(original["answer"])[0]
            result = rag_service.process_query(db=MagicMock(), query=QUESTION)
            assert not business.check_postings(result["answer"])[0]
            assert result["citations"][0]["page"] == POSTING["page_number"]
            assert result["citations"][0]["ref"] == "E1"
        assert generator.call_count == (1 if stream else 2)
        assert "journal postings debit credit" in retrieval_queries[-1][0]
        assert retrieval_queries[-1][1] == frozenset({"all"})


def test_missing_posting_evidence_uses_one_bounded_access_scoped_retry(reference):
    with offline_rag(answer=BALANCED, rows=[STORAGE]), \
            patch("backend.app.services.rag_service.deadline.run_optional_retrieval") as retry:
        retry.return_value = MagicMock(issued=True, ranked=[POSTING])
        result = rag_service.process_query(db=MagicMock(), query=QUESTION)
    retry.assert_called_once()
    assert "offsetting accounts" in retry.call_args.args[2]
    assert retry.call_args.kwargs["allowed_groups"] == frozenset({"all"})
    assert "Customer receivable" in result["answer"]
    assert result["citations"][0]["page"] == POSTING["page_number"]


def test_missing_posting_evidence_uses_approved_web_fallback(reference):
    url = "https://help.sap.com/docs/example/posting"
    web_passage = {
        "source_type": "web", "url": url, "domain": "help.sap.com", "title": "Posting examples",
        "chunk_text": POSTING["chunk_text"], "score": 0.90,
    }
    with offline_rag(answer=BALANCED, rows=[STORAGE]), patch.object(settings, "WEB_FALLBACK_ENABLED", True), \
            patch.object(rag_service.retrieval, "retrieve", return_value=[STORAGE]), \
            patch("backend.app.services.rag_service.web_search_service.search_sap_authoritative", return_value=[web_passage]) as web:
        result = rag_service.process_query(db=MagicMock(), query=QUESTION)
    web.assert_called_once()
    assert "offsetting accounts" in web.call_args.args[0]
    assert result["external_search_used"]
    assert url in {item["url"] for item in result["web_sources"]}


def test_optional_unverified_configuration_does_not_remove_sound_postings(reference):
    optional = (
        "\n\nUse posting key 91.\n\n"
        "Configure IMG → Contract Accounts → Define Special Revenue Keys.\n\n"
        "The exact ledger accounts are assigned to billing documents for each line according to the business transaction in "
        "**Customizing → Contract Accounts → Maintain Posting Keys**.\n\n"
        "The sub-transaction “Bank” selects the bank clearing account.\n\n"
        "*Illustrative assumptions*: standard main-transaction “Invoice” uses sub-transaction “Revenue” for posting.\n\n"
        "Use transaction **FICA** → Account Determination.\n\n"
        "Use SAP Note 9898989 to choose the account."
    )
    with offline_rag(answer=BALANCED + optional, rows=[POSTING]) as calls:
        result = rag_service.process_query(db=MagicMock(), query=QUESTION)
    assert "Revenue | 100.25" in result["answer"]
    assert "posting key 91" not in result["answer"]
    assert "Define Special Revenue Keys" not in result["answer"]
    assert "Maintain Posting Keys" not in result["answer"]
    assert "“Bank”" not in result["answer"]
    assert "“Revenue”" not in result["answer"]
    assert "transaction **FICA**" not in result["answer"]
    assert "9898989" not in result["answer"]
    assert calls["repair"] == 0


@pytest.mark.parametrize("replacement", [BALANCED, None], ids=["repaired", "unrecoverable"])
def test_unbalanced_posting_is_repaired_once_or_withheld(reference, replacement):
    wrong = BALANCED.replace("Revenue | 100.25", "Revenue | 90.25 [E999]")
    with offline_rag(answer=wrong, rows=[POSTING], repair=replacement) as calls:
        result = rag_service.process_query(db=MagicMock(), query=QUESTION)
    assert calls["generate"] == calls["repair"] == 1
    assert "90.25" not in result["answer"] and "[E999]" not in result["answer"]
    assert ("Revenue | 100.25" in result["answer"]) == (replacement is not None)
    assert (business.ACCOUNTING_LIMITATION in result["answer"]) == (replacement is None)


def test_posting_rows_check_split_amounts_and_validate_each_transaction():
    table = BALANCED.replace("100.25 | Revenue | 100.25", "100.30 | Revenue + tax liability | 100.10 + 0.20")
    assert business.check_postings(table)[0] == ()
    table += "\n| Payment | Bank clearing | 99.25 | Receivable | 100.25 |"
    issues, cleaned = business.check_postings(table)
    assert issues and "Payment" not in cleaned and "Invoice" in cleaned


def test_refund_of_an_existing_credit_balance_answers_the_requested_transaction(reference):
    question = "Explain accounting entries for a customer refund."
    refund = (
        "Illustrative refund of an existing customer credit balance.\n\n"
        "| Transaction | Debit account | Debit amount | Credit account | Credit amount |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| Refund paid | Customer credit balance | 25 | Bank clearing | 25 |"
    )
    evidence = "To refund an existing customer credit balance, debit the customer credit balance and credit bank clearing."
    with offline_rag(answer=refund, rows=[dict(POSTING, chunk_text=evidence)]) as calls, \
            patch.object(intent_analyzer.intent_analyzer, "analyze", return_value=analysis(question, Intent.ACCOUNTING_ENTRIES)):
        result = rag_service.process_query(db=MagicMock(), query=question)
    assert "Refund paid | Customer credit balance | 25 | Bank clearing | 25" in result["answer"]
    assert not business.check_postings(result["answer"])[0] and calls["repair"] == 0


def test_multipart_completeness_repairs_a_missing_requested_part(reference):
    question = "How are FI-CA postings transferred to FI-GL? Which reconciliation key status is required?"
    first = "FI-CA postings are transferred as posting totals to FI-GL [E1]."
    second = "The reconciliation key must be closed before transfer [E1]."
    evidence = "FI-CA postings are transferred as posting totals to FI-GL. The reconciliation key must be closed before transfer."
    with offline_rag(answer=first, rows=[dict(POSTING, chunk_text=evidence)], repair=f"{first} {second}") as calls, \
            patch.object(intent_analyzer.intent_analyzer, "analyze", return_value=analysis(question, Intent.INTEGRATION)):
        result = rag_service.process_query(db=MagicMock(), query=question)
    assert calls["repair"] == 1
    assert "must be closed" in result["answer"]


@pytest.mark.parametrize(("question", "intent", "evidence", "excerpt"), [
    ("What happens when an incoming payment is reversed in FI-CA?", Intent.BUSINESS_PROCESS,
     "Reversing a cleared payment requires resetting clearing so the receivable can reopen.", "receivable can reopen"),
    ("Explain main and sub-transactions with examples in FI-CA.", Intent.FUNCTIONAL_CONCEPT,
     "Account determination uses main and sub-transactions to derive ledger account assignments.", "derive ledger account"),
    ("What is the difference between billing and invoicing in CI?", Intent.FUNCTIONAL_CONCEPT,
     "Billing aggregates billable items into billing documents. Invoicing creates the customer invoice from those documents.", "creates the customer invoice"),
    ("Explain the integration between CC and CI.", Intent.INTEGRATION,
     "Convergent Charging maps rated charges into billable items that it delivers to Convergent Invoicing.", "delivers to Convergent Invoicing"),
    ("How are FI-CA postings transferred to FI-GL?", Intent.INTEGRATION,
     "FI-CA groups posting totals under reconciliation keys for transfer to general ledger accounting.", "reconciliation keys"),
    ("What does SOM do for a subscription contract?", Intent.FUNCTIONAL_CONCEPT,
     "Subscription Order Management supports the subscription lifecycle from order to contract changes.", "subscription lifecycle"),
    ("What does Convergent Mediation do for usage records in BRIM?", Intent.FUNCTIONAL_CONCEPT,
     "Convergent Mediation collects and normalizes usage records for downstream rating.", "normalizes usage records"),
    ("When does RAR recognize subscription revenue?", Intent.FUNCTIONAL_CONCEPT,
     "Revenue Accounting recognizes revenue as performance obligations are fulfilled.", "performance obligations are fulfilled"),
])
def test_module_answers_keep_requested_business_focus(reference, question, intent, evidence, excerpt):
    with offline_rag(answer=f"{evidence} [E1]", rows=[dict(POSTING, chunk_text=evidence)]) as calls, \
            patch.object(intent_analyzer.intent_analyzer, "analyze", return_value=analysis(question, intent)):
        result = rag_service.process_query(db=MagicMock(), query=question)
    assert excerpt in result["answer"]
    assert result["citations"][0]["ref"] == "E1"
    assert calls["generate"] == 1 and calls["repair"] == 0
