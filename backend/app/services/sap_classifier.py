import re
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from backend.app.services import brim_scope


SAP_CORE_MODULES = {
    "fi", "co", "fico", "mm", "sd", "pp", "qm", "pm", "ps", "hcm", "hr",
    "basis", "abap", "fiori", "s/4hana", "s4hana", "s4", "ecc", "btp",
    "netweaver", "successfactors", "ariba", "concur", "hybris", "c4c",
    "bw", "bi", "crm", "srm", "ewm", "tm", "grc", "mdg", "solman",
    "brim", "som", "cc", "ci", "fi-ca", "fica", "convergent charging",
    "convergent invoicing", "subscription order management"
}


SAP_KEYWORDS = {
    "sap", "hana", "s/4", "s4", "fiori", "abap", "bapi", "idoc", "ale",
    "rfc", "odata", "spro", "img", "t-code", "tcode", "transaction code",
    "transport request", "movement type", "company code", "controlling area",
    "purchasing organization", "plant", "storage location", "material master",
    "vendor master", "customer master", "bill of materials", "bom", "routing",
    "work center", "mrp", "goods receipt", "goods issue",
    "3-way match", "three way match", "purchase order", "sales order",
    "delivery document", "billing document", "general ledger",
    "accounts payable", "accounts receivable", "asset accounting",
    "cost center", "profit center", "internal order", "posting key",
    "chart of accounts", "reconciliation account", "sapgui", "sap gui",
    "netweaver", "alv", "smartforms", "adobe forms", "enhancement point",
    "user exit", "badi", "luw", "cds view", "amdp", "core data services",
    "rap", "cap", "btp", "open sql", "hana cloud", "solution manager",
    "service marketplace", "sap notes", "oss note", "su01", "pfcg",
    "sm50", "sm21", "st22", "st03n", "se11", "se16n", "se38", "se80",
    "me21n", "va01", "fb01", "fb50", "fb60", "migo", "miro", "vl01n",
    "vf01", "co01", "brim", "convergent charging", "convergent invoicing",
    "subscription order management", "fi-ca", "fica", "billable item",
    "consumption item", "provider contract", "invoicing document",
    "billable items", "consumption items", "provider contracts",
    "bit", "cit", "fpt3", "fpt4", "fpva", "fpvb", "fpcpl",
    "fkk_invoicing", "fkkbi", "fpy1", "fpy2", "charge plan",
    "pricing macro", "subscriber account", "contract account",
    "business partner", "master agreement", "sharing contract"
}

SENTIMENTAL_AND_GREETING_PATTERNS = [
    r"^(hi+|hey+|hello+|howdy|hola|namaste|greetings)\b",
    r"^(good\s+(morning|afternoon|evening|night|day))\b",
    r"\b(how\s+are\s+you|how're\s+you|how\s+is\s+it\s+going|how\s+do\s+you\s+feel)\b",
    r"\b(what\s+are\s+you\s+doing|what're\s+you\s+doing|what\s+are\s+u\s+doing|what\s+r\s+u\s+doing)\b",
    r"\b(who\s+are\s+you|what\s+is\s+your\s+name|what's\s+your\s+name|introduce\s+yourself)\b",
    r"\b(what\s+can\s+you\s+do|what\s+do\s+you\s+do|tell\s+me\s+about\s+yourself|how\s+can\s+you\s+help\s+me|how\s+to\s+use\s+you|use\s+me)\b",
    r"\b(tell\s+me\s+a\s+joke|make\s+me\s+laugh|sing\s+a\s+song|write\s+a\s+story|write\s+a\s+poem)\b",
    r"\b(thank\s+you|thanks|thx|thank\s+u)\b",
    r"\b(bye|goodbye|see\s+you|cya)\b",
    r"\b(i\s+love\s+you|i\s+hate\s+you|do\s+you\s+love\s+me|are\s+you\s+(happy|sad|real|human|ai|bot))\b",
    r"^(ok|okay|cool|nice|great|awesome|fine|alright|sure)\b",
    r"\b(help|start|get\s+started)\b",
]

GENERAL_UNRELATED_PATTERNS = [
    r"\b(cricket|football|soccer|basketball|baseball|tennis|olympics|ipl)\b",
    r"\b(recipe|cook|baking|cake|pizza|pasta|dinner|lunch|breakfast|salad)\b",
    r"\b(birthday|anniversary|wedding|congratulation|love letter|poem|poetry|song)\b",
    r"\b(elon musk|donald trump|joe biden|taylor swift|movie|actor|actress|cinema)\b",
    r"\b(python|javascript|typescript|c\+\+|java|golang|rust|ruby|php)\b",
    r"\b(weather|horoscope|zodiac|astrology|travel guide|hotel booking|flight ticket)\b",
]

NON_SAP_REFUSAL_RESPONSE = (
    "I can only assist with SAP BRIM (Billing and Revenue Innovation Management): Convergent Invoicing (CI), "
    "Convergent Charging (CC), Subscription Order Management (SOM), FI-CA, and subscription or usage-based billing, "
    "including how other SAP areas such as MM or SD integrate with BRIM. "
    "This question is outside that scope. Please ask a SAP BRIM question, or mention the BRIM context "
    "(for example, how the area you mean integrates with BRIM) so I can help."
)


@lru_cache(maxsize=4096)
def _classifier_term_pattern(term: str) -> "re.Pattern[str]":
    """Compiled once per term (audit AI-22). Terms containing non-word characters need a slightly more flexible
    boundary. These boundaries differ from brim_scope.contains_term on purpose: changing either changes scope
    decisions."""
    escaped = re.escape(term.lower())
    if re.search(r"\W", term):
        pattern = rf"(?<!\w){escaped}(?!\w)"
    else:
        pattern = rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"
    return re.compile(pattern, re.IGNORECASE)


class SAPClassifier:
    """Strict SAP-domain classifier."""

    @staticmethod
    def _contains_term(text: str, term: str) -> bool:
        """
        Match SAP terms safely.

        Examples:
        'cap' matches 'CAP'
        'cap' does NOT match 'capital'
        'fi' matches 'FI'
        'fi' does NOT match 'finance'
        """
        return bool(_classifier_term_pattern(term).search(text))

    @classmethod
    def is_conversational_or_greeting(cls, query: str) -> bool:
        """
        Detects whether a query is a greeting, sentimental question, or general conversational
        inquiry (e.g. 'what are you doing?', 'hi', 'who are you?', 'how are you?', 'what can you do?').
        """
        text = query.strip().lower()
        if not text:
            return False

        # If user explicitly specifies deep configuration, tcodes, or specific database tables,
        # treat as technical rather than pure conversational greeting.
        deep_tech_terms = {
            "configure", "configuration", "spro", "badi", "bapi", "idoc", "f110", "fpc1",
            "bit", "cit", "provider contract", "charge plan", "billable item", "consumption item",
            "acdoca", "dfkkop", "mara"
        }
        if any(cls._contains_term(text, t) for t in deep_tech_terms):
            return False

        for pattern in SENTIMENTAL_AND_GREETING_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return True

        return False

    @classmethod
    def classify(cls, query: str) -> Tuple[bool, str]:
        """
        Returns:
            (True, 'sap_domain_verified') for SAP-related queries
            (False, refusal message) for non-SAP queries
        """

        text = query.strip().lower()

        if not text:
            return False, NON_SAP_REFUSAL_RESPONSE

        # Check for explicit SAP mention first
        has_sap_direct = cls._contains_term(text, "sap")

        # Match SAP keywords using whole-term matching.
        has_sap_keyword = any(
            cls._contains_term(text, keyword)
            for keyword in SAP_KEYWORDS
            if keyword != "sap"
        )

        # Match SAP module names safely.
        has_sap_module = any(
            cls._contains_term(text, module)
            for module in SAP_CORE_MODULES
        )

        # SAP transaction-code pattern.
        has_tcode_pattern = bool(
            re.search(
                r"\b(?:me21n|va01|fb01|fb50|fb60|migo|miro|vl01n|vf01|"
                r"co01|su01|pfcg|sm50|sm21|st22|st03n|se11|se16n|se38|se80|"
                r"fpt3|fpt4|fpva|fpvb|fpcpl|fpy1|fpy2)\b",
                text,
                re.IGNORECASE
            )
            # "t code", "t-codes", "tcodes", "transaction codes": every spelling of the word itself.
            or re.search(r"\bt[\s-]?codes?\b|\btransaction\s+codes?\b", text, re.IGNORECASE)
        )

        # Common SAP table names.
        common_tables = {
            "mara", "marc", "mard", "bseg", "bkpf",
            "ekko", "ekpo", "vbak", "vbap",
            "kna1", "lfa1", "t001", "acdoca",
            "dfkkop", "dfkkbpt", "fkkvkp"
        }

        has_sap_table = any(
            cls._contains_term(text, table)
            for table in common_tables
        )

        # BRIM subject matter named without the word SAP ("how does usage-based billing work", "what is dunning"):
        # every way a question can be about BRIM counts.
        has_brim_subject = bool(brim_scope.strong_brim_terms_in(text)) or cls._contains_term(text, "dunning")

        is_sap_query = (
            has_brim_subject
            or has_sap_direct
            or has_sap_keyword
            or has_sap_module
            or has_tcode_pattern
            or has_sap_table
        )

        if is_sap_query:
            # BRIM-only scope: another SAP area (MM, SD, FI, ABAP, ...) is answered from the BRIM angle; only an SAP
            # area with no BRIM link (HR payroll, PP, QM, PM, EWM, ...) and no BRIM term is declined.
            if brim_scope.brim_scope_active() and brim_scope.is_outside_brim(text):
                return False, NON_SAP_REFUSAL_RESPONSE
            return True, "sap_domain_verified"

        # Explicitly reject sentimental questions & greetings without SAP context
        for pattern in SENTIMENTAL_AND_GREETING_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return False, NON_SAP_REFUSAL_RESPONSE

        # Explicitly known unrelated questions
        for pattern in GENERAL_UNRELATED_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                return False, NON_SAP_REFUSAL_RESPONSE

        # Everything else without SAP context is rejected
        return False, NON_SAP_REFUSAL_RESPONSE

    @classmethod
    def classify_in_conversation(cls, query: str, chat_history: Optional[List[Dict[str, Any]]]) -> Tuple[bool, str]:
        """
        `classify`, plus the conversation for a follow-up ("explain me briefly", "give me an example", "and the
        steps?"): such a message is judged together with the chat's last three questions and the last answer
        the assistant actually gave (a refusal is not context). A new subject ("capital of France") is not a
        follow-up and stays out of scope. The answer prompts also decline other subjects, as a second guard.
        """
        allowed, message = cls.classify(query)
        if allowed or not chat_history or not looks_like_follow_up(query):
            return allowed, message
        if cls.is_conversational_or_greeting(query) and not asks_for_more(query):
            return allowed, message  # "ok thanks", "nice": small talk, not a request about the topic
        if not any(m.get("role") == "assistant" and not str(m.get("content") or "").startswith(NON_SAP_REFUSAL_RESPONSE[:40])
                   for m in chat_history):
            return allowed, message  # nothing in this chat was answered: there is no topic to continue
        prior_questions = [str(m.get("content") or "") for m in chat_history if m.get("role") == "user"][-3:]
        answers = [str(m.get("content") or "") for m in chat_history if m.get("role") == "assistant"]
        last_answer = answers[-1] if answers else ""
        context = [*prior_questions]
        if last_answer and not last_answer.startswith(NON_SAP_REFUSAL_RESPONSE[:40]):
            context.append(last_answer[:1500])
        return cls.classify("\n".join([*context, query]))


# A message that leans on the conversation instead of naming a subject: pronouns, "more", "explain", "briefly",
# "in detail", "example", "steps", or an opening "and/so/ok ...".
_FOLLOW_UP_WORDS = re.compile(
    r"\b(it|its|this|that|these|those|them|they|above|previous|earlier|same|again|further|more|"
    r"explain|elaborate|brief|briefly|simply|simpler|summari[sz]e|summary|clarify|meaning|"
    r"continue|detail|details|detailed|example|examples|shorter|steps?)\b|^\s*(and|also|so|then|ok|okay)\b",
    re.I,
)


# A request for more about the topic so far (as opposed to a bare "ok", "thanks" or "nice").
_REQUEST_FOR_MORE = re.compile(
    r"\b(explain|elaborate|brief|briefly|simply|simpler|summari[sz]e|summary|clarify|meaning|continue|more|"
    r"detail|details|detailed|example|examples|steps?|shorter|again)\b",
    re.I,
)


def asks_for_more(query: str) -> bool:
    return _REQUEST_FOR_MORE.search(query or "") is not None


def looks_like_follow_up(query: str) -> bool:
    """A short message (at most 12 words) that leans on the conversation. Only such a message inherits the topic
    of earlier questions; a new subject ("tell me a joke", "weather in Paris") does not."""
    text = (query or "").strip()
    if not text or len(text.split()) > 12:
        return False
    return _FOLLOW_UP_WORDS.search(text) is not None


sap_classifier = SAPClassifier()