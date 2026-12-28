"""What a chunked document is about: SAP topics, modules, business objects, transactions, tables, APIs, headings and
important concepts. Read from the document's own passages only (deterministic, no LLM); every value is something that
occurs in the text, so a question built from it can be answered from the document."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from backend.app.knowledge.brim_classifier import CATEGORY_NAMES, CATEGORY_TO_MODULE
from backend.app.services.knowledge_intel.retrieval_eval.text import STOPWORDS, contains_term, count_term
from backend.app.services.sap_identifier_validator import extract_identifiers

MAX_PER_FIELD = 10
_MAX_TEXT = 400_000

# Full module names only: bare abbreviations such as "CI" or "CC" occur in unrelated text.
MODULE_NAMES: Dict[str, str] = {
    "SOM": "Subscription Order Management",
    "CC": "Convergent Charging",
    "CI": "Convergent Invoicing",
    "FI-CA": "Contract Accounts Receivable and Payable",
    "CM": "Convergent Mediation",
    "RAR": "Revenue Accounting and Reporting",
}
_MODULE_PATTERNS: Dict[str, str] = {
    "SOM": r"Subscription Order Management",
    "CC": r"Convergent Charging",
    "CI": r"Convergent Invoicing",
    "FI-CA": r"FI-CA|Contract Accounts Receivable(?: and Payable)?",
    "CM": r"Convergent Mediation",
    "RAR": r"Revenue Accounting(?: and Reporting)?",
}

# SAP BRIM business objects as they are written in SAP documentation (singular; plurals match through the stem).
BUSINESS_OBJECTS = (
    "billable item", "consumption item", "chargeable item", "billing document", "invoicing document",
    "provider contract", "provider order", "contract account", "business partner", "master agreement",
    "sharing contract", "partner agreement", "charge plan", "rate plan", "pricing macro", "subscriber account",
    "prepaid account", "refill", "posting area", "main transaction", "subtransaction", "dunning procedure",
    "payment run", "clearing", "installment plan", "billing plan", "billing cycle", "invoicing run", "billing run",
    "rating", "charge", "tariff", "counter", "allowance", "subscription", "product offering", "contract item",
    "revenue accounting contract", "performance obligation", "posting document", "open item", "document type",
    "billable item class", "consumption item class", "invoicing type", "billing type", "billing unit",
)

_ID_FIELDS = {"transaction": "tcodes", "table": "tables", "bapi": "apis", "function_module": "apis", "api": "apis"}
# Page furniture and generic section names: they say nothing about what the document teaches.
_PAGE_SECTION = re.compile(r"^(?:page\s*\d+|overview|untitled|introduction|(?:table of )?contents|on this page|"
                           r"was this page helpful\??|related (?:information|links|topics)|see also|feedback|"
                           r"copyright.*|legal.*|disclaimer.*|navigation|search|share|print)$", re.IGNORECASE)
_MD_HEADING = re.compile(r"^\s{0,3}#{1,4}\s+(.{3,120}?)\s*#*\s*$", re.MULTILINE)
_PHRASE_WORD = re.compile(r"[A-Za-z][A-Za-z\-]{2,}")


@dataclass(frozen=True)
class ChunkView:
    id: str
    text: str
    section: Optional[str] = None


@dataclass
class DocumentProfile:
    topics: List[str] = field(default_factory=list)
    modules: List[str] = field(default_factory=list)
    business_objects: List[str] = field(default_factory=list)
    tcodes: List[str] = field(default_factory=list)
    tables: List[str] = field(default_factory=list)
    apis: List[str] = field(default_factory=list)
    headings: List[str] = field(default_factory=list)
    concepts: List[str] = field(default_factory=list)

    def to_json(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: Dict[str, Any]) -> "DocumentProfile":
        return cls(**{name: list(data.get(name) or []) for name in cls.__dataclass_fields__})

    def terms(self) -> List[str]:
        """Every extracted term that can anchor a question, most specific first."""
        return [*self.tcodes, *self.tables, *self.apis, *self.business_objects, *self.concepts]


def _ranked(counter: Counter, limit: int = MAX_PER_FIELD) -> List[str]:
    return [term for term, _ in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]]


def _modules(text: str, analysed: Sequence[str]) -> List[str]:
    found = [m for m in analysed if m in MODULE_NAMES]
    counts = Counter({m: len(re.findall(rf"\b(?:{p})\b", text, re.IGNORECASE)) for m, p in _MODULE_PATTERNS.items()})
    found += [m for m in _ranked(+counts) if m not in found]
    return found[:MAX_PER_FIELD]


def _headings(chunks: Sequence[ChunkView], title: str) -> List[str]:
    seen: Dict[str, str] = {}
    candidates = [c.section or "" for c in chunks] + [m for c in chunks for m in _MD_HEADING.findall(c.text or "")]
    for heading in candidates:
        heading = re.sub(r"\s+", " ", heading).strip(" #:-")
        key = heading.lower()
        if (len(heading) < 4 or _PAGE_SECTION.match(heading) or key == (title or "").strip().lower()
                or any(re.fullmatch(rf"(?:SAP )?(?:{p})", heading, re.IGNORECASE) for p in _MODULE_PATTERNS.values())
                or not any(w.lower() not in STOPWORDS for w in _PHRASE_WORD.findall(heading))):
            continue
        seen.setdefault(key, heading[:120])
    return list(seen.values())[:MAX_PER_FIELD]


def _concepts(text: str, exclude: Sequence[str]) -> List[str]:
    """Recurring two- and three-word phrases of content words: the document's own vocabulary."""
    excluded = {e.strip().lower() for e in exclude if e and e.strip()}
    counts: Counter = Counter()
    for sentence in re.split(r"[.!?;:\n()\[\],]", text):
        words = _PHRASE_WORD.findall(sentence)
        for size in (3, 2):
            for i in range(len(words) - size + 1):
                gram = words[i:i + size]
                if any(w.lower() in STOPWORDS for w in gram):
                    continue
                counts[" ".join(w.lower() for w in gram)] += 1
    ranked = []
    for phrase, n in sorted(counts.items(), key=lambda kv: (-kv[1] * len(kv[0].split()), kv[0])):
        if n < 2 or phrase in excluded or any(phrase in r or r in phrase for r in ranked + list(excluded)):
            continue
        ranked.append(phrase)
        if len(ranked) == MAX_PER_FIELD:
            break
    return ranked


def extract_profile(chunks: Sequence[ChunkView], *, title: str = "",
                    analysis: Optional[Dict[str, Any]] = None) -> DocumentProfile:
    analysis = analysis or {}
    text = "\n\n".join(c.text or "" for c in chunks)[:_MAX_TEXT]
    profile = DocumentProfile()

    category = analysis.get("category")
    if category and category != "unclassified":
        profile.topics.append(CATEGORY_NAMES.get(category, category))
    profile.modules = _modules(text, analysis.get("modules") or [])
    profile.topics += [MODULE_NAMES[m] for m in profile.modules if m != CATEGORY_TO_MODULE.get(category)]

    ids: Dict[str, Counter] = {"tcodes": Counter(), "tables": Counter(), "apis": Counter()}
    for ident in extract_identifiers(text):
        target = _ID_FIELDS.get(ident.id_type)
        if target:
            ids[target][ident.value] += max(1, count_term(text, ident.value))
    for name, counter in ids.items():
        setattr(profile, name, _ranked(counter))

    # Module names are not business objects: "Subscription Order Management" does not mention a subscription.
    prose = re.sub("|".join(f"(?:{p})" for p in _MODULE_PATTERNS.values()), " ", text, flags=re.IGNORECASE)
    objects = Counter({obj: count_term(prose, obj) + count_term(prose, obj + "s") for obj in BUSINESS_OBJECTS})
    profile.business_objects = [o for o in _ranked(+objects)
                                if not any(o != other and o in other and objects[other] >= objects[o]
                                           for other in objects if objects[other])]
    profile.headings = _headings(chunks, title)
    profile.concepts = _concepts(text, profile.business_objects + profile.headings
                                 + [MODULE_NAMES[m] for m in MODULE_NAMES] + [title])
    profile.topics = profile.topics[:MAX_PER_FIELD]
    return profile


def chunks_containing(chunks: Sequence[ChunkView], term: str) -> List[ChunkView]:
    """Chunks that contain `term`, the one that mentions it most first (then document order)."""
    hits = [(count_term(c.text, term), i, c) for i, c in enumerate(chunks) if contains_term(c.text, term)]
    return [c for _, _, c in sorted(hits, key=lambda h: (-h[0], h[1]))]
