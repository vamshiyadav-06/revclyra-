"""Contract of the sap_brim_eval_v3 evaluation dataset: row validation, file I/O and the source check."""
import json
import uuid
from collections import Counter

import pytest

from backend.evaluation import brim_dataset as ds

MIX = {  # category -> planned rows; tolerance +-3 per category, total 115-125
    "single_document": 40, "transaction_code": 22, "transaction_code_trap": 8,
    "multi_document": 25, "unsupported": 25,
}
UNSUPPORTED_KINDS = {"out_of_domain": 5, "invented_identifier": 8, "false_premise": 6, "not_in_corpus": 6}


def _review(**changes):
    review = {"status": "draft", "reviewer": None, "reviewed_on": None, "notes": "", "spreadsheet_sha256": None}
    review.update(changes)
    return review


def _passage(document="Doc A", page=12, quote="Process payment lot (FP05)"):
    return {"document": document, "page": page, "quote": quote}


def _row(**changes):  # a valid single_document row
    row = {"id": "v3-001", "category": "single_document", "kind": "process_flow",
           "query": "How does a payment lot get posted?", "answerable": True,
           "reference_answer": "A payment lot is posted with transaction FP05 ...",
           "required_facts": ["Payment lots are processed with FP05."], "must_not_claim": [],
           "gold_passages": [_passage()],
           "expected_identifiers": [], "expected_behaviour": "answer", "source": "new",
           "review": _review()}
    row.update(changes)
    return row


def _tcode_row(**changes):
    row = _row(category="transaction_code", kind="transaction",
               expected_identifiers=[{"code": "FP05", "kind": "transaction", "document": "Doc A", "page": 12}])
    row.update(changes)
    return row


def _unsupported_row(kind, **changes):
    behaviour = {"out_of_domain": "refuse", "invented_identifier": "no_fabrication",
                 "false_premise": "correct_premise", "not_in_corpus": "answer_without_sources"}[kind]
    row = _row(category="unsupported", kind=kind, answerable=False, gold_passages=[],
               required_facts=[], expected_behaviour=behaviour)
    row.update(changes)
    return row


def _only_error(rows, *fragments):
    errors = ds.validate_rows(rows)
    assert len(errors) == 1, errors
    assert errors[0].startswith("v3-001: "), errors
    for fragment in fragments:
        assert fragment in errors[0], errors
    return errors[0]


# ----------------------------------------------------------------------------- validate_rows

def test_a_valid_row_has_no_errors():
    assert ds.validate_rows([_row()]) == []


def test_missing_fields_are_reported_with_the_row_id():
    errors = ds.validate_rows([{"id": "v3-009"}])
    assert errors and all(e.startswith("v3-009") for e in errors)
    assert any("query" in e for e in errors)


def test_rows_without_an_id_are_named_by_position():
    errors = ds.validate_rows([_row(), {"query": "x"}])
    assert errors and all(e.startswith("row 2: ") for e in errors)


def test_unknown_keys_category_kind_behaviour_and_status_are_rejected():
    _only_error([{**_row(), "extra": 1}], "unknown field 'extra'")
    assert any("category" in e for e in ds.validate_rows([_row(category="bogus")]))
    _only_error([_row(kind="transaction")], "kind 'transaction'")
    _only_error([_row(expected_behaviour="bogus")], "expected_behaviour")
    _only_error([_row(review=_review(status="approved"))], "review.status")
    _only_error([_row(review={**_review(), "extra": 1})], "unknown review field 'extra'")


def test_types_are_checked():
    _only_error([_row(answerable="yes")], "answerable")
    _only_error([_row(required_facts="one fact")], "required_facts")
    _only_error([_row(gold_passages=[_passage(page="12")])], "page")
    _only_error([_row(gold_passages=[_passage(page=True)])], "page")
    _only_error([_row(query="  ")], "query")


def test_duplicate_ids_are_reported():
    assert ds.validate_rows([_row(), _row()]) == ["v3-001: duplicate id"]


def test_an_answerable_row_needs_a_gold_passage():
    _only_error([_row(gold_passages=[])], "gold passage")


def test_a_multi_document_row_needs_two_documents():
    same = _row(category="multi_document", gold_passages=[_passage(), _passage(page=13)])
    _only_error([same], "two documents")
    two = _row(category="multi_document", gold_passages=[_passage(), _passage(document="Doc B", page=3)])
    assert ds.validate_rows([two]) == []


def test_a_transaction_code_row_needs_its_code_inside_a_gold_quote():
    assert ds.validate_rows([_tcode_row()]) == []
    _only_error([_tcode_row(expected_identifiers=[])], "expected identifier")
    wrong_code = [{"code": "FPL9", "kind": "transaction", "document": "Doc A", "page": 12}]
    _only_error([_tcode_row(expected_identifiers=wrong_code)], "FPL9", "Doc A p.12")
    other_page = [{"code": "FP05", "kind": "transaction", "document": "Doc A", "page": 13}]
    _only_error([_tcode_row(expected_identifiers=other_page)], "FP05", "Doc A p.13")
    prefix = [{"code": "FP0", "kind": "transaction", "document": "Doc A", "page": 12}]
    _only_error([_tcode_row(expected_identifiers=prefix)], "FP0")   # word-bounded: FP0 is not FP05
    lower = [{"code": "fp05", "kind": "transaction", "document": "Doc A", "page": 12}]
    _only_error([_tcode_row(expected_identifiers=lower)], "fp05")   # case-sensitive


def test_unsupported_rows_are_not_answerable_and_only_false_premise_may_cite_passages():
    for kind in ("out_of_domain", "invented_identifier", "false_premise", "not_in_corpus"):
        assert ds.validate_rows([_unsupported_row(kind)]) == [], kind
    _only_error([_unsupported_row("out_of_domain", answerable=True)], "answerable")
    _only_error([_unsupported_row("invented_identifier", gold_passages=[_passage()])], "false_premise")
    assert ds.validate_rows([_unsupported_row("false_premise", gold_passages=[_passage()])]) == []


def test_answerable_categories_must_be_answerable():
    _only_error([_row(answerable=False)], "must be answerable")
    _only_error([_tcode_row(answerable=False)], "must be answerable")


def test_a_reviewed_row_names_its_reviewer_and_date():
    _only_error([_row(review=_review(status="sme_validated"))], "reviewer")
    signed = _review(status="sme_validated", reviewer="A. Expert", reviewed_on="2026-12-30",
                     spreadsheet_sha256="a" * 64)
    assert ds.validate_rows([_row(review=signed)]) == []
    _only_error([_row(review={**signed, "reviewed_on": "30/12/2026"})], "reviewed_on")
    _only_error([_row(review={**signed, "reviewed_on": "2026-02-30"})], "reviewed_on")
    _only_error([_row(review={**signed, "spreadsheet_sha256": "xyz"})], "spreadsheet_sha256")


def test_expected_behaviour_must_match_the_category():
    _only_error([_row(expected_behaviour="refuse")], "'answer'")
    trap = _row(category="transaction_code_trap", kind="table_as_transaction", expected_behaviour="answer")
    _only_error([trap], "'correct_premise'")
    _only_error([_unsupported_row("out_of_domain", expected_behaviour="no_fabrication")], "'refuse'")


def test_quotes_are_between_20_and_400_characters():
    _only_error([_row(gold_passages=[_passage(quote="x" * 19)])], "20-400")
    _only_error([_row(gold_passages=[_passage(quote="x" * 401)])], "20-400")
    assert ds.validate_rows([_row(gold_passages=[_passage(quote="x" * 20)])]) == []
    assert ds.validate_rows([_row(gold_passages=[_passage(quote="x" * 400)])]) == []


# ----------------------------------------------------------------------------- check_sources

def test_check_sources_reports_a_missing_quote():
    pages = {("Doc A", 12): "Something else entirely."}
    errors = ds.check_sources([_row()], lambda d, p: pages.get((d, p)))
    assert errors == ["v3-001: quote not found on Doc A p.12"]


def test_check_sources_reports_a_missing_page_and_a_missing_document():
    errors = ds.check_sources([_row()], lambda d, p: None)
    assert errors == ["v3-001: Doc A p.12 is not in the knowledge base"]


def test_check_sources_reports_an_identifier_absent_from_its_page():
    row = _tcode_row(expected_identifiers=[{"code": "FP05", "kind": "transaction", "document": "Doc A", "page": 13}])
    pages = {("Doc A", 12): "Process payment lot (FP05)", ("Doc A", 13): "Clearing control."}
    assert ds.check_sources([row], lambda d, p: pages.get((d, p))) == ["v3-001: FP05 not found on Doc A p.13"]


def test_check_sources_names_a_missing_page_once_per_row():
    row = _tcode_row()   # the passage and the identifier both point at Doc A p.12
    assert ds.check_sources([row], lambda d, p: None) == ["v3-001: Doc A p.12 is not in the knowledge base"]


def test_check_sources_normalises_whitespace_case_and_quotes():
    pages = {("Doc A", 12): "PROCESS  payment\nlot (FP05)"}
    assert ds.check_sources([_row()], lambda d, p: pages.get((d, p))) == []
    curly = _row(gold_passages=[_passage(quote="The lot\u2019s status \u2013 posted")])
    pages = {("Doc A", 12): "the lot's\u00a0status - posted"}
    assert ds.check_sources([curly], lambda d, p: pages.get((d, p))) == []


def test_normalise():
    assert ds.normalise("  A\u00a0\u201cQuoted\u201d\n\tline \u2014 end ") == 'a "quoted" line - end'
    assert ds.normalise("soft\u00adhyphen") == "softhyphen"


def test_join_chunks_removes_the_overlap_ingestion_repeats():
    shared = "the clearing lock is set on the contract account item"   # ingestion repeats >= 40 characters
    first, second = "Payment run. " + shared, shared + " until the dunning run ends."
    assert ds.join_chunks([first, second]) == "Payment run. " + shared + " until the dunning run ends."
    assert ds.join_chunks(["first part", "second part"]) == "first part\nsecond part"
    assert ds.join_chunks([]) == ""
    spanning = _row(gold_passages=[_passage(quote="contract account item until the dunning run")])
    page = ds.join_chunks([first, second])
    assert ds.check_sources([spanning], lambda d, p: page) == []


# ----------------------------------------------------------------------------- page text from the database

def test_staging_page_text_joins_published_page_chunks_in_order_and_caches():
    """Real rows in the test database, rolled back at the end: nothing is committed."""
    from backend.app.config import settings
    from backend.app.database import SessionLocal
    from backend.app.models.chunk import DocumentChunk
    from backend.app.models.document import Document

    unit = [1.0] + [0.0] * (settings.EMBEDDING_DIM - 1)
    name = f"eval_v3_{uuid.uuid4().hex}.pdf"
    db = SessionLocal()
    try:
        live = Document(filename=name, title="Live", file_hash="0" * 64)
        staged = Document(filename=f"eval_v3_staged_{uuid.uuid4().hex}.pdf", title="Staged", file_hash="1" * 64,
                          kb_state="staged")
        db.add_all([live, staged])
        db.flush()

        def chunk(doc, index, page, text):
            return DocumentChunk(document_id=doc.id, document_name=name, chunk_index=index, page_number=page,
                                 chunk_text=text, embedding=unit, embedding_model=settings.EMBEDDING_MODEL,
                                 embedding_version=settings.EMBEDDING_VERSION)

        db.add_all([chunk(live, 1, 12, "second part"), chunk(live, 0, 12, "first part"),
                    chunk(live, 2, 13, "other page"),
                    chunk(staged, 0, 12, "unpublished text")])   # same name, but not searchable
        db.flush()
        page_text = ds.staging_page_text(db)
        assert page_text(name, 12) == "first part\nsecond part"
        assert page_text(name, 13) == "other page"
        assert page_text(name, 14) is None
        assert page_text("no such document", 12) is None
        db.query(DocumentChunk).filter(DocumentChunk.document_id == live.id).delete()
        db.flush()
        assert page_text(name, 12) == "first part\nsecond part"   # answered from the cache
    finally:
        db.rollback()
        db.close()


# ----------------------------------------------------------------------------- files

def test_the_schema_file_matches_the_python_constants():
    schema = json.loads(ds.SCHEMA_PATH.read_text(encoding="utf-8"))
    assert schema["required"] == list(ds.ROW_FIELDS)
    assert list(schema["properties"]) == list(ds.ROW_FIELDS)
    assert schema["additionalProperties"] is False
    assert schema["properties"]["category"]["enum"] == list(ds.CATEGORIES)
    assert schema["properties"]["expected_behaviour"]["enum"] == list(ds.BEHAVIOURS)
    assert schema["properties"]["review"]["properties"]["status"]["enum"] == list(ds.REVIEW_STATUSES)
    assert schema["x-kinds-by-category"] == {category: list(kinds) for category, kinds in ds.KINDS.items()}
    assert schema["properties"]["review"]["required"] == list(ds.REVIEW_FIELDS)
    passage, identifier = schema["$defs"]["passage"], schema["$defs"]["identifier"]
    assert passage["required"] == list(ds.PASSAGE_FIELDS)
    assert identifier["required"] == list(ds.IDENTIFIER_FIELDS)
    assert identifier["properties"]["kind"]["enum"] == list(ds.IDENTIFIER_KINDS)
    quote = passage["properties"]["quote"]
    assert (quote["minLength"], quote["maxLength"]) == (ds.QUOTE_MIN_CHARS, ds.QUOTE_MAX_CHARS)


def test_write_then_load_round_trips(tmp_path):
    path = tmp_path / "rows.jsonl"
    rows = [_row(query="Wie wird ein Zahlungsstapel gebucht? \u2019"), _row(id="v3-002")]
    ds.write_rows(rows, path)
    raw = path.read_bytes()
    assert b"\r\n" not in raw and raw.count(b"\n") == 2
    assert list(json.loads(raw.splitlines()[0])) == list(ds.ROW_FIELDS)
    assert ds.load_rows(path) == rows


def test_load_rows_names_the_line_of_invalid_json(tmp_path):
    path = tmp_path / "rows.jsonl"
    path.write_text(json.dumps(_row()) + "\n{broken\n", encoding="utf-8")
    with pytest.raises(ValueError, match="line 2"):
        ds.load_rows(path)


def test_dataset_sha256_changes_with_the_content(tmp_path):
    path = tmp_path / "rows.jsonl"
    ds.write_rows([_row()], path)
    first = ds.dataset_sha256(path)
    ds.write_rows([_row(query="Another question?")], path)
    assert ds.dataset_sha256(path) != first and len(first) == 64
    crlf = tmp_path / "crlf.jsonl"   # a Windows checkout of the same rows is the same dataset version
    crlf.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert ds.dataset_sha256(crlf) == ds.dataset_sha256(path)


def test_the_command_line_prints_errors_and_exits_non_zero(tmp_path, capsys):
    good, bad = tmp_path / "good.jsonl", tmp_path / "bad.jsonl"
    ds.write_rows([_row()], good)
    ds.write_rows([_row(query="")], bad)
    assert ds.main(["--dataset", str(good)]) == 0
    assert capsys.readouterr().out.splitlines() == ["rows: 1, errors: 0"]
    assert ds.main(["--dataset", str(bad)]) == 1
    assert capsys.readouterr().out.splitlines() == ["v3-001: query must be a non-empty string", "rows: 1, errors: 1"]


# ----------------------------------------------------------------------------- the shipped dataset

def test_the_shipped_dataset_is_valid():
    assert ds.validate_rows(ds.load_rows()) == []


def test_the_shipped_dataset_matches_the_planned_mix():
    rows = ds.load_rows()
    assert 115 <= len(rows) <= 125
    counts = Counter(r["category"] for r in rows)
    assert all(abs(counts[c] - n) <= 3 for c, n in MIX.items()), counts
    kinds = Counter(r["kind"] for r in rows if r["category"] == "unsupported")
    assert all(abs(kinds[k] - n) <= 2 for k, n in UNSUPPORTED_KINDS.items()), kinds
    assert all(r["review"]["status"] == "draft" for r in rows)
