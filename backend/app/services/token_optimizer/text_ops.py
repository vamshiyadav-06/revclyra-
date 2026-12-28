"""Text building blocks of the optimizer: segmenting, key-term extraction, relevance scoring, duplicate detection
and meaning-preserving (extractive) compression.

Compression never cuts text at an arbitrary character: it keeps whole sentences / lines / code blocks, chosen by
relevance to the question, in their original order, and always keeps the segments that carry technical anchors
(SAP identifiers, transaction codes, tables, numbers with units, endpoints, file paths, configuration lines and
code). validate_compression() then checks the result against the original: every anchor of the original that the
question mentions must still be present, and enough of the original's anchors overall, or the caller falls back.
"""

import functools
import hashlib
import re
from typing import Callable, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from backend.app.services.query_terms import BASE_STOP_WORDS
from backend.app.services.sap_technical_patterns import extract_sap_identifiers

WORD_RE = re.compile(r"[A-Za-z0-9_/\-\.]{2,}")
CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
SENTENCE_END_RE = re.compile(r"(?<=[.!?;:])\s+(?=[A-Z0-9\"'(\[])")
URL_RE = re.compile(r"https?://[^\s)\]>\"']+")
PATH_RE = re.compile(r"(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,6}")
NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)*\s?(?:%|ms|s|kb|mb|gb|tb|eur|usd|days?|hours?|minutes?)?\b", re.IGNORECASE)
CONFIG_RE = re.compile(r"^\s*[\w.\-/]+\s*[:=]\s*\S", re.MULTILINE)
CAMEL_RE = re.compile(r"\b[a-z]+[A-Z][A-Za-z0-9]+\b|\b[A-Z][a-z]+[A-Z][A-Za-z0-9]+\b")
SNAKE_RE = re.compile(r"\b[a-z0-9]+_[a-z0-9_]+\b", re.IGNORECASE)

# Vocabulary that marks SAP BRIM technical content (relevance boost; never removed as "filler").
_BRIM_WORDS = frozenset({
    "brim", "som", "cc", "ci", "fica", "fi-ca", "cm", "convergent", "charging", "invoicing", "billing", "rating",
    "subscription", "order", "contract", "accounting", "partner", "settlement", "mediation", "bit", "bits",
    "billable", "consumption", "chargeable", "rate", "tariff", "pricing", "allowance", "counter", "prepaid",
    "postpaid", "dunning", "payment", "clearing", "posting", "document", "provider", "contract", "s/4hana",
    "s4hana", "hana", "crm", "cpq", "odata", "bapi", "idoc", "rfc", "api", "table", "transaction", "t-code",
    "customizing", "img", "configuration", "integration", "replication", "master", "data", "invoice", "revenue",
    "rar", "revenue", "recognition", "fiori", "abap", "cds", "badi", "enhancement", "workflow",
})
DECISION_WORDS_RAW = frozenset({
    "decided", "decision", "agreed", "requirement", "requirements", "must", "should", "constraint", "need",
    "needs", "chose", "choose", "use", "using", "configured", "configure", "set", "error", "issue", "fix",
    "fixed", "plan", "deadline", "goal", "prefer", "preferred", "important", "always", "never",
})
BRIM_TERMS = frozenset()  # set below, after stem() exists
DECISION_WORDS = frozenset()
STOP = frozenset(BASE_STOP_WORDS) | {"please", "thanks", "thank", "hello", "hi", "can", "could", "would", "tell"}


def digest(*parts: str) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update((part or "").encode("utf-8", "ignore"))
        h.update(b"\x00")
    return h.hexdigest()[:32]


@functools.lru_cache(maxsize=65536)
def stem(word: str) -> str:
    """Light suffix folding so "determinations" matches "determination", "validated" matches "validate"."""
    for suffix in ("ations", "ation", "ings", "ing", "ies", "es", "ed", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix) and not word.endswith("ss"):
            base = word[:-len(suffix)]
            return base + ("y" if suffix == "ies" else "")
    if len(word) > 4 and word.endswith("e"):
        return word[:-1]  # "validate" ~ "validated" -> "validat"
    return word


BRIM_TERMS = frozenset(stem(w) for w in _BRIM_WORDS)
DECISION_WORDS = frozenset(stem(w) for w in DECISION_WORDS_RAW)


@functools.lru_cache(maxsize=8192)
def terms(text: str) -> FrozenSet[str]:
    """Lower-cased, suffix-folded content words (stop words removed)."""
    return frozenset(stem(w.lower().strip(".-/")) for w in WORD_RE.findall(text or "")
                     if w.lower() not in STOP and len(w) > 1)


@functools.lru_cache(maxsize=8192)
def anchors(text: str) -> FrozenSet[str]:
    """Technical anchors whose loss would change the meaning: SAP identifiers, URLs, file paths, camelCase /
    snake_case names and configuration keys. Compared case-insensitively."""
    text = text or ""
    found: Set[str] = set()
    try:
        found.update(str(item).lower() for item in extract_sap_identifiers(text))
    except Exception:
        pass
    for pattern in (URL_RE, PATH_RE, CAMEL_RE, SNAKE_RE):
        found.update(match.lower() for match in pattern.findall(text))
    return frozenset(a for a in found if len(a) > 2)


def has_anchor(text: str) -> bool:
    return bool(anchors(text)) or bool(CONFIG_RE.search(text or "")) or "```" in (text or "")


def segments(text: str) -> List[str]:
    """Whole code blocks, then lines, then sentences: the units compression keeps or drops (never cut inside)."""
    text = text or ""
    out: List[str] = []
    pos = 0
    for match in CODE_FENCE_RE.finditer(text):
        out.extend(_prose_segments(text[pos:match.start()]))
        out.append(match.group(0))
        pos = match.end()
    out.extend(_prose_segments(text[pos:]))
    return [s for s in out if s.strip()]


def _prose_segments(text: str) -> List[str]:
    parts: List[str] = []
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        # A configuration / list / table line is one unit; prose lines are split into sentences.
        if CONFIG_RE.match(line) or stripped.startswith(("-", "*", "|", "#")) or re.match(r"^\d+[.)]\s", stripped):
            parts.append(stripped)
        else:
            parts.extend(s.strip() for s in SENTENCE_END_RE.split(stripped) if s.strip())
    return parts


def relevance(text: str, query_terms: Set[str], query_anchors: Set[str], base: float = 0.0) -> float:
    """Context relevance score in [0, ~3]: query-term coverage, shared technical anchors, BRIM vocabulary."""
    if not text:
        return 0.0
    words = terms(text)
    if not words:
        return base
    overlap = len(words & query_terms) / max(1, len(query_terms)) if query_terms else 0.0
    anchor_hit = 0.0
    if query_anchors:
        lowered = text.lower()
        anchor_hit = sum(1 for a in query_anchors if a in lowered) / len(query_anchors)
    brim = min(1.0, len(words & BRIM_TERMS) / 6.0)
    return base + overlap * 1.5 + anchor_hit * 1.0 + brim * 0.3


@functools.lru_cache(maxsize=8192)
def shingles(text: str, size: int = 3) -> FrozenSet[Tuple[str, ...]]:
    words = [w.lower() for w in WORD_RE.findall(text or "")]
    if len(words) < size:
        return frozenset({tuple(words)}) if words else frozenset()
    return frozenset(tuple(words[i:i + size]) for i in range(len(words) - size + 1))


def similarity(a: str, b: str) -> float:
    sa, sb = shingles(a), shingles(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / float(len(sa | sb))


@functools.lru_cache(maxsize=8192)
def normalized(text: str) -> str:
    return " ".join((text or "").split()).lower()


def is_duplicate(a: str, b: str, threshold: float = 0.85) -> bool:
    """Near-identical texts. Texts with different technical anchors are never duplicates (two passages about
    different tables or transactions look alike but carry different facts)."""
    if not a or not b:
        return False
    if normalized(a) == normalized(b):
        return True
    sa, sb = shingles(a), shingles(b)
    if not sa or not sb or min(len(sa), len(sb)) < threshold * max(len(sa), len(sb)):
        return False  # Jaccard <= min/max: cannot reach the threshold
    if anchors(a) != anchors(b):
        return False
    return len(sa & sb) / float(len(sa | sb)) >= threshold


def dedupe_segments(items: Sequence[str], threshold: float = 0.85) -> Tuple[List[str], int]:
    """Same result as comparing every item with every kept one by is_duplicate, in linear time: an inverted index of
    the kept items' shingles gives each new item's overlap with every kept item at once."""
    kept: List[str] = []
    kept_shingles: List[FrozenSet[Tuple[str, ...]]] = []
    index: dict = {}
    seen = set()
    removed = 0
    for item in items:
        key = normalized(item)
        if key in seen:
            removed += 1
            continue
        own = shingles(item)
        overlap: dict = {}
        for shingle in own:
            for position in index.get(shingle, ()):
                overlap[position] = overlap.get(position, 0) + 1
        duplicate = False
        for position, shared in overlap.items():
            other = kept_shingles[position]
            if shared / float(len(own) + len(other) - shared) >= threshold and anchors(item) == anchors(kept[position]):
                duplicate = True
                break
        if duplicate:
            removed += 1
            continue
        seen.add(key)
        for shingle in own:
            index.setdefault(shingle, []).append(len(kept))
        kept.append(item)
        kept_shingles.append(own)
    return kept, removed


def compress(text: str, budget_tokens: int, count: Callable[[str], int], query: str,
             protect: Iterable[str] = ()) -> str:
    """Meaning-preserving extractive compression of `text` to at most `budget_tokens` (when possible).

    Segments are scored by relevance to the query; segments with technical anchors the question mentions, and
    those listed in `protect`, are kept first; then the highest scoring rest while it fits. Kept segments are
    rejoined in their ORIGINAL order with their original separators (line vs. sentence). Duplicated segments are
    dropped. Returns the text unchanged when it already fits."""
    if count(text) <= budget_tokens:
        return text
    parts = segments(text)
    if not parts:
        return text
    parts, _ = dedupe_segments(parts)
    q_terms, q_anchors = terms(query), anchors(query)
    protected = {p.strip() for p in protect if p}
    scored = []
    for index, part in enumerate(parts):
        must = part.strip() in protected or (q_anchors and any(a in part.lower() for a in q_anchors))
        score = relevance(part, q_terms, q_anchors) + (0.4 if has_anchor(part) else 0.0) + (0.15 if index == 0 else 0.0)
        scored.append((not must, -score, index, part))
    scored.sort()
    chosen: Set[int] = set()
    used = 0
    for _, _, index, part in scored:
        cost = count(part) + 1
        if used + cost > budget_tokens and chosen:
            continue
        chosen.add(index)
        used += cost
    return "\n".join(part for index, part in enumerate(parts) if index in chosen)


def validate_compression(original: str, compressed: str, query: str, min_anchor_share: float = 0.5) -> Tuple[bool, str]:
    """(ok, reason). Fails when an anchor of the original that the question mentions is lost, when fewer than
    `min_anchor_share` of the original's anchors survive, or when nothing relevant to the question survives."""
    if compressed == original:
        return True, "unchanged"
    if not compressed.strip():
        return False, "empty"
    orig_anchors, comp_anchors = anchors(original), anchors(compressed)
    q_text = (query or "").lower()
    q_anchor_hits = {a for a in orig_anchors if a in q_text}
    if q_anchor_hits - comp_anchors:
        return False, "question_anchor_lost"
    if orig_anchors and len(comp_anchors & orig_anchors) / len(orig_anchors) < min_anchor_share:
        return False, "anchors_lost"
    q_terms = terms(query)
    if q_terms and terms(original) & q_terms and not terms(compressed) & q_terms:
        return False, "relevance_lost"
    return True, "ok"


def safe_truncate(text: str, budget_tokens: int, count: Callable[[str], int], keep_end: bool = False) -> str:
    """Last resort when compression is not acceptable: whole segments from the start (or the end) while they fit."""
    if count(text) <= budget_tokens:
        return text
    parts = segments(text)
    if keep_end:
        parts = list(reversed(parts))
    kept: List[str] = []
    used = 0
    for part in parts:
        cost = count(part) + 1
        if used + cost > budget_tokens:
            break
        kept.append(part)
        used += cost
    if keep_end:
        kept.reverse()
    return "\n".join(kept)


def first_n(items: Sequence, n: Optional[int]) -> List:
    return list(items) if n is None else list(items)[:n]
