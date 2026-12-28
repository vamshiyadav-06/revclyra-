"""Presentation cleanup for generated RFP text.

Two parts, both presentation only (no requirement, ID, section or workflow is added, removed or reordered):

* ``clean_value`` / ``procurement_wording`` clean a customer response before it is inserted into the RFP: AI
  artifacts ("A realistic customer response would be ...", "Here is ...", "As an AI ..."), Markdown symbols, quotes
  wrapped around the whole answer, bullet characters and irregular spacing are removed, and conversational
  first-person requirements are phrased as procurement requirements ("We need X" -> "The solution shall provide X").
* ``finalize_document`` is the validation pass run on the finished Markdown immediately before export. It removes
  conversational filler lines, stray quote markers, duplicate requirement lines and open questions for requirements the
  customer already answered, normalizes bullets, headings and spacing, and verifies that section order and requirement
  IDs are unchanged. If the cleaned text would change either, the original text is exported unchanged.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Sequence, Tuple

# Lead-ins that introduce an answer instead of being part of it. Removed only at the start of a value or line.
_LEAD_INS = [
    r"(?:a|an|the)\s+(?:realistic|typical|sample|possible|reasonable|plausible|likely|suggested|example)\s+"
    r"(?:customer\s+|client\s+|user\s+)?(?:response|answer|reply)\s+(?:would|could|might|may)\s+be\b\s*[:,\-\u2013\u2014]?",
    r"(?:a|an|the)\s+(?:realistic|typical|sample|possible|reasonable|plausible|likely|suggested|example)\s+"
    r"(?:customer\s+|client\s+|user\s+)?(?:response|answer|reply)\s+(?:is|here is)\b\s*[:,\-\u2013\u2014]?",
    r"(?:sample|example|suggested|possible|realistic)\s+(?:customer\s+)?(?:response|answer|reply)\s*[:\-\u2013\u2014]",
    r"here(?:\s+is|'s|\u2019s)\s+(?:a|an|the|my|your)\b[^:\n]{0,80}:",
    r"(?:sure|certainly|of course|absolutely|great question|good question)\s*[,!.:]",
    r"as\s+an?\s+(?:ai|language model|ai language model|ai assistant)\b[^.!?\n]*[.!?,]?",
    r"based on (?:the|your) (?:information|details|context) provided\s*,",
]
_LEAD_IN = re.compile(r"^\s*(?:" + "|".join(_LEAD_INS) + r")\s*", re.I)
# Closing remarks of a chat answer. Removed only as whole sentences.
_CLOSING = re.compile(
    r"(?:^|(?<=[.!?])\s+)(?:i hope (?:this|that) helps|let me know if[^.!?]*|feel free to[^.!?]*|"
    r"please let me know[^.!?]*|hope this helps)[.!?]?\s*$", re.I)
# Any of the phrases above, wherever it occurs: used by the verification of the final document.
AI_PHRASE = re.compile(
    r"\b(?:(?:a|an|the)\s+(?:realistic|typical|sample|plausible)\s+(?:customer\s+)?(?:response|answer)\s+(?:would|could|might)\s+be"
    r"|as\s+an?\s+ai\b|as\s+a\s+language\s+model|i hope this helps|let me know if you|feel free to ask)", re.I)

_BULLET = re.compile(r"^\s*(?:[-*+\u2022\u25cf\u25aa\u2013]|\d{1,2}[.)])\s+")
_QUOTE_PAIRS = (('"', '"'), ("\u201c", "\u201d"), ("'", "'"), ("\u2018", "\u2019"), ("`", "`"))


def _strip_markdown(text: str) -> str:
    text = re.sub(r"^\s*>+\s*(?=[A-Za-z\"'\u201c\u2018*_(\[])", "", text)        # quote marker, never "> 99.9%"
    text = re.sub(r"^\s*#{1,6}\s+", "", text)                                       # heading marker
    text = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r"\1 (\2)", text)        # link: keep text and target
    text = re.sub(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", r"\2", text)                    # bold
    text = re.sub(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=\S)\*(?![\w*])", r"\1", text)  # italic
    text = re.sub(r"(?<![\w_])_(?=[^\s_])([^_\n]+?)(?<=\S)_(?![\w_])", r"\1", text)
    text = re.sub(r"`{1,3}([^`\n]+)`{1,3}", r"\1", text)                            # inline code
    return text


def _unquote(text: str) -> str:
    for _ in range(2):
        stripped = text.strip()
        for left, right in _QUOTE_PAIRS:
            inner = stripped[len(left):-len(right)] if len(stripped) > 2 else ""
            if stripped.startswith(left) and stripped.endswith(right) and inner and left not in inner and right not in inner:
                stripped = inner.strip()
                break
        if stripped == text.strip():
            return stripped
        text = stripped
    return text.strip()


def _clean_line(line: str) -> str:
    previous = None
    while previous != line:  # lead-ins can be stacked ("Sure! A realistic answer would be: ...")
        previous = line
        line = _strip_markdown(line.strip())
        line = _LEAD_IN.sub("", line)
        line = _unquote(line)
    line = _CLOSING.sub("", line).strip()
    return re.sub(r"\s+", " ", line)


def clean_value(text: Any) -> str:
    """A customer response without AI artifacts, Markdown, wrapping quotes, bullets or irregular spacing. Every
    word of the customer's information is kept; if cleaning would leave nothing, the original text is returned."""
    original = "" if text is None else str(text)
    if not original.strip():
        return original
    items = []
    for raw in re.split(r"\r?\n", original):
        if not raw.strip():
            continue
        bullet = bool(_BULLET.match(raw)) and not re.match(r"^\s*>", raw)
        line = _BULLET.sub("", raw, count=1) if bullet else raw
        heading = bool(re.match(r"^\s*#{1,6}\s+\S", raw))
        line = _clean_line(line)
        if line and heading and not re.search(r"[.!?:;]$", line):
            line += ":"  # a heading inside a response becomes a label for the text after it
        if line:
            items.append(line)
    if not items:
        return re.sub(r"\s+", " ", original).strip()
    if len(items) == 1:
        return items[0]
    # A list of items becomes one "; "-separated value; sentences stay sentences.
    joined = items[0]
    for item in items[1:]:
        joined += (" " if re.search(r"[.!?:;]$", joined) else "; ") + item
    return joined


_SUBJECTS = {"vendor": "The vendor", "supplier": "The vendor", "implementation partner": "The vendor",
             "partner": "The vendor", "system integrator": "The vendor", "solution": "The solution",
             "system": "The solution", "platform": "The solution", "implementation": "The implementation",
             "project": "The implementation"}
_WANT = r"(?:would like|want|need|needs|require|requires|expect|expects|must have)"
_SUBJECT = r"(vendor|supplier|implementation partner|system integrator|partner|solution|system|platform|implementation|project)"
_FILLER = re.compile(r"^(?:yes|yeah|ok(?:ay)?|well|so|basically|honestly|i think|we think|in short)\s*[,.!:]?\s+", re.I)
_REWRITES: Sequence[Tuple[re.Pattern, Any]] = (
    (re.compile(rf"^(?:we|i)\s+{_WANT}\s+(?:the|a|an)\s+{_SUBJECT}\s+to\s+(.+)$", re.I),
     lambda m: f"{_SUBJECTS[m[1].lower()]} shall {m[2]}"),
    (re.compile(rf"^(?:the\s+|a\s+|an\s+)?{_SUBJECT}\s+(?:should|must|needs to|has to|will need to|is expected to)\s+(.+)$", re.I),
     lambda m: f"{_SUBJECTS[m[1].lower()]} shall {m[2]}"),
    (re.compile(r"^it\s+(?:should|must|needs to|has to)\s+(.+)$", re.I), lambda m: f"The solution shall {m[1]}"),
    (re.compile(rf"^(?:we|i)\s+{_WANT}\s+to\s+(.+)$", re.I), lambda m: f"The solution shall enable the customer to {m[1]}"),
    (re.compile(rf"^(?:we|i)\s+{_WANT}\s+(?!to\b)(.+)$", re.I), lambda m: f"The solution shall provide {m[1]}"),
    (re.compile(r"^(?:our|my)\s+(?:main\s+|key\s+|primary\s+)?(?:requirement|need)\s+is\s+to\s+(.+)$", re.I),
     lambda m: f"The solution shall enable the customer to {m[1]}"),
    (re.compile(r"^(?:our|my)\s+(?:main\s+|key\s+|primary\s+)?(?:requirement|need)\s+is\s+(?!to\b)(.+)$", re.I),
     lambda m: f"The solution shall provide {m[1]}"),
)


def procurement_wording(text: str) -> str:
    """A conversational, first-person requirement phrased as a procurement requirement, sentence by sentence. Text
    that is not phrased conversationally (a selection, a name, a figure, an already formal statement) is unchanged.
    No requirement is added or removed: the customer's words follow the "shall" unchanged."""
    if not text or not text.strip():
        return text
    sentences = re.split(r"(?<=[.!?:])\s+(?=[A-Z])", text.strip())
    result: List[str] = []
    changed = False
    for sentence in sentences:
        body = sentence.strip()
        end = body[-1] if body[-1:] in ".!?" else ""
        core = body[:-1].rstrip() if end else body
        unfilled = _FILLER.sub("", core)
        for pattern, build in _REWRITES:
            match = pattern.match(unfilled)
            if match:
                core = build(match)
                core = re.sub(r"\bour\b", "the customer's", core)
                core = re.sub(r"\bOur\b", "The customer's", core)
                end, changed = ".", True
                break
        result.append(core + end)
    return " ".join(result) if changed else text


# --- final validation pass ----------------------------------------------------------------------------------------

_ID = re.compile(r"(?<![\w-])(?:REQ|PR|AC|SR|OBJ|DEL|ACC)-[A-Z0-9]+(?:-[A-Z0-9]+)*")
_FILLER_LINE = re.compile(
    r"^\s*(?:(?:sure|certainly|of course|absolutely)\s*[,!.]?\s*(?:here(?:\s+is|'s|\u2019s)\b[^\n]*)?"
    r"|here(?:\s+is|'s|\u2019s)\s+(?:a|an|the|your)\s+[^\n]{0,100}:"
    r"|i hope (?:this|that) helps[^\n]*|let me know if[^\n]*|feel free to[^\n]*|hope this helps[^\n]*"
    r"|as\s+an?\s+(?:ai|language model|ai language model)\b[^\n]*)\s*$", re.I)


def _headings(lines: Iterable[str]) -> List[str]:
    return [line.strip() for line in lines if re.match(r"^#{1,2}\s", line)]


def _clean_text_line(line: str) -> str:
    """One body line of the document: structure (list marker, bold label) kept, AI lead-ins and stray Markdown
    quote markers removed, spacing normalized. Table rows and headings are handled by the caller."""
    indent = re.match(r"^\s*", line)[0]
    body = line[len(indent):]
    body = re.sub(r"^>+\s*(?=[A-Za-z\"'\u201c*_(\[])", "", body)              # stray blockquote marker
    body = re.sub(r"^[*+\u2022]\s+", "- ", body)                              # one bullet character
    marker = re.match(r"^(?:-\s+|\d{1,3}\.\s+)?(?:\*\*[^*\n]{1,160}?\*\*:?\s*)?", body)[0]
    rest = body[len(marker):]
    cleaned = rest
    previous = None
    while previous != cleaned:
        previous = cleaned
        cleaned = _LEAD_IN.sub("", cleaned)
    cleaned = _CLOSING.sub("", cleaned) if cleaned != rest or _CLOSING.search(cleaned) else cleaned
    if cleaned and cleaned != rest and cleaned[:1].islower():
        cleaned = cleaned[:1].upper() + cleaned[1:]
    body = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", marker + cleaned)
    return (indent + body).rstrip()


def _open_question_id(line: str) -> str:
    match = re.match(r"^-\s+\*\*Open question\s+[\u2013-]\s+((?:REQ|SR)-[A-Z0-9-]+)\b", line)
    return match[1] if match else ""


def finalize_document(markdown: str, answered_ids: Iterable[str] = ()) -> Tuple[str, Dict[str, Any]]:
    """Clean and verify the finished RFP immediately before export. Returns the text to export and a report.

    ``answered_ids`` are the requirement IDs whose value the customer gave (they must not be open questions)."""
    answered = set(answered_ids)
    original = markdown or ""
    lines = original.splitlines()
    out: List[str] = []
    removed = {"ai_filler_lines": 0, "resolved_open_questions": 0, "duplicate_requirement_lines": 0}
    seen_requirements: set = set()
    in_open_questions = False
    for line in lines:
        stripped = line.strip()
        if re.match(r"^#{1,6}\s", stripped):
            heading = re.sub(r"\s+#+\s*$", "", re.sub(r"^(#{1,6})\s+", r"\1 ", stripped))
            in_open_questions = heading.casefold() == "### open questions"
            out.append(heading)
            continue
        if stripped.startswith("|"):
            out.append(line.rstrip())
            continue
        if stripped and _FILLER_LINE.match(stripped):
            removed["ai_filler_lines"] += 1
            continue
        cleaned = _clean_text_line(line) if stripped else ""
        if stripped and not cleaned.strip():
            removed["ai_filler_lines"] += 1
            continue
        question_id = _open_question_id(cleaned) if in_open_questions else ""
        if question_id and question_id in answered:
            removed["resolved_open_questions"] += 1
            continue
        if re.match(r"^-\s+\*\*(?:REQ|SR)-", cleaned) or question_id:
            key = re.sub(r"\s+", " ", cleaned).casefold()
            if key in seen_requirements:
                removed["duplicate_requirement_lines"] += 1
                continue
            seen_requirements.add(key)
        out.append(cleaned)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip() + "\n"

    issues: List[str] = []
    final_lines = text.splitlines()
    if _headings(final_lines) != _headings(lines):
        issues.append("Section ordering changed during cleanup.")
    if set(_ID.findall(text)) != set(_ID.findall(original)):
        issues.append("Requirement IDs changed during cleanup.")
    if issues:
        # Never export a document whose structure the cleanup changed: the original text is used unchanged.
        return original, {"status": "failed", "reverted": True, "issues": issues, "removed": removed}

    body = [line for line in final_lines if not line.startswith(("|", "#"))]
    checks = {
        "markdown_artifacts": [line for line in body if re.match(r"^\s*>\s*[A-Za-z]", line)
                               or re.search(r"\\\*\\\*|\\#\\#|\\`", line)],
        "ai_phrases": [line for line in final_lines if AI_PHRASE.search(line)],
        "duplicate_requirements": [],
        "answered_marked_tbd": [line for line in body if re.match(r"^-\s+\*\*(?:REQ|SR)-", line)
                                and (_ID.search(line) or [None])[0] in answered
                                and re.search(r"\b(?:Deferred \(TBD\)|TBD)\b", line.split(":**", 1)[-1][:40])],
        "resolved_open_questions": [line for line in body if _open_question_id(line) in answered],
    }
    keys = [re.sub(r"\s+", " ", line).casefold() for line in body if re.match(r"^-\s+\*\*(?:REQ|SR)-", line)]
    checks["duplicate_requirements"] = sorted({key for key in keys if keys.count(key) > 1})
    for name, found in checks.items():
        if found:
            issues.append(f"{name}: {len(found)}")
    return text, {"status": "passed" if not issues else "requires_manual_review", "reverted": False,
                  "issues": issues, "removed": removed}
