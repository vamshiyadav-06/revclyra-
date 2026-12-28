"""Claim judge for the SAP BRIM evaluation: the prompt it builds and the strict parser of its reply."""
import json

import pytest

from backend.evaluation import brim_dataset as ds
from backend.evaluation import claim_judge
from backend.evaluation.claim_judge import (BEHAVIOUR_TEXT, VERDICTS, build_claim_judge_prompt, make_judge,
                                            parse_claim_judge_output)


def _passage(number, text="Process payment lot (FP05).", document="Doc A", page=12):
    return {"evidence_id": f"E{number}", "document_name": document, "page_number": page, "chunk_text": text}


def _prompt(statements=None, passages=None, facts=None, forbidden=None, behaviour="answer"):
    return build_claim_judge_prompt(
        "How is a payment lot posted?",
        statements if statements is not None else [{"text": "Payment lots are posted with FP05.", "cited": ["E1"]}],
        passages if passages is not None else [_passage(1)],
        facts if facts is not None else ["FP05 processes payment lots."],
        forbidden if forbidden is not None else [],
        behaviour)


def _reply(statements=("supported",), facts=(True,), forbidden=(), behaviour_met=True, notes="ok"):
    return json.dumps({"statements": [{"n": i, "verdict": v} for i, v in enumerate(statements, start=1)],
                       "facts": [{"n": i, "stated": s} for i, s in enumerate(facts, start=1)],
                       "forbidden": [{"n": i, "made": m} for i, m in enumerate(forbidden, start=1)],
                       "behaviour_met": behaviour_met, "notes": notes})


# ----------------------------------------------------------------------------- prompt

def test_prompt_numbers_statements_passages_facts_and_forbidden_claims():
    prompt = _prompt(statements=[{"text": "First statement.", "cited": ["E1"]},
                                 {"text": "Second statement.", "cited": ["E2"]}],
                     passages=[_passage(1), _passage(2, "Clearing control text.", "Doc B", 3)],
                     facts=["Fact one.", "Fact two."], forbidden=["FP05 reverses documents."])
    assert "How is a payment lot posted?" in prompt
    assert "1. First statement." in prompt and "2. Second statement." in prompt
    assert "[E1] Doc A p.12\nProcess payment lot (FP05)." in prompt
    assert "[E2] Doc B p.3\nClearing control text." in prompt
    assert "REQUIRED FACTS\n1. Fact one.\n2. Fact two." in prompt
    assert "FORBIDDEN CLAIMS\n1. FP05 reverses documents." in prompt
    assert '"verdict"' in prompt and '"stated"' in prompt and '"made"' in prompt and '"behaviour_met"' in prompt


def test_prompt_marks_empty_lists():
    prompt = _prompt(statements=[], facts=[], forbidden=[])
    assert "(the answer is empty)" in prompt
    assert "REQUIRED FACTS\n(none)" in prompt and "FORBIDDEN CLAIMS\n(none)" in prompt


def test_prompt_lists_each_statement_with_the_passages_it_cites_or_all_when_uncited():
    prompt = _prompt(statements=[{"text": "Cites two.", "cited": ["E2", "E1"]},
                                 {"text": "Cites nothing.", "cited": []},
                                 {"text": "Cites a passage it was not given.", "cited": ["E9"]}],
                     passages=[_passage(1), _passage(2)])
    assert "1. Cites two.\n   Check against: E2, E1" in prompt
    assert "2. Cites nothing.\n   Check against: all passages (the statement cites none)" in prompt
    assert "3. Cites a passage it was not given.\n   Check against: E9 (not among the passages)" in prompt


def test_prompt_caps_passages_at_8_and_1800_characters():
    long_text = "a" * 1800 + "TAIL"
    passages = [_passage(n, long_text) for n in range(1, 11)]
    prompt = _prompt(statements=[{"text": "Uncited.", "cited": []}], passages=passages)
    assert all(f"[E{n}] " in prompt for n in range(1, 9))
    assert "[E9] " not in prompt and "[E10] " not in prompt
    assert "TAIL" not in prompt and "a" * 1800 in prompt
    # A cited passage is always shown, even beyond the cap; the last uncited one makes room for it.
    prompt = _prompt(statements=[{"text": "Cites the tenth.", "cited": ["E10"]}], passages=passages)
    shown = [n for n in range(1, 11) if f"[E{n}] " in prompt]
    assert shown == [1, 2, 3, 4, 5, 6, 7, 10]


def test_prompt_states_the_expected_behaviour_text():
    assert set(BEHAVIOUR_TEXT) == set(ds.BEHAVIOURS)
    for behaviour in ds.BEHAVIOURS:
        assert BEHAVIOUR_TEXT[behaviour] in _prompt(behaviour=behaviour)
    with pytest.raises(ValueError):
        _prompt(behaviour="bogus")


def test_prompt_forbids_outside_knowledge_and_explains_each_verdict():
    prompt = _prompt()
    assert "outside knowledge" in prompt
    for verdict in VERDICTS:
        assert f'"{verdict}"' in prompt


def test_prompt_treats_headings_and_fragments_that_assert_nothing_as_not_checkable():
    # The live claim splitter passes on bare headings and lead-ins ("For each item it:"); counted as
    # "not_supported" they would inflate the unsupported-claim rate.
    rule = next(line for line in _prompt().splitlines() if '"not_checkable"' in line)
    assert "a heading or fragment that asserts nothing by itself" in rule
    assert "a heading that names a code or a fact is a statement" in rule


# ----------------------------------------------------------------------------- parser

def test_parse_accepts_a_complete_answer():
    raw = json.dumps({"statements": [{"n": 1, "verdict": "supported"}, {"n": 2, "verdict": "contradicted"}],
                      "facts": [{"n": 1, "stated": True}], "forbidden": [{"n": 1, "made": False}],
                      "behaviour_met": True, "notes": "ok"})
    assert parse_claim_judge_output(raw, n_statements=2, n_facts=1, n_forbidden=1) == {
        "statements": ["supported", "contradicted"], "facts": [True], "forbidden": [False],
        "behaviour_met": True, "notes": "ok"}


def test_parse_accepts_entries_in_any_order_and_missing_notes():
    raw = json.dumps({"statements": [{"n": 2, "verdict": "not_supported"}, {"n": 1, "verdict": "supported"}],
                      "facts": [], "forbidden": [], "behaviour_met": False})
    assert parse_claim_judge_output(raw, n_statements=2, n_facts=0, n_forbidden=0) == {
        "statements": ["supported", "not_supported"], "facts": [], "forbidden": [], "behaviour_met": False,
        "notes": ""}


def test_parse_an_empty_answer_needs_only_the_behaviour():
    raw = json.dumps({"behaviour_met": True, "notes": "declined politely"})
    assert parse_claim_judge_output(raw, n_statements=0, n_facts=0, n_forbidden=0) == {
        "statements": [], "facts": [], "forbidden": [], "behaviour_met": True, "notes": "declined politely"}


def test_parse_rejects_wrong_counts():
    assert parse_claim_judge_output(_reply(statements=("supported",)), n_statements=2, n_facts=1,
                                    n_forbidden=0) is None
    assert parse_claim_judge_output(_reply(facts=(True, False)), n_statements=1, n_facts=1, n_forbidden=0) is None
    assert parse_claim_judge_output(_reply(), n_statements=1, n_facts=1, n_forbidden=1) is None
    numbered_wrong = json.dumps({"statements": [{"n": 1, "verdict": "supported"}, {"n": 3, "verdict": "supported"}],
                                 "facts": [], "forbidden": [], "behaviour_met": True, "notes": ""})
    assert parse_claim_judge_output(numbered_wrong, n_statements=2, n_facts=0, n_forbidden=0) is None
    repeated = json.dumps({"statements": [{"n": 1, "verdict": "supported"}, {"n": 1, "verdict": "supported"}],
                           "facts": [], "forbidden": [], "behaviour_met": True, "notes": ""})
    assert parse_claim_judge_output(repeated, n_statements=2, n_facts=0, n_forbidden=0) is None


def test_parse_rejects_unknown_verdicts_and_non_boolean_flags():
    assert parse_claim_judge_output(_reply(statements=("partially_supported",)), n_statements=1, n_facts=1,
                                    n_forbidden=0) is None
    assert parse_claim_judge_output(_reply(facts=("yes",)), n_statements=1, n_facts=1, n_forbidden=0) is None
    assert parse_claim_judge_output(_reply(forbidden=(None,)), n_statements=1, n_facts=1, n_forbidden=1) is None
    assert parse_claim_judge_output(_reply(behaviour_met=1), n_statements=1, n_facts=1, n_forbidden=0) is None
    assert parse_claim_judge_output(_reply(notes=["list"]), n_statements=1, n_facts=1, n_forbidden=0) is None
    boolean_number = json.dumps({"statements": [{"n": True, "verdict": "supported"}], "facts": [{"n": 1, "stated": True}],
                                 "forbidden": [], "behaviour_met": True, "notes": ""})
    assert parse_claim_judge_output(boolean_number, n_statements=1, n_facts=1, n_forbidden=0) is None


def test_parse_extracts_json_wrapped_in_prose_or_fences():
    expected = {"statements": ["supported"], "facts": [True], "forbidden": [], "behaviour_met": True,
                "notes": "a {curly} note"}
    reply = _reply(notes="a {curly} note")
    for raw in (f"Here is my verdict:\n```json\n{reply}\n```\nThanks.", f"```\n{reply}\n```", f"{reply}\n\nDone."):
        assert parse_claim_judge_output(raw, n_statements=1, n_facts=1, n_forbidden=0) == expected


def test_parse_none_empty_or_malformed_returns_none():
    for raw in (None, "", "   ", "not json at all", '{"statements": [', "[1, 2]", '{"statements": "all good"}'):
        assert parse_claim_judge_output(raw, n_statements=1, n_facts=0, n_forbidden=0) is None


# ----------------------------------------------------------------------------- judges

class _StubJudge:
    def __init__(self, api_key):
        self.api_key, self.model_name = api_key, "stub-model"

    def __call__(self, prompt):
        return None


def test_make_judge_returns_none_without_a_key_or_for_none(monkeypatch):
    from backend.app.config import settings

    monkeypatch.setattr(claim_judge, "GeminiJudge", _StubJudge)
    monkeypatch.setattr(claim_judge, "GroqJudge", _StubJudge)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    assert make_judge("gemini") is None and make_judge("groq") is None and make_judge("none") is None
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "test-groq-key")
    gemini, groq = make_judge("gemini"), make_judge("groq")
    assert (gemini.api_key, groq.api_key) == ("test-gemini-key", "test-groq-key")
    assert gemini.model_name == "stub-model"
    with pytest.raises(ValueError):
        make_judge("gpt")
