import json
import logging
import re
import time
import uuid
from datetime import datetime
from typing import Dict, Any, List, Generator, Optional, Set
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.services.retrieval_thresholds import retrieval_threshold
from backend.app.services.company_info import COMPANY_ANSWER, is_company_question
from backend.app.services.identity_service import analyzed_identity, classify_identity, identity_payload
from backend.app.services import languages
from backend.app.services.sap_classifier import NON_SAP_REFUSAL_RESPONSE, sap_classifier
from backend.app.services.retrieval_service import retrieval_service
from backend.app.services.reranking_service import reranking_service
from backend.app.services.grounding_service import grounding_service
from backend.app.services.web_search_service import web_search_service
from backend.app.services import token_meter
from backend.app.services.search import APPROVED_SAP_DOMAINS
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.answer_style_router import (
    answer_style_router,
    is_cross_component_handoff,
    is_solution_design_question,
)
from backend.app.services.followup_service import followup_service
from backend.app.services.llm_service import (
    GenerationResult,
    UNAVAILABLE_RESPONSE,
    current_deadline,
    llm_service,
    filter_generated_links,
)
from backend.app.services.query_rewriter import query_rewriter
from backend.app.services.restriction_scope_classifier import restriction_scope_classifier, RestrictionScope
from backend.app.services.sap_identifier_validator import sap_identifier_validator, content_terms
from backend.app.services.evidence_markers import (
    assign_evidence_ids,
    valid_ids,
    strip_markers,
)
from backend.app.services.answer_guard import apply_guard
from backend.app.services.answer_publication import (
    UNRESOLVED_ANSWER, calculation_failures, clean_client_answer, contradictory_statements,
    deployment_scope_gap, deployment_scope_response, finish_direct_answer, remove_unsupported_citations, unsupported_deployment_claims,
    unsupported_exact_names,
)
from backend.app.services import confidence_scoring
from backend.app.services.conversation_memory_service import (
    RECENT_CONTEXT_LIMIT,
    conversation_memory_service,
    MemoryIntent,
)
from backend.app.services.query_router import is_free_decision, query_router, QueryRoute, QueryRoutingDecision
from backend.app.services.intent_analyzer import intent_analyzer
from backend.app.services.intelligent_query_router import intelligent_query_router
from backend.app.services import document_generator
from backend.app.services.rag_stages import adaptive_router, business_intent, deadline, identifier_lookup
from backend.app.services.rag_stages.claim_policy import (
    PolicyOutcome,
    answered_parts,
    build_partial_answer,
    classify_outcome,
    trim_answer,
)
from backend.app.services.rag_stages.corrective_retrieval import (
    MAX_CORRECTIVE_QUERIES,
    corrective_queries,
    merge_passages,
    run_corrective_round,
)
from backend.app.services.rag_stages.evidence_quality import assess_evidence
from backend.app.services.rag_stages.mode import effective_reference_mode, strict_grounding
from backend.app.services.rag_stages.thin_evidence import (
    INSUFFICIENT_EVIDENCE_RESPONSE,
    INSUFFICIENT_SOURCE_TYPE,
    LLM_KNOWLEDGE_SOURCE_TYPE,
    UNSUPPORTED_ANSWER_NOTICE,
    exempt_from_thin_policy,
    is_thin,
    usable_passages,
)
from backend.app.observability.metrics import observe_answer_stages
from backend.app.services.rag_stages.trace import StageTrace, new_trace
from backend.app.services.rag_stages.trace_context import run_in_trace_context
from backend.app.security.access import retrieval_groups
from backend.app.security.log_safety import privacy_fingerprint

logger = logging.getLogger(__name__)


def _needs_conversation_summary(memory_intent: str, chat_history: Optional[List[Dict[str, Any]]]) -> bool:
    if memory_intent in {
        MemoryIntent.CROSS_CONVERSATION_RECALL,
        MemoryIntent.HISTORY_RECALL,
        MemoryIntent.MIXED,
    }:
        return True
    if memory_intent in {MemoryIntent.FIRST_MESSAGE_LOOKUP, MemoryIntent.LAST_MESSAGE_LOOKUP}:
        return False
    return len(chat_history or []) >= RECENT_CONTEXT_LIMIT


# Scenario questions list their topics in one sentence: "a solution covering SOM, CC rating, ..., while
# handling billing discrepancies and production failures". Each topic is retrieved on its own.
_TOPIC_LIST_LEAD = re.compile(r"^.*?\b(?:covering|including|spanning|across|involving|comprising|such\s+as)\s+", re.I)
_TOPIC_SEPARATOR = re.compile(
    r",\s*(?:and\s+|or\s+)?|\s+while\s+(?:also\s+)?|\s+as\s+well\s+as\s+|\s+along\s+with\s+", re.I
)
_TOPIC_FILLER = re.compile(r"^(?:(?:and|or|also|while|handling|managing|addressing|supporting|with)\s+)+", re.I)
_OPERATIONS_ASKED = re.compile(
    r"\b(?:production|fail(?:s|ed|ing|ures?)?|errors?|issues?|incidents?|discrepanc(?:y|ies)|bottlenecks?"
    r"|troubleshoot\w*|recover\w*|reprocess\w*|monitor\w*|mismatch\w*)\b",
    re.I,
)
# Retrieval queries (not answer content) for the operational ground senior design answers must cover.
OPERATIONS_ASPECTS = [
    "SAP BRIM rating failures and rejected or duplicate usage events: detection and reprocessing",
    "failed billing and invoicing runs in Convergent Invoicing: error billable items, monitoring and restart",
    "reconciliation mismatches between usage, billable items, billing documents, invoicing and FI-CA postings",
    "FI-CA posting errors from invoicing documents and how they are corrected",
    "performance tuning of high-volume billing mass runs and parallel processing",
]
MAX_SCENARIO_ASPECTS = 11
PASSAGES_PER_ASPECT = 2
# Cross-component handoffs need a wider RRF window to retrieve process and receiving-ledger evidence.
CROSS_COMPONENT_RETRIEVAL_TOP_K = 50
CROSS_COMPONENT_RERANK_TOP_K = 8
# When a transaction-code question is routed through the standard 50-candidate RRF window, the live corpus
# can rank a verifiable code/description row just outside it after dense retrieval is enabled. A bounded 200-row
# pool keeps that row available to the existing evidence-aware reranker (measured: the 54.pdf row ranked 32nd).
IDENTIFIER_LOOKUP_RETRIEVAL_TOP_K = 200
# Web/repository search runs once per part; for scenario questions only the worst-covered parts are searched.
MAX_EXTERNAL_SEARCH_ASPECTS = 3

# Fallback chain after generation (docs/engineering-memory/RAG_FAILURE_DIAGNOSIS.md): an answer that fails the
# grounding gate is published with this notice instead of being discarded; when no LLM tier answers, approved
# SAP web results are the final fallback; only when that also fails does the user get the error below.
WEB_FALLBACK_INTRO = "Check the SAP references below for the applicable product and release."
UNVERIFIED_ANSWER_NOTE = "Confirm any release-specific settings before applying this guidance."
ALL_METHODS_UNAVAILABLE_RESPONSE = (
    "I can’t answer this right now. Please try again in a few minutes."
)
WEB_FALLBACK_MAX_SOURCES = 5
# Help-portal page chrome that search results carry along with the content.
WEB_NAVIGATION_TEXT = re.compile(
    r"\b(?:log\s*on|sign\s*in|explore\s+sap|learning\s+journeys|what'?s\s+new|cookie|privacy\s+statement|"
    r"terms\s+of\s+use|skip\s+to\s+content|table\s+of\s+contents)\b",
    re.I,
)


class RAGService:
    """
    Production-Grade Evidence-First SAP BRIM Knowledge Assistant Service.
    
    Orchestration Flow:
    1. Query Rewriting & Context Resolution: resolves references, retains technical IDs.
    2. SAP Domain Classifier: strict scope check, returns refusal for non-SAP queries.
    3. Internal Hybrid Retrieval: vector + lexical BM25 matching across the live indexed corpus.
    4. Multi-Signal Evidence Confidence Assessment:
       - If confidence < 0.70 (INTERNAL_EVIDENCE_THRESHOLD), automatically triggers Tavily.
       - Tavily searches approved SAP domains (help.sap.com, community.sap.com, blogs.sap.com).
    5. Unified Evidence Selection:
       - Compares internal-only, external-only, and combined evidence sets.
       - Selects strongest sufficient set with preserved provenance and authority tiers.
    6. Question-Aware Detailed Answer Generation:
       - Injects structure archetype guidelines (conceptual, configuration, troubleshooting, etc.).
    7. Claim-Level Grounding Verification (ANSWER_GROUNDING_THRESHOLD = 0.80):
       - Inspects material factual claims & audits SAP technical identifiers (T-codes, tables, SPRO).
       - Critical claim veto: fabricated identifiers fail the publication gate immediately.
    8. Controlled Answer Repair (MAX_GROUNDING_REPAIR_ATTEMPTS = 1):
       - If verification fails, re-prompts LLM to strip unverified technical instructions.
       - Re-verifies revised answer.
       - If still failing, returns a supported partial answer or explicit abstention.
    9. Recommended Follow-Up Questions (FOLLOWUP_QUESTION_COUNT, default 0 = off since 2026-11-25):
       - When switched on, generates that many relevant follow-up questions; the chat UI no longer shows them.
    10. Progressive Streaming & Safe Delivery:
       - Yields real progress stages.
       - Buffers candidate output until verification passes before delivering tokens.
    """

    def __init__(self):
        self.retrieval = retrieval_service
        self._comparator = None

    @staticmethod
    def _attachment_passages(query: str, attachments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Select query-relevant windows from uploads so long files are not silently truncated."""
        stop_words = {
            "the", "and", "for", "with", "from", "that", "this", "what", "which", "when",
            "where", "does", "have", "has", "about", "based", "file", "document", "image",
            "please", "could", "would", "explain", "summarize", "tell", "show", "using",
        }
        query_terms = {
            token.lower() for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]{2,}", query)
            if token.lower() not in stop_words
        }
        candidates = []
        per_file = []
        max_window = 2600

        for file_index, attachment in enumerate(attachments):
            name = str(attachment.get("name") or "Attached Document")[:500]
            text = str(attachment.get("text") or "")[:150000]
            if not text.strip():
                continue
            chunks = []
            offset = 0
            while offset < len(text):
                end = min(offset + max_window, len(text))
                if end < len(text):
                    boundary = text.rfind("\n", offset + max_window // 2, end)
                    if boundary < offset:
                        boundary = text.rfind(" ", offset + max_window // 2, end)
                    if boundary > offset:
                        end = boundary
                chunk = text[offset:end].strip()
                if chunk:
                    lowered = chunk.lower()
                    score = sum(1 for term in query_terms if re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", lowered))
                    page_matches = re.findall(r"--- Page (\d+) ---", text[:offset])
                    page_number = int(page_matches[-1]) if page_matches else 1
                    entry = (score, file_index, len(chunks), name, chunk, len(text), page_number)
                    chunks.append(entry)
                    candidates.append(entry)
                offset = max(end, offset + 1)
            if chunks:
                per_file.append(max(chunks, key=lambda row: row[0]))

        # Keep one best passage from each selected file, then fill remaining context
        # slots by query overlap. Sorting back to source order preserves reading flow.
        selected = list(per_file[:8])
        selected_keys = {(row[1], row[2]) for row in selected}
        for entry in sorted(candidates, key=lambda row: row[0], reverse=True):
            key = (entry[1], entry[2])
            if key not in selected_keys:
                selected.append(entry)
                selected_keys.add(key)
            if len(selected) >= 8:
                break
        selected.sort(key=lambda row: (row[1], row[2]))

        passages = []
        remaining_chars = max(0, int(getattr(settings, "MAX_ATTACHMENT_PROMPT_CHARS", 24000)))
        for _score, file_index, chunk_index, name, chunk, full_length, page_number in selected:
            if remaining_chars <= 0:
                break
            chunk = chunk[:remaining_chars]
            remaining_chars -= len(chunk)
            page_count = attachments[file_index].get("page_count") or 1
            passages.append({
                "source_type": "attached_document",
                "source_id": f"attachment_{file_index + 1}_{chunk_index + 1}",
                "document": name,
                "document_name": name,
                "title": f"Attached File: {name}",
                "page": page_number,
                "page_number": page_number,
                "page_count": page_count,
                "section": f"Uploaded content segment {chunk_index + 1} ({full_length} characters total)",
                "score": 1.0,
                "final_score": 1.0,
                "rerank_score": 1.0,
                "chunk_text": chunk,
                "snippet": chunk[:350] + ("..." if len(chunk) > 350 else ""),
                "authority_tier": "tier_user_attachment",
            })
        return passages

    @staticmethod
    def explicit_question_parts(query: str) -> List[str]:
        """The asks the user wrote as separate parts: split only clear, independently answerable asks (";", a "?"
        followed by more text, a new numbered or bulleted line, ", explain ..."); ordinary prose stays intact.
        [] when there are fewer than two such parts."""
        pieces = re.split(
            r"\s*;\s*|\?\s*(?=\S)|\n(?=\s*(?:\d+[.)]|[-*])\s)|,\s*(?=(?:and\s+)?(?:calculate|compute|show|list|identify|compare|distinguish|describe|explain|provide|state)\b)",
            (query or "").strip(), flags=re.IGNORECASE,
        )
        aspects = [re.sub(r"^\s*(?:\d+[.)]|[-*])\s*", "", p).strip(" ?\n\t") for p in pieces]
        # Formatting directives after a question mark are not independently answerable asks.
        aspects = [
            part for part in aspects if len(part) >= 8 and not re.fullmatch(
                r"(?:please\s+)?(?:short|brief|concise|in detail|keep it (?:short|brief|concise)|"
                r"(?:in|as|use) (?:a )?(?:table|bullet points)|(?:no|without) (?:a )?tables?)"
                r"(?:\s+please)?[.!]?",
                part, re.I,
            )
        ]
        return aspects if len(aspects) > 1 else []

    @staticmethod
    def split_question_aspects(query: str) -> List[str]:
        """Retrieval parts: the user's explicit parts, else the scenario aspects of a broad design or incident
        question (synthetic retrieval queries, see scenario_aspects), else the question itself."""
        return (
            RAGService.explicit_question_parts(query) or RAGService.scenario_aspects(query) or [(query or "").strip()]
        )

    @staticmethod
    def user_question_parts(query: str) -> List[str]:
        """The parts the claim policy judges: only what the user wrote, i.e. the explicit split, else the question
        as ONE part. Scenario aspects are retrieval queries the user never wrote (the whole question plus hard-coded
        strings such as OPERATIONS_ASPECTS), so they are never required to be answered and never named in a note."""
        return RAGService.explicit_question_parts(query) or [(query or "").strip()]

    @staticmethod
    def is_incident_or_multipart_question(text: str) -> bool:
        t_low = text.lower()
        if "what is the difference" in t_low or len(text.split()) <= 15:
            return False
        has_incident_signals = any(s in t_low for s in [
            "production incident", "month-end", "month end", "production failure",
            "posting discrepancies", "duplicate financial", "duplicated financial",
            "missing billable items", "discrepancies independently"
        ])
        has_multi_issue = (
            ("missing" in t_low or "discrepanc" in t_low)
            and ("duplicate" in t_low or "fi-ca" in t_low or "charging" in t_low)
            and ("recover" in t_low or "reconcil" in t_low or "investigat" in t_low)
        )
        return has_incident_signals or has_multi_issue

    @staticmethod
    def scenario_aspects(query: str) -> List[str]:
        """
        Retrieval parts for a broad design/scenario or complex incident question: the whole question,
        its listed topics, production incident dimensions, and operations aspects. Empty for ordinary questions.
        """
        text = " ".join((query or "").split())
        if is_solution_design_question(text):
            topics = [_TOPIC_FILLER.sub("", t).strip(" ?.") for t in _TOPIC_SEPARATOR.split(_TOPIC_LIST_LEAD.sub("", text, count=1))]
            topics = [t for t in topics if len(t) >= 3]
            aspects = [text]
            if len(topics) >= 2:
                size = 1 if len(topics) <= 4 else 2
                aspects += [f"SAP BRIM {', '.join(topics[i:i + size])}" for i in range(0, len(topics), size)]
            if _OPERATIONS_ASKED.search(text):
                aspects += OPERATIONS_ASPECTS
            return aspects[:MAX_SCENARIO_ASPECTS] if len(aspects) > 1 else []

        if RAGService.is_incident_or_multipart_question(text):
            aspects = [text]
            t_low = text.lower()
            if "billable item" in t_low or "charging" in t_low or "invoicing" in t_low or "100,000" in t_low:
                aspects.append("SAP Convergent Charging to Convergent Invoicing missing billable items RFC loading error")
            if "fi-ca" in t_low or "posting" in t_low:
                aspects.append("Convergent Invoicing to FI-CA posting discrepancies reconciliation key clearing")
            if "duplicate" in t_low or "financial transaction" in t_low:
                aspects.append("FI-CA duplicate financial transactions prevention and reversal checks")
            if "recover" in t_low or "reprocess" in t_low or "safely" in t_low:
                aspects.append("SAP BRIM safe recovery and reprocessing of missing billable items without duplication")
            if "reconcil" in t_low or "validat" in t_low:
                aspects.append("SAP BRIM end-to-end reconciliation matrix record counts and balance validation")
            return aspects[:MAX_SCENARIO_ASPECTS]

        # Multi-operation procedural scenario: e.g. "How do I monitor X and Y, run Z, and reverse W in SAP CI?"
        op_verb_re = re.compile(
            r"\b(?:monitor|display|view|run|execute|reverse|post|clear|create|change|maintain|"
            r"transfer|bill|invoice|rate|check|reconcile|manage|process|extract|recall|submit)\b",
            re.IGNORECASE,
        )
        raw_clauses = re.split(
            r"\s*,\s*(?:and\s+)?|\s+and\s+(?=(?:monitor|display|view|run|execute|reverse|post|clear|"
            r"create|change|maintain|transfer|bill|invoice|rate|check|reconcile|manage|process|extract|recall|submit)\b)",
            re.sub(r"^(?:how\s+(?:do\s+i|to|can\s+i)|which\s+transactions?\s+(?:do\s+i\s+use\s+to|are\s+used\s+to)|steps\s+to)\s+", "", text, flags=re.IGNORECASE).strip(" ?."),
            flags=re.IGNORECASE,
        )
        op_clauses = [c.strip(" ?.,") for c in raw_clauses if len(c.strip()) >= 8 and op_verb_re.search(c)]
        if len(op_clauses) >= 2:
            from backend.app.services.sap_technical_patterns import detect_sap_modules
            mods = detect_sap_modules(text)
            mod_prefix = f"SAP {' '.join(mods[:2])} " if mods else "SAP BRIM "
            aspects = [text] + [
                c if any(m.lower() in c.lower() for m in mods) else f"{mod_prefix}{c}"
                for c in op_clauses
            ]
            return aspects[:MAX_SCENARIO_ASPECTS]

        return []

    def _lightweight_has_evidence(self, db: Session, routing_decision, query: str, access_groups) -> bool:
        """The adaptive router's probe for a simple SAP question: does a small retrieval find real evidence?
        If so the question is marked lightweight and takes the cited pipeline instead of the retrieval-free reply."""
        if not settings.ADAPTIVE_RAG_ROUTER_ENABLED:
            return False
        if not adaptive_router.simple_has_evidence(
            self.retrieval.retrieve, reranking_service.rerank_kb,
            evidence_selection_service.compute_internal_confidence,
            db, (query or "").strip(), access_groups,
        ):
            return False
        routing_decision.retrieval_mode = adaptive_router.RetrievalMode.LIGHTWEIGHT.value
        return True

    def _simple_direct_reply_wanted(
        self, db: Session, routing_decision, direct_query: str, access_groups, has_attachments: bool, analysis=None,
    ) -> bool:
        """True only when a simple SAP question should get the retrieval-free direct reply (Path B).

        Router on: the probe runs whatever SIMPLE_SAP_FAST_PATH_ENABLED says. A hit selects lightweight retrieval
        (the probe sets the mode) and the cited pipeline runs. A miss gives the direct reply only for the legacy
        flag, and never under the evidence policy (the full pipeline then decides: answer, partial or abstain).
        Router off: the legacy flag alone decides, as before. Attachments and other routes never get it."""
        if has_attachments or routing_decision.route != QueryRoute.SIMPLE_SAP:
            return False
        if getattr(analysis, "request_parts", ()) or business_intent.resolve_intent(direct_query, analysis) in {
            business_intent.BusinessIntent.ACCOUNTING_ENTRIES, business_intent.BusinessIntent.TRANSACTION_CODES,
            business_intent.BusinessIntent.CONFIGURATION, business_intent.BusinessIntent.TROUBLESHOOTING,
            business_intent.BusinessIntent.INTEGRATION, business_intent.BusinessIntent.TECHNICAL_IMPLEMENTATION,
        }:
            return False
        if not settings.ADAPTIVE_RAG_ROUTER_ENABLED:
            return bool(settings.SIMPLE_SAP_FAST_PATH_ENABLED)
        if self._lightweight_has_evidence(db, routing_decision, direct_query, access_groups):
            return False
        return bool(settings.SIMPLE_SAP_FAST_PATH_ENABLED and not settings.THIN_EVIDENCE_POLICY_ENABLED)

    def _retrieve_aspect_evidence(
        self, db: Session, query: str, top_k: int, *, hybrid: bool = False, allowed_groups=None,
        mode: Optional[adaptive_router.RetrievalMode] = None, trace: Optional[StageTrace] = None,
        intent: business_intent.BusinessIntent | None = None,
        request_parts: tuple[str, ...] = (),
    ):
        if mode == adaptive_router.RetrievalMode.LIGHTWEIGHT:
            # One small retrieval, one aspect, three passages: same query and top_k as the probe (cache hit).
            candidates = self.retrieval.retrieve(
                db, query, top_k=settings.RAG_LIGHTWEIGHT_TOP_K, allowed_groups=allowed_groups
            )
            ranked, score, _ = reranking_service.rerank_kb(
                query, candidates, top_n=adaptive_router.LIGHTWEIGHT_RERANK_TOP_K
            )
            for item in ranked:
                item["question_aspect"] = query
            if trace is not None and hasattr(self.retrieval, "get_last_metrics"):
                metrics = self.retrieval.get_last_metrics()
                if metrics:
                    trace.note(retrieval_perf=metrics)
            return ranked, score, [{"aspect": query, "score": round(float(score), 4), "evidence_count": len(ranked)}]

        aspects = list(request_parts) or self.split_question_aspects(query)
        # Apply the handoff window consistently to both single- and multi-aspect retrieval.
        cross_component = is_cross_component_handoff(query)
        from backend.app.services.sap_technical_patterns import extract_query_sap_identifiers
        if len(aspects) == 1:
            retrieve = self.retrieval.hybrid_search if hybrid else self.retrieval.retrieve
            lookup_intent = identifier_lookup.parse_lookup_intent(query)
            query_id_count = len(extract_query_sap_identifiers(query))
            retrieval_top_k = max(
                top_k,
                CROSS_COMPONENT_RETRIEVAL_TOP_K if cross_component else 0,
                IDENTIFIER_LOOKUP_RETRIEVAL_TOP_K if lookup_intent else 0,
                min(40, query_id_count * 6) if query_id_count > 1 else 0,
            )
            rerank_top_k = max(
                settings.RERANK_TOP_K,
                CROSS_COMPONENT_RERANK_TOP_K if cross_component else 0,
                min(16, query_id_count * 2 + 2) if query_id_count > 1 else 0,
            )
            search_query = business_intent.focused_query(query, intent)
            candidates = retrieve(db, search_query, top_k=retrieval_top_k, allowed_groups=allowed_groups)
            rank_query = search_query if intent == business_intent.BusinessIntent.ACCOUNTING_ENTRIES else query
            ranked, score, _ = reranking_service.rerank_kb(rank_query, candidates, top_n=rerank_top_k)
            if getattr(settings, "RAG_SIBLING_EXPANSION_ENABLED", False):
                ranked = self.retrieval.expand_evidence_with_siblings(db, ranked)
            for item in ranked:
                item["question_aspect"] = query
            if trace is not None and hasattr(self.retrieval, "get_last_metrics"):
                metrics = self.retrieval.get_last_metrics()
                if metrics:
                    trace.note(retrieval_perf=metrics)
            return ranked, score, [{"aspect": query, "score": round(float(score), 4), "evidence_count": len(ranked)}]

        merged: Dict[str, Dict[str, Any]] = {}
        aspect_results = []

        def merge_ranked(aspect: str, ranked: List[Dict[str, Any]]) -> None:
            # By chunk, keeping the higher rerank score.
            for item in ranked:
                item["question_aspect"] = aspect
                key = str(item.get("chunk_id") or item.get("id") or item.get("chunk_text", "")[:160])
                prior = merged.get(key)
                if prior is None or float(item.get("rerank_score", item.get("score", 0))) > float(prior.get("rerank_score", prior.get("score", 0))):
                    merged[key] = item

        retrieve = self.retrieval.hybrid_search if hybrid else self.retrieval.retrieve
        from backend.app.services.retrieval_service import RetrievalService
        can_batch = (
            hasattr(self.retrieval, "batch_hybrid_search")
            and getattr(retrieve, "__func__", None) in (RetrievalService.hybrid_search, RetrievalService.retrieve)
        )
        if can_batch:
            batch_top_k = max(
                [top_k, CROSS_COMPONENT_RETRIEVAL_TOP_K if cross_component else 0]
                + [IDENTIFIER_LOOKUP_RETRIEVAL_TOP_K if identifier_lookup.parse_lookup_intent(a) else 0 for a in aspects]
            )
            batch_candidates = self.retrieval.batch_hybrid_search(
                db, aspects, top_k=batch_top_k, allowed_groups=allowed_groups
            )
        else:
            batch_candidates = None

        for idx, aspect in enumerate(aspects):
            if batch_candidates is not None:
                candidates = batch_candidates[idx]
            else:
                lookup_intent = identifier_lookup.parse_lookup_intent(aspect)
                retrieval_top_k = max(
                    top_k,
                    CROSS_COMPONENT_RETRIEVAL_TOP_K if cross_component else 0,
                    IDENTIFIER_LOOKUP_RETRIEVAL_TOP_K if lookup_intent else 0,
                )
                candidates = retrieve(db, aspect, top_k=retrieval_top_k, allowed_groups=allowed_groups)
            aspect_id_count = len(extract_query_sap_identifiers(aspect))
            rerank_top_n = max(
                settings.RERANK_TOP_K,
                CROSS_COMPONENT_RERANK_TOP_K if cross_component else 0,
                min(16, aspect_id_count * 2 + 2) if aspect_id_count > 1 else 0,
            )
            ranked, score, _ = reranking_service.rerank_kb(aspect, candidates, top_n=rerank_top_n)
            aspect_results.append({"aspect": aspect, "score": round(float(score), 4), "evidence_count": len(ranked)})
            merge_ranked(aspect, ranked)
        if trace is not None and hasattr(self.retrieval, "get_last_metrics"):
            metrics = self.retrieval.get_last_metrics()
            if metrics:
                trace.note(retrieval_perf=metrics)

        if mode == adaptive_router.RetrievalMode.MULTI_HOP and trace is not None:
            hops = self._extra_hop(db, aspects, merged, aspect_results, merge_ranked, top_k, allowed_groups, hybrid, trace)
            trace.note(hops=hops)
        combined = sorted(merged.values(), key=lambda item: float(item.get("rerank_score", item.get("score", 0))), reverse=True)
        # Use the weakest aspect match to trigger fallback rather than hiding an evidence gap in an average.
        weakest_score = min((row["score"] for row in aspect_results), default=0.0)
        kept = combined[:max(settings.RERANK_TOP_K, settings.TOP_K)]
        kept_ids = {id(item) for item in kept}
        # Every part keeps its own best passages; a global cut would drop the parts that score lower.
        for aspect in aspects:
            for item in [c for c in combined if c.get("question_aspect") == aspect][:PASSAGES_PER_ASPECT]:
                if id(item) not in kept_ids:
                    kept.append(item)
                    kept_ids.add(id(item))
        if getattr(settings, "RAG_SIBLING_EXPANSION_ENABLED", False):
            kept = self.retrieval.expand_evidence_with_siblings(db, kept)
        return kept, weakest_score, aspect_results

    @staticmethod
    def _internal_confidence(query: str, passages: List[Dict[str, Any]], aspect_results: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Confidence of the retrieved passages; for a multi-part question the weakest part caps it."""
        data = evidence_selection_service.compute_internal_confidence(query, passages)
        if len(aspect_results) > 1:
            data["aspects"] = aspect_results
            data["confidence"] = min(
                float(data["confidence"]),
                min((row["score"] for row in aspect_results), default=0.0),
            )
            data["should_trigger_tavily"] = any(
                row["score"] < retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD") or row["evidence_count"] == 0
                for row in aspect_results
            ) or data["should_trigger_tavily"]
            data["reason"] = "Per-part evidence assessment: " + "; ".join(
                f"{row['aspect'][:80]}={row['score']:.2f} ({row['evidence_count']} passages)" for row in aspect_results
            )
        return data

    def _corrective_retrieval(
        self, db: Session, query: str, assessment, passages: List[Dict[str, Any]],
        aspect_results: List[Dict[str, Any]], confidence_data: Dict[str, Any], document_match_score: float,
        allowed_groups, trace: StageTrace,
        intent: business_intent.BusinessIntent | None = None,
    ):
        """Bounded corrective rounds while the evidence stays insufficient: at most RAG_MAX_CORRECTIVE_ROUNDS
        rounds and MAX_CORRECTIVE_QUERIES follow-up queries per request, each round only while the
        optional-stage time budget lasts. The round fires for a named identifier or module absent from the
        passages, for a question part with no passage and for weak confidence (corrective_queries). A follow-up
        never repeats a first-round query (the question and each part's text). Retry passages are reranked
        against the ORIGINAL question (an uncovered part's own text for a part-specific follow-up), so the rerank
        boosts ("<identifier> <question>" would earn identifier bonuses) come from the question, not the follow-up.
        The effect of the follow-up's wording is small but not zero: rerank_kb adds its boosts to each candidate's
        retrieval score, which was computed for the follow-up query.
        Afterwards confidence, the assessment (both against the original question) and the per-part evidence
        counts are recomputed from the merged passages, so the web-fallback decisions that follow see the state
        after the retry. An uncovered part's score may rise to its own rerank score; the document match score is
        the weakest part score for a multi-part question and max(first round, best rerank against the question)
        for a single-part one. Covered parts keep their first-round scores. Each follow-up's retrieval and rerank
        run under the hard shared deadline (run_corrective_round, rag_stages/deadline.py); a round cut short by
        the deadline, the budget or a busy worker cap starts no further round. Returns (passages, assessment,
        confidence data, document match score)."""
        first_round = [query] + [str(row.get("aspect", "")) for row in aspect_results]
        if intent and len(aspect_results) == 1:
            first_round.append(business_intent.focused_query(query, intent))
        queried: Set[str] = set()
        part_scores: Dict[str, float] = {}
        rounds = 0
        while rounds < max(int(settings.RAG_MAX_CORRECTIVE_ROUNDS), 0) and not assessment.sufficient:
            remaining = MAX_CORRECTIVE_QUERIES - len(queried)
            weak_confidence = bool(confidence_data.get("should_trigger_tavily")) or float(
                confidence_data.get("confidence", 0.0) or 0.0
            ) < retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD")
            pending = [
                q for q in corrective_queries(
                    query, assessment.missing, max_queries=remaining, first_round=first_round,
                    weak_confidence=weak_confidence,
                    intent=intent,
                ) if q not in queried
            ] if remaining > 0 else []
            if not pending:
                break  # nothing to retry with: no stage, no recompute, state untouched
            if not trace.optional_budget_left():
                trace.note(corrective_skipped="budget")
                break
            before = len(queried)
            # Parts with no passage before the round (a single-part question's only part is the question).
            uncovered = {row["aspect"] for row in aspect_results if int(row["evidence_count"]) <= 0}
            # Each follow-up query is its own optional stage (inside run_corrective_round); the recompute
            # below is not optional work and is not charged to the optional budget.
            passages = run_corrective_round(
                self.retrieval.retrieve, reranking_service.rerank_kb, db, query, assessment, passages,
                allowed_groups, trace, max_queries=remaining, queried=queried, first_round=first_round,
                weak_confidence=weak_confidence, part_scores=part_scores,
                intent=intent,
            )
            issued = len(queried) - before
            if issued == 0:
                break
            rounds += 1
            with trace.stage("evidence_quality"):
                raised = False
                for row in aspect_results:
                    tagged = [p for p in passages if p.get("question_aspect") == row["aspect"]]
                    row["evidence_count"] = max(int(row["evidence_count"]), len(tagged))
                    # An uncovered part (or the only part) may rise to its own rerank score, never fall.
                    if (row["aspect"] in uncovered or len(aspect_results) == 1) and row["aspect"] in part_scores:
                        better = round(part_scores[row["aspect"]], 4)
                        if better > float(row["score"]):
                            row["score"] = better
                            raised = True
                if raised:
                    # The weakest part for a multi-part question; the one part's score for a single-part one.
                    document_match_score = max(
                        float(document_match_score), min(float(row["score"]) for row in aspect_results))
                confidence_data = self._internal_confidence(query, passages, aspect_results)
                assessment = assess_evidence(query, passages, aspect_results, confidence_data)
                passages = assessment.passages
            token_meter.record_retrieved([p for p in passages if p.get("corrective")])
            trace.note(
                corrective_rounds=rounds,
                evidence_sufficient=assessment.sufficient,
                missing=len(assessment.missing),
                duplicates_removed=assessment.duplicates_removed,
                release_conflicts=len(assessment.release_conflicts),
            )
            if issued < len(pending):
                break  # cut short (deadline, budget or no free worker slot): start no further optional step
        return passages, assessment, confidence_data, document_match_score

    def _select_retrieval_mode(self, routing_decision, cleaned_query: str, trace: StageTrace):
        """The adaptive router's mode for this question, or None (today's retrieval) when the router is off or the
        route is out of scope (mixed questions). LIGHTWEIGHT only after the probe found evidence for the question
        (routing_decision.retrieval_mode); a simple question that was not probed keeps the full retrieval path."""
        if not settings.ADAPTIVE_RAG_ROUTER_ENABLED or routing_decision.route == QueryRoute.MIXED_QUERY:
            return None
        if getattr(routing_decision, "retrieval_mode", None) == adaptive_router.RetrievalMode.LIGHTWEIGHT.value:
            mode = adaptive_router.RetrievalMode.LIGHTWEIGHT
        else:
            mode = adaptive_router.choose_mode(routing_decision.route, self.split_question_aspects(cleaned_query))
            if mode == adaptive_router.RetrievalMode.LIGHTWEIGHT:
                mode = adaptive_router.RetrievalMode.HYBRID
        trace.note(route_mode=mode.value, technical=adaptive_router.has_identifiers(cleaned_query))
        return mode

    def _extra_hop(
        self, db: Session, aspects: List[str], merged: Dict[str, Dict[str, Any]], aspect_results: List[Dict[str, Any]],
        merge_ranked, top_k: int, allowed_groups, hybrid: bool, trace: StageTrace,
    ) -> int:
        """Bounded follow-up retrieval for a multi-part question: at most RAG_MAX_EXTRA_HOPS rounds and
        RAG_MAX_HOP_QUERIES queries in total, each only while the optional-stage time budget lasts. Follow-up
        queries are built from identifiers the earlier passages mention and use the same access groups.
        The hop adds passages and raises a part's evidence count, never its score: a follow-up query
        ("<identifier> <part>") earns identifier bonuses in hybrid_search and rerank_kb, so its score is not a score
        for the part. The first-round part scores (and the weakest of them, the document match score) stay the
        inputs of the web-fallback and thin-evidence decisions.
        For the same reason its passages are capped at the lowest first-round passage score: they fill the places
        the first round left free and never push out, or rescore, a passage found for the question itself.
        Hard deadline (rag_stages/deadline.py): each follow-up's retrieval and rerank run in a worker and get only
        the optional budget that is left; the retrieval uses the worker's own database session, never `db`. A
        follow-up still running at the deadline is abandoned (its late result is never merged), and so is the hop
        when no worker slot is free; the passages collected so far are kept. A failing follow-up is skipped.
        Returns the number of rounds that ran at least one query."""
        retrieve = self.retrieval.hybrid_search if hybrid else self.retrieval.retrieve
        queried: Set[str] = set(aspects)
        remaining = max(int(settings.RAG_MAX_HOP_QUERIES), 0)
        rounds = 0
        stop = False

        def rank_score(item: Dict[str, Any]) -> float:
            return float(item.get("rerank_score", item.get("score", 0)) or 0)

        first_round_floor = min((rank_score(item) for item in merged.values()), default=0.0)
        for _ in range(max(int(settings.RAG_MAX_EXTRA_HOPS), 0)):
            ran = False
            for aspect in aspects:
                passages = [item for item in merged.values() if item.get("question_aspect") == aspect]
                for follow_up in adaptive_router.plan_extra_hop(aspect, passages, queried, remaining):
                    if remaining <= 0 or not trace.optional_budget_left():
                        break
                    with trace.stage("hop", optional=True):
                        step = deadline.run_optional_retrieval(
                            retrieve, reranking_service.rerank_kb, follow_up, trace,
                            top_k=top_k, allowed_groups=allowed_groups, top_n=settings.RERANK_TOP_K,
                        )
                    if step.issued:
                        queried.add(follow_up)
                        remaining -= 1
                        ran = True
                    if step.ranked is not None:
                        for item in step.ranked:
                            item["rerank_score"] = min(rank_score(item), first_round_floor)
                        merge_ranked(aspect, step.ranked)
                    if step.stop:
                        stop = True
                        break
                if stop:
                    break
            if not ran:
                break
            rounds += 1
            if stop:
                break
        if rounds:
            for row in aspect_results:
                row["evidence_count"] = max(
                    int(row["evidence_count"]),
                    sum(1 for item in merged.values() if item.get("question_aspect") == row["aspect"]),
                )
        return rounds

    @staticmethod
    def _external_search_aspects(query: str, aspect_results: List[Dict[str, Any]]) -> List[str]:
        """Parts to search outside the knowledge base: all of them, or the worst-covered few for a scenario question."""
        aspects = RAGService.split_question_aspects(query)
        if len(aspects) <= MAX_EXTERNAL_SEARCH_ASPECTS or not is_solution_design_question(query):
            return aspects
        weakest = sorted(aspect_results, key=lambda row: (row["score"], row["evidence_count"]))
        return [row["aspect"] for row in weakest[:MAX_EXTERNAL_SEARCH_ASPECTS]]

    @staticmethod
    def _ensure_aspect_coverage(
        selected: List[Dict[str, Any]],
        internal: List[Dict[str, Any]],
        aspects: List[Dict[str, Any]],
        interleave: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Keep a passage or an explicit non-citable retrieval-gap marker for each ask.
        interleave: put one passage per ask first, so a context limit trims extra passages, not whole asks.
        """
        output = list(selected or [])
        if interleave:
            lead, seen = [], set()
            for row in aspects:
                first = next((p for p in output + list(internal or []) if p.get("question_aspect") == row["aspect"]), None)
                if first is not None and id(first) not in seen:
                    lead.append(first)
                    seen.add(id(first))
            output = lead + [p for p in output if id(p) not in seen]
        for row in aspects:
            aspect = row["aspect"]
            if any(p.get("question_aspect") == aspect for p in output):
                continue
            candidate = next((p for p in internal if p.get("question_aspect") == aspect), None)
            if candidate:
                output.append(candidate)
            else:
                output.append({
                    "source_type": "retrieval_gap",
                    "question_aspect": aspect,
                    "retrieval_gap": True,
                    "chunk_text": "No relevant internal evidence was retrieved for this question part. This is not evidence that the SAP functionality is unsupported.",
                })
        return output

    # ------------------------------------------------------------------
    # Restriction/block scope handling
    # ------------------------------------------------------------------

    @staticmethod
    def _classify_scope(query: str) -> Optional[RestrictionScope]:
        if not getattr(settings, "RESTRICTION_SCOPE_ENABLED", True):
            return None
        scope = restriction_scope_classifier.classify(query)
        return scope if scope.is_restriction_query else None

    def _retrieve_scope_evidence(self, db: Session, scope: Optional[RestrictionScope], *, hybrid: bool = False,
                                 allowed_groups=None) -> List[Dict[str, Any]]:
        """Retrieve evidence per candidate block type with the existing hybrid retrieval + reranker."""
        if not scope:
            return []
        retrieve = self.retrieval.hybrid_search if hybrid else self.retrieval.retrieve
        per_category = max(1, int(getattr(settings, "RESTRICTION_SCOPE_PASSAGES_PER_CATEGORY", 1)))
        passages: List[Dict[str, Any]] = []
        for item in scope.retrieval_queries(limit=int(getattr(settings, "RESTRICTION_SCOPE_MAX_EXPANSIONS", 5))):
            try:
                candidates = retrieve(db, item["query"], top_k=10, allowed_groups=allowed_groups)
                ranked, _, _ = reranking_service.rerank_kb(item["query"], candidates, top_n=per_category)
            except Exception as exc:
                logger.warning("Scope retrieval for %s failed: %s", item["category"], exc)
                continue
            for row in ranked or []:
                tagged = dict(row)
                tagged["restriction_scope"] = item["category"]
                passages.append(tagged)
        return passages

    @staticmethod
    def _ensure_scope_coverage(selected: List[Dict[str, Any]], scope_passages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Add one passage per candidate block type that is not already in the selected evidence."""
        def key(p: Dict[str, Any]) -> str:
            return str(p.get("chunk_id") or p.get("candidate_id") or p.get("source_id") or (p.get("chunk_text") or "")[:160])

        output = list(selected or [])
        by_key = {key(p): p for p in output}
        for passage in scope_passages:
            existing = by_key.get(key(passage))
            if existing is not None:
                existing.setdefault("restriction_scope", passage.get("restriction_scope"))
                continue
            output.append(passage)
            by_key[key(passage)] = passage
        return output

    @staticmethod
    def _prepare_evidence(passages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Copy passages (retrieval caches share dicts) and number them E1..En for inline citation."""
        prepared = [dict(p) for p in (passages or [])]
        return assign_evidence_ids(prepared)

    @staticmethod
    def _generation_guidance(
        scope: Optional[RestrictionScope],
        passages: List[Dict[str, Any]],
        query: Optional[str] = None,
    ) -> Optional[str]:
        parts: List[str] = []
        if scope:
            parts.append(scope.prompt_guidance())
        if getattr(settings, "TECHNICAL_CLAIM_VALIDATION_ENABLED", True):
            try:
                conflicts = sap_identifier_validator.detect_evidence_conflicts(passages)
            except Exception as exc:
                logger.warning("Evidence conflict detection failed: %s", exc)
                conflicts = []
            if conflicts:
                lines = ["EVIDENCE CONFLICTS (state them; scope each claim to its source/release):"]
                for c in conflicts[:5]:
                    lines.append(
                        f"- {c['identifier']}: documented for use in {', '.join(c['documented_use_in'])}, "
                        f"but described as not available/obsolete in {', '.join(c['unavailable_in'])}."
                    )
                parts.append("\n".join(lines))
            if query:
                try:
                    from backend.app.services.sap_entity_service import sap_entity_service
                    from backend.app.services.sap_technical_patterns import (
                        extract_query_sap_identifiers,
                        extract_sap_identifiers,
                    )
                    joined_passages = "\n".join(
                        str(p.get("chunk_text") or p.get("content") or p.get("text") or "")
                        for p in (passages or [])
                    )
                    requested_ids = extract_query_sap_identifiers(query)
                    unverified_requested: List[str] = []
                    verified_notes: List[str] = []
                    seen_notes: set[str] = set()

                    def _add_entity_note(code: str) -> None:
                        up = code.upper()
                        if up in seen_notes:
                            return
                        entity = sap_entity_service.lookup_entity(up)
                        if not entity:
                            return
                        desc = str(entity.get("description") or "").strip()
                        use = str(entity.get("standard_use") or "").strip()
                        summary = f"{desc} ({use})" if desc and use else (desc or use)
                        if summary:
                            seen_notes.add(up)
                            verified_notes.append(f"- {up}: {summary}")

                    for ident in requested_ids:
                        in_passages = bool(
                            re.search(rf"(?<![A-Za-z0-9_]){re.escape(ident)}(?![A-Za-z0-9_])", joined_passages, re.IGNORECASE)
                        )
                        entity = sap_entity_service.lookup_entity(ident)
                        if not in_passages and not entity:
                            unverified_requested.append(ident.upper())
                        elif entity:
                            _add_entity_note(ident)

                    for pid in extract_sap_identifiers(joined_passages):
                        if len(verified_notes) >= 6:
                            break
                        _add_entity_note(pid)

                    if unverified_requested:
                        parts.append(
                            "UNVERIFIED REQUESTED IDENTIFIERS (not found in retrieved evidence or the verified SAP catalogue):\n"
                            f"- {', '.join(unverified_requested)}: Do NOT guess or infer functional definitions, item classes, "
                            "or configuration roles for these identifiers from general knowledge or naming patterns; "
                            'respond with "Not verified in the available SAP BRIM knowledge base." for each unverified identifier.'
                        )
                    if verified_notes:
                        parts.append(
                            "VERIFIED SAP OBJECT DEFINITIONS (keep each identifier's function strictly bound to its "
                            "documented role; do not cross-attribute functions from adjacent table rows, do not "
                            "substitute monitoring/display transactions for billing/invoicing execution transactions, "
                            "and use exact ASCII SAP identifiers only):\n"
                            + "\n".join(verified_notes)
                        )
                except Exception as exc:
                    logger.warning("Identifier guidance generation failed: %s", exc)
        return "\n\n".join(p for p in parts if p) or None

    @staticmethod
    def _verified_token_events(text: str, words_per_event: int = 8) -> Generator[Dict[str, Any], None, None]:
        """Emit already-verified answer text as token events, a few words at a time."""
        pieces = re.findall(r"\S+\s*|\s+", text or "")
        for i in range(0, len(pieces), words_per_event):
            yield {"type": "token", "content": "".join(pieces[i:i + words_per_event])}

    @staticmethod
    def _verification_rank(verification: Dict[str, Any]):
        critical = len(verification.get("critical_failures") or []) + len(verification.get("contradicted_claims") or [])
        return (critical, -float(verification.get("grounding_score") or 0.0))

    def _finalize_answer(
        self,
        query: str,
        answer: str,
        passages: List[Dict[str, Any]],
        source_type: str,
        scope: Optional[RestrictionScope],
        guidance: Optional[str],
        verification: Optional[Dict[str, Any]] = None,
        answer_plan=None,
        posting_required: bool = False,
        allow_repair: bool = True,
        required_parts: tuple[str, ...] = (),
    ):
        """Verify -> repair once -> deterministic guard -> re-verify before publication.
        In reference mode factual grounding stays diagnostic. The transaction guard and explicit
        completeness checks still apply. The evidence policy opts into strict grounding per request."""
        clean_answer = clean_client_answer(answer)
        if verification is None or clean_answer != answer:
            answer = clean_answer
            verification = grounding_service.verify_answer(query, answer, passages, source_type=source_type)
        reference = effective_reference_mode()
        repair = {"attempted": False, "adopted": False, "guard_applied": False, "removed_claims": 0}
        def completion_checks(text, report):
            checks = business_intent.check_postings(text)[0] if posting_required else ()
            if calculation_failures(text):
                checks += ("Correct explicit calculations and state any rounding or assumptions.",)
            if contradictory_statements(report.get("claims") or []):
                checks += ("Resolve conflicting statements against the applicable SAP scope and evidence.",)
            if required_parts and usable_passages(passages):
                _, missing = answered_parts(query, list(required_parts), report)
                checks += tuple(f"Address this requested part from evidence: {part[:160]}" for part in missing[:3])
            return checks

        issues = completion_checks(answer, verification)
        request_deadline = current_deadline()
        if (
            (not reference and not verification.get("passes_grounding_gate") or issues)
            and settings.MAX_GROUNDING_REPAIR_ATTEMPTS > 0
            and allow_repair
            and (request_deadline is None or request_deadline.remaining() > 0)
        ):
            repair["attempted"] = True
            revised = llm_service.repair_answer(
                query=query,
                candidate_answer=answer,
                unsupported_claims=verification.get("unsupported_claims", []),
                critical_unsupported_ids=verification.get("critical_unsupported_claims", []),
                evidence=passages,
                source_type=source_type,
                critical_failures=verification.get("critical_failures", []),
                guidance=guidance,
                answer_plan=answer_plan,
                **({"revision_checks": issues} if issues else {}),
            )
            if revised and len(revised.strip()) > 30 and revised.strip() != answer.strip():
                revised = clean_client_answer(revised)
                revised_verification = grounding_service.verify_answer(query, revised, passages, source_type=source_type)
                # A completeness repair has to fix a check without introducing a new defect or critical claim.
                revised_issues = completion_checks(revised, revised_verification)
                before, after = self._verification_rank(verification), self._verification_rank(revised_verification)
                if set(revised_issues) < set(issues):
                    acceptable = after[0] <= before[0] and (reference or after <= before)
                else:
                    acceptable = (
                        revised_issues == issues and after <= before and not reference
                        and not verification.get("passes_grounding_gate")
                    )
                if acceptable:
                    answer, verification = revised, revised_verification
                    repair["adopted"] = True
        _, balanced_answer = business_intent.check_postings(answer)
        if balanced_answer != answer:
            answer = balanced_answer
            verification = grounding_service.verify_answer(query, answer, passages, source_type=source_type)
            repair["guard_applied"] = True
        failures = list(verification.get("critical_failures") or [])
        claims = verification.get("claims") or [
            {"claim": statement} for statement in grounding_service._extract_sentences(answer)
        ]
        failures.extend(unsupported_exact_names(claims, passages))
        failures.extend(unsupported_deployment_claims(query, claims, passages))
        if posting_required:
            failures.extend(business_intent.unsupported_posting_details(claims, passages))
        failures.extend(calculation_failures(answer))
        failures.extend(contradictory_statements(verification.get("claims") or []))
        if reference:
            from backend.app.services.transaction_guard import guard_transaction_claims
            transaction_guard = guard_transaction_claims(
                query, answer, passages, knows_identifier=getattr(self.retrieval, "knows_identifier", None),
                include_notes=False,
            )
            failures.extend(transaction_guard.get("failures") or [])
        # Reference mode: a claim that contradicts a reference passage is usually the expert correcting that
        # reference, so contradiction verdicts stay diagnostic; exact-identifier and publication failures still apply.
        contradicted = [] if reference else list(verification.get("contradicted_claims") or [])
        if failures or contradicted:
            guarded = apply_guard(
                answer, {**verification, "critical_failures": failures, "contradicted_claims": contradicted},
                include_notes=False,
            )
            if guarded["removed_claims"]:
                answer = guarded["answer"]
                verification = grounding_service.verify_answer(query, answer, passages, source_type=source_type)
                repair.update(guard_applied=True, removed_claims=len(guarded["removed_claims"]),
                              guard_reasons=sorted({failure["status"] for failure in failures if failure.get("status")}))
                answer = self._ask_scope_question(answer, scope)

        final_answer = remove_unsupported_citations(answer, verification, valid_ids(passages))
        if final_answer != answer:
            verification = grounding_service.verify_answer(query, final_answer, passages, source_type=source_type)
        if reference and repair["guard_applied"]:
            verification = {**verification, "passes_grounding_gate": False, "verification_status": "unverified"}
        if not getattr(settings, "INLINE_EVIDENCE_MARKERS_ENABLED", True):
            final_answer = strip_markers(final_answer)

        status = verification.get("verification_status", "partial")
        if repair["guard_applied"] and status == "verified":
            # The original procedure was not verified; only a reduced answer is.
            status = "partial"
        final_answer = filter_generated_links(clean_client_answer(final_answer))
        return final_answer, verification, repair, status

    @staticmethod
    def _ask_scope_question(answer: str, scope: Optional[RestrictionScope]) -> str:
        """After the guard removed claims: when the restriction type is ambiguous, the removed procedure depends on
        it, so end with the scope's single clarifying question (or ask only that when nothing is left)."""
        question = scope.clarification_question if scope and scope.ambiguous else None
        if not strip_markers(answer or "").strip():
            return question or UNRESOLVED_ANSWER
        if not question or question.lower()[:40] in answer.lower():
            return answer
        return f"{answer.rstrip()}\n\n{question}"

    @staticmethod
    def _attach_answer_style(validation_audit, answer_plan) -> None:
        """Record the layout decision in the admin-only audit (never sent to regular users)."""
        if isinstance(validation_audit, dict) and answer_plan is not None:
            validation_audit["answer_style"] = answer_plan.model_dump()

    def _validation_audit(self, query, document_match_score, passages, verification, aspects, scope, repair) -> Dict[str, Any]:
        try:
            report = confidence_scoring.build_report(
                retrieval_relevance=document_match_score,
                passages=passages,
                verification=verification,
                aspects=aspects,
                scope=scope,
                repair=repair,
            )
            confidence_scoring.log_report(report, query)
            return report
        except Exception as exc:
            logger.warning("Validation audit could not be built: %s", exc)
            return {"decision": "unknown", "error": str(exc)}

    @staticmethod
    def _should_auto_compare(document_match_score: float, confidence_data: Dict[str, Any]) -> bool:
        """Weak document evidence may trigger the GitHub/web comparator, but only when an operator has
        explicitly enabled an extra source (AUDIT_REPORT F-49); the default flags never do."""
        threshold = retrieval_threshold("DOCUMENT_MATCH_THRESHOLD")
        sources_enabled = bool(
            getattr(settings, "REPO_SOURCE_ENABLED", False) or getattr(settings, "MULTI_SOURCE_COMPARE_ENABLED", False)
        )
        return bool(
            getattr(settings, "AUTO_MULTI_SOURCE_FALLBACK", True)
            and sources_enabled
            and (
                float(document_match_score) < threshold
                or confidence_data.get("should_trigger_tavily", False)
            )
        )

    @staticmethod
    def _should_trigger_web_fallback(document_match_score: float, confidence_data: Dict[str, Any]) -> bool:
        """Search the web when retrieval is weak, independently of repository comparison settings."""
        return bool(
            getattr(settings, "AUTO_MULTI_SOURCE_FALLBACK", True)
            and getattr(settings, "WEB_FALLBACK_ENABLED", True)
            and (
                float(document_match_score) < retrieval_threshold("DOCUMENT_MATCH_THRESHOLD")
                or confidence_data.get("should_trigger_tavily", False)
            )
        )

    @property
    def comparator(self):
        if self._comparator is None:
            from backend.app.retrieval.multi_source_compare import multi_source_comparator
            self._comparator = multi_source_comparator
        return self._comparator

    @comparator.setter
    def comparator(self, value):
        self._comparator = value

    def _format_repo_citation(self, raw_chunk: Dict[str, Any]) -> Dict[str, Any]:
        """Formats a GitHub repository chunk into backward-compatible citation schema."""
        repo_url = raw_chunk.get("repo_url", "")
        file_path = raw_chunk.get("file_path", "")
        repo_owner_name = repo_url.replace("https://github.com/", "").strip("/")
        source_label = f"GitHub: {repo_owner_name} ({file_path})" if file_path else f"GitHub: {repo_owner_name}"
        
        return {
            "source_type": "github_repo",
            "source": source_label,
            "repo_url": repo_url,
            "file_path": file_path,
            "commit_hash": raw_chunk.get("commit_hash", ""),
            "license": raw_chunk.get("license", "unknown"),
            "score": raw_chunk.get("score", 0.0),
            "chunk_id": raw_chunk.get("candidate_id") or raw_chunk.get("chunk_id", ""),
            "title": f"{repo_owner_name} - {file_path}"
        }

    @staticmethod
    def _format_kb_citation(raw_chunk: Dict[str, Any]) -> Dict[str, Any]:
        """Create a safe, stable citation for a retrieved knowledge-base chunk."""
        raw_document = str(raw_chunk.get("document_name") or raw_chunk.get("title") or "SAP BRIM Documentation")
        # Retrieval records must never turn a local source path into an API response.
        document = re.split(r"[\\\\/]", raw_document)[-1]
        page = raw_chunk.get("page_number", 1) or 1
        snippet = (raw_chunk.get("snippet") or raw_chunk.get("chunk_text") or "").replace("\ufffd", "-").strip()
        return {
            "source_type": "knowledge_base",
            # Normalized evidence keeps the chunk ID as source_id; without it, distinct chunks
            # from the same page would be merged into one citation by _dedupe_citations.
            "chunk_id": str(raw_chunk.get("chunk_id") or raw_chunk.get("id") or raw_chunk.get("source_id") or ""),
            "document": document,
            "page": page,
            "section": raw_chunk.get("section", "") or f"Page {page}",
            "score": round(float(raw_chunk.get("relevance_score", raw_chunk.get("rerank_score", raw_chunk.get("score", 0.0)))), 4),
            "snippet": snippet,
        }

    @staticmethod
    def _dedupe_citations(citations: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Keep one citation per stable chunk (or document/page fallback)."""
        seen = set()
        unique = []
        for citation in citations:
            key = citation.get("chunk_id") or (
                citation.get("source_type", "knowledge_base"),
                citation.get("document", citation.get("source", "")),
                citation.get("page", 1),
                citation.get("section", ""),
            )
            if key not in seen:
                seen.add(key)
                unique.append(citation)
        return unique

    @staticmethod
    def _comparison_summary(comp_result: Dict[str, Any]) -> Dict[str, Any]:
        """Return compact per-source scores and winner details for the API/UI."""
        source_scores: Dict[str, float] = {}
        for candidate in comp_result.get("all_candidates", []):
            if candidate.get("is_eligible"):
                kind = candidate.get("source_type", "unknown")
                source_scores[kind] = max(
                    source_scores.get(kind, 0.0), float(candidate.get("final_score", 0.0))
                )
        comparison = comp_result.get("comparison", {})
        return {
            "source_scores": source_scores,
            "comparison_audit": {
                "sources_compared": comparison.get("sources_compared", []),
                "threshold": comparison.get("threshold", 0.0),
                "winning_source_type": comparison.get("winning_source_type", "insufficient"),
                "winning_score": comparison.get("final_score", 0.0),
                "selection_reason": comparison.get("selection_reason", ""),
                "scores_by_source": source_scores,
            },
        }

    def _generate_grounded_answer(
        self,
        query: str,
        passages: List[Dict[str, Any]],
        source_type: str = "knowledge_base",
        guidance: Optional[str] = None,
        answer_plan=None,
        chat_history: Optional[List[Dict[str, Any]]] = None,
        historical_memory: Optional[List[Dict[str, Any]]] = None,
        summary: Optional[str] = None,
        regeneration_index: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Generates candidate answer and runs claim grounding verification."""
        generation = GenerationResult()
        candidate_answer = llm_service.generate_answer(
            query, passages, source_type=source_type, guidance=guidance, answer_plan=answer_plan,
            chat_history=chat_history, historical_memory=historical_memory, summary=summary,
            result=generation,
            regeneration_index=regeneration_index,
        )
        if generation.available is False:
            return {
                "answer": UNAVAILABLE_RESPONSE,
                "grounded_score": None,
                "verification_status": "unavailable",
                "passes_grounding_gate": False,
                "unsupported_claims": [],
                "critical_unsupported_claims": [],
                "citations": [],
                "insufficient_evidence": not bool(passages),
                "verification": {
                    "grounding_score": None,
                    "verification_status": "unavailable",
                    "passes_grounding_gate": False,
                    "unsupported_claims": [],
                    "critical_unsupported_claims": [],
                },
                "generation": generation,
            }
        candidate_answer = clean_client_answer(candidate_answer)
        verification = grounding_service.verify_answer(query, candidate_answer, passages, source_type=source_type)
        return {
            "answer": candidate_answer,
            "grounded_score": verification.get("grounding_score", 0.85),
            "verification_status": verification.get("verification_status", "verified"),
            "passes_grounding_gate": verification.get("passes_grounding_gate", False),
            "unsupported_claims": verification.get("unsupported_claims", []),
            "critical_unsupported_claims": verification.get("critical_unsupported_claims", []),
            "citations": [],
            "insufficient_evidence": not bool(passages),
            "verification": verification,
            "generation": generation,
        }

    @staticmethod
    def _generation_diagnostics(
        generation: GenerationResult,
        retrieved: List[Dict[str, Any]],
        passages: List[Dict[str, Any]],
        final_answer: str,
        candidate_answer: str,
        repair_info: Dict[str, Any],
        answer_plan,
        elapsed_ms: float,
    ) -> Dict[str, Any]:
        """Admin-only diagnostics for one answer, from this request's own GenerationResult."""
        return {
            "correlation_id": str(uuid.uuid4()),
            "model_used": generation.model,
            "provider_used": generation.provider,
            "query_complexity": answer_plan.model_dump().get("archetype", "unknown") if answer_plan else "unknown",
            "retrieved_chunks_count": len(retrieved),
            "final_context_chunks_count": len(passages),
            "estimated_input_tokens": generation.estimated_input_tokens,
            "estimated_output_tokens": len(final_answer.split()) * 4 // 3,
            "configured_output_token_limit": generation.max_output_tokens,
            "finish_reason": generation.finish_reason,
            "is_truncated": generation.is_truncated,
            "was_continued": generation.was_continued,
            "failed_over": generation.failed_over,
            "generation_available": generation.available,
            "failure_category": generation.failure_category,
            "providers_considered": list(generation.providers_considered),
            "providers_attempted": list(generation.providers_attempted),
            "post_processing_modified": bool(repair_info.get("guard_applied", False) or final_answer != candidate_answer),
            "elapsed_time_ms": elapsed_ms,
        }

    def _unavailable_result(
        self,
        *,
        route: str,
        generation: GenerationResult,
        retrieved: List[Dict[str, Any]],
        passages: List[Dict[str, Any]],
        answer_plan,
        elapsed_ms: float,
        kb_score: float = 0.0,
        answer: str = UNAVAILABLE_RESPONSE,
    ) -> Dict[str, Any]:
        """Stable API-compatible response when generation or grounding cannot produce an answer."""
        diagnostics = self._generation_diagnostics(
            generation, retrieved, passages, answer, "", {"attempted": False}, answer_plan, elapsed_ms
        )
        diagnostics["failure_category"] = generation.failure_category or "verification_rejected"
        return {
            "answer": answer,
            "route": route,
            "source_type": "unavailable",
            "grounding_score": None,
            "grounded_score": None,
            "is_in_rag_pipeline": False,
            "kb_score": round(kb_score, 4),
            "web_score": 0.0,
            "winning_score": 0.0,
            "source_scores": {},
            "selected_source": "unavailable",
            "verification_status": "unavailable",
            "internal_evidence_confidence": None,
            "selected_evidence_quality": 0.0,
            "external_search_used": False,
            "citations": [],
            "web_sources": [],
            "images": [],
            "follow_up_questions": [],
            "selection_summary": "A verified response could not be generated.",
            "model_used": generation.model,
            "provider_used": generation.provider,
            "failed_over": generation.failed_over,
            "repair_count": 0,
            "shadow_audit": None,
            "comparison_audit": None,
            "answer_decision": "unavailable",
            "validation_audit": {"decision": "unavailable"},
            "diagnostics": diagnostics,
        }

    @staticmethod
    def _web_passages(*groups: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        """Web evidence with a URL from the given passage lists, first occurrence of each URL."""
        seen, passages = set(), []
        for group in groups:
            for passage in group or []:
                url = passage.get("url")
                if passage.get("source_type") == "web" and url and url not in seen:
                    seen.add(url)
                    passages.append(passage)
        return passages

    def _final_web_search(self, query: str, *known: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        """Approved SAP web results for the last fallback: those this request already fetched, else a new search."""
        passages = self._web_passages(*known)
        if passages or not settings.WEB_FALLBACK_ENABLED:
            return passages
        try:
            return self._web_passages(web_search_service.search_sap_authoritative(query))
        except Exception as exc:
            logger.warning("Final web-search fallback failed (%s)", type(exc).__name__)
            return []

    @staticmethod
    def _source_link(passage: Dict[str, Any]) -> str:
        """Markdown link to a web source; the title cannot break the link syntax."""
        title = re.sub(r"[\[\]()*_`#]", "", str(passage.get("title") or passage.get("domain") or "SAP source")).strip()
        url = str(passage.get("url") or "").replace(" ", "%20").replace("(", "%28").replace(")", "%29")
        return f"[{title or 'SAP source'}]({url})"

    @staticmethod
    def _filter_source_links(text: str) -> str:
        """Web results are restricted to approved SAP domains, so their links may be shown."""
        hosts = ",".join([settings.ALLOWED_LINK_HOSTS, *APPROVED_SAP_DOMAINS])
        return filter_generated_links(text, allowed_hosts=hosts)

    @staticmethod
    def _readable_sentences(passage: Dict[str, Any]) -> List[str]:
        """Extract readable prose while removing common SAP Help navigation and TOC artefacts."""
        title = str(passage.get("title") or "")
        body = str(passage.get("chunk_text") or "")
        if title and body.startswith(title):
            body = body[len(title):]

        # Search snippets and extracted PDF/HTML text can contain either the Unicode replacement
        # character or its UTF-8-decoded mojibake spelling. Normalize both before navigation checks.
        text = f"{passage.get('snippet') or ''}\n{body}"
        text = text.replace("\ufffd", "'").replace("ï¿½", "'").replace("’", "'")
        text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
        text = re.sub(r"\.{4,}|…{2,}|[#>|*`_]+", " ", text)
        text = re.sub(r"\s+", " ", text).strip()

        sentences, seen = [], set()
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            sentence = sentence.strip(" :;-")
            words = sentence.split()
            key = sentence.lower()
            if not 6 <= len(words) <= 60 or key in seen or sentence.endswith("?"):
                continue
            if sum(word.isalpha() for word in words) < 0.6 * len(words):
                continue
            if WEB_NAVIGATION_TEXT.search(sentence):
                continue
            seen.add(key)
            sentences.append(sentence)
        return sentences

    def _relevant_excerpt(self, query: str, passage: Dict[str, Any], max_chars: int = 420):
        """Return a relevance score and up to two supported prose sentences in page order.

        The general content-term matcher intentionally treats broad product words such as SAP and
        BRIM as low-information terms. For a query explicitly about SAP BRIM, retain that named
        product as a strong domain anchor so concise overview pages are not discarded merely
        because their prose uses the product name rather than repeating the query's wording.
        """
        terms = set(content_terms(query))
        query_has_brim_anchor = bool(
            re.search(r"\b(?:sap\s+brim|sap\s+billing\s+and\s+revenue\s+innovation\s+management)\b", query, re.I)
        )
        brim_passage_anchor = re.compile(
            r"\b(?:sap\s+brim|sap\s+billing\s+and\s+revenue\s+innovation\s+management(?:\s*\(brim\))?|brim)\b",
            re.I,
        )

        scored = []
        for index, sentence in enumerate(self._readable_sentences(passage)):
            lexical_score = len(terms & set(content_terms(sentence)))
            domain_score = 2 if query_has_brim_anchor and brim_passage_anchor.search(sentence) else 0
            score = lexical_score + domain_score
            if score > 0:
                scored.append((score, index, sentence))

        best = sorted(scored, key=lambda row: (-row[0], row[1]))[:2]
        excerpt = " ".join(sentence for _, _, sentence in sorted(best, key=lambda row: row[1]))
        if len(excerpt) > max_chars:
            excerpt = excerpt[:max_chars].rsplit(" ", 1)[0] + "..."
        return sum(score for score, _, _ in best), excerpt

    def _web_fallback_answer(self, query: str, passages: List[Dict[str, Any]]) -> str:
        """Build a source-linked fallback from relevant SAP prose, ranked by evidence overlap."""
        ranked = sorted(
            ((*self._relevant_excerpt(query, passage), index, passage) for index, passage in enumerate(passages)),
            key=lambda row: (-row[0], row[2]),
        )
        # A single generic overlap (for example, "functions") is not enough for a multi-term question.
        min_score = 2 if len(set(content_terms(query))) >= 3 else 1
        relevant = [row for row in ranked if row[0] >= min_score] or ranked

        items = []
        for number, (_, excerpt, _, passage) in enumerate(relevant[:WEB_FALLBACK_MAX_SOURCES], start=1):
            domain = passage.get("domain") or ""
            line = f"{number}. **{self._source_link(passage)}**" + (f" ({domain})" if domain else "")
            items.append(f"{line}\n   {excerpt}" if excerpt else line)

        body = f"{WEB_FALLBACK_INTRO}\n\n### What SAP sources say\n\n" + "\n".join(items)
        return self._filter_source_links(body)

    def _web_fallback_result(
        self, *, query: str, route: str, generation: GenerationResult, retrieved: List[Dict[str, Any]],
        passages: List[Dict[str, Any]], answer_plan, elapsed_ms: float, kb_score: float,
    ) -> Dict[str, Any]:
        """Final fallback after every LLM tier failed: approved SAP web sources, never reported as verified."""
        answer = self._web_fallback_answer(query, passages)
        result = self._unavailable_result(
            route=route, generation=generation, retrieved=retrieved, passages=passages,
            answer_plan=answer_plan, elapsed_ms=elapsed_ms, kb_score=kb_score, answer=answer,
        )
        _, web_sources = self._build_citations(passages)
        result["diagnostics"]["fallback"] = "web_search"
        result.update({
            "source_type": "web",
            "selected_source": "web",
            "verification_status": "unverified",
            "external_search_used": True,
            "web_sources": web_sources,
            "follow_up_questions": followup_service.generate_starter_followups(),
            "selection_summary": "No LLM tier could generate an answer; answered from approved SAP web sources.",
            "answer_decision": "web_search_fallback",
            "validation_audit": {"decision": "web_search_fallback"},
        })
        return result

    def _publish_unverified(
        self,
        query: str,
        answer: str,
        verification: Dict[str, Any],
        passages: List[Dict[str, Any]],
        source_type: str,
        scope: Optional[RestrictionScope],
    ):
        """
        An answer that still fails the grounding gate after repair (and the web retry) is published rather
        than replaced by an error. Omit unresolved technical instructions and retain a concise caveat when needed.
        """
        unconfirmed = set(verification.get("critical_unsupported_claims") or [])
        failures = list(verification.get("critical_failures") or [])
        for claim in verification.get("claims") or []:
            identifiers = sorted(unconfirmed.intersection(claim.get("unsupported_technical_ids") or []))
            if identifiers and claim.get("claim"):
                failures.append({"claim": claim["claim"], "identifier": identifiers[0], "status": "unconfirmed_identifier"})
        reduced = False
        if failures or verification.get("contradicted_claims"):
            guarded = apply_guard(
                answer,
                {**verification, "critical_failures": failures},
                allowed_evidence_ids=valid_ids(passages),
                include_notes=False,
            )
            if guarded["applied"]:
                reduced = bool(guarded["removed_claims"])
                answer = guarded["answer"]
                verification = grounding_service.verify_answer(query, answer, passages, source_type=source_type)
                if not getattr(settings, "INLINE_EVIDENCE_MARKERS_ENABLED", True):
                    answer = strip_markers(answer)

        status = verification.get("verification_status")
        if status not in ("partial", "unverified"):
            status = "partial" if status == "verified" else "unverified"
        answer = filter_generated_links(clean_client_answer(answer))
        if answer and any(row.get("release_applicability") == "mismatch" for row in verification.get("claims") or []):
            answer = f"{answer}\n\n{UNVERIFIED_ANSWER_NOTE}"
        if not answer or reduced:
            answer = self._ask_scope_question(answer, scope)
        web_sources = self._web_passages(passages)[:WEB_FALLBACK_MAX_SOURCES]
        if web_sources:
            links = "\n".join(f"- {self._source_link(passage)}" for passage in web_sources)
            answer += f"\n\n**Related SAP references**\n{self._filter_source_links(links)}"
        return answer, verification, status

    @staticmethod
    def _apply_claim_policy(
        query: str,
        answer: str,
        verification: Dict[str, Any],
        passages: List[Dict[str, Any]],
        source_type: str,
        request_parts: tuple[str, ...] = (),
    ):
        """
        Claim policy (AC1) for a policy-active request, decided from the FINAL verification (after repair, the
        guard and the strict web retry). Returns (outcome, answer, verification):
        - CLARIFICATION and FULL: the answer and its verification unchanged;
        - PARTIAL: the answer trimmed to its kept (supported, qualified, clarifying) sentences, which are verified
          again; the outcome is decided again from that result, and when a part is still answered the trimmed
          answer is returned with a note: the unanswered parts of a multi-part question by name, the generic line
          for a single-part question, or (every part answered) that unverifiable statements were removed;
        - NONE: no question part is answered by a supported claim (also after trimming), or the trim keeps no
          sentence at all (a note alone is never published or billed); the caller abstains.
        The parts are only what the user wrote (user_question_parts): the synthetic retrieval aspects of a design or
        incident question are never parts, so they never need answering and never appear in the note.
        The note is system text, appended after the verification like the unverified notice, so it is never
        verified and can never "answer" the part it names.
        """
        parts = list(request_parts) or RAGService.user_question_parts(query)
        outcome = classify_outcome(query, parts, verification)
        if outcome != PolicyOutcome.PARTIAL:
            return outcome, answer, verification
        trimmed, _ = trim_answer(answer, verification)
        trimmed_verification = grounding_service.verify_answer(query, trimmed, passages, source_type=source_type)
        if classify_outcome(query, parts, trimmed_verification) in (PolicyOutcome.NONE, PolicyOutcome.CLARIFICATION):
            return PolicyOutcome.NONE, answer, trimmed_verification
        _, unanswered = answered_parts(query, parts, trimmed_verification)
        # Trimmed again against its own verification: only sentences kept by the final result are published.
        published = build_partial_answer(
            trimmed, trimmed_verification, unanswered, single_part=len(parts) <= 1,
        )
        if not published:
            # Invariant: a partial answer keeps at least one sentence; a trim that keeps nothing is the free abstain.
            return PolicyOutcome.NONE, answer, trimmed_verification
        return PolicyOutcome.PARTIAL, published, trimmed_verification

    def query(self, query: str, db: Optional[Session] = None) -> Dict[str, Any]:
        """Synchronous query convenience entrypoint (scripts, tests). Without a session it opens one and always
        closes it; a database problem is raised, never hidden behind a mock session (audit AI-26)."""
        if db is not None:
            return self.process_query(db=db, query=query)
        from backend.app.database import SessionLocal
        with SessionLocal() as session:
            return self.process_query(db=session, query=query)

    def process_query(
        self,
        db: Session,
        query: str,
        chat_history: Optional[List[Dict[str, Any]]] = None,
        user: Optional[Any] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
        chat_id: Optional[str] = None,
        regeneration_index: Optional[int] = None,
        *,
        include_internal_release_metadata: bool = False,
    ) -> Dict[str, Any]:
        """Synchronous execution of the verified RAG pipeline with enterprise security enforcement."""
        start_time = time.perf_counter()
        # 0. Resolve user identity and role
        user_id = getattr(user, "id", None) if user else None
        # Document-level access control: only documents sharing the caller's groups are retrieved (F-01).
        access_groups = retrieval_groups(user)
        has_attachments = bool(attachments)

        if chat_id and chat_history is None:
            chat_history = conversation_memory_service.get_recent_messages(db, chat_id, limit=20)
        identity = classify_identity(query, chat_history)
        if identity:
            profile = identity_payload(identity, user=user, history=chat_history, mode="scholar")
            if not identity.remainder:
                return profile
            result = self.process_query(db, identity.remainder, chat_history=chat_history, user=user,
                attachments=attachments, chat_id=chat_id, regeneration_index=regeneration_index,
                include_internal_release_metadata=include_internal_release_metadata)
            return {**result, "answer": profile["answer"] + "\n\n" + result["answer"]}

        # Strict 20-message conversation context window
        if chat_id and chat_history is None:
            chat_history = conversation_memory_service.get_recent_messages(db, chat_id, limit=20)
        elif chat_history:
            chat_history = chat_history[-20:]

        historical_memory: List[Dict[str, Any]] = []

        # Check for conversation memory intent (exact first question, history recall, cross-conversation)
        memory_intent = conversation_memory_service.classify_intent(query, chat_history=chat_history)
        summary = (
            conversation_memory_service.get_chat_summary(db, chat_id)
            if chat_id and _needs_conversation_summary(memory_intent, chat_history) else None
        )

        if memory_intent == MemoryIntent.FIRST_MESSAGE_LOOKUP:
            first_msg = conversation_memory_service.get_first_user_message(db, chat_id) if chat_id else None
            if first_msg:
                first_clean = re.sub(r"^\[Attached:.*?\]\n\n", "", first_msg["content"].strip(), flags=re.DOTALL)
                ts_str = first_msg["created_at"].strftime("%Y-%m-%d %H:%M:%S UTC") if isinstance(first_msg["created_at"], datetime) else str(first_msg["created_at"])
                ans_text = (
                    f"Your first question in this chat was:\n\n"
                    f"> \"{first_clean}\"\n\n"
                    f"*(Sent: {ts_str}, Message ID: `{first_msg['id']}`)*"
                )
            else:
                ans_text = "There are no previous questions recorded in this conversation."

            follow_ups = followup_service.generate_starter_followups()
            return {
                "answer": ans_text,
                "source_type": "conversation_memory",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 1.0,
                "selected_source": "conversation_memory",
                "verification_status": "unverified",
                "internal_evidence_confidence": 1.0,
                "selected_evidence_quality": 1.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": follow_ups,
                "selection_summary": "Retrieved first user question from conversation history."
            }

        if memory_intent == MemoryIntent.LAST_MESSAGE_LOOKUP:
            last_msg = conversation_memory_service.get_last_user_message(db, chat_id) if chat_id else None
            if last_msg:
                last_clean = re.sub(r"^\[Attached:.*?\]\n\n", "", last_msg["content"].strip(), flags=re.DOTALL)
                ts_str = last_msg["created_at"].strftime("%Y-%m-%d %H:%M:%S UTC") if isinstance(last_msg["created_at"], datetime) else str(last_msg["created_at"])
                ans_text = (
                    f"Your last question prior to this was:\n\n"
                    f"> \"{last_clean}\"\n\n"
                    f"*(Sent: {ts_str}, Message ID: `{last_msg['id']}`)*"
                )
            else:
                ans_text = "There are no prior messages found in this conversation."

            follow_ups = followup_service.generate_starter_followups()
            return {
                "answer": ans_text,
                "source_type": "conversation_memory",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 1.0,
                "selected_source": "conversation_memory",
                "verification_status": "unverified",
                "internal_evidence_confidence": 1.0,
                "selected_evidence_quality": 1.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": follow_ups,
                "selection_summary": "Retrieved last message directly from conversation history."
            }

        if memory_intent == MemoryIntent.CROSS_CONVERSATION_RECALL:
            exclude_ids = [m.get("id") for m in (chat_history or [])]
            hist_msgs = conversation_memory_service.search_history(
                db, query, user_id=user_id, current_chat_id=chat_id,
                exclude_message_ids=exclude_ids, cross_conversation=True, top_k=5
            )
            if not hist_msgs:
                ans_text = "I searched your other conversations, but could not find any earlier discussion matching your query."
                return {
                    "answer": ans_text,
                    "source_type": "conversation_memory",
                    "grounding_score": None,
                    "is_in_rag_pipeline": False,
                    "kb_score": 0.0,
                    "web_score": 0.0,
                    "winning_score": 1.0,
                    "selected_source": "conversation_memory",
                    "verification_status": "unverified",
                    "internal_evidence_confidence": 0.0,
                    "selected_evidence_quality": 0.0,
                    "external_search_used": False,
                    "citations": [],
                    "web_sources": [],
                    "follow_up_questions": followup_service.generate_starter_followups(),
                    "selection_summary": "Searched other conversations; no matching records found."
                }
            generation = GenerationResult()
            recalled_ans = llm_service.generate_answer(
                query, evidence=[], source_type="conversation_memory",
                chat_history=chat_history, historical_memory=hist_msgs, summary=summary, result=generation,
            )
            if generation.available is False:
                return self._unavailable_result(
                    route="conversation_memory", generation=generation, retrieved=hist_msgs, passages=[],
                    answer_plan=None, elapsed_ms=round((time.perf_counter() - start_time) * 1000, 2),
                )
            return {
                "answer": recalled_ans,
                "source_type": "conversation_memory",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 1.0,
                "selected_source": "conversation_memory",
                "verification_status": "unverified",
                "internal_evidence_confidence": 1.0,
                "selected_evidence_quality": 1.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": followup_service.generate_starter_followups(),
                "selection_summary": "Answered from cross-conversation memory."
            }

        if memory_intent == MemoryIntent.HISTORY_RECALL:
            exclude_ids = [m.get("id") for m in (chat_history or [])]
            hist_msgs = conversation_memory_service.search_history(
                db, query, user_id=user_id, current_chat_id=chat_id,
                exclude_message_ids=exclude_ids, cross_conversation=False, top_k=5
            )
            if not hist_msgs and not chat_history:
                ans_text = "I reviewed our conversation history, but could not find any previous mention of that in our messages."
                return {
                    "answer": ans_text,
                    "source_type": "conversation_memory",
                    "grounding_score": None,
                    "is_in_rag_pipeline": False,
                    "kb_score": 0.0,
                    "web_score": 0.0,
                    "winning_score": 1.0,
                    "selected_source": "conversation_memory",
                    "verification_status": "unverified",
                    "internal_evidence_confidence": 0.0,
                    "selected_evidence_quality": 0.0,
                    "external_search_used": False,
                    "citations": [],
                    "web_sources": [],
                    "follow_up_questions": followup_service.generate_starter_followups(),
                    "selection_summary": "Searched conversation history; no matching records found."
                }
            generation = GenerationResult()
            recalled_ans = llm_service.generate_answer(
                query, evidence=[], source_type="conversation_memory",
                chat_history=chat_history, historical_memory=hist_msgs, summary=summary, result=generation,
            )
            if generation.available is False:
                return self._unavailable_result(
                    route="conversation_memory", generation=generation, retrieved=hist_msgs, passages=[],
                    answer_plan=None, elapsed_ms=round((time.perf_counter() - start_time) * 1000, 2),
                )
            return {
                "answer": recalled_ans,
                "source_type": "conversation_memory",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 1.0,
                "selected_source": "conversation_memory",
                "verification_status": "unverified",
                "internal_evidence_confidence": 1.0,
                "selected_evidence_quality": 1.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": followup_service.generate_starter_followups(),
                "selection_summary": "Answered from historical conversation memory."
            }

        if memory_intent == MemoryIntent.MIXED:
            exclude_ids = [m.get("id") for m in (chat_history or [])]
            historical_memory = conversation_memory_service.search_history(
                db, query, user_id=user_id, current_chat_id=chat_id,
                exclude_message_ids=exclude_ids, cross_conversation=False, top_k=5
            )

        # 1. Intelligent Query Routing Execution: the LLM reads the intent first (also fixes spelling)
        query, analysis, routing_decision = self._route_with_intent(
            query, chat_history, has_attachments, db=db, access_groups=access_groups
        )
        token_meter.mark_free(not has_attachments and is_free_decision(routing_decision))
        direct_query = analysis.standalone_question if analysis else query
        selected_route = routing_decision.route
        semantic_identity = analyzed_identity(analysis)
        if semantic_identity:
            return identity_payload(semantic_identity, user=user, history=chat_history, mode="scholar")
        logger.info(
            f"[QueryRouter] Route: {selected_route.value} | "
            f"Requires Retrieval: {routing_decision.requires_retrieval} | Streamed: False"
        )

        # Path A: Sentimental and Casual Questions -> Direct LLM (Bypass RAG completely)
        if not has_attachments and selected_route == QueryRoute.EMOTIONAL_CASUAL:
            logger.debug("RAG route=emotional_casual query_hash=%s query_length=%d", privacy_fingerprint(query), len(query or ""))
            emotional_reply = llm_service.generate_emotional_casual_reply(query, chat_history=chat_history)
            follow_ups = followup_service.generate_starter_followups()
            elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.info(
                f"[QueryRouter Execution] Route: EMOTIONAL_CASUAL | Retrieval Executed: False | "
                f"Duration: {elapsed_ms}ms | Streamed: False"
            )
            return {
                "answer": emotional_reply,
                "source_type": "conversational",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 0.0,
                "selected_source": "conversational",
                "route": selected_route.value,
                "verification_status": "unverified",
                "internal_evidence_confidence": 0.0,
                "selected_evidence_quality": 0.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": follow_ups,
                "selection_summary": "Handled directly via LLM without retrieval (emotional/casual query)."
            }

        # Path G: a question that is not about SAP -> answered by the LLM, not refused
        if selected_route == QueryRoute.GENERAL:
            logger.info("[RAG] Fast-path routing: general (direct LLM, no retrieval required) | Streamed: False")
            formats = routing_decision.output_formats
            reply = llm_service.generate_general_reply(
                document_generator.query_with_instructions(query, formats) if formats else query,
                chat_history=chat_history, regeneration_index=regeneration_index)
            if formats and reply != UNAVAILABLE_RESPONSE:
                reply = self._documents_message(reply, formats, user_id, query)
            return self._direct_payload(reply, selected_route, "Answered directly via LLM (general, non-SAP question).")

        # Path K: genuinely ambiguous -> one clarifying question
        if selected_route == QueryRoute.CLARIFICATION:
            return self._direct_payload(
                analysis.clarification_question, selected_route, "Asked the user to clarify an ambiguous question.",
                source_type="conversational",
            )

        # Path B: Simple Conceptual SAP Questions -> Direct LLM (Bypass RAG completely)
        if self._simple_direct_reply_wanted(db, routing_decision, direct_query, access_groups, has_attachments, analysis):
            logger.debug("RAG route=simple_sap query_hash=%s query_length=%d", privacy_fingerprint(query), len(query or ""))
            simple_sap_reply = finish_direct_answer(llm_service.generate_simple_sap_reply(direct_query, chat_history=chat_history))
            follow_ups = followup_service.generate_starter_followups()
            elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.info(
                f"[QueryRouter Execution] Route: SIMPLE_SAP | Retrieval Executed: False | "
                f"Duration: {elapsed_ms}ms | Streamed: False"
            )
            return {
                "answer": simple_sap_reply,
                "source_type": "direct_llm",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 0.0,
                "selected_source": "direct_llm",
                "route": selected_route.value,
                "verification_status": "unverified",
                "internal_evidence_confidence": 0.0,
                "selected_evidence_quality": 0.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": follow_ups,
                "selection_summary": "Handled directly via LLM without retrieval (simple conceptual SAP question)."
            }

        # Mixed Queries with Simple SAP Technical Part -> Direct LLM with brief acknowledgment
        if not has_attachments and settings.SIMPLE_SAP_FAST_PATH_ENABLED and selected_route == QueryRoute.MIXED_QUERY and routing_decision.technical_route == QueryRoute.SIMPLE_SAP:
            ack = query_router.get_acknowledgment(routing_decision.emotional_part)
            tech_q = routing_decision.technical_part or query
            logger.debug("RAG route=mixed_simple query_hash=%s query_length=%d", privacy_fingerprint(query), len(query or ""))
            tech_reply = finish_direct_answer(llm_service.generate_simple_sap_reply(tech_q, chat_history=chat_history))
            combined_answer = f"{ack} {tech_reply}".strip()
            follow_ups = followup_service.generate_starter_followups()
            elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.info(
                f"[QueryRouter Execution] Route: MIXED_QUERY (Simple) | Retrieval Executed: False | "
                f"Duration: {elapsed_ms}ms | Streamed: False"
            )
            return {
                "answer": combined_answer,
                "source_type": "direct_llm",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 0.0,
                "selected_source": "direct_llm",
                "route": selected_route.value,
                "verification_status": "unverified",
                "internal_evidence_confidence": 0.0,
                "selected_evidence_quality": 0.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": follow_ups,
                "selection_summary": "Handled directly via LLM with emotional acknowledgment and simple SAP answer."
            }

        # Retrieval-backed answer: one implementation shared with stream_query (F-27).
        return self._drain(self._answer_pipeline(
            db, query, chat_history=chat_history, attachments=attachments, summary=summary,
            historical_memory=historical_memory, routing_decision=routing_decision, start_time=start_time,
            access_groups=access_groups,
            analysis=analysis,
            owner_id=user_id,
            streamed=False,
            regeneration_index=regeneration_index,
            include_internal_release_metadata=include_internal_release_metadata,
        ))

    def _route_with_intent(self, query: str, chat_history, has_attachments: bool, db=None, access_groups=None):
        """
        The first LLM call of a Scholar question: intent and spelling by meaning (intent_analyzer), then the
        processing path. Returns (question to use from here on, analysis or None, routing decision).
        Without an analysis (attachments, analyzer off or unavailable) the rule-based router decides as before.
        """
        analysis = None if has_attachments else intent_analyzer.analyze(query, chat_history)
        formats = [] if has_attachments else document_generator.requested_formats(analysis, query)
        if analysis is None:
            base = query_router.route(query, chat_history=chat_history)
            if (base.route in (QueryRoute.OUT_OF_DOMAIN, QueryRoute.GENERAL)
                    and settings.SAP_ONLY_SCOPE
                    and self._names_documented_brim_identifier(db, query, access_groups)):
                # Keep the existing corpus-backed SAP scope exception even when the optional intent model is off.
                base = QueryRoutingDecision(
                    route=QueryRoute.COMPLEX_SAP, reason="Identifier documented in BRIM material",
                    cleaned_query=query, requires_retrieval=True,
                )
            if formats and base.route in (QueryRoute.SIMPLE_SAP, QueryRoute.MIXED_QUERY, QueryRoute.EMOTIONAL_CASUAL):
                # A document is written from retrieved evidence, never from the short fast paths.
                base = QueryRoutingDecision(route=QueryRoute.COMPLEX_SAP, reason="Document request", cleaned_query=query, requires_retrieval=True)
            base.output_formats = formats if base.route in (QueryRoute.COMPLEX_SAP, QueryRoute.GENERAL) else []
            base.original_query = query
            if base.route in (QueryRoute.SIMPLE_SAP, QueryRoute.COMPLEX_SAP, QueryRoute.MIXED_QUERY):
                intent = intelligent_query_router.route(query, query, None)
                base.intelligent_decision = intent
                if intent.requires_web_search:
                    base.route = QueryRoute.COMPLEX_SAP
                    base.requires_retrieval = True
                    base.reason = intent.reason
            return query, None, base
        corrected = analysis.corrected_question
        semantic_identity = analyzed_identity(analysis)
        if semantic_identity:
            return corrected, analysis, QueryRoutingDecision(route=QueryRoute(semantic_identity.intents[0].value),
                reason="Semantic product identity intent", cleaned_query=corrected, requires_retrieval=False)
        if is_company_question(query) or is_company_question(corrected):
            # The fixed Clyptus profile answers these (in the shared pipeline); not a general question.
            company_route = query_router.route(corrected, chat_history=chat_history)
            company_route.original_query = query
            return corrected, None, company_route

        def decision(route, reason, retrieval=False, cleaned=corrected):
            return QueryRoutingDecision(route=route, reason=reason, cleaned_query=cleaned, requires_retrieval=retrieval,
                                        output_formats=formats if route in (QueryRoute.COMPLEX_SAP, QueryRoute.GENERAL) else [],
                                        original_query=query)

        if analysis.requested_language and languages.code_for(analysis.requested_language) is None:
            return corrected, analysis, decision(QueryRoute.OUT_OF_DOMAIN, "Answer language is not supported")
        if analysis.needs_clarification:
            return corrected, analysis, decision(QueryRoute.CLARIFICATION, "Genuinely ambiguous; asking the user")
        if analysis.small_talk:
            return corrected, analysis, decision(QueryRoute.EMOTIONAL_CASUAL, "LLM: greeting or small talk")
        if not analysis.about_sap and settings.SAP_ONLY_SCOPE:
            from backend.app.services.sap_entity_service import sap_entity_service
            from backend.app.services.sap_technical_patterns import extract_query_sap_identifiers
            has_verified_id = any(
                sap_entity_service.is_known_sap_identifier(tid)
                for tid in extract_query_sap_identifiers(corrected)
            )
            if has_verified_id or self._names_documented_brim_identifier(db, corrected, access_groups):
                # The model does not know the code the user named, or it is a verified SAP BRIM identifier /
                # documented in authorized BRIM material: keep the question in SAP BRIM scope.
                logger.info("Scope decision overridden: the question names a verified or documented BRIM identifier.")
                analysis.about_sap = True
                analysis.scope = "brim"
        if not analysis.about_sap:
            if settings.SAP_ONLY_SCOPE:
                return corrected, analysis, decision(QueryRoute.OUT_OF_DOMAIN, "LLM: not about SAP; declined (SAP-only scope)")
            return corrected, analysis, decision(QueryRoute.GENERAL, "LLM: general question, not about SAP")
        intelligent = intelligent_query_router.route(query, analysis.standalone_question, analysis)
        base = query_router.route(analysis.standalone_question, chat_history=chat_history)
        if intelligent.requires_web_search:
            routed = decision(QueryRoute.COMPLEX_SAP, intelligent.reason, True, analysis.standalone_question)
            routed.intelligent_decision = intelligent
            return corrected, analysis, routed
        if base.route in (QueryRoute.SIMPLE_SAP, QueryRoute.MIXED_QUERY) and not formats:
            base.intelligent_decision = intelligent
            base.original_query = query
            return corrected, analysis, base
        routed = decision(
            QueryRoute.COMPLEX_SAP, "LLM: SAP question for the retrieval pipeline", True, analysis.standalone_question
        )
        routed.intelligent_decision = intelligent
        return corrected, analysis, routed

    def _names_documented_brim_identifier(self, db, text: str, access_groups) -> bool:
        """See RetrievalService.documents_brim_identifier; never raises (the scope decision stays the model's)."""
        if db is None:
            return False
        try:
            return self.retrieval.documents_brim_identifier(db, text, access_groups)
        except Exception as exc:
            logger.warning("Identifier scope check skipped (%s)", type(exc).__name__)
            return False

    @staticmethod
    def _decline_message(analysis) -> str:
        """The reply for a declined question: the language notice when the user asked for an unsupported answer
        language, otherwise the SAP-only message."""
        if analysis is not None and analysis.requested_language and languages.code_for(analysis.requested_language) is None:
            return languages.unsupported_notice(analysis.requested_language)
        return NON_SAP_REFUSAL_RESPONSE

    @staticmethod
    def _documents_message(content: str, formats: List[str], owner_id, request: str) -> str:
        """The chat message for a document request: the files are created and linked; if that fails, the content itself."""
        return document_generator.documents_message(owner_id, content, formats, request)

    @staticmethod
    def _direct_payload(answer: str, route: QueryRoute, summary: str, source_type: str = "direct_llm") -> Dict[str, Any]:
        """The result of a path that answers without retrieval (general answer, clarifying question)."""
        unavailable = answer == UNAVAILABLE_RESPONSE
        return {
            "answer": answer,
            "source_type": "unavailable" if unavailable else source_type,
            "grounding_score": None,
            "is_in_rag_pipeline": False,
            "kb_score": 0.0,
            "web_score": 0.0,
            "winning_score": 0.0,
            "selected_source": source_type,
            "route": route.value,
            "verification_status": "unavailable" if unavailable else "unverified",
            "internal_evidence_confidence": 0.0,
            "selected_evidence_quality": 0.0,
            "external_search_used": False,
            "citations": [],
            "web_sources": [],
            "follow_up_questions": [],
            "selection_summary": summary,
        }

    @staticmethod
    def _attach_stage_trace(
        trace: StageTrace, diagnostics: Dict[str, Any], validation_audit: Dict[str, Any], query_hash: str = "",
    ) -> None:
        """Admin diagnostics only (public_done_event is an allowlist); timings and ids, never query text. The log
        line is keyed by query_hash: privacy_fingerprint of the resolved question, as in the answer_validation line."""
        stage_trace = trace.as_dict()
        # Every answer's timings reach the metrics, also with the diagnostics trace off (Phase 3).
        observe_answer_stages(stage_trace["stages_ms"], stage_trace["total_ms"])
        if not settings.RAG_STAGE_TRACE_ENABLED:
            return
        diagnostics["stage_trace"] = stage_trace
        validation_audit["stage_trace"] = stage_trace
        logger.info(
            "[RAG] stage_trace id=%s query_hash=%s stages_ms=%s", trace.trace_id, query_hash, stage_trace["stages_ms"]
        )

    @staticmethod
    def _abstain_payload(
        route: str, kb_score: float, internal_conf: float, trace: StageTrace, query_hash: str = "",
        summary: Optional[str] = None,
    ) -> Dict[str, Any]:
        """The evidence policy's abstain: no usable passage after retrieval, the corrective retry and the web
        fallback (no model is called), or a generated answer whose final verification supports no question part
        (claim policy). A plain "not enough in approved sources" reply, never an answer from model knowledge or the
        unverified draft, and the chat handlers treat it as free like a declined question
        (thin_evidence.FREE_SOURCE_TYPES). `summary` is the admin-only selection summary."""
        trace.note(outcome="abstain")
        payload: Dict[str, Any] = {
            "answer": INSUFFICIENT_EVIDENCE_RESPONSE,
            "route": route,
            "source_type": INSUFFICIENT_SOURCE_TYPE,
            "grounding_score": None,
            "is_in_rag_pipeline": False,
            "kb_score": round(float(kb_score), 4),
            "web_score": 0.0,
            "winning_score": 0.0,
            "selected_source": INSUFFICIENT_SOURCE_TYPE,
            "verification_status": "insufficient",
            "internal_evidence_confidence": internal_conf,
            "selected_evidence_quality": 0.0,
            "external_search_used": False,
            "citations": [],
            "web_sources": [],
            "follow_up_questions": [],
            "selection_summary": summary or (
                "No usable evidence in the approved sources after retrieval and the configured fallbacks; "
                "abstained instead of answering from model knowledge."
            ),
        }
        # Called with the trace off too, so abstentions reach the stage metrics; the payload carries the
        # diagnostics only when the trace is on, as before.
        diagnostics: Dict[str, Any] = {}
        validation_audit: Dict[str, Any] = {}
        RAGService._attach_stage_trace(trace, diagnostics, validation_audit, query_hash=query_hash)
        if settings.RAG_STAGE_TRACE_ENABLED:
            payload["diagnostics"], payload["validation_audit"] = diagnostics, validation_audit
        return payload

    @staticmethod
    def _drain(events: Generator[Dict[str, Any], None, Dict[str, Any]]) -> Dict[str, Any]:
        """Run an event generator to completion and return its result (status events are dropped)."""
        while True:
            try:
                next(events)
            except StopIteration as stop:
                return stop.value

    def _answer_pipeline(
        self,
        db: Session,
        query: str,
        *,
        chat_history: Optional[List[Dict[str, Any]]],
        attachments: Optional[List[Dict[str, Any]]],
        summary: Optional[str],
        historical_memory: List[Dict[str, Any]],
        routing_decision,
        start_time: float,
        streamed: bool,
        access_groups=None,
        regeneration_index: Optional[int] = None,
        analysis=None,
        owner_id=None,
        include_internal_release_metadata: bool = False,
    ) -> Generator[Dict[str, Any], None, Dict[str, Any]]:
        """The answer pipeline with the question's trace id set on every log line of each step."""
        trace = new_trace()
        return (yield from run_in_trace_context(trace.trace_id, self._run_answer_pipeline(
            db, query, chat_history=chat_history, attachments=attachments, summary=summary,
            historical_memory=historical_memory, routing_decision=routing_decision, start_time=start_time,
            streamed=streamed, access_groups=access_groups, regeneration_index=regeneration_index,
            analysis=analysis, owner_id=owner_id, trace=trace,
            include_internal_release_metadata=include_internal_release_metadata,
        )))

    def _run_answer_pipeline(
        self,
        db: Session,
        query: str,
        *,
        chat_history: Optional[List[Dict[str, Any]]],
        attachments: Optional[List[Dict[str, Any]]],
        summary: Optional[str],
        historical_memory: List[Dict[str, Any]],
        routing_decision,
        start_time: float,
        streamed: bool,
        trace: StageTrace,
        access_groups=None,
        regeneration_index: Optional[int] = None,
        analysis=None,
        owner_id=None,
        include_internal_release_metadata: bool = False,
    ) -> Generator[Dict[str, Any], None, Dict[str, Any]]:
        """
        The retrieval-backed answer path shared by process_query and stream_query (AUDIT_REPORT F-27):
        resolve -> scope gate -> retrieve -> assess -> select evidence -> generate -> verify/repair/guard
        -> citations. Yields status events; returns the final payload. Callers decide how to deliver it,
        so the two entry points can no longer drift apart.
        """
        has_attachments = bool(attachments)
        selected_route = routing_decision.route

        yield {"type": "status", "stage": "thinking", "message": "Resolving conversation context..."}

        if analysis is not None:
            # The intent analyzer already corrected the question and resolved it against the conversation.
            is_follow_up = analysis.is_follow_up
            cleaned_query = analysis.standalone_question.strip()
        else:
            resolution = query_rewriter.resolve_query(query, chat_history=chat_history)
            is_follow_up = resolution.get("is_follow_up", False)
            cleaned_query = resolution.get("resolved_query", query).strip()
        # The stage-trace log line is keyed like the other RAG log lines: a fingerprint, never the question. Same
        # input as the answer_validation line (confidence_scoring.log_report), so the two lines of one answer join.
        query_hash = privacy_fingerprint(cleaned_query)

        # Strict SAP scope gate; uploaded attachments are analysed regardless of topic.
        target_check_query = cleaned_query if is_follow_up else query.strip()
        if not has_attachments and is_company_question(query):
            return {
                "answer": COMPANY_ANSWER,
                "source_type": "conversational",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 0.0,
                "selected_source": "company_info",
                "verification_status": "unverified",
                "internal_evidence_confidence": 0.0,
                "selected_evidence_quality": 0.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": [],
                "selection_summary": "Answered from the fixed Clyptus company profile.",
            }
        declined_by_analysis = analysis is not None and selected_route == QueryRoute.OUT_OF_DOMAIN
        if not has_attachments and (analysis is None or declined_by_analysis):
            # With an analysis the LLM already judged the topic: a non-SAP question is declined, anything else passes.
            is_sap, refusal_msg = (False, self._decline_message(analysis)) if declined_by_analysis else sap_classifier.classify(target_check_query)
            if not is_sap and not declined_by_analysis:
                # Rule-based fallback (no analysis): a follow-up inherits the topic of the chat's questions and of
                # the last answer actually given ("what are t-codes?" -> "nice, explain me briefly").
                is_sap, refusal_msg = sap_classifier.classify_in_conversation(query.strip(), chat_history)
            if not is_sap:
                logger.info("Query rejected by SAP classifier (route=%s)", selected_route.value)
                return {
                    "answer": refusal_msg,
                    "source_type": "refusal",
                    "grounding_score": 0.0,
                    "is_in_rag_pipeline": False,
                    "kb_score": 0.0,
                    "web_score": 0.0,
                    "winning_score": 0.0,
                    "selected_source": "refusal",
                    "verification_status": "rejected",
                    "internal_evidence_confidence": 0.0,
                    "selected_evidence_quality": 0.0,
                    "external_search_used": False,
                    "citations": [],
                    "web_sources": [],
                    "follow_up_questions": [],
                    "selection_summary": "Query rejected as outside SAP scope."
                }

            if selected_route == QueryRoute.OUT_OF_DOMAIN:
                # Off-topic by its own words, but it continues an SAP conversation: an SAP answer, charged as one.
                token_meter.mark_free(False)

        # The final typed decision is made after rewrite and the scope gate. The earlier pre-route is only
        # a guard against a simple-answer fast path bypassing required T-code/freshness web verification.
        routing_decision.intelligent_decision = intelligent_query_router.route(
            getattr(routing_decision, "original_query", None) or query, cleaned_query, analysis,
        )
        intent = business_intent.resolve_intent(cleaned_query, analysis)
        classified_posting = intent == business_intent.BusinessIntent.ACCOUNTING_ENTRIES
        posting_required = classified_posting and business_intent.explicitly_requests_entries(cleaned_query)
        intent_guidance = (
            "Explain the requested changes to the process, balances or documents. Add journal entries only if useful and supported."
            if classified_posting and not posting_required else business_intent.intent_guidance(intent)
        )
        retrieval_intent = None if classified_posting and not posting_required else intent
        search_query = business_intent.focused_query(cleaned_query, retrieval_intent)
        parts = self.explicit_question_parts(cleaned_query) or self.explicit_question_parts(
            getattr(routing_decision, "original_query", None) or query
        ) or getattr(analysis, "request_parts", ())
        verification_options = {"posting_required": posting_required, "required_parts": tuple(parts)}
        if intent:
            trace.note(business_intent=intent.value)

        if has_attachments:
            yield {
                "type": "status",
                "stage": "document_analysis",
                "message": f"Analyzing {len(attachments)} attached document(s)..."
            }

        # Internal retrieval: each clear sub-question is retrieved on its own, then merged.
        yield {"type": "status", "stage": "retrieval", "message": "Thinking..."}
        logger.info(f"[RAG] Retrieval started | Query length: {len(cleaned_query)} chars | Target: internal_kb | Top-K: {settings.TOP_K}")
        _retrieval_start = time.perf_counter()
        retrieval_mode = self._select_retrieval_mode(routing_decision, cleaned_query, trace)
        if parts and settings.ADAPTIVE_RAG_ROUTER_ENABLED:
            retrieval_mode = adaptive_router.RetrievalMode.MULTI_HOP
            trace.note(route_mode=retrieval_mode.value)
        with trace.stage("retrieval"):
            top_kb_chunks, document_match_score, aspect_results = self._retrieve_aspect_evidence(
                db, cleaned_query, settings.TOP_K, allowed_groups=access_groups,
                mode=retrieval_mode, trace=trace,
                **({"intent": retrieval_intent} if retrieval_intent else {}),
                **({"request_parts": tuple(parts)} if parts else {}),
            )
        _retrieval_ms = round((time.perf_counter() - _retrieval_start) * 1000, 1)
        logger.info(f"[RAG] Retrieval completed in {_retrieval_ms}ms: {len(top_kb_chunks)} passages retrieved (document match score: {document_match_score:.2f})")
        # A generic chatbot would be handed every candidate, not the few that survive reranking.
        token_meter.record_retrieved(top_kb_chunks)

        yield {"type": "status", "stage": "assessing_evidence", "message": "Thinking..."}
        missing_posting_evidence = posting_required and not any(map(business_intent.has_posting_evidence, top_kb_chunks))
        if missing_posting_evidence and settings.CORRECTIVE_RETRIEVAL_ENABLED and trace.optional_budget_left():
            with trace.stage("posting_retrieval", optional=True):
                alternative = business_intent.corrective_posting_query(cleaned_query)
                step = deadline.run_optional_retrieval(
                    self.retrieval.retrieve, reranking_service.rerank_kb, alternative, trace,
                    top_k=settings.TOP_K, allowed_groups=access_groups, top_n=settings.RERANK_TOP_K,
                )
            found = [
                dict(passage, question_aspect=cleaned_query, corrective=True)
                for passage in step.ranked or [] if business_intent.has_posting_evidence(passage)
            ]
            top_kb_chunks = merge_passages(top_kb_chunks, found)
            token_meter.record_retrieved(found)
            missing_posting_evidence = not found
            trace.note(posting_retrieval=step.issued)
        internal_confidence_data = self._internal_confidence(cleaned_query, top_kb_chunks, aspect_results)
        internal_conf = internal_confidence_data["confidence"]
        evidence_assessment = None
        if settings.EVIDENCE_QUALITY_ENABLED:
            with trace.stage("evidence_quality"):
                evidence_assessment = assess_evidence(
                    cleaned_query, top_kb_chunks, aspect_results, internal_confidence_data
                )
                top_kb_chunks = evidence_assessment.passages
                trace.note(
                    evidence_sufficient=evidence_assessment.sufficient,
                    missing=len(evidence_assessment.missing),
                    duplicates_removed=evidence_assessment.duplicates_removed,
                    release_conflicts=len(evidence_assessment.release_conflicts),
                )
            if settings.CORRECTIVE_RETRIEVAL_ENABLED and not evidence_assessment.sufficient:
                top_kb_chunks, evidence_assessment, internal_confidence_data, document_match_score = (
                    self._corrective_retrieval(
                        db, cleaned_query, evidence_assessment, top_kb_chunks, aspect_results,
                        internal_confidence_data, document_match_score, access_groups, trace,
                        **({"intent": retrieval_intent} if retrieval_intent else {}),
                    )
                )
                internal_conf = internal_confidence_data["confidence"]
        missing_posting_evidence = missing_posting_evidence and not any(
            map(business_intent.has_posting_evidence, top_kb_chunks)
        )
        intelligent_decision = getattr(routing_decision, "intelligent_decision", None)
        router_web_required = bool(
            settings.INTELLIGENT_ROUTER_ENABLED
            and intelligent_decision is not None
            and intelligent_decision.requires_web_search
        )
        auto_compare_trigger = self._should_auto_compare(document_match_score, internal_confidence_data) or router_web_required
        web_fallback_trigger = self._should_trigger_web_fallback(document_match_score, internal_confidence_data) or router_web_required
        web_fallback_trigger = web_fallback_trigger or (missing_posting_evidence and settings.WEB_FALLBACK_ENABLED)
        web_fallback_trigger = web_fallback_trigger or (
            settings.WEB_FALLBACK_ENABLED and deployment_scope_gap(cleaned_query, top_kb_chunks)
        )
        should_trigger_tavily = auto_compare_trigger or web_fallback_trigger
        web_query = business_intent.corrective_posting_query(cleaned_query) if missing_posting_evidence else search_query

        # Legacy web-only path; the multi-source comparator fetches its own web evidence.
        web_results = []
        if web_fallback_trigger and not auto_compare_trigger:
            yield {"type": "status", "stage": "web_search", "message": "Thinking..."}
            try:
                web_results = web_search_service.search_sap_authoritative(web_query)
                logger.info(f"[RAG] External web search completed: {len(web_results)} web passages retrieved")
                token_meter.record_retrieved(web_results)
            except Exception as e:
                logger.warning(f"[RAG WARNING] Web search error: {e}")
                web_results = []

        repo_enabled = getattr(settings, "REPO_SOURCE_ENABLED", False)
        compare_enabled = getattr(settings, "MULTI_SOURCE_COMPARE_ENABLED", False)

        # Repository shadow mode: audit what the repository source would have chosen, answer unchanged.
        shadow_audit = None
        if repo_enabled and not compare_enabled:
            try:
                shadow_audit = self.comparator.run_shadow_comparison(
                    db=db, query=cleaned_query, kb_candidates=top_kb_chunks
                )
                logger.info(
                    "[SHADOW MODE AUDIT] Hypothetical winner: %s | Score: %s",
                    shadow_audit.get("hypothetical_winner"), shadow_audit.get("hypothetical_score"),
                )
            except Exception as e:
                logger.warning(f"Shadow mode comparison execution error: {e}")

        yield {"type": "status", "stage": "evidence_selection", "message": "Thinking..."}
        comp_result = {}
        if compare_enabled or auto_compare_trigger:
            yield {"type": "status", "stage": "multi_source_search", "message": "Thinking..."}
            from backend.app.retrieval.multi_source_compare import multi_source_comparator
            comp_result = multi_source_comparator.execute_multi_source_comparison(
                db=db,
                query=cleaned_query,
                kb_candidates=top_kb_chunks,
                repo_source_enabled=repo_enabled,
                multi_source_compare_enabled=True,
                web_search_available=settings.WEB_FALLBACK_ENABLED,
                force_web_search=auto_compare_trigger,
                query_aspects=(
                    [web_query] if intent and len(aspect_results) == 1
                    else self._external_search_aspects(cleaned_query, aspect_results)
                ),
            )
            winning_cand = comp_result.get("winning_candidate")
            if winning_cand:
                selected_passages = [winning_cand] + [
                    c for c in comp_result.get("eligible_candidates", [])
                    if c["candidate_id"] != winning_cand["candidate_id"]
                ][:3]
                selected_source_type = winning_cand["source_type"]
                selected_quality = winning_cand["final_score"]
                evidence_selection = {
                    "selection_summary": comp_result.get("comparison", {}).get("selection_reason", "Highest-scoring eligible source selected."),
                    "selected_evidence_quality": selected_quality,
                }
            else:
                selected_passages = []
                selected_source_type = "insufficient"
                selected_quality = 0.0
                evidence_selection = {
                    "selection_summary": "No source met the evidence eligibility threshold.",
                    "selected_evidence_quality": 0.0,
                }
        else:
            with trace.stage("evidence_selection"):
                evidence_selection = evidence_selection_service.select_strongest_evidence(
                    query=cleaned_query,
                    internal_candidates=top_kb_chunks,
                    external_candidates=web_results,
                    internal_confidence_data=internal_confidence_data,
                    max_internal_passages=(
                        CROSS_COMPONENT_RERANK_TOP_K
                        if is_cross_component_handoff(cleaned_query)
                        else None
                    ),
                )
            selected_passages = evidence_selection.get("selected_passages") or top_kb_chunks or web_results or []
            selected_source_type = evidence_selection.get("source_type") or "knowledge_base"
            selected_quality = evidence_selection.get("selected_evidence_quality", 0.8)

        selected_passages = self._ensure_aspect_coverage(
            selected_passages, top_kb_chunks, aspect_results, interleave=is_solution_design_question(cleaned_query)
        )

        if has_attachments:
            selected_passages = self._attachment_passages(cleaned_query, attachments) + selected_passages
            selected_source_type = "attached_document"

        # Do not discard supported subparts/calculations because another aspect is weak.
        if selected_source_type in ("insufficient", "none"):
            selected_passages = top_kb_chunks or web_results or []
            selected_source_type = selected_passages[0].get("source_type", "knowledge_base") if selected_passages else "insufficient"
            if selected_passages:
                normalized_fallback = [
                    evidence_selection_service.normalize_web_result(p, i + 1)
                    if p.get("source_type") == "web"
                    else evidence_selection_service.normalize_internal_chunk(p)
                    for i, p in enumerate(selected_passages)
                ]
                selected_quality = evidence_selection_service.evaluate_evidence_set(
                    cleaned_query, normalized_fallback, selected_source_type
                )["quality_score"]
            else:
                selected_quality = 0.0
            evidence_selection["selected_evidence_quality"] = selected_quality
            evidence_selection["selection_summary"] = (
                "No candidate met the source eligibility threshold. Answering only independently supportable parts; "
                "this retrieval outcome does not establish that the functionality is unsupported."
            )

        logger.info(
            "trace=%s selected_evidence count=%d source_type=%s selected_quality=%.4f kb_score=%.4f chunks=%s",
            trace.trace_id,
            len(selected_passages),
            selected_source_type,
            float(selected_quality),
            float(document_match_score),
            [
                {
                    "chunk_id": p.get("chunk_id") or p.get("source_id"),
                    "doc": p.get("document_name"),
                    "page": p.get("page_number"),
                    "raw_score": p.get("score"),
                    "rerank_score": p.get("rerank_score"),
                }
                for p in selected_passages[:8]
            ],
        )

        # Block/restriction questions: evidence for each candidate block type.
        scope = self._classify_scope(cleaned_query)
        if scope:
            selected_passages = self._ensure_scope_coverage(
                selected_passages, self._retrieve_scope_evidence(db, scope, allowed_groups=access_groups)
            )
        if posting_required and not has_attachments and len(aspect_results) == 1:
            # Keep the first posting passage in the prompt when tables or code references rank higher.
            posting = next(
                (p for p in [*selected_passages, *top_kb_chunks, *web_results] if business_intent.has_posting_evidence(p)),
                None,
            )
            if posting is not None:
                if posting not in selected_passages and selected_passages and (
                    posting.get("source_type", "knowledge_base") != selected_passages[0].get("source_type", "knowledge_base")
                ):
                    selected_source_type = "combined"
                selected_passages = merge_passages([posting], selected_passages)
        selected_passages = self._prepare_evidence(selected_passages)
        scope_gap = not has_attachments and deployment_scope_gap(cleaned_query, selected_passages)
        if scope_gap and len(parts) <= 1 and not re.search(r"\b(?:compare|difference|versus|vs\.)\b", query, re.I):
            token_meter.mark_free()
            trace.note(outcome="clarify_deployment")
            result = self._direct_payload(
                deployment_scope_response(cleaned_query), QueryRoute.CLARIFICATION,
                "Selected sources apply to a different deployment.",
                source_type="conversational",
            )
            self._attach_stage_trace(
                trace, result.setdefault("diagnostics", {}), result.setdefault("validation_audit", {}),
                query_hash=query_hash,
            )
            return result
        if scope_gap:
            intent_guidance += (
                " Answer supported parts only within their documented deployment. The requested cloud behavior needs "
                "the applicable edition and release. Do not assert equivalent behavior between deployments."
            )

        # Evidence policy (claim-based, spec 2026-11-16 section 1), decided once after the corrective retry, the web
        # fallback and selection: every policy-active request is generated and finalized strictly, whatever its
        # retrieval confidence. Attachments and conversation memory (a MIXED memory question) are exempt because
        # the answer rests on them; no route is exempt (simple SAP questions follow the policy too).
        policy_active = bool(
            settings.THIN_EVIDENCE_POLICY_ENABLED and not has_attachments and not historical_memory
            and not exempt_from_thin_policy(selected_route, getattr(routing_decision, "technical_route", None))
        )
        if settings.THIN_EVIDENCE_POLICY_ENABLED and evidence_assessment is not None:
            # Admin diagnostic only: the policy no longer depends on the evidence assessment.
            trace.note(thin_evidence=is_thin(
                evidence_assessment.sufficient, has_attachments, bool(web_results),
                bool(comp_result.get("winning_candidate")), has_memory=bool(historical_memory),
            ))
        if (
            policy_active and not usable_passages(selected_passages)
            and not web_results and not comp_result.get("winning_candidate")
        ):
            logger.info("[RAG] No usable passage, web result or comparator winner under the evidence policy: abstaining.")
            return self._abstain_payload(
                selected_route.value, document_match_score, internal_conf, trace, query_hash=query_hash,
            )

        guidance = self._generation_guidance(scope, selected_passages, query=cleaned_query)
        guidance = "\n\n".join(filter(None, (guidance, intent_guidance)))
        document_formats = list(getattr(routing_decision, "output_formats", []) or [])
        if document_formats:  # the user asked for a file: the model writes the document itself
            guidance = (f"{guidance}\n\n" if guidance else "") + document_generator.content_instructions(document_formats)
        # Layout only (answer type, tables, headings); routed once and reused by generation and repair.
        answer_plan = answer_style_router.route(
            cleaned_query, selected_passages, raw_question=query, is_follow_up=is_follow_up, intent=retrieval_intent,
        )

        # The draft is generated in full and never shown before verification (F-03).
        yield {"type": "status", "stage": "generating", "message": "Generating response..."}
        # strict_grounding wraps synchronous calls only: no yield may run inside it (rag_stages/mode.py).
        with trace.stage("generation"), strict_grounding(policy_active):
            gen_res = self._generate_grounded_answer(
                cleaned_query, selected_passages, source_type=selected_source_type, guidance=guidance,
                answer_plan=answer_plan, chat_history=chat_history, historical_memory=historical_memory,
                summary=summary, regeneration_index=regeneration_index,
            )
        generation = gen_res.get("generation") or GenerationResult()
        if generation.available is False:
            # Every LLM tier failed: approved SAP web search is the final fallback.
            yield {"type": "status", "stage": "web_search", "message": "Checking approved SAP web sources..."}
            web_passages = self._final_web_search(
                web_query, selected_passages, web_results, comp_result.get("eligible_candidates")
            )
            elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
            if web_passages:
                logger.info("All LLM tiers failed (category=%s); answering from %d approved web sources.",
                            generation.failure_category, len(web_passages))
                return self._web_fallback_result(
                    query=cleaned_query, route=selected_route.value, generation=generation,
                    retrieved=top_kb_chunks, passages=web_passages, answer_plan=answer_plan,
                    elapsed_ms=elapsed_ms, kb_score=document_match_score,
                )
            logger.warning("All LLM tiers and the web-search fallback failed (category=%s).", generation.failure_category)
            yield {"type": "status", "stage": "unavailable", "message": "No response could be generated."}
            return self._unavailable_result(
                route=selected_route.value,
                generation=generation,
                retrieved=top_kb_chunks,
                passages=selected_passages,
                answer_plan=answer_plan,
                elapsed_ms=elapsed_ms,
                kb_score=document_match_score,
                answer=ALL_METHODS_UNAVAILABLE_RESPONSE,
            )
        candidate_answer = gen_res["answer"]
        initial_score = gen_res.get("grounded_score", 0.85)
        initial_verification = gen_res.get("verification") or {
            "grounding_score": initial_score,
            "verification_status": gen_res.get("verification_status", "verified"),
            "passes_grounding_gate": gen_res.get(
                "passes_grounding_gate", initial_score >= settings.ANSWER_GROUNDING_THRESHOLD
            ),
            "unsupported_claims": gen_res.get("unsupported_claims", []),
            "critical_unsupported_claims": gen_res.get("critical_unsupported_claims", []),
        }

        # Claim verification, one controlled repair, deterministic guard, revalidation.
        yield {"type": "status", "stage": "verifying_claims", "message": "Finalizing response..."}
        with trace.stage("verification"), strict_grounding(policy_active):
            final_answer, final_verification, repair_info, verification_status = self._finalize_answer(
                cleaned_query, candidate_answer, selected_passages, selected_source_type, scope, guidance,
                verification=initial_verification, answer_plan=answer_plan,
                **(verification_options if intent or parts else {}),
            )
        # A local flag, not the per-request override: this region yields status events.
        strict = policy_active or not effective_reference_mode()
        if strict and not final_verification.get("passes_grounding_gate", False):
            retry_web = (
                not should_trigger_tavily
                and settings.AUTO_MULTI_SOURCE_FALLBACK
                and settings.WEB_FALLBACK_ENABLED
            )
            web_retry_results = []
            if retry_web:
                yield {"type": "status", "stage": "web_search", "message": "Checking approved SAP web sources..."}
                try:
                    web_retry_results = web_search_service.search_sap_authoritative(search_query)
                except Exception as exc:
                    logger.warning("Grounding-triggered web fallback failed (%s)", type(exc).__name__)

            if web_retry_results:
                retry_passages = self._prepare_evidence(list(top_kb_chunks) + list(web_retry_results))
                retry_source_type = "combined" if top_kb_chunks else "web"
                retry_guidance = self._generation_guidance(scope, retry_passages, query=cleaned_query)
                retry_guidance = "\n\n".join(filter(None, (retry_guidance, intent_guidance)))
                if document_formats:
                    retry_guidance = "\n\n".join(filter(None, (retry_guidance, document_generator.content_instructions(document_formats))))
                retry_plan = answer_style_router.route(
                    cleaned_query, retry_passages, raw_question=query, is_follow_up=is_follow_up, intent=retrieval_intent,
                )
                yield {"type": "status", "stage": "generating", "message": "Preparing an answer from retrieved and web evidence..."}
                with strict_grounding(policy_active):
                    retry_result = self._generate_grounded_answer(
                        cleaned_query, retry_passages, source_type=retry_source_type, guidance=retry_guidance,
                        answer_plan=retry_plan, chat_history=chat_history,
                        historical_memory=historical_memory, summary=summary,
                    )
                retry_generation = retry_result.get("generation") or GenerationResult()
                if retry_generation.available is not False:
                    retry_candidate = retry_result["answer"]
                    retry_verification = retry_result.get("verification") or {
                        "grounding_score": retry_result.get("grounded_score"),
                        "verification_status": retry_result.get("verification_status", "verified"),
                        "passes_grounding_gate": retry_result.get("passes_grounding_gate", False),
                        "unsupported_claims": retry_result.get("unsupported_claims", []),
                        "critical_unsupported_claims": retry_result.get("critical_unsupported_claims", []),
                    }
                    yield {"type": "status", "stage": "verifying_claims", "message": "Verifying the web-backed response..."}
                    with strict_grounding(policy_active):
                        retry_final, retry_final_verification, retry_repair, retry_status = self._finalize_answer(
                            cleaned_query, retry_candidate, retry_passages, retry_source_type, scope, retry_guidance,
                            verification=retry_verification, answer_plan=retry_plan,
                            **({**verification_options, "allow_repair": not repair_info["attempted"]} if intent or parts else {}),
                        )
                    retry_repair["attempted"] = retry_repair["attempted"] or repair_info["attempted"]
                    # Keep the web-backed retry unless it is worse supported, even when neither passes the gate:
                    # its evidence is the original evidence plus the web results.
                    if retry_final_verification.get("passes_grounding_gate", False) or (
                        self._verification_rank(retry_final_verification) <= self._verification_rank(final_verification)
                    ):
                        candidate_answer = retry_candidate
                        final_answer = retry_final
                        final_verification = retry_final_verification
                        repair_info = retry_repair
                        verification_status = retry_status
                        generation = retry_generation
                        selected_passages = retry_passages
                        selected_source_type = retry_source_type
                        selected_quality = float(retry_final_verification.get("grounding_score") or 0.0)
                        answer_plan = retry_plan
                        should_trigger_tavily = True
                        evidence_selection["selection_summary"] = "Internal answer failed grounding; retried against approved SAP web evidence."

            if not policy_active and not final_verification.get("passes_grounding_gate", False):
                # Strict mode without the evidence policy (REFERENCE_MODE_ENABLED=False): a generated answer exists,
                # so it is not replaced by an error message: its unconfirmed technical claims are removed and it is
                # published, never as verified. Guard reasons stay in diagnostics; the user sees a caveat only for a
                # release mismatch, and the scope's clarifying question when an ambiguous procedure was removed.
                final_answer, final_verification, verification_status = self._publish_unverified(
                    cleaned_query, final_answer, final_verification, selected_passages, selected_source_type, scope,
                )
                repair_info["published_unverified"] = True
                logger.info("Answer failed the grounding gate; published as %s.", verification_status)
                evidence_selection["selection_summary"] = (
                    "The answer did not pass claim verification and is published as unverified."
                )
        if policy_active:
            # Claim policy (AC1), decided from the final verification: after repair, the guard and the web retry.
            # The parts are the user's own (user_question_parts), never the synthetic retrieval aspects.
            outcome, final_answer, final_verification = self._apply_claim_policy(
                cleaned_query, final_answer, final_verification, selected_passages, selected_source_type,
                **({"request_parts": tuple(parts)} if parts else {}),
            )
            trace.note(claim_policy=outcome.value)
            if outcome == PolicyOutcome.NONE:
                logger.info("[RAG] Claim policy: no question part is answered by a supported claim; abstaining.")
                return self._abstain_payload(
                    selected_route.value, document_match_score, internal_conf, trace, query_hash=query_hash,
                    summary=(
                        "No question part is answered by a supported claim after verification and repair; "
                        "abstained instead of publishing the unverified answer."
                    ),
                )
            repair_info["claim_policy"] = outcome.value
            if outcome == PolicyOutcome.PARTIAL:
                verification_status = "partial"
                evidence_selection["selection_summary"] = (
                    "Only the supported part of the answer is published; the unanswered question parts are named."
                )
        if posting_required:
            issues, checked = business_intent.check_postings(final_answer)
            if checked != final_answer:
                final_answer = checked
                final_verification = grounding_service.verify_answer(
                    cleaned_query, final_answer, selected_passages, source_type=selected_source_type,
                )
            if issues:
                final_answer = "\n\n".join(filter(None, (final_answer.strip(), business_intent.ACCOUNTING_LIMITATION)))
                if verification_status == "verified":
                    verification_status = "partial"
            trace.note(posting_answer_complete=not issues)
        final_grounding_score = final_verification.get("grounding_score", initial_score)
        validation_audit = self._validation_audit(
            cleaned_query, document_match_score, selected_passages, final_verification, aspect_results, scope, repair_info
        )
        self._attach_answer_style(validation_audit, answer_plan)

        follow_ups = followup_service.generate_followup_questions(
            cleaned_query, strip_markers(final_answer), selected_passages
        )
        citations, web_sources = self._build_citations(selected_passages)
        comparison_summary = self._comparison_summary(comp_result) if comp_result else {
            "source_scores": {"knowledge_base": round(float(document_match_score), 4)},
            "comparison_audit": None,
        }

        # Visual retrieval only when the user explicitly asks for diagrams/illustrations.
        relevant_images = []
        if web_search_service.wants_visuals(cleaned_query):
            try:
                relevant_images = web_search_service.search_sap_images(cleaned_query)
            except Exception as e:
                logger.warning(f"Visual search failed: {e}")

        # RAG -> web -> LLM: when neither the knowledge base, an attachment nor the approved web search gave a usable
        # source, the answer is the model's own knowledge. Say so in the answer (regular users never see the source
        # type), and mark it for the admin view. Billing is unchanged (it is a generated answer, not a decline).
        if (
            settings.UNSUPPORTED_ANSWER_NOTICE_ENABLED and not has_attachments and not historical_memory
            and not usable_passages(selected_passages) and not comp_result.get("winning_candidate")
            and final_answer.strip() and final_answer.strip() != UNAVAILABLE_RESPONSE
        ):
            selected_source_type = LLM_KNOWLEDGE_SOURCE_TYPE
            final_answer = f"{final_answer.rstrip()}\n\n{UNSUPPORTED_ANSWER_NOTICE}"
            evidence_selection["selection_summary"] = (
                "No knowledge-base, attached or approved web source supported this question; "
                "the answer is the model's own SAP BRIM knowledge and says so."
            )
            logger.info("[RAG] No supporting source; answered from the model's own knowledge with a notice.")

        if document_formats and final_answer.strip() != UNAVAILABLE_RESPONSE:
            final_answer = self._documents_message(final_answer, document_formats, owner_id, cleaned_query)

        # Mixed emotional + technical question: brief acknowledgment before the verified answer.
        if selected_route == QueryRoute.MIXED_QUERY and routing_decision.emotional_part:
            ack = query_router.get_acknowledgment(routing_decision.emotional_part)
            if not final_answer.startswith(ack):
                final_answer = f"{ack}\n\n{final_answer}"

        elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
        logger.info(
            f"[QueryRouter Execution] Route: {selected_route.value} | Retrieval Executed: True | "
            f"Duration: {elapsed_ms}ms | Streamed: {streamed}"
        )
        diagnostics = self._generation_diagnostics(
            generation, top_kb_chunks, selected_passages, final_answer, candidate_answer,
            repair_info, answer_plan, elapsed_ms,
        )
        logger.debug(f"Answer Generation Diagnostics: {json.dumps(diagnostics)}")
        trace.note(outcome="evidence_limited" if repair_info.get("published_unverified") else verification_status)
        self._attach_stage_trace(trace, diagnostics, validation_audit, query_hash=query_hash)

        internal_evidence = {}
        if include_internal_release_metadata:
            kb_refs = {item["ref"] for item in citations if item["source_type"] == "knowledge_base"}
            internal_evidence["internal_release_by_ref"] = {
                passage["evidence_id"]: passage["sap_release"]
                for passage in selected_passages
                if passage.get("evidence_id") in kb_refs and passage.get("sap_release")
            }

        return {
            "answer": final_answer,
            "route": selected_route.value,
            "source_type": selected_source_type,
            "grounding_score": final_grounding_score,
            "grounded_score": final_grounding_score,
            "is_in_rag_pipeline": internal_conf >= retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD"),
            "kb_score": round(document_match_score, 4),
            "web_score": round(max((c["calibrated_relevance_score"] for c in comp_result.get("all_candidates", []) if c["source_type"] == "web"), default=0.0), 4) if comp_result else round(selected_quality, 4) if should_trigger_tavily else 0.0,
            "winning_score": round(selected_quality, 4),
            "source_scores": comparison_summary["source_scores"],
            "selected_source": selected_source_type,
            "verification_status": verification_status,
            "internal_evidence_confidence": internal_conf,
            "selected_evidence_quality": selected_quality,
            "external_search_used": should_trigger_tavily,
            "citations": citations,
            "web_sources": web_sources,
            "images": relevant_images,
            "follow_up_questions": follow_ups,
            "selection_summary": evidence_selection.get("selection_summary", ""),
            "model_used": generation.model,
            "provider_used": generation.provider,
            "failed_over": generation.failed_over,
            # Grounding repairs of this answer (admin diagnostic); "regeneration_count" is the user's
            # Regenerate count, which the chat API sets.
            "repair_count": 1 if repair_info["attempted"] else 0,
            "shadow_audit": shadow_audit,
            "comparison_audit": comparison_summary["comparison_audit"],
            # Admin/audit only: stripped for ordinary users by the API layer.
            "answer_decision": validation_audit.get("decision"),
            "validation_audit": validation_audit,
            "diagnostics": diagnostics,
            **internal_evidence,
        }

    def _build_citations(self, passages: List[Dict[str, Any]]):
        """Citations (documents, attachments, repositories) and web sources for the selected evidence."""
        citations: List[Dict[str, Any]] = []
        web_sources: List[Dict[str, Any]] = []
        for p in passages:
            src_type = p.get("source_type") or ("web" if p.get("url") else "knowledge_base")
            if src_type == "attached_document":
                citations.append({
                    "source_type": "attached_document",
                    "chunk_id": "att-doc",
                    "document": p.get("document_name") or p.get("document") or "Attached Document",
                    "page": 1,
                    "section": p.get("section") or "Attached Document Content",
                    "score": 1.0,
                    "snippet": (p.get("snippet") or p.get("chunk_text") or "")[:350],
                    "ref": p.get("evidence_id"),
                })
            elif src_type == "knowledge_base":
                citations.append({**self._format_kb_citation(p), "ref": p.get("evidence_id")})
            elif src_type == "github_repo":
                citations.append({
                    "source_type": "github_repo",
                    "chunk_id": str(p.get("candidate_id") or p.get("chunk_id") or ""),
                    "document": p.get("document_name") or f"github:{p.get('repo_name', 'repository')}",
                    "page": 1,
                    "section": p.get("section") or p.get("file_path") or "Repository Source",
                    "score": round(float(p.get("final_score", p.get("calibrated_relevance_score", p.get("score", 0.7)))), 4),
                    "snippet": (p.get("snippet") or p.get("chunk_text") or "").replace("\ufffd", "-").strip(),
                    "ref": p.get("evidence_id"),
                })
            elif src_type == "web":
                web_sources.append({
                    "title": p.get("title") or p.get("document_name") or "SAP Official Documentation",
                    "url": p.get("url", ""),
                    "domain": p.get("domain", "help.sap.com"),
                    "snippet": (p.get("snippet") or p.get("chunk_text") or "").replace("\ufffd", "-").strip(),
                    "ref": p.get("evidence_id"),
                })
        return self._dedupe_citations(citations), web_sources

    def stream_query(
        self,
        db: Session,
        query: str,
        chat_history: Optional[List[Dict[str, Any]]] = None,
        user: Optional[Any] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
        chat_id: Optional[str] = None,
        regeneration_index: Optional[int] = None,
    ) -> Generator[Dict[str, Any], None, None]:
        """
        Progressive Streaming Pipeline for SAP BRIM Knowledge Assistant with Security Enforcement.
        Emits realistic status events during retrieval, evidence evaluation, planning,
        and claim verification.
        Buffers candidate answer tokens to guarantee that unverified text is NOT displayed
        before passing the 80% grounding gate.
        Then streams the verified text smoothly to the user.
        """
        start_time = time.perf_counter()
        # 0. Resolve user identity and role
        user_id = getattr(user, "id", None) if user else None
        # Document-level access control: only documents sharing the caller's groups are retrieved (F-01).
        access_groups = retrieval_groups(user)
        has_attachments = bool(attachments)

        if chat_id and chat_history is None:
            chat_history = conversation_memory_service.get_recent_messages(db, chat_id, limit=20)
        identity = classify_identity(query, chat_history)
        if identity:
            profile = identity_payload(identity, user=user, history=chat_history, mode="scholar")
            yield {"type": "token", "content": profile["answer"] + ("\n\n" if identity.remainder else "")}
            if identity.remainder:
                for event in self.stream_query(db, identity.remainder, chat_history=chat_history, user=user,
                        attachments=attachments, chat_id=chat_id, regeneration_index=regeneration_index):
                    if event.get("type") == "done":
                        event = {**event, "answer": profile["answer"] + "\n\n" + event["answer"]}
                    yield event
            else:
                yield {"type": "done", **profile}
            return

        # Strict 20-message conversation context window
        if chat_id and chat_history is None:
            chat_history = conversation_memory_service.get_recent_messages(db, chat_id, limit=20)
        elif chat_history:
            chat_history = chat_history[-20:]

        historical_memory: List[Dict[str, Any]] = []

        # Check for conversation memory intent (exact first question, history recall, cross-conversation)
        memory_intent = conversation_memory_service.classify_intent(query, chat_history=chat_history)
        summary = (
            conversation_memory_service.get_chat_summary(db, chat_id)
            if chat_id and _needs_conversation_summary(memory_intent, chat_history) else None
        )

        if memory_intent == MemoryIntent.FIRST_MESSAGE_LOOKUP:
            first_msg = conversation_memory_service.get_first_user_message(db, chat_id) if chat_id else None
            if first_msg:
                first_clean = re.sub(r"^\[Attached:.*?\]\n\n", "", first_msg["content"].strip(), flags=re.DOTALL)
                ts_str = first_msg["created_at"].strftime("%Y-%m-%d %H:%M:%S UTC") if isinstance(first_msg["created_at"], datetime) else str(first_msg["created_at"])
                ans_text = (
                    f"Your first question in this chat was:\n\n"
                    f"> \"{first_clean}\"\n\n"
                    f"*(Sent: {ts_str}, Message ID: `{first_msg['id']}`)*"
                )
            else:
                ans_text = "There are no previous questions recorded in this conversation."

            yield {
                "type": "status",
                "stage": "thinking",
                "message": "Retrieving from conversation memory..."
            }
            yield from self._verified_token_events(ans_text)

            follow_ups = followup_service.generate_starter_followups()
            yield {
                "type": "done",
                "answer": ans_text,
                "source_type": "conversation_memory",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 1.0,
                "selected_source": "conversation_memory",
                "verification_status": "unverified",
                "internal_evidence_confidence": 1.0,
                "selected_evidence_quality": 1.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": follow_ups,
                "selection_summary": "Retrieved first user question from conversation history."
            }
            return

        if memory_intent == MemoryIntent.LAST_MESSAGE_LOOKUP:
            last_msg = conversation_memory_service.get_last_user_message(db, chat_id) if chat_id else None
            if last_msg:
                last_clean = re.sub(r"^\[Attached:.*?\]\n\n", "", last_msg["content"].strip(), flags=re.DOTALL)
                ts_str = last_msg["created_at"].strftime("%Y-%m-%d %H:%M:%S UTC") if isinstance(last_msg["created_at"], datetime) else str(last_msg["created_at"])
                ans_text = (
                    f"Your last question prior to this was:\n\n"
                    f"> \"{last_clean}\"\n\n"
                    f"*(Sent: {ts_str}, Message ID: `{last_msg['id']}`)*"
                )
            else:
                ans_text = "There are no prior messages found in this conversation."

            yield {
                "type": "status",
                "stage": "thinking",
                "message": "Retrieving from conversation memory..."
            }
            yield from self._verified_token_events(ans_text)

            follow_ups = followup_service.generate_starter_followups()
            yield {
                "type": "done",
                "answer": ans_text,
                "source_type": "conversation_memory",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 1.0,
                "selected_source": "conversation_memory",
                "verification_status": "unverified",
                "internal_evidence_confidence": 1.0,
                "selected_evidence_quality": 1.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": follow_ups,
                "selection_summary": "Retrieved last message directly from conversation history."
            }
            return

        if memory_intent == MemoryIntent.CROSS_CONVERSATION_RECALL:
            exclude_ids = [m.get("id") for m in (chat_history or [])]
            hist_msgs = conversation_memory_service.search_history(
                db, query, user_id=user_id, current_chat_id=chat_id,
                exclude_message_ids=exclude_ids, cross_conversation=True, top_k=5
            )
            if not hist_msgs:
                ans_text = "I searched your other conversations, but could not find any earlier discussion matching your query."
                yield {"type": "status", "stage": "thinking", "message": "Searching conversation history..."}
                yield from self._verified_token_events(ans_text)
                yield {
                    "type": "done",
                    "answer": ans_text,
                    "source_type": "conversation_memory",
                    "grounding_score": None,
                    "is_in_rag_pipeline": False,
                    "kb_score": 0.0,
                    "web_score": 0.0,
                    "winning_score": 1.0,
                    "selected_source": "conversation_memory",
                    "verification_status": "unverified",
                    "internal_evidence_confidence": 0.0,
                    "selected_evidence_quality": 0.0,
                    "external_search_used": False,
                    "citations": [],
                    "web_sources": [],
                    "follow_up_questions": followup_service.generate_starter_followups(),
                    "selection_summary": "Searched other conversations; no matching records found."
                }
                return

            yield {"type": "status", "stage": "thinking", "message": "Recalling from other conversations..."}
            token_buffer = ""
            generation = GenerationResult()
            for token in llm_service.stream_answer(
                query, evidence=[], source_type="conversation_memory",
                chat_history=chat_history, historical_memory=hist_msgs, summary=summary, result=generation,
            ):
                token_buffer += token
                yield {"type": "token", "content": token}

            yield {
                "type": "done",
                "answer": token_buffer,
                "source_type": "unavailable" if generation.available is False else "conversation_memory",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 1.0,
                "selected_source": "unavailable" if generation.available is False else "conversation_memory",
                "verification_status": "unavailable" if generation.available is False else "unverified",
                "internal_evidence_confidence": 1.0,
                "selected_evidence_quality": 1.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": followup_service.generate_starter_followups(),
                "selection_summary": "Answered from cross-conversation memory."
            }
            return

        if memory_intent == MemoryIntent.HISTORY_RECALL:
            exclude_ids = [m.get("id") for m in (chat_history or [])]
            hist_msgs = conversation_memory_service.search_history(
                db, query, user_id=user_id, current_chat_id=chat_id,
                exclude_message_ids=exclude_ids, cross_conversation=False, top_k=5
            )
            if not hist_msgs and not chat_history:
                ans_text = "I reviewed our conversation history, but could not find any previous mention of that in our messages."
                yield {"type": "status", "stage": "thinking", "message": "Searching conversation history..."}
                yield from self._verified_token_events(ans_text)
                yield {
                    "type": "done",
                    "answer": ans_text,
                    "source_type": "conversation_memory",
                    "grounding_score": None,
                    "is_in_rag_pipeline": False,
                    "kb_score": 0.0,
                    "web_score": 0.0,
                    "winning_score": 1.0,
                    "selected_source": "conversation_memory",
                    "verification_status": "unverified",
                    "internal_evidence_confidence": 0.0,
                    "selected_evidence_quality": 0.0,
                    "external_search_used": False,
                    "citations": [],
                    "web_sources": [],
                    "follow_up_questions": followup_service.generate_starter_followups(),
                    "selection_summary": "Searched conversation history; no matching records found."
                }
                return

            yield {"type": "status", "stage": "thinking", "message": "Recalling from conversation history..."}
            token_buffer = ""
            generation = GenerationResult()
            for token in llm_service.stream_answer(
                query, evidence=[], source_type="conversation_memory",
                chat_history=chat_history, historical_memory=hist_msgs, summary=summary, result=generation,
            ):
                token_buffer += token
                yield {"type": "token", "content": token}

            yield {
                "type": "done",
                "answer": token_buffer,
                "source_type": "unavailable" if generation.available is False else "conversation_memory",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 1.0,
                "selected_source": "unavailable" if generation.available is False else "conversation_memory",
                "verification_status": "unavailable" if generation.available is False else "unverified",
                "internal_evidence_confidence": 1.0,
                "selected_evidence_quality": 1.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": followup_service.generate_starter_followups(),
                "selection_summary": "Answered from historical conversation memory."
            }
            return

        if memory_intent == MemoryIntent.MIXED:
            exclude_ids = [m.get("id") for m in (chat_history or [])]
            historical_memory = conversation_memory_service.search_history(
                db, query, user_id=user_id, current_chat_id=chat_id,
                exclude_message_ids=exclude_ids, cross_conversation=False, top_k=5
            )

        # STAGE 0: Intelligent Query Routing Execution: the LLM reads the intent first (also fixes spelling)
        query, analysis, routing_decision = self._route_with_intent(
            query, chat_history, has_attachments, db=db, access_groups=access_groups
        )
        token_meter.mark_free(not has_attachments and is_free_decision(routing_decision))
        direct_query = analysis.standalone_question if analysis else query
        selected_route = routing_decision.route
        semantic_identity = analyzed_identity(analysis)
        if semantic_identity:
            profile = identity_payload(semantic_identity, user=user, history=chat_history, mode="scholar")
            yield {"type": "token", "content": profile["answer"]}
            yield {"type": "done", **profile}
            return
        logger.info(
            f"[QueryRouter] Route: {selected_route.value} | "
            f"Requires Retrieval: {routing_decision.requires_retrieval} | Streamed: True"
        )
        if analysis is not None and analysis.requested_language:
            # Consumed by the chat handler (never sent to the browser): the language asked for in this message.
            yield {"type": "answer_language", "requested": analysis.requested_language}

        # Path A: Sentimental and Casual Questions -> Direct LLM Stream (Bypass RAG completely)
        if not has_attachments and selected_route == QueryRoute.EMOTIONAL_CASUAL:
            logger.info("[RAG] Fast-path routing: emotional_casual (direct LLM, no retrieval required)")
            yield {
                "type": "status",
                "stage": "generating",
                "message": "Generating response..."
            }
            token_buffer = ""
            for token in llm_service.stream_emotional_casual_reply(query, chat_history=chat_history, regeneration_index=regeneration_index):
                token_buffer += token
                yield {
                    "type": "token",
                    "content": token
                }

            follow_ups = followup_service.generate_starter_followups()
            elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.info(
                f"[QueryRouter Execution] Route: EMOTIONAL_CASUAL | Retrieval Executed: False | "
                f"Duration: {elapsed_ms}ms | Streamed: True"
            )
            yield {
                "type": "done",
                "answer": token_buffer,
                "source_type": "conversational",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 0.0,
                "selected_source": "conversational",
                "route": selected_route.value,
                "verification_status": "unverified",
                "internal_evidence_confidence": 0.0,
                "selected_evidence_quality": 0.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": follow_ups,
                "selection_summary": "Handled directly via LLM without retrieval (emotional/casual query)."
            }
            return

        # Path G: a question that is not about SAP -> streamed by the LLM, not refused
        if selected_route == QueryRoute.GENERAL:
            logger.info("[RAG] Fast-path routing: general (direct LLM, no retrieval required) | Streamed: True")
            formats = routing_decision.output_formats
            yield {"type": "status", "stage": "generating", "message": "Creating your document..." if formats else "Generating response..."}
            token_buffer = ""
            for token in llm_service.stream_general_reply(
                    document_generator.query_with_instructions(query, formats) if formats else query,
                    chat_history=chat_history, regeneration_index=regeneration_index):
                token_buffer += token
                if not formats:
                    yield {"type": "token", "content": token}
            if formats:
                if token_buffer.strip() != UNAVAILABLE_RESPONSE:
                    token_buffer = self._documents_message(token_buffer, formats, user_id, query)
                yield from self._verified_token_events(token_buffer)
            yield {"type": "done", **self._direct_payload(
                token_buffer, selected_route, "Answered directly via LLM (general, non-SAP question).")}
            return

        # Path K: genuinely ambiguous -> one clarifying question
        if selected_route == QueryRoute.CLARIFICATION:
            question = analysis.clarification_question
            yield {"type": "token", "content": question}
            yield {"type": "done", **self._direct_payload(
                question, selected_route, "Asked the user to clarify an ambiguous question.", source_type="conversational")}
            return

        # Path B: Simple Conceptual SAP Questions -> Direct LLM Stream (Bypass RAG completely)
        if self._simple_direct_reply_wanted(db, routing_decision, direct_query, access_groups, has_attachments, analysis):
            logger.info("[RAG] Fast-path routing: simple_sap (direct LLM, no retrieval required)")
            yield {
                "type": "status",
                "stage": "generating",
                "message": "Generating response..."
            }
            token_buffer = ""
            for token in llm_service.stream_simple_sap_reply(direct_query, chat_history=chat_history, regeneration_index=regeneration_index):
                token_buffer += token
            token_buffer = finish_direct_answer(token_buffer)
            yield from self._verified_token_events(token_buffer)

            follow_ups = followup_service.generate_starter_followups()
            elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.info(
                f"[QueryRouter Execution] Route: SIMPLE_SAP | Retrieval Executed: False | "
                f"Duration: {elapsed_ms}ms | Streamed: True"
            )
            yield {
                "type": "done",
                "answer": token_buffer,
                "source_type": "direct_llm",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 0.0,
                "selected_source": "direct_llm",
                "route": selected_route.value,
                "verification_status": "unverified",
                "internal_evidence_confidence": 0.0,
                "selected_evidence_quality": 0.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": follow_ups,
                "selection_summary": "Handled directly via LLM without retrieval (simple conceptual SAP question)."
            }
            return

        # Mixed Queries with Simple SAP Technical Part -> Direct LLM Stream with brief acknowledgment
        if not has_attachments and settings.SIMPLE_SAP_FAST_PATH_ENABLED and selected_route == QueryRoute.MIXED_QUERY and routing_decision.technical_route == QueryRoute.SIMPLE_SAP:
            ack = query_router.get_acknowledgment(routing_decision.emotional_part)
            tech_q = routing_decision.technical_part or query
            logger.info("[RAG] Fast-path routing: mixed_simple (direct LLM with acknowledgment)")
            yield {
                "type": "status",
                "stage": "generating",
                "message": "Generating response..."
            }
            token_buffer = ""
            for token in llm_service.stream_simple_sap_reply(tech_q, chat_history=chat_history, regeneration_index=regeneration_index):
                token_buffer += token
            token_buffer = f"{ack} {finish_direct_answer(token_buffer)}"
            yield from self._verified_token_events(token_buffer)

            follow_ups = followup_service.generate_starter_followups()
            elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.info(
                f"[QueryRouter Execution] Route: MIXED_QUERY (Simple) | Retrieval Executed: False | "
                f"Duration: {elapsed_ms}ms | Streamed: True"
            )
            yield {
                "type": "done",
                "answer": token_buffer.strip(),
                "source_type": "direct_llm",
                "grounding_score": None,
                "is_in_rag_pipeline": False,
                "kb_score": 0.0,
                "web_score": 0.0,
                "winning_score": 0.0,
                "selected_source": "direct_llm",
                "route": selected_route.value,
                "verification_status": "unverified",
                "internal_evidence_confidence": 0.0,
                "selected_evidence_quality": 0.0,
                "external_search_used": False,
                "citations": [],
                "web_sources": [],
                "follow_up_questions": follow_ups,
                "selection_summary": "Handled directly via LLM with emotional acknowledgment and simple SAP answer."
            }
            return

        # Retrieval-backed answer: one implementation shared with process_query (F-27).
        result = yield from self._answer_pipeline(
            db, query, chat_history=chat_history, attachments=attachments, summary=summary,
            historical_memory=historical_memory, routing_decision=routing_decision, start_time=start_time,
            access_groups=access_groups,
            analysis=analysis,
            owner_id=user_id,
            streamed=True,
            regeneration_index=regeneration_index,
        )
        # Only verified text reaches the client: verification, repair and guard already ran (F-03).
        yield from self._verified_token_events(result["answer"])
        yield {"type": "done", **result}


rag_service = RAGService()
