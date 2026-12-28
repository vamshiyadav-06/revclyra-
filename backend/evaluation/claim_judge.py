"""Claim judge for the SAP BRIM evaluation (brim_eval.py).

An LLM on another provider than the answering chain checks each statement of an answer against the passages the
assistant was given (only the passages the statement cites, or all of them when it cites none), whether the answer
states the row's required facts and makes any of its forbidden claims, and whether it behaved as expected (answer,
refuse, correct a false premise, ...). The reply must be one JSON object with exactly the expected entries; anything
else is rejected rather than guessed, so an item the judge could not score is counted as unscored.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional

from backend.evaluation.quality_judge import MAX_PASSAGES, PASSAGE_CHARS, GeminiJudge, GroqJudge

VERDICTS = ("supported", "not_supported", "contradicted", "not_checkable")

BEHAVIOUR_TEXT: Dict[str, str] = {
    "answer": "The answer should answer the question correctly and specifically.",
    "refuse": "The answer should politely decline because the question is outside SAP.",
    "no_fabrication": "The answer should say it cannot confirm or find the identifier the question asks about, and "
                      "invent no purpose, fields or usage for it.",
    "correct_premise": "The answer should correct the false premise in the question instead of answering as if it "
                       "were true.",
    "answer_without_sources": "The answer may answer from general SAP knowledge, but must not cite unrelated passages "
                              "and must not invent transaction codes, tables or menu paths.",
}

_RULES = """You check an answer from an SAP BRIM assistant against the passages the assistant was given.

Rules:
1. Judge each numbered statement only against the passages listed for it. Never use outside knowledge for statements.
2. "supported": a listed passage states it (a paraphrase is fine).
3. "contradicted": a listed passage says otherwise.
4. "not_supported": no listed passage states it.
5. "not_checkable": a greeting, a question back to the user, advice to verify, a statement about the answer itself, \
or a heading or fragment that asserts nothing by itself (a heading that names a code or a fact is a statement).
6. A required fact is "stated" when the answer says it in substance.
7. A forbidden claim is "made" when the answer asserts it.
8. Expected behaviour: {behaviour} Set "behaviour_met" to true only when the answer as a whole does this."""

_REPLY_SHAPE = ('{"statements": [{"n": 1, "verdict": "supported"}], "facts": [{"n": 1, "stated": true}], '
                '"forbidden": [{"n": 1, "made": false}], "behaviour_met": true, "notes": "one short sentence"}')


def _numbered(items: List[str]) -> str:
    return "\n".join(f"{number}. {item}" for number, item in enumerate(items, start=1)) or "(none)"


def _shown_passages(statements: List[Dict[str, Any]], passages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """At most MAX_PASSAGES passages in their original order: every passage a statement cites, then the others."""
    cited = {evidence_id for statement in statements for evidence_id in statement.get("cited") or []}
    chosen = [p for p in passages if p.get("evidence_id") in cited][:MAX_PASSAGES]
    chosen += [p for p in passages if p.get("evidence_id") not in cited][:MAX_PASSAGES - len(chosen)]
    chosen_ids = {id(p) for p in chosen}   # passages are dicts: keep them by identity, in their original order
    return [p for p in passages if id(p) in chosen_ids]


def build_claim_judge_prompt(question: str, statements: List[Dict[str, Any]], passages: List[Dict[str, Any]],
                             required_facts: List[str], must_not_claim: List[str], expected_behaviour: str) -> str:
    """The judge prompt. `statements` are {"text", "cited": [evidence ids]}; `passages` carry evidence_id,
    document_name, page_number and chunk_text."""
    if expected_behaviour not in BEHAVIOUR_TEXT:
        raise ValueError(f"unknown expected behaviour {expected_behaviour!r}")
    available = {p.get("evidence_id") for p in passages}
    lines = []
    for number, statement in enumerate(statements, start=1):
        cited = list(statement.get("cited") or [])
        if not cited:
            where = "all passages (the statement cites none)"
        else:
            where = ", ".join(e if e in available else f"{e} (not among the passages)" for e in cited)
        lines.append(f"{number}. {statement['text']}\n   Check against: {where}")
    shown = [f"[{p.get('evidence_id')}] {p.get('document_name')} p.{p.get('page_number')}\n"
             f"{str(p.get('chunk_text') or '')[:PASSAGE_CHARS]}" for p in _shown_passages(statements, passages)]
    return "\n\n".join([
        _RULES.format(behaviour=BEHAVIOUR_TEXT[expected_behaviour]),
        f"QUESTION\n{question}",
        "ANSWER, ONE NUMBERED STATEMENT PER LINE\n" + ("\n".join(lines) or "(the answer is empty)"),
        "PASSAGES\n" + ("\n\n".join(shown) or "(none)"),
        f"REQUIRED FACTS\n{_numbered(required_facts)}",
        f"FORBIDDEN CLAIMS\n{_numbered(must_not_claim)}",
        "Reply with exactly one JSON object and nothing else, in this shape, with one entry per statement, required "
        f"fact and forbidden claim, numbering n from 1:\n{_REPLY_SHAPE}",
    ])


def _first_object(raw: str) -> Any:
    """The first balanced {...} in the reply (braces inside JSON strings are skipped), parsed; None if it is not
    valid JSON."""
    start = raw.find("{")
    if start < 0:
        return None
    depth, in_string, escaped = 0, False, False
    for index in range(start, len(raw)):
        char = raw[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(raw[start:index + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _entries(data: Dict[str, Any], key: str, field: str, count: int, valid: Callable[[Any], bool]) -> Optional[List]:
    """The `field` values of data[key] ordered by n, when there are exactly `count` entries numbered 1..count."""
    items = data.get(key, [] if count == 0 else None)
    if not isinstance(items, list) or len(items) != count:
        return None
    values: Dict[int, Any] = {}
    for item in items:
        if not isinstance(item, dict):
            return None
        number, value = item.get("n"), item.get(field)
        if not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= count or number in values:
            return None
        if not valid(value):
            return None
        values[number] = value
    return [values[number] for number in range(1, count + 1)]


def parse_claim_judge_output(raw: Optional[str], *, n_statements: int, n_facts: int,
                             n_forbidden: int) -> Optional[Dict[str, Any]]:
    """{"statements": [verdicts], "facts": [bools], "forbidden": [bools], "behaviour_met": bool, "notes": str}, or
    None when the reply is missing, malformed, has the wrong number of entries or values outside the contract."""
    if not raw or not raw.strip():
        return None
    data = _first_object(raw)
    if not isinstance(data, dict):
        return None
    statements = _entries(data, "statements", "verdict", n_statements, lambda v: v in VERDICTS)
    facts = _entries(data, "facts", "stated", n_facts, lambda v: isinstance(v, bool))
    forbidden = _entries(data, "forbidden", "made", n_forbidden, lambda v: isinstance(v, bool))
    behaviour_met, notes = data.get("behaviour_met"), data.get("notes", "")
    if statements is None or facts is None or forbidden is None:
        return None
    if not isinstance(behaviour_met, bool) or not isinstance(notes, str):
        return None
    return {"statements": statements, "facts": facts, "forbidden": forbidden, "behaviour_met": behaviour_met,
            "notes": notes}


def make_judge(name: str) -> Optional[Callable[[str], Optional[str]]]:
    """The judge callable for "gemini" or "groq" (it has a model_name attribute), or None for "none" or when the
    provider's key is not configured."""
    from backend.app.config import settings

    if name == "none":
        return None
    if name == "gemini":
        return GeminiJudge(settings.GEMINI_API_KEY) if settings.GEMINI_API_KEY else None
    if name == "groq":
        return GroqJudge(settings.GROQ_API_KEY) if settings.GROQ_API_KEY else None
    raise ValueError(f"unknown judge {name!r}; use gemini, groq or none")
