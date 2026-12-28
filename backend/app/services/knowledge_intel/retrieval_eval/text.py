"""Small text helpers shared by extraction, retrieval and scoring. Deterministic, no model involved."""
from __future__ import annotations

import re
from functools import lru_cache
from typing import List, Pattern

_WORD = re.compile(r"[a-z0-9][a-z0-9_/\-]*[a-z0-9]|[a-z0-9]")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")

STOPWORDS = frozenset("""
a about above after again against all also an and any are as at be because been before being below between both but by
can could did do does doing down during each few for from further had has have having here how i if in into is it its
itself just may more most must no nor not now of off on once only or other our out over own same shall should so some
such than that the their them then there these they this those through to too under until up upon use used using very
via was we were what when where which while who whom why will with within without would you your yes per new sap
explain describe according document documentation
""".split())


def tokens(text: str) -> List[str]:
    return _WORD.findall((text or "").lower())


def content_tokens(text: str) -> List[str]:
    return [t for t in tokens(text) if t not in STOPWORDS and (len(t) > 2 or any(c.isdigit() for c in t))]


def sentences(text: str) -> List[str]:
    return [s.strip() for s in _SENTENCE.split(text or "") if s.strip()]


@lru_cache(maxsize=4096)
def term_pattern(term: str) -> Pattern:
    words = [re.escape(w) for w in term.split()]
    return re.compile(r"(?<![A-Za-z0-9_])" + r"[\s\-]+".join(words) + r"(?![A-Za-z0-9_])", re.IGNORECASE)


def contains_term(text: str, term: str) -> bool:
    return bool(term.strip()) and term_pattern(term.strip()).search(text or "") is not None


def count_term(text: str, term: str) -> int:
    return len(term_pattern(term.strip()).findall(text or "")) if term.strip() else 0
