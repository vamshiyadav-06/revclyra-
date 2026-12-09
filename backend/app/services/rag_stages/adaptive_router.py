"""
Adaptive retrieval router: how much retrieval a question gets.

- LIGHTWEIGHT: a simple definition or overview. One small retrieval so the answer carries citations.
- MULTI_HOP: several clear question parts. Today's per-part retrieval, then a bounded follow-up round.
- HYBRID: everything else (including technical, single-part questions): today's retrieval path.

Nothing here touches the database or the model itself: the retrieve, rerank and assess callables are passed in,
so the shared service singletons stay patchable in tests and the same access groups reach every call.
"""

import logging
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set

from backend.app.config import settings
from backend.app.services.retrieval_thresholds import retrieval_threshold
from backend.app.services.query_router import QueryRoute
from backend.app.services.retrieval_service import RetrievalService

logger = logging.getLogger(__name__)

LIGHTWEIGHT_RERANK_TOP_K = 3


class RetrievalMode(str, Enum):
    LIGHTWEIGHT = "lightweight"
    MULTI_HOP = "multi_hop"
    HYBRID = "hybrid"


def choose_mode(route: QueryRoute, aspects: List[str]) -> RetrievalMode:
    """Simple SAP questions are lightweight, several question parts are multi-hop, everything else is hybrid."""
    if route == QueryRoute.SIMPLE_SAP:
        return RetrievalMode.LIGHTWEIGHT
    if len(aspects or []) > 1:
        return RetrievalMode.MULTI_HOP
    return RetrievalMode.HYBRID


def has_identifiers(text: str) -> bool:
    return bool(RetrievalService.extract_technical_identifiers(text or ""))


def plan_extra_hop(aspect: str, passages: List[Dict[str, Any]], queried: Set[str], max_queries: int) -> List[str]:
    """Follow-up queries for one question part: each SAP identifier the first-round passages mention that the
    part itself and earlier follow-ups do not, joined to the part's text. At most max_queries."""
    if max_queries <= 0:
        return []
    known = {item.lower() for item in RetrievalService.extract_technical_identifiers(aspect or "")}
    known |= {str(q).split(" ", 1)[0].lower() for q in queried}
    found: Set[str] = set()
    for passage in passages or []:
        text = passage.get("chunk_text") or passage.get("snippet") or ""
        found.update(RetrievalService.extract_technical_identifiers(text))
    queries: List[str] = []
    for identifier in sorted(found - known):
        query = f"{identifier} {aspect}"
        if query in queried:
            continue
        queries.append(query)
        if len(queries) >= max_queries:
            break
    return queries


def simple_has_evidence(
    retrieve: Callable[..., List[Dict[str, Any]]],
    rerank: Callable[..., Any],
    assess: Callable[[str, List[Dict[str, Any]]], Dict[str, Any]],
    db: Any,
    query: str,
    allowed_groups: Optional[Any],
) -> bool:
    """Does the knowledge base answer this simple question? Uses the same query, top_k and access groups as the
    lightweight pipeline pass, so the retrieval cache serves that second call. Any failure counts as 'no
    evidence', i.e. a probe miss: the caller then decides as for any miss (direct reply only with the legacy
    fast-path flag and the evidence policy off, otherwise the full pipeline)."""
    try:
        candidates = retrieve(db, query, top_k=settings.RAG_LIGHTWEIGHT_TOP_K, allowed_groups=allowed_groups)
        if not candidates:
            return False
        ranked, _score, _ = rerank(query, candidates, top_n=LIGHTWEIGHT_RERANK_TOP_K)
        if not ranked:
            return False
        confidence = float(assess(query, ranked).get("confidence", 0.0))
    except Exception as exc:
        logger.warning("Lightweight evidence probe failed (%s); treating it as a probe miss", type(exc).__name__)
        return False
    return confidence >= retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD")
