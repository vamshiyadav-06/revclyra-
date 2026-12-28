"""Coverage of the evaluation dataset and the balanced, deterministic choice of its questions, which the
document-specific retrieval evaluation can ask as optional control questions (KI_EVAL_CONTROL_QUESTIONS). Offline."""
import json
import re
from collections import Counter
from pathlib import Path

import pytest

from backend.app.config import settings
from backend.app.services.knowledge_intel import baseline
from backend.app.services.knowledge_intel.retrieval_eval import questions

DATASETS = Path(__file__).resolve().parent.parent / "evaluation" / "datasets"
FIELDS = {"id", "category", "module_tags", "query", "reference_answer", "must_cover_key_facts", "gold_chunk_ids",
          "expected_identifiers", "is_refusal_expected", "should_trigger_tavily"}


def _load(name):
    return [json.loads(line) for line in (DATASETS / name).read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture(scope="module")
def dataset():
    return _load("dev_questions.jsonl")


@pytest.fixture(autouse=True)
def _shipped_settings(monkeypatch):
    monkeypatch.setattr(settings, "KI_REGRESSION_DATASET", "backend/evaluation/datasets/dev_questions.jsonl")


def _select(limit=8):
    return questions.dataset_questions(limit)


def _answerable(rows):
    return [row for row in rows if not row["is_refusal_expected"]]


def _norm(text):
    return re.sub(r"\W+", " ", text.lower()).strip()


# ---- dataset ---------------------------------------------------------------------------------------------------------

def test_every_supported_module_is_represented_and_none_dominates(dataset):
    counts = Counter(baseline.module_of(row) for row in _answerable(dataset))
    assert set(baseline.MODULE_ORDER) <= set(counts)
    sizes = [counts[module] for module in baseline.MODULE_ORDER]
    assert min(sizes) >= 11 and max(sizes) - min(sizes) <= 1, counts


def test_every_module_has_varied_question_types_and_levels(dataset):
    for module in baseline.SUPPORTED_MODULES:
        rows = [row for row in _answerable(dataset) if baseline.module_of(row) == module]
        assert len({row["category"] for row in rows}) >= 5, module
        assert {"beginner", "intermediate", "advanced"} <= {
            part for row in rows for part in row["id"].split("_")}, module


def test_dataset_format_is_unchanged(dataset):
    for row in dataset:
        assert set(row) - {"is_unanswerable"} == FIELDS, row["id"]
        assert row["query"].strip() and row["reference_answer"].strip() and row["must_cover_key_facts"]
        assert all(isinstance(row[key], list) for key in ("module_tags", "gold_chunk_ids", "expected_identifiers"))
    # The questions that must be refused or sent to web search keep guarding those paths.
    assert sum(row["is_refusal_expected"] for row in dataset) == 29
    assert sum(row["should_trigger_tavily"] for row in dataset) == 13


def test_no_duplicate_questions_and_no_overlap_with_the_sealed_heldout_set(dataset):
    assert len({row["id"] for row in dataset}) == len(dataset)
    queries = [_norm(row["query"]) for row in dataset]
    assert len(set(queries)) == len(queries)
    assert not set(queries) & {_norm(row["query"]) for row in _load("heldout_questions.jsonl")}


# ---- selection -------------------------------------------------------------------------------------------------------

def test_default_selection_asks_one_question_per_module():
    selected = _select()
    assert [baseline.module_of(row) for row in selected] == list(baseline.MODULE_ORDER)
    assert len({row["category"] for row in selected}) >= 6
    assert not any(row["is_refusal_expected"] or row["should_trigger_tavily"] for row in selected)


def test_selection_is_deterministic():
    first = [row["id"] for row in _select()]
    assert all([row["id"] for row in _select()] == first for _ in range(5))


@pytest.mark.parametrize("limit", [1, 5, 8, 12, 16, 24, 40, 88])
def test_selection_is_balanced_for_any_limit(monkeypatch, limit):
    selected = _select(limit)
    counts = Counter(baseline.module_of(row) for row in selected)
    sizes = [counts[module] for module in baseline.MODULE_ORDER]
    assert len(selected) == len({row["id"] for row in selected}) == limit
    assert max(sizes) - min(sizes) <= 1


def test_a_larger_limit_only_adds_questions(monkeypatch):
    eight = [row["id"] for row in _select(8)]
    assert [row["id"] for row in _select(20)][:8] == eight


def test_file_order_does_not_let_one_module_crowd_out_the_others():
    rows = [{"query": f"cc {i}", "module_tags": ["CC"]} for i in range(20)]
    rows += [{"query": "rar", "module_tags": ["RAR"]}, {"query": "both", "module_tags": ["CI", "FI-CA"]}]
    assert [row["query"] for row in baseline.select_balanced(rows, 4)] == ["cc 0", "rar", "both", "cc 1"]


def test_custom_dataset_without_module_tags_keeps_its_first_questions(monkeypatch, tmp_path):
    path = tmp_path / "custom.jsonl"
    path.write_text("\n".join(["not json", json.dumps({"query": "refused", "is_refusal_expected": True})]
                              + [json.dumps({"query": f"q{i}"}) for i in range(5)]), encoding="utf-8")
    monkeypatch.setattr(settings, "KI_REGRESSION_DATASET", str(path))
    assert [row["query"] for row in _select(3)] == ["q0", "q1", "q2"]
    assert len(_select(50)) == 5


def test_missing_dataset_is_still_reported_as_not_available(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "KI_REGRESSION_DATASET", str(tmp_path / "missing.jsonl"))
    assert _select() == []


# ---- control questions -----------------------------------------------------------------------------------------------

def test_control_questions_carry_their_expected_terms_and_reference():
    asked = questions.control_questions(8)
    rows = {f"c-{row['id']}": row for row in _select(8)}
    assert [q.id for q in asked] == [qid for qid in rows if any(q.id == qid for q in asked)]
    assert asked and all(q.origin == questions.CONTROL and q.expected_terms and q.reference for q in asked)
    for q in asked:
        row = rows[q.id]
        assert q.text == row["query"][:300]
        if row["expected_identifiers"]:
            assert q.expected_terms == row["expected_identifiers"][:4]


def test_no_control_questions_without_the_dataset(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "KI_REGRESSION_DATASET", str(tmp_path / "missing.jsonl"))
    assert questions.control_questions(8) == []
