"""Deterministic high-confidence SAP routing, using the existing intent analysis for ambiguity."""

import re

from backend.app.config import settings
from backend.app.schemas.intelligent_routing import IntelligentRoutingDecision, QueryIntent
from backend.app.services.sap_identifier_validator import extract_identifiers
from backend.app.services.rag_stages.business_intent import BusinessIntent


_RECENT = re.compile(
    r"\b(latest|current|currently|recent(?:ly)?|newly|new|introduced|deprecated|deprecation|obsolete|"
    r"release[- ]specific|release notes?|what changed|updated|updates?|migration changes?|"
    r"release\s+(?:20\d{2}|cloud|on[- ]premise))\b", re.I
)
_TCODE = re.compile(
    r"\b(t[- ]?codes?|transaction codes?|valid\s+(?:sap\s+)?transactions?|valid t[- ]?code|which\s+transactions?|list\s+transactions?|"
    r"transactions?\s+(?:used|available|for|in|have|changed)|transaction\s+(?:to|for|in)\b|"
    r"used to (?:display|maintain|reverse|create))\b", re.I
)
_DOC = re.compile(r"\b(this document|these documents|uploaded (?:file|document)|in the attached|in this pdf|in my file)\b", re.I)
_COMPLEX = re.compile(r"\b(troubleshoot|root cause|end[- ]to[- ]end|compare|architecture|design|multiple steps|why does|how do .* configure)\b", re.I)
_SAP = re.compile(r"\b(sap|brim|som|convergent invoicing|convergent charging|fi-ca|subscription order)\b", re.I)


class IntelligentQueryRouter:
    """Cheap routing rules; ambiguous intent falls back to the already-run intent analyzer."""

    def route(self, original_query: str, rewritten_query: str = "", analysis=None, *, mode: str = "scholar") -> IntelligentRoutingDecision:
        # Sprint has no knowledge base to check a transaction code against, so with the router off it still
        # applies the t-code/identifier rule (ROUTER_WEB_FOR_TCODES): its web check verifies or withholds the code.
        sprint_tcode_only = mode == "sprint" and getattr(settings, "ROUTER_WEB_FOR_TCODES", True)
        if not settings.INTELLIGENT_ROUTER_ENABLED and not sprint_tcode_only:
            return IntelligentRoutingDecision(
                primary_intent=QueryIntent.GENERAL_SAP_KNOWLEDGE,
                confidence=1.0,
                reason="Intelligent routing disabled; preserve existing route",
                requires_kb_retrieval=(mode != "sprint"),
            )

        original = original_query or ""
        semantic = rewritten_query or original
        combined = f"{original}\n{semantic}"
        recent = bool(_RECENT.search(combined)) and bool(_SAP.search(combined))
        identifiers = extract_identifiers(original)
        tcode = bool(_TCODE.search(combined)) or getattr(analysis, "business_intent", None) == BusinessIntent.TRANSACTION_CODES
        technical = bool(identifiers)
        document_specific = bool(_DOC.search(combined))
        complex_reasoning = bool(_COMPLEX.search(semantic))
        ambiguous = bool(getattr(analysis, "needs_clarification", False))

        intents = []
        if tcode:
            intents.append(QueryIntent.SAP_TCODE_LOOKUP)
        if recent:
            intents.append(QueryIntent.RECENT_SAP_INFORMATION)
        if technical:
            intents.append(QueryIntent.SAP_TECHNICAL_IDENTIFIER)
        if document_specific:
            intents.append(QueryIntent.DOCUMENT_SPECIFIC_QUERY)
        if complex_reasoning:
            intents.append(QueryIntent.COMPLEX_SAP_REASONING)
        if ambiguous:
            intents.append(QueryIntent.AMBIGUOUS_SAP_QUERY)
        if not intents:
            intents.append(QueryIntent.GENERAL_SAP_KNOWLEDGE)

        # T-code and freshness verification are the only deterministic forced-web cases.
        # An identifier-only question can still be asking whether a token is a transaction, table,
        # BAPI or another object (e.g. CRMD_ORDER); use the same exact-source check.
        force_tcode_web = (tcode or technical) and getattr(settings, "ROUTER_WEB_FOR_TCODES", True)
        force_recent_web = (recent and getattr(settings, "ROUTER_WEB_FOR_RECENT_INFO", True)
                            and settings.INTELLIGENT_ROUTER_ENABLED)
        requires_web = bool(force_tcode_web or force_recent_web)
        confidence = 0.97 if (tcode or recent) else 0.86 if technical or document_specific else 0.72 if complex_reasoning else 0.68
        reason = (
            "Transaction-code or exact SAP identifier requires source verification" if (tcode or technical) else
            "Freshness or release information requires dated SAP sources" if recent else
            "Original query contains a technical identifier" if technical else
            "Query refers to user-provided documentation" if document_specific else
            "Multi-step or architectural SAP reasoning" if complex_reasoning else
            "Existing intent analysis marked the SAP query ambiguous" if ambiguous else
            "Ordinary SAP knowledge query; use the existing mode workflow"
        )
        return IntelligentRoutingDecision(
            primary_intent=intents[0],
            secondary_intents=intents[1:],
            requires_web_search=requires_web,
            requires_kb_retrieval=(mode != "sprint"),
            freshness_verification=recent,
            requires_identifier_verification=bool(
                (technical or tcode) and getattr(settings, "ROUTER_IDENTIFIER_VERIFICATION", True)
            ),
            confidence=confidence,
            reason=reason,
        )


intelligent_query_router = IntelligentQueryRouter()
