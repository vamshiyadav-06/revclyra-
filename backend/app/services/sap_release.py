"""
SAP release vocabulary and explicit-only release detection (pure, no I/O).

`extract_releases` finds the versioned release mentions in a piece of text ("S/4HANA 2023", "ECC 6.0 EHP8").
`detect_sap_release` decides which single release a document is *for*, and is deliberately conservative: unknown
stays None. A wrong stored release would down-rank correct passages later, so it answers only when the source
explicitly identifies its applicable release (a filename or title that names exactly one, or an applicability line
such as "Applies to: SAP S/4HANA 2023" in the first pages). Passing mentions, repeated mentions, frequency counts,
ambiguous names and conflicting statements all yield None, and it never returns a less specific release than the
source names.
"""

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

# "S/4HANA 2023", "S4HANA Cloud 2308", "ECC 6.0 EHP8". Only versioned mentions count as a release.
_S4_RELEASE = re.compile(r"\bs/?4\s?hana(?:\s+(?:public\s+|private\s+)?cloud)?\s+(\d{4})\b", re.IGNORECASE)
_ECC_RELEASE = re.compile(r"\b(ecc\s*6(?:\.0)?(?:\s*ehp\s?\d+)?)\b", re.IGNORECASE)
# Web evidence keeps a human-readable release label, including an explicitly stated FPS suffix.  The normalized
# vocabulary above remains the source of truth for ingestion and evidence comparison.
_WEB_S4_RELEASE = re.compile(
    r"\bS/4\s?HANA(?:\s+Cloud(?:,?\s+(?:public|private)\s+edition)?)?(?:\s+on-premise)?(?:\s+edition)?\s*,?\s*"
    r"((?:19|20)\d{2}(?:\s+FPS\d{2})?)\b",
    re.IGNORECASE,
)

# An applicability statement is a LINE that starts (after blanks, bullets or a table pipe) with a label, a ":" or "-"
# separator on the same line, and the rest of that line. Anchoring at the line start rejects "Source release: ECC
# 6.0", "the release - S/4HANA 2023 - introduced ..." and "Pre-Release: ..."; the separator must follow the label
# directly and may not cross a newline, so "Release notes: ..." and "Release:<newline>S/4HANA 2023 notes" do not count.
_APPLICABILITY_LINE = re.compile(
    r"^[ \t •·*|\-–—]*"
    r"(?:product\s+version|release|version|applies\s+to|applicable\s+to|valid\s+for)"
    r"[ \t ]*[:\-–—][ \t ]*(?P<rest>[^\r\n]{1,200})(?=[\r\n]|\Z)",
    re.IGNORECASE | re.MULTILINE,
)
_LEADING_SAP = re.compile(r"^sap\s+", re.IGNORECASE)
# After the release only closing punctuation, a table pipe or blanks may follow: "and later", "(on-premise)",
# "- 2024" or "must migrate" make the statement open-ended or about something else, so it is not explicit.
_STATEMENT_END = re.compile(r"[ \t ]*[)\].,;:|*]*[ \t |*]*")
# In a filename or title a release followed by more digits ("S4HANA_2021_2023", "S4HANA_2023_01") is ambiguous.
_MORE_DIGITS = re.compile(r"\W*\d")
# "ECC_6_0_EHP8": the separator between 6 and 0 stands in for the decimal point.
_ECC_UNDERSCORE_DECIMAL = re.compile(r"(?i)((?<![a-z0-9])ecc[\s_\-]*6)[_\-](0)(?!\d)")


def extract_releases(text: str) -> Set[str]:
    found = {f"s4hana {m.group(1)}" for m in _S4_RELEASE.finditer(text or "")}
    found |= {re.sub(r"\s+", "", m.group(1).lower()) for m in _ECC_RELEASE.finditer(text or "")}
    return found


def display_release(text: str) -> Optional[str]:
    """Return the source-stated release label used in web-result metadata.

    This deliberately retains the historic ``release not stated`` label for a generic S/4HANA mention; it is a
    presentation value, whereas :func:`extract_releases` intentionally returns only versioned normalized keys.
    """
    value = text or ""
    match = _WEB_S4_RELEASE.search(value)
    if match:
        return f"SAP S/4HANA {match.group(1)}"
    if re.search(r"\bECC\s*6\.0\b|\bSAP\s+ERP\s+6\.0\b", value, re.IGNORECASE):
        return "SAP ECC 6.0"
    if re.search(r"\bS/4\s?HANA\b", value, re.IGNORECASE):
        return "SAP S/4HANA (release not stated)"
    return None


def _name_releases(*names: Optional[str]) -> Tuple[Set[str], bool]:
    """Releases named in a filename or title, and whether any mention is ambiguous.

    Underscores and hyphens are word separators there, and "ECC_6_0" reads as "ECC 6.0". A release followed by more
    digits is ambiguous (a second year, a document number).
    """
    found: Set[str] = set()
    ambiguous = False
    for name in names:
        name = _ECC_UNDERSCORE_DECIMAL.sub(r"\1.\2", name or "")
        name = re.sub(r"[_\-]+", " ", name)
        for regex in (_S4_RELEASE, _ECC_RELEASE):
            for match in regex.finditer(name):
                if _MORE_DIGITS.match(name, match.end()):
                    ambiguous = True
                found |= extract_releases(match.group(0))
    return found, ambiguous


def _stated_releases(text: Optional[str]) -> Set[str]:
    """Releases an explicit applicability line states (the release directly follows the label and ends the line).

    A line that starts with a release but is not clean (more text after it) is not explicit and is ignored, except
    that if it names several different releases they are all returned so the caller sees a conflict.
    """
    found: Set[str] = set()
    for line in _APPLICABILITY_LINE.finditer(text or ""):
        rest = _LEADING_SAP.sub("", line.group("rest").strip(), count=1)
        lead = _S4_RELEASE.match(rest) or _ECC_RELEASE.match(rest)
        if not lead:
            continue
        if _STATEMENT_END.fullmatch(rest, lead.end()):
            found |= extract_releases(lead.group(0))
        else:
            others = extract_releases(rest)
            if len(others) > 1:
                found |= others
    return found


def detect_sap_release(filename: Optional[str], title: Optional[str], text: Optional[str]) -> Optional[str]:
    """The one release a document explicitly identifies as its own, or None. Never guesses."""
    named, ambiguous = _name_releases(filename, title)
    if ambiguous or len(named) > 1:
        return None
    stated = _stated_releases(text)
    if len(stated) > 1:
        return None
    if named and stated and named != stated:
        return None
    chosen = next(iter(named or stated), None)
    # A bare "ecc6" / "ecc6ehp8" is a different string from "ecc6.0..." for the same product, so it would later
    # mismatch; never answer with a less specific ECC release.
    if chosen and chosen.startswith("ecc") and not chosen.startswith("ecc6.0"):
        return None
    return chosen


def release_for_document(filename: str, title: str, pages: List[Dict[str, Any]]) -> Optional[str]:
    """The explicit SAP release a document is for, read from its name, title and first three pages; None if unknown.
    Used by both ingestion paths (ingest.py and the upload queue), so they tag a document the same way."""
    front_text = "\n".join(str(page.get("text") or "") for page in pages[:3])
    return detect_sap_release(filename, title, front_text) or None


def reset_document_release(doc: Any) -> None:
    """Forget release metadata so a changed document is re-detected from its new contents."""
    doc.sap_release = None
    doc.release_checked_at = None


def record_document_release(doc: Any, pages: List[Dict[str, Any]]) -> None:
    """Detect and store the release (NULL when unknown) and mark the document as examined."""
    doc.sap_release = release_for_document(doc.filename, doc.title, pages)
    doc.release_checked_at = datetime.now(timezone.utc)
