"""
Evidence quality stage: one pass over the retrieved passages before generation.

It drops near-duplicate passages (keeping the higher-scored one), down-ranks (never drops) passages that name a
different SAP release than the question, and reports what the evidence does not cover. `sufficient` is exactly
today's confidence signals plus "every question part has a passage"; identifier, module and release gaps are
advisory only, so this stage can never make the pipeline stricter than it already is.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Set

from backend.app.config import settings
from backend.app.services.retrieval_thresholds import retrieval_threshold
from backend.app.services.context_packing_service import ContextPackingService, context_packing_service
from backend.app.services.sap_identifier_validator import passage_text
from backend.app.services.sap_release import extract_releases
from backend.app.services.sap_technical_patterns import (
    extract_query_sap_identifiers,
    is_boilerplate_only_chunk,
    is_evaluation_question_chunk,
    is_index_or_toc_chunk,
)

RELEASE_CONFLICT_PENALTY = 0.85


@dataclass
class MissingItem:
    kind: str    # "aspect" | "identifier" | "module"
    value: str


@dataclass
class EvidenceAssessment:
    passages: List[Dict[str, Any]]
    sufficient: bool
    missing: List[MissingItem] = field(default_factory=list)
    release_conflicts: List[str] = field(default_factory=list)
    duplicates_removed: int = 0


# The release vocabulary lives in sap_release (shared with the ingestion-time detector); kept under the old name.
_releases = extract_releases


def _rank_score(passage: Dict[str, Any]) -> float:
    try:
        return float(passage.get("rerank_score", passage.get("score", 0.0)) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _dedupe(passages: List[Dict[str, Any]], packer: ContextPackingService) -> List[Dict[str, Any]]:
    """Drop near-duplicates, keeping the higher-scored one, and return the survivors in their INPUT order.

    A passage is dropped only when it nearly repeats a higher-scored kept passage of the SAME question aspect
    and does not carry a distinct SAP release.
    """
    kept_entries: Dict[Any, List[tuple]] = {}
    dropped: Set[int] = set()
    for index in sorted(range(len(passages)), key=lambda i: _rank_score(passages[i]), reverse=True):
        passage = passages[index]
        text = passage_text(passage)
        rel = passage.get("sap_release")
        group = kept_entries.setdefault(passage.get("question_aspect"), [])
        if text and any(
            packer._is_near_duplicate(text, other_text)
            and not (rel and other_rel and rel != other_rel)
            for other_text, other_rel in group
        ):
            dropped.add(index)
            continue
        group.append((text, rel))
    return [p for i, p in enumerate(passages) if i not in dropped]


def assess_evidence(
    query: str,
    passages: List[Dict[str, Any]],
    aspect_results: List[Dict[str, Any]],
    confidence_data: Dict[str, Any],
) -> EvidenceAssessment:
    packer = context_packing_service
    rows = [dict(p) for p in passages or []]
    deduped = _dedupe(rows, packer)
    duplicates_removed = len(rows) - len(deduped)

    query_releases = _releases(query)
    release_conflicts: List[str] = []
    if query_releases:
        for passage in deduped:
            # The document's stored release (set at ingestion) beats whatever the passage text happens to mention.
            stored_release = passage.get("sap_release")
            passage_releases = {stored_release} if stored_release else _releases(passage_text(passage))
            if passage_releases and not (passage_releases & query_releases):
                if not passage.get("release_conflict"):
                    # Assessing the same passages again (corrective retrieval) must not penalise twice.
                    passage["rerank_score"] = _rank_score(passage) * RELEASE_CONFLICT_PENALTY
                passage["release_conflict"] = True
                release_conflicts.append(str(passage.get("chunk_id", "")))

    # The reranker's order stands unless a release penalty is in play (then penalised passages sink).
    ordered = sorted(deduped, key=_rank_score, reverse=True) if release_conflicts else deduped

    missing: List[MissingItem] = [
        MissingItem("aspect", str(row.get("aspect", "")))
        for row in aspect_results or []
        if int(row.get("evidence_count", 0) or 0) <= 0
    ]
    corpus = " ".join(passage_text(p) for p in ordered)
    auth_corpus = " ".join(
        passage_text(p) for p in ordered
        if not is_evaluation_question_chunk(passage_text(p), str(p.get("document_name") or ""))
        and not is_boilerplate_only_chunk(passage_text(p))
        and not is_index_or_toc_chunk(passage_text(p))
    )
    auth_corpus_lower = auth_corpus.lower()
    for ident in extract_query_sap_identifiers(query or ""):
        if not re.search(r"(?<![a-z0-9_])" + re.escape(ident) + r"(?![a-z0-9_])", auth_corpus_lower):
            shown = re.search(re.escape(ident), query, re.IGNORECASE)
            missing.append(MissingItem("identifier", shown.group(0) if shown else ident))
    corpus_modules = set(packer.detect_modules(corpus))
    for module in packer.detect_modules(query or ""):
        if module not in corpus_modules:
            missing.append(MissingItem("module", module))

    sufficient = (
        not bool(confidence_data.get("should_trigger_tavily"))
        and float(confidence_data.get("confidence", 0.0)) >= retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD")
        and all(int(row.get("evidence_count", 0) or 0) > 0 for row in aspect_results or [])
    )
    return EvidenceAssessment(
        passages=ordered,
        sufficient=sufficient,
        missing=missing,
        release_conflicts=release_conflicts,
        duplicates_removed=duplicates_removed,
    )
