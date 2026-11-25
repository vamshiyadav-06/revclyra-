"""Files a document into one BRIM folder from the text of its chunks.

Deterministic and offline. It reuses the corpus module rules (``backend.app.corpus.module_tagger``) read-only, so
the folders follow the same vocabulary as the rest of the corpus tooling, with three differences that keep the filing
honest (spec §5.2, §10.1):

* only *strong, BRIM-specific* evidence counts: a pattern of weight >= 2.0 whose matched text is neither a bare
  abbreviation ("CI", "RAR", "FI-CA", ...) nor a generic business term that also appears in non-BRIM SAP and
  plain English ("allowance", "billing document", "dunning", "open items", "master agreement", "IFRS 15", ...).
  Generic terms still add to a module's score, so they help rank modules a chunk already supports. Specific
  alphanumeric codes such as FPL9 or DFKKOP do count;
* the known-document filename prior is supporting evidence only: it never changes how a chunk is read and only
  breaks an exact tie between the two leading modules (checkpoint 1 review M1);
* a small BRIM-wide signal ("SAP BRIM", "order-to-cash", ...) files overview documents under Cross-Module
  Integration instead of Unclassified.

Nothing here is read by retrieval or answer generation.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from backend.app.corpus.module_tagger import DOCUMENT_MODULE_PRIORS, MODULE_RULES

# 2: generic terms not strong; prior = exact tie-break. 3: a module needs a clear lead.
# 4: and most of the module evidence; integration threshold 20%; offer-to-cash is BRIM-wide.
CLASSIFIER_VERSION = "4"

CATEGORY_IDS = ("som", "cc", "ci", "fica", "cm", "rar", "cross_module", "unclassified")
CATEGORY_NAMES: Dict[str, str] = {
    "som": "SOM: Subscription Order Management",
    "cc": "CC: Convergent Charging",
    "ci": "CI: Convergent Invoicing",
    "fica": "FI-CA: Contract Accounts Receivable & Payable",
    "cm": "CM: Convergent Mediation",
    "rar": "RAR: Revenue Accounting & Reporting",
    "cross_module": "Cross-Module Integration",
    "unclassified": "Unclassified Documents",
}
MODULE_TO_CATEGORY: Dict[str, str] = {"SOM": "som", "CC": "cc", "CI": "ci", "FI-CA": "fica", "CM": "cm", "RAR": "rar"}
CATEGORY_TO_MODULE: Dict[str, str] = {v: k for k, v in MODULE_TO_CATEGORY.items()}
MODULES = tuple(MODULE_TO_CATEGORY)

# Thresholds (spec §5.2). Any change bumps CLASSIFIER_VERSION.
STRONG_WEIGHT = 2.0
MODULE_SCORE_MIN = 2.0
INTEGRATION_RATIO = 0.6
WEAK_EVIDENCE_BELOW = 0.15
DOMINANT_SHARE = 0.45
DOMINANT_MARGIN = 1.5
INTEGRATION_SHARE = 0.20  # v4: was 0.25 (checkpoint 3 review M2)
MULTI_MODULE_SHARE = 0.20
GENERAL_SHARE = 0.25
SECONDARY_SHARE = 0.10
MODULE_MAJORITY = 0.5  # v4: below DOMINANT_SHARE the top module must hold half the module evidence (review M1)

# Matched texts of strong MODULE_RULES patterns that are generic outside BRIM (S/4HANA Finance, SD, ABAP, Cloud
# Integration, accounting standards, legal notices). Full-match against the lower-cased, space-collapsed text.
GENERIC_STRONG_TERMS = re.compile(
    r"allowances?"
    r"|(?:range|mapping|translation)\s+tables?"
    r"|open\s+items?"
    r"|dunning(?:\s+(?:procedure|level|notice)s?)?"
    r"|billing\s+(?:documents?|process(?:es)?|orders?|cycles?)"
    r"|invoicing\s+(?:documents?|process(?:es)?)"
    r"|master\s+agreements?"
    r"|contract\s+(?:liabilit(?:y|ies)|assets?)"
    r"|revenue\s+recognition"
    r"|ifrs\s*15|asc\s*606"
    r"|performance\s+obligations?"
    r"|standalone\s+selling\s+prices?"
    r"|event\s+(?:collection|deduplication|enrichment)"
)
_SPACES = re.compile(r"\s+")

GENERIC_BRIM_PATTERNS = tuple(
    re.compile(p, re.I)
    for p in (
        r"billing\s+and\s+revenue\s+innovation\s+management",
        r"\bsap\s+brim\b",
        r"end[-\s]to[-\s]end\s+brim",
        r"order[-\s]to[-\s]cash",
        r"offer[-\s]to[-\s]cash",  # SAP's name for the end-to-end BRIM process (checkpoint 3 review M2)
    )
)

_UPLOAD_CLASH_SUFFIX = re.compile(r"_[0-9a-f]{6}$")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_ABBREVIATION_STRIP = re.compile(r"[\s\-]")


def normalise_filename(name: str) -> str:
    """Compares names across upload rewrites: lower-case, no extension, no clash suffix, punctuation collapsed."""
    stem = os.path.splitext(os.path.basename(name or ""))[0].lower()
    stem = _UPLOAD_CLASH_SUFFIX.sub("", stem)
    return _NON_ALNUM.sub(" ", stem).strip()


_PRIORS_BY_NAME: Dict[str, str] = {normalise_filename(k): v for k, v in DOCUMENT_MODULE_PRIORS.items()}


def prior_module_for(filename: str) -> Optional[str]:
    return _PRIORS_BY_NAME.get(normalise_filename(filename))


def _is_abbreviation(matched: str) -> bool:
    bare = _ABBREVIATION_STRIP.sub("", matched)
    return bare.isalpha() and len(bare) <= 4


def _is_generic(matched: str) -> bool:
    return GENERIC_STRONG_TERMS.fullmatch(_SPACES.sub(" ", matched.strip().lower())) is not None


def _is_specific(matched: str) -> bool:
    return not _is_abbreviation(matched) and not _is_generic(matched)


@dataclass(frozen=True)
class ChunkEvidence:
    """What one chunk says: the modules it counts for, their scores and the chunk's outcome."""

    outcome: str  # single | integration | general | none
    modules: tuple  # counted modules (one for single, two or more for integration)
    scores: Dict[str, float] = field(default_factory=dict)


def chunk_evidence(text: str) -> ChunkEvidence:
    """Reads one chunk from its content alone (the filename never takes part, spec §10.1)."""
    scores: Dict[str, float] = {}
    strong: set = set()
    for module, rules in MODULE_RULES.items():
        total = 0.0
        for pattern, weight in rules:
            matched = [m.group(0) for m in pattern.finditer(text)]
            if not matched:
                continue
            total += weight * (1.0 + 0.3 * min(len(matched) - 1, 4))
            if weight >= STRONG_WEIGHT and any(_is_specific(m) for m in matched):
                strong.add(module)
        scores[module] = total

    counted = [m for m in MODULES if m in strong and scores[m] >= MODULE_SCORE_MIN]
    if counted:
        top = max(scores[m] for m in counted)
        close = tuple(m for m in counted if scores[m] >= INTEGRATION_RATIO * top)
        if len(close) >= 2:
            return ChunkEvidence("integration", close, scores)
        best = max(counted, key=lambda m: scores[m])
        return ChunkEvidence("single", (best,), scores)
    if any(p.search(text) for p in GENERIC_BRIM_PATTERNS):
        return ChunkEvidence("general", (), scores)
    return ChunkEvidence("none", (), scores)


@dataclass(frozen=True)
class BrimClassification:
    category: str
    reason: str  # not_chunked | weak_evidence | classified
    confidence: float
    module_shares: Dict[str, float]
    secondary_modules: List[str]


def _empty_shares() -> Dict[str, float]:
    return {**{m: 0.0 for m in MODULES}, "integration": 0.0, "general": 0.0}


def classify_chunks(chunk_texts: Sequence[str], filename: str) -> BrimClassification:
    total = len(chunk_texts)
    if total == 0:
        return BrimClassification("unclassified", "not_chunked", 0.0, _empty_shares(), [])

    prior = prior_module_for(filename)
    single = {m: 0 for m in MODULES}
    integration = general = 0
    for text in chunk_texts:
        ev = chunk_evidence(text or "")
        if ev.outcome == "single":
            single[ev.modules[0]] += 1
        elif ev.outcome == "integration":
            integration += 1
        elif ev.outcome == "general":
            general += 1

    shares = {m: round(single[m] / total, 4) for m in MODULES}
    shares["integration"] = round(integration / total, 4)
    shares["general"] = round(general / total, 4)
    evidence = (sum(single.values()) + integration + general) / total

    ranked = sorted(MODULES, key=lambda m: shares[m], reverse=True)
    top, second = ranked[0], ranked[1]

    def secondary(exclude: Optional[str]) -> List[str]:
        return [m for m in ranked if m != exclude and shares[m] >= SECONDARY_SHARE]

    if evidence < WEAK_EVIDENCE_BELOW:
        return BrimClassification("unclassified", "weak_evidence", 0.0, shares, secondary(None))

    def cross_module() -> BrimClassification:
        confidence = min(1.0, shares["integration"] + shares[top] + shares[second])
        return BrimClassification("cross_module", "classified", round(confidence, 4), shares, secondary(None))

    if shares[top] >= DOMINANT_SHARE and shares[top] >= DOMINANT_MARGIN * shares[second]:
        return BrimClassification(MODULE_TO_CATEGORY[top], "classified", shares[top], shares, secondary(top))

    # Supporting prior: breaks an exact tie between the two leading modules, both already supported by content.
    if prior and shares[top] > 0 and shares[top] == shares[second] and shares[prior] == shares[top]:
        return BrimClassification(MODULE_TO_CATEGORY[prior], "classified", shares[prior], shares, secondary(prior))

    multi = sum(1 for m in MODULES if shares[m] >= MULTI_MODULE_SHARE) >= 2
    if (shares["integration"] >= INTEGRATION_SHARE or multi
            or (shares["general"] >= GENERAL_SHARE and shares[top] < DOMINANT_SHARE)):
        return cross_module()

    # No single-module evidence, or no clear lead between the top two modules (review H1, L1; Task 7 real data:
    # mixed Q&A documents were filed by a marginal lead such as FI-CA 12% vs CC 12%).
    if shares[top] == 0 or shares[top] < DOMINANT_MARGIN * shares[second]:
        return cross_module()

    # ...and the top module must hold most of the module evidence (checkpoint 3 review M1: a Q&A document with
    # FI-CA 13%, SOM 6%, CC 6%, CI 1% is mixed, not FI-CA).
    module_total = sum(shares[m] for m in MODULES)
    if shares[top] < MODULE_MAJORITY * module_total:
        return cross_module()

    return BrimClassification(MODULE_TO_CATEGORY[top], "classified", shares[top], shares, secondary(top))
