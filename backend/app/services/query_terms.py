"""Query-term helpers shared by retrieval, reranking, evidence selection and context packing (audit AI-09/AI-10).

BASE_STOP_WORDS was copied identically into four modules; it lives here once so the copies cannot drift. Modules
that deliberately use a larger set (retrieval_service adds auxiliary verbs, grounding_service has its own claim
vocabulary) still build on or keep their own set.
"""

import re
from typing import Iterable, List

BASE_STOP_WORDS = frozenset({
    "a",
    "about",
    "an",
    "and",
    "are",
    "as",
    "at",
    "by",
    "can",
    "describe",
    "do",
    "does",
    "explain",
    "for",
    "from",
    "how",
    "in",
    "into",
    "is",
    "me",
    "of",
    "on",
    "tell",
    "the",
    "to",
    "what",
    "when",
    "where",
    "which",
    "why",
    "with",
    "you",
})

_QUERY_TOKEN = re.compile(r"\b[a-z0-9\/\-_]+\b")


def query_tokens(query: str, stop_words: Iterable[str] = BASE_STOP_WORDS) -> List[str]:
    """Lower-cased query tokens (SAP identifiers such as /SAPAPO/OM or FKK_INV keep their slashes, dashes and
    underscores), without stop words and single characters."""
    return [t for t in _QUERY_TOKEN.findall(query.lower()) if t not in stop_words and len(t) > 1]
