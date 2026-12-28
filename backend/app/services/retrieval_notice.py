"""
The label on an answer whose sources were found by keyword search alone.

Chat searches inside retrieval_service.lexical_fallback_on_embedding_error: when the embedding model fails (a
crash, an overload that outlasts the retry, a timeout), the question is still answered from keyword (BM25) and
SAP-identifier search instead of failing. Such an answer may miss related passages, so it never passes as an
ordinary one: the user sees a note under it, an admin sees the search mode, and a "verified" status is lowered
to "partial".
"""

from typing import Any, Dict, Optional

from backend.app.services.retrieval_service import RetrievalModeTracker

DEGRADED_RETRIEVAL_NOTICE = (
    "_Semantic search was unavailable for this answer, so its sources were found by keyword search only and "
    "related passages may be missing. Ask again later for a full search._"
)
# Answers without sources (errors, refusals) get no note. The fixed texts are compared exactly elsewhere.
_NO_NOTICE_SOURCE_TYPES = {"unavailable", "error", "refusal", "interrupted"}


def _fixed_answers() -> set:
    from backend.app.services.llm_service import UNAVAILABLE_RESPONSE
    from backend.app.services.rag_service import ALL_METHODS_UNAVAILABLE_RESPONSE
    return {UNAVAILABLE_RESPONSE, ALL_METHODS_UNAVAILABLE_RESPONSE}


def label_degraded_result(result: Dict[str, Any], tracker: Optional[RetrievalModeTracker]) -> Dict[str, Any]:
    """Marks `result` (a pipeline result or a done event) in place when any of its searches was keyword-only."""
    if tracker is None or not tracker.degraded or not isinstance(result, dict):
        return result
    result["retrieval_mode"] = tracker.to_dict()  # admin-only: not in the public allowlist (public_payload.py)
    if result.get("verification_status") == "verified":
        result["verification_status"] = "partial"
    answer = result.get("answer") or ""
    if (result.get("verification_status") == "unavailable" or result.get("source_type") in _NO_NOTICE_SOURCE_TYPES
            or not answer.strip() or DEGRADED_RETRIEVAL_NOTICE in answer):
        return result
    from backend.app.services.evidence_markers import strip_markers
    if strip_markers(answer).strip() in _fixed_answers():
        return result
    result["answer"] = answer.rstrip() + "\n\n" + DEGRADED_RETRIEVAL_NOTICE
    return result
