"""
Corrective retrieval: one bounded follow-up round when the evidence stage reports the passages are not enough.

The follow-up queries are built deterministically from what the assessment says is missing, most useful first: a
missing SAP identifier or module joined to the question, then the keyword variant (content terms plus detected SAP
modules) of each uncovered question part, then, when the confidence is weak, the keyword variant of the question.
A follow-up that equals a query the first retrieval already issued (the question, each part's text) is never
sent: it would retrieve the same passages again. So the round fires for an identifier or module named in the
question but absent from the passages, for a question part with no passage, and for weak confidence alone.
Retry passages are reranked against the ORIGINAL question (an uncovered part's own text for a part-specific
follow-up), never against the follow-up, so the rerank boosts (section, phrase and identifier matches) come from
the question, not from the follow-up's wording. The follow-up's wording still has a small, nonzero effect:
rerank_kb adds those boosts to each candidate's retrieval score, which was computed for the follow-up query.
Nothing here touches the database or the model itself: the retrieve and rerank callables are passed in, so the
shared service singletons stay patchable in tests and the caller's access groups reach every retrieval (applied
before ranking).

An LLM-written query rewrite is deliberately not part of this round; it is deferred until the deterministic
round has been measured.
"""

import logging
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from backend.app.config import settings
from backend.app.services.context_packing_service import context_packing_service
from backend.app.services.rag_stages import deadline
from backend.app.services.rag_stages.business_intent import BusinessIntent, focused_query
from backend.app.services.rag_stages.evidence_quality import EvidenceAssessment, MissingItem, _rank_score
from backend.app.services.rag_stages.trace import StageTrace
from backend.app.services.retrieval_service import RetrievalService

logger = logging.getLogger(__name__)

MAX_CORRECTIVE_QUERIES = 3

_TERM = re.compile(r"[A-Za-z0-9_/][A-Za-z0-9_/-]*")
# Question and filler words dropped from a keyword variant. Identifier-like words ("table", "transaction") stay.
_FILLER = {
    "what", "is", "the", "a", "an", "how", "to", "in", "of", "and", "for", "with", "does", "do", "explain",
    "describe", "can", "you", "tell", "me", "about", "which", "are", "why", "where", "when", "by", "from", "on",
    "at", "as", "into", "onto", "should", "would", "could", "been", "being", "have", "has", "had", "it", "its",
    "this", "that", "these", "those", "or", "be", "will", "may", "might", "must", "if", "then", "there", "your",
    "our", "we", "not", "also", "any", "all", "such", "per", "via", "using", "use", "used", "through", "was",
    "were", "done", "sap",
}


def _chunk_key(passage: Dict[str, Any]) -> str:
    return str(passage.get("chunk_id") or passage.get("id") or (passage.get("chunk_text") or "")[:160])


def _query_key(text: str) -> str:
    """The query as hybrid_search sees it (RetrievalService.preprocess_query collapses runs of spaces and tabs and
    strips the ends; its result is the retrieval cache key), further ignoring case and line breaks. Two queries
    with the same key retrieve the same passages."""
    return " ".join(RetrievalService.preprocess_query(text or "").split()).lower()


def keyword_variant(text: str) -> str:
    """The content terms of `text` joined by spaces: question and filler words removed, order and case kept,
    duplicates dropped (case-insensitively), followed by the SAP module names detected in `text` that are not
    already one of the terms. "" when nothing is left. A different query from the question that names the same
    things, so a lexical or embedding match can surface passages the full sentence missed."""
    terms: List[str] = []
    seen: Set[str] = set()
    for token in _TERM.findall(text or ""):
        key = token.lower()
        if len(token) < 2 or key in _FILLER or key in seen:
            continue
        seen.add(key)
        terms.append(token)
    for module in context_packing_service.detect_modules(text or ""):
        if module.lower() not in seen:
            seen.add(module.lower())
            terms.append(module)
    return " ".join(terms)


def corrective_plan(
    query: str, missing: List[MissingItem], max_queries: int = MAX_CORRECTIVE_QUERIES, *,
    first_round: Iterable[str] = (), weak_confidence: bool = False, intent: Optional[BusinessIntent] = None,
) -> List[Tuple[str, str]]:
    """(follow-up query, question part it answers) pairs, most useful first; see corrective_queries. The part is
    the uncovered part's own text for a part-specific follow-up, otherwise the question."""
    if max_queries <= 0:
        return []
    asked = " ".join((query or "").split())
    plan: List[Tuple[str, str]] = []
    seen: Set[str] = {_query_key(asked)} | {_query_key(issued) for issued in first_round or ()}

    def add(candidate: str, part: str) -> None:
        candidate = " ".join((candidate or "").split())
        if candidate and _query_key(candidate) not in seen:
            seen.add(_query_key(candidate))
            plan.append((candidate, part))

    for item in missing or []:
        if item.kind in ("identifier", "module") and item.value:
            add(f"{item.value} {asked}", query)
    for item in missing or []:
        if item.kind == "aspect" and item.value:
            add(keyword_variant(item.value), item.value)
    if weak_confidence:
        if intent and (variant := keyword_variant(asked)):
            add(focused_query(variant, intent), query)
        add(keyword_variant(asked), query)
    return plan[:max_queries]


def corrective_queries(
    query: str, missing: List[MissingItem], max_queries: int = MAX_CORRECTIVE_QUERIES, *,
    first_round: Iterable[str] = (), weak_confidence: bool = False, intent: Optional[BusinessIntent] = None,
) -> List[str]:
    """Follow-up queries, most useful first: each missing identifier or module joined to the question, then the
    keyword_variant of each uncovered question part, then, when `weak_confidence`, the keyword_variant of the
    question. Never equal to `query` or to any query in `first_round` (the queries the first retrieval already
    issued: the question and each question part's text), compared as hybrid_search compares them (_query_key):
    such a follow-up would retrieve exactly what the first round did and could never add evidence. No repeats, at
    most max_queries."""
    return [q for q, _part in corrective_plan(
        query, missing, max_queries, first_round=first_round, weak_confidence=weak_confidence, intent=intent)]


def merge_passages(existing: List[Dict[str, Any]], found: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Merge by chunk, keeping the higher rank score. A replaced passage keeps the question part the first
    retrieval gave it, so per-part coverage counts never move from one part to another."""
    merged: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for passage in existing or []:
        key = _chunk_key(passage)
        if key not in merged:
            order.append(key)
        merged[key] = passage
    for passage in found or []:
        key = _chunk_key(passage)
        prior = merged.get(key)
        if prior is None:
            order.append(key)
            merged[key] = passage
        elif _rank_score(passage) > _rank_score(prior):
            if prior.get("question_aspect") is not None:
                passage["question_aspect"] = prior["question_aspect"]
            merged[key] = passage
    return [merged[key] for key in order]


def run_corrective_round(
    retrieve: Callable[..., List[Dict[str, Any]]],
    rerank: Callable[..., Any],
    db: Any,
    query: str,
    assessment: EvidenceAssessment,
    passages: List[Dict[str, Any]],
    allowed_groups: Optional[Any],
    trace: StageTrace,
    *,
    max_queries: int = MAX_CORRECTIVE_QUERIES,
    queried: Optional[Set[str]] = None,
    first_round: Iterable[str] = (),
    weak_confidence: bool = False,
    part_scores: Optional[Dict[str, float]] = None,
    intent: Optional[BusinessIntent] = None,
) -> List[Dict[str, Any]]:
    """One follow-up round. Returns `passages` merged with whatever the follow-up queries found, each new
    passage tagged corrective=True and with the question part it answers (the part's own text for an
    uncovered-part query, otherwise the question). `queried` collects the queries already used, so a later
    round never repeats one; `first_round` lists the queries the first retrieval issued, which are never
    repeated either (corrective_queries); `weak_confidence` also allows the question's keyword variant. Each
    follow-up is reranked against the ORIGINAL question (the part's own text for an uncovered-part follow-up; the
    candidates' retrieval scores, which rerank_kb builds on, still come from the follow-up query), and
    the best reranker score per question part is recorded in `part_scores` (keyed by the part's text, or by
    `query` for a follow-up that answers the question). Each query runs inside its own optional "corrective" stage and only
    while the optional-stage budget lasts. A failing query is skipped: this stage only ever adds evidence.
    Hard deadline (rag_stages/deadline.py): the retrieval and the rerank of each query run in a worker and get only
    the budget that is left; the retrieval uses the worker's own database session, never `db` (the request
    session, kept in the signature for the callers). A query still running at the deadline is abandoned (its late
    result is never merged), and so is the round when no worker slot is free; the passages found so far are kept."""
    queried = queried if queried is not None else set()
    found: List[Dict[str, Any]] = []
    plan = corrective_plan(
        query, assessment.missing, max_queries, first_round=first_round, weak_confidence=weak_confidence, intent=intent)
    for follow_up, part in plan:
        if follow_up in queried:
            continue
        if not trace.optional_budget_left():
            break
        # Each query is its own optional stage, so the shared time budget can stop a round partway.
        with trace.stage("corrective", optional=True):
            step = deadline.run_optional_retrieval(
                retrieve, rerank, follow_up, trace,
                top_k=settings.TOP_K, allowed_groups=allowed_groups, top_n=settings.RERANK_TOP_K,
                rerank_query=part,
            )
        if step.issued:
            queried.add(follow_up)
        if step.ranked is not None and part_scores is not None:
            part_scores[part] = max(part_scores.get(part, 0.0), float(step.score))
        for item in step.ranked or []:
            item["question_aspect"] = part
            item["corrective"] = True
            found.append(item)
        if step.stop:
            break
    return merge_passages(passages, found)
