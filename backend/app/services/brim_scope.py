"""
SAP BRIM scope: one definition shared by the rule-based classifier, the web-search query and the knowledge-base audit.

The assistant answers SAP BRIM questions: Convergent Invoicing (CI), Convergent Charging (CC), Subscription Order
Management (SOM), FI-CA, Revenue Accounting (RAR) as used with BRIM, subscription and usage-based billing. Other SAP
areas (MM, SD, FI, ABAP, ...) are in scope only when the question is about how they work together with BRIM.

The LLM intent analysis decides by meaning (intent_analyzer). The term lists here are the rule-based fallback for when
the model is unavailable, the web-search anchor, and the audit's evidence; they never override the analysis.
"""

import re
from typing import Iterable, Set

from backend.app.config import settings

# Terms that identify SAP BRIM subject matter (whole-term, case-insensitive).
BRIM_TERMS: Set[str] = {
    "brim", "sap brim", "convergent charging", "convergent invoicing", "convergent mediation",
    "subscription order management", "som", "cc", "ci", "fi-ca", "fica", "contract accounts receivable",
    "billable item", "billable items", "consumption item", "consumption items", "provider contract",
    "provider contracts", "invoicing document", "invoicing documents", "charge plan", "pricing macro",
    "subscriber account", "contract account", "master agreement", "sharing contract", "rating", "dunning",
    "usage-based billing", "usage based billing", "subscription billing", "subscription", "metering",
    "bit", "cit", "fpt3", "fpt4", "fpva", "fpvb", "fpcpl", "fpy1", "fpy2", "fkk_invoicing", "fkkbi",
    "dfkkop", "dfkkbpt", "fkkvkp", "dfkkinvdoc", "dfkkbilldoc", "revenue accounting and reporting", "rar",
    "billing and revenue innovation management", "convergent",
}

# The unambiguous subset, used by the knowledge-base audit: short or common words ("ci", "cc", "bit", "rating",
# "subscription", "dunning", "rar", "convergent") are left out because they also occur in other subject matter.
BRIM_STRONG_TERMS: Set[str] = BRIM_TERMS - {
    "ci", "cc", "som", "bit", "cit", "rating", "subscription", "dunning", "rar", "convergent", "metering",
}

# Phrases that tell a question is about how another SAP area works with BRIM.
BRIM_INTEGRATION_CUES = ("brim", "convergent", "fi-ca", "fica", "provider contract", "billable item",
                         "subscription order", "invoicing document")

# SAP areas that are NOT BRIM on their own (only in scope together with a BRIM term).
NON_BRIM_SAP_TERMS: Set[str] = {
    "mm", "sd", "pp", "qm", "pm", "ps", "hcm", "hr", "fico", "co", "fi", "basis", "abap", "fiori", "bw", "bi",
    "crm", "srm", "ewm", "tm", "grc", "mdg", "solman", "successfactors", "ariba", "concur", "hybris", "c4c",
    "netweaver", "bapi", "idoc", "movement type", "controlling area", "purchasing organization", "plant",
    "storage location", "material master", "vendor master", "bill of materials", "bom", "routing",
    "work center", "mrp", "goods receipt", "goods issue", "3-way match", "three way match", "purchase order",
    "sales order", "delivery document", "general ledger", "accounts payable", "asset accounting", "cost center",
    "profit center", "internal order", "posting key", "chart of accounts", "badi", "user exit", "smartforms",
    "adobe forms", "cds view", "amdp", "core data services", "rap", "cap", "open sql", "alv",
    "me21n", "va01", "fb01", "fb50", "fb60", "migo", "miro", "vl01n", "vf01", "co01", "su01", "pfcg",
    "sm50", "sm21", "st22", "st03n", "se11", "se16n", "se38", "se80",
    "mara", "marc", "mard", "bseg", "bkpf", "ekko", "ekpo", "vbak", "vbap", "kna1", "lfa1", "t001", "acdoca",
}


def brim_scope_active() -> bool:
    """True when questions outside SAP BRIM are declined (SAP_ONLY_SCOPE on and BRIM_ONLY_SCOPE on)."""
    return bool(getattr(settings, "SAP_ONLY_SCOPE", True) and getattr(settings, "BRIM_ONLY_SCOPE", True))


def contains_term(text: str, term: str) -> bool:
    """Whole-term match: 'ci' matches 'CI' but not 'billing'; terms with punctuation get a flexible boundary."""
    escaped = re.escape(term.lower())
    if re.search(r"\W", term):
        pattern = rf"(?<!\w){escaped}(?!\w)"
    elif len(term) <= 3 and term.isalpha():
        # A short module name ("fi", "co", "ci") is not a hit inside a hyphenated or slashed term such as FI-CA or CI/CD.
        pattern = rf"(?<![a-z0-9/-]){escaped}(?![a-z0-9/-])"
    else:
        pattern = rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"
    return bool(re.search(pattern, text or "", re.IGNORECASE))


def _hits(text: str, terms: Iterable[str]) -> Set[str]:
    low = (text or "").lower()
    return {t for t in terms if contains_term(low, t)}


def brim_terms_in(text: str) -> Set[str]:
    return _hits(text, BRIM_TERMS)


def non_brim_terms_in(text: str) -> Set[str]:
    return _hits(text, NON_BRIM_SAP_TERMS)


def strong_brim_terms_in(text: str) -> Set[str]:
    """The unambiguous BRIM terms in `text` (the short or common words of BRIM_TERMS are left out)."""
    return _hits(text, BRIM_STRONG_TERMS)


def mentions_brim(text: str) -> bool:
    return bool(brim_terms_in(text))


def is_outside_brim(text: str) -> bool:
    """Rule-based fallback: the text names a non-BRIM SAP area and nothing that ties it to BRIM."""
    return bool(non_brim_terms_in(text)) and not mentions_brim(text)


def anchor_web_query(query: str) -> str:
    """The web-search query anchored to BRIM: a query that names no BRIM term gets 'SAP BRIM' in front, so the
    approved SAP sites are searched for the BRIM answer and not for the same words in another SAP area."""
    text = (query or "").strip()
    if not text:
        return text
    if mentions_brim(text) and text.lower().startswith("sap"):
        return text
    if mentions_brim(text):
        return f"SAP {text}"
    return f"SAP BRIM {text[4:].lstrip()}" if text.lower().startswith("sap ") else f"SAP BRIM {text}"
