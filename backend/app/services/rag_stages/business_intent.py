"""Business deliverables used by semantic routing, retrieval, and answer checks."""

import re
from decimal import Decimal
from enum import StrEnum
from typing import Iterable

from backend.app.services.evidence_markers import strip_markers
from backend.app.services.sap_identifier_validator import passage_text, sap_identifier_validator


class BusinessIntent(StrEnum):
    ACCOUNTING_ENTRIES = "accounting_entries"
    DATABASE_STORAGE = "database_storage"
    TRANSACTION_CODES = "transaction_codes"
    CONFIGURATION = "configuration"
    BUSINESS_PROCESS = "business_process"
    TROUBLESHOOTING = "troubleshooting"
    INTEGRATION = "integration"
    TECHNICAL_IMPLEMENTATION = "technical_implementation"
    FUNCTIONAL_CONCEPT = "functional_concept"
    SCENARIO = "scenario"


_SEARCH_FOCUS = {
    BusinessIntent.ACCOUNTING_ENTRIES: "journal postings debit credit receivables clearing",
    BusinessIntent.DATABASE_STORAGE: "database tables document storage line item fields",
    BusinessIntent.TRANSACTION_CODES: "SAP transaction code application purpose",
    BusinessIntent.CONFIGURATION: "Customizing prerequisites settings configuration",
    BusinessIntent.BUSINESS_PROCESS: "business process lifecycle steps outcomes",
    BusinessIntent.TROUBLESHOOTING: "error causes diagnosis resolution",
    BusinessIntent.INTEGRATION: "integration source target document flow interface",
    BusinessIntent.TECHNICAL_IMPLEMENTATION: "technical implementation interface data enhancement",
    BusinessIntent.FUNCTIONAL_CONCEPT: "SAP functional overview definition purpose",
    BusinessIntent.SCENARIO: "business scenario end-to-end process design",
}

_ENTRY_REQUEST = re.compile(
    r"\b(?:accounting|journal|posting) entr(?:y|ies)\b|\bdebits? and credits?\b|\bdebit\s*/\s*credit\b|"
    r"\b(?:which|what) (?:g/?l |ledger )?accounts?\b.{0,80}\b(?:hit|debited|credited|posted)\b|"
    r"\bjournal (?:impact|posting|effects?)\b",
    re.I,
)
_LOOKUP = re.compile(r"\b(?:where|stor(?:e[ds]?|age)|persist\w*|tables?|t[ -]?codes?|transaction codes?)\b", re.I)
_POSTING_EVIDENCE = re.compile(
    r"\b(?:debit\w*|credit\w*|post\w*|clear\w*|revers\w*|refund\w*|recogniz\w*|recognis\w*)\b",
    re.I,
)
_ACCOUNT_EVIDENCE = re.compile(
    r"\b(?:debit\w*|credit\w*|receivables?|payables?|liabilit\w*|revenue|bank|cash|offsetting|G/L accounts?)\b",
    re.I,
)
ACCOUNTING_GUIDANCE = (
    "Answer the financial question first: show the debit and credit account roles per requested transaction. "
    "Cover the requested posting scenarios and their effect on balances/open items. Where useful, include a "
    "balanced numerical example with explicit assumptions, labelled illustrative. For a numerical posting use "
    "a Markdown table with Transaction, Debit account, Debit amount, Credit account, Credit amount columns. "
    "Place one complete entry per row; use plain amounts with decimal points, and add split amounts with +. "
    "You may localize the prose and account names while keeping these column labels for the numerical example. "
    "Explain relevant account determination, payment clearing or main/subtransactions as supported. "
    "Distinguish accounting principles and examples from verified SAP behavior and configuration-dependent "
    "accounts. Use account roles for illustrative postings. Cite sources for SAP behavior. Omit identifiers, "
    "posting keys, main/subtransaction values and IMG paths unless evidence documents the exact value for this use."
)
ACCOUNTING_LIMITATION = "The full debit and credit example could not be verified."
_CONFIG_CODE = re.compile(
    r"\b(?P<kind>(?i:posting\s+(?:keys?|areas?)|(?:main|sub)[\s\u2010-\u2015-]*transactions?))\s*"
    r"(?:[\s:*=`(“\"']|\be\.g\.,?\s*|\bis\s+|\bare\s+)*"
    r"(?P<value>\d{2,5}|[A-Z][A-Z0-9]{1,5})(?!\w|\.\d)",
)
_NAMED_CONFIG = re.compile(
    r"\b(?P<kind>posting\s+(?:keys?|areas?)|(?:main|sub)[\s\u2010-\u2015-]*transactions?)"
    r"\s*[:*]*\s*[“\"](?P<value>[\w][\w /-]{1,30})[”\"]",
    re.I,
)
_SAP_REFERENCE = re.compile(
    r"\b(?P<kind>(?i:t[ -]?code|transaction(?: code)?|table|program|SAP Note))\s*[:#*\x60]*\s*"
    r"(?P<value>[A-Z][A-Z0-9_/-]{2,}|\d{6,8})(?!\w)",
)
_INLINE_PATH = re.compile(r"\b(?:Customizing|IMG|SPRO|SAP Easy Access)\b[\s*\x60]*(?:→|->|›| > )", re.I)


def resolve_intent(query: str, analysis) -> BusinessIntent | None:
    intent = getattr(analysis, "business_intent", None)
    if intent is not None:
        return intent
    # A narrow offline safeguard for an explicit journal request. Other meanings need the semantic analyzer.
    if _ENTRY_REQUEST.search(query) and not _LOOKUP.search(query):
        return BusinessIntent.ACCOUNTING_ENTRIES
    return None


def focused_query(query: str, intent: BusinessIntent | None) -> str:
    focus = _SEARCH_FOCUS.get(intent)
    return f"{query} {focus}" if focus else query


def explicitly_requests_entries(query: str) -> bool:
    """The entry layout is obligatory for an entry request, rather than every financial scenario."""
    return bool(_ENTRY_REQUEST.search(query))


def corrective_posting_query(query: str) -> str:
    return f"{query} offsetting accounts account determination main subtransaction outgoing incoming payment revenue liability"


def intent_guidance(intent: BusinessIntent | None) -> str:
    if intent == BusinessIntent.ACCOUNTING_ENTRIES:
        return ACCOUNTING_GUIDANCE
    if intent is None:
        return ""
    return (
        f"Lead with the requested business deliverable ({intent.value.replace('_', ' ')}). "
        "Cover the other requested parts, with a concise example or comparison when it clarifies the answer. "
        "Qualify release and customer configuration dependencies. Include identifiers only when relevant and supported."
    )


def has_posting_evidence(passage: dict) -> bool:
    if passage.get("retrieval_gap"):
        return False
    body = passage.get("chunk_text") or passage.get("text") or passage.get("snippet") or ""
    body = re.sub(r"\bcontract accounts receivable and payable\b", "", body, flags=re.I)
    # This is a relevance signal for selection/retry. Claim validation still checks the actual source.
    return bool(_POSTING_EVIDENCE.search(body) and _ACCOUNT_EVIDENCE.search(body))


def _config_codes(text: str) -> set[tuple[str, str]]:
    plain = strip_markers(text)
    codes = set()
    for pattern in (_CONFIG_CODE, _NAMED_CONFIG, _SAP_REFERENCE):
        for match in pattern.finditer(plain):
            kind = re.sub(r"[^a-z]", "", match["kind"].lower()).rstrip("s")
            if kind in {"tcode", "transactioncode"}:
                kind = "transaction"
            codes.add((kind, match["value"].upper()))
    return codes


def unsupported_posting_details(claims: list[dict], passages: list[dict]) -> list[dict]:
    """Use the verifier's claim boundaries to omit optional technical details without losing journal entries."""
    supported_codes = set().union(*(_config_codes(passage_text(passage)) for passage in passages))
    failures = []
    for claim in claims:
        text = claim.get("claim", "")
        # The ordinary path parser expects the first node near the start of the sentence.
        path = _INLINE_PATH.search(text)
        path_unverified = path and any(
            check.critical for check in sap_identifier_validator.validate_sentence(text[path.start():], passages)
        )
        if claim.get("unsupported_technical_ids") or _config_codes(text) - supported_codes or path_unverified:
            failures.append({"claim": text, "status": "unverified_posting_detail"})
    return failures


_AMOUNT = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_AMOUNT_CELL = re.compile(rf"{_AMOUNT.pattern}(?:\s*\+\s*{_AMOUNT.pattern})*")
_SEPARATOR = re.compile(r":?-{3,}:?")
_DEBIT = re.compile(r"\b(?:debits?|dr\.?)\b", re.I)
_CREDIT = re.compile(r"\b(?:credits?|cr\.?)\b", re.I)
_INLINE_PAIR = re.compile(
    r"\b(?:debit|dr\.?)[ :]+(?P<debit>[^|\n]+?)\s+(?:and\s+)?(?:credit|cr\.?)[ :]+(?P<credit>[^|\n]+)",
    re.I,
)
_MARKDOWN = re.compile(r"\*{1,2}|\x60")


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in _MARKDOWN.sub("", strip_markers(line)).strip().strip("|").split("|")]


def _total(amounts: Iterable[str]) -> Decimal:
    return sum((Decimal(value.replace(",", "")) for value in amounts), Decimal(0))


def _row_amounts(cells: list[str], index: int, explicit_amount: bool) -> list[str]:
    cell = cells[index]
    if explicit_amount:
        return _AMOUNT.findall(cell) if _AMOUNT_CELL.fullmatch(cell) else []
    # A compact Debit/Credit table may put a single amount in each account cell.
    matches = _AMOUNT.findall(cell)
    return matches if len(matches) == 1 else []


def check_postings(answer: str) -> tuple[tuple[str, ...], str]:
    """Check pairings and Decimal balance in posting tables; return issues and text with bad rows removed."""
    lines = answer.splitlines()
    remove: set[int] = set()
    debit_col = credit_col = debit_amount = credit_amount = None
    header = None
    paired = balanced = False
    for i, line in enumerate(lines):
        plain = _MARKDOWN.sub("", strip_markers(line))
        if line.count("|") < 2:
            header = None
            if pair := _INLINE_PAIR.search(plain):
                paired = not plain.rstrip().endswith("?") or paired
                debit, credit = (_AMOUNT.findall(pair.group(side)) for side in ("debit", "credit"))
                if len(debit) == len(credit) == 1:
                    if _total(debit) != _total(credit):
                        remove.add(i)
                    elif _total(debit) > 0:
                        balanced = True
            continue
        cells = _cells(line)
        if i + 1 < len(lines) and all(_SEPARATOR.fullmatch(cell) for cell in _cells(lines[i + 1])):
            debit_col = next((j for j, cell in enumerate(cells) if _DEBIT.search(cell) and "amount" not in cell.lower()), None)
            credit_col = next((j for j, cell in enumerate(cells) if _CREDIT.search(cell) and "amount" not in cell.lower()), None)
            debit_amount = next((j for j, cell in enumerate(cells) if _DEBIT.search(cell) and "amount" in cell.lower()), None)
            credit_amount = next((j for j, cell in enumerate(cells) if _CREDIT.search(cell) and "amount" in cell.lower()), None)
            header = i if debit_col is not None and credit_col is not None and debit_col != credit_col else None
            continue
        if header is None or i == header + 1:
            continue
        if any(col >= len(cells) for col in (debit_col, credit_col, debit_amount, credit_amount) if col is not None):
            remove.add(i)
            continue
        if not (cells[debit_col] and cells[credit_col]):
            remove.add(i)
            continue
        debit = _row_amounts(cells, debit_col if debit_amount is None else debit_amount, debit_amount is not None)
        credit = _row_amounts(cells, credit_col if credit_amount is None else credit_amount, credit_amount is not None)
        numeric = (
            debit_amount is not None or credit_amount is not None
            or _AMOUNT.search(cells[debit_col]) or _AMOUNT.search(cells[credit_col])
        )
        if numeric and (not debit or not credit or _total(debit) != _total(credit) or _total(debit) <= 0):
            remove.add(i)
            continue
        paired = True
        balanced = balanced or bool(numeric)

    issues = []
    if remove:
        issues.append("Remove or correct invalid posting rows. Each complete entry needs equal debit and credit amounts.")
    if not paired:
        issues.append("Answer the requested journal posting with explicit debit and credit accounts.")
    if not balanced:
        issues.append("Include a balanced illustrative numerical entry when the account roles are established.")
    if remove:
        for i in range(len(lines) - 1):
            if lines[i].count("|") >= 2 and all(_SEPARATOR.fullmatch(cell) for cell in _cells(lines[i + 1])):
                end = i + 2
                while end < len(lines) and lines[end].count("|") >= 2:
                    end += 1
                if end > i + 2 and all(j in remove for j in range(i + 2, end)):
                    remove.update((i, i + 1))
    return tuple(issues), "\n".join(line for i, line in enumerate(lines) if i not in remove) if remove else answer
