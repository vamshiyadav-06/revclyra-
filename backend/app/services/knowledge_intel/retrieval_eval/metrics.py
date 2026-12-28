"""Retrieval metrics. Each metric scores one ranked result list for one question in [0, 1] (higher is better), or
returns None when it is undefined for that question. New metrics are added with `register`; KI_EVAL_METRICS chooses
which ones an evaluation uses, KI_EVAL_METRIC_WEIGHTS how much each counts in the composite score.

Relevance is judged the same way for both runs: a passage's grade is the share of the question's expected terms it
contains. The ideal ranking for nDCG and the recall denominator come from the pool of every passage either run
returned (pooled judgement), so the baseline and the run with the new document are measured on the same scale."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

from backend.app.services.knowledge_intel.retrieval_eval.text import contains_term, content_tokens, sentences


@dataclass
class RankedPassage:
    chunk_id: str
    document_id: Optional[str]
    text: str
    is_new: bool
    score: float = 0.0
    dense: Optional[float] = None
    lexical: float = 0.0
    grade: float = 0.0
    title: str = ""


@dataclass
class MetricContext:
    top_k: int
    citation_k: int
    relevant_grade: float
    ideal_grades: List[float] = field(default_factory=list)  # pooled grades, highest first

    @property
    def relevant_in_pool(self) -> int:
        return sum(1 for g in self.ideal_grades if g >= self.relevant_grade)


MetricFn = Callable[["object", Sequence[RankedPassage], MetricContext], Optional[float]]


@dataclass(frozen=True)
class Metric:
    name: str
    label: str
    dimension: str  # ranking | relevance | recall | citation | grounding | answer_quality | custom
    fn: MetricFn
    description: str = ""


METRICS: Dict[str, Metric] = {}


def register(metric: Metric) -> Metric:
    METRICS[metric.name] = metric
    return metric


def grade(expected_terms: Sequence[str], text: str) -> float:
    terms = [t for t in expected_terms if t and t.strip()]
    if not terms:
        return 0.0
    return sum(1 for t in terms if contains_term(text, t)) / len(terms)


def _f1(reference: List[str], candidate: List[str]) -> float:
    if not reference or not candidate:
        return 0.0
    ref, cand = set(reference), set(candidate)
    common = len(ref & cand)
    if common == 0:
        return 0.0
    precision, recall = common / len(cand), common / len(ref)
    return 2 * precision * recall / (precision + recall)


def _ndcg(question, ranked, ctx):
    ideal = ctx.ideal_grades[:ctx.top_k]
    idcg = sum(g / math.log2(i + 2) for i, g in enumerate(ideal))
    if idcg <= 0:
        return None
    return sum(p.grade / math.log2(i + 2) for i, p in enumerate(ranked[:ctx.top_k])) / idcg


def _mrr(question, ranked, ctx):
    if ctx.relevant_in_pool == 0:
        return None
    return next((1.0 / (i + 1) for i, p in enumerate(ranked[:ctx.top_k]) if p.grade >= ctx.relevant_grade), 0.0)


def _precision(question, ranked, ctx):
    return sum(p.grade for p in ranked[:ctx.top_k]) / ctx.top_k


def _recall(question, ranked, ctx):
    wanted = min(ctx.relevant_in_pool, ctx.top_k)
    if wanted == 0:
        return None
    return min(1.0, sum(1 for p in ranked[:ctx.top_k] if p.grade >= ctx.relevant_grade) / wanted)


def _citation_quality(question, ranked, ctx):
    cited = ranked[:ctx.citation_k]
    return sum(1 for p in cited if p.grade >= ctx.relevant_grade) / ctx.citation_k if cited else 0.0


def _grounding(question, ranked, ctx):
    reference = set(content_tokens(question.reference))
    if not reference:
        return None
    context = set(t for p in ranked[:ctx.citation_k] for t in content_tokens(p.text))
    return len(reference & context) / len(reference)


def _answer_quality(question, ranked, ctx):
    reference = content_tokens(question.reference)
    if not reference:
        return None
    return max((_f1(reference, content_tokens(s)) for p in ranked[:ctx.citation_k] for s in sentences(p.text)),
               default=0.0)


register(Metric("ndcg", "Ranking (nDCG@k)", "ranking", _ndcg,
                "Graded relevance of the top k, discounted by position, against the best ranking of the pool."))
register(Metric("mrr", "First relevant rank (MRR)", "ranking", _mrr,
                "1 / position of the first relevant passage in the top k."))
register(Metric("precision", "Relevance (precision@k)", "relevance", _precision,
                "Average relevance grade of the top k passages."))
register(Metric("recall", "Recall@k", "recall", _recall,
                "Relevant passages in the top k, out of the relevant passages either run found (at most k)."))
register(Metric("citation_quality", "Citation quality", "citation", _citation_quality,
                "Share of the passages an answer would cite (top citation k) that are relevant."))
register(Metric("grounding", "Grounding", "grounding", _grounding,
                "Share of the reference statement's words supported by the cited passages."))
register(Metric("answer_quality", "Answer quality", "answer_quality", _answer_quality,
                "Best word-overlap F1 between the reference statement and one sentence of the cited passages."))


def score(question, ranked: Sequence[RankedPassage], ctx: MetricContext,
          names: Sequence[str]) -> Dict[str, Optional[float]]:
    values: Dict[str, Optional[float]] = {}
    for name in names:
        value = METRICS[name].fn(question, ranked, ctx)
        values[name] = None if value is None else round(max(0.0, min(1.0, float(value))), 4)
    return values


def composite(values: Dict[str, Optional[float]], weight: Callable[[str], float]) -> Optional[float]:
    parts = [(weight(name), value) for name, value in values.items() if value is not None and weight(name) > 0]
    total = sum(w for w, _ in parts)
    return round(sum(w * v for w, v in parts) / total, 4) if total else None


def describe(names: Sequence[str]) -> List[Dict[str, str]]:
    return [{"name": n, "label": METRICS[n].label, "dimension": METRICS[n].dimension,
             "description": METRICS[n].description} for n in names]
