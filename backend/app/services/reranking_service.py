import re
from typing import List, Dict, Any, Tuple
from backend.app.config import settings
from backend.app.services.retrieval_thresholds import retrieval_threshold
from backend.app.services.rag_stages import identifier_lookup
from backend.app.services.query_terms import BASE_STOP_WORDS, contains_exact_word, query_tokens
from backend.app.services.sap_technical_patterns import (
    detect_sap_modules,
    extract_query_sap_identifiers,
    extract_sap_identifiers,
    has_explicit_identifier_definition,
    is_boilerplate_only_chunk,
    is_evaluation_question_chunk,
    is_index_or_toc_chunk,
)

STOP_WORDS = set(BASE_STOP_WORDS)  # shared base set (services/query_terms.py)

SAP_DISTINCT_PRODUCTS = {
    "ariba", "concur", "fieldglass", "hybris", "c4c", "qualtrics", "celonis",
    "successfactors", "btp", "signavio", "leanix", "walkme"
}


class RerankingService:
    @staticmethod
    def _extract_query_tokens(query: str) -> List[str]:
        return query_tokens(query)

    def rerank_kb(
        self,
        query: str,
        candidates: List[Dict[str, Any]],
        top_n: int = None,
        threshold: float = None
    ) -> Tuple[List[Dict[str, Any]], float, bool]:
        """
        Reranks knowledge base candidate chunks using multi-factor scoring:
        - Vector similarity & BM25 keyword score
        - Section/heading match bonus
        - Multi-word exact n-gram phrase match
        - Entity presence validation (e.g. for distinct cloud products)
        Returns: (top_chunks, top_kb_score, has_sufficient_evidence)
        """
        if not candidates:
            return [], 0.0, False

        n = top_n or settings.RERANK_TOP_K
        thresh = threshold or retrieval_threshold("SIMILARITY_THRESHOLD")
        query_lower = query.lower()
        query_tokens = self._extract_query_tokens(query)
        query_tech_ids = extract_query_sap_identifiers(query)
        query_modules = set(detect_sap_modules(query))
        # An identifier question ("which T-code ...", "what does CODE do?") is answered by a documented
        # code/description row; a row that verifiably answers it gets a bounded score floor below.
        lookup_intent = identifier_lookup.parse_lookup_intent(query)

        scored_candidates = []
        for c in candidates:
            base_score = float(c.get("score", 0.0))
            text_lower = (c.get("chunk_text") or "").lower()
            section_lower = (c.get("section") or "").lower()
            doc_section = f"{c.get('document_name') or ''} {c.get('section') or ''}"

            # 1. Section / Title match boost (exact-word matching)
            section_matches = sum(
                1 for w in query_tokens if len(w) > 2 and contains_exact_word(section_lower, w)
            )
            section_boost = min(section_matches * 0.05, 0.15)

            # 2. Multi-word exact n-gram boost
            ngram_boost = 0.0
            words_list = query_lower.split()
            if len(words_list) >= 2:
                for i in range(len(words_list) - 1):
                    bigram = f"{words_list[i]} {words_list[i+1]}"
                    if len(bigram) > 6 and contains_exact_word(text_lower, bigram):
                        ngram_boost += 0.04
            ngram_boost = min(ngram_boost, 0.12)

            # 3. Unified SAP technical identifiers / T-Code match boost (exact-word)
            id_boost = 0.0
            matched_query_ids = [tid for tid in query_tech_ids if contains_exact_word(text_lower, tid)]
            for _ in matched_query_ids:
                id_boost += 0.06
            id_boost = min(id_boost, 0.10)

            # 4. Module-aware alignment boost
            module_boost = 0.0
            if query_modules:
                doc_mods = set(detect_sap_modules(doc_section))
                if doc_mods & query_modules:
                    module_boost = 0.04
                else:
                    chunk_mods = set(c.get("modules") or ()) or set(detect_sap_modules(text_lower))
                    if chunk_mods & query_modules:
                        module_boost = 0.02

            # 5. Definition priority vs evaluation-question / boilerplate / sibling-T-code demotion
            raw_text = c.get("chunk_text") or ""
            doc_name = c.get("document_name") or ""
            is_low_value = (
                is_evaluation_question_chunk(raw_text, doc_name)
                or is_boilerplate_only_chunk(raw_text)
                or is_index_or_toc_chunk(raw_text)
            )
            quality_adj = 0.0
            if is_low_value:
                quality_adj = -0.50
                id_boost = 0.0
            elif query_tech_ids and any(has_explicit_identifier_definition(raw_text, tid) for tid in matched_query_ids):
                quality_adj = 0.10
            elif query_tech_ids and not matched_query_ids and extract_sap_identifiers(raw_text):
                quality_adj = -0.12
            elif not query_tech_ids and re.search(
                r"(?:exact\s+t-?code\s*:|chunk\s+1\s*-\s*identity|^\s*[•*\-\d.)]*\s*/?[A-Z][A-Z0-9_]{1,15}\s*[—–\-|]\s*[A-Za-z])",
                raw_text,
                re.IGNORECASE | re.MULTILINE,
            ):
                quality_adj = 0.08

            rerank_score = max(0.0, min(base_score + section_boost + ngram_boost + id_boost + module_boost + quality_adj, 1.0))
            c_copy = dict(c)
            row = identifier_lookup.best_entry(lookup_intent, c.get("chunk_text") or "")
            if row is not None:
                rerank_score = max(rerank_score, identifier_lookup.score_floor(row))
                c_copy["identifier_entry"] = identifier_lookup.entry_summary(row)
                c_copy["object_type"] = row.object_type
            elif "object_type" not in c_copy:
                if re.search(r"\bApp\s+ID\s*:", raw_text, re.IGNORECASE):
                    c_copy["object_type"] = "fiori_app"
                elif re.search(r"\b(?:T-?code|Exact\s+T-?Code)\b", raw_text, re.IGNORECASE):
                    c_copy["object_type"] = "transaction"
            c_copy["rerank_score"] = round(rerank_score, 4)
            scored_candidates.append(c_copy)

        scored_candidates.sort(key=lambda x: (-x["rerank_score"], str(x.get("chunk_id") or "")))
        # Thresholds are defined on the rerank_score ranking, so fix top_score here.
        top_score = scored_candidates[0]["rerank_score"] if scored_candidates else 0.0

        if settings.CROSS_ENCODER_RERANK_ENABLED:
            from backend.app.services.rag_stages import cross_encoder

            reordered = cross_encoder.reorder(query, scored_candidates)
            if reordered is not None:
                scored_candidates = reordered

        if len(query_tech_ids) > 1:
            # Ensure each requested technical identifier gets authoritative representation before filling remaining slots.
            top_chunks = []
            seen_pos = set()
            for tid in query_tech_ids:
                picked = None
                fallback = None
                for idx, cand in enumerate(scored_candidates):
                    if idx in seen_pos:
                        continue
                    ctext = cand.get("chunk_text") or ""
                    if contains_exact_word(ctext.lower(), tid):
                        is_junk = (
                            is_evaluation_question_chunk(ctext, cand.get("document_name") or "")
                            or is_boilerplate_only_chunk(ctext)
                            or is_index_or_toc_chunk(ctext)
                        )
                        if not is_junk:
                            picked = (idx, cand)
                            break
                        if fallback is None:
                            fallback = (idx, cand)
                chosen = picked or fallback
                if chosen is not None:
                    top_chunks.append(chosen[1])
                    seen_pos.add(chosen[0])
                if len(top_chunks) >= n:
                    break
            for pass_junk in (False, True):
                for idx, cand in enumerate(scored_candidates):
                    if len(top_chunks) >= n:
                        break
                    if idx in seen_pos:
                        continue
                    ctext = cand.get("chunk_text") or ""
                    is_junk = (
                        is_evaluation_question_chunk(ctext, cand.get("document_name") or "")
                        or is_boilerplate_only_chunk(ctext)
                        or is_index_or_toc_chunk(ctext)
                    )
                    if is_junk == pass_junk:
                        top_chunks.append(cand)
                        seen_pos.add(idx)
        else:
            top_chunks = scored_candidates[:n]

        if not top_chunks:
            return [], 0.0, False

        # Entity presence validation:
        # If user is asking about specific distinctive entities (e.g. Ariba, Concur),
        # verify that the chunk text actually contains that entity
        combined_text = " ".join([c["chunk_text"].lower() for c in top_chunks])
        for word in query_tokens:
            if word in SAP_DISTINCT_PRODUCTS and not contains_exact_word(combined_text, word):
                return top_chunks, top_score, False

        has_sufficient = (top_score >= thresh)
        return top_chunks, top_score, has_sufficient

    def rerank_web(
        self,
        query: str,
        web_results: List[Dict[str, Any]],
        top_n: int = 3
    ) -> Tuple[List[Dict[str, Any]], float]:
        """
        Reranks and scores authoritative SAP web search results:
        - Query term coverage in title and snippet
        - Exact query phrase presence
        - Official SAP domain authority (help.sap.com > community.sap.com > generic)
        Returns: (top_web_results, top_web_score)
        """
        if not web_results:
            return [], 0.0

        query_tokens = self._extract_query_tokens(query)
        scored_web = []

        for item in web_results:
            title = (item.get("title") or "").lower()
            snippet = (item.get("snippet") or "").lower()
            domain = (item.get("domain") or "").lower()
            combined = f"{title} {snippet}"

            # 1. Query token coverage
            matched_tokens = sum(1 for t in query_tokens if t in combined)
            coverage = (matched_tokens / len(query_tokens)) if query_tokens else 0.5

            # 2. Title relevance
            title_matches = sum(1 for t in query_tokens if t in title)
            title_boost = min(title_matches * 0.08, 0.20)

            # 3. Exact query phrase match in snippet or title
            phrase_boost = 0.0
            if len(query_tokens) >= 2:
                for i in range(len(query_tokens) - 1):
                    pair = f"{query_tokens[i]} {query_tokens[i+1]}"
                    if pair in combined:
                        phrase_boost += 0.06
            phrase_boost = min(phrase_boost, 0.15)

            # 4. Domain authority weighting
            domain_weight = 0.05 if "help.sap.com" in domain else (0.03 if "community.sap.com" in domain else 0.0)

            # 5. Composite web relevance score (calibrated 0.0 to 1.0)
            raw_score = 0.55 * coverage + title_boost + phrase_boost + domain_weight
            final_web_score = max(0.0, min(1.0, round(raw_score, 4)))

            w_copy = dict(item)
            w_copy["score"] = final_web_score
            w_copy["rerank_score"] = final_web_score
            w_copy["vector_score"] = round(min(1.0, coverage + 0.1), 4)
            w_copy["keyword_score"] = round(coverage, 4)
            # Standardize chunk_text for downstream LLM & grounding services, keeping
            # passages extracted from the page content when the search provided them.
            if item.get("content_extracted") and item.get("chunk_text"):
                w_copy["chunk_text"] = item["chunk_text"]
            else:
                w_copy["chunk_text"] = f"{item.get('title', '')}: {item.get('snippet', '')}"
            scored_web.append(w_copy)

        scored_web.sort(key=lambda x: x["rerank_score"], reverse=True)
        top_web = scored_web[:top_n]
        top_score = top_web[0]["rerank_score"] if top_web else 0.0
        return top_web, top_score

reranking_service = RerankingService()
