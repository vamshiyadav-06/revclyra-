from backend.app.services.sap_technical_patterns import (
    extract_query_sap_identifiers,
    extract_sap_identifiers,
    is_boilerplate_only_chunk,
    is_evaluation_question_chunk,
    is_index_or_toc_chunk,
)
import re
import logging
from typing import List, Dict, Any, Optional
from backend.app.config import settings
from backend.app.services.retrieval_thresholds import retrieval_threshold
from backend.app.services.query_terms import BASE_STOP_WORDS, contains_exact_word, query_tokens

logger = logging.getLogger(__name__)

# Stop words for query token analysis
STOP_WORDS = set(BASE_STOP_WORDS)  # shared base set (services/query_terms.py)

# Known SAP technical patterns


class EvidenceSelectionService:
    """
    Unified Evidence Selection Service for SAP BRIM Knowledge Assistant.
    
    Responsibilities:
    1. Multi-signal Internal Evidence Confidence Assessment:
       - Cross-encoder / reranking relevance
       - Question coverage & technical identifier matching
       - Component alignment & source authority
       - Consistency and factual sufficiency
       - Decision rule: Triggers Tavily if confidence < INTERNAL_EVIDENCE_THRESHOLD (0.70)
    2. Unified normalization of internal and external candidate passages.
    3. Evaluation of internal-only, external-only, and combined evidence sets.
    4. Selection of the strongest sufficient evidence set passed to answer generation.
    """

    @property
    def internal_threshold(self) -> float:
        # Resolved per call: the effective value depends on the active embedding profile.
        return retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD")

    @staticmethod
    def _extract_query_tokens(query: str) -> List[str]:
        return query_tokens(query)

    @staticmethod
    def _extract_technical_identifiers(text: str) -> List[str]:
        """Extracts candidate SAP T-codes, table names, and technical identifiers."""
        return extract_sap_identifiers(text)

    def compute_internal_confidence(
        self,
        query: str,
        kb_chunks: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """
        Assesses internal retrieval evidence confidence using a calibrated multi-signal rubric:
        - Signal 1: Top chunk rerank / relevance score (0.35 weight)
        - Signal 2: Question query-term coverage (0.25 weight)
        - Signal 3: SAP Technical identifier match (0.20 weight)
        - Signal 4: Component / BRIM domain alignment (0.10 weight)
        - Signal 5: Evidence consistency across top passages (0.10 weight)
        """
        if not kb_chunks:
            return {
                "confidence": 0.0,
                "should_trigger_tavily": True,
                "signals": {
                    "top_relevance": 0.0,
                    "term_coverage": 0.0,
                    "technical_id_match": 0.0,
                    "domain_alignment": 0.0,
                    "consistency": 0.0
                },
                "reason": "No internal documents retrieved."
            }

        query_tokens = self._extract_query_tokens(query)
        query_tech_ids = extract_query_sap_identifiers(query)

        # 1. Top chunk relevance (top rerank / similarity score)
        scores = [float(c.get("rerank_score", c.get("score", 0.0))) for c in kb_chunks]
        top_relevance = max(scores) if scores else 0.0
        avg_relevance = sum(scores[:3]) / min(len(scores), 3) if scores else 0.0
        relevance_signal = 0.7 * top_relevance + 0.3 * avg_relevance

        # 2. Term coverage across combined top non-boilerplate/non-eval chunks (exact-word matching)
        eval_window = max(4, min(len(kb_chunks), len(query_tech_ids) * 2)) if query_tech_ids else 4
        authoritative_chunks = [
            c for c in kb_chunks[:eval_window]
            if not is_evaluation_question_chunk(c.get("chunk_text") or "", c.get("document_name") or "")
            and not is_boilerplate_only_chunk(c.get("chunk_text") or "")
            and not is_index_or_toc_chunk(c.get("chunk_text") or "")
        ]
        eval_chunks = authoritative_chunks or kb_chunks[:eval_window]
        combined_text = " ".join((c.get("chunk_text") or "").lower() for c in eval_chunks)
        if query_tokens:
            matched_terms = sum(1 for t in query_tokens if contains_exact_word(combined_text, t))
            term_coverage = matched_terms / len(query_tokens)
        else:
            term_coverage = 1.0

        # 3. Exact matching of requested SAP technical identifiers in authoritative chunks
        missing_authoritative_ids: List[str] = []
        if query_tech_ids:
            for tid in query_tech_ids:
                if not any(
                    contains_exact_word((c.get("chunk_text") or "").lower(), tid)
                    for c in authoritative_chunks
                ):
                    missing_authoritative_ids.append(tid)
            matched_tech = len(query_tech_ids) - len(missing_authoritative_ids)
            tech_match_signal = matched_tech / len(query_tech_ids)
        else:
            # If query does not specify technical IDs, scale signal with question term coverage
            tech_match_signal = min(1.0, term_coverage)

        # 4. BRIM Component Alignment (exact-word matching on normalized filename/section)
        aligned_chunks = 0
        domain_terms = ("brim", "som", "cc", "ci", "fica", "fi-ca", "invoicing", "charging", "s4", "s/4", "billing")
        for c in kb_chunks[:4]:
            doc_norm = (c.get("document_name") or "").lower().replace("_", " ")
            sec_norm = (c.get("section") or "").lower().replace("_", " ")
            if any(
                contains_exact_word(doc_norm, term) or contains_exact_word(sec_norm, term)
                for term in domain_terms
            ):
                aligned_chunks += 1
        domain_alignment_signal = aligned_chunks / min(len(kb_chunks), 4)

        # 5. Distinct Product / Entity Validation
        # If user is asking about distinct cloud products (e.g. Ariba, Concur, SuccessFactors, BTP, Fieldglass)
        # verify that the internal knowledge base chunks actually cover that product
        SAP_DISTINCT_PRODUCTS = {
            "ariba", "concur", "fieldglass", "hybris", "c4c", "qualtrics", "celonis",
            "successfactors", "btp", "signavio", "leanix", "walkme"
        }
        missing_distinct_product = None
        for tok in query_tokens:
            if tok in SAP_DISTINCT_PRODUCTS and not contains_exact_word(combined_text, tok):
                missing_distinct_product = tok
                break

        # Evidence consistency (bounded by top_relevance so uniformly weak chunks do not inflate confidence)
        spread_factor = 0.8 if (top_relevance - min(scores[:3])) < 0.25 else 0.5
        consistency_signal = min(1.0, len(kb_chunks) / 3.0) * spread_factor * min(1.0, top_relevance / 0.50)

        # Composite Internal Evidence Confidence
        composite_confidence = (
            0.35 * relevance_signal +
            0.25 * term_coverage +
            0.20 * tech_match_signal +
            0.10 * domain_alignment_signal +
            0.10 * consistency_signal
        )

        # If a requested distinct product is absent from internal corpus, penalize confidence
        if missing_distinct_product:
            composite_confidence = min(composite_confidence * 0.35, 0.40)

        final_confidence = max(0.0, min(0.99, round(composite_confidence, 4)))
        # A documented code/description row that verifiably answers an identifier question (reranking_service,
        # rag_stages.identifier_lookup) is direct evidence; only apply the floor when every requested
        # identifier is covered (preventing a single strong entry from inflating a multi-identifier query).
        entry_strength = max(
            (float((c.get("identifier_entry") or {}).get("strength", 0.0)) for c in kb_chunks[:eval_window]), default=0.0
        )
        all_entries_covered = (
            len(query_tech_ids) <= 1
            or all(
                any(((c.get("identifier_entry") or {}).get("identifier") or "").lower() == tid for c in kb_chunks[:eval_window])
                for tid in query_tech_ids
            )
        )
        if entry_strength > 0 and not missing_distinct_product and not missing_authoritative_ids and all_entries_covered:
            final_confidence = max(final_confidence, round(self.internal_threshold + 0.10 * entry_strength, 4))

        # Never treat missing authoritative identifiers or weak top relevance as sufficient internal evidence.
        if missing_authoritative_ids:
            final_confidence = min(final_confidence, round(max(0.0, self.internal_threshold - 0.08), 4))
        elif top_relevance < 0.60 and not (entry_strength > 0 and all_entries_covered):
            final_confidence = min(final_confidence, round(max(0.0, self.internal_threshold - 0.05), 4))
        should_trigger = final_confidence < self.internal_threshold

        reason_parts = []
        if missing_distinct_product:
            reason_parts.append(f"Distinct SAP product '{missing_distinct_product}' not found in internal manuals")
        if final_confidence >= self.internal_threshold:
            reason_parts.append(f"Internal confidence {final_confidence:.2f} >= threshold {self.internal_threshold:.2f}")
        else:
            reason_parts.append(f"Internal confidence {final_confidence:.2f} < threshold {self.internal_threshold:.2f}")
            if term_coverage < 0.6:
                reason_parts.append(f"low term coverage ({term_coverage:.2f})")
            if query_tech_ids and tech_match_signal < 1.0:
                reason_parts.append(f"missing technical identifiers ({query_tech_ids})")

        return {
            "confidence": final_confidence,
            "should_trigger_tavily": should_trigger,
            "signals": {
                "top_relevance": round(top_relevance, 4),
                "term_coverage": round(term_coverage, 4),
                "technical_id_match": round(tech_match_signal, 4),
                "domain_alignment": round(domain_alignment_signal, 4),
                "consistency": round(consistency_signal, 4)
            },
            "reason": "; ".join(reason_parts)
        }

    def normalize_internal_chunk(self, chunk: Dict[str, Any]) -> Dict[str, Any]:
        """Normalizes an internal document chunk to the unified evidence representation."""
        chunk_id = chunk.get("chunk_id") or chunk.get("id") or "int_chunk"
        provenance_tier = chunk.get("provenance_tier") or chunk.get("source_tier")
        tier_map = {
            "official_sap": 1,
            "sap_partner_or_book": 2,
            "book": 2,
            "self_authored": 3,
            "unreviewed": 3,
        }
        authority_tier = chunk.get("authority_tier") or tier_map.get((provenance_tier or "").lower(), 3)
        out: Dict[str, Any] = {
            "source_id": str(chunk_id),
            "chunk_id": chunk.get("chunk_id") or chunk.get("id") or str(chunk_id),
            "document_id": chunk.get("document_id"),
            "source_type": chunk.get("source_type") or "knowledge_base",
            "title": chunk.get("document_name") or "SAP BRIM Documentation",
            "document_name": chunk.get("document_name") or "SAP BRIM Documentation",
            "provenance_tier": provenance_tier,
            "sap_release": chunk.get("sap_release"),
            "page_number": chunk.get("page_number", 1),
            "section": chunk.get("section") or f"Page {chunk.get('page_number', 1)}",
            "url": None,
            "domain": "internal_knowledge_base",
            "chunk_text": chunk.get("chunk_text") or "",
            "authority_tier": authority_tier,
            "relevance_score": float(chunk.get("rerank_score", chunk.get("score", 0.0))),
            "snippet": (chunk.get("chunk_text") or "")[:280] + ("..." if len(chunk.get("chunk_text") or "") > 280 else "")
        }
        for extra_key in ("score", "rerank_score", "module", "modules", "question_aspect", "has_tech_id_match", "identifier_entry", "object_type"):
            if extra_key in chunk:
                out[extra_key] = chunk[extra_key]
        return out

    def normalize_web_result(self, web_res: Dict[str, Any], index: int) -> Dict[str, Any]:
        """Normalizes an external web result to the unified evidence representation."""
        url = web_res.get("url") or ""
        domain = web_res.get("domain") or "help.sap.com"
        tier = web_res.get("authority_tier", 1 if "help.sap.com" in domain else 2)
        score = float(web_res.get("rerank_score", web_res.get("score", 0.65)))

        return {
            "source_id": f"web_{index}_{domain}",
            "document_id": web_res.get("document_id"),
            "source_type": "web",
            "title": web_res.get("title") or "SAP Official Documentation",
            "document_name": web_res.get("title") or "SAP Official Documentation",
            "provenance_tier": web_res.get("provenance_tier"),
            "sap_release": web_res.get("sap_release"),
            "page_number": None,
            "section": domain,
            "url": url,
            "domain": domain,
            "chunk_text": web_res.get("chunk_text") or f"{web_res.get('title')}: {web_res.get('snippet')}",
            "authority_tier": tier,
            "relevance_score": score,
            "snippet": (web_res.get("snippet") or "")[:280] + ("..." if len(web_res.get("snippet") or "") > 280 else "")
        }

    def evaluate_evidence_set(
        self,
        query: str,
        passages: List[Dict[str, Any]],
        set_type: str
    ) -> Dict[str, Any]:
        """
        Evaluates a candidate evidence set (internal, external, or combined) using
        a consistent evidence-assessment methodology.
        """
        if not passages:
            return {
                "quality_score": 0.0,
                "coverage": 0.0,
                "technical_id_match": 0.0,
                "sufficiency": False,
                "authority_score": 0.0
            }

        query_tokens = self._extract_query_tokens(query)
        query_tech_ids = extract_query_sap_identifiers(query)
        combined_text = " ".join(p["chunk_text"].lower() for p in passages)

        # 1. Relevance: average of top 3 passages weighted by authority tier
        tier_weights = {1: 1.0, 2: 0.85, 3: 0.7}
        weighted_scores = [
            p["relevance_score"] * tier_weights.get(p.get("authority_tier", 1), 0.8)
            for p in passages
        ]
        avg_relevance = sum(weighted_scores[:3]) / min(len(weighted_scores), 3)

        # 2. Coverage of question keywords (exact-word matching)
        if query_tokens:
            matched_terms = sum(1 for t in query_tokens if contains_exact_word(combined_text, t))
            coverage = matched_terms / len(query_tokens)
        else:
            coverage = 1.0

        # 3. Technical identifier match in authoritative passages (exact-word)
        authoritative_passages = [
            p for p in passages
            if not is_evaluation_question_chunk(p.get("chunk_text") or "", p.get("document_name") or "")
            and not is_boilerplate_only_chunk(p.get("chunk_text") or "")
            and not is_index_or_toc_chunk(p.get("chunk_text") or "")
        ]
        auth_text = " ".join((p.get("chunk_text") or "").lower() for p in authoritative_passages)
        if query_tech_ids:
            matched_tech = sum(1 for tid in query_tech_ids if contains_exact_word(auth_text, tid))
            tech_id_match = matched_tech / len(query_tech_ids)
        else:
            tech_id_match = 1.0

        # 4. Authority
        avg_authority = sum(tier_weights.get(p.get("authority_tier", 3), 0.7) for p in passages) / len(passages)

        # Composite quality score
        composite_quality = (0.50 * avg_relevance) + (0.35 * coverage) + (0.15 * avg_authority)
        if query_tech_ids and tech_id_match < 1.0:
            composite_quality = min(composite_quality, 0.50)
        quality_score = max(0.0, min(1.0, round(composite_quality, 4)))

        # Sufficiency criterion: require minimum relevance, keyword coverage, and full requested tech ID coverage
        tech_ok = (not query_tech_ids) or tech_id_match >= 1.0
        sufficiency = (quality_score >= 0.55 and coverage >= 0.60 and avg_relevance >= 0.35 and tech_ok)

        return {
            "quality_score": quality_score,
            "coverage": round(coverage, 4),
            "technical_id_match": round(tech_id_match, 4),
            "sufficiency": sufficiency,
            "authority_score": round(avg_authority, 4)
        }

    def select_strongest_evidence(
        self,
        query: str,
        internal_candidates: List[Dict[str, Any]],
        external_candidates: List[Dict[str, Any]],
        internal_confidence_data: Dict[str, Any],
        max_internal_passages: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Selects the strongest sufficient evidence set among:
        A. Internal Knowledge Base
        B. External Authoritative Web
        C. Combined (Internal + External)
        
        Applies consistent evidence-evaluation methodology and preserves provenance.
        """
        normalized_internal = [self.normalize_internal_chunk(c) for c in internal_candidates]
        normalized_external = [self.normalize_web_result(w, idx+1) for idx, w in enumerate(external_candidates)]

        has_multiple_aspects = len(internal_confidence_data.get("aspects", [])) > 1
        query_tech_ids = extract_query_sap_identifiers(query)
        query_id_count = len(query_tech_ids)
        id_scaled_top_k = min(16, max(settings.RERANK_TOP_K, query_id_count * 2 + 2)) if query_id_count > 1 else 0
        internal_top_k = (
            min(16, max(settings.RERANK_TOP_K, len(internal_confidence_data.get("aspects", [])) * 2, id_scaled_top_k, 8))
            if has_multiple_aspects
            else max(settings.RERANK_TOP_K, max_internal_passages or settings.RERANK_TOP_K, id_scaled_top_k)
        )

        # Ensure multi-T-code candidates are ordered with per-ID coverage before slicing internal_top_k
        if query_id_count > 1 and normalized_internal:
            ordered_internal: List[Dict[str, Any]] = []
            seen_idx = set()
            for tid in query_tech_ids:
                for idx, p in enumerate(normalized_internal):
                    if idx in seen_idx:
                        continue
                    if contains_exact_word((p.get("chunk_text") or "").lower(), tid):
                        ordered_internal.append(p)
                        seen_idx.add(idx)
                        break
            for idx, p in enumerate(normalized_internal):
                if idx not in seen_idx:
                    ordered_internal.append(p)
            normalized_internal = ordered_internal

        internal_eval = self.evaluate_evidence_set(query, normalized_internal[:max(6, internal_top_k)], "internal")
        external_eval = self.evaluate_evidence_set(query, normalized_external[:5], "external")

        # Create combined set (merging internal up to internal_top_k with top 3 external, deduplicated without dropping distinct chunks)
        combined_passages: List[Dict[str, Any]] = []
        seen_keys = set()

        def _passage_dedup_key(p: Dict[str, Any]) -> tuple:
            norm_text = re.sub(r"\s+", " ", (p.get("chunk_text") or "").strip().lower())
            techs = tuple(sorted(self._extract_technical_identifiers(norm_text)))
            return (norm_text, techs, p.get("sap_release"))

        for p in normalized_internal[:max(4, internal_top_k)]:
            sid = p.get("source_id")
            pkey = _passage_dedup_key(p)
            if sid not in seen_keys and pkey not in seen_keys:
                seen_keys.add(sid)
                seen_keys.add(pkey)
                combined_passages.append(p)

        for p in normalized_external[:3]:
            sid = p.get("source_id")
            pkey = _passage_dedup_key(p)
            if sid not in seen_keys and pkey not in seen_keys:
                seen_keys.add(sid)
                seen_keys.add(pkey)
                combined_passages.append(p)

        combined_eval = self.evaluate_evidence_set(query, combined_passages, "combined")

        internal_conf = internal_confidence_data.get("confidence", 0.0)
        ext_triggered = internal_confidence_data.get("should_trigger_tavily", False)

        # Decision Logic:
        # 1. If internal confidence was >= 70% and external was not needed or not triggered:
        if not ext_triggered and internal_eval["sufficiency"]:
            selected_set = normalized_internal[:internal_top_k]
            selected_source_type = "knowledge_base"
            best_quality = internal_eval["quality_score"]
            summary = f"Selected internal SAP documentation (Confidence: {internal_conf:.2f} >= {self.internal_threshold:.2f})."

        # 2. If Tavily was triggered, compare internal, external, and combined sets:
        elif ext_triggered:
            # Check if combining internal + external provides superior coverage and quality
            if (
                combined_passages
                and combined_eval["coverage"] > internal_eval["coverage"]
                and combined_eval["coverage"] > external_eval["coverage"]
                and combined_eval["quality_score"] >= 0.55
                and len(normalized_internal) > 0
                and len(normalized_external) > 0
            ):
                selected_set = combined_passages
                selected_source_type = "combined"
                best_quality = combined_eval["quality_score"]
                summary = (
                    f"Selected combined evidence (Internal + Web). "
                    f"External search triggered because internal confidence was {internal_conf:.2f} < {self.internal_threshold:.2f}."
                )

            # Check if external search alone is strongest
            elif external_eval["quality_score"] >= internal_eval["quality_score"] and external_eval["sufficiency"]:
                selected_set = normalized_external[:5]
                selected_source_type = "web"
                best_quality = external_eval["quality_score"]
                summary = (
                    f"Selected authoritative SAP web documentation (Web Quality: {external_eval['quality_score']:.2f}). "
                    f"Internal confidence was {internal_conf:.2f}."
                )

            # If external search was weak but internal has sufficient evidence
            elif internal_eval["sufficiency"]:
                selected_set = normalized_internal[:internal_top_k]
                selected_source_type = "knowledge_base"
                best_quality = internal_eval["quality_score"]
                summary = f"External search yielded insufficient results; falling back to verified internal evidence (Quality: {best_quality:.2f})."

            else:
                # Both sources insufficient
                selected_set = []
                selected_source_type = "insufficient"
                best_quality = max(internal_eval["quality_score"], external_eval["quality_score"])
                summary = f"Insufficient authoritative evidence in both internal manuals ({internal_conf:.2f}) and approved web sources."

        else:
            # External search disabled or not triggered but internal passed threshold
            selected_set = normalized_internal[:internal_top_k]
            selected_source_type = "knowledge_base"
            best_quality = internal_eval["quality_score"]
            summary = f"Selected internal documentation (Quality: {best_quality:.2f})."

        # Check for contradictions across selected evidence
        conflicts = []
        # Simple heuristic check: if multiple distinct versions are mentioned in opposing statements
        lower_all = " ".join(p["chunk_text"].lower() for p in selected_set)
        if "ecc 6.0" in lower_all and "s/4hana" in lower_all and ("obsolete" in lower_all or "deprecated" in lower_all):
            conflicts.append("Release variance detected between ECC 6.0 and S/4HANA procedures.")

        return {
            "selected_passages": selected_set,
            "source_type": selected_source_type,
            "internal_evidence_confidence": internal_conf,
            "selected_evidence_quality": best_quality,
            "external_search_triggered": ext_triggered,
            "selection_summary": summary,
            "evidence_coverage": combined_eval["coverage"] if selected_source_type == "combined" else (
                external_eval["coverage"] if selected_source_type == "web" else internal_eval["coverage"]
            ),
            "conflicts_detected": conflicts,
            "internal_eval": internal_eval,
            "external_eval": external_eval,
            "combined_eval": combined_eval
        }


evidence_selection_service = EvidenceSelectionService()
