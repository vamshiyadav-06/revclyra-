"""
Evidence policy shared pieces (stages G and H; flag THIN_EVIDENCE_POLICY_ENABLED, name kept for history).

Since the claim-based policy (spec 2026-11-16 section 1, rag_stages/claim_policy.py) every non-exempt Scholar request
is generated and finalized strictly; with no usable passage, web result or comparator winner it abstains before any
model call, and after generation the final verification decides between the full answer, a trimmed partial answer
and the abstain. This module holds the abstain reply, the free source types, the (empty) route exemption and
`usable_passages`. `is_thin` (insufficient assessment and nothing else to rest on) is only an admin trace note now;
it no longer gates the policy.
"""

from typing import Any, Dict, List, Optional

from backend.app.services.query_router import QueryRoute
from backend.app.core.product_identity import PRODUCT

INSUFFICIENT_SOURCE_TYPE = "insufficient_evidence"
# Answers that cost no tokens and show no savings figures: a declined question and an abstain.
FREE_SOURCE_TYPES = frozenset({"refusal", INSUFFICIENT_SOURCE_TYPE, "product_profile"})

INSUFFICIENT_EVIDENCE_RESPONSE = (
    f"I could not find enough information in the approved SAP sources available to {PRODUCT['name']} to answer this "
    "question reliably, so I will not guess. Please rephrase it with more detail (for example the SAP component, "
    "business process or release you mean), or check the official SAP documentation."
)


# The last step of RAG -> web -> LLM: no knowledge-base, attached or approved web source supported the question, so
# the answer is the model's own knowledge. It is billed like any generated answer (not in FREE_SOURCE_TYPES).
LLM_KNOWLEDGE_SOURCE_TYPE = "llm_knowledge"
UNSUPPORTED_ANSWER_NOTICE = (
    "Note: no supporting source was found in the knowledge base or the approved SAP web sources for this question. "
    "This answer is based on the model's general SAP BRIM knowledge and has not been checked against a source, "
    "so please verify it before relying on it."
)


def exempt_from_thin_policy(route: Optional[QueryRoute], technical_route: Optional[QueryRoute] = None) -> bool:
    """No route is exempted here any more (spec 2026-11-16 section 1): SIMPLE_SAP questions and mixed messages whose
    technical part is SIMPLE_SAP used to be. Inside the Scholar pipeline the policy's exemptions are attachments
    (including the chat's latest earlier attachment, which api/messages.py re-sends with later questions in the
    same chat) and conversation memory, which the caller checks because the answer rests on them.
    Not every request reaches the pipeline, though: with SIMPLE_SAP_FAST_PATH_ENABLED on, the router-off Path B
    (ADAPTIVE_RAG_ROUTER_ENABLED off) and the mixed (emotional + technical) simple-SAP fast path still give the
    retrieval-free direct reply, unverified and billed, with the policy on (by spec: "Router off: unchanged", and
    the mixed fast path is a non-goal). Kept as the single place for a route exemption."""
    return False


def is_thin(
    assessment_sufficient: bool, has_attachments: bool, web_has_evidence: bool, comparator_has_winner: bool,
    *, has_memory: bool = False,
) -> bool:
    """True only when the assessment is insufficient and no attachment, web result, comparator winner or
    conversation memory exists. Memory (the earlier turns a MIXED memory question loads as historical_memory) is
    treated like an attachment: the answer rests on it, so such a request is never strict and never abstained."""
    return not (
        assessment_sufficient or has_attachments or web_has_evidence or comparator_has_winner or has_memory
    )


def usable_passages(passages: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """The passages an answer can rest on: retrieval-gap markers (non-citable placeholders) are dropped."""
    return [
        p for p in passages or []
        if not (p.get("retrieval_gap") or p.get("source_type") == "retrieval_gap")
    ]
