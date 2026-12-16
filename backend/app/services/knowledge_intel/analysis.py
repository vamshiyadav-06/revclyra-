"""Deterministic analysis of a detected update. No LLM is involved: relevance comes from the BRIM classifier,
identifiers from the identifier extractor, releases from the release detector, and conflicts from the verified
entity registry. External content is treated as data only; nothing in it is followed as an instruction."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from backend.app.knowledge.brim_classifier import CATEGORY_NAMES, CATEGORY_TO_MODULE, classify_chunks
from backend.app.services.sap_entity_service import sap_entity_service
from backend.app.services.sap_identifier_validator import extract_identifiers
from backend.app.services.sap_release import detect_sap_release, extract_releases

NEW = "NEW"
UPDATED = "UPDATED"
CORRECTION = "CORRECTION"
DEPRECATION = "DEPRECATION"
SUPERSEDED_CONTENT = "SUPERSEDED"
CONFLICTING = "CONFLICTING"
DUPLICATE = "DUPLICATE"
IRRELEVANT = "IRRELEVANT"
# These findings are recorded but never offered for approval.
NOT_PROPOSED = (DUPLICATE, IRRELEVANT)

_DEPRECATION = re.compile(r"\b(deprecated|deprecation|no longer (?:supported|available)|discontinued|obsolete|"
                          r"end of (?:maintenance|support))\b", re.IGNORECASE)
_CORRECTION = re.compile(r"\b(correction|corrected|erratum|errata|fix(?:ed)? (?:an? )?(?:error|issue)|"
                         r"technical correction)\b", re.IGNORECASE)
_SUPERSEDES = re.compile(r"\b(supersedes|superseded by|replaces (?:note|document)|replaced by)\b", re.IGNORECASE)
_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")
_WS = re.compile(r"\s+")

# Module names as they appear in prose, for the module-placement conflict check.
_MODULE_WORDS = {
    "CI": r"CI|Convergent Invoicing",
    "CC": r"CC|Convergent Charging",
    "SOM": r"SOM|Subscription Order Management",
    "FI-CA": r"FI-CA|FICA|Contract Accounts Receivable and Payable",
    "CM": r"CM|Convergent Mediation",
    "RAR": r"RAR|Revenue Accounting(?: and Reporting)?",
    "SD": r"SD|Sales and Distribution",
}


def normalised_text(text: str) -> str:
    return _WS.sub(" ", text or "").strip()


def fingerprint_of(text: str) -> str:
    """The revision identity: formatting-only changes (whitespace, markup) do not create a new revision."""
    return hashlib.sha256(normalised_text(text).encode("utf-8")).hexdigest()


def paragraphs(text: str, limit: int = 400) -> List[str]:
    parts = [normalised_text(p) for p in re.split(r"\n\s*\n", text or "")]
    parts = [p for p in parts if len(p) >= 40]
    return parts[:limit] or ([normalised_text(text)] if normalised_text(text) else [])


@dataclass
class Analysis:
    relevance: float
    category: str
    modules: List[str]
    product: Optional[str]
    release: Optional[str]
    releases_mentioned: List[str]
    identifiers: List[Dict[str, Any]]
    unverified_identifiers: List[str]
    conflicts: List[Dict[str, str]]
    signals: List[str] = field(default_factory=list)

    @property
    def requires_expert(self) -> bool:
        return bool(self.conflicts or self.unverified_identifiers)

    def to_json(self) -> Dict[str, Any]:
        return {
            "relevance": round(self.relevance, 3), "category": self.category, "modules": self.modules,
            "product": self.product, "release": self.release, "releases_mentioned": self.releases_mentioned,
            "identifiers": self.identifiers, "unverified_identifiers": self.unverified_identifiers,
            "conflicts": self.conflicts, "signals": self.signals,
        }


# Convergent Invoicing is a component of FI-CA: calling a CI object an FI-CA object (or the reverse) is not a conflict.
_MODULE_FAMILIES = {"CI": {"CI", "FI-CA"}, "FI-CA": {"CI", "FI-CA"}}


def _registry_modules(entry: Dict[str, Any]) -> List[str]:
    text = " ".join([str(entry.get("component") or "")] + [str(a) for a in entry.get("module_aliases") or []])
    found = {module for module, words in _MODULE_WORDS.items() if re.search(rf"\b(?:{words})\b", text)}
    for module in list(found):
        found |= _MODULE_FAMILIES.get(module, set())
    return sorted(found)


def module_conflicts(text: str) -> List[Dict[str, str]]:
    """Sentences that place a registry-verified table or transaction in a module the registry says it is not part
    of (e.g. "VBRK is a Convergent Invoicing table"), or call a verified table a transaction (and vice versa)."""
    conflicts: List[Dict[str, str]] = []
    seen = set()
    for sentence in _SENTENCES.split(text or ""):
        if len(sentence) > 600:
            sentence = sentence[:600]
        for ident in extract_identifiers(sentence):
            entry = sap_entity_service.lookup_entity(ident.value)
            if not entry or entry.get("type") not in ("table", "tcode"):
                continue
            name = re.escape(ident.value)
            kind_words = r"tables?|transactions?|t-?codes?"
            claimed = re.search(rf"\b{name}\b\s+(?:is|are|was)\s+(?:an?|the)\s+(?:(?P<mod>[A-Za-z\- ]{{2,45}}?)\s+)?"
                                rf"(?P<kind>{kind_words})\b", sentence, re.IGNORECASE) or re.search(
                rf"\b(?P<mod>[A-Za-z\-]{{2,40}}(?: [A-Za-z\-]{{2,20}})?)\s+(?P<kind>{kind_words})\s+{name}\b",
                sentence, re.IGNORECASE)
            if not claimed:
                continue
            kind = claimed.group("kind").lower()
            said_table = kind.startswith("table")
            if said_table != (entry["type"] == "table"):
                key = (ident.value, "type")
                if key not in seen:
                    seen.add(key)
                    conflicts.append({"identifier": ident.value, "kind": "type",
                                      "registry": entry["type"], "claim": sentence.strip()[:300]})
                continue
            claimed_modules = [m for m, words in _MODULE_WORDS.items()
                               if re.search(rf"\b(?:{words})\b", claimed.group("mod") or "", re.IGNORECASE)]
            allowed = _registry_modules(entry)
            if claimed_modules and allowed and not set(claimed_modules) & set(allowed):
                key = (ident.value, "module")
                if key not in seen:
                    seen.add(key)
                    conflicts.append({"identifier": ident.value, "kind": "module",
                                      "registry": ", ".join(allowed), "claim": sentence.strip()[:300]})
    return conflicts


def analyse(text: str, filename: str, title: str, *, source_product: Optional[str] = None,
            source_release: Optional[str] = None) -> Analysis:
    paras = paragraphs(text)
    classification = classify_chunks(paras, filename) if paras else None
    category = classification.category if classification else "unclassified"
    shares = classification.module_shares if classification else {}
    module_share = sum(v for k, v in shares.items() if k not in ("general",))
    relevance = 0.0 if category == "unclassified" else max(float(classification.confidence), min(1.0, module_share))
    modules = [m for m, share in sorted(shares.items(), key=lambda kv: -kv[1])
               if m in CATEGORY_TO_MODULE.values() and share >= 0.10]
    if category in CATEGORY_TO_MODULE and CATEGORY_TO_MODULE[category] not in modules:
        modules.insert(0, CATEGORY_TO_MODULE[category])

    identifiers = []
    unverified = []
    for ident in extract_identifiers(text[:400_000])[:300]:
        entry = sap_entity_service.lookup_entity(ident.value)
        identifiers.append({"identifier": ident.value, "type": ident.id_type, "verified": bool(entry)})
        if not entry and ident.id_type in ("transaction", "table"):
            unverified.append(ident.value)

    signals = []
    if _DEPRECATION.search(text or ""):
        signals.append("deprecation")
    if _CORRECTION.search(text or ""):
        signals.append("correction")
    if _SUPERSEDES.search(text or ""):
        signals.append("supersedes")

    return Analysis(
        relevance=relevance,
        category=category,
        modules=modules,
        # The product is what the source is registered for; never guessed from the text.
        product=source_product,
        # A release stated by the source wins; otherwise only the conservative detector (None when unsure).
        release=source_release or detect_sap_release(filename, title, text[:200_000]),
        releases_mentioned=sorted(extract_releases(text[:200_000]))[:20],
        identifiers=identifiers,
        unverified_identifiers=sorted(set(unverified))[:100],
        conflicts=module_conflicts(text[:400_000]),
        signals=signals,
    )


def classify(analysis: Analysis, *, duplicate_of_existing: bool, has_previous_revision: bool,
             relevance_min: float) -> str:
    if duplicate_of_existing:
        return DUPLICATE
    if analysis.relevance < relevance_min:
        return IRRELEVANT
    if analysis.conflicts:
        return CONFLICTING
    if "deprecation" in analysis.signals:
        return DEPRECATION
    if "correction" in analysis.signals:
        return CORRECTION
    if "supersedes" in analysis.signals:
        return SUPERSEDED_CONTENT
    return UPDATED if has_previous_revision else NEW


def summarise(analysis: Analysis, classification: str, *, title: str, previous_title: Optional[str] = None,
              changed_identifiers: Sequence[str] = ()) -> str:
    """Administrator-facing summary assembled from the deterministic findings (no generated prose)."""
    module_names = [CATEGORY_NAMES.get(m.lower().replace("-", ""), m) for m in analysis.modules] or ["none detected"]
    lines = [
        f"What: {classification.replace('_', ' ').title()} - \"{title[:160]}\".",
        f"Modules: {', '.join(analysis.modules) or 'none detected'}.",
        f"Release: {analysis.release or 'not stated by the source'}.",
    ]
    if previous_title is not None:
        lines.append("Changed: a new revision of an item already known from this source.")
    if changed_identifiers:
        lines.append(f"New SAP identifiers compared with the previous revision: {', '.join(changed_identifiers[:15])}.")
    if analysis.conflicts:
        lines.append(f"Conflicts with verified knowledge: {len(analysis.conflicts)} "
                     f"({', '.join(sorted({c['identifier'] for c in analysis.conflicts})[:8])}).")
    if analysis.unverified_identifiers:
        lines.append(f"Identifiers not in the verified registry (SAP expert review required): "
                     f"{', '.join(analysis.unverified_identifiers[:10])}.")
    if "deprecation" in analysis.signals:
        lines.append("Mentions deprecated or discontinued functionality.")
    lines.append(f"Why it matters: relevance to SAP BRIM {analysis.relevance:.0%} "
                 f"({', '.join(module_names[:3])}).")
    return "\n".join(lines)
