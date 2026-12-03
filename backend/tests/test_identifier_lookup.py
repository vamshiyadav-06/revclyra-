"""Transaction-code lookup regression: "which T-code does X" must be answered from the documented row.

Reported failure: a transaction-code table was uploaded and ingested, yet "Which SAP BRIM transaction code
performs the mass transfer of raw data into billable items?" got a generic web answer claiming no such
transaction exists. Root causes reproduced here against real retrieval/rerank/confidence code:
  1. a new upload started as `self_authored`, which retrieval excludes, so the row was never a candidate;
  2. even when retrieved, a documented row scored below the web-fallback threshold (the blended relevance
     under-rates a few words inside a longer passage), so the web fallback still fired;
  3. an unsupported "there is no standard transaction code" claim passed claim validation.
No test names a code in production behaviour: the codes below are fixture data only.
"""

from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.usefixtures("baseline_dense_profile")

from backend.app.config import settings
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.services.corpus_service import corpus_service
from backend.app.services.embedding_service import embedding_service
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.rag_service import RAGService
from backend.app.services.rag_stages import identifier_lookup as il
from backend.app.services.reranking_service import reranking_service
from backend.app.services.retrieval_service import RetrievalService
from backend.app.services.sap_identifier_validator import SAPIdentifierValidator

# The uploaded document's table, as the PDF extractor produced it (code, dash, description; headings between).
TCODE_TABLE = """Contract Accounts Receivable and Payable
Convergent Invoicing
Consumption Items – TCodes
FKKBIXCIT_MON – Display Consumption Items
FKKBIXCIT02_TRANS – Transfer Raw Data to Consumption Items
FKKBIXCIT02_TRANS_MA – Mass Transfer of Raw Data to Consumption Items
FKKBIXCIT_UPLOAD – Upload
Billable Items – TCodes
FKKBIXBIT_MON – Display Billable Items
FKKBIXBITR_MON – Displays Raw Data
FKKBIXBIT02_TRANS – Transfer Raw Data
FKKBIXBIT02_TRANS_MA – Mass Transfer from Raw Data to Billable Items
FKKBIXBIT_UPLOAD – Upload
Bill Plan – TCodes
FKKBIX_BILLPLAN_MON – Display of Bill Plan"""

PIPE_TABLE = """| Transaction Code | Description |
|---|---|
| FKKBIXBIT02_TRANS_MA | Mass Transfer from Raw Data to Billable Items |
| FKKBIXBIT_MON | Display Billable Items |"""

WRAPPED_ROWS = """FKKBIXBITR_MON | Display raw billable-item data. Use this monitor to check records
waiting for raw transfer.
FKKBIXBIT02_TRANS_MA | Run mass transfer of raw data to billable items. Confirm
the selection and reconcile the transfer result for the batch."""

PROSE = (
    "Mass processing of billable items is usually scheduled as a background job, and raw data from the rating "
    "step is transferred by interfaces. Convergent invoicing can also be triggered through APIs."
)

QUESTIONS = {
    "q1": "Which SAP BRIM transaction code is used to perform the mass transfer of raw data into billable items in Convergent Invoicing?",
    "q2": "What is the T-code for mass transfer from raw data to billable items?",
    "q3": "Which transaction handles the mass processing of raw data into billable items?",
    "q5": "Explain the transaction used to transfer raw data into billable items in SAP CI.",
}
CODE = "FKKBIXBIT02_TRANS_MA"


# ---------------------------------------------------------------- row extraction (ingestion-side representation)

def test_rows_keep_each_code_with_its_own_description():
    entries = {e.identifier: e.description for e in il.extract_entries(TCODE_TABLE)}
    assert entries[CODE] == "Mass Transfer from Raw Data to Billable Items"
    assert entries["FKKBIXCIT02_TRANS_MA"] == "Mass Transfer of Raw Data to Consumption Items"
    assert entries["FKKBIXBIT02_TRANS"] == "Transfer Raw Data"


def test_underscores_and_full_code_survive_extraction():
    ids = [e.identifier for e in il.extract_entries(TCODE_TABLE)]
    assert CODE in ids and "FKKBIXBIT02" not in ids and "TRANS" not in ids


def test_a_section_heading_after_a_short_row_is_not_glued_to_it():
    entries = {e.identifier: e.description for e in il.extract_entries(TCODE_TABLE)}
    assert entries["FKKBIXCIT_UPLOAD"] == "Upload"  # "Billable Items - TCodes" is the next heading


def test_markdown_pipe_table_rows_are_read():
    entries = {e.identifier: e.description for e in il.extract_entries(PIPE_TABLE)}
    assert entries[CODE] == "Mass Transfer from Raw Data to Billable Items"
    assert "TRANSACTION" not in entries  # the header row is not an entry


def test_wrapped_description_lines_stay_with_their_row():
    entries = {e.identifier: e.description for e in il.extract_entries(WRAPPED_ROWS)}
    assert "reconcile the transfer result" in entries[CODE]
    assert "waiting for raw transfer" in entries["FKKBIXBITR_MON"]


def test_a_code_inside_prose_is_not_a_row():
    assert il.extract_entries(f"Run {CODE} to move the data, then check the log.") == []


# ---------------------------------------------------------------- intent

@pytest.mark.parametrize("key", sorted(QUESTIONS))
def test_description_questions_are_recognised_as_code_lookups(key):
    intent = il.parse_lookup_intent(QUESTIONS[key])
    assert intent is not None and intent.wants_code and not intent.identifiers
    assert {"raw", "data", "billabl", "item"} <= set(intent.terms)


def test_a_question_naming_the_code_is_a_lookup_in_any_case():
    for text in ("What does FKKBIXBIT02_TRANS_MA do?", "what does fkkbixbit02_trans_ma do?"):
        intent = il.parse_lookup_intent(text)
        assert intent is not None and intent.identifiers == (CODE,)


def test_general_questions_are_not_lookups():
    assert il.parse_lookup_intent("What is a transaction in SAP?") is None
    assert il.parse_lookup_intent("Explain how billing works in Convergent Invoicing") is None


def test_transaction_code_lookup_uses_a_broader_candidate_pool_before_reranking():
    calls = []

    class FakeRetrieval:
        def retrieve(self, _db, _query, *, top_k, allowed_groups=None):
            calls.append((top_k, allowed_groups))
            return [{
                "chunk_id": "fixture-row", "document_name": "54.pdf", "page_number": 1,
                "section": "Billable Items - TCodes", "chunk_text": TCODE_TABLE, "score": 0.1,
            }]

    service = RAGService()
    service.retrieval = FakeRetrieval()

    ranked, _score, _aspects = service._retrieve_aspect_evidence(
        None, QUESTIONS["q1"], top_k=50, allowed_groups=frozenset({"all"})
    )

    assert calls == [(200, frozenset({"all"}))]
    assert ranked[0]["identifier_entry"]["identifier"] == CODE
    assert ranked[0]["document_name"] == "54.pdf"
    assert ranked[0]["page_number"] == 1


# ---------------------------------------------------------------- matching

@pytest.mark.parametrize("key", sorted(QUESTIONS))
def test_the_billable_items_row_beats_the_consumption_items_row(key):
    intent = il.parse_lookup_intent(QUESTIONS[key])
    best = il.best_entry(intent, TCODE_TABLE)
    assert best is not None and best.identifier == CODE
    distractor = il.match_entry(intent, il.Entry("FKKBIXCIT02_TRANS_MA", "Mass Transfer of Raw Data to Consumption Items"))
    assert best.strength >= distractor.strength
    assert il.score_floor(best) >= il.score_floor(distractor)


def test_naming_the_code_verifies_its_row_whatever_the_case():
    for text in ("What does FKKBIXBIT02_TRANS_MA do?", "what does fkkbixbit02_trans_ma do?"):
        best = il.best_entry(il.parse_lookup_intent(text), TCODE_TABLE)
        assert best.identifier == CODE and best.exact
        assert best.description == "Mass Transfer from Raw Data to Billable Items"


def test_partial_identifier_prefers_the_exact_row_and_still_marks_the_longer_one():
    intent = il.parse_lookup_intent("What is FKKBIXBIT02_TRANS used for?")
    best = il.best_entry(intent, TCODE_TABLE)
    assert best.identifier == "FKKBIXBIT02_TRANS" and best.exact
    longer = il.match_entry(intent, il.Entry(CODE, "Mass Transfer from Raw Data to Billable Items"))
    assert longer.partial and 0 < longer.strength < best.strength


def test_a_question_the_document_does_not_cover_gets_no_verified_row():
    intent = il.parse_lookup_intent("Which T-code archives retired contract accounts?")
    assert il.best_entry(intent, TCODE_TABLE) is None
    # An identifier that is not in the document is not "invalid"; it just has no row.
    assert il.best_entry(il.parse_lookup_intent("What does ZUNKNOWN_CODE_X do?"), TCODE_TABLE) is None


def test_an_unrelated_row_sharing_two_words_is_not_promoted():
    intent = il.parse_lookup_intent(QUESTIONS["q2"])
    assert il.best_entry(intent, "FKKBIXBIT_MON – Display Billable Items") is None


# ---------------------------------------------------------------- retrieval, rerank, confidence, fallback

DIM = settings.EMBEDDING_DIM


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def count(self):
        return len(self.rows)

    def order_by(self, *_):
        return self

    def all(self):
        return list(self.rows)


class _Session:
    """Just enough of a session for RetrievalService._get_cache; documents carry (groups, tier, release)."""

    def __init__(self, chunks, documents):
        self.chunks = chunks
        self.documents = documents

    def query(self, *cols):
        if cols[0] is DocumentChunk:
            return _Rows(self.chunks)
        ids = sorted(self.documents)
        column = cols[1]
        if column is Document.allowed_groups:
            return _Rows([(d, self.documents[d]["groups"]) for d in ids])
        if column is Document.sap_release:
            return _Rows([(d, self.documents[d].get("release")) for d in ids])
        return _Rows([(d, self.documents[d]["tier"]) for d in ids])


def _chunk(i, document_id, name, text, page=1):
    return SimpleNamespace(
        id=f"chunk-{i}", document_id=document_id, document_name=name, page_number=page, section=None,
        chunk_text=text, embedding=[0.0] * DIM, insertion_order=i,
        embedding_model=embedding_service.embedding_model, embedding_version=embedding_service.embedding_version,
    )


def _db(extra_chunks=(), extra_documents=None, tier="unreviewed", groups=("all",)):
    documents = {
        "doc-codes": {"groups": list(groups), "tier": tier},
        "doc-book": {"groups": ["all"], "tier": "sap_partner_or_book"},
    }
    documents.update(extra_documents or {})
    chunks = [
        _chunk(0, "doc-codes", "TCodes.pdf", TCODE_TABLE, page=1),
        _chunk(1, "doc-book", "Press Book.pdf", PROSE, page=218),
        _chunk(2, "doc-book", "Press Book.pdf", "Opening hours of the canteen are posted at the entrance.", page=3),
        *extra_chunks,
    ]
    return _Session(chunks, documents)


@pytest.fixture(autouse=True)
def _lexical_only_embeddings(monkeypatch):
    monkeypatch.setattr(embedding_service, "embed_text", lambda text: [1.0] + [0.0] * (DIM - 1))
    monkeypatch.setattr(settings, "INCLUDE_SELF_AUTHORED_DOCS", False)
    monkeypatch.setattr(settings, "WEB_FALLBACK_ENABLED", True)
    monkeypatch.setattr(settings, "AUTO_MULTI_SOURCE_FALLBACK", True)


def _retrieve(db, query, groups=None, top_k=10):
    service = RetrievalService()
    candidates = service.hybrid_search(db, query, top_k=top_k, allowed_groups=groups)
    ranked, score, _ = reranking_service.rerank_kb(query, candidates, top_n=settings.RERANK_TOP_K)
    confidence = evidence_selection_service.compute_internal_confidence(query, ranked)
    return ranked, score, confidence


@pytest.mark.parametrize("key", sorted(QUESTIONS))
def test_the_documented_row_is_retrieved_ranked_first_and_suppresses_the_web_fallback(key):
    ranked, score, confidence = _retrieve(_db(), QUESTIONS[key])

    assert ranked and ranked[0]["document_name"] == "TCodes.pdf"
    assert CODE in ranked[0]["chunk_text"]
    assert ranked[0]["identifier_entry"]["identifier"] == CODE
    assert score >= settings.DOCUMENT_MATCH_THRESHOLD
    assert confidence["confidence"] >= settings.INTERNAL_EVIDENCE_THRESHOLD
    assert RAGService._should_trigger_web_fallback(score, confidence) is False


def test_naming_the_code_retrieves_it_without_the_description_in_any_case():
    for text in ("What does FKKBIXBIT02_TRANS_MA do?", "what does fkkbixbit02_trans_ma do?"):
        ranked, score, confidence = _retrieve(_db(), text)
        assert ranked[0]["document_name"] == "TCodes.pdf" and ranked[0]["has_tech_id_match"] is True
        assert RAGService._should_trigger_web_fallback(score, confidence) is False


def test_citation_fields_point_at_the_document_and_page_holding_the_row():
    ranked, _, _ = _retrieve(_db(), QUESTIONS["q2"])
    assert (ranked[0]["document_name"], ranked[0]["page_number"]) == ("TCodes.pdf", 1)


def test_the_unreviewed_upload_is_retrievable_but_a_self_authored_one_is_still_excluded():
    # Root cause 1: the upload started as self_authored and was invisible. Unreviewed is visible; self_authored is not.
    visible, _, _ = _retrieve(_db(tier="unreviewed"), QUESTIONS["q1"])
    hidden, _, _ = _retrieve(_db(tier="self_authored"), QUESTIONS["q1"])
    assert any("TCodes.pdf" == r["document_name"] for r in visible)
    assert all("TCodes.pdf" != r["document_name"] for r in hidden)


def test_without_the_row_the_web_fallback_is_still_allowed():
    # Hidden document: the retrieval is weak, and "not retrieved" must still be allowed to fall back, not abstain.
    ranked, score, confidence = _retrieve(_db(tier="self_authored"), QUESTIONS["q1"])
    assert all("identifier_entry" not in r for r in ranked)
    assert RAGService._should_trigger_web_fallback(score, confidence) is True


def test_a_document_outside_the_users_groups_is_never_returned_even_with_the_exact_row():
    db = _db(groups=("finance",))
    user = frozenset({"all"})
    ranked, _, _ = _retrieve(db, QUESTIONS["q2"], groups=user)
    assert all(r["document_name"] != "TCodes.pdf" for r in ranked)
    assert all("identifier_entry" not in r for r in ranked)
    admin, _, _ = _retrieve(db, QUESTIONS["q2"], groups=None)
    assert admin[0]["document_name"] == "TCodes.pdf"
    member, _, _ = _retrieve(db, QUESTIONS["q2"], groups=frozenset({"finance"}))
    assert member[0]["document_name"] == "TCodes.pdf"


def test_a_code_the_fixed_pattern_does_not_know_is_still_matched_exactly():
    extra = [
        _chunk(3, "doc-codes", "Custom.pdf", "ZBRIM_RENEWAL_RPT | Renewal worklist report for subscriptions"),
        _chunk(4, "doc-codes", "Custom.pdf", "FPL9 | Display and process the contract account worklist"),
    ]
    db = _db(extra)
    for text, expected in (("what does zbrim_renewal_rpt do?", "ZBRIM_RENEWAL_RPT"), ("What is FPL9?", "FPL9")):
        ranked, _, _ = _retrieve(db, text)
        assert expected in ranked[0]["chunk_text"] and ranked[0]["has_tech_id_match"] is True


def test_the_start_of_a_long_code_finds_the_codes_that_continue_it():
    extra = [_chunk(3, "doc-codes", "Other.pdf", "FKKINVBILL_MASS_RUN | Run invoicing in parallel for many accounts")]
    ranked, _, _ = _retrieve(_db(extra), "what is FKKINVBILL_MASS used for")
    assert "FKKINVBILL_MASS_RUN" in ranked[0]["chunk_text"] and ranked[0]["has_tech_id_match"] is True
    # A short fragment is never expanded (too ambiguous).
    service = RetrievalService()
    assert service._prefix_tokens(["fkkinvbill_mass_run"], "fkk") == []


def test_the_exact_code_outranks_a_longer_code_that_only_starts_with_it():
    extra = [_chunk(3, "doc-codes", "Other.pdf", "FKKBIXBIT02_TRANS_XL | Extended transfer of raw data to billable items")]
    ranked, _, _ = _retrieve(_db(extra), "what is FKKBIXBIT02_TRANS used for")
    assert "FKKBIXBIT02_TRANS –" in ranked[0]["chunk_text"]


def test_conflicting_rows_from_two_releases_are_both_kept_not_silently_chosen():
    old = "FKKBIXBIT02_TRANS_MA_OLD | Mass Transfer from Raw Data to Billable Items (release 2021)"
    new = "FKKBIXBIT02_TRANS_MA_NEW | Mass Transfer from Raw Data to Billable Items (release 2023)"
    db = _db([_chunk(3, "doc-r21", "Rel2021.pdf", old), _chunk(4, "doc-r23", "Rel2023.pdf", new)],
             {"doc-r21": {"groups": ["all"], "tier": "official_sap"}, "doc-r23": {"groups": ["all"], "tier": "official_sap"}})
    ranked, _, _ = _retrieve(db, QUESTIONS["q2"])
    codes = {r["identifier_entry"]["identifier"] for r in ranked if "identifier_entry" in r}
    assert {"FKKBIXBIT02_TRANS_MA_OLD", "FKKBIXBIT02_TRANS_MA_NEW"} <= codes


def test_the_row_survives_into_the_context_given_to_the_model():
    from backend.app.services.llm_service import llm_service

    ranked, _, _ = _retrieve(_db(), QUESTIONS["q1"])
    for item in ranked:
        item.setdefault("source_type", "knowledge_base")
    context = llm_service._bounded_evidence_context(ranked[:4], query=QUESTIONS["q1"])
    assert "Mass Transfer from Raw Data to Billable Items" in context and CODE in context


def test_identifier_annotation_is_internal_only():
    from backend.app.services.public_payload import public_done_event

    ranked, _, _ = _retrieve(_db(), QUESTIONS["q1"])
    payload = public_done_event({"answer": "x", "citations": [dict(ranked[0])], "source_type": "knowledge_base"})
    assert "identifier_entry" not in str(payload)


# ---------------------------------------------------------------- unsupported negative claims

NEGATIVE = "There is no single standard SAP transaction code in Convergent Invoicing for the mass transfer of raw data."
EVIDENCE = [{"chunk_text": TCODE_TABLE, "document_name": "TCodes.pdf", "source_type": "knowledge_base"}]


def test_a_claim_that_no_transaction_exists_needs_evidence_that_says_so():
    checks = SAPIdentifierValidator().validate_sentence(NEGATIVE, EVIDENCE)
    failing = [c for c in checks if c.claim_type == "absence"]
    assert failing and failing[0].status == "unsupported_absence" and failing[0].critical


def test_the_same_claim_is_accepted_when_the_evidence_states_it():
    evidence = [{"chunk_text": "In this release there is no transaction for archiving rated items.", "source_type": "knowledge_base"}]
    checks = SAPIdentifierValidator().validate_sentence("There is no transaction for archiving rated items.", evidence)
    assert [c.status for c in checks if c.claim_type == "absence"] == ["qualified"]


def test_saying_the_documentation_does_not_list_a_code_is_not_an_unsupported_claim():
    sentence = "There is no transaction code listed in the available documentation for this step."
    assert not [c for c in SAPIdentifierValidator().validate_sentence(sentence, EVIDENCE) if c.claim_type == "absence"]


def test_a_correct_code_statement_is_verified_against_the_row():
    sentence = f"The transaction code {CODE} performs the mass transfer from raw data to billable items."
    checks = SAPIdentifierValidator().validate_sentence(sentence, EVIDENCE)
    assert checks and all(not c.critical for c in checks)


# ---------------------------------------------------------------- tier on upload

def test_an_unmapped_upload_starts_unreviewed_and_a_reviewed_project_file_stays_excluded():
    assert corpus_service.initial_source_tier("transaction-codes-yesterday.pdf") == "unreviewed"
    assert corpus_service.initial_source_tier("SAP_BRIM_Convergent_Invoicing_CIT_BIT_Master_Architecture.pdf") == "self_authored"
    assert corpus_service.initial_source_tier("sap_brim_convergent_invoicing_cit_bit_master_architecture.PDF") == "self_authored"


def test_the_admin_tier_endpoint_accepts_unreviewed():
    from backend.app.api.documents import SourceTierUpdate

    assert SourceTierUpdate(source_tier="unreviewed").source_tier == "unreviewed"


# ---------------------------------------------------------------- scope: naming a documented code is not off-topic

def _declined_by_model(question):
    from backend.app.services.intent_analyzer import IntentAnalysis

    return IntentAnalysis(
        category="general", corrected_question=question, standalone_question=question, about_sap=False, scope="other_sap",
    )


def _route(monkeypatch, question, db, groups):
    from backend.app.services.query_router import QueryRoute
    import sys

    rag_module = sys.modules["backend.app.services.rag_service"]  # the package re-exports the service instance under this name

    service = RAGService()
    service.retrieval = RetrievalService()
    analysis = _declined_by_model(question)
    monkeypatch.setattr(rag_module.intent_analyzer, "analyze", lambda *a, **k: analysis)
    monkeypatch.setattr(settings, "SAP_ONLY_SCOPE", True)
    _, result, decision = service._route_with_intent(question, None, False, db=db, access_groups=groups)
    return decision.route != QueryRoute.OUT_OF_DOMAIN, result


def test_a_question_naming_a_code_documented_in_brim_material_is_not_declined(monkeypatch):
    # The model does not know the code and says "other SAP / unrelated"; the knowledge base lists it next to BRIM terms.
    kept, analysis = _route(monkeypatch, "What does FKKBIXBIT02_TRANS_MA do?", _db(), frozenset({"all"}))
    assert kept and analysis.about_sap and analysis.scope == "brim"


def test_a_code_documented_only_outside_brim_material_is_still_declined(monkeypatch):
    other = [_chunk(3, "doc-book", "Press Book.pdf", "MARA | General material data table of the material master")]
    kept, _ = _route(monkeypatch, "What does MARA do?", _db(other), frozenset({"all"}))
    assert not kept


def test_a_code_that_no_document_lists_is_still_declined(monkeypatch):
    kept, _ = _route(monkeypatch, "What does ZNOWHERE_CODE_9 do?", _db(), frozenset({"all"}))
    assert not kept


def test_the_scope_override_never_uses_a_document_the_user_may_not_read(monkeypatch):
    kept, _ = _route(monkeypatch, "What does FKKBIXBIT02_TRANS_MA do?", _db(groups=("finance",)), frozenset({"all"}))
    assert not kept
