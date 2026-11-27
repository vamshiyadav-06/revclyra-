"""Stage-specific SAP identifier matchers. Lexical expansion, evidence scoring and claim checks use different vocabularies."""

import re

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
