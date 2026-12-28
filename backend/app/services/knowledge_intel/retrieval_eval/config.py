"""Evaluation settings, read from the server settings each time an evaluation runs. The values used are stored in
the report, so a later change of a setting never changes how an earlier result is explained."""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Tuple

from backend.app.config import settings

logger = logging.getLogger("knowledge_intel")


def parse_pairs(raw: str) -> Dict[str, float]:
    """"ndcg:2, grounding:0.5" -> {"ndcg": 2.0, "grounding": 0.5}. Malformed parts are ignored."""
    pairs: Dict[str, float] = {}
    for part in (raw or "").split(","):
        name, sep, value = part.partition(":")
        if not sep or not name.strip():
            continue
        try:
            pairs[name.strip()] = float(value)
        except ValueError:
            continue
    return pairs


@dataclass(frozen=True)
class EvalConfig:
    max_questions: int = 12
    top_k: int = 10
    citation_k: int = 3
    candidate_pool: int = 50
    lexical_candidates: int = 20
    relevant_grade: float = 0.5
    metrics: Tuple[str, ...] = ()
    weights: Dict[str, float] = field(default_factory=dict)
    max_metric_drop: float = 0.02
    metric_drop_overrides: Dict[str, float] = field(default_factory=dict)
    min_composite_gain: float = 0.0
    max_degraded_share: float = 0.25
    question_drop_tolerance: float = 0.05
    min_new_content_hit_rate: float = 0.5
    control_questions: int = 0
    stored_results: int = 5

    def max_drop(self, metric: str) -> float:
        return self.metric_drop_overrides.get(metric, self.max_metric_drop)

    def weight(self, metric: str) -> float:
        return max(0.0, self.weights.get(metric, 1.0))

    def to_json(self) -> Dict[str, Any]:
        data = asdict(self)
        data["metrics"] = list(self.metrics)
        return data


def load() -> EvalConfig:
    from backend.app.services.knowledge_intel.retrieval_eval.metrics import METRICS
    requested = [name.strip() for name in (settings.KI_EVAL_METRICS or "").split(",") if name.strip()]
    unknown = [name for name in requested if name not in METRICS]
    if unknown:
        logger.warning("[KI] Unknown evaluation metrics ignored: %s", ", ".join(unknown))
    metrics = tuple(name for name in requested if name in METRICS) or tuple(METRICS)
    return EvalConfig(
        max_questions=max(1, settings.KI_EVAL_MAX_QUESTIONS),
        top_k=max(1, settings.KI_EVAL_TOP_K),
        citation_k=max(1, min(settings.KI_EVAL_CITATION_K, settings.KI_EVAL_TOP_K)),
        candidate_pool=max(settings.KI_EVAL_TOP_K, settings.KI_EVAL_CANDIDATE_POOL),
        lexical_candidates=max(0, settings.KI_EVAL_LEXICAL_CANDIDATES),
        relevant_grade=min(1.0, max(0.0, settings.KI_EVAL_RELEVANT_GRADE)),
        metrics=metrics,
        weights=parse_pairs(settings.KI_EVAL_METRIC_WEIGHTS),
        max_metric_drop=max(0.0, settings.KI_EVAL_MAX_METRIC_DROP),
        metric_drop_overrides={k: max(0.0, v) for k, v in parse_pairs(settings.KI_EVAL_METRIC_MAX_DROPS).items()},
        min_composite_gain=settings.KI_EVAL_MIN_COMPOSITE_GAIN,
        max_degraded_share=min(1.0, max(0.0, settings.KI_EVAL_MAX_DEGRADED_SHARE)),
        question_drop_tolerance=max(0.0, settings.KI_EVAL_QUESTION_DROP_TOLERANCE),
        min_new_content_hit_rate=min(1.0, max(0.0, settings.KI_EVAL_MIN_NEW_CONTENT_HIT_RATE)),
        control_questions=max(0, settings.KI_EVAL_CONTROL_QUESTIONS),
        stored_results=max(1, settings.KI_EVAL_STORED_RESULTS),
    )
