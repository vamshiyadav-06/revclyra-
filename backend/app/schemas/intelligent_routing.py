"""Validated internal routing decision; never returned in regular-user payloads."""

from enum import Enum
from pydantic import BaseModel, ConfigDict, Field
from typing import List


class QueryIntent(str, Enum):
    SAP_TCODE_LOOKUP = "SAP_TCODE_LOOKUP"
    RECENT_SAP_INFORMATION = "RECENT_SAP_INFORMATION"
    SAP_TECHNICAL_IDENTIFIER = "SAP_TECHNICAL_IDENTIFIER"
    GENERAL_SAP_KNOWLEDGE = "GENERAL_SAP_KNOWLEDGE"
    COMPLEX_SAP_REASONING = "COMPLEX_SAP_REASONING"
    DOCUMENT_SPECIFIC_QUERY = "DOCUMENT_SPECIFIC_QUERY"
    AMBIGUOUS_SAP_QUERY = "AMBIGUOUS_SAP_QUERY"


class IntelligentRoutingDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    primary_intent: QueryIntent
    secondary_intents: List[QueryIntent] = Field(default_factory=list)
    requires_web_search: bool = False
    requires_kb_retrieval: bool = True
    freshness_verification: bool = False
    requires_identifier_verification: bool = False
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = Field(min_length=1, max_length=240)
