"""Evaluation questions for one document, built from its profile. Each question carries what judges an answer to it:
the terms a relevant passage must contain and the reference sentence of the document it was built from. Generation is
deterministic: the same passages always give the same questions in the same order.

Control questions are optional (KI_EVAL_CONTROL_QUESTIONS): general questions from the evaluation dataset, chosen
evenly over the BRIM modules, that show whether the new document disturbs answers to unrelated questions."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.app.config import ROOT_DIR, settings
from backend.app.services.knowledge_intel.baseline import select_balanced
from backend.app.services.knowledge_intel.retrieval_eval.profile import (MODULE_NAMES, ChunkView, DocumentProfile,
                                                                         chunks_containing)
from backend.app.services.knowledge_intel.retrieval_eval.text import contains_term, content_tokens, sentences

DOCUMENT = "document"
CONTROL = "control"
_MAX_REFERENCE = 400
_MAX_CO_TERMS = 2

# The order in which kinds take turns, so a document with many tables still gets questions about its concepts.
KIND_ORDER = ("tcode", "table", "api", "business_object", "heading", "concept")
_TEMPLATES = {
    "tcode": "What is transaction {term} used for{scope}?",
    "table": "What information does table {term} store{scope}?",
    "api": "What does {term} do{scope}?",
    "business_object": "How is the {term} handled{scope}?",
    "heading": "What does the documentation say about {term}{scope}?",
    "concept": "What is {term}{scope}?",
}
_FIELDS = {"tcode": "tcodes", "table": "tables", "api": "apis", "business_object": "business_objects",
           "heading": "headings", "concept": "concepts"}


@dataclass
class EvalQuestion:
    id: str
    kind: str
    origin: str
    text: str
    expected_terms: List[str]
    reference: str = ""
    source_chunk_id: Optional[str] = None
    anchor: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> "EvalQuestion":
        known = {name: data[name] for name in cls.__dataclass_fields__ if name in data}
        return cls(**known)


def _qid(origin: str, kind: str, term: str) -> str:
    return f"{origin[0]}-{kind}-{hashlib.sha1(term.lower().encode('utf-8')).hexdigest()[:8]}"


def _scope(profile: DocumentProfile, term: str = "") -> str:
    """" in <main module>", or nothing when the term already names it."""
    module = next((m for m in profile.modules if m in MODULE_NAMES), None)
    scope = MODULE_NAMES[module] if module else "SAP BRIM"
    return "" if contains_term(term, scope) or (module and contains_term(term, module)) else f" in {scope}"


def _reference(chunk: ChunkView, term: str) -> str:
    for sentence in sentences(chunk.text):
        if contains_term(sentence, term):
            return sentence[:_MAX_REFERENCE]
    return " ".join(sentences(chunk.text)[:2])[:_MAX_REFERENCE]


def _co_terms(reference: str, anchor: str, profile: DocumentProfile) -> List[str]:
    others = [t for t in profile.terms() if t.lower() != anchor.lower() and t.lower() not in anchor.lower()
              and anchor.lower() not in t.lower()]
    return [t for t in others if contains_term(reference, t)][:_MAX_CO_TERMS]


def _heading_question(heading: str, chunks: Sequence[ChunkView], profile: DocumentProfile) -> Optional[EvalQuestion]:
    words = list(dict.fromkeys(content_tokens(heading)))[:4]
    if not words:
        return None
    chunk = next((c for c in chunks if (c.section or "").strip().lower() == heading.lower()), None)
    chunk = chunk or next(iter(chunks_containing(chunks, heading)), None)
    if chunk is None:
        return None
    return EvalQuestion(id=_qid(DOCUMENT, "heading", heading), kind="heading", origin=DOCUMENT,
                        text=_TEMPLATES["heading"].format(term=heading, scope=_scope(profile, heading)),
                        expected_terms=words,
                        reference=" ".join(sentences(chunk.text)[:2])[:_MAX_REFERENCE], source_chunk_id=chunk.id,
                        anchor=heading)


def _term_question(kind: str, term: str, chunks: Sequence[ChunkView],
                   profile: DocumentProfile) -> Optional[EvalQuestion]:
    chunk = next(iter(chunks_containing(chunks, term)), None)
    if chunk is None:
        return None
    reference = _reference(chunk, term)
    return EvalQuestion(id=_qid(DOCUMENT, kind, term), kind=kind, origin=DOCUMENT,
                        text=_TEMPLATES[kind].format(term=term, scope=_scope(profile, term)),
                        expected_terms=[term] + _co_terms(reference, term, profile), reference=reference,
                        source_chunk_id=chunk.id, anchor=term)


def _title_question(title: str, chunks: Sequence[ChunkView]) -> Optional[EvalQuestion]:
    """The fallback for a document with nothing extractable: its title, judged by the title's own words."""
    words = list(dict.fromkeys(content_tokens(title)))[:4]
    if not words or not chunks:
        return None
    best = max(enumerate(chunks), key=lambda ic: (sum(contains_term(ic[1].text, w) for w in words), -ic[0]))[1]
    return EvalQuestion(id=_qid(DOCUMENT, "title", title), kind="title", origin=DOCUMENT, text=title[:200],
                        expected_terms=words, reference=" ".join(sentences(best.text)[:2])[:_MAX_REFERENCE],
                        source_chunk_id=best.id, anchor=title[:200])


def generate(profile: DocumentProfile, chunks: Sequence[ChunkView], *, title: str = "",
             limit: int = 12) -> List[EvalQuestion]:
    """Up to `limit` questions, the kinds taking turns in KIND_ORDER; duplicates are dropped."""
    queues: Dict[str, List[str]] = {kind: list(getattr(profile, _FIELDS[kind])) for kind in KIND_ORDER}
    questions: List[EvalQuestion] = []
    seen_text, seen_anchor = set(), set()
    while len(questions) < limit and any(queues.values()):
        for kind in KIND_ORDER:
            if len(questions) >= limit:
                break
            while queues[kind]:
                term = queues[kind].pop(0)
                if term.lower() in seen_anchor:
                    continue
                question = (_heading_question(term, chunks, profile) if kind == "heading"
                            else _term_question(kind, term, chunks, profile))
                if question is None or question.text.lower() in seen_text:
                    continue
                seen_text.add(question.text.lower())
                seen_anchor.add(term.lower())
                questions.append(question)
                break
    if not questions:
        fallback = _title_question(title, chunks)
        if fallback is not None:
            questions.append(fallback)
    return questions


# ---- control questions --------------------------------------------------------------------------------------------

def _dataset_rows() -> List[Dict[str, Any]]:
    path = Path(settings.KI_REGRESSION_DATASET)
    if not path.is_absolute():
        path = ROOT_DIR / path
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("query") and not row.get("is_refusal_expected"):
            rows.append(row)
    return rows


def dataset_questions(limit: int) -> List[Dict[str, Any]]:
    """Up to `limit` dataset rows, balanced over the BRIM modules (deterministic)."""
    return select_balanced(_dataset_rows(), max(0, limit))


def _control_terms(row: Dict[str, Any]) -> Tuple[List[str], str]:
    identifiers = [str(i) for i in row.get("expected_identifiers") or [] if str(i).strip()][:4]
    facts = [str(f) for f in row.get("must_cover_key_facts") or [] if str(f).strip()]
    if not identifiers and facts:
        identifiers = sorted(dict.fromkeys(content_tokens(facts[0])), key=lambda w: (-len(w), w))[:4]
    reference = str(row.get("reference_answer") or (facts[0] if facts else ""))[:_MAX_REFERENCE]
    return identifiers, reference


def control_questions(limit: int) -> List[EvalQuestion]:
    questions = []
    for row in dataset_questions(limit):
        terms, reference = _control_terms(row)
        if not terms:
            continue
        questions.append(EvalQuestion(id=f"c-{row.get('id') or _qid(CONTROL, 'q', row['query'])}", kind="control",
                                      origin=CONTROL, text=str(row["query"])[:300], expected_terms=terms,
                                      reference=reference, anchor=terms[0], meta={"dataset_id": row.get("id")}))
    return questions
