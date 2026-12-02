"""Identifier-entry lookup: "which transaction does X" answered from a documented code/description row.

A reference document lists SAP objects as rows (`CODE - description`, `| CODE | description |`, wrapped
continuation lines). A question that asks for such a code ("which T-code transfers raw data into
billable items?") or names one ("what does CODE do?") is answered by the row whose description covers
the question, not by prose that merely shares a few words with it.

This module is pure (no database, no model). It
- recognises that a question is an identifier lookup (`parse_lookup_intent`),
- reads code/description rows out of a passage (`extract_entries`),
- decides whether a row verifiably answers the question (`best_entry`), from the row's own text only.

Rules that keep it from promoting every keyword match:
- only an identifier-shaped head of a row counts (uppercase with a digit or underscore, or any case with
  an underscore); a code mentioned in running prose is not a row;
- a description row answers a question only when it covers at least `MIN_COVERAGE` of the question's
  content terms and at least `MIN_MATCHED_TERMS` distinct ones;
- the result is a strength in 0..1. Callers turn it into a bounded score floor; it never overrides
  permissions, tiers or the other evidence checks, and nothing here names a specific code.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from backend.app.services.sap_identifier_validator import extract_identifiers
from backend.app.services.sap_technical_patterns import is_evaluation_question_chunk

MIN_COVERAGE = 0.8
MIN_MATCHED_TERMS = 3
MAX_CONTINUATION_LINES = 2
MAX_DESCRIPTION_CHARS = 260
# Retrieval-score floors for a verified row (see score_floor).
FLOOR_BASE = 0.70
FLOOR_SPAN = 0.25
EXACT_FLOOR = 0.90

_LOOKUP_WORDS = re.compile(
    r"\b(?:t-?\s?codes?|tcodes?|transaction(?:\s+codes?)?s?|program\s+names?|report\s+names?|"
    r"(?:which|what)\s+(?:report|program)|(?:which|what)\s+(?:sap\s+)?(?:brim\s+)?(?:t-?code|transaction))\b",
    re.IGNORECASE,
)
# Any-case identifier written with an underscore ("fkkbixbit02_trans_ma").
_UNDERSCORE_ANY_CASE = re.compile(r"(?<![A-Za-z0-9_/])([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+)(?![A-Za-z0-9_])")
# A row starts with the code, then a dash, colon, pipe or a run of spaces/tab, then the description.
_ROW = re.compile(
    r"^[\s|*•\-\d.)]*"
    r"(?P<code>/?[A-Za-z][A-Za-z0-9_/]{2,39})"
    r"\s*(?:[|:–—−\-]|\t|\s{2,})\s*"
    r"(?P<desc>\S.*)$"
)

# Words that carry no meaning for matching a description.
_FILLER = {
    "a", "an", "the", "of", "to", "in", "into", "on", "for", "from", "by", "with", "and", "or", "is", "are", "was",
    "be", "it", "its", "this", "that", "these", "those", "as", "at", "which", "what", "who", "how", "does", "do",
    "did", "can", "could", "should", "would", "will", "me", "my", "you", "your", "i", "we", "our", "there", "any",
    "some", "also", "than", "then", "so", "if", "when", "where", "why",
    "use", "used", "using", "uses", "perform", "performs", "performed", "performing", "handle", "handles", "handled",
    "execute", "executes", "run", "runs", "explain", "describe", "tell", "show", "give", "need", "want", "know",
    "find", "name", "called", "step", "steps",
}
# Words naming the thing asked for or the product area; they are the question's frame, not its content.
_FRAME = {
    "transaction", "transactions", "code", "codes", "tcode", "tcodes", "t-code", "t-codes", "program", "report",
    "sap", "brim", "ci", "convergent", "invoicing", "standard", "specific",
}
_NOT_A_ROW_HEAD = {"note", "notes", "example", "examples", "table", "figure", "step", "page", "chapter", "section"}


@dataclass(frozen=True)
class LookupIntent:
    identifiers: Tuple[str, ...]   # uppercase identifiers the question names
    wants_code: bool               # the question asks for a transaction/report code
    terms: Tuple[str, ...]         # stemmed content terms of the question


@dataclass(frozen=True)
class Entry:
    identifier: str                # uppercase
    description: str
    object_type: str = "identifier"  # transaction | fiori_app | table | identifier


@dataclass(frozen=True)
class EntryMatch:
    identifier: str
    description: str
    exact: bool                    # the question names this identifier
    partial: bool                  # the question names a leading part of this identifier
    coverage: float                # share of the question's content terms found in the description
    matched: int
    strength: float                # 0 = not an answer; 1 = verified answer
    object_type: str = "identifier"
    extra: Dict[str, Any] = field(default_factory=dict)


def stem(word: str) -> str:
    """Cheap, deterministic stem: plural/verb endings, doubled consonants, a final e ('invoice' = 'invoicing')."""
    w = word.lower()
    for suffix in ("ations", "ation", "ings", "ing", "ied", "ies", "ed", "es", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3 and not (suffix == "s" and w.endswith("ss")):
            w = w[: -len(suffix)]
            break
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "sl":
        w = w[:-1]
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]
    return w


def _words(text: str) -> List[str]:
    return re.findall(r"[A-Za-z][A-Za-z0-9\-]*", text or "")


def _content_terms(text: str, exclude: Iterable[str] = ()) -> Tuple[str, ...]:
    skip = {e.lower() for e in exclude}
    seen: List[str] = []
    for word in _words(text):
        low = word.lower()
        if low in _FILLER or low in _FRAME or low in skip or len(low) < 3:
            continue
        s = stem(low)
        if s not in seen:
            seen.append(s)
    return tuple(seen)


def query_identifiers(query: str) -> List[str]:
    """Identifiers a question names, uppercase, any typing case (underscore codes) or uppercase codes."""
    found: List[str] = []
    for ident in extract_identifiers(query or ""):
        if ident.id_type != "sap_note" and ident.value not in found:
            found.append(ident.value)
    for m in _UNDERSCORE_ANY_CASE.finditer(query or ""):
        value = m.group(1).upper()
        if value not in found:
            found.append(value)
    return found


def parse_lookup_intent(query: str) -> Optional[LookupIntent]:
    """Return the intent when the question asks for a code or names one, else None."""
    if not query or not query.strip():
        return None
    ids = query_identifiers(query)
    wants_code = bool(_LOOKUP_WORDS.search(query))
    if not ids and not wants_code:
        return None
    bare = query
    for ident in ids:
        bare = re.sub(re.escape(ident), " ", bare, flags=re.IGNORECASE)
    terms = _content_terms(bare)
    if not ids and len(terms) < MIN_MATCHED_TERMS:
        return None  # "what is a transaction" names nothing a row could cover
    return LookupIntent(tuple(ids), wants_code, terms)


def _is_head(code: str) -> bool:
    if code.lower() in _NOT_A_ROW_HEAD or len(code) < 3:
        return False
    if "_" in code:
        return True
    if code.upper() == code and bool(re.search(r"\d", code)) and bool(re.match(r"^/?[A-Z]", code)):
        return True
    if code.upper() == code and bool(re.match(r"^/?[A-Z]{4,12}$", code)):
        from backend.app.services.sap_entity_service import sap_entity_service
        return sap_entity_service.lookup_entity(code) is not None
    return False


_CONNECTIVE_END = re.compile(r"(?:,|(?:to|of|and|or|for|from|with|in|into|on|by|the|a|an)$)", re.IGNORECASE)


def _continues(description: str, line: str) -> bool:
    """A wrapped line continues its row only when it reads as the same sentence (lowercase start, or the row
    ended on a connective); a capitalised line after a finished description is the next heading."""
    return line[:1].islower() or bool(_CONNECTIVE_END.search(description.rstrip()))


_APP_ID_LINE = re.compile(r"^App\s+ID\s*:\s*(?P<code>/?[A-Za-z][A-Za-z0-9_/]{2,39})\s*$", re.IGNORECASE)
_PURPOSE_LINE = re.compile(r"^Purpose\s*[-:]\s*(?P<code>/?[A-Za-z][A-Za-z0-9_/]{2,39})\s*:\s*(?P<desc>\S.*)$", re.IGNORECASE)
_STANDALONE_CODE_LINE = re.compile(r"^(?P<code>/?[A-Za-z][A-Za-z0-9_/]{2,39})$")


def extract_entries(text: str) -> List[Entry]:
    """Code/description rows in a passage; supports inline rows, App ID blocks, Purpose lines, and multi-line cards."""
    entries: List[Entry] = []
    current: Optional[List[str]] = None  # [code, description, object_type]
    continuation = 0

    def close() -> None:
        nonlocal current
        if current is not None:
            description = re.sub(r"\s*\|\s*$", "", current[1]).strip()
            entries.append(Entry(current[0].upper(), description[:MAX_DESCRIPTION_CHARS], current[2]))
        current = None

    lines = [raw.strip() for raw in (text or "").splitlines()]
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if not line:
            close()
            continuation = 0
            idx += 1
            continue
        if re.search(r"expected\s+t-?code\s*:", line, re.IGNORECASE):
            close()
            continuation = 0
            idx += 1
            continue

        m_app = _APP_ID_LINE.match(line)
        if m_app and _is_head(m_app.group("code")):
            close()
            title = lines[idx - 1] if idx > 0 and lines[idx - 1] and not _is_head(lines[idx - 1]) else ""
            body = lines[idx + 1] if idx + 1 < len(lines) and lines[idx + 1] else ""
            desc = " — ".join(p for p in (title, body) if p) or "Fiori Application"
            entries.append(Entry(m_app.group("code").upper(), desc[:MAX_DESCRIPTION_CHARS], "fiori_app"))
            continuation = 0
            idx += 1
            continue

        m_purpose = _PURPOSE_LINE.match(line)
        if m_purpose and _is_head(m_purpose.group("code")):
            close()
            current = [m_purpose.group("code"), m_purpose.group("desc"), "transaction"]
            continuation = 0
            idx += 1
            continue

        m = _ROW.match(line)
        if m and _is_head(m.group("code")):
            close()
            desc = m.group("desc")
            obj_type = "fiori_app" if re.search(r"\b(?:fiori\s+app|app\s+id)\b", desc, re.IGNORECASE) else "transaction"
            current = [m.group("code"), desc, obj_type]
            continuation = 0
            idx += 1
            continue

        m_standalone = _STANDALONE_CODE_LINE.match(line)
        if (
            m_standalone
            and _is_head(m_standalone.group("code"))
            and idx + 1 < len(lines)
            and lines[idx + 1]
            and not _is_head(lines[idx + 1])
            and not _ROW.match(lines[idx + 1])
            and not re.match(r"^(?:Chunk\s+\d+|Related\s+identifiers)", lines[idx + 1], re.IGNORECASE)
        ):
            close()
            current = [m_standalone.group("code"), lines[idx + 1], "transaction"]
            continuation = 0
            idx += 2
            continue

        if (
            current is not None and continuation < MAX_CONTINUATION_LINES and not _ROW.match(line)
            and _continues(current[1], line)
        ):
            current[1] += " " + line
            continuation += 1
        else:
            close()
            continuation = 0
        idx += 1
    close()
    return entries


def _stem_set(text: str) -> set:
    return {stem(w) for w in _words(text)}


def match_entry(intent: LookupIntent, entry: Entry) -> EntryMatch:
    exact = entry.identifier in intent.identifiers
    partial = (not exact) and any(
        len(q) >= 8 and ("_" in q or re.search(r"\d", q)) and entry.identifier.startswith(q)
        for q in intent.identifiers
    )
    terms = intent.terms
    words = _stem_set(entry.description)
    matched = sum(1 for t in terms if t in words)
    coverage = (matched / len(terms)) if terms else 0.0
    if exact:
        strength = 1.0
    elif partial:
        strength = 0.8
    elif intent.wants_code and not intent.identifiers and matched >= MIN_MATCHED_TERMS and coverage >= MIN_COVERAGE:
        strength = round(min(1.0, coverage), 4)
    else:
        strength = 0.0
    return EntryMatch(
        entry.identifier, entry.description, exact, partial, round(coverage, 4), matched, strength,
        object_type=entry.object_type,
    )


def best_entry(intent: Optional[LookupIntent], text: str) -> Optional[EntryMatch]:
    """The row of `text` that best answers the question, or None when no row verifiably does."""
    if intent is None or is_evaluation_question_chunk(text):
        return None
    best: Optional[EntryMatch] = None
    for entry in extract_entries(text):
        match = match_entry(intent, entry)
        if match.strength <= 0:
            continue
        if best is None or (match.strength, match.coverage) > (best.strength, best.coverage):
            best = match
    return best


def score_floor(match: EntryMatch) -> float:
    """Bounded retrieval-score floor for a verified row; a weaker row gets a lower floor."""
    if match.exact:
        return EXACT_FLOOR
    if match.partial:
        return FLOOR_BASE
    return round(FLOOR_BASE + FLOOR_SPAN * max(0.0, min(1.0, (match.coverage - MIN_COVERAGE) / (1.0 - MIN_COVERAGE))), 4)


def entry_summary(match: EntryMatch) -> Dict[str, Any]:
    """Internal passage annotation (never part of a citation or a public payload)."""
    return {
        "identifier": match.identifier,
        "exact": match.exact,
        "partial": match.partial,
        "coverage": match.coverage,
        "strength": match.strength,
        "object_type": match.object_type,
    }
