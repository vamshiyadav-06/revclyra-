from backend.app.services.query_terms import BASE_STOP_WORDS, contains_exact_word
from backend.app.services.sap_technical_patterns import (
    SAP_MODULE_PATTERNS,
    detect_sap_modules,
    extract_sap_identifiers,
)
import re
import logging
from typing import List, Dict, Any, Set, Optional
from backend.app.config import settings
from backend.app.retrieval.source_registry import hostname_matches
from backend.app.schemas.grounded_generation import PackedChunk, ContextPackingResult

logger = logging.getLogger(__name__)

STOP_WORDS = set(BASE_STOP_WORDS)  # shared base set (services/query_terms.py)

# Module detection regex and keywords (single source of truth in sap_technical_patterns)
MODULE_PATTERNS = SAP_MODULE_PATTERNS

# Document tier definitions and mapping
from backend.app.corpus.tier_definitions import DOCUMENT_TIER_MAPPING

TIER_RANK_PREFERENCE = {
    "official_sap": 0,
    "sap_partner_or_book": 1,
    "book": 1,
    "official-sap-domain": 2,
    "official_sap_domain": 2,
    "self_authored": 3,
    "unreviewed": 3,
    "forum": 4
}


class ContextPackingService:
    """
    Step 2 Context Packing Service with User Corrections:
    - Ranks by relevance * configurable tier weight (not tier first)
    - Deduplicates near-identical chunks keeping highest-tier copy
    - Scales token budget dynamically with detected question modules (base + per-module)
    - Splits web tier into official-sap-domain vs forum
    - Implements optional sentence-level compression behind config flag
    - Identifies uncovered modules for partial answer generation
    """

    def __init__(self):
        # Read straight from settings: getattr fallbacks here (0.45, 3500) never fired and disagreed with
        # the real defaults in config.py (0.6761, 3000) (audit API-15).
        self.calibrated_threshold = settings.RETRIEVAL_CALIBRATED_THRESHOLD
        self.base_budget = settings.CONTEXT_BASE_TOKEN_BUDGET
        self.per_module_budget = settings.CONTEXT_PER_MODULE_TOKEN_BUDGET
        self.max_token_limit = settings.CONTEXT_PACKING_TOKEN_LIMIT
        self.dedupe_threshold = settings.DEDUPE_SIMILARITY_THRESHOLD

    @staticmethod
    def detect_modules(text: str) -> List[str]:
        """Detects SAP modules mentioned in query or chunk text."""
        return detect_sap_modules(text)

    def infer_chunk_tier(self, chunk: Dict[str, Any]) -> str:
        """
        Determines the authority tier of a chunk:
        - official_sap
        - sap_partner_or_book (alias: book)
        - official-sap-domain (help.sap.com, learning.sap.com, support.sap.com)
        - forum (community.sap.com, blogs.sap.com)
        - self_authored
        """
        url = (chunk.get("url") or "").lower()
        source_type = chunk.get("source_type") or ""

        # Web tier classification
        if source_type == "web" or url.startswith("http"):
            sap_documentation = hostname_matches(url, "sap.com") and "/documentation" in url
            if any(hostname_matches(url, dom) for dom in ["help.sap.com", "learning.sap.com", "support.sap.com"]) or sap_documentation:
                return "official-sap-domain"
            return "forum"

        doc_name = (chunk.get("document_name") or chunk.get("source") or "").strip()
        tier_field = chunk.get("source_tier") or chunk.get("provenance_tier") or chunk.get("tier") or chunk.get("authority_tier_name")
        if tier_field in TIER_RANK_PREFERENCE:
            return tier_field

        # Canonical lookup from DOCUMENT_TIER_MAPPING if available
        if doc_name in DOCUMENT_TIER_MAPPING:
            canonical_tier = DOCUMENT_TIER_MAPPING[doc_name]["tier"]
            # Map canonical "sap_partner_or_book" to "book" alias for backward compatibility if needed
            return canonical_tier

        # Case-insensitive filename matching for canonical mapping
        for known_doc, meta in DOCUMENT_TIER_MAPPING.items():
            if known_doc.lower() == doc_name.lower():
                return meta["tier"]

        # AI-written, summary, cookbook, or Q-bank files MUST be self_authored
        if any(term in doc_name.lower() for term in [
            "100 ans", "ai architect", "q bank", "cookbook", "handbook", "guide",
            "synthetic", "self", "custom", "test_doc", "reversal process"
        ]):
            return "self_authored"

        # Published books
        if any(b in doc_name.lower() for b in ["press book", "e_book", "catalog"]):
            return "sap_partner_or_book"

        # Official SAP courseware and product manuals
        if any(sap_term in doc_name.lower() for sap_term in [
            "ac240", "br234", "pdfdownload", "device_as_a_service",
            "sap cc.pdf", "sap ci", "mg.pdf", "simpl_op"
        ]):
            return "official_sap"

        return "self_authored"

    def get_tier_weight(self, tier: str) -> float:
        """Retrieves configurable tier multiplier weight."""
        if tier == "official_sap":
            return getattr(settings, "TIER_WEIGHT_OFFICIAL_SAP", 1.0)
        elif tier in ("sap_partner_or_book", "book"):
            return getattr(settings, "TIER_WEIGHT_BOOK", 0.85)
        elif tier in ("official-sap-domain", "official_sap_domain"):
            return getattr(settings, "TIER_WEIGHT_OFFICIAL_WEB", 0.80)
        elif tier == "forum":
            return getattr(settings, "TIER_WEIGHT_FORUM_WEB", 0.50)
        elif tier == "unreviewed":
            return getattr(settings, "TIER_WEIGHT_UNREVIEWED", 0.60)
        elif tier == "self_authored":
            return getattr(settings, "TIER_WEIGHT_SELF_AUTHORED", 0.60)
        return getattr(settings, "TIER_WEIGHT_SELF_AUTHORED", 0.60)

    def infer_chunk_module(self, chunk: Dict[str, Any]) -> str:
        """Determines primary SAP module for a chunk."""
        if chunk.get("module") and chunk["module"] in MODULE_PATTERNS:
            return chunk["module"]

        doc_name = (chunk.get("document_name") or chunk.get("source") or "").strip()
        text = chunk.get("chunk_text") or chunk.get("text") or ""

        doc_mods = self.detect_modules(doc_name)
        if doc_mods:
            return doc_mods[0]

        content_mods = self.detect_modules(text)
        if content_mods:
            return content_mods[0]

        return "General"

    @staticmethod
    def _token_set(text: str) -> Set[str]:
        words = re.findall(r"\b[a-zA-Z0-9_\-]+\b", text.lower())
        return {w for w in words if w not in STOP_WORDS and len(w) > 2}

    def _is_near_duplicate(self, text_a: str, text_b: str) -> bool:
        """Calculates Jaccard token overlap between two texts, preserving chunks with distinct SAP identifiers."""
        ids_a = set(extract_sap_identifiers(text_a))
        ids_b = set(extract_sap_identifiers(text_b))
        if ids_a != ids_b and (ids_a - ids_b or ids_b - ids_a):
            return False
        set_a = self._token_set(text_a) | ids_a
        set_b = self._token_set(text_b) | ids_b
        if not set_a or not set_b:
            return False
        inter = len(set_a.intersection(set_b))
        union = len(set_a.union(set_b))
        return (inter / float(union)) >= self.dedupe_threshold if union > 0 else False

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        words = text.split()
        return max(1, int(len(words) * 1.33))

    def _compress_sentences(self, text: str) -> str:
        """Optional sentence-level compression pruning low-value boilerplate."""
        if not getattr(settings, "ENABLE_SENTENCE_COMPRESSION", False):
            return text

        boilerplate_patterns = [
            r"all rights reserved",
            r"confidential and proprietary",
            r"for more information visit",
            r"page\s+\d+\s+of\s+\d+",
            r"printed in germany",
            r"sap se or an sap affiliate"
        ]
        sentences = re.split(r"(?<=[.!?])\s+", text)
        filtered = []
        for s in sentences:
            s_clean = s.strip()
            if not s_clean:
                continue
            s_lower = s_clean.lower()
            if any(re.search(bp, s_lower) for bp in boilerplate_patterns):
                continue
            filtered.append(s_clean)
        return " ".join(filtered) if filtered else text

    def compute_dynamic_budget(self, detected_modules: List[str]) -> int:
        """Scales token budget dynamically: base + per-module budget."""
        budget = self.base_budget + len(detected_modules) * self.per_module_budget
        return min(budget, self.max_token_limit)

    def pack_context(
        self,
        query: str,
        retrieved_chunks: List[Dict[str, Any]],
        token_limit: Optional[int] = None
    ) -> ContextPackingResult:
        """
        Packs retrieved chunks with all requested corrections:
        1. Ranks by relevance x configurable tier weight (not tier first).
        2. Deduplication keeps the highest-tier copy.
        3. Scales budget dynamically with detected modules.
        4. Identifies covered vs uncovered modules for partial answers with gaps.
        """
        detected_modules = self.detect_modules(query)
        dynamic_budget = token_limit or self.compute_dynamic_budget(detected_modules)

        if not retrieved_chunks:
            return ContextPackingResult(
                packed_chunks=[],
                packed_text="",
                detected_question_modules=detected_modules,
                covered_question_modules=[],
                uncovered_question_modules=detected_modules,
                is_insufficient=True,
                top_score=0.0,
                closest_sources=[],
                total_estimated_tokens=0,
                token_budget=dynamic_budget
            )

        def _chunk_score(c: Dict[str, Any]) -> float:
            if c.get("rerank_score") is not None:
                return float(c["rerank_score"])
            return float(c.get("score") or c.get("similarity") or 0.0)

        # 1. Top relevance score check
        top_score = max(
            [_chunk_score(c) for c in retrieved_chunks],
            default=0.0
        )

        closest_sources = [
            {
                "chunk_id": str(c.get("chunk_id") or c.get("id") or ""),
                "document_id": c.get("document_id"),
                "document_name": c.get("document_name") or c.get("source") or "Document",
                "sap_release": c.get("sap_release"),
                "source_type": c.get("source_type") or "knowledge_base",
                "page_number": int(c.get("page_number") or c.get("page") or 1),
                "score": _chunk_score(c),
                "tier": self.infer_chunk_tier(c),
                "module": self.infer_chunk_module(c)
            }
            for c in retrieved_chunks[:5]
        ]

        if top_score < self.calibrated_threshold:
            logger.info(f"Top score {top_score:.3f} below threshold {self.calibrated_threshold:.3f}.")
            return ContextPackingResult(
                packed_chunks=[],
                packed_text="",
                detected_question_modules=detected_modules,
                covered_question_modules=[],
                uncovered_question_modules=detected_modules,
                is_insufficient=True,
                top_score=top_score,
                closest_sources=closest_sources,
                total_estimated_tokens=0,
                token_budget=dynamic_budget
            )

        # 2. Enrich candidate chunks with tier weights and final rank score
        candidates: List[PackedChunk] = []
        for c in retrieved_chunks:
            cid = str(c.get("chunk_id") or c.get("id") or "")
            tier = self.infer_chunk_tier(c)
            mod = self.infer_chunk_module(c)
            src = (c.get("document_name") or c.get("source") or "Document").strip()
            page = int(c.get("page_number") or c.get("page") or 1)
            raw_text = (c.get("chunk_text") or c.get("text") or "").strip()
            compressed_text = self._compress_sentences(raw_text)
            relevance_score = _chunk_score(c)
            weight = self.get_tier_weight(tier)
            final_score = relevance_score * weight

            candidates.append(
                PackedChunk(
                    chunk_id=cid,
                    tier=tier,
                    module=mod,
                    source=src,
                    page=page,
                    text=compressed_text,
                    score=relevance_score,
                    tier_weight=weight,
                    final_rank_score=final_score,
                    document_id=str(c["document_id"]) if c.get("document_id") is not None else None,
                    sap_release=c.get("sap_release"),
                    source_type=c.get("source_type") or "knowledge_base",
                    object_type=c.get("object_type"),
                )
            )

        # 3. Deduplication: when near-duplicates occur, KEEP HIGHEST-TIER COPY
        # Sort candidates primarily by tier preference ascending (highest authority first), then score descending
        tier_sorted = sorted(
            candidates,
            key=lambda x: (TIER_RANK_PREFERENCE.get(x.tier, 99), -x.score)
        )
        deduped: List[PackedChunk] = []
        for cand in tier_sorted:
            # Check if near-duplicate exists in already accepted deduped list
            dup_found = False
            for existing in deduped:
                if cand.sap_release and existing.sap_release and cand.sap_release != existing.sap_release:
                    continue
                if self._is_near_duplicate(cand.text, existing.text):
                    dup_found = True
                    break
            if not dup_found:
                deduped.append(cand)

        # 4. Rank by relevance * configurable tier weight (final_rank_score descending)
        ranked = sorted(deduped, key=lambda x: x.final_rank_score, reverse=True)

        # 5. Module and identifier guarantee: prioritize at least one chunk per detected module
        # and chunks matching requested SAP technical identifiers before general ranked chunks.
        selected_chunks: List[PackedChunk] = []
        selected_ids: Set[int] = set()
        query_tech_ids = set(extract_sap_identifiers(query))

        for q_mod in detected_modules:
            best_mod_cand = next(
                (item for item in ranked if item.module == q_mod and id(item) not in selected_ids),
                None
            )
            if best_mod_cand:
                selected_chunks.append(best_mod_cand)
                selected_ids.add(id(best_mod_cand))

        if query_tech_ids:
            for item in ranked:
                if id(item) in selected_ids:
                    continue
                text_lower = item.text.lower()
                if any(contains_exact_word(text_lower, tid) for tid in query_tech_ids):
                    selected_chunks.append(item)
                    selected_ids.add(id(item))

        for item in ranked:
            if id(item) not in selected_ids:
                selected_chunks.append(item)
                selected_ids.add(id(item))

        # 6. Fit within dynamic token budget; skip oversized chunks instead of aborting so smaller relevant chunks fit.
        packed_list: List[PackedChunk] = []
        packed_blocks: List[str] = []
        current_tokens = 0
        covered_mods: Set[str] = set()

        for chunk_item in selected_chunks:
            block = chunk_item.format_chunk()
            block_tokens = self._estimate_tokens(block)
            if current_tokens + block_tokens > dynamic_budget and packed_list:
                continue
            packed_list.append(chunk_item)
            packed_blocks.append(block)
            current_tokens += block_tokens
            if chunk_item.module in detected_modules:
                covered_mods.add(chunk_item.module)

        packed_text = "\n\n".join(packed_blocks)
        uncovered_mods = [m for m in detected_modules if m not in covered_mods]

        return ContextPackingResult(
            packed_chunks=packed_list,
            packed_text=packed_text,
            detected_question_modules=detected_modules,
            covered_question_modules=list(covered_mods),
            uncovered_question_modules=uncovered_mods,
            is_insufficient=False,
            top_score=top_score,
            closest_sources=closest_sources,
            total_estimated_tokens=current_tokens,
            token_budget=dynamic_budget
        )


context_packing_service = ContextPackingService()
