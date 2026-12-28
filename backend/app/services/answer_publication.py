"""Presentation checks shared by evidence-backed, direct and public answers."""

import re
from decimal import Decimal, DivisionByZero, InvalidOperation, localcontext
from operator import add, mul, sub, truediv

from backend.app.services.evidence_markers import MARKER_PATTERN, normalize_evidence_markers, remove_invalid_markers, strip_markers

CLIENT_ANSWER_POLICY = (
    "Lead with the requested decision, explanation or result. Cover every explicit ask. "
    "For complex questions, explain the business effect, the technical mechanism, and any prerequisites that change the outcome. "
    "Use a comparison table, ordered steps, a short text workflow, or sample code only when useful and consistent with the user's format. "
    "Label assumptions and illustrative math. Distinguish configuration and release dependencies from documented behavior. "
    "Do not narrate searches, missing chunks, claim checks, validation, or changes to a draft. "
    "State only uncertainty that affects the user's decision, next step or interpretation, next to the affected point. "
    "Ask one specific question only when a missing detail materially changes the answer."
)

UNRESOLVED_ANSWER = "I can’t confirm the requested details for this SAP scenario."

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_HEADING = re.compile(r"^\s*(#{1,6})\s+")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?(?:\s*\|\s*:?-{3,}:?)+\s*\|?\s*$")
_SENTENCES = re.compile(r"(?<=[.!?])(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\bvs\.)(?<!\bno\.)\s+", re.I)
_LEGACY_FOOTER = "**Not confirmed by the available SAP documentation**"
_PROCESS_SENTENCE = re.compile(
    r"^(?:no matching evidence(?: was found)?\.?|"
    r"(?:claim|t[- ]?code|transaction.code|citation) validation failed\.?|"
    r"retrieval returned (?:insufficient|no|\d+) (?:chunks?|passages?)\.?|"
    r"(?:the )?generated statement was removed\.?|"
    r"(?:the documentation found|using `[^`]+` for this step|a technical detail|"
    r"statements that could not be verified|the meaning of `[^`]+`).{0,400}\b(?:was|were) removed\.?)$",
    re.IGNORECASE,
)
_NUMBER = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_EQUATION = re.compile(
    rf"(?<![\w.])(?P<lhs>{_NUMBER})\s+(?P<op>[+\-−×*/÷])\s+"
    rf"(?P<rhs>{_NUMBER})(?P<percent>%)?\s*=\s*(?P<total>{_NUMBER})(?!\w|[.,]\d)"
)
_OPERATORS = {"+": add, "-": sub, "−": sub, "*": mul, "×": mul, "/": truediv, "÷": truediv}
_NEGATION = re.compile(r"\b(?P<verb>can|does|do|is|are|will|must) not\b|\b(?P<cannot>cannot)\b", re.I)
_SCOPE_CUE = re.compile(r"\b(?:if|when|unless|without|except|cloud|release|edition)\b", re.I)
_CLOUD = re.compile(
    r"\b(?:cloud edition|(?:public|private) cloud|s/?4\s*hana\s+(?:cloud|(?:public|private) edition)|"
    r"in (?:the )?cloud|on cloud)\b", re.I,
)
_OTHER_DEPLOYMENT = re.compile(r"\b(?:on[\s\u2010-\u2015-]+premises?|SAP ERP|ECC)\b", re.I)
CLOUD_SCOPE_QUESTION = "Which SAP S/4HANA Cloud edition and release are you using? The applicable procedure depends on them."
_CLOUD_EDITION = re.compile(r"\b(?:public|private)\s+(?:edition|cloud)\b", re.I)
_CLOUD_VERSION = re.compile(r"\b(?:edition|cloud|release|version)\s+(?:20\d{2}|2\d(?:02|08))(?:\.\d+)?\b", re.I)
_NAMED_OBJECT = re.compile(
    r"\b(?i:(?:database\s+)?tables?|transaction(?: code)?|fiori apps?|BAdI|role|posting key|status)\b"
    r"\s*(?:[:=*(\x60\x22\u201c'\s]|(?i:e\.g\.,?|such as|for example)\s*)*"
    r"(?P<code>[A-Z][A-Z0-9_/]{2,}|[0-9]{2,5}|[A-Z](?=[\u201d\x22']))\b"
)
_EXACT_TYPES = {"table", "table_field", "transaction", "fiori_app", "bapi", "sap_note", "report",
                "function_module", "configuration_object"}
_NAMESPACE_ID = re.compile(r"^/[A-Z0-9]{2,}/[A-Z0-9_]+$")


def prose_lines(answer: str):
    """Yield lines with a flag identifying fenced code, including its delimiters."""
    fence = ""
    for line in answer.split("\n"):
        marker = _FENCE.match(line)
        if marker:
            delimiter = marker[1]
            if not fence:
                fence = delimiter
                yield line, True
                continue
            if delimiter[0] == fence[0] and len(delimiter) >= len(fence) and not line[marker.end():].strip():
                yield line, True
                fence = ""
                continue
        yield line, bool(fence)


def split_answer_sentences(line: str) -> list[str]:
    """Use the same claim boundaries for verification, repair and removal."""
    return _SENTENCES.split(line)


def prune_empty_structure(answer: str) -> str:
    """Keep Markdown scaffolding only when it has surviving content."""
    lines = list(prose_lines(answer))
    empty = set()
    for i, (line, protected) in enumerate(lines):
        if not protected and _TABLE_RULE.fullmatch(line) and i > 0 and "|" in lines[i - 1][0]:
            nxt = lines[i + 1][0].strip() if i + 1 < len(lines) else ""
            if not nxt or nxt.count("|") < 2:
                empty.update((i - 1, i))
    pending: list[tuple[int, int]] = []
    for i, (line, protected) in enumerate(lines):
        if i in empty or not line.strip():
            continue
        if not protected and (head := _HEADING.match(line)):
            level = len(head[1])
            while pending and pending[-1][0] >= level:
                _, index = pending.pop()
                empty.add(index)
            pending.append((level, i))
        else:
            pending.clear()
    empty.update(index for _, index in pending)
    if not empty:
        return answer
    return "\n".join(line for i, (line, _) in enumerate(lines) if i not in empty).strip()


def clean_client_answer(answer: str) -> str:
    """Remove explicit processing chatter while retaining user-facing caveats and code examples."""
    cleaned = []
    old_footer = False
    for line, protected in prose_lines(answer or ""):
        if not protected:
            line = normalize_evidence_markers(line)
        label = strip_markers(line).strip().lstrip("> ").strip()
        if not protected and label == _LEGACY_FOOTER:
            old_footer = True
            continue
        if old_footer and (not label or (not protected and label.startswith("- "))):
            continue
        old_footer = False
        if not protected and not label and MARKER_PATTERN.search(line):
            continue
        if protected or not label or "|" in line:
            cleaned.append(line)
            continue
        segments = _SENTENCES.split(line)
        kept = [
            sentence for sentence in segments
            if not _PROCESS_SENTENCE.fullmatch(strip_markers(sentence).strip().strip("*_").lstrip("- ").strip())
        ]
        if kept:
            cleaned.append(" ".join(kept))
    text = "\n".join(cleaned)
    return prune_empty_structure(text).strip()


def calculation_failures(answer: str) -> list[dict]:
    """Check explicit one-operation equations, including proportional examples, outside code."""
    failures = []
    for line, protected in prose_lines(answer):
        if protected:
            continue
        for sentence in _SENTENCES.split(line):
            for match in _EQUATION.finditer(sentence):
                try:
                    with localcontext() as ctx:
                        ctx.prec = 36
                        left, right, total = (Decimal(match[key].replace(",", "")) for key in ("lhs", "rhs", "total"))
                        if match["percent"]:
                            if match["op"] not in {"×", "*", "/", "÷"}:
                                continue
                            right /= 100
                        if _OPERATORS[match["op"]](left, right) == total:
                            continue
                except (InvalidOperation, DivisionByZero):
                    pass
                failures.append({"claim": sentence, "status": "incorrect_calculation"})
                break
    return failures


def contradictory_statements(claims: list[dict]) -> list[dict]:
    """Find direct same-scope assertion/negation pairs. Qualified claims remain separate."""
    positives, negatives = {}, {}
    for row in claims:
        statement = row.get("claim", "")
        text = strip_markers(statement).lower().replace("**", "").replace("`", "").strip(" .*|")
        if not text or text.endswith("?") or row.get("status") in {"qualified", "clarification"} or _SCOPE_CUE.search(text):
            continue
        # Compare complete propositions. Never match merely on an object or a shared keyword.
        if (match := _NEGATION.search(text)) and not _NEGATION.search(text, match.end()):
            key = text[:match.start()] + (match["verb"] or "can") + text[match.end():]
            negatives.setdefault(key, []).append(statement)
        else:
            positives.setdefault(text, []).append(statement)
    return [
        {"claim": claim, "status": "inconsistent_answer"}
        for key in positives.keys() & negatives.keys()
        for claim in positives[key] + negatives[key]
    ]


def deployment_scope_gap(question: str, passages: list[dict]) -> bool:
    """Recognize an explicit cloud request backed only by clearly differently scoped sources."""
    from backend.app.services.sap_identifier_validator import passage_text

    if not _CLOUD.search(question):
        return False
    source_texts = [
        " ".join(filter(None, (passage.get("sap_release"), passage.get("release"), passage_text(passage))))
        for passage in passages if not passage.get("retrieval_gap")
    ]
    return bool(source_texts) and all(
        _OTHER_DEPLOYMENT.search(text) and not _CLOUD.search(text) for text in source_texts
    )


def deployment_scope_response(question: str) -> str:
    if not _CLOUD_EDITION.search(question):
        return CLOUD_SCOPE_QUESTION
    if _CLOUD_VERSION.search(question):
        return "I can’t confirm the requested details for the SAP S/4HANA Cloud edition and release you specified."
    return "Which release of your SAP S/4HANA Cloud edition are you using? The applicable procedure depends on it."


def unsupported_deployment_claims(question: str, claims: list[dict], passages: list[dict]) -> list[dict]:
    if not deployment_scope_gap(question, passages):
        return []
    return [
        {"claim": row["claim"], "status": "unconfirmed_deployment"}
        for row in claims
        if row.get("claim") and row.get("status") not in {"qualified", "clarification"} and _CLOUD.search(row["claim"])
    ]


def unsupported_exact_names(claims: list[dict], passages: list[dict]) -> list[dict]:
    """Require direct support for concrete SAP artifact names, even in reference answers."""
    from backend.app.services.sap_identifier_validator import extract_identifiers, passage_text

    evidence = "\n".join(passage_text(passage) for passage in passages if not passage.get("retrieval_gap")).upper()
    failures = []
    for row in claims:
        statement = row.get("claim", "")
        if not statement or row.get("status") in {"qualified", "clarification"}:
            continue
        named = {
            item.value for item in extract_identifiers(statement)
            if item.id_type in _EXACT_TYPES or _NAMESPACE_ID.fullmatch(item.value)
        }
        named.update(match["code"] for match in _NAMED_OBJECT.finditer(statement))
        if any(not re.search(rf"(?<![\w/]){re.escape(token)}(?![\w/])", evidence) for token in named):
            failures.append({"claim": statement, "status": "unconfirmed_exact_artifact"})
    return failures


def remove_unsupported_citations(answer: str, verification: dict, valid_ids: set[str]) -> str:
    """Remove mismatched markers from their own claims, leaving other uses of a source intact."""
    rejected = {
        strip_markers(row["claim"]).strip(" *"): set(row["unsupported_citation_ids"])
        for row in verification.get("claims") or []
        if row.get("claim") and row.get("unsupported_citation_ids")
    }
    if not rejected:
        return remove_invalid_markers(answer, valid_ids)

    from backend.app.services.grounding_service import GroundingService

    lines = []
    for line, protected in prose_lines(answer):
        if protected or not MARKER_PATTERN.search(line):
            lines.append(line)
            continue
        head = re.match(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", line)
        prefix = head[0] if head else ""
        body = GroundingService._attach_trailing_markers(line[len(prefix):]).rstrip()
        cleaned = []
        for sentence in _SENTENCES.split(body):
            key = strip_markers(sentence).strip(" *")
            cleaned.append(remove_invalid_markers(sentence, valid_ids - rejected.get(key, set())))
        lines.append(prefix + " ".join(cleaned))
    return remove_invalid_markers("\n".join(lines), valid_ids)


def finish_direct_answer(answer: str) -> str:
    """Apply local consistency checks without turning direct generation into a retrieval request."""
    from backend.app.services.answer_guard import apply_guard
    from backend.app.services.grounding_service import GroundingService

    answer = clean_client_answer(answer)
    prose = "\n".join(line for line, protected in prose_lines(answer) if not protected)
    claims = [{"claim": sentence} for sentence in GroundingService._extract_sentences(prose)]
    failures = calculation_failures(answer) + contradictory_statements(claims)
    if failures:
        answer = apply_guard(answer, {"critical_failures": failures}, include_notes=False)["answer"]
    return answer or UNRESOLVED_ANSWER
