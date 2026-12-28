"""
Claim-level validation of SAP technical identifiers against retrieved evidence.

The validator answers a narrower question than "does this identifier exist?":
it checks whether the *specific claim made about* a transaction, table, field,
navigation path, report, API or SAP Note is established by a retrieved passage.

Design rules (enforced here, relied on by grounding_service):
- An identifier that is absent from the retrieved evidence is "unverified", never
  "invalid": the knowledge base is not a complete catalogue of SAP objects.
- A transaction that exists does not support every operation; the operation and
  its object must appear together with the identifier in the evidence.
- A field's meaning is never inferred from its name; the scope stated by the
  evidence (table, organizational level, process) bounds what may be claimed.
- Navigation paths must appear, in order, in a single evidence passage.
- Direct database edits are never accepted as a normal maintenance procedure.
- The curated entity registry only shows that an identifier is a known SAP object;
  it is never treated as evidence for a claim.
"""

import re
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from backend.app.services.sap_entity_service import SAP_TECHNICAL_ENTITIES, sap_entity_service

# ---------------------------------------------------------------------------
# Identifier extraction
# ---------------------------------------------------------------------------

# Uppercase transaction/table-shaped tokens: XK02, FD02, KNB1, BUT000, FKLOCK2, OX18, F110, FP08MP.
_CODE_TOKEN = re.compile(r"(?<![A-Za-z0-9_/-])([A-Z]{1,6}[0-9]{1,3}[A-Z0-9]{0,3})(?![A-Za-z0-9_])")
# All-alpha SAP FI-CA / BRIM identifiers without digits or underscores: FKKBIXREP, DFKKKO, DFKKOP...
_SAP_PREFIX_CODE = re.compile(r"(?<![A-Za-z0-9_/-])((?:DFKK|FKK)[A-Z0-9]{2,})(?![A-Za-z0-9_])")
# Known all-alpha SAP T-codes in the approved entity catalogue (e.g. FPMA, SPRO, FPREL, FPCOPARA)
_ALPHA_UPPER_TOKEN = re.compile(r"(?<![A-Za-z0-9_/-])([A-Z]{4,12})(?![A-Za-z0-9_])")
# Underscore identifiers: CVP_XBLCK_B, FKKBIX_BIT_MON, BAPI_BUPA_CENTRAL_CHANGE.
_UNDERSCORE_TOKEN = re.compile(r"(?<![A-Za-z0-9_/])([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)(?![A-Za-z0-9_])")
# Namespace objects: /1FE/BIT_CREATE.
_NAMESPACE_TOKEN = re.compile(r"(?<![A-Za-z0-9_])(/[A-Z0-9]{2,}/[A-Z0-9_]+)", re.IGNORECASE)
# TABLE-FIELD notation: KNB1-SPERR.
_TABLE_FIELD_TOKEN = re.compile(r"(?<![A-Za-z0-9_])([A-Z][A-Z0-9_]{2,15})-([A-Z][A-Z0-9_]{2,29})(?![A-Za-z0-9_])")
# Explicitly typed mentions, including short codes such as "transaction BP".
_TYPED_MENTION = re.compile(
    r"\b(transaction(?:\s+code)?|t-?code|tcode|database\s+table|table|field|report|program|bapi|function\s+module|"
    r"api|fiori\s+(?:app|application)|business\s+object|configuration\s+object|config(?:uration)?\s+object)\s+"
    r"[\"'`(]?([A-Za-z][A-Za-z0-9_/]{1,39})",
    re.IGNORECASE,
)
_SAP_NOTE = re.compile(r"\b(?:SAP\s+)?(?:Note|KBA)s?\s*(?:#|no\.?|number)?\s*(\d{6,7})\b", re.IGNORECASE)
_PATH_SEPARATOR = re.compile(r"\s*(?:->|→|=>|>>|›|\s>\s)\s*")

# Shapes that look like codes but are standards, releases, metrics or prose.
_EXCLUDED_CODES = {
    "IFRS15", "IFRS16", "ASC606", "SHA256", "SHA1", "MD5", "UTF8", "UTF16", "E2E", "B2B", "B2C",
    "P10", "P50", "P90", "P95", "P99", "COVID19", "HTTP2", "HTTP200", "HTTP400", "HTTP404", "HTTP500",
    "OAUTH2", "TLS12", "TLS13", "IPV4", "IPV6", "S4H", "ED1", "GDPR", "ILM", "IMG", "SAP", "ECC6", "BW4",
}
_EXCLUDED_CODE_PREFIX = re.compile(
    r"^(?:SP|SPS|FPS|EHP|TOP|STEP|PHASE|LEVEL|TIER|WAVE|SPRINT|ROUND|CASE|TEST|ITEM|FY|CW|KW|OP|NW|ISO|RFC)\d",
)
_EXCLUDED_UNDERSCORE = {"SAP_ALL", "SAP_NEW"}
_NOT_IDENTIFIER_WORDS = {
    "the", "a", "an", "this", "that", "these", "those", "data", "code", "codes", "is", "are", "to", "in",
    "and", "or", "for", "with", "level", "settings", "maintenance", "view", "views", "entries", "entry",
}

IDENTIFIER_TYPE_HINTS = (
    ("transaction", re.compile(r"\b(transaction(?:\s+code)?|t-?code|tcode)\s*$", re.IGNORECASE),
     re.compile(r"^\s*(transaction|t-?code|tcode)\b", re.IGNORECASE)),
    ("table", re.compile(r"\b(database\s+table|table)\s*$", re.IGNORECASE),
     re.compile(r"^\s*(database\s+)?table\b", re.IGNORECASE)),
    ("field", re.compile(r"\b(field|flag|indicator)\s*$", re.IGNORECASE),
     re.compile(r"^\s*(field|flag|indicator)\b", re.IGNORECASE)),
    ("report", re.compile(r"\b(report|program)\s*$", re.IGNORECASE),
     re.compile(r"^\s*(report|program)\b", re.IGNORECASE)),
    ("bapi", re.compile(r"\bbapi\s*$", re.IGNORECASE), re.compile(r"^\s*bapi\b", re.IGNORECASE)),
    ("function_module", re.compile(r"\bfunction\s+module\s*$", re.IGNORECASE), re.compile(r"^\s*function\s+module\b", re.IGNORECASE)),
    ("fiori_app", re.compile(r"\bfiori\s+(?:app|application)\s*$", re.IGNORECASE), re.compile(r"^\s*fiori\s+(?:app|application)\b", re.IGNORECASE)),
    ("business_object", re.compile(r"\bbusiness\s+object\s*$", re.IGNORECASE), re.compile(r"^\s*business\s+object\b", re.IGNORECASE)),
    ("configuration_object", re.compile(r"\b(?:config|configuration)\s+object\s*$", re.IGNORECASE), re.compile(r"^\s*(?:config|configuration)\s+object\b", re.IGNORECASE)),
    ("api", re.compile(r"\bapi\s*$", re.IGNORECASE), re.compile(r"^\s*api\b", re.IGNORECASE)),
)


@dataclass
class Identifier:
    value: str          # canonical uppercase form
    id_type: str        # transaction | table | field | table_field | report | api | sap_note | identifier
    start: int = 0
    end: int = 0


def _typed_from_context(text: str, start: int, end: int) -> Optional[str]:
    before = text[max(0, start - 30):start]
    after = text[end:end + 25]
    for id_type, before_rx, after_rx in IDENTIFIER_TYPE_HINTS:
        if before_rx.search(before) or after_rx.search(after):
            return id_type
    return None


def _is_excluded_code(token: str) -> bool:
    return token in _EXCLUDED_CODES or bool(_EXCLUDED_CODE_PREFIX.match(token)) or len(token) < 3


def extract_identifiers(text: str) -> List[Identifier]:
    """Extract SAP technical identifiers with a best-effort type from local context."""
    if not text:
        return []
    found: Dict[str, Identifier] = {}

    def add(value: str, start: int, end: int, default_type: str) -> None:
        canonical = value.strip().upper()
        if not canonical or canonical.lower() in _NOT_IDENTIFIER_WORDS:
            return
        id_type = _typed_from_context(text, start, end) or default_type
        if id_type == "identifier":
            entity = sap_entity_service.lookup_entity(canonical)
            if entity and entity.get("type") in ("tcode", "table"):
                id_type = "transaction" if entity["type"] == "tcode" else "table"
        if canonical.startswith("BAPI_"):
            id_type = "bapi"
        existing = found.get(canonical)
        if existing is None or (existing.id_type == "identifier" and id_type != "identifier"):
            found[canonical] = Identifier(canonical, id_type, start, end)

    for m in _TABLE_FIELD_TOKEN.finditer(text):
        table, fld = m.group(1), m.group(2)
        if f"{table}-{fld}" in {"FI-CA", "FI-GL", "FI-AR", "FI-AP"}:
            continue
        add(f"{table}-{fld}", m.start(), m.end(), "table_field")
    for m in _NAMESPACE_TOKEN.finditer(text):
        add(m.group(1), m.start(1), m.end(1), "identifier")
    for m in _UNDERSCORE_TOKEN.finditer(text):
        if m.group(1) not in _EXCLUDED_UNDERSCORE:
            add(m.group(1), m.start(1), m.end(1), "identifier")
    for m in _CODE_TOKEN.finditer(text):
        if not _is_excluded_code(m.group(1)):
            add(m.group(1), m.start(1), m.end(1), "identifier")
    for m in _SAP_PREFIX_CODE.finditer(text):
        if not _is_excluded_code(m.group(1)):
            add(m.group(1), m.start(1), m.end(1), "identifier")
    for m in _ALPHA_UPPER_TOKEN.finditer(text):
        tok = m.group(1)
        if not _is_excluded_code(tok) and sap_entity_service.lookup_entity(tok) is not None:
            add(tok, m.start(1), m.end(1), "identifier")
    for m in _TYPED_MENTION.finditer(text):
        kind, token = m.group(1).lower(), m.group(2)
        if token.lower() in _NOT_IDENTIFIER_WORDS:
            continue
        # Typed mentions only add identifiers written as codes ("transaction BP"),
        # never ordinary words ("table of contents", "transaction data").
        if not (token.isupper() or re.search(r"[_/0-9]", token)):
            continue
        id_type = (
            "transaction" if kind.startswith(("transaction", "t-code", "tcode", "t code"))
            else "table" if "table" in kind
            else "field" if kind == "field"
            else "report" if kind in ("report", "program")
            else "bapi" if kind == "bapi"
            else "function_module" if kind == "function module"
            else "fiori_app" if kind.startswith("fiori")
            else "business_object" if kind == "business object"
            else "configuration_object" if "object" in kind
            else "api"
        )
        canonical = token.upper()
        if canonical not in found or found[canonical].id_type == "identifier":
            found[canonical] = Identifier(canonical, id_type, m.start(2), m.end(2))
    for m in _SAP_NOTE.finditer(text):
        key = f"NOTE {m.group(1)}"
        found[key] = Identifier(key, "sap_note", m.start(), m.end())
    return sorted(found.values(), key=lambda ident: ident.start)


def extract_navigation_paths(text: str) -> List[List[str]]:
    """Return arrow-separated menu/IMG paths with at least three segments."""
    paths: List[List[str]] = []
    for line in re.split(r"[\n;]", text or ""):
        if not _PATH_SEPARATOR.search(line):
            continue
        segments = [_strip_lead_in(s.strip(" .:*`\"'()[]")) for s in _PATH_SEPARATOR.split(line)]
        segments = [s for s in segments if s and len(s) <= 90]
        if len(segments) >= 3:
            paths.append(segments)
    return paths


def _strip_lead_in(segment: str) -> str:
    # "Go to SPRO" / "Navigate to Logistics" -> keep the menu node only.
    segment = re.sub(
        r"^.*?\b(?:[Gg]o\s+to|[Nn]avigate\s+to|[Cc]hoose|[Ss]elect|[Oo]pen|[Ff]ollow|[Pp]ath:?|[Mm]enu:?|via|under)\s+(?=[A-Z])",
        "", segment,
    )
    segment = re.sub(r"^[Ii]n\s+(?=[A-Z])", "", segment)
    segment = re.sub(r"\s*\[E\d+(?:\s*,\s*E\d+)*\]", "", segment)
    segment = re.sub(r"\s*\((?:transaction\s+)?[A-Z0-9_]{2,}\)\s*$", "", segment)
    return segment.strip(" .:,")


# ---------------------------------------------------------------------------
# Claim analysis helpers
# ---------------------------------------------------------------------------

_STOP = {
    "the", "a", "an", "of", "to", "in", "on", "at", "for", "with", "via", "using", "by", "from", "and", "or",
    "is", "are", "be", "been", "can", "could", "should", "must", "will", "would", "may", "might", "it", "its",
    "this", "that", "these", "those", "you", "your", "we", "our", "then", "there", "which", "when", "where",
    "as", "into", "use", "used", "transaction", "table", "field", "sap", "s/4hana", "through", "also", "any",
    "not", "only", "if", "has", "have", "was", "were", "do", "does", "done", "per", "all", "such",
    "their", "them",
}
# Words that only label an identifier as a transaction ("Transaction code: X", "T-code: X"); they state nothing the
# evidence has to repeat in the same spelling.
_TRANSACTION_LABEL = re.compile(r"\b(?:transaction\s+codes?|t[-\s]?codes?)\b", re.IGNORECASE)
# Text before an identifier that names it as the transaction: "Transaction code: X", "**T-code:** `X`", "The transaction
# code used to monitor items is X", and the later codes of such a list. The label must be the subject of the sentence,
# so "Tables read by the transaction: X" and "The transaction data table is X" do not match.
_TRANSACTION_SUBJECT = re.compile(
    r"^[\W\d_]*(?:(?:the|a|this|your|sap|correct|standard|main|primary|required|relevant|recommended)\s+)*"
    r"(?:transaction(?:\s+codes?|s)?|t[-\s]?codes?)\b"
    r"(?P<middle>(?:(?!\b(?:tables?|fields?|structures?|is|are)\b)[^:;|])*?)"
    r"(?:\b(?:is|are)\b|:|\s[\u2013\u2014-]\s)[\s*`'\":(]*"
    r"(?:(?-i:/?[A-Z][A-Z0-9_/]+)[\s*`'\")]*(?:,|/|&|\band\b|\bor\b)[\s*`'\"(]*)*$",
    re.IGNORECASE,
)
_RUN_DIRECTLY = re.compile(r"\b(?:run|execute|launch)\s+[*`'\"]*$", re.IGNORECASE)
# What a passage calls the identifier: a catalogue card ("X SAP BRIM RAR | Database table | ...") or plain wording.
_EVIDENCE_TABLE_LABEL = (r"(?:\b(?:database\s+)?table\s+{id}(?![A-Za-z0-9_])|"
                         r"(?<![A-Za-z0-9_/]){id}(?:[^|.\d_]{{0,90}}\|\s*|\s+is\s+an?\s+)(?:database\s+)?table\b)")
_EVIDENCE_TRANSACTION_LABEL = (r"(?:\b(?:transaction(?:\s+code)?|t-?code)\s*:?\s+{id}(?![A-Za-z0-9_])|"
                               r"(?<![A-Za-z0-9_/]){id}(?:[^|.\d_]{{0,90}}\|\s*|\s+is\s+an?\s+)"
                               r"(?:app\s*/\s*)?(?:sap\s+gui\s+)?(?:transaction|t-?code)\b)")
# A launch step only says to open a transaction ("Run transaction X", "Enter X in the command field").
_LAUNCH_VERB = re.compile(r"\b(?:run|execute|open|launch|start|call|access|enter|navigate|go)\b", re.IGNORECASE)
_LAUNCH_WORDS = {
    "run", "execute", "open", "launch", "start", "call", "access", "enter", "navigate", "type", "press", "choose",
    "select", "log", "logon", "login", "command", "box", "bar", "menu", "screen", "easy", "gui", "system", "client",
    "environment", "landscape", "application", "brim", "rar", "ecc", "erp", "add-on", "fi-ca", "fi-ra", "first", "next",
    "again",
}
# Words for the kind of tool; a launch step may use one only when the evidence uses it for this identifier.
_TOOL_WORDS = {"monitor", "workbench", "cockpit", "dashboard", "report"}
_OBJECT_STOP_AT = {
    "via", "using", "with", "through", "by", "in", "on", "at", "from", "for", "so", "and", "then", "which",
    "that", "where", "when", "because", "if", "once", "after", "before", "transaction", "tcode", "t-code", "under",
}
_AUXILIARIES = {"can", "be", "is", "are", "was", "were", "should", "must", "will", "may", "been", "being", "to"}

OPERATION_FAMILIES: Dict[str, re.Pattern] = {
    "unblock": re.compile(r"\b(unblock\w*|unlock\w*|remov\w+|lift\w*|delet\w+|reset\w*|deactivat\w+|undo\w*|"
                          r"clear(?:s|ed|ing)?(?=\s+(?:the\s+)?(?:[\w-]+\s+){0,3}(?:block|lock|flag|indicator)s?\b))\b"),
    "maintain": re.compile(r"\b(maintain\w*|chang\w+|edit\w*|modif\w+|updat\w+|adjust\w*)\b"),
    "create": re.compile(r"\b(creat\w+|generat\w+|activat\w+)\b"),
    "display": re.compile(r"\b(display\w*|view\w*|see|show\w*|inspect\w*|identif\w+|listed|listing|monitor\w*|"
                          r"look\s+up|find|evaluat\w+|track\w*|review\w*|investigat\w+|inquir\w+)\b"),
    "post": re.compile(r"\b(post(?:s|ed|ing)?|book(?:s|ed|ing)?)\b"),
    "clear": re.compile(r"\b(clear(?:s|ed|ing)?|settl\w+)\b"),
    "reverse": re.compile(r"\b(revers\w+|cancel\w*|storno\w*)\b"),
    "submit_recall": re.compile(r"\b(submit\w*|recall\w*|collect\w*)\b"),
    "reconcile": re.compile(r"\b(reconcil\w+|adjust\w*)\b"),
    "extract": re.compile(r"\b(extract\w*|export\w*|archiv\w+)\b"),
    "bill": re.compile(r"\b(bill(?:s|ed|ing)?)\b"),
    "invoice": re.compile(r"\b(invoic(?:e|es|ed|ing))\b"),
}
# Other words the evidence may use for a claimed operation. They are not operation words themselves: "check" and "set"
# are too common in answers to be read as the claim.
_SAME_OPERATION = {
    "display": re.compile(r"\bcheck\w*\b"),
    "reconcile": re.compile(r"\bcompar\w+\b"),
    "maintain": re.compile(r"\bset(?:s|ting)?\b"),
}
# Everyday words for one purpose outside the operation families: a claim may use any word of its group.
_SAME_PURPOSE = tuple(re.compile(rf"\b(?:{words})\w*", re.IGNORECASE) for words in (
    "transfer|mov(?:e|ing)|send|sent|shift|replicat|cop(?:y|ie)|synchroni[sz]",
    "compar|match|reconcil",
    "check|verif|validat|analy[sz]|compar|reconcil|" + OPERATION_FAMILIES["display"].pattern[3:-3],
    "upload|import(?!an)|load",
    "calculat|determin|comput",
    "clos(?:e|ing)|finali[sz]|lock",
    "group|combin|bundl",
    "reprocess|repeat|restart|process",
    "find|locat|search",
    "mark|flag|set(?!tl)|prepar",
    "open|access|reach",
    "prepar|creat|generat",
    "post(?!pon)|book|record",
    "archiv|stor(?:e|ing)",
    "clean|delet|remov|purg",
    "print",
    "perform|execut|run|start|carr(?:y|ie)|process",
    "manag|handl|maintain|administer|process",
))
# Words that only say something is carried out ("perform value adjustments"); they never name the object.
_PERFORM_WORDS = {"perform", "performing", "execute", "executing", "run", "running", "start", "starting", "carry",
                  "carrying", "out", "let", "lets", "allow", "allows", "enable", "enables"}
_RELEASE_VERB = re.compile(r"\breleas\w+\b")
# Object words that qualify without distinguishing ("reverse a *posted* document" is the document FP08 reverses;
# a "mass run" and a "mass activity" are the same run). They are not required in the evidence unless nothing
# else names the object.
_OBJECT_QUALIFIERS = {"posted", "existing", "specific", "selected", "given", "particular", "relevant",
                      "corresponding", "respective", "certain"}
_PROCESS_NOUNS = {"run", "job", "activity", "processing", "execution"}
# Module scope ("an FI-CA document") is usually stated once per section rather than in every entry; it must
# appear in the evidence window around the identifier, not necessarily in the same clause.
_MODULE_SCOPE = {"fi-ca", "fica", "fi-ra", "rar", "som", "brim", "crm", "ecc"}
# Standard SAP BRIM abbreviations, expanded in both the claim and the evidence.
_ABBREVIATIONS = {
    "bit": ("billable", "item"),
    "cit": ("consumption", "item"),
    "rai": ("revenue", "accounting", "item"),
    "bp": ("business", "partner"),
}
# "FP08 — Reverse ...", "Purpose - FARR_RAI_MON: ...", "Query intents → FPVA: ...": the identifier labels the text
# that follows it, up to the next other identifier.
_ENTRY_SEPARATOR = re.compile(r"\s*[—–:]\s*|\s+-{1,2}\s+")
_ENTRY_UNIT_SPLIT = re.compile(r"(?<=[.!?])\s+|;|→|->|\|")
_UNIT_NEGATION = re.compile(r"\b(?:not|never|cannot|no\s+longer|instead\s+of|rather\s+than)\b|n't\b", re.IGNORECASE)
_ELLIPTIC_OBJECT = re.compile(r"\b(?:one|ones|it|them)\b")
# "... replaced by FKKINV_MA": the identifier is the successor, not the unavailable object.
_SUCCESSOR_LEAD = re.compile(
    r"(?:replaced\s+(?:by|with)|replacement(?:\s+is)?|successor(?:\s+is)?|redirect\w*\s+to|instead\s+use)\s*"
    r"(?:the\s+)?(?:transaction\s+|t-?code\s+|app\s+)?$",
    re.IGNORECASE,
)
_ENTRY_ID_TYPES = ("transaction", "table", "identifier", "report", "bapi", "function_module")
_NOMINAL_SUFFIXES = ("al", "als", "ion", "ions", "ment", "ments")
_BLOCK_NOUN = re.compile(r"\b(block|blocks|lock|locks|restriction|restrictions)\b")
_INSTRUCTION = re.compile(
    r"\b(use|using|via|run|execute|go\s+to|navigate|call|open|launch|with\s+transaction|in\s+transaction)\b"
    r"|^\s*(?:to\s+\w+[^,]*,\s*)?(?:run|execute|open|go|navigate|enter|call|start|choose|select|set|clear|"
    r"remove|maintain|change)\b",
    re.IGNORECASE,
)
# "use X to <verb> ..." - the purpose of an instruction, read after the identifier.
_PURPOSE_CLAUSE = re.compile(r"\b(?:in\s+order\s+)?to\s+([a-z]{3,})\b", re.IGNORECASE)
_NOT_PURPOSE_VERBS = {"the", "this", "that", "these", "those", "your", "its", "their", "all", "each", "any", "and",
                      "for", "get", "see", "use", "run", "make", "help", "ensure", "avoid", "check"}
# The purpose stated right after the identifier: "X to compare ...", "X is used for tracking ...", "X, which lets you
# display ...". When there is one, it is the claim, and nouns or a previous step in the opening words are not.
_STATED_PURPOSE = re.compile(
    r"[\s*`'\")\],]*(?:\([^()]*\)[\s*`'\",]*)?(?:(?:and|which|that|it)\s+)*"
    r"(?:(?:is|are|can\s+be)\s+(?:used|designed|intended)\s+"
    r"|is\s+(?:the|an?)\s+(?:[a-z-]+\s+){0,2}?(?:tool|transaction|monitor|app|report)\s+(?:used\s+)?)?(?:in\s+order\s+)?"
    r"(?:to\s+|for\s+(?!(?:miss|exist|pend|outstand|remain|correspond|follow|incom|outgo|ongo|account)ing\b)"
    r"(?=[a-z]+ing\b)|(?:lets|allows|enables)\s+(?:you|users)\s+(?:to\s+)?)(?P<verb>[a-z]{3,})\b",
)
_TOPIC_HEAD = (r"(?:runs?|jobs?|errors?|issues?|problems?|failures?|mismatch(?:es)?|differences?|status(?:es)?|logs?|"
               r"process(?:es)?|dates?|periods?|activit(?:y|ies)|transactions?|t-?codes?|programs?|reports?|apps?|"
               r"screens?|cycles?)")
# Operation words used as nouns before the identifier: "reconciliation", "the RAI monitor is", "posting errors".
_TOPIC_NOUNS = (
    re.compile(r"\b(?:reconcil|revers|cancel|delet|creat|activat|deactivat|generat|modif|collect|extract)\w*"
               r"(?:ion|al)s?\b", re.IGNORECASE),
    re.compile(r"\b(?:the|an?|this|standard)\s+(?:(?!(?:can|to|will|must|should|may|you|we|user|users)\b)[\w/-]+\s+){0,3}?"
               r"(?P<noun>monitor|display|extract|report|posting|billing|invoicing|clearing)\s+"
               rf"(?:(?:for\s+[^,.;:]{{1,60}}?\s+)?(?:is|are)\b|{_TOPIC_HEAD}\b)", re.IGNORECASE),
    re.compile(r"\b(?:for|after|before|during|in|on|of|with|from)\s+(?:(?:the|an?|any|all)\s+)?(?:[\w/-]+\s+)?"
               rf"(?P<noun>posting|billing|invoicing|clearing|invoice|display)\s+{_TOPIC_HEAD}\b", re.IGNORECASE),
    re.compile(r"\b(?:other|related|similar|additional)\s+(?:[\w/-]+\s+){0,2}?(?P<noun>monitors)\b", re.IGNORECASE),
)
# A previous step or condition ("After the documents are posted, use X to ..."). A goal ("If you want to reverse ...",
# "When reversing ...") is not one: it says what the identifier is for.
_PREVIOUS_STEP = re.compile(
    r"^[\W\d_]*(?:after|before|once|during|(?:if|when)(?!\s+\w+ing\b))\s+"
    r"(?:(?!\b(?:to|want|wants|need|needs|wish)\b)[^,;:])+,", re.IGNORECASE)
_MEANING_VERB = re.compile(
    r"\b(indicates?|represents?|means|denotes?|signif(?:y|ies)|flags?|marks?|stores?|controls?|holds?|is\s+the|"
    r"is\s+a|acts\s+as|serves\s+as|determines?|is\s+set\s+when|when\s+set|is\s+blocked\s+when)\b",
    re.IGNORECASE,
)
# Scope words that widen what a field or block means beyond what a passage states.
_GENERALIZATION = re.compile(
    r"\b(universal\w*|general|generic|global\w*|central|overall|every|operational|complete|entire|whole|"
    r"all\s+(?:processes|transactions|postings|business|operations|activities|areas|organizational)|"
    r"any\s+(?:process|transaction|posting|operation|activity)|(?:business\s+partner|bp)[-\s]level|"
    r"across\s+(?:all|the\s+(?:system|company)))\b",
    re.IGNORECASE,
)
_AVAILABILITY_NEGATION = re.compile(
    r"\b(not\s+available|no\s+longer\s+(?:available|supported|used)|not\s+supported|obsolete|deprecated|"
    r"replaced\s+by|cannot\s+be\s+used|not\s+be\s+used|are\s+not\s+used|is\s+not\s+used|redirect\w*\s+to)\b",
    re.IGNORECASE,
)
# "The simplification list states that ..." - a claim about what a source says.
_ATTRIBUTION = re.compile(
    r"\b(states?\s+that|according\s+to|documents?\s+that|lists?\s+that|notes?\s+that|"
    r"(?:source|passage|documentation|guide|list|note)\s+(?:says|states|describes|indicates|documents))\b",
    re.IGNORECASE,
)
_ECC_SCOPE = re.compile(r"\b(ecc|business\s+suite|r/3|erp\s+6(?:\.0)?)\b", re.IGNORECASE)
_S4_SCOPE = re.compile(r"\bs/?4\s?hana\b|\bs4h\b", re.IGNORECASE)
_DIRECT_DB_WRITE = re.compile(
    r"(\b(?:update|modify|edit|overwrite|change|set|clear|reset|delete|blank\s+out|untick|uncheck|remove)\b[^.\n]{0,70}"
    r"\b(?:directly\s+in\s+(?:the\s+)?(?:database|table)|directly|in\s+the\s+database|database\s+table|"
    r"via\s+se16n?|with\s+se16n?|using\s+se16n?|in\s+se16n?|via\s+sql|with\s+sql|at\s+(?:the\s+)?database\s+level)\b)"
    r"|(\bse16n?\b[^.\n]{0,80}\b(?:edit|change|modify|update|set|clear|reset|delete|remove|untick|uncheck)\w*)"
    r"|(&sap_edit)|(\bupdate\s+[a-z0-9_]+\s+set\b)|(\bdebug\w*\b[^.\n]{0,60}\b(?:change|modify|overwrite)\b[^.\n]{0,30}\bvalue)",
    re.IGNORECASE,
)
_NEGATED_ADVICE = re.compile(
    r"\b(do\s+not|don't|never|avoid|must\s+not|should\s+not|shouldn't|not\s+recommended|not\s+a\s+supported|"
    r"is\s+not\s+(?:a\s+)?(?:supported|recommended)|instead\s+of|rather\s+than|unsupported)\b",
    re.IGNORECASE,
)
LIMITATION_STATEMENT = re.compile(
    r"\b(not\s+verified|unverified|could\s+not\s+be\s+(?:verified|confirmed|established)|"
    r"cannot\s+(?:be\s+)?(?:verified|confirmed|established)|could\s+not\s+(?:confirm|verify|establish)|"
    r"not\s+(?:established|confirmed|documented)\s+(?:by|in)|"
    r"(?:does|do)\s+not\s+(?:establish|confirm|document|state|specify|cover|show)|no\s+(?:retrieved\s+)?evidence|"
    r"unresolved|requires?\s+(?:confirmation|verification)|to\s+be\s+confirmed|not\s+covered\s+by|"
    r"evidence\s+(?:does\s+not|doesn't)|is\s+not\s+(?:stated|specified)\s+(?:in|by)|"
    r"not\s+(?:found|located)\s+in\s+the\s+(?:retrieved|available|internal))",
    re.IGNORECASE,
)


def _tokens(text: str) -> List[str]:
    return re.findall(r"[a-z0-9][a-z0-9_/-]*", (text or "").lower())


def _norm(token: str) -> str:
    # Plural noun -> singular only. "-ed" forms stay distinct so "blocked supplier"
    # (adjective) is not confused with "the block" (the object being removed).
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def content_terms(text: str, exclude: Iterable[str] = ()) -> List[str]:
    excluded = {e.lower() for e in exclude}
    return [_norm(t) for t in _tokens(text) if t not in _STOP and t not in excluded and len(t) > 2]


def _operation_family(text: str, anchor: Optional[int] = None) -> Optional[Tuple[str, re.Match]]:
    """Operation verb of the clause; with an anchor, the verb nearest the identifier wins
    (so "the simplification list states ... removed via XK02" resolves to "removed")."""
    lowered = re.sub(
        r"convergent\s+(?:invoicing|charging|mediation)",
        lambda m: " " * len(m.group(0)),
        (text or "").lower(),
    )

    def distance(m: re.Match) -> int:
        return m.start() if anchor is None else min(abs(m.start() - anchor), abs(m.end() - anchor))

    best: Optional[Tuple[str, re.Match]] = None
    for family, rx in OPERATION_FAMILIES.items():
        for m in rx.finditer(lowered):
            if best is None or distance(m) < distance(best[1]):
                best = (family, m)
    if _BLOCK_NOUN.search(lowered):
        for rel in _RELEASE_VERB.finditer(lowered):
            if best is None or distance(rel) < distance(best[1]):
                best = ("unblock", rel)
    return best


def _mask_parentheses(text: str) -> str:
    """Blank out parenthesised segments (nested ones included), keeping every other offset unchanged."""
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"\([^()]*\)", lambda m: " " * len(m.group(0)), text)
    return text


# "X posts invoices": an action in the third person with its object right after the identifier states the purpose as
# well. "After X runs, ...", "X runs in the background" and "X runs are scheduled" name no object.
_DIRECT_PURPOSE = re.compile(
    r"[\s*`'\")\],]*(?:\([^()]*\)[\s*`'\"]*)?(?:\s|[:\u2013\u2014-]\s+)(?P<verb>[a-z]{3,}s)\s+"
    r"(?!(?:in|on|at|as|by|for|with|from|to|and|or|but|every|daily|once|again|when|if|after|before|until|successfully|"
    r"is|are|was|were|can|may|must|should|will|have|has|do|does|not)\b)(?=[\w*`/])")


def _is_action(verb: str) -> bool:
    return any(rx.fullmatch(verb) for rx in (*OPERATION_FAMILIES.values(), *_SAME_PURPOSE))


def _stated_purpose(sentence: str, identifier: str) -> Tuple[Optional[re.Match], int]:
    """(the purpose stated directly after a mention of the identifier, the start of that mention)."""
    for m in re.finditer(rf"(?<![A-Za-z0-9_]){re.escape(identifier)}(?![A-Za-z0-9_])", sentence, re.IGNORECASE):
        purpose = _STATED_PURPOSE.match(sentence, m.end())
        if purpose and purpose.group("verb") not in _STOP:
            return purpose, m.start()
        direct = _DIRECT_PURPOSE.match(sentence, m.end())
        if direct and _is_action(direct.group("verb")):
            return direct, m.start()
    return None, -1


def _mask_opening_topic(sentence: str, start: int) -> str:
    """Blank out, before the identifier, operation words that only name a topic, a tool or a previous step."""
    opening = sentence[:start]

    def blank(span: Tuple[int, int]) -> None:
        nonlocal opening
        opening = opening[:span[0]] + " " * (span[1] - span[0]) + opening[span[1]:]

    previous = _PREVIOUS_STEP.match(opening)
    if previous:
        blank(previous.span())
    for rx in _TOPIC_NOUNS:
        for m in list(rx.finditer(opening)):
            blank(m.span("noun") if "noun" in rx.groupindex else m.span())
    return opening + sentence[start:]


def _verb_stem(verb: str) -> re.Pattern:
    """The words of the evidence that state this purpose: a synonym group, else the whole verb without its ending
    ("compare", "comparing" -> "compar..."); a shorter prefix would let "trans" match "transaction"."""
    for group in _SAME_PURPOSE:
        if group.match(verb):
            return group
    if verb.endswith("ing") and len(verb) > 5:
        verb = verb[:-3]
        verb = verb[:-1] if verb[-1] == verb[-2] else verb
    elif verb.endswith("e"):
        verb = verb[:-1]
    return re.compile(rf"\b{re.escape(verb)}\w*", re.IGNORECASE)


def _names_purpose(clause: str, stem: re.Pattern, objects: Sequence[str]) -> bool:
    """The clause has the purpose verb and at least half of the words that name its object."""
    if not stem.search(clause):
        return False
    core, _ = _required_objects(objects)
    terms = _evidence_terms(clause)
    # A process noun that names the object ("dunning activities") is what tells it apart from another run of the
    # same area ("dunning proposal run"): it must be there itself, on top of the usual half of the object words.
    if any(noun not in terms for noun in _naming_process_nouns(objects)):
        return False
    return 2 * sum(1 for o in core if o in terms) >= len(core)


def _naming_process_nouns(objects: Sequence[str]) -> List[str]:
    """Process nouns that name the object rather than qualify it: "activity" everywhere except "mass activity"
    (a mass run). They never count toward the object-word thresholds; a caller may require them in addition."""
    return ["activity" for i, o in enumerate(objects)
            if o == "activity" and not (i > 0 and objects[i - 1] == "mass") and len(objects) > 1][:1]


def _object_terms(text: str, verb_match: re.Match, identifiers: Sequence[str]) -> List[str]:
    # The product name is removed from the evidence as well (_clean_operation_text); offsets stay unchanged.
    lowered = re.sub(r"convergent\s+(?:invoicing|charging|mediation)", lambda m: " " * len(m.group(0)), text.lower())
    ids = {i.lower() for i in identifiers}
    terms: List[str] = []
    tail = lowered[verb_match.end():]
    if lowered.count("(", 0, verb_match.start()) > lowered.count(")", 0, verb_match.start()):
        # The verb is inside a parenthesised title ("FPE3 (Display Document) is used to ..."): its object ends
        # with the title, so words of the main clause are not read as the title's object.
        close = tail.find(")")
        tail = tail[:close] if close >= 0 else tail
    # Noun use ("the standard monitor for inbound items"): the object follows "for".
    tail = re.sub(r"^\s*for\s+", "", tail)
    # "track and inspect inbound items", "to monitor and handle messages": both verbs share the object.
    second = re.match(r"\s*(?:and|or)\s+([a-z]+)\s+", tail)
    if second and (lowered[:verb_match.start()].endswith(" to ")
                   or any(rx.fullmatch(second.group(1)) for rx in OPERATION_FAMILIES.values())):
        tail = tail[second.end():]
    for tok in _tokens(tail)[:9]:
        if tok in _OBJECT_STOP_AT or tok in ids:
            break
        if tok in _STOP or tok in _PERFORM_WORDS or len(tok) <= 2:
            continue
        terms.append(_norm(tok))
    if not terms:
        # Passive voice: "the block can be removed via ..."
        for tok in reversed(_tokens(lowered[:verb_match.start()])[-6:]):
            if tok in ids or tok in _OBJECT_STOP_AT:
                break
            if tok in _AUXILIARIES or tok in _STOP or tok in _PERFORM_WORDS or len(tok) <= 2:
                continue
            terms.insert(0, _norm(tok))
            if len(terms) >= 4:
                break
    return terms[:5]


# ---------------------------------------------------------------------------
# Evidence windows
# ---------------------------------------------------------------------------

@dataclass
class EvidenceWindow:
    passage_index: int
    evidence_id: str
    text: str
    source_type: str
    # Offset of the mention this window is centred on, inside `text` (-1: unknown, use the first mention).
    anchor: int = -1


def passage_text(passage: Dict[str, Any]) -> str:
    return re.sub(r"\s+", " ", str(passage.get("chunk_text") or passage.get("snippet") or "")).strip()


def is_gap(passage: Dict[str, Any]) -> bool:
    return bool(passage.get("retrieval_gap")) or passage.get("source_type") == "retrieval_gap"


def evidence_id_for(passage: Dict[str, Any], index: int) -> str:
    return str(passage.get("evidence_id") or f"P{index + 1}")


def identifier_windows(identifier: str, passages: Sequence[Dict[str, Any]], radius: int = 260) -> List[EvidenceWindow]:
    """Text around each mention of `identifier`, bounded to the passage that contains it."""
    lookup = identifier.split(" ", 1)[1] if identifier.startswith("NOTE ") else identifier
    pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(lookup)}(?![A-Za-z0-9_])", re.IGNORECASE)
    windows: List[EvidenceWindow] = []
    for idx, passage in enumerate(passages):
        if is_gap(passage):
            continue
        text = passage_text(passage)
        for m in pattern.finditer(text):
            start = max(0, m.start() - radius)
            windows.append(EvidenceWindow(
                passage_index=idx,
                evidence_id=evidence_id_for(passage, idx),
                text=text[start:min(len(text), m.end() + radius)],
                source_type=str(passage.get("source_type") or ("web" if passage.get("url") else "knowledge_base")),
                anchor=m.start() - start,
            ))
    return windows


def _mention(window: str, identifier: str, anchor: int = -1) -> Optional[re.Match]:
    """The mention of `identifier` the window is centred on (the first one when the anchor is unknown)."""
    rx = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(identifier)}(?![A-Za-z0-9_])", re.IGNORECASE)
    if anchor >= 0:
        m = rx.match(window, anchor)
        if m:
            return m
    return rx.search(window)


def _clause_around(window: str, identifier: str, span: int = 160, anchor: int = -1) -> str:
    """The sentence containing the identifier inside a window (falls back to +/- span chars)."""
    m = _mention(window, identifier, anchor)
    if not m:
        return window
    left = max(window.rfind(". ", 0, m.start()), window.rfind("? ", 0, m.start()), window.rfind("! ", 0, m.start()))
    left = left + 2 if left >= 0 and m.start() - left < 400 else max(0, m.start() - span)
    right_candidates = [i for i in (window.find(". ", m.end()), window.find("? ", m.end())) if i >= 0]
    right = min(right_candidates) + 1 if right_candidates else min(len(window), m.end() + span)
    return window[left:right]


def _entry_text(window: str, identifier: str, anchor: int = -1) -> Optional[Tuple[str, str]]:
    """(title, body) when the mention labels a catalogue entry ("FP08 — Reverse FI-CA document ...",
    "Purpose - X: ...", "Query intents → X: ..."); the body ends at the next other identifier.

    Catalogue entries put the description in the sentences after the title, which the sentence-bounded clause
    misses. Text about another identifier is never part of the body."""
    m = _mention(window, identifier, anchor)
    if not m:
        return None
    sep = _ENTRY_SEPARATOR.match(window, m.end())
    if not sep or not sep.group(0).strip():
        return None
    rest = window[sep.end():sep.end() + 400]
    target = identifier.upper()
    for other in extract_identifiers(rest):
        if other.value != target and other.id_type in _ENTRY_ID_TYPES:
            rest = rest[:other.start]
            break
    title = ""
    if sep.group(0).strip() != ":":
        end = len(rest)
        for stop in (re.search(r"(?<=[.!?])\s", rest), re.search(r"\|", rest),
                     re.search(rf"(?<![A-Za-z0-9_]){re.escape(identifier)}(?![A-Za-z0-9_])", rest, re.IGNORECASE)):
            if stop:
                end = min(end, stop.start())
        title = rest[:min(end, 100)]
    return title, rest


def _evidence_terms(text: str) -> set:
    terms = {_norm(t) for t in _tokens(text)}
    for abbreviation, expansion in _ABBREVIATIONS.items():
        if abbreviation in terms:
            terms.update(expansion)
    return terms


def _required_objects(objects: Sequence[str]) -> Tuple[List[str], List[str]]:
    """(core object words the evidence must name, module-scope words the evidence window must contain)."""
    expanded: List[str] = []
    for obj in objects:
        for term in _ABBREVIATIONS.get(obj, (obj,)):
            if term not in expanded:
                expanded.append(term)
    scope = [o for o in expanded if o in _MODULE_SCOPE]
    core = [o for o in expanded if o not in _MODULE_SCOPE and o not in _OBJECT_QUALIFIERS and o not in _PROCESS_NOUNS]
    if not core:
        # Nothing else names the object: keep the qualifiers rather than accept the verb alone.
        core = [o for o in expanded if o not in _MODULE_SCOPE]
    return core, scope


def _clean_operation_text(text: str) -> str:
    """Lower-case clause with negated contrast clauses removed ("(not billing document reversal)")."""
    clause = re.sub(r"convergent\s+(?:invoicing|charging|mediation)", " ", text.lower())
    clause = re.sub(r"\(\s*(?:not|no|rather\s+than|instead\s+of)\b[^)]*\)", " ", clause)
    return re.sub(r"(?:,|;|\bbut)\s+(?:not|never|rather\s+than|instead\s+of)\b[^.]*", " ", clause)


def release_context(*texts: str) -> Dict[str, bool]:
    joined = " ".join(t for t in texts if t)
    return {"s4hana": bool(_S4_SCOPE.search(joined)), "ecc": bool(_ECC_SCOPE.search(joined))}


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

CRITICAL_STATUSES = {
    "contradicted",
    "unsafe_procedure",
    "operation_not_evidenced",
    "unverified_procedure",
    "overgeneralized_meaning",
    "meaning_not_evidenced",
    "unverified_path",
    "object_type_unverified",
    "object_type_conflict",
    "component_conflict",
}
# The sentence places the object in SAP BRIM / Convergent Invoicing (acronyms are matched case-sensitively).
_BRIM_CONTEXT = re.compile(
    r"\b(?:CI|CC|SOM|BRIM|FI-CA|FICA|BITs?|CITs?)\b"
    r"|(?i:\bconvergent\s+(?:invoicing|charging|mediation)\b|\b(?:billable|consumption)\s+items?\b"
    r"|\binvoicing\s+(?:documents?|runs?|orders?)\b|\bcontract\s+accounts?\b)"
)
# Negated or contrasting statements ("CI does not use VBRK", "unlike SD ...") are not misattributions.
_COMPONENT_CONTRAST = re.compile(
    r"\b(?:not|never|no\s+longer|instead\s+of|rather\s+than|unlike|whereas|as\s+opposed\s+to|in\s+contrast|"
    r"versus|vs\.?|compared\s+(?:with|to)|differs?|different\s+from|counterpart|equivalent)\b|n't\b",
    re.IGNORECASE,
)
# "There is no standard transaction code for X": a claim that an object does not exist. Failing to retrieve a code
# is not proof that it does not exist, so the claim needs evidence that says so.
_CODE_NOUN = r"(?:transaction(?:\s+codes?)?|t-?codes?|tcodes?|programs?|reports?)"
ABSENCE_CLAIM = re.compile(
    r"\b(?:there\s+(?:is|are|exists?)\s+no|no)\s+(?:(?:single|standard|dedicated|specific|direct|official|sap|brim|ci|"
    r"manual|user-entered|separate|one)\s+){0,4}" + _CODE_NOUN + r"\b"
    r"|\b" + _CODE_NOUN + r"\b[^.\n]{0,60}\b(?:does\s+not|doesn't|do\s+not|is\s+not|are\s+not|isn't)\s+exist\b",
    re.IGNORECASE,
)
# The sentence says it is about the retrieved material ("no transaction is listed in the documentation"), which is
# an honest statement about coverage, not a claim about SAP.
_ABSENCE_IS_ABOUT_SOURCES = re.compile(
    r"\b(?:in|by|from|within)\s+(?:the\s+|these\s+|those\s+|your\s+)?(?:retrieved|available|provided|supplied|indexed|internal|"
    r"knowledge|documentation|documents?|sources?|context|evidence|passages?|excerpts?|material|search\s+results?)\b",
    re.IGNORECASE,
)
# Statuses that do not make the sentence unsupported on their own.
NON_FAILING_STATUSES = {"verified", "qualified"}


@dataclass
class TechnicalCheck:
    claim: str
    identifier: str
    identifier_type: str
    claim_type: str          # mention | operation | field_meaning | availability | navigation_path | direct_db_update
    status: str
    reason: str
    evidence_ids: List[str] = field(default_factory=list)
    registry_known: bool = False
    operation: Optional[str] = None
    critical: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _labelled_as_transaction(sentence: str, start: int) -> bool:
    """The sentence names the identifier at `start` as the transaction ("Transaction code: X", "The T-code is X")."""
    m = _TRANSACTION_SUBJECT.match(sentence[:start])
    # "Transaction FP08: DFKKOP is updated" is about FP08; the code after the colon is not the transaction.
    return bool(m) and not extract_identifiers(m.group("middle"))


def _evidence_names_only_a_table(identifier: str, passages: Sequence[Dict[str, Any]]) -> bool:
    """The passages call the identifier a table and none of them calls it a transaction."""
    table, transaction = (re.compile(label.format(id=re.escape(identifier)), re.IGNORECASE)
                          for label in (_EVIDENCE_TABLE_LABEL, _EVIDENCE_TRANSACTION_LABEL))
    texts = [passage_text(p) for p in passages if not is_gap(p)]
    return any(table.search(t) for t in texts) and not any(transaction.search(t) for t in texts)


def _evidence_names_a_transaction(identifier: str, passages: Sequence[Dict[str, Any]]) -> bool:
    label = re.compile(_EVIDENCE_TRANSACTION_LABEL.format(id=re.escape(identifier)), re.IGNORECASE)
    return any(label.search(passage_text(p)) for p in passages if not is_gap(p))


def _documented_letter_codes(sentence: str, passages: Sequence[Dict[str, Any]]) -> List[Identifier]:
    """All-letter codes outside the registry ("SARA") look like ordinary abbreviations, so they count only when the
    sentence states what they are for and the passages call them a transaction."""
    return [Identifier(m.group(1), "identifier", m.start(1), m.end(1)) for m in _ALPHA_UPPER_TOKEN.finditer(sentence)
            if not _is_excluded_code(m.group(1)) and m.group(1).lower() not in _MODULE_SCOPE
            and _stated_purpose(sentence, m.group(1))[0] and _evidence_names_a_transaction(m.group(1), passages)]


def _is_launch_step(sentence: str, identifiers: Sequence[str], windows: Sequence[EvidenceWindow]) -> bool:
    """The sentence only says to open the transaction; any word that states a purpose or an effect disqualifies it."""
    if not _LAUNCH_VERB.search(sentence):
        return False
    rest = set(content_terms(_TRANSACTION_LABEL.sub(" ", sentence), exclude=identifiers)) - _LAUNCH_WORDS
    return rest <= _TOOL_WORDS and (not rest or any(rest <= _evidence_terms(w.text) for w in windows))


def _registry_known(identifier: str) -> bool:
    try:
        return sap_entity_service.is_known_sap_identifier(identifier.lower())
    except Exception:
        return False


class SAPIdentifierValidator:
    """Validates the claim made about each technical identifier in a sentence."""

    @staticmethod
    def is_limitation_statement(sentence: str) -> bool:
        return bool(LIMITATION_STATEMENT.search(sentence or ""))

    @staticmethod
    def detect_direct_db_update(sentence: str) -> Optional[str]:
        m = _DIRECT_DB_WRITE.search(sentence or "")
        if not m or _NEGATED_ADVICE.search(sentence):
            return None
        return m.group(0)

    def validate_sentence(self, sentence: str, passages: Sequence[Dict[str, Any]], *, query: str = "") -> List[TechnicalCheck]:
        """Return one check per technical claim found in `sentence`."""
        clean = re.sub(r"\s*\[E\d+(?:\s*,\s*E\d+)*\]", "", sentence or "").strip()
        if not clean:
            return []
        limitation = self.is_limitation_statement(clean)
        checks: List[TechnicalCheck] = []

        db_write = self.detect_direct_db_update(clean)
        if db_write and not limitation:
            checks.append(TechnicalCheck(
                claim=clean, identifier=db_write[:60], identifier_type="procedure", claim_type="direct_db_update",
                status="unsafe_procedure", critical=True,
                reason="Direct database modification is presented as a procedure; supported maintenance must use "
                       "the application transaction or API documented for the object.",
            ))
        absence = self._check_absence(clean, passages, limitation)
        if absence is not None:
            checks.append(absence)
        for path in extract_navigation_paths(clean):
            checks.append(self._check_path(clean, path, passages, limitation))

        identifiers = extract_identifiers(clean)
        found = {i.value for i in identifiers}
        identifiers += [i for i in _documented_letter_codes(clean, passages) if i.value not in found]
        id_values = [i.value for i in identifiers]
        for ident in identifiers:
            if ident.id_type == "identifier" and _labelled_as_transaction(clean, ident.start):
                ident.id_type = "transaction"
            conflict = self._object_type_conflict(clean, ident, passages, limitation)
            if conflict is not None:
                checks.append(conflict)
            component_conflict = self._registry_component_conflict(clean, ident, limitation)
            if component_conflict is not None:
                checks.append(component_conflict)
            object_type_check = self._check_object_type(clean, ident, passages, limitation)
            if object_type_check is not None:
                checks.append(object_type_check)
            checks.append(self._check_identifier(clean, ident, id_values, passages, query=query, limitation=limitation))
        if not limitation:
            for sm in re.finditer(r"\bstatus\s+(\d+)\s+(?:is|means|represents|denotes)\s+([A-Za-z][A-Za-z\s/-]{2,30})", clean, re.IGNORECASE):
                st_num, st_label = sm.group(1), sm.group(2).strip()
                label_terms = [t for t in content_terms(st_label) if t not in {"convergent", "invoicing", "status"}]
                if not label_terms:
                    continue
                ev_clauses = []
                for p in passages:
                    if is_gap(p):
                        continue
                    pt = passage_text(p)
                    for em in re.finditer(rf"\bstatus\s+{re.escape(st_num)}\b[^,.;\n]*", pt, re.IGNORECASE):
                        ev_clauses.append(em.group(0).lower())
                if ev_clauses and not any(all(t in ec for t in label_terms) for ec in ev_clauses):
                    checks.append(TechnicalCheck(
                        claim=clean,
                        identifier=f"STATUS_{st_num}",
                        identifier_type="field",
                        claim_type="field_meaning",
                        status="meaning_not_evidenced",
                        reason=f"Status {st_num} meaning '{st_label}' conflicts with retrieved status definitions.",
                        evidence_ids=[],
                        registry_known=False,
                        critical=True,
                    ))
        return checks

    @staticmethod
    def _object_type_claim(sentence: str, identifier: str) -> Optional[Tuple[str, str]]:
        """Return an explicit nearby object-type assertion and its evidence label regex."""
        escaped = re.escape(identifier)
        labels = {
            "transaction": r"(?:t-?code|transaction(?:\s+code)?)",
            "table": r"(?:database\s+table|table)",
            "function_module": r"function\s+module",
            "bapi": r"bapi",
            "api": r"api",
            "fiori_app": r"fiori\s+(?:app|application)",
            "business_object": r"business\s+object",
            "configuration_object": r"(?:config(?:uration)?|customizing)\s+object",
        }
        for object_type, label_pattern in labels.items():
            after = re.search(
                rf"(?i)(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])\s*(?:\(|,|is|refers\s+to|is\s+listed\s+as)?\s*"
                rf"(?:an?\s+|the\s+)?{label_pattern}\b",
                sentence,
            )
            before = re.search(
                rf"(?i)\b{label_pattern}\s+(?:named\s+|called\s+)?{escaped}(?![A-Za-z0-9_])",
                sentence,
            )
            if before:
                prefix = sentence[:before.start()].strip().lower()
                direct_classifier = re.search(
                    r"(?:\b(?:is|as|classified\s+as|identified\s+as|known\s+as)\s+(?:an?\s+|the\s+)?|"
                    r"\b(?:the|a|an)\s+)$",
                    prefix,
                )
                if prefix and not direct_classifier:
                    before = None
            if after or before:
                phrase = after.group(0) if after else before.group(0)
                if re.search(r"\b(?:not|isn't|rather\s+than)\b", phrase, re.I):
                    continue
                return object_type, label_pattern
        return None

    @staticmethod
    def _object_type_conflict(sentence: str, ident: Identifier, passages: Sequence[Dict[str, Any]],
                              limitation: bool) -> Optional[TechnicalCheck]:
        """A table presented as a transaction (or a registry transaction presented as a table).

        The registry records object types verified from SAP object catalogues, so this needs no evidence: a
        passage that merely lists the name near the word "transaction" cannot turn a table into something a user
        can run. For an object the registry does not know, the passages decide: it is a table when they call it one
        and never call it a transaction.
        Only a label written directly next to the identifier ("transaction COMM_PRODUCT", "COMM_PRODUCT
        transaction"), a label that is the subject of the sentence ("Transaction code: COMM_PRODUCT") or an
        instruction to run it counts, so "COMM_PRODUCT is a table, not a transaction" is not a conflict. A
        transaction is checked only against a preceding "table" label: "SE16 table X" names the table X.
        """
        if limitation:
            return None
        entity = SAP_TECHNICAL_ENTITIES.get(ident.value.lower())
        registered = {"tcode": "transaction", "table": "table"}.get((entity or {}).get("type"))
        source = "the verified SAP object registry"
        if entity is None and _evidence_names_only_a_table(ident.value, passages):
            registered, source = "table", "the retrieved evidence"
        if registered is None:
            return None
        presented = "table" if registered == "transaction" else "transaction"
        before_rx, after_rx = next((b, a) for kind, b, a in IDENTIFIER_TYPE_HINTS if kind == presented)
        token = re.compile(rf"(?<![A-Za-z0-9_/]){re.escape(ident.value)}(?![A-Za-z0-9_])", re.IGNORECASE)
        # "Access X: navigate to the transaction" - a launch step about X alone that calls it a transaction.
        opened_as_transaction = bool(
            re.search(r"\b(?:transaction|t-?code)\b", sentence, re.IGNORECASE)
            and not re.search(r"\btables?\b", sentence, re.IGNORECASE)
            and _is_launch_step(sentence, [ident.value], []))
        for m in token.finditer(sentence):
            # Markdown between the label and the code ("transaction `X`") does not separate them.
            before = sentence[:m.start()].rstrip(" *`'\"")
            if before_rx.search(before[-30:]) or (
                    registered == "table" and (
                        after_rx.search(sentence[m.end():m.end() + 25])
                        or _RUN_DIRECTLY.search(sentence[:m.start()])
                        or _labelled_as_transaction(sentence, m.start())
                        or opened_as_transaction)):
                return TechnicalCheck(
                    sentence, ident.value, presented, "object_type", "object_type_conflict",
                    f"{ident.value} is a {registered} in {source}, but the answer presents it as a {presented}.",
                    registry_known=entity is not None, critical=True)
        return None

    @staticmethod
    def _registry_component_conflict(sentence: str, ident: Identifier, limitation: bool) -> Optional[TechnicalCheck]:
        """A registry object of another SAP module (an SD table such as VBRK) presented as part of SAP BRIM / CI.

        Like the object-type conflict this needs no evidence: the registry records the owning module. Only entries
        with `module_aliases` are checked. A sentence that names the owning module ("SD billing documents (VBRK)",
        the SD integration), or negates/contrasts the claim, is not a misattribution.
        """
        if limitation:
            return None
        entity = SAP_TECHNICAL_ENTITIES.get(ident.value.lower()) or {}
        aliases = entity.get("module_aliases")
        if not aliases or not _BRIM_CONTEXT.search(sentence) or _COMPONENT_CONTRAST.search(sentence):
            return None
        for alias in aliases:
            flags = 0 if alias.isupper() else re.IGNORECASE
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", sentence, flags):
                return None
        return TechnicalCheck(
            sentence, ident.value, entity.get("type", "identifier"), "component", "component_conflict",
            f"{ident.value} belongs to {entity.get('component')} in the verified SAP object registry "
            f"({entity.get('description')}), but the answer presents it as part of SAP BRIM / Convergent Invoicing.",
            registry_known=True, critical=True)

    @classmethod
    def _check_object_type(cls, sentence: str, ident: Identifier, passages: Sequence[Dict[str, Any]], limitation: bool):
        claimed = cls._object_type_claim(sentence, ident.value)
        if not claimed:
            return None
        object_type, label_pattern = claimed
        if limitation:
            return TechnicalCheck(sentence, ident.value, object_type, "object_type", "qualified",
                                  "The object type is explicitly qualified as unverified.")
        token = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(ident.value)}(?![A-Za-z0-9_])", re.I)
        for index, passage in enumerate(passages):
            if is_gap(passage):
                continue
            text = passage_text(passage)
            for match in token.finditer(text):
                context = text[max(0, match.start() - 100):min(len(text), match.end() + 120)]
                if re.search(label_pattern, context, re.I):
                    return TechnicalCheck(
                        sentence, ident.value, object_type, "object_type", "verified",
                        f"The source identifies {ident.value} as {object_type}.",
                        [evidence_id_for(passage, index)],
                    )
        return TechnicalCheck(
            sentence, ident.value, object_type, "object_type", "object_type_unverified",
            f"The source does not establish that {ident.value} is a {object_type}; an identifier's shape is not evidence of its object type.",
            critical=True,
        )

    # -- negative existence claims ------------------------------------------------------

    @staticmethod
    def _check_absence(sentence: str, passages: Sequence[Dict[str, Any]], limitation: bool) -> Optional[TechnicalCheck]:
        """A sentence asserting that no transaction/program exists needs a passage that says so."""
        if limitation or not ABSENCE_CLAIM.search(sentence) or _ABSENCE_IS_ABOUT_SOURCES.search(sentence):
            return None
        for passage in passages:
            if not is_gap(passage) and ABSENCE_CLAIM.search(passage_text(passage)):
                return TechnicalCheck(
                    claim=sentence, identifier="transaction code", identifier_type="transaction", claim_type="absence",
                    status="qualified", critical=False,
                    reason="The retrieved evidence itself states that no such transaction exists.",
                )
        return TechnicalCheck(
            claim=sentence, identifier="transaction code", identifier_type="transaction", claim_type="absence",
            status="unsupported_absence", critical=True,
            reason="The answer claims that no transaction or program exists, but no retrieved passage says so; failing "
                   "to retrieve a code is not evidence that it does not exist.",
        )

    # -- navigation paths --------------------------------------------------------------

    @staticmethod
    def _check_path(sentence: str, path: List[str], passages: Sequence[Dict[str, Any]], limitation: bool) -> TechnicalCheck:
        label = " -> ".join(path)
        best_hits, best_id = 0, None
        for idx, passage in enumerate(passages):
            if is_gap(passage):
                continue
            text = passage_text(passage).lower()
            position, hits = 0, 0
            for segment in path:
                seg = re.sub(r"\s+", " ", segment.lower()).strip()
                found_at = text.find(seg, position)
                if found_at < 0:
                    break
                hits += 1
                position = found_at + len(seg)
            if hits > best_hits:
                best_hits, best_id = hits, evidence_id_for(passage, idx)
        if best_hits == len(path):
            return TechnicalCheck(sentence, label, "img_path", "navigation_path", "verified",
                                  "Every path segment appears, in order, in one evidence passage.", [best_id])
        if limitation:
            return TechnicalCheck(sentence, label, "img_path", "navigation_path", "qualified",
                                  "Path is explicitly presented as unverified.", [best_id] if best_id else [])
        return TechnicalCheck(
            sentence, label, "img_path", "navigation_path", "unverified_path", critical=True,
            reason=f"Only {best_hits} of {len(path)} path segments were found in order in a single passage; "
                   "the navigation path is not confirmed by the evidence.",
            evidence_ids=[best_id] if best_id and best_hits else [],
        )

    # -- identifiers ---------------------------------------------------------------------

    def _check_identifier(self, sentence: str, ident: Identifier, all_ids: Sequence[str],
                          passages: Sequence[Dict[str, Any]], *, query: str, limitation: bool) -> TechnicalCheck:
        identifier = ident.value
        lookup = identifier.split("-", 1)[1] if ident.id_type == "table_field" else identifier
        windows = identifier_windows(lookup, passages)
        if ident.id_type == "table_field":
            table = identifier.split("-", 1)[0]
            paired_windows = [w for w in windows if re.search(rf"\b{re.escape(table)}\b", w.text, re.IGNORECASE)]
            if windows and not paired_windows:
                return TechnicalCheck(
                    claim=sentence, identifier=identifier, identifier_type=ident.id_type, claim_type="field_meaning",
                    status="meaning_not_evidenced",
                    reason=f"Table-field relationship {table}-{lookup} is not established together in the retrieved evidence.",
                    evidence_ids=[], registry_known=_registry_known(identifier), critical=True,
                )
            windows = paired_windows
        known = _registry_known(identifier)
        window_ids = sorted({w.evidence_id for w in windows})

        def result(claim_type: str, status: str, reason: str, ids: Optional[List[str]] = None,
                   operation: Optional[str] = None) -> TechnicalCheck:
            return TechnicalCheck(
                claim=sentence, identifier=identifier, identifier_type=ident.id_type, claim_type=claim_type,
                status=status, reason=reason, evidence_ids=ids if ids is not None else window_ids,
                registry_known=known, operation=operation, critical=status in CRITICAL_STATUSES,
            )

        if limitation:
            return result("mention", "qualified", "Sentence explicitly qualifies this identifier as unverified or unresolved.")
        if _NEGATED_ADVICE.search(sentence) and not _AVAILABILITY_NEGATION.search(sentence):
            return result("mention", "qualified", "Sentence advises against this action; it is not a procedural claim.")

        # 1. Availability statements ("XK02 is not available in S/4HANA").
        if _AVAILABILITY_NEGATION.search(sentence):
            agrees = [w for w in windows if _AVAILABILITY_NEGATION.search(w.text)]
            if agrees:
                return result("availability", "verified", "Evidence states the same availability restriction.",
                              sorted({w.evidence_id for w in agrees}))
            return result("availability", "unverified", "Availability/obsolescence claim is not stated by the retrieved evidence.")

        # A parenthesised title ("FPR1 (Create Installment Plan) is used to ...") restates the name; the claim is the
        # main clause. Its verb wins when there is one (same offsets, so objects are read from the real sentence).
        # Likewise "For reconciliation issues, use X to compare ..." claims "compare", not "reconcile".
        purpose, mention = _stated_purpose(sentence, identifier)
        claim_text = _mask_opening_topic(sentence, mention) if purpose else sentence
        topic_skipped = claim_text != sentence
        anchor = mention if topic_skipped else ident.start
        op = _operation_family(_mask_parentheses(claim_text), anchor=anchor) or _operation_family(
            claim_text, anchor=anchor)
        is_instruction = bool(_INSTRUCTION.search(sentence))
        contradiction = self._availability_conflict(sentence, windows, query)

        # 2. Operation claims ("use XK02 to remove the block", "FP03 manages collection items").
        # A code outside the registry is a transaction when the evidence calls it one; only its purpose is checked.
        documented = bool(purpose) and not known and ident.id_type in (
            "identifier", "transaction") and _evidence_names_a_transaction(identifier, passages)
        is_code_shaped = documented or ident.id_type in ("transaction", "fiori_app") or (
            ident.id_type == "identifier" and (bool(re.search(r"\d", identifier)) or known)
        )
        if is_code_shaped and windows and not contradiction and _is_launch_step(sentence, all_ids, windows):
            return result("mention", "verified", f"The sentence only says to open {identifier}, which the evidence documents.")
        if op and (is_instruction or is_code_shaped):
            family, verb = op
            objects = _object_terms(sentence, verb, all_ids)
            supporting = self._operation_support(lookup, family, objects, windows)
            if contradiction and supporting and _ATTRIBUTION.search(sentence):
                return result("operation", "verified",
                              "Statement is attributed to the source that documents it; the conflicting availability "
                              "statement must be reported separately.",
                              sorted({w.evidence_id for w in supporting}), operation=family)
            if contradiction and supporting:
                return result("operation", "conflicting_evidence",
                              "One passage documents this operation, another states the identifier is not available "
                              "in the applicable release; the claim must be qualified by release.",
                              sorted({w.evidence_id for w in supporting + contradiction}), operation=family)
            if contradiction:
                return result("operation", "contradicted",
                              f"Evidence states {identifier} is not available/obsolete in the applicable release, but the "
                              "answer recommends it without restricting the claim to a release where it applies.",
                              sorted({w.evidence_id for w in contradiction}), operation=family)
            if supporting:
                return result("operation", "verified",
                              f"Evidence documents '{family}' for {identifier} with the same object ({', '.join(objects) or 'n/a'}).",
                              sorted({w.evidence_id for w in supporting}), operation=family)
            if windows:
                said = " | ".join(_clause_around(w.text, lookup)[:180] for w in windows[:2])
                return result("operation", "operation_not_evidenced",
                              f"{identifier} appears in the evidence, but not for the claimed operation "
                              f"('{family}': {' '.join(objects) or 'unspecified object'}). Evidence context: {said}",
                              operation=family)
            reason = (f"{identifier} does not appear in the retrieved evidence, so the claimed operation "
                      f"('{family}': {' '.join(objects) or 'unspecified object'}) is unverified. "
                      "This does not mean the identifier is invalid.")
            if known:
                reason += " It is a known SAP object, but existence does not establish support for this operation."
            return result("operation", "unverified_procedure", reason, [], operation=family)

        if contradiction and is_instruction:
            return result("operation", "contradicted",
                          f"Evidence states {identifier} is not available/obsolete in the applicable release.",
                          sorted({w.evidence_id for w in contradiction}))

        # 2b. An instruction whose purpose verb is outside the operation families ("use X to transfer raw data")
        # would otherwise fall through to word overlap, where shared nouns ("billable items") can pass a wrong
        # purpose. The purpose verb must appear with its object in the evidence about this identifier. After a
        # skipped topic the purpose is the only claim left, so it is checked whatever the verb or identifier type.
        purpose_only = topic_skipped or documented
        if windows and (purpose_only or (is_instruction and is_code_shaped)):
            if not purpose_only:
                purpose = _PURPOSE_CLAUSE.search(sentence, ident.end)
            verb_at = purpose.span(1) if purpose else (0, 0)
            verb = sentence[slice(*verb_at)].lower()
            if verb and (purpose_only or verb not in _NOT_PURPOSE_VERBS):
                stem = _verb_stem(verb)
                objects = _object_terms(sentence, re.compile(re.escape(verb), re.IGNORECASE).match(sentence, verb_at[0]),
                                        all_ids)
                clauses = [self._isolate_identifier_row(_clause_around(w.text, lookup, span=220, anchor=w.anchor),
                                                        lookup)
                           for w in windows]
                for w in windows:
                    entry = _entry_text(w.text, lookup, w.anchor)
                    if entry:
                        clauses.extend(u for u in _ENTRY_UNIT_SPLIT.split(entry[1])
                                       if u and not _UNIT_NEGATION.search(u))
                if not any(_names_purpose(c, stem, objects) for c in clauses):
                    said = " | ".join(c[:180] for c in clauses[:2])
                    return result("operation", "operation_not_evidenced",
                                  f"{identifier} appears in the evidence, but not for the claimed purpose "
                                  f"('{verb}': {' '.join(objects) or 'unspecified object'}). Evidence context: {said}",
                                  operation=verb)
                if purpose_only:
                    return result("operation", "verified", f"Evidence documents the stated purpose '{verb}' for "
                                  f"{identifier}.", operation=verb)

        # 3. Field/indicator meaning claims: scope and literal values must not exceed what the evidence states.
        is_field = ident.id_type in ("field", "table_field") or ("_" in identifier and ident.id_type == "identifier")
        if is_field and _MEANING_VERB.search(sentence):
            if not windows:
                return result("field_meaning", "meaning_not_evidenced",
                              f"No evidence describes {identifier}; a field's meaning cannot be inferred from its name.")
            # Verify any quoted/explicit field status or code values asserted in the claim appear in evidence windows.
            asserted_vals = re.findall(r"(?:['\"]([A-Z0-9]{1,4})['\"]|=\s*([A-Z0-9]{1,4})\b)", sentence)
            flat_vals = [v for pair in asserted_vals for v in pair if v]
            if flat_vals:
                ev_joined = " ".join(w.text for w in windows)
                missing_vals = [v for v in flat_vals if not re.search(rf"(?<![A-Za-z0-9]){re.escape(v)}(?![A-Za-z0-9])", ev_joined)]
                if missing_vals:
                    return result(
                        "field_meaning",
                        "meaning_not_evidenced",
                        f"Asserted value(s) {', '.join(missing_vals)} for {identifier} are not present in the retrieved evidence.",
                    )
            claim_general = {g.lower() for g in _GENERALIZATION.findall(sentence)}
            evidence_general = set()
            for w in windows:
                evidence_general |= {g.lower() for g in _GENERALIZATION.findall(_clause_around(w.text, lookup, 220))}
            overreach = sorted(claim_general - evidence_general)
            if overreach:
                scope = " | ".join(_clause_around(w.text, lookup, 220)[:220] for w in windows[:2])
                return result("field_meaning", "overgeneralized_meaning",
                              f"The answer widens {identifier} to '{', '.join(overreach)}', but the evidence only "
                              f"establishes it in this scope: {scope}")
            overlap = self._overlap(sentence, windows, exclude=[identifier, lookup])
            if overlap >= 0.34:
                return result("field_meaning", "verified",
                              f"Evidence describes {identifier} in the claimed sense (overlap {overlap:.2f}).")
            return result("field_meaning", "meaning_not_evidenced",
                          f"Evidence mentions {identifier}, but not with the claimed meaning (overlap {overlap:.2f}).")

        # 4. Plain mentions / descriptive claims.
        if not windows:
            if not known and _MEANING_VERB.search(sentence):
                return result(
                    "field_meaning",
                    "meaning_not_evidenced",
                    f"{identifier} is not present in the retrieved evidence and is not a verified SAP entity; "
                    "its functional definition or role cannot be asserted.",
                    [],
                )
            reason = f"{identifier} is not present in the retrieved evidence; the statement is unverified (not invalid)."
            if known:
                reason += " The identifier is a known SAP object, but its role in this statement is not evidenced."
            return result("mention", "unverified_procedure" if is_instruction else "unverified", reason, [])
        claim_clause = self._isolate_identifier_row(sentence, identifier)
        overlap = self._overlap(claim_clause, windows, exclude=[identifier, lookup], isolate_for=lookup)
        is_structured_mapping = bool(
            re.match(
                rf"^\s*[•*\-|]*\s*{re.escape(identifier)}\s*"
                rf"(?:[:—–\-|]|(?:is|executes?|performs?|runs?|handles?|stores?|contains?|displays?|monitors?|reverses?|resets?|posts?|changes?)\b)",
                claim_clause,
                re.IGNORECASE,
            )
        )
        if is_structured_mapping and known:
            entity = sap_entity_service.lookup_entity(identifier) or {}
            desc_clean = re.sub(r"convergent\s+(?:invoicing|charging|mediation)", " ", str(entity.get("description") or "").lower())
            role_ignore = {"execute", "run", "sap", "brim", "fi", "ca", "individual", "mass", "dialog", "mode", "document", "data", "process"}
            role_terms = [t for t in content_terms(desc_clean, exclude=[identifier, lookup]) if t not in role_ignore]
            sent_terms = set(content_terms(claim_clause, exclude=[identifier, lookup]))
            if role_terms and not any(rt in sent_terms or rt[:5] in " ".join(sent_terms) for rt in role_terms):
                return result(
                    "field_meaning",
                    "meaning_not_evidenced",
                    f"Claimed functional mapping for {identifier} omits its documented core role ({', '.join(role_terms[:3])}).",
                )
        if overlap >= 0.30:
            return result("mention", "verified", f"Evidence around {identifier} supports the statement (overlap {overlap:.2f}).")
        if is_structured_mapping:
            return result(
                "field_meaning",
                "meaning_not_evidenced",
                f"Evidence around {identifier} does not support the claimed functional mapping (overlap {overlap:.2f}).",
            )
        return result("mention", "weakly_supported",
                      f"{identifier} appears in the evidence, but the statement is only weakly supported (overlap {overlap:.2f}).")

    @staticmethod
    def _overlap(
        sentence: str,
        windows: Sequence[EvidenceWindow],
        exclude: Sequence[str],
        isolate_for: Optional[str] = None,
    ) -> float:
        if not content_terms(_TRANSACTION_LABEL.sub(" ", sentence), exclude=exclude):
            return 1.0   # only the identifier and its label: no statement to compare
        terms = content_terms(sentence, exclude=exclude)
        best = 0.0
        for w in windows:
            w_text = (
                SAPIdentifierValidator._isolate_identifier_row(
                    _clause_around(w.text, isolate_for, span=220, anchor=w.anchor), isolate_for)
                if isolate_for else w.text
            )
            window_terms = set(content_terms(w_text))
            best = max(best, sum(1 for t in terms if t in window_terms) / len(terms))
        return best

    @staticmethod
    def _isolate_identifier_row(raw_clause: str, identifier: str) -> str:
        """Bound a passage clause to the row/segment of `identifier`, preventing adjacent-row bleed."""
        target_up = identifier.upper()
        target_rx = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(target_up)}(?![A-Za-z0-9_])", re.IGNORECASE)
        id_types = ("transaction", "table", "identifier", "report", "bapi", "function_module")

        def _other_ids(text: str) -> List[Identifier]:
            return [o for o in extract_identifiers(text) if o.value != target_up and o.id_type in id_types]

        clause = raw_clause
        if "\n" in clause:
            lines = clause.splitlines()
            target_idx = next((i for i, ln in enumerate(lines) if target_rx.search(ln)), None)
            if target_idx is not None:
                start_ln = 0
                for i in range(target_idx - 1, -1, -1):
                    if _other_ids(lines[i]):
                        start_ln = target_idx
                        break
                end_ln = len(lines)
                for i in range(target_idx + 1, len(lines)):
                    if _other_ids(lines[i]):
                        end_ln = i
                        break
                clause = "\n".join(lines[start_ln:end_ln])

        m = target_rx.search(clause)
        if not m:
            return clause
        others = _other_ids(clause)
        start = 0
        end = len(clause)
        conj = re.compile(r"^\s*(?:,|/|or|and|vs\.?)\s*$", re.IGNORECASE)
        for o in others:
            if o.end <= m.start():
                if not conj.match(clause[o.end:m.start()]):
                    start = max(start, m.start())
            elif o.start >= m.end():
                if not conj.match(clause[m.end():o.start]):
                    end = min(end, o.start)
                    break
        return clause[start:end]

    @staticmethod
    def _operation_support(identifier: str, family: str, objects: Sequence[str],
                           windows: Sequence[EvidenceWindow]) -> List[EvidenceWindow]:
        """Windows that document `family` for `identifier` on the claimed object.

        1. The sentence around the mention (isolated from other identifiers) has the operation verb and the object.
        2. Otherwise, when the mention labels a catalogue entry, one sub-clause of the entry has the verb and the
           object (title words count as object words). Sub-clauses with a negation never support a claim.
        Object words are compared after abbreviation expansion; non-distinguishing qualifiers are not required and
        module scope ("FI-CA") must appear in the window. "FPE3 displays one" takes the object of the preceding
        conjunct ("FPE2 changes an existing FI-CA document"), never its verb.
        """
        supported = []
        rx, same = OPERATION_FAMILIES[family], _SAME_OPERATION.get(family)
        core, scope = _required_objects(objects)
        needed = len(core) if len(core) <= 3 else int(len(core) * 0.75 + 0.5)

        def has_verb(text: str) -> bool:
            return bool(rx.search(text)) or bool(same and same.search(text)) or (
                family == "unblock" and bool(_RELEASE_VERB.search(text)) and bool(_BLOCK_NOUN.search(text))
            )

        def has_verb_form(text: str) -> bool:
            # Entry sub-clauses: a nominalisation ("after the reversal the billing documents ...") names an event,
            # not the operation performed on the words around it.
            return any(not m.group(0).endswith(_NOMINAL_SUFFIXES) for m in rx.finditer(text)) or bool(
                same and same.search(text)) or (
                family == "unblock" and bool(_RELEASE_VERB.search(text)) and bool(_BLOCK_NOUN.search(text))
            )

        def objects_named(terms: set) -> bool:
            return not core or sum(1 for o in core if o in terms) >= needed

        for w in windows:
            if scope and not all(s in _evidence_terms(w.text) for s in scope):
                continue
            raw_clause = _clause_around(w.text, identifier, span=220, anchor=w.anchor)
            clause = _clean_operation_text(SAPIdentifierValidator._isolate_identifier_row(raw_clause, identifier))
            if has_verb(clause) and not _UNIT_NEGATION.search(clause):
                terms = _evidence_terms(clause)
                if not objects_named(terms) and _ELLIPTIC_OBJECT.search(clause):
                    mention = _mention(raw_clause, identifier)
                    before = raw_clause[:mention.start()] if mention else ""
                    antecedent = re.split(r"[;:]", before.rstrip(" ;,"))[-1]
                    terms = terms | _evidence_terms(antecedent)
                if objects_named(terms):
                    supported.append(w)
                    continue
            entry = _entry_text(w.text, identifier, w.anchor)
            if not entry:
                continue
            title_terms = _evidence_terms(entry[0])
            for unit in _ENTRY_UNIT_SPLIT.split(entry[1]):
                unit = _clean_operation_text(unit or "")
                if not unit.strip() or _UNIT_NEGATION.search(unit):
                    continue
                if has_verb_form(unit) and objects_named(_evidence_terms(unit) | title_terms):
                    supported.append(w)
                    break
        return supported

    @staticmethod
    def _availability_conflict(sentence: str, windows: Sequence[EvidenceWindow], query: str) -> List[EvidenceWindow]:
        """Windows saying the identifier is unavailable in a release the claim does not exclude."""
        claim_scope = release_context(sentence)
        query_scope = release_context(query)
        if claim_scope["ecc"] and not claim_scope["s4hana"]:
            return []   # claim explicitly restricted to ECC / Business Suite
        if query_scope["ecc"] and not query_scope["s4hana"]:
            return []   # user asked about ECC; S/4HANA unavailability is not a contradiction
        conflicts = []
        for w in windows:
            if not _AVAILABILITY_NEGATION.search(w.text):
                continue
            # "FKKINV_M is obsolete ... replaced by FKKINV_MA": the mentioned identifier is the successor.
            if w.anchor >= 0 and _SUCCESSOR_LEAD.search(w.text[max(0, w.anchor - 40):w.anchor]):
                continue
            conflicts.append(w)
        return conflicts

    # -- cross-source comparison ---------------------------------------------------------

    def detect_evidence_conflicts(self, passages: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Identifiers that one passage documents for use while another declares them unavailable."""
        identifiers = set()
        for passage in passages:
            if not is_gap(passage):
                identifiers |= {i.value for i in extract_identifiers(passage_text(passage)) if i.id_type != "sap_note"}
        conflicts: List[Dict[str, Any]] = []
        for identifier in sorted(identifiers):
            windows = identifier_windows(identifier, passages)
            # Whole window: table-style lists put "not available" far from the identifier.
            negative = [w for w in windows if _AVAILABILITY_NEGATION.search(w.text)]
            positive = [w for w in windows if w not in negative and _operation_family(_clause_around(w.text, identifier, 220))]
            if negative and positive:
                conflicts.append({
                    "identifier": identifier,
                    "kind": "availability_vs_documented_use",
                    "unavailable_in": sorted({w.evidence_id for w in negative}),
                    "documented_use_in": sorted({w.evidence_id for w in positive}),
                    "cross_source": len({w.source_type for w in negative + positive}) > 1,
                })
            # Detect release-dependent or cross-source conflicting definitions for the same identifier.
            releases_seen = {
                str(p.get("sap_release")).strip()
                for p in passages
                if not is_gap(p) and p.get("sap_release") and re.search(rf"(?<![A-Za-z0-9_]){re.escape(identifier)}(?![A-Za-z0-9_])", passage_text(p), re.IGNORECASE)
            }
            if len(releases_seen) > 1:
                conflicts.append({
                    "identifier": identifier,
                    "kind": "release_variance",
                    "releases": sorted(releases_seen),
                    "cross_source": True,
                })
        return conflicts


sap_identifier_validator = SAPIdentifierValidator()
