"""Review-then-edit changes to an RFP the user uploaded.

The uploaded document (structured Markdown) is reviewed first: deterministic checks for duplicates, reused
requirement IDs, empty sections, placeholders and unfinished sentences, then a model review of the whole document
in parts. The findings and the user's request drive a plan of exact edits, which is applied to the document itself,
so its valid content, structure and order are kept. A plan is refused (and re-planned once) when it changes nothing,
adds numbers that neither the document nor the request contains, drops a requirement ID, or deletes content that is
not a duplicate without the user asking for removals.
"""
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from pydantic import BaseModel, Field, ValidationError

from backend.app.services import document_generator, document_structure, rfp_intent
from backend.app.services.llm_service import generation_context, llm_service

logger = logging.getLogger(__name__)

FINDING_CATEGORIES = ("incomplete", "missing", "duplicate", "contradiction", "error")
REVIEW_WINDOW_CHARS = 40000
MAX_FINDINGS = 60
PLAN_DOCUMENT_CHARS = 150000


class RfpModificationOperation(BaseModel):
    action: str = Field(pattern=r"^(replace|insert_after|delete)$")
    old_text: str = Field(min_length=1, max_length=12000)
    new_text: str = Field(default="", max_length=12000)
    section_hint: str = Field(default="", max_length=300)
    reason: str = Field(default="", max_length=500)
    finding_ids: List[str] = Field(default_factory=list, max_length=20)


class RfpModificationPlan(BaseModel):
    operations: List[RfpModificationOperation] = Field(min_length=1, max_length=80)


class RfpReviewFinding(BaseModel):
    id: str = ""
    category: str = Field(pattern=r"^(incomplete|missing|duplicate|contradiction|error)$")
    section: str = Field(default="", max_length=300)
    quote: str = Field(default="", max_length=2000)
    issue: str = Field(min_length=1, max_length=1000)
    suggestion: str = Field(default="", max_length=1000)
    source: str = "review"


def is_rfp_modification_request(query: str, attachments: Iterable[Dict[str, Any]]) -> bool:
    """An instruction to change an attached Word or PDF RFP (rfp_intent holds the shared wording rule)."""
    return bool(any(str(item.get("file_type") or "").lower() in {"docx", "pdf"} for item in (attachments or []))
                and rfp_intent.is_rfp_change_request(query))


class RfpModificationError(ValueError):
    """A planned edit could not be placed in the document, or the plan breaks a modification rule."""


def _parse_json(raw: str) -> Dict[str, Any]:
    cleaned = (raw or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I)
    value = json.loads(cleaned)
    if not isinstance(value, dict):
        raise ValueError("Modification plan must be a JSON object")
    return value


_HEADING = re.compile(r"^(#{1,6})\s+(.*)$", re.M)
_LINE_KIND = re.compile(r"^\s*(?:[-+*]\s|\d{1,9}[.)]\s|\|)")


# ---- review ------------------------------------------------------------------------------------------------------

REQUIREMENT_ID = re.compile(r"\b[A-Z][A-Z0-9]{0,9}(?:[-_][A-Z0-9]{1,10})*[-_]\d{1,5}(?:\.\d{1,4})*\b")
_PLACEHOLDER = re.compile(r"\b(?:TBD|TBC|TODO|to be (?:defined|determined|confirmed|added|completed))\b|"
                          r"\[(?:insert|add|tbd|placeholder)[^\]]*\]|\?\?\?|\bX{3,}\b|lorem ipsum", re.I)
_DANGLING = re.compile(r"(?:,|\b(?:and|or|the|a|an|of|to|for|with|in|on|by|including|such as|e\.g\.))\s*$", re.I)
_MARKER = re.compile(r"^\s*(?:[-+*]|\d{1,9}[.)]|\d{1,9}\\\.)\s+")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*_`\\]", "", text)).strip().lower()


def _cells(line: str) -> List[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_separator(line: str) -> bool:
    return bool(re.fullmatch(r"\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?", line.strip()))


def _section_of(document: str, position: int) -> str:
    heading = ""
    for match in _HEADING.finditer(document, 0, position + 1):
        heading = match.group(2).strip()
    return heading[:300]


def deterministic_findings(document: str) -> List[RfpReviewFinding]:
    """Problems found by rule rather than by the model: repeated text, a requirement ID used for two different
    requirements, sections with no content, placeholder text and sentences that stop mid-way."""
    findings: List[RfpReviewFinding] = []
    lines: List[Tuple[int, str]] = []
    offset = 0
    for line in document.split("\n"):
        lines.append((offset, line))
        offset += len(line) + 1

    seen: Dict[str, str] = {}
    ids: Dict[str, str] = {}
    duplicates = contradictions = 0
    for position, line in lines:
        stripped = line.strip()
        if not stripped or _HEADING.match(stripped) or _is_separator(stripped):
            continue
        if stripped.startswith("|"):
            cells = _cells(stripped)
            content = [cell for cell in cells if not REQUIREMENT_ID.fullmatch(cell)]
            key = _norm(" | ".join(content))
            first = cells[0] if cells else ""
            if REQUIREMENT_ID.fullmatch(first):
                if first in ids and ids[first] != key and contradictions < 15:
                    contradictions += 1
                    findings.append(RfpReviewFinding(
                        category="contradiction", section=_section_of(document, position), quote=stripped[:2000],
                        issue=f"Requirement ID {first} is used for two different requirements.", source="check"))
                ids.setdefault(first, key)
        else:
            key = _norm(_MARKER.sub("", stripped))
        if len(key) < 25:
            continue
        if key in seen and duplicates < 15:
            duplicates += 1
            findings.append(RfpReviewFinding(
                category="duplicate", section=_section_of(document, position), quote=stripped[:2000],
                issue="This text repeats content that already appears earlier in the document.", source="check"))
        seen.setdefault(key, stripped)

    headings = list(_HEADING.finditer(document))
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(document)
        body = document[heading.end():end].strip()
        deeper = index + 1 < len(headings) and len(headings[index + 1].group(1)) > len(heading.group(1))
        if not body and not deeper:
            findings.append(RfpReviewFinding(
                category="incomplete", section=heading.group(2).strip()[:300], quote=heading.group(0)[:2000],
                issue="This section has no content.", source="check"))

    placeholders = unfinished = 0
    for position, line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("|") or _HEADING.match(stripped):
            continue
        if _PLACEHOLDER.search(stripped) and placeholders < 15:
            placeholders += 1
            findings.append(RfpReviewFinding(
                category="incomplete", section=_section_of(document, position), quote=stripped[:2000],
                issue="This text is a placeholder rather than a requirement.", source="check"))
        elif len(stripped) > 30 and _DANGLING.search(stripped.rstrip("\\")) and unfinished < 15:
            unfinished += 1
            findings.append(RfpReviewFinding(
                category="incomplete", section=_section_of(document, position), quote=stripped[:2000],
                issue="This sentence stops before it is finished.", source="check"))
    return _actionable(document, findings)


def _actionable(document: str, findings: List[RfpReviewFinding]) -> List[RfpReviewFinding]:
    """The findings the user can act on. The Customer Requirements Baseline of a generated RFP reproduces the
    customer's documents in their own wording (a title heading followed by same-level headings, no acceptance
    criteria per statement); a finding about text found only there, other than a repetition or contradiction, asks
    for a change the modification rules refuse (`_check_baseline`), so it is not reported."""
    span = _section_span(document, BASELINE_HEADING)
    if not span:
        return findings
    inside = document[span[0]:span[1]]
    outside = document[:span[0]] + document[span[1]:]
    return [finding for finding in findings
            if finding.category in {"duplicate", "contradiction"} or not finding.quote
            or not _found_in(inside, finding.quote) or _found_in(outside, finding.quote)]


def review_windows(document: str, limit: int = REVIEW_WINDOW_CHARS) -> List[str]:
    """The whole document in consecutive parts of at most `limit` characters, cut at headings (or, inside a very
    long section, at paragraph breaks), so every part of the document is reviewed."""
    starts = [0] + [m.start() for m in re.finditer(r"^#{1,3}\s", document, re.M) if m.start() > 0]
    sections = [document[a:b] for a, b in zip(starts, starts[1:] + [len(document)])]
    pieces: List[str] = []
    for section in sections:
        while len(section) > limit:
            cut = section.rfind("\n\n", 0, limit)
            cut = cut if cut > limit // 4 else limit
            pieces.append(section[:cut])
            section = section[cut:]
        pieces.append(section)
    windows: List[str] = []
    for piece in pieces:
        if windows and len(windows[-1]) + len(piece) <= limit:
            windows[-1] += piece
        else:
            windows.append(piece)
    return [window for window in windows if window.strip()]


def _found_in(document: str, quote: str) -> bool:
    return bool(quote) and (quote in document or _norm(quote) in _norm(document))


def _review_window(window: str, number: int, total: int, outline: str, request: str) -> List[Dict[str, Any]]:
    prompt = (
        f"Review part {number} of {total} of an existing RFP that the user uploaded and wants corrected. Report the "
        "problems in this part, so that they can be fixed in the document itself:\n"
        "- incomplete: a section or requirement without enough detail for a vendor to respond to it, a requirement "
        "without acceptance criteria, placeholder text, or a sentence that stops mid-way;\n"
        "- missing: content that this RFP's own scope and the user's request call for and the document lacks (judge "
        "from the document, not from a template; say which section it belongs in);\n"
        "- duplicate: content that repeats other content;\n"
        "- contradiction: statements that cannot both hold, also against the outline of the other parts;\n"
        "- error: wrong or inconsistent numbering, requirement IDs, references or terminology.\n"
        "quote: copy the exact text from this part that shows the problem (at most 300 characters); leave it empty "
        "only for missing content. suggestion: how to fix it using only information that is in the document or the "
        "request; where a value is unknown, say it must be confirmed by the customer. Do not report style "
        "preferences. Report at most 25 findings.\n"
        "Return JSON only: {\"findings\":[{\"category\":\"incomplete\",\"section\":\"heading\",\"quote\":\"exact "
        "text\",\"issue\":\"what is wrong\",\"suggestion\":\"how to fix it\"}]}\n\n"
        f"User request:\n{request[:4000]}\n\nOutline of the whole document:\n{outline[:8000]}\n\n"
        f"Part {number} of {total}:\n{window}"
    )
    with generation_context(0, {}):
        raw = llm_service.generate_completion(
            prompt, system_prompt="You are a meticulous RFP reviewer. Return valid JSON only.")
    findings = _parse_json(raw).get("findings") or []
    if not isinstance(findings, list):
        raise ValueError("findings must be a list")
    return [item for item in findings if isinstance(item, dict)]


def review_rfp(document: str, request: str) -> List[RfpReviewFinding]:
    """Findings for the whole document: the rule-based checks, then a model review of every part. A finding that
    quotes text the document does not contain is dropped."""
    findings = deterministic_findings(document)
    windows = review_windows(document)
    outline = "\n".join(match.group(0) for match in _HEADING.finditer(document))
    for number, window in enumerate(windows, 1):
        try:
            raw_findings = _review_window(window, number, len(windows), outline, request)
        except (ValueError, ValidationError) as exc:  # one more attempt for an unreadable reply
            logger.info("RFP review reply for part %s was unreadable (%s); retrying", number, type(exc).__name__)
            raw_findings = _review_window(window, number, len(windows), outline, request)
        for item in raw_findings[:25]:
            try:
                finding = RfpReviewFinding.model_validate({**item, "source": "review"})
            except ValidationError:
                continue
            if finding.quote and not _found_in(document, finding.quote):
                if finding.category != "missing":
                    continue
                finding.quote = ""
            findings.append(finding)
    findings = _actionable(document, findings)
    unique: List[RfpReviewFinding] = []
    keys = set()
    for finding in findings:
        key = (finding.category, _norm(finding.quote), _norm(finding.issue) if not finding.quote else "")
        if key in keys:
            continue
        keys.add(key)
        unique.append(finding)
    for index, finding in enumerate(unique[:MAX_FINDINGS], 1):
        finding.id = f"F{index}"
    return unique[:MAX_FINDINGS]


# ---- plan --------------------------------------------------------------------------------------------------------

def _plan_prompt(document_text: str, request: str, feedback: str, listed: List[Dict[str, Any]],
                 part: Optional[Tuple[int, int]] = None) -> str:
    return (
        "Revise an existing RFP that the user uploaded, by editing the document itself. Carry out the user's "
        "request. The review findings below cover the whole document: fix every finding the request covers (a "
        "request to correct, complete, improve, review or clean up the RFP covers all findings of those kinds). Keep "
        "every valid sentence, heading, table, requirement, requirement ID and value that the request and findings "
        "do not concern, in its place.\n"
        "Use only information that is in the document or the user's request. Where a requirement needs a value that "
        "neither gives (a target, date, volume, threshold, owner or name), do not guess it: write an open item in "
        "the form '**Open item:** <what the customer must confirm>' (in a table cell: 'Open item: ...'). Never add a "
        "number that is not in the document or the request.\n"
        "The document is Markdown: '#' lines are headings (more '#' = deeper level), '- ' and '1. ' lines are list "
        "items, '|' lines are table rows, '**' marks bold text. Keep that structure, the numbering scheme and the "
        "requirement ID format; give a new requirement the next free ID in its series.\n"
        "Return valid JSON only with operations. Use replace for replacing exact text, delete for deleting exact text, "
        "and insert_after for adding text immediately after exact existing text.\n"
        "Every old_text must be copied character for character from the existing document and must occur there only "
        "once: include enough surrounding words to make it unique. new_text is the new content in the same Markdown "
        "conventions as its surroundings.\n"
        "To change an existing value, replace it; never add a second copy of a value or section that already exists. "
        "To add a list item or table row, insert_after the complete preceding item or row line and write the new line "
        "with the same marker or the same number of '|' cells. To add a section, insert_after the last line of the "
        "preceding section and start new_text with a heading of the same level as its sibling sections. To remove a "
        "duplicate, delete the later copy as a complete line and keep the first. To resolve a contradiction, keep the "
        "statement the request or the rest of the document supports, or replace both with an open item when neither "
        "is supported. Put the heading of the affected section in section_hint, one short sentence saying what "
        "changed and why in reason, and the ids of the findings it fixes in finding_ids.\n"
        "Do not rewrite an entire section unless the user asks to replace that section. Do not summarize, reformat "
        "or remove valid content.\n"
        "The text already in the document is the customer's approved content: keep its wording, and improve it only "
        "where it is unclear, incomplete or wrong, keeping its meaning. Content you add that neither the document nor "
        "the request states (a recommended practice, an added criterion or clause) starts with '**Recommendation:**' "
        "(in a table cell: 'Recommendation: ...'); an assumption you have to make starts with '**Assumption:**'. "
        "Text under the 'Customer Requirements Baseline' heading reproduces the customer's own documents: never "
        "replace or delete it unless the request names it or it repeats or contradicts itself; to complete it, "
        "insert an open item or recommendation after it.\n"
        "JSON shape: {\"operations\":[{\"action\":\"replace\",\"section_hint\":\"Scope\",\"old_text\":\"exact text\","
        "\"new_text\":\"replacement text\",\"reason\":\"why\",\"finding_ids\":[\"F1\"]}]}\n\n"
        + (f"This is part {part[0]} of {part[1]} of a long document. Plan the edits for this part only; every "
           "old_text is copied from this part. Return {\"operations\":[]} if this part needs no change.\n\n"
           if part else "")
        + (f"Your previous plan could not be applied: {feedback[:1000]}\nReturn a corrected plan.\n\n" if feedback else "")
        + f"Requested changes:\n{request[:12000]}\n\n"
        + f"Review findings:\n{json.dumps(listed, ensure_ascii=False)[:30000]}\n\n"
        + f"Existing document:\n{document_text}"
    )


def _ask_for_operations(prompt: str) -> List[Dict[str, Any]]:
    with generation_context(0, {}):
        raw = llm_service.generate_completion(
            prompt,
            system_prompt="You are a precise document modification engine. Return valid JSON only.",
        )
    operations = _parse_json(raw).get("operations")
    if not isinstance(operations, list):
        raise ValueError("operations must be a list")
    return operations


def _findings_in(window: str, findings: Sequence[RfpReviewFinding], first: bool) -> List[RfpReviewFinding]:
    """The findings about one part of the document: those quoting it, and missing content of its sections (or of no
    section the document has, which goes with the first part)."""
    headings = {match.group(2).strip().lower() for match in _HEADING.finditer(window)}
    chosen = []
    for finding in findings:
        if finding.quote:
            if _found_in(window, finding.quote):
                chosen.append(finding)
        elif any(finding.section.lower() and finding.section.lower() in heading for heading in headings) \
                or (first and not finding.section):
            chosen.append(finding)
    return chosen


def plan_modifications(original_text: str, request: str, feedback: str = "",
                       findings: Optional[Sequence[RfpReviewFinding]] = None) -> RfpModificationPlan:
    """Ask the model for exact edits to the Markdown document that carry out the request and fix the review
    findings it covers. A document longer than PLAN_DOCUMENT_CHARS is planned part by part, so an edit anywhere in it
    can be made. The plan is checked by applying it to the whole document, so a plan that cannot be placed exactly
    or breaks a modification rule is refused here (the refused plan travels with the error)."""
    findings = list(findings or [])
    if len(original_text) <= PLAN_DOCUMENT_CHARS:
        listed = [finding.model_dump(exclude={"source"}) for finding in findings]
        plan = RfpModificationPlan.model_validate({"operations": _ask_for_operations(
            _plan_prompt(original_text, request, feedback, listed))})
    else:
        windows = review_windows(original_text, PLAN_DOCUMENT_CHARS)
        operations: List[RfpModificationOperation] = []
        for number, window in enumerate(windows, 1):
            listed = [finding.model_dump(exclude={"source"})
                      for finding in _findings_in(window, findings, number == 1)]
            operations.extend(RfpModificationOperation.model_validate(item) for item in _ask_for_operations(
                _plan_prompt(window, request, feedback, listed, part=(number, len(windows)))))
        if not operations:
            raise RfpModificationError("The plan does not change the document. Make the requested changes.")
        plan = RfpModificationPlan.model_construct(operations=operations)
    for operation in plan.operations:
        if operation.action == "delete":
            operation.new_text = ""
    try:
        checked_update(original_text, request, plan, findings)
    except RfpModificationError as exc:
        exc.plan = plan
        raise
    return plan


_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,:]\d+)*")
_REMOVAL = re.compile(r"\b(?:remove|delete|drop|eliminate|strike|de-?duplicate|duplicat\w*|contradict\w*|"
                      r"clean\s+up|consolidate|repeat\w*|redundan\w*)\b", re.I)


def _numbers(text: str) -> set:
    return {value.replace(",", "") for value in _NUMBER.findall(text)}


def _added_numbers(text: str) -> set:
    """Numbers stated in added text, other than requirement IDs, list and heading numbering and a lone table cell
    holding a sequence number."""
    kept = []
    for line in text.split("\n"):
        line = REQUIREMENT_ID.sub(" ", line)
        line = re.sub(r"^\s*#{1,6}\s*\d+(?:\.\d+)*\.?\s", " ", line)
        line = _MARKER.sub(" ", line)
        if line.strip().startswith("|"):
            line = " | ".join(cell for cell in _cells(line) if not re.fullmatch(r"\d{1,3}\.?", cell))
        kept.append(line)
    return _numbers("\n".join(kept))


def checked_update(original_text: str, request: str, plan: RfpModificationPlan,
                   findings: Sequence[RfpReviewFinding] = ()) -> str:
    """The document with the plan applied, or RfpModificationError when the plan breaks a modification rule."""
    updated = apply_modifications(original_text, plan)
    if _norm(updated) == _norm(original_text):
        raise RfpModificationError("The plan does not change the document. Make the requested changes.")
    return _check_rules(original_text, updated, request, plan, findings)


def applicable_part(original_text: str, request: str, plan: Optional[RfpModificationPlan],
                    findings: Sequence[RfpReviewFinding] = ()) -> Tuple[List[RfpModificationOperation], List[Tuple[RfpModificationOperation, str]]]:
    """The operations of a refused plan that can be applied together without breaking a rule, in order, and the
    ones that cannot, with the reason. Used when re-planning also failed, so the revised RFP still gets every valid
    change instead of none."""
    kept: List[RfpModificationOperation] = []
    refused: List[Tuple[RfpModificationOperation, str]] = []
    for operation in (plan.operations if plan else []):
        trial = RfpModificationPlan.model_construct(operations=kept + [operation])
        try:
            _check_rules(original_text, apply_modifications(original_text, trial), request, trial, findings)
            kept.append(operation)
        except RfpModificationError as exc:
            refused.append((operation, str(exc)))
    return kept, refused


def _check_rules(original_text: str, updated: str, request: str, plan: RfpModificationPlan,
                 findings: Sequence[RfpReviewFinding]) -> str:
    known = _numbers(original_text) | _numbers(request)
    invented = sorted({number for operation in plan.operations for number in _added_numbers(operation.new_text)}
                      - known)
    if invented:
        raise RfpModificationError(
            "The plan adds numbers that are not in the document or the request: " + ", ".join(invented[:10])
            + ". Do not guess values; write '**Open item:** ...' for the customer to confirm them.")

    by_id = {finding.id: finding for finding in findings}
    _check_baseline(original_text, request, plan, by_id)
    removal_requested = bool(_REMOVAL.search(request))
    redundant_quotes = " ".join(finding.quote for finding in findings
                                if finding.category in {"duplicate", "contradiction"})
    lost = sorted(set(REQUIREMENT_ID.findall(original_text)) - set(REQUIREMENT_ID.findall(updated))
                  - set(REQUIREMENT_ID.findall(request)) - set(REQUIREMENT_ID.findall(redundant_quotes)))
    if lost:
        raise RfpModificationError("The plan removes requirement IDs that must be kept: " + ", ".join(lost[:10])
                                   + ". Change those requirements instead of deleting them.")
    for operation in plan.operations:
        if operation.action != "delete":
            continue
        redundant = any(by_id.get(ref) is not None and by_id[ref].category in {"duplicate", "contradiction"}
                        for ref in operation.finding_ids)
        still_present = len(_norm(operation.old_text)) >= 25 and _norm(operation.old_text) in _norm(updated)
        if not (redundant or still_present or removal_requested):
            raise RfpModificationError(
                f"The plan deletes {operation.old_text[:120]!r}, which is not a duplicate or contradiction and was "
                "not asked to be removed. Keep it or correct it instead.")
    return updated




# The section of a generated RFP that reproduces the customer's documents (rfp_generation_service.BASELINE_TITLE).
BASELINE_HEADING = "Customer Requirements Baseline"
_BASELINE_REQUESTED = re.compile(r"\b(?:baseline|customer requirements?|source documents?)\b", re.I)


def _check_baseline(original_text: str, request: str, plan: RfpModificationPlan,
                    by_id: Dict[str, RfpReviewFinding]) -> None:
    """Refuses a replace or delete inside the Customer Requirements Baseline (the customer's own wording) unless
    the request names the baseline or one of the requirement IDs concerned, or the edit removes a repetition or
    contradiction the review found. Adding text after it (an open item, a recommendation) is always allowed."""
    span = _section_span(original_text, BASELINE_HEADING)
    if not span or _BASELINE_REQUESTED.search(request):
        return
    inside = original_text[span[0]:span[1]]
    outside = original_text[:span[0]] + original_text[span[1]:]
    asked = set(REQUIREMENT_ID.findall(request))
    for operation in plan.operations:
        if operation.action == "insert_after" or not operation.old_text:
            continue
        in_baseline = operation.old_text in inside and (operation.old_text not in outside or
                                                        BASELINE_HEADING.lower() in (operation.section_hint or "").lower())
        if not in_baseline:
            continue
        redundant = any(by_id.get(ref) is not None and by_id[ref].category in {"duplicate", "contradiction"}
                        for ref in operation.finding_ids)
        if redundant or set(REQUIREMENT_ID.findall(operation.old_text)) & asked:
            continue
        raise RfpModificationError(
            f"The plan changes {operation.old_text[:120]!r} in the {BASELINE_HEADING}, which is the customer's own "
            "wording and was not asked to be changed. Keep it; insert an '**Open item:** ...' or "
            "'**Recommendation:** ...' after it instead.")


def _section_span(document: str, hint: str) -> Optional[Tuple[int, int]]:
    """Start and end of the section whose heading contains `hint` (up to the next heading of the same or a higher
    level), or None if no single heading matches."""
    hint = re.sub(r"\s+", " ", (hint or "").strip().lower().lstrip("#").strip())
    if not hint:
        return None
    headings = list(_HEADING.finditer(document))
    matches = [h for h in headings if hint in re.sub(r"\s+", " ", h.group(2).lower())]
    if len(matches) != 1:
        return None
    heading = matches[0]
    level = len(heading.group(1))
    following = [h for h in headings if h.start() > heading.start() and len(h.group(1)) <= level]
    return heading.start(), following[0].start() if following else len(document)


_LOOSE_CHARS = {"-": "\\\\?[-\u2010-\u2014]", "\u2013": "[-\u2010-\u2014]", "\u2014": "[-\u2010-\u2014]",
                "'": "['\u2018\u2019]", "\u2018": "['\u2018\u2019]", "\u2019": "['\u2018\u2019]",
                '"': '["\u201c\u201d]', "\u201c": '["\u201c\u201d]', "\u201d": '["\u201c\u201d]'}


def _loose_pattern(text: str) -> str:
    """`text` as a pattern that tolerates what a copied quote typically loses: the line breaks and spacing between
    words, typographic dashes and quotes, and the backslashes that escape Markdown characters."""
    def char(c: str) -> str:
        if c in _LOOSE_CHARS:
            return _LOOSE_CHARS[c]
        return ("\\\\?" + re.escape(c)) if c in "*_[]()#+.!|>`~-" else re.escape(c)
    return r"\s+".join("".join(char(c) for c in token.replace("\\", "")) for token in text.split())


def _locate(document: str, operation: RfpModificationOperation) -> int:
    """The one position the operation applies to. Text found more than once is resolved by the operation's
    section; otherwise the edit is refused rather than applied in the wrong place or everywhere. Text the model
    copied with different spacing, dashes, quotes or Markdown escapes is found by its words, in the same way; the
    operation then names the document's own text, so every later check compares the text actually changed."""
    positions = [match.start() for match in re.finditer(re.escape(operation.old_text), document)]
    if not positions and operation.old_text.strip():
        loose = {match.start(): match.group() for match in re.finditer(_loose_pattern(operation.old_text), document)}
        span = _section_span(document, operation.section_hint) if len(loose) > 1 else None
        found = [position for position in loose if len(loose) == 1 or (span and span[0] <= position < span[1])]
        if len(found) == 1:
            operation.old_text = loose[found[0]]
            return found[0]
    if not positions:
        message = ("An insertion position did not match the existing document." if operation.action == "insert_after"
                   else "A modification operation did not match the existing document.")
        raise RfpModificationError(f"{message} Text not found: {operation.old_text[:200]!r}")
    if len(positions) == 1:
        return positions[0]
    span = _section_span(document, operation.section_hint)
    inside = [position for position in positions if span and span[0] <= position < span[1]]
    if len(inside) == 1:
        return inside[0]
    raise RfpModificationError(f"The text {operation.old_text[:200]!r} occurs {len(positions)} times; "
                               "include more surrounding words so it is unique.")


def _line_bounds(document: str, start: int, end: int) -> Tuple[bool, bool]:
    """Whether [start, end) begins at the start of a line and ends at the end of a line."""
    at_start = start == 0 or document[start - 1] == "\n"
    at_end = end == len(document) or document[end] == "\n" or document[end:end + 2] == "\\\n"
    return at_start, at_end


def apply_modifications(original_text: str, plan: RfpModificationPlan) -> str:
    """Apply the operations in order, each exactly once. Whole-line deletions take their line break with them, so
    a removed table row or list item leaves no gap; text inserted after a whole line becomes its own block (or the
    next item or row of the same list or table)."""
    updated = original_text
    for operation in plan.operations:
        start = _locate(updated, operation)
        end = start + len(operation.old_text)
        if operation.action == "replace":
            updated = updated[:start] + operation.new_text + updated[end:]
        elif operation.action == "delete":
            at_start, at_end = _line_bounds(updated, start, end)
            if at_start and at_end and end < len(updated):
                end += 2 if updated[end] == "\\" else 1  # the line's break (hard break included) goes too
            updated = updated[:start] + updated[end:]
        elif operation.action == "insert_after":
            addition = operation.new_text.strip("\n")
            if not addition:
                continue
            _at_start, at_end = _line_bounds(updated, start, end)
            if not at_end and (_LINE_KIND.match(addition) or _HEADING.match(addition)):
                # A list item, table row or heading is its own line: placed after the line it follows, never joined
                # into it (which concatenated list items).
                end = updated.find("\n", end)
                end = len(updated) if end < 0 else end
                at_end = True
            if not at_end:
                updated = updated[:end] + " " + addition + updated[end:]  # inside a paragraph
                continue
            line = updated[updated.rfind("\n", 0, start) + 1:end]
            same_block = bool(_LINE_KIND.match(line)) and bool(_LINE_KIND.match(addition)) \
                and line.lstrip().startswith("|") == addition.lstrip().startswith("|")
            updated = updated[:end] + ("\n" if same_block else "\n\n") + addition + updated[end:]
    # A hard break left at the end of a paragraph (its next line was deleted) would print a backslash.
    updated = re.sub(r"(?<!\\)\\(?=\n\n|\s*$)", "", updated)
    return re.sub(r"\n{3,}", "\n\n", updated).strip()


# ---- synchronization of changed requirement values ---------------------------------------------------------------
#
# A generated RFP states each customer value several times: its requirement line, the scope summary, the executive
# summary, the traceability matrix and the Customer Requirements Baseline. The plan edits text where the model chose;
# every other copy of a value it changed is brought up to date here, so the document never states the old and the new
# value of one requirement. A copy is a line about the same requirement (it shares a topic word with the edited text);
# the same figure stated for another requirement is left alone. Headings are never changed, and the result is kept
# only when headings and requirement IDs are unchanged.

# A requirement line of a generated RFP: "- **REQ-X – Label (status):** value *details*".
_REQ_LINE = re.compile(r"^(\s*[-*]\s+\*\*)(REQ-[A-Z0-9]+(?:-[A-Z0-9]+)*)( [\u2013-] )(.+?)( \()([^()]*)(\):\*\*\s*)(.*)$")
_ANY_ID = re.compile(r"\b(?:REQ|SR|SRC|PR|AC|OBJ|DEL|ACC)-[A-Z0-9]+(?:-[A-Z0-9]+)*\b")
_LABEL_BULLET = re.compile(r"^\s*[-*]\s+\*\*[^*\n]{1,120}?:\*\*\s")
# Tokens that are not part of a value: emphasis or detail markers, labels, table borders, headings, requirement IDs.
_UNSAFE_TOKEN = re.compile(r"\*|\||[\u2013]|^#|:$|\b(?:REQ|SR|SRC|PR|AC)-")
_GENERIC_WORDS = {"customer", "approved", "requirement", "requirements", "source", "questionnaire", "response",
                  "section", "vendor", "document", "uploaded", "required", "clarification", "recorded", "confirmed",
                  "stated", "selected", "which", "their", "there", "these", "those", "shall", "must", "should",
                  "with", "from", "that", "this", "will", "have", "each", "every", "other", "into", "than"}
_OPEN_STATUSES = ("clarification required", "recorded, not confirmed by the customer", "deferred",
                  "requested RFP topic; vendors propose the specific requirements")
_SIZING_PAIR = {"REQ-DAILY-USAGE-EVENTS", "REQ-PEAK-EVENT-THROUGHPUT"}


def _stems(text: str) -> set:
    return {word[:6] for word in re.findall(r"[a-z]{4,}", (text or "").lower()) if word not in _GENERIC_WORDS}


def _distinctive(phrase: str, tokens: Sequence[str]) -> bool:
    """A changed value that identifies itself: a figure such as 99.9% or 2,000,000, or two or more words."""
    if any(re.search(r"\d", token) and re.search(r"%|\d[.,]\d|\d{3}", token) for token in tokens):
        return True
    return len(tokens) >= 2 and len(phrase) >= 8 and bool(re.search(r"[A-Za-z]{3}", phrase))


def _value_changes(operation: RfpModificationOperation) -> List[Tuple[str, str, set]]:
    """The values a replace operation changed, as (old phrase, new phrase, topic words of the edited text): each
    changed run of words, with as many unchanged neighbouring words as make it identify itself."""
    import difflib

    old_spans = [(m.start(), m.end()) for m in re.finditer(r"\S+", operation.old_text)]
    new_spans = [(m.start(), m.end()) for m in re.finditer(r"\S+", operation.new_text)]
    old_tokens = [operation.old_text[a:b] for a, b in old_spans]
    new_tokens = [operation.new_text[a:b] for a, b in new_spans]
    matcher = difflib.SequenceMatcher(None, old_tokens, new_tokens, autojunk=False)
    if not old_tokens or not new_tokens or matcher.ratio() < 0.5:
        return []  # a rewrite rather than a changed value: nothing to carry over
    topic = _stems(operation.old_text)
    changes = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        while not _distinctive(" ".join(old_tokens[i1:i2]), old_tokens[i1:i2]):
            right = i2 < len(old_tokens) and j2 < len(new_tokens) and old_tokens[i2] == new_tokens[j2] \
                and not _UNSAFE_TOKEN.search(old_tokens[i2])
            left = i1 > 0 and j1 > 0 and old_tokens[i1 - 1] == new_tokens[j1 - 1] \
                and not _UNSAFE_TOKEN.search(old_tokens[i1 - 1])
            if right:
                i2, j2 = i2 + 1, j2 + 1
            elif left:
                i1, j1 = i1 - 1, j1 - 1
            else:
                break
        if i1 == i2 or not _distinctive(" ".join(old_tokens[i1:i2]), old_tokens[i1:i2]):
            continue
        if any(_UNSAFE_TOKEN.search(token) for token in old_tokens[i1:i2] + new_tokens[j1:j2]):
            continue  # never a requirement ID, a label, a table border or a heading
        old = operation.old_text[old_spans[i1][0]:old_spans[i2 - 1][1]]
        new = operation.new_text[new_spans[j1][0]:new_spans[j2 - 1][1]] if j2 > j1 else ""
        while old[-1:] in ",;." and old[-1:] == new[-1:]:
            old, new = old[:-1], new[:-1]  # list or sentence punctuation belongs to the context
        if old and old != new:
            changes.append((old, new, topic))
    return changes


def _topic_text(line: str) -> str:
    """The words that say which requirement a line is about: a table row's ID and requirement cells, and never the
    RFP section a value is filed under ("(section: Performance and Availability)")."""
    if line.strip().startswith("|"):
        line = " ".join(_cells(line)[:2])
    return re.sub(r"\(section:[^)]*\)", " ", line)


def _replace_value(line: str, old: str, new: str) -> str:
    pattern = r"(?<![\w.])" + re.escape(old) + r"(?![\w%]|\.\d)"
    return re.sub(pattern, lambda _match: new, line)


def _req_values(document: str) -> Dict[str, Tuple[str, str]]:
    """Requirement ID -> (status, value without its details) of every requirement line."""
    found = {}
    for line in document.split("\n"):
        match = _REQ_LINE.match(line)
        if match:
            found.setdefault(match[2], (match[6], re.split(r"\s+\*(?=\S)", match[8], 1)[0].strip()))
    return found


def _refresh_requirement(line: str, sizing_changed: bool) -> str:
    """A requirement line whose value was updated: approved, with its provenance updated and without the details
    that described the old value (quoted source text, sizing check, clarification)."""
    match = _REQ_LINE.match(line)
    value, *details = re.split(r"\s+(?=\*(?:Source|Clarification needed|Sizing check):)", match[8])
    kept = [detail for detail in details if not detail.startswith(("*Source:", "*Clarification needed:"))
            and not (sizing_changed and detail.startswith("*Sizing check:"))]
    status = "customer-approved" if match[6] in _OPEN_STATUSES else match[6]
    return (f"{match[1]}{match[2]}{match[3]}{match[4]}{match[5]}{status}{match[7]}{value.rstrip()} "
            + " ".join(["*Source: updated at the customer's request.*", *kept])).rstrip()


# ---- list values (integrations, compliance standards, deliverables, objectives, ...) -----------------------------

_LIST_SEPARATOR = r"(?:\s*[,;]\s*(?:and\s+)?|\s+and\s+)"


def _labelled_value(text: str) -> Optional[Tuple[str, str]]:
    """(label, value) of a requirement line or a labelled bullet ("- **Integrations:** A, B"), without details."""
    text = (text or "").strip()
    match = _REQ_LINE.match(text)
    if match:
        return match[4], re.split(r"\s+\*(?=\S)", match[8], 1)[0].strip()
    bullet = re.match(r"^\s*[-*]\s+\*\*([^*\n]{1,120}?):\*\*\s+(.*)$", text)
    return (bullet[1], bullet[2].strip()) if bullet and "\n" not in text else None


def _list_items(value: str) -> List[str]:
    """The items of a list value as an RFP prints it ("A, B, C" or "A; B"); commas inside parentheses stay."""
    return [item.strip() for item in re.split(r"\s*;\s+|,\s+(?![^()]*\))", value.rstrip(". ")) if item.strip()]


def _list_change(operation: RfpModificationOperation) -> Optional[Dict[str, Any]]:
    """The items a replace operation added, removed or replaced in a list value, or None when the operation does
    not change the items of a list (a single value is synchronized as a changed phrase instead)."""
    import difflib

    old, new = _labelled_value(operation.old_text), _labelled_value(operation.new_text)
    if not old or not new or _norm(old[0]) != _norm(new[0]):
        return None
    old_items, new_items = _list_items(old[1]), _list_items(new[1])
    if max(len(old_items), len(new_items)) < 2 or [_norm(i) for i in old_items] == [_norm(i) for i in new_items]:
        return None
    replaced, added, removed = [], [], []
    matcher = difflib.SequenceMatcher(None, [_norm(i) for i in old_items], [_norm(i) for i in new_items], autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        pairs = min(i2 - i1, j2 - j1) if tag == "replace" else 0
        replaced.extend(zip(old_items[i1:i1 + pairs], new_items[j1:j1 + pairs]))
        removed.extend(old_items[i1 + pairs:i2])
        added.extend(new_items[j1 + pairs:j2])
    return {"label": old[0], "old": old_items, "new": new_items, "replaced": replaced, "added": added,
            "removed": removed, "topic": _stems(old[0]) | _stems(" ".join(old_items)), "label_topic": _stems(old[0])}


def _join_items(items: Sequence[str], separator: str, conjunction: bool) -> str:
    if len(items) == 1:
        return items[0]
    if not conjunction:
        return separator.join(items)
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return separator.join(items[:-1]) + f"{separator.rstrip()} and " + items[-1]


def _rebuild_list(line: str, change: Dict[str, Any]) -> str:
    """The line with its copy of the list updated in the line's own style: the customer's separators and "and" are
    kept, an item replaced in place, an added item placed where the new value has it, nothing repeated."""
    norms = lambda items: [_norm(item) for item in items]  # noqa: E731
    line_norm = _norm(line)
    gone = [old for old, _new in change["replaced"]] + change["removed"]
    if all(_norm(item) in line_norm for item in change["new"]) and not any(
            re.search(r"(?<![\w/])" + re.escape(item) + r"(?![\w/])", line, re.I) for item in gone):
        return line  # already the new list
    alternatives = "|".join(re.escape(item) for item in sorted(change["old"], key=len, reverse=True))
    item_re = re.compile(rf"(?<![\w/])(?:{alternatives})(?![\w/])", re.I)
    run_re = re.compile(rf"(?<![\w/])(?:{alternatives})(?:{_LIST_SEPARATOR}(?:{alternatives}))*(?![\w/])", re.I)
    runs = list(run_re.finditer(line))
    if not runs:
        return line
    run = max(runs, key=lambda match: len(item_re.findall(match.group(0))))
    spans = [(run.start() + m.start(), run.start() + m.end()) for m in item_re.finditer(run.group(0))]
    present = [line[start:end] for start, end in spans]
    if len(present) < 2 and not (change["replaced"] and change["label_topic"] & _stems(_topic_text(line))):
        return line  # one item alone in a sentence: only a replacement of it is certain
    separators = [line[spans[i][1]:spans[i + 1][0]] for i in range(len(spans) - 1)]
    replaced = {_norm(old): new for old, new in change["replaced"]}
    removed = set(norms(change["removed"]))
    result: List[str] = []
    for text in present:
        text = replaced.get(_norm(text), text)
        if _norm(text) in removed or (_norm(text) in norms(result)):
            continue
        result.append(text)
    if len(present) >= 2 and set(norms(present)) >= set(norms(change["old"])):
        # Added only where the whole list is stated: a sentence naming some of the items says something else.
        order = norms(change["new"])
        for item in change["added"]:
            if _norm(item) in norms(result):
                continue
            position = order.index(_norm(item))
            before = next((norms(result).index(order[i]) for i in range(position - 1, -1, -1) if order[i] in norms(result)), None)
            after = next((norms(result).index(order[i]) for i in range(position + 1, len(order)) if order[i] in norms(result)), None)
            index = before + 1 if before is not None else after if after is not None else len(result)
            result.insert(index, item)
    if not result:
        return line
    prose = not (line.strip().startswith("|") or _REQ_LINE.match(line) or _LABEL_BULLET.match(line))
    conjunction = any(re.search(r"\band\b", separator, re.I) for separator in separators) or (
        prose and line[run.end():run.end() + 1] == "." and len(result) > 1)
    separator = "; " if separators and all(";" in separator for separator in separators) else ", "
    return line[:run.start()] + _join_items(result, separator, conjunction) + line[run.end():]


def remove_new_duplicates(original_text: str, updated: str) -> Tuple[str, int]:
    """The updated document without the repetitions the modification introduced: a list item or table row that
    repeats an earlier one of the same list or table, and a requirement value that names an item twice. Repetitions
    the uploaded document already had are kept."""
    def key(line: str) -> str:
        return _norm(_MARKER.sub("", line))

    from collections import Counter

    before = Counter(key(line) for line in original_text.split("\n") if line.strip())
    after = Counter(key(line) for line in updated.split("\n") if line.strip())
    original_lines = set(original_text.split("\n"))
    out: List[str] = []
    seen: set = set()
    kind = None
    removed = 0
    for line in updated.split("\n"):
        current = "row" if line.strip().startswith("|") else "item" if _MARKER.match(line) else None
        if current != kind:
            seen, kind = set(), current
        if current:
            value_key = key(line)
            if value_key in seen and after[value_key] > before.get(value_key, 0):
                after[value_key] -= 1
                removed += 1
                continue
            seen.add(value_key)
        match = _REQ_LINE.match(line) if line not in original_lines else None
        if match:
            value, *details = re.split(r"(\s+\*(?=\S).*)$", match[8], 1)
            items = _list_items(value)
            unique = [item for index, item in enumerate(items) if _norm(item) not in [_norm(i) for i in items[:index]]]
            if len(unique) < len(items) and ", " in value:
                line = line[:match.start(8)] + ", ".join(unique) + "".join(details)
                removed += len(items) - len(unique)
        out.append(line)
    return "\n".join(out), removed


def value_summary(original_text: str, updated: str, plan: RfpModificationPlan, report: Dict[str, Any]) -> str:
    """What the update changed, per requirement, for the chat answer: "Label: old -> new", "Added ...", "Removed ...",
    and where an earlier value could not be updated."""
    entries: List[str] = []
    for operation in plan.operations:
        if operation.action == "insert_after":
            for line in operation.new_text.split("\n"):
                labelled = _labelled_value(line)
                if _LABELLED.search(line) or not line.strip():
                    continue
                if labelled and _REQ_LINE.match(line.strip()):
                    entries.append(f"Added {labelled[0]}: {_excerpt(labelled[1], 120)}")
                elif _MARKER.match(line):
                    entries.append(f"Added {_excerpt(_MARKER.sub('', line), 120)}")
            continue
        if operation.action != "replace":
            continue
        labelled = _labelled_value(operation.old_text)
        label = labelled[0] if labelled else (operation.section_hint or "Value")
        change = _list_change(operation)
        if change:
            entries.extend(f"{label}: {_excerpt(old, 80)} \u2192 {_excerpt(new, 80)}" for old, new in change["replaced"])
            entries.extend(f"Added {_excerpt(item, 100)} ({label})" for item in change["added"])
            entries.extend(f"Removed {_excerpt(item, 100)} ({label})" for item in change["removed"])
        else:
            entries.extend(f"{label}: {_excerpt(old, 80)} \u2192 {_excerpt(new, 80) or '(removed)'}"
                           for old, new, _topic in _value_changes(operation))
    entries = list(dict.fromkeys(entries))
    if not entries:
        return ""
    lines = ["Updated values (applied everywhere they appear in the RFP, including summaries, the traceability "
             "matrix and the Customer Requirements Baseline):", *[f"- \u2713 {entry}" for entry in entries]]
    for value in report.get("remaining", []):
        pattern = re.compile(r"(?<![\w.])" + re.escape(value) + r"(?![\w%]|\.\d)")
        sections = list(dict.fromkeys(_section_of(updated, match.start()) or "Document start"
                                      for match in pattern.finditer(updated)))
        lines.append(f"- Not updated everywhere: \u201c{_excerpt(value, 60)}\u201d still appears in "
                     + "; ".join(sections[:8]) + ". Review it before issuing the RFP.")
    return "\n".join(lines)


def synchronize_values(original_text: str, updated: str, plan: RfpModificationPlan) -> Tuple[str, Dict[str, Any]]:
    """The updated document with every copy of each value the plan changed brought up to date, the updated
    requirement lines refreshed, and the open questions and open items they resolve removed. Returns the text and a
    report (copies updated, requirement IDs refreshed, old values that remain)."""
    report: Dict[str, Any] = {"updated_copies": 0, "refreshed": [], "remaining": []}
    if not _req_values(original_text):
        # Only an RFP generated here states one requirement's value several times by construction. In any other
        # document, equal text in two places can be two different facts: only the edited one changes.
        return updated, report
    list_changes = {index: _list_change(operation) for index, operation in enumerate(plan.operations)
                    if operation.action == "replace"}
    changes = [change for index, operation in enumerate(plan.operations) if operation.action == "replace"
               and not list_changes.get(index) for change in _value_changes(operation)]
    lines = updated.split("\n")
    for change in filter(None, list_changes.values()):
        # A list value: each copy is rebuilt in its own wording (items added, removed or replaced in place).
        for index, line in enumerate(lines):
            if _HEADING.match(line) or not (change["topic"] & _stems(_topic_text(line))):
                continue
            rebuilt = _rebuild_list(line, change)
            if rebuilt != line:
                lines[index] = rebuilt
                report["updated_copies"] += 1
    for old, new, topic in changes:
        for index, line in enumerate(lines):
            if _HEADING.match(line) or old not in line or (old in new and new in line):
                continue  # a heading, or already the new value
            if len(old) < 20 and topic and not (topic & _stems(_topic_text(line))):
                continue  # the same figure in another context (another requirement) is left alone
            changed = _replace_value(line, old, new)
            if changed != line:
                lines[index] = changed
                report["updated_copies"] += 1
    synced = "\n".join(lines)

    before, after = _req_values(original_text), _req_values(synced)
    changed_ids = {req_id for req_id, (_status, value) in after.items()
                   if req_id in before and _norm(before[req_id][1]) != _norm(value)}
    if changed_ids:
        labels = {}
        sizing_changed = bool(changed_ids & _SIZING_PAIR)
        out = []
        for line in synced.split("\n"):
            match = _REQ_LINE.match(line)
            if match and (match[2] in changed_ids or (sizing_changed and match[2] in _SIZING_PAIR)):
                if match[2] in changed_ids:
                    labels[match[2]] = match[4]
                    line = _refresh_requirement(line, sizing_changed)
                else:
                    line = re.sub(r"\s+\*Sizing check:[^*]*\*", "", line)
            out.append(line)
        resolved_labels = {_norm(label) for label in labels.values()}
        kept = []
        for line in out:
            question = re.match(r"^\s*[-*]\s+\*\*Open question [\u2013-] (REQ-[A-Z0-9]+(?:-[A-Z0-9]+)*)\b", line)
            item = re.match(r"^\s*[-*]\s+\*\*Open item [\u2013-] ([^*:]+):\*\*", line)
            if (question and question[1] in changed_ids) or (item and _norm(item[1]) in resolved_labels):
                continue  # resolved by the update
            kept.append(line)
        synced = "\n".join(kept)
        report["refreshed"] = sorted(changed_ids)

    # Verification: structure, IDs and table shapes unchanged; the old values no longer stated.
    def table_shape(text: str) -> List[int]:
        return [len(_cells(line)) for line in text.split("\n") if line.strip().startswith("|")]

    if ([m.group(0) for m in _HEADING.finditer(synced)] != [m.group(0) for m in _HEADING.finditer(updated)]
            or table_shape(synced) != table_shape(updated)
            or set(_ANY_ID.findall(synced)) | set(REQUIREMENT_ID.findall(synced))
            != set(_ANY_ID.findall(updated)) | set(REQUIREMENT_ID.findall(updated))):
        logger.warning("RFP value synchronization changed the document structure; not applied")
        return updated, {"updated_copies": 0, "refreshed": [], "remaining": [], "reverted": True}
    for old, new, topic in changes:
        if any(not _HEADING.match(line) and _replace_value(line, old, "\x00") != line
               and not (old in new and new in line)
               and (len(old) >= 20 or not topic or topic & _stems(_topic_text(line)))
               for line in synced.split("\n")):
            report["remaining"].append(old)
    for change in filter(None, list_changes.values()):
        for old in [old for old, _new in change["replaced"]] + change["removed"]:
            pattern = re.compile(r"(?<![\w/])" + re.escape(old) + r"(?![\w/])", re.I)
            if any(not _HEADING.match(line) and pattern.search(line) and change["topic"] & _stems(_topic_text(line))
                   for line in synced.split("\n")):
                report["remaining"].append(old)
    return synced, report


def _excerpt(text: str, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", re.sub(r"[*`\\]", "", text or "")).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " ..."


# A label's text runs to the next label, cell border or line end: one passage may add an assumption and an open item.
_LABELLED = re.compile(r"(?:\*\*)?(Open item|Recommendation|Assumption):(?:\*\*)?\s*"
                       r"((?:(?!(?:\*\*)?(?:Open item|Recommendation|Assumption):)[^|\n])*)")


def change_report(findings: Sequence[RfpReviewFinding], plan: RfpModificationPlan,
                  refused: Sequence[Tuple[RfpModificationOperation, str]] = (), notes: Sequence[str] = ()) -> str:
    """What the review found and what was changed, for the chat answer (not part of the document): every change
    with its reason and the text before and after, what was added as a recommendation or an assumption, the questions
    the customer must answer, and anything that could not be changed."""
    addressed = {ref for operation in plan.operations for ref in operation.finding_ids}
    counts = {category: sum(1 for finding in findings if finding.category == category)
              for category in FINDING_CATEGORIES}
    found = ", ".join(f"{count} {category}" for category, count in counts.items() if count)
    lines = ["**Review of the uploaded RFP:** " + (f"{len(findings)} findings ({found})." if findings
                                                   else "no problems were found beyond your request.")]
    lines.append(f"**Changes made to the document ({len(plan.operations)}):**")
    verbs = {"replace": "Changed", "insert_after": "Added", "delete": "Removed"}
    for operation in plan.operations:
        where = f" in {operation.section_hint}" if operation.section_hint else ""
        refs = f" ({', '.join(operation.finding_ids)})" if operation.finding_ids else ""
        lines.append(f"- {verbs[operation.action]}{where}: {operation.reason or 'as requested'}{refs}")
        before = f"before \u201c{_excerpt(operation.old_text)}\u201d" if operation.action != "insert_after" \
            else f"after \u201c{_excerpt(operation.old_text)}\u201d"
        after = f"; now \u201c{_excerpt(operation.new_text)}\u201d" if operation.action == "replace" else \
            f"; added \u201c{_excerpt(operation.new_text)}\u201d" if operation.action == "insert_after" else ""
        lines.append(f"  - {before[0].upper() + before[1:]}{after}")
    labelled: Dict[str, List[str]] = {"Open item": [], "Recommendation": [], "Assumption": []}
    for operation in plan.operations:
        for kind, text in _LABELLED.findall(operation.new_text):
            labelled[kind].append(_excerpt(text, 240))
    if labelled["Open item"]:
        lines.append(f"**Open items added:** {len(labelled['Open item'])}. The document marks each one as \"Open item\"; confirm "
                     "them before issuing the RFP.")
    if labelled["Recommendation"]:
        lines.append(f"**Recommendations added:** {len(labelled['Recommendation'])}. Marked \"Recommendation\" in the "
                     "document; they are not customer requirements until you adopt them.")
    if labelled["Assumption"]:
        lines.append(f"**Assumptions added:** {len(labelled['Assumption'])}. Marked \"Assumption\" in the document; "
                     "confirm or correct them.")
    questions = [text for text in labelled["Open item"] if text]
    if questions:
        lines.append("**Questions for you before the RFP is issued:**")
        lines.extend(f"- {text}" for text in questions[:15])
    if refused:
        lines.append(f"**Changes not applied ({len(refused)}):** they could not be placed exactly or would break a "
                     "rule that protects the customer's content.")
        for operation, reason in refused[:10]:
            lines.append(f"- {operation.reason or _excerpt(operation.old_text, 80)}: {_excerpt(reason, 200)}")
    for note in notes:
        lines.append(f"**Note:** {note}")
    remaining = [finding for finding in findings if finding.id not in addressed]
    if remaining:
        lines.append(f"**Findings not changed ({len(remaining)}):** outside your request, or they need information "
                     "only you can provide.")
        for finding in remaining[:10]:
            where = f"{finding.section}: " if finding.section else ""
            lines.append(f"- {finding.id} {finding.category}: {where}{finding.issue}")
        if len(remaining) > 10:
            lines.append(f"- and {len(remaining) - 10} more.")
    return "\n".join(lines)


def modify_existing_rfp(owner_id: str, request: str, attachments: List[Dict[str, Any]]) -> Dict[str, Any]:
    candidates = [
        item for item in (attachments or [])
        if str(item.get("file_type") or "").lower() in {"docx", "pdf"}
        and str(item.get("text") or "").strip()
    ]
    if not candidates:
        raise ValueError("An existing DOCX or PDF RFP attachment is required.")

    # Structured Markdown (headings, lists, tables) so the rebuilt document keeps the original's structure.
    original = document_structure.attachment_markdown(str(candidates[0].get("text") or ""))
    notes: List[str] = []
    try:
        findings = review_rfp(original, request)
    except (ValueError, ValidationError) as exc:  # the model review failed twice: the rule-based checks still apply
        logger.warning("RFP review unavailable; using rule-based checks only (%s)", type(exc).__name__)
        findings = deterministic_findings(original)
        for index, finding in enumerate(findings, 1):
            finding.id = f"F{index}"
        notes.append("The automated review of the whole document could not be completed; only the rule-based checks "
                     "(duplicates, reused IDs, empty sections, placeholders, unfinished sentences) were applied.")
    refused: List[Tuple[RfpModificationOperation, str]] = []
    partial = False
    try:
        plan = plan_modifications(original, request, findings=findings)
    except (ValueError, ValidationError) as exc:  # unparseable plan, or an edit that breaks a rule: one corrected attempt
        try:
            plan = plan_modifications(original, request, feedback=str(exc), findings=findings)
        except (ValueError, ValidationError) as again:
            # Never fail the request: apply every change of the refused plan that is valid on its own, and report the rest.
            kept, refused = applicable_part(original, request, getattr(again, "plan", None) or getattr(exc, "plan", None),
                                            findings)
            plan = RfpModificationPlan.model_construct(operations=kept)
            partial = True
            notes.append("Not every requested change could be applied automatically. The valid changes were made; "
                         "the others are listed above for you to make or clarify.")
            logger.info("RFP modification applied a partial plan (kept=%d refused=%d)", len(kept), len(refused))
    if partial:  # each kept operation was already checked; none may remain, then the document is returned as is
        updated = apply_modifications(original, plan) if plan.operations else original
    else:
        updated = checked_update(original, request, plan, findings)
    # Every copy of a changed value (summaries, traceability, Customer Requirements Baseline) shows the new value.
    updated, synced = synchronize_values(original, updated, plan)
    # Repetitions the modification introduced (an item or row added twice, a value naming an item twice) are removed.
    updated, _duplicates = remove_new_duplicates(original, updated)
    summary = value_summary(original, updated, plan, synced) if _req_values(original) else ""
    if summary:
        notes.append(summary)

    formats = ["docx"]
    if str(candidates[0].get("file_type") or "").lower() == "pdf":
        formats = ["pdf"]
    answer, files = document_generator.create_documents(
        owner_id,
        updated,
        formats,
        request_title="Modified RFP",
        rfp=True,
    )
    if not files:
        raise ValueError("The modified RFP could not be exported.")
    return {
        "answer": updated + "\n\n---\n\n" + change_report(findings, plan, refused, notes) + "\n\n" + answer,
        "files": [{"id": item.id, "filename": item.filename, "format": item.fmt, "size": item.size} for item in files],
        "findings": [finding.model_dump() for finding in findings],
        "source_type": "rfp_generation",
        "grounding_score": None,
        "citations": [],
        "web_sources": [],
        "images": [],
    }
