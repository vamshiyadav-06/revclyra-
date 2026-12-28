from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field
from pydantic import field_validator

from backend.app.schemas.message import (
    DocumentAttachment,
    MAX_ATTACHMENTS,
    MAX_ATTACHMENT_TOTAL_CHARS,
)


class DiscoveryRequirementFact(BaseModel):
    model_config = {"extra": "forbid"}

    key: str = Field(min_length=2, max_length=80, pattern=r"^[a-z][a-z0-9_]*$")
    value: Any
    source: Literal["initial_request", "conversation_history", "attachment", "questionnaire"]
    evidence: str = Field(min_length=2, max_length=500)
    confidence: float = Field(ge=0.0, le=1.0)


class DiscoveryAmbiguity(BaseModel):
    model_config = {"extra": "forbid"}

    requirement_key: str = Field(min_length=2, max_length=80)
    explanation: str = Field(min_length=5, max_length=500)
    source: Literal["initial_request", "conversation_history", "attachment", "questionnaire"]
    evidence: str = Field(min_length=2, max_length=500)


class DiscoveryConflict(BaseModel):
    model_config = {"extra": "forbid"}

    requirement_key: str = Field(min_length=2, max_length=80)
    description: str = Field(min_length=5, max_length=500)
    values: List[str] = Field(min_length=2, max_length=5)
    source: Literal["initial_request", "conversation_history", "attachment", "questionnaire"]
    evidence: str = Field(min_length=2, max_length=500)


class DiscoveryLLMQuestion(BaseModel):
    model_config = {"extra": "forbid"}

    id: str = Field(min_length=3, max_length=80, pattern=r"^[a-zA-Z0-9_.-]+$")
    requirement_key: str = Field(min_length=2, max_length=80)
    category: str = Field(min_length=2, max_length=80)
    title: str = Field(min_length=5, max_length=180)
    text: str = Field(min_length=8, max_length=600)
    description: Optional[str] = Field(default=None, max_length=500)
    input_type: Literal["single_select", "multi_select", "short_text", "long_text", "number", "boolean", "date", "date_range"]
    options: List[str] = Field(default_factory=list, max_length=12)
    recommended_option: Optional[str] = Field(default=None, max_length=200)
    recommendation_explanation: Optional[str] = Field(default=None, max_length=400)
    required: bool = True
    allow_custom: bool = True
    resolves_conflict: bool = False


class DiscoveryLLMAnalysis(BaseModel):
    model_config = {"extra": "forbid"}

    requirements: List[DiscoveryRequirementFact] = Field(default_factory=list, max_length=40)
    assumptions: List[str] = Field(default_factory=list, max_length=20)
    ambiguities: List[DiscoveryAmbiguity] = Field(default_factory=list, max_length=20)
    conflicts: List[DiscoveryConflict] = Field(default_factory=list, max_length=20)
    questions: List[DiscoveryLLMQuestion] = Field(default_factory=list, max_length=5)


class RfpSectionPlanItem(BaseModel):
    model_config = {"extra": "forbid"}

    id: str = Field(min_length=2, max_length=60, pattern=r"^[a-z][a-z0-9_]*$")
    title: str = Field(min_length=3, max_length=120)
    purpose: str = Field(min_length=10, max_length=500)
    requirement_ids: List[str] = Field(default_factory=list, max_length=100)
    technical: bool = False
    retrieval_query: Optional[str] = Field(default=None, max_length=1200)
    generation_instructions: str = Field(min_length=10, max_length=1200)


class RfpSectionPlan(BaseModel):
    model_config = {"extra": "forbid"}

    sections: List[RfpSectionPlanItem] = Field(min_length=4)


class RfpQualityIssue(BaseModel):
    model_config = {"extra": "forbid"}

    kind: Literal["unsupported_claim", "contradiction", "duplicate_requirement", "citation_issue", "consistency", "readability"]
    section_id: Optional[str] = Field(default=None, max_length=60)
    description: str = Field(min_length=8, max_length=500)
    requirement_ids: List[str] = Field(default_factory=list, max_length=20)
    fixable: bool = True


class RfpQualityReview(BaseModel):
    model_config = {"extra": "forbid"}

    issues: List[RfpQualityIssue] = Field(default_factory=list, max_length=40)
    consistency_summary: str = Field(min_length=5, max_length=500)
    readability_summary: str = Field(min_length=5, max_length=500)


class DiscoveryGenerateRequest(BaseModel):
    version: int = Field(ge=1)


class DiscoveryRegenerateSectionRequest(BaseModel):
    version: int = Field(ge=1)


class RfpIntentCheck(BaseModel):
    text: str = Field(min_length=1, max_length=12000)


class RfpIntentResult(BaseModel):
    start_rfp: bool


class DiscoveryStart(BaseModel):
    chat_id: str = Field(min_length=1, max_length=36)
    initial_request: str = Field(min_length=8, max_length=12000)
    attachments: Optional[List[DocumentAttachment]] = Field(default=None, max_length=MAX_ATTACHMENTS)

    @field_validator("attachments")
    @classmethod
    def enforce_attachment_limits(cls, value):
        if value and sum(len(item.text) for item in value) > MAX_ATTACHMENT_TOTAL_CHARS:
            raise ValueError("The attached files are too large together. Attach fewer or smaller files.")
        return value


class DiscoveryAnswerBatch(BaseModel):
    version: int = Field(ge=1)
    answers: Dict[str, Any] = Field(max_length=40)


class DiscoverySessionView(BaseModel):
    id: str
    message_id: Optional[str] = None
    answer_message_id: Optional[str] = None
    answer_message_content: Optional[str] = None
    chat_id: str
    document_type: str
    initial_request: str
    status: str
    requirements: Dict[str, Any]
    assumptions: List[str] = Field(default_factory=list)
    ambiguities: List[Dict[str, Any]] = Field(default_factory=list)
    conflicts: List[Dict[str, Any]] = Field(default_factory=list)
    questions: List[Dict[str, Any]]
    active_question_batch_id: Optional[str] = None
    completed_question_batch_ids: List[str] = Field(default_factory=list)
    answers: Dict[str, Any]
    unresolved_critical: List[str]
    version: int
    approved_at: Optional[str] = None
    generation_status: Optional[str] = None
    generation_progress: Optional[Dict[str, Any]] = None
    generation_sections: List[Dict[str, Any]] = Field(default_factory=list)
    traceability_matrix: List[Dict[str, Any]] = Field(default_factory=list)
    quality_report: Optional[Dict[str, Any]] = None
    generated_message_id: Optional[str] = None
