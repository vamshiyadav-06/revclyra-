"""Stage-specific SAP identifier matchers and unified SAP technical identifier extraction."""

import re
from typing import Iterable, List, Optional, Set

_BUSINESS_TABLES = "mara|marc|vbak|vbap|ekko|ekpo|bseg|bkpf"
_FICA_TABLES = r"dfkk[a-z0-9_]+"
_FKK_OBJECTS = r"fkk[a-z0-9_]+"
_NAMESPACE = r"/[a-z0-9_]{2,}/[a-z0-9_]+"

TECH_ID_PATTERN = re.compile(
    r"\b("
    + _NAMESPACE
    + r"|fkkbix_[a-z0-9_]+|"
    + _FICA_TABLES
    + r"|"
    + _FKK_OBJECTS
    + r"|erdk|erch|but000|but020|"
    + _BUSINESS_TABLES
    + r"|v_"
    + _FKK_OBJECTS
    + r"|vkont|gpart|fpe[0-9]|fp[0-9]{2}|vk[0-9]{2}|va[0-9]{2}|vf[0-9]{2}|me[0-9]{2}[a-z]?|se[0-9]{2}[a-z]?|sm[0-9]{2}|spro|swo1|sicf)\b",
    re.IGNORECASE,
)

TCODE_PATTERN = re.compile(
    r"\b("
    + _NAMESPACE
    + r"|fkkbix_[a-z0-9_]+|fkkbi_[a-z0-9_]+|"
    + _FKK_OBJECTS
    + r"|fp[a-z0-9_]{2,8}|crmd_[a-z0-9_]+|farr_[a-z0-9_]+|wty_[a-z0-9_]+|me[0-9]{2}[a-z]?|va[0-9]{2}|vf[0-9]{2}|vk[0-9]{2}|fb[0-9]{2}|f110|se[0-9]{2}[a-z]?|sm[0-9]{2}|st[0-9]{2}|slg[0-9]|spro|swo1|sicf|miro|migo)\b",
    re.IGNORECASE,
)

TABLE_PATTERN = re.compile(
    r"\b("
    + _FICA_TABLES
    + r"|erdk|erch|but0[0-9]{2}|but0bk|"
    + _BUSINESS_TABLES
    + r"|v_"
    + _FKK_OBJECTS
    + r")\b",
    re.IGNORECASE,
)

SAP_TABLE_REGEX = re.compile(
    r"\b("
    + _FICA_TABLES
    + r"|"
    + _FKK_OBJECTS
    + r"|erdk|erch|but000|but020|"
    + _BUSINESS_TABLES
    + r")\b",
    re.IGNORECASE,
)

# Unified SAP T-code, table, namespace, and technical identifier pattern for retrieval, reranking, and evidence scoring.
UNIFIED_SAP_IDENTIFIER_PATTERN = re.compile(
    r"(?<![a-z0-9_])(" + _NAMESPACE + r")"
    r"|\b("
    + r"fkkbix_[a-z0-9_]+|fkkbi_[a-z0-9_]+|"
    + _FICA_TABLES
    + r"|"
    + _FKK_OBJECTS
    + r"|v_"
    + _FKK_OBJECTS
    + r"|erdk|erch|but0[0-9]{2}|but0bk|"
    + _BUSINESS_TABLES
    + r"|vkont|gpart|crmd_[a-z0-9_]+|farr_[a-z0-9_]+|wty_[a-z0-9_]+"
    + r"|fp[a-z0-9_]{2,8}|fpe[0-9]"
    + r"|spro|swo1|sicf|miro|migo|f110|slg[0-9]"
    + r"|[a-z]{1,2}\d{2}[a-z0-9]?"
    + r"|[a-z]{3,4}\d{1,2}[a-z0-9]?"
    + r")\b",
    re.IGNORECASE,
)

_UNDERSCORE_IDENTIFIER_PATTERN = re.compile(
    r"(?<![a-z0-9_/])([a-z][a-z0-9]*(?:_[a-z0-9]+)+)(?![a-z0-9_])",
    re.IGNORECASE,
)
_TABLE_FIELD_PATTERN = re.compile(
    r"(?<![a-z0-9_])([A-Z][A-Z0-9_]{2,15}-[A-Z][A-Z0-9_]{2,29})(?![a-z0-9_])"
)
_EXCLUDED_PREFIX_RE = re.compile(
    r"^(?:sp|sps|fps|ehp|top|step|phase|level|tier|wave|sprint|round|case|test|item|fy|cw|kw|op|nw|iso|rfc)\d",
    re.IGNORECASE,
)

SAP_EXCLUDED_TECH_TOKENS: Set[str] = {
    "b2b", "b2c", "p10", "p50", "p90", "p95", "p99", "v1", "v2", "v3", "ed1",
    "2nd", "1st", "3rd", "sap", "som", "cc", "ci", "fica", "rar", "crm", "ecc",
    "gui", "iot", "api", "erp", "rfc", "tcp", "ssl", "http", "rest", "soap",
    "json", "xml", "csv", "sql", "hana", "btp", "cdr", "bit", "cit", "sla",
    "e2e", "q1", "q2", "q3", "q4", "24x7", "2020", "1909", "404", "500", "100",
    "http2", "http200", "http400", "http404", "http500", "utf8", "utf16",
    "sha1", "sha256", "md5", "oauth2", "tls12", "tls13", "ipv4", "ipv6",
    "ifrs15", "ifrs16", "asc606", "s4h", "ecc6", "bw4", "sap_all", "sap_new",
}


def extract_sap_identifiers(
    text: str,
    *,
    include_underscore: bool = True,
    include_table_field: bool = True,
    excluded: Optional[Iterable[str]] = None,
) -> List[str]:
    """Extract normalized lowercase SAP T-codes, tables, namespace objects, and technical identifiers."""
    if not text:
        return []
    skip = SAP_EXCLUDED_TECH_TOKENS if excluded is None else (SAP_EXCLUDED_TECH_TOKENS | {e.lower() for e in excluded})
    found: List[str] = []
    seen: Set[str] = set()

    def _add(raw: str) -> None:
        tok = raw.lower()
        if tok in seen or tok in skip or _EXCLUDED_PREFIX_RE.match(tok):
            return
        seen.add(tok)
        found.append(tok)

    for m in UNIFIED_SAP_IDENTIFIER_PATTERN.finditer(text):
        _add(m.group(0))
    if include_underscore:
        for m in _UNDERSCORE_IDENTIFIER_PATTERN.finditer(text):
            _add(m.group(1))
    if include_table_field:
        for m in _TABLE_FIELD_PATTERN.finditer(text):
            _add(m.group(1))
    return found


_CORRUPTED_SAP_ID_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Z]{1,4}[^\x00-\x7F\s]+[A-Z0-9_]{1,6}|[A-Z0-9_]{1,4}[^\x00-\x7F\s]+[0-9]{1,3}[A-Z0-9_]{0,4})(?![A-Za-z0-9_])"
)


def detect_corrupted_sap_identifiers(text: str) -> List[str]:
    """Detect SAP-shaped tokens corrupted with non-ASCII characters (e.g. 'F苗06' instead of 'FP06')."""
    if not text:
        return []
    seen: Set[str] = set()
    out: List[str] = []
    for m in _CORRUPTED_SAP_ID_RE.finditer(text):
        tok = m.group(1)
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


SAP_MODULE_PATTERNS = {
    "SOM": [r"\bsom\b", r"subscription\s+order\s+management", r"provider\s+order", r"solution\s+quotation", r"provider\s+contract"],
    "CC": [r"\bcc\b", r"convergent\s+charging", r"charge\s+plan", r"range\s+table", r"rating\s+logic", r"pricing\s+tree", r"core\s+tool"],
    "CI": [r"\bci[0-9]?\b", r"convergent\s+invoicing", r"billable\s+item", r"consumption\s+item", r"\bbit\b", r"\bcit\b", r"billing\s+order"],
    "FI-CA": [r"fi[- ]?ca\b", r"\bfica\b", r"contract\s+accounts?\s+receivable", r"contract\s+account", r"open\s+items?", r"dfkkop", r"payment\s+lot"],
    "RAR": [r"\brar\b", r"revenue\s+accounting", r"\brai\b", r"\bpob\b", r"\bssp\b", r"ifrs\s*15", r"standalone\s+selling\s+price", r"performance\s+obligation"],
    "RAP": [r"\brap\b", r"abap\s+restful", r"behavior\s+definition", r"cds\s+view"],
    "Security": [r"authorization", r"pfcg", r"fiori\s+catalog", r"security\s+role"],
}

_COMPILED_MODULE_PATTERNS = {
    mod: [re.compile(p, re.IGNORECASE) for p in patterns]
    for mod, patterns in SAP_MODULE_PATTERNS.items()
}


def detect_sap_modules(text: str) -> List[str]:
    """Detect SAP BRIM/related modules mentioned in query, filename, section, or chunk text."""
    if not text:
        return []
    # Normalize underscores to spaces so filenames like SAP_BRIM_CC_RAG_Knowledge_Base.pdf match word boundaries.
    normalized = text.lower().replace("_", " ")
    detected: List[str] = []
    for mod, patterns in _COMPILED_MODULE_PATTERNS.items():
        if any(p.search(normalized) for p in patterns):
            detected.append(mod)
    return detected


_UPPER_SAP_FIELD_RE = re.compile(r"(?<![A-Za-z0-9_/-])([A-Z][A-Z0-9_]{3,14})(?![A-Za-z0-9_])")
_NON_FIELD_UPPER_WORDS: Set[str] = {
    "what", "when", "where", "which", "while", "with", "from", "into", "that", "this", "these", "those",
    "have", "does", "used", "using", "explain", "describe", "compare", "show", "tell", "give", "find",
    "display", "post", "clear", "reverse", "create", "change", "edit", "manage", "list", "check",
    "table", "field", "status", "values", "value", "document", "documents", "account", "accounts",
    "item", "items", "transaction", "code", "tcode", "system", "module", "process", "data",
    "fica", "fi-ca", "brim", "hana", "s4hana", "fiori", "abap", "ifrs", "gaap", "note", "true", "false",
    "null", "none", "only", "also", "both", "each", "more", "most", "some", "such", "than", "then",
}


def extract_query_sap_identifiers(query: str) -> List[str]:
    """Extract SAP identifiers from a user query, including uppercase SAP field/table tokens (e.g. OPBEL, AUGST)."""
    base = extract_sap_identifiers(query)
    seen = set(base)
    out = list(base)
    if not query:
        return out
    # Only extract all-caps field-shaped tokens when the query itself is mixed-case (not an ALL-CAPS shout).
    if any(ch.islower() for ch in query):
        for m in _UPPER_SAP_FIELD_RE.finditer(query):
            raw = m.group(1)
            low = raw.lower()
            if low in seen or low in SAP_EXCLUDED_TECH_TOKENS or low in _NON_FIELD_UPPER_WORDS:
                continue
            if _EXCLUDED_PREFIX_RE.match(low):
                continue
            seen.add(low)
            out.append(low)
    return out


_EVAL_QUESTION_RE = re.compile(r"\[expected\s+t-?code\s*:", re.IGNORECASE)
_NUMBERED_Q_RE = re.compile(r"^\s*\d+\.\s+.+\?\s*(?:\[expected|$)", re.IGNORECASE | re.MULTILINE)


def is_evaluation_question_chunk(text: str, document_name: str = "") -> bool:
    """True when a chunk is primarily a synthetic evaluation/quiz question list rather than documentation."""
    t_low = (text or "").lower()
    d_low = (document_name or "").lower()
    if _EVAL_QUESTION_RE.search(t_low) or "rag retrieval questions" in t_low:
        return True
    if "rag_retrieval_evaluation" in d_low:
        return True
    if len(_NUMBERED_Q_RE.findall(text or "")) >= 2:
        return True
    return False


_INDEX_SEMICOLON_CODES_RE = re.compile(r"(?:;\s*/?[A-Z][A-Z0-9_]{1,18}){5,}")
_HAS_CODE_DESC_PAIR_RE = re.compile(
    r"(?:^\s*/?[A-Z][A-Z0-9_]{1,25}\s*[—–\-|:]\s*[A-Za-z]{3,}|app\s+id\s*:\s*/?[A-Z0-9_]+)",
    re.IGNORECASE | re.MULTILINE,
)


def is_index_or_toc_chunk(text: str) -> bool:
    """True when a chunk is a bare identifier list/index without meaningful identifier-to-description mappings."""
    if not text:
        return False
    if _HAS_CODE_DESC_PAIR_RE.search(text):
        return False
    if _INDEX_SEMICOLON_CODES_RE.search(text):
        return True
    if re.search(r"\b\d+\s+detailed\s+t-?codes?\b", text, re.IGNORECASE):
        return True
    return False


def is_boilerplate_only_chunk(text: str) -> bool:
    """True when a chunk consists of generic SE11/integration footer boilerplate without an identifier definition."""
    t_low = (text or "").strip().lower()
    if not t_low:
        return True
    if t_low.startswith("from the t-code. use se11") and "exact t-code:" not in t_low:
        return True
    if "related identifiers detected in source note:" in t_low and "exact t-code:" not in t_low:
        return True
    return False


def has_explicit_identifier_definition(text: str, identifier: str) -> bool:
    """True when `text` explicitly defines or explains `identifier` (not merely an eval question or bare mention)."""
    if not text or not identifier:
        return False
    if is_evaluation_question_chunk(text) or is_boilerplate_only_chunk(text):
        return False
    esc = re.escape(identifier)
    # 1. Structured reference header/row: "Exact T-Code: FP03", "FP03 — ...", "FPE3 | Display...", "App ID: FKKINV_REV_S", "Purpose - FKKBIX_S: ..."
    if re.search(
        rf"(?:exact\s+t-?code\s*:\s*{esc}\b|app\s+id\s*:\s*{esc}\b|purpose\s*[-:]\s*{esc}\s*:\s*\S|"
        rf"^\s*[•*\-\d.)]*\s*{esc}\s*[—–\-|:]\s*[A-Za-z])",
        text,
        re.IGNORECASE | re.MULTILINE,
    ):
        return True
    # 1b. Multi-line table card: standalone identifier line followed by a descriptive line
    if re.search(rf"^\s*(?i:{esc})\s*\r?\n\s*[A-Z][a-z][^\r\n]{{4,}}", text, re.MULTILINE):
        return True
    # 2. Inline parenthetical definition: "document number (OPBEL)" or "OPBEL (document number)"
    if re.search(rf"(?:\(\s*{esc}\s*\)|{esc}\s*\([^)]{{3,80}}\))", text, re.IGNORECASE):
        return True
    # 3. Functional/descriptive sentence around the identifier
    if re.search(
        rf"\b{esc}\b[^.\n]{{0,120}}\b(?:is\s+(?:used|a|the)|displays?|posts?|clears?|reverses?|manages?|"
        rf"recalls?|submits?|transfers?|creates?|changes?|maintains?|stores?|contains?|represents?|"
        rf"indicates?|identifies?|determines?|status|number|header|items?)\b"
        rf"|\b(?:transaction|t-?code|table|field|structure|function\s+module|report|program)\s+{esc}\b",
        text,
        re.IGNORECASE,
    ):
        return True
    return False
