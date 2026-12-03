"""
Claim policy (acceptance criterion AC1): when does a verified answer justify a billed response?

A supported claim must answer the central question, or an independently answerable part of it. These do not,
on their own: a passing aggregate grounding score, a passage tagged with the right aspect, supported but
unrelated background sentences, or zero extracted claims. A genuine clarifying question is preserved.

Everything here is a pure function over a question, its aspects and a `grounding_service.verify_answer` result
(no I/O, no settings, no database). The caller decides what an outcome means (full answer, partial answer with
a gap note, free abstain, or the clarifying question as is).

What `verify_answer` calls supported: a claim row whose `status` is "supported" or "partially_supported" (the
two statuses that land in `supported_claims`). "qualified" and "clarification" rows are honest limitations and
never support anything; every other status (unsupported, contradicted, needs_qualification, unsupported_causal,
citation_mismatch, critical-check statuses) is unsupported.
"""

import re
from backend.app.core.product_identity import PRODUCT
from enum import Enum
from typing import Any, Dict, List, Set, Tuple

from backend.app.services.evidence_markers import MARKER_PATTERN
from backend.app.services.grounding_service import STOP_WORDS, GroundingService
from backend.app.services.sap_identifier_validator import content_terms, extract_identifiers
from backend.app.services.sap_release import extract_releases

# A claim addresses a target (question or aspect) when it shares at least this many of the target's content
# terms (capped by how many the target has, so a one-term target needs just that term) ...
MIN_SHARED_TERMS = 2
# ... and at least this fraction of the target's content terms (so a long target is not "answered" by two
# incidental words).
MIN_TERM_FRACTION = 0.4

SUPPORTED_STATUSES = frozenset({"supported", "partially_supported"})
# Sentences kept in a partial answer: supported claims, honest limitations and clarifying questions.
KEPT_STATUSES = frozenset({"supported", "partially_supported", "qualified", "clarification"})
# Claim statuses with which a table header row still counts as verified column labels.
_HEADER_KEPT_STATUSES = frozenset({"supported", "partially_supported", "qualified"})

PARTIAL_GAP_NOTE = (
    f"> **Note:** The SAP documentation available to {PRODUCT['name']} did not let me answer the following part(s) of "
    "your question, so they are not covered here: {parts}. Check the official SAP documentation for them."
)
PARTIAL_GAP_NOTE_GENERIC = (
    "> **Note:** Parts of your question could not be answered from the SAP documentation available to "
    f"{PRODUCT['name']} and are not covered here. Check the official SAP documentation for them."
)
# Every part answered, but statements were removed because they could not be verified.
PARTIAL_REMOVED_NOTE = (
    f"> **Note:** Statements that could not be verified against the SAP documentation available to {PRODUCT['name']} "
    "were removed from this answer. Check the official SAP documentation for further details."
)
# Every part answered and nothing removed, but the answer as a whole did not pass the grounding gate.
PARTIAL_UNCONFIRMED_NOTE = (
    "> **Note:** Parts of this answer could not be fully confirmed against the SAP documentation available to "
    f"{PRODUCT['name']}. Check the official SAP documentation before relying on them."
)

_LIST_PREFIX = re.compile(r"^\s*(?:\*|\-|\d+\.|\d+\))\s+")
# The prefix verify_answer strips from a line before splitting it into sentences (GroundingService._extract_sentences).
_EXTRACTOR_PREFIX = re.compile(r"^(\*|\-|\d+\.|\d+\))\s*")
_FENCE = re.compile(r"^(?:`{3,}|~{3,})")
_HEADING = re.compile(r"^(#{1,6})(?:\s|$)")
_TABLE_DELIMITER = re.compile(r"^\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?$")
_HORIZONTAL_RULE = re.compile(r"^(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$")
_SENTENCE_END = re.compile(r"[.!?](?:\s|$)")
_CELL_TEXT = re.compile(r"[|\s]+")  # whitespace and table pipes, ignored when checking a line is fully covered
# A table header row counts as column labels (structure, not a statement) only when each cell is this short.
MAX_LABEL_WORDS = 6


class PolicyOutcome(str, Enum):
    FULL = "full"
    PARTIAL = "partial"
    NONE = "none"
    CLARIFICATION = "clarification"


def _terms(text: str) -> Set[str]:
    """Content terms: lower-cased, plurals folded, stop words (retrieval and grounding lists) removed."""
    return {t for t in content_terms(text or "") if t not in STOP_WORDS}


def addresses(claim: str, target: str) -> bool:
    """True when `claim` shares enough of `target`'s content terms to count as speaking to it."""
    target_terms = _terms(target)
    if not target_terms:
        return False
    shared = len(target_terms & _terms(claim))
    return shared >= min(MIN_SHARED_TERMS, len(target_terms)) and shared / len(target_terms) >= MIN_TERM_FRACTION


def _supported_claim_texts(verification: Dict[str, Any]) -> List[str]:
    return [
        str(c.get("claim") or "")
        for c in (verification or {}).get("claims") or []
        if c.get("status") in SUPPORTED_STATUSES
    ]


def answered_parts(question: str, aspects: List[str], verification: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """(answered, unanswered) over the question parts: the aspects when there are several, else the question.
    `aspects` must be the parts the user wrote (RAGService.user_question_parts), never synthetic retrieval queries.
    A part is answered only by a supported claim that addresses it; a passage's aspect tag, the aggregate score
    and unrelated supported claims never answer a part."""
    parts = list(aspects) if len(aspects or []) > 1 else [question]
    supported = _supported_claim_texts(verification)
    answered: List[str] = []
    unanswered: List[str] = []
    for part in parts:
        (answered if any(addresses(claim, part) for claim in supported) else unanswered).append(part)
    return answered, unanswered


def is_clarifying_question(verification: Dict[str, Any]) -> bool:
    """At least one extracted statement and every one of them a clarification question."""
    claims = (verification or {}).get("claims") or []
    return bool(claims) and all(c.get("status") == "clarification" for c in claims)


def classify_outcome(question: str, aspects: List[str], verification: Dict[str, Any]) -> PolicyOutcome:
    """CLARIFICATION for a genuine clarifying question; NONE when no part is answered (including zero claims
    that are not a clarification); FULL when every part is answered and the grounding gate passed; else PARTIAL."""
    if is_clarifying_question(verification):
        return PolicyOutcome.CLARIFICATION
    answered, unanswered = answered_parts(question, aspects, verification)
    if not answered:
        return PolicyOutcome.NONE
    if not unanswered and bool((verification or {}).get("passes_grounding_gate")):
        return PolicyOutcome.FULL
    return PolicyOutcome.PARTIAL


def _claim_key(text: str) -> str:
    """How an answer sentence and a claim row are matched: evidence markers and a leading list marker ignored.
    (verify_answer moves a marker written after the period in front of it; at a line end that joins the next line,
    so the next list item's claim starts with "- ".)"""
    return _LIST_PREFIX.sub("", MARKER_PATTERN.sub("", text or "").strip()).strip()


def _keep_map(verification: Dict[str, Any]) -> Dict[str, bool]:
    # The same claim text may in principle carry two statuses; it is kept only if every row for it is kept.
    keep: Dict[str, bool] = {}
    for c in (verification or {}).get("claims") or []:
        key = _claim_key(str(c.get("claim") or ""))
        keep[key] = keep.get(key, True) and c.get("status") in KEPT_STATUSES
    return keep


def _whole_line_kept(line: str, keep: Dict[str, bool]) -> bool:
    """For lines that can only be kept whole (table rows, code lines): at least one sentence, every sentence kept,
    and the sentences cover the whole line (a fragment too short to be verified is never published; table pipes
    are not content, so "| Cell. |" is covered by "| Cell.")."""
    sentences = GroundingService._extract_sentences(line)
    if not sentences or not all(keep.get(_claim_key(s), False) for s in sentences):
        return False
    content = _EXTRACTOR_PREFIX.sub("", line.strip()).strip()
    return _CELL_TEXT.sub(" ", " ".join(sentences)).strip() == _CELL_TEXT.sub(" ", content).strip()


def _is_label_row(row: str) -> bool:
    """Label-shaped table header row: short cells, no evidence marker, no sentence punctuation."""
    cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
    return all(
        not MARKER_PATTERN.search(cell) and not _SENTENCE_END.search(cell) and len(cell.split()) <= MAX_LABEL_WORDS
        for cell in cells
    )


def _claim_rows(verification: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    rows: Dict[str, List[Dict[str, Any]]] = {}
    for c in (verification or {}).get("claims") or []:
        rows.setdefault(_claim_key(str(c.get("claim") or "")), []).append(c)
    return rows


def _header_is_labels(row: str, rows: Dict[str, List[Dict[str, Any]]]) -> bool:
    """A label-shaped header row counts as column labels (structure, kept with its table) only when it makes no
    unverified claim (final review N1):
    - its claim rows (verify_answer extracts most header rows as claims) are supported, partially supported or
      qualified; or "unsupported" for low term overlap alone (no identifier absent from the evidence, no technical
      or critical check), which is how verify_answer rates plain labels such as "| Field | Description |";
    - any other status (critical checks such as meaning_not_evidenced, contradicted, an identifier missing from
      the evidence, ...) makes it a failed statement, and the whole table is dropped;
    - a header that is not fully verified (low-overlap rows, or no claim row at all) must also name no SAP
      identifier (the verifier's own extractions) and no SAP release."""
    if not _is_label_row(row):
        return False
    sentences = GroundingService._extract_sentences(row)
    verified = bool(sentences)
    for sentence in sentences:
        found = rows.get(_claim_key(sentence), [])
        verified = verified and bool(found)
        for c in found:
            if c.get("status") in _HEADER_KEPT_STATUSES:
                continue
            if c.get("status") != "unsupported" or c.get("unsupported_technical_ids") or c.get("technical_checks"):
                return False
            verified = False
    return verified or not (
        GroundingService._extract_technical_identifiers(row) or extract_identifiers(row) or extract_releases(row)
    )


def trim_answer(answer: str, verification: Dict[str, Any]) -> Tuple[str, bool]:
    """(the answer reduced to its kept sentences, whether a verified statement was removed).

    Kept: sentences whose claim is supported, qualified or a clarification, matched the way `verify_answer`
    extracted them (evidence markers stay attached). A sentence that is not a kept claim, or has no claim row, is
    dropped and its text never appears; a line that carries an unsupported claim is never kept whole. Markdown
    structure is kept only where it stays valid, otherwise the whole block is dropped:
    - paragraph and list lines keep their kept sentences and their list marker;
    - a table is kept with its header and delimiter rows when at least one data row is kept; a row is kept whole
      or not at all; the header must be verified column labels (`_header_is_labels`: no failed claim, no
      unverified SAP identifier or release) or itself kept, else the whole table is dropped;
    - a fenced code block is kept whole only when it is closed and every non-blank line in it is kept whole;
    - a heading is kept when kept content follows it before the next heading of the same or a higher level;
    - horizontal rules are dropped.
    Kept lines keep the original line break between them: a single newline where the original had no blank line
    (tight lists and tables stay tight), a blank line otherwise."""
    keep = _keep_map(verification)
    claim_rows = _claim_rows(verification)
    raw = [line.rstrip() for line in (answer or "").split("\n")]
    # Per line, so the original line breaks survive (verify_answer prepares the whole text at once).
    prepared = [GroundingService._attach_trailing_markers(line).rstrip() for line in raw]
    emitted: Dict[int, str] = {}
    headings: List[Tuple[int, int]] = []  # (line index, level)
    total = kept = 0  # verified sentences seen / published

    i, n = 0, len(raw)
    while i < n:
        text = raw[i].strip()
        fence = _FENCE.match(text)
        if fence:
            closing = re.compile(rf"^{re.escape(fence.group(0)[0])}{{{len(fence.group(0))},}}\s*$")
            end = i + 1
            while end < n and not closing.match(raw[end].strip()):
                end += 1
            body = [k for k in range(i + 1, min(end, n)) if raw[k].strip()]
            count = sum(len(GroundingService._extract_sentences(prepared[k])) for k in body)
            total += count
            if end < n and body and all(_whole_line_kept(prepared[k], keep) for k in body):
                for k in range(i, end + 1):
                    emitted[k] = raw[k]
                kept += count
            i = end + 1
            continue
        if text.startswith("|"):
            end = i
            while end < n and raw[end].strip().startswith("|"):
                end += 1
            rows = list(range(i, end))
            counts = {k: len(GroundingService._extract_sentences(prepared[k])) for k in rows}
            total += sum(counts.values())
            if len(rows) >= 2 and _TABLE_DELIMITER.match(raw[i + 1].strip()):
                header, data = rows[0], rows[2:]
                kept_rows = [k for k in data if _whole_line_kept(prepared[k], keep)]
                if kept_rows and (
                    _header_is_labels(raw[header], claim_rows) or _whole_line_kept(prepared[header], keep)
                ):
                    for k in [header, rows[1]] + kept_rows:
                        emitted[k] = raw[k].strip()
                        kept += counts[k]
            else:  # pipe lines without a delimiter row are not a table: each is kept whole or dropped
                for k in rows:
                    if _whole_line_kept(prepared[k], keep):
                        emitted[k] = raw[k].strip()
                        kept += counts[k]
            i = end
            continue
        heading = _HEADING.match(text)
        if heading:
            headings.append((i, len(heading.group(1))))
        elif text and not _HORIZONTAL_RULE.match(text):
            sentences = GroundingService._extract_sentences(prepared[i])
            chosen = [s for s in sentences if keep.get(_claim_key(s), False)]
            total += len(sentences)
            if chosen:
                prefix = _LIST_PREFIX.match(raw[i])
                emitted[i] = (prefix.group(0).lstrip() if prefix else "") + " ".join(chosen)
                kept += len(chosen)
        i += 1

    content = sorted(emitted)
    for position, (index, level) in enumerate(headings):
        limit = next((h for h, other in headings[position + 1:] if other <= level), n)
        if any(index < k < limit for k in content):
            emitted[index] = raw[index].strip()

    out: List[str] = []
    order = sorted(emitted)
    for position, index in enumerate(order):
        if position:
            gap = range(order[position - 1] + 1, index)
            out.append("\n\n" if any(not raw[k].strip() for k in gap) else "\n")
        out.append(emitted[index])
    return "".join(out), kept < total


def kept_sentences(answer: str, verification: Dict[str, Any]) -> str:
    """The answer reduced to its kept sentences, Markdown structure preserved where safe (see `trim_answer`)."""
    return trim_answer(answer, verification)[0]


def gap_note(unanswered: List[str], *, single_part: bool = False, removed: bool = True) -> str:
    """The note of a partial answer; it never repeats a dropped sentence:
    - a multi-part question: names its unanswered parts (trailing punctuation dropped, so a part ending in "." does
      not end the list with "..");
    - a single-part question with its part unanswered, or no nameable part: the generic line;
    - no part unanswered: statements that could not be verified were removed (`removed`), or, when nothing was
      removed, the answer could not be fully confirmed.
    Only parts the user wrote may be passed (never synthetic retrieval aspects)."""
    if unanswered:
        parts = [p.strip().rstrip(" .;:,") for p in unanswered]
        parts = [p for p in parts if p]
        if parts and not single_part:
            return PARTIAL_GAP_NOTE.format(parts="; ".join(parts))
        return PARTIAL_GAP_NOTE_GENERIC
    return PARTIAL_REMOVED_NOTE if removed else PARTIAL_UNCONFIRMED_NOTE


def build_partial_answer(
    answer: str, verification: Dict[str, Any], unanswered: List[str], *,
    single_part: bool = False, already_removed: bool = False,
) -> str:
    """The trimmed answer (`trim_answer`) followed by the gap note. Invariant: a partial answer always keeps at
    least one sentence; when nothing is kept the result is "" (never a note-only reply) and the caller abstains.
    already_removed: statements were removed by an earlier trim of the same answer."""
    body, removed = trim_answer(answer, verification)
    if not body.strip():
        return ""
    return f"{body}\n\n{gap_note(unanswered, single_part=single_part, removed=already_removed or removed)}"
