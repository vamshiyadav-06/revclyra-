"""Question Complexity Classifier, Dynamic Token Budget Manager, Adaptive Token Allocation and Token Budget
Validation Engine.

Classification is rule based (no LLM call): question length, number of asks, technical anchors, BRIM vocabulary,
design / comparison / troubleshooting wording and the answer plan the router already made.

Allocation:
  * Fixed instructions (system prompt + the prompt's task/guidance scaffolding) are never cut. They are charged to
    the profile's "system" + "overhead" allocation; what they need beyond it is "mandatory overflow". By default
    (strict_total = False) the overflow is reported and added to the request's effective total, so fixed text the
    application always sends does not starve the evidence. With strict_total = True the overflow is taken from the
    optional sections (summary first, then history, then RAG) so the configured total is never exceeded.
  * The current question is never cut; if it is longer than its allocation the excess is also mandatory.
  * Optional sections (rag, history, memory, summary) get min(need, allocation). Room they leave unused is lent to
    sections that need more, in priority order rag > history > memory > summary, never beyond what they need (no
    padding) and never beyond the total. "need" is what the section holds after relevance selection, not everything
    retrieved, so unused room is not spent on padding.
  * The total is further capped by the model's context window minus the output reserve.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from backend.app.services.token_optimizer.config import DEFAULT_WINDOW
from backend.app.services.token_optimizer.text_ops import BRIM_TERMS, anchors, terms

OPTIONAL_PRIORITY = ("rag", "history", "memory", "summary")
CUT_ORDER = ("summary", "memory", "history", "rag")  # what strict mode reduces first
HISTORY_FLOOR = 200  # tokens of the latest exchange kept until the evidence has been reduced

COMPLEX_WORDS = re.compile(
    r"\b(design|architect\w*|end[- ]to[- ]end|compare|comparison|versus|vs\.?|trade-?offs?|migrat\w*|integrat\w*|"
    r"troubleshoot\w*|root cause|why does|step[- ]by[- ]step|implement\w*|scenario|landscape|blueprint|"
    r"configure .* and|across|multiple|optimi[sz]\w*|performance|incident|explain in detail|detailed)\b",
    re.IGNORECASE,
)
PROCEDURE_WORDS = re.compile(
    r"\b(how (do|does|did|can|should|would)|how to|explain|configure|configuration|set ?up|steps?|differ\w*|"
    r"customi[sz]e|maintain|map(ping)?|determine|process flow)\b", re.IGNORECASE)
SIMPLE_WORDS = re.compile(r"^\s*(what is|what's|define|who is|what does .* stand for|meaning of|hi|hello|thanks)\b",
                          re.IGNORECASE)


def classify(query: str, answer_plan: Any = None, history_turns: int = 0) -> str:
    """SIMPLE / MEDIUM / COMPLEX."""
    text = (query or "").strip()
    plan_type = str(getattr(answer_plan, "answer_type", "") or "")
    if plan_type in ("solution_design", "production_incident"):
        return "COMPLEX"
    words = len(text.split())
    asks = text.count("?") + len(re.findall(r"\b(and also|additionally|as well as)\b", text, re.IGNORECASE))
    tech = len(anchors(text)) + len(terms(text) & BRIM_TERMS)
    score = 0
    score += 2 if words > 60 else 1 if words > 20 else 0
    score += 1 if asks > 1 else 0
    score += 2 if tech >= 5 else 1 if tech >= 2 else 0
    score += 2 if COMPLEX_WORDS.search(text) else 1 if PROCEDURE_WORDS.search(text) else 0
    score += 1 if "```" in text or "\n" in text.strip() else 0
    if SIMPLE_WORDS.search(text) and words <= 12 and not COMPLEX_WORDS.search(text):
        score -= 2
    if plan_type in ("comparison", "procedure", "configuration", "troubleshooting"):
        score += 1
    if history_turns >= 6 and re.search(r"\b(discussed|above|earlier|previous|that|those|such|it|this)\b", text, re.IGNORECASE):
        score += 1  # a follow-up in a long conversation needs room for continuity
    if PROCEDURE_WORDS.search(text) and not (SIMPLE_WORDS.search(text) and words <= 12):
        score = max(score, 2)  # explaining how something works or is done is never a one-line answer
    if score >= 4:
        return "COMPLEX"
    if score >= 2:
        return "MEDIUM"
    return "SIMPLE"


@dataclass
class Allocation:
    profile: str
    total: int  # configured total of the profile
    effective_total: int  # total actually allowed for this request (may include mandatory overflow)
    sections: Dict[str, int] = field(default_factory=dict)  # tokens allowed per optional section
    fixed: int = 0  # fixed instruction tokens (system + scaffolding)
    question: int = 0
    mandatory_overflow: int = 0
    lent: Dict[str, int] = field(default_factory=dict)  # tokens a section received from unused room
    window_capped: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {"profile": self.profile, "total": self.total, "effective_total": self.effective_total,
                "sections": dict(self.sections), "fixed": self.fixed, "question": self.question,
                "mandatory_overflow": self.mandatory_overflow, "lent": dict(self.lent),
                "window_capped": self.window_capped}


def context_window(cfg: Dict[str, Any], provider: Optional[str], model: Optional[str]) -> int:
    windows = cfg.get("context_windows") or {}
    if provider and model and f"{provider}:{model}" in windows:
        return int(windows[f"{provider}:{model}"])
    if provider and provider in windows:
        return int(windows[provider])
    return DEFAULT_WINDOW


def smallest_window(cfg: Dict[str, Any], candidates) -> int:
    """The smallest context window among the provider/models the request may be sent to (fallback included), so
    the one optimized request fits every provider it may fall back to."""
    sizes = [context_window(cfg, p, m) for p, m in candidates] or [DEFAULT_WINDOW]
    return min(sizes)


def allocate(profile_name: str, cfg: Dict[str, Any], *, fixed: int, question: int, needs: Dict[str, int],
             window: Optional[int] = None) -> Allocation:
    profile = cfg["profiles"][profile_name]
    total = int(profile["total"])
    alloc = Allocation(profile=profile_name, total=total, effective_total=total, fixed=fixed, question=question)
    fixed_room = int(profile.get("system", 0)) + int(profile.get("overhead", 0))
    overflow = max(0, fixed - fixed_room) + max(0, question - int(profile.get("question", 0)))
    alloc.mandatory_overflow = overflow

    base = {name: int(profile.get(name, 0)) for name in OPTIONAL_PRIORITY}
    unused_fixed = max(0, fixed_room - fixed) + max(0, int(profile.get("question", 0)) - question)
    give = {name: min(needs.get(name, 0), base[name]) for name in OPTIONAL_PRIORITY}
    pool = unused_fixed + sum(base[name] - give[name] for name in OPTIONAL_PRIORITY)
    for name in OPTIONAL_PRIORITY:  # lend unused room to sections that need more, by priority
        want = needs.get(name, 0) - give[name]
        if want > 0 and pool > 0:
            extra = min(want, pool)
            give[name] += extra
            alloc.lent[name] = extra
            pool -= extra

    effective = total if cfg.get("strict_total") else total + overflow
    output_reserve = int(cfg.get("output_reserve_tokens", 0))
    if window:
        room = max(0, int(window) - output_reserve)
        if room < effective:
            effective = room
            alloc.window_capped = True
    # Fit the optional sections into what the effective total leaves after the mandatory parts.
    available = max(0, effective - fixed - question)
    excess = sum(give.values()) - available
    # The latest exchange (a small history floor) is cut only after the evidence: follow-up questions need it.
    floor = min(give["history"], HISTORY_FLOOR)
    steps = (("summary", 0), ("memory", 0), ("history", floor), ("rag", 0), ("history", 0))
    for name, keep in steps:
        if excess <= 0:
            break
        cut = min(max(0, give[name] - keep), excess)
        give[name] -= cut
        excess -= cut
    alloc.sections = give
    alloc.effective_total = effective
    return alloc


def validate(alloc: Allocation, counts: Dict[str, int]) -> Dict[str, Any]:
    """Token Budget Validation: the final (estimated) counts against the allocation. Never raises."""
    problems = []
    for name, allowed in alloc.sections.items():
        if counts.get(name, 0) > allowed:
            problems.append(f"{name}_over_budget")
    total = sum(counts.values())
    if total > alloc.effective_total:
        problems.append("total_over_budget")
    if alloc.mandatory_overflow and alloc.fixed + alloc.question > alloc.effective_total:
        problems.append("mandatory_exceeds_total")
    return {"ok": not problems, "problems": problems, "total": total, "effective_total": alloc.effective_total}
