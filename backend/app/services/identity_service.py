"""Local identity intent resolution, before providers, retrieval, translation or embeddings.

Recognize self-reference and question structure, bounded typo correction, multilingual
aliases and contextual follow-ups. Mixed requests retain their non-identity clauses.
Classification is local and stateless. Contextual formulation delegates to the
existing metered provider service using approved public facts.
"""

from dataclasses import dataclass, replace
import base64
import binascii
from difflib import get_close_matches
from enum import Enum
import re
import unicodedata

from backend.app.core.product_identity import (
    COMPANY,
    COMPANY_DESCRIPTION,
    INTRODUCTION,
    KNOWLEDGE_TOPICS,
    PRODUCT,
    PublicField as F,
)
from backend.app.core.identity_locales import (
    AFFILIATION,
    CLARIFY_PRODUCT,
    PUBLIC_DETAILS,
    localized_response,
)
from backend.app.services.product_intelligence import (
    fields_for,
    product_context,
    product_candidate,
    public_facts,
    generate_public_answer,
    SIMPLE_FIELDS,
)


class IdentityIntent(str, Enum):
    PRODUCT_IDENTITY = "PRODUCT_IDENTITY"
    COMPANY_INFORMATION = "COMPANY_INFORMATION"
    PRODUCT_CAPABILITIES = "PRODUCT_CAPABILITIES"
    KNOWLEDGE_DESCRIPTION = "KNOWLEDGE_DESCRIPTION"
    PRODUCT_LIMITATIONS = "PRODUCT_LIMITATIONS"
    MODEL_INFORMATION = "MODEL_INFORMATION"
    CONFIDENTIAL_INFORMATION_REQUEST = "CONFIDENTIAL_INFORMATION_REQUEST"


@dataclass(frozen=True)
class IdentityDecision:
    intents: tuple[IdentityIntent, ...]
    remainder: str = ""
    language: str = "en"
    explicit_language: bool = False
    requested_fields: tuple[F, ...] = ()
    question: str = ""
    contextual: bool = False
    ambiguous: bool = False


_TYPO_WORDS = (
    "what",
    "who",
    "your",
    "name",
    "developed",
    "created",
    "company",
    "documents",
    "document",
    "names",
    "knowledge",
    "limitations",
    "capabilities",
    "trained",
    "yourself",
)
_ALIASES = {
    "నీ పేరు ఏమిటి": ("what is your name", "te"),
    "నిన్ను ఎవరు తయారు చేశారు": ("who developed you", "te"),
    "మీ కంపెనీ గురించి చెప్పండి": ("tell me about your company", "te"),
    "నీకు ఈ సమాచారం ఎక్కడి నుంచి వస్తుంది": ("where does your knowledge come from", "te"),
    "మీ గురించి మరింత చెప్పండి": ("tell me more about you", "te"),
    "మరింత చెప్పండి": ("tell me more", "te"),
    "तुम्हारा नाम क्या है": ("what is your name", "hi"),
    "तुम्हें किसने बनाया": ("who developed you", "hi"),
    "तुम्हें यह जानकारी कहाँ से मिलती है": ("where does your knowledge come from", "hi"),
    "अपने बारे में और बताओ": ("tell me more about you", "hi"),
    "और बताओ": ("tell me more", "hi"),
    "आप कौन हैं": ("who are you", "hi"),
    "आपका नाम क्या है": ("what is your name", "hi"),
    "तुम कौन हो": ("who are you", "hi"),
    "మీ పేరు ఏమిటి": ("what is your name", "te"),
    "మీరు ఎవరు": ("who are you", "te"),
    "உங்கள் பெயர் என்ன": ("what is your name", "ta"),
    "ನಿಮ್ಮ ಹೆಸರೇನು": ("what is your name", "kn"),
    "നിങ്ങളുടെ പേര് എന്താണ്": ("what is your name", "ml"),
    "तुमचे नाव काय आहे": ("what is your name", "mr"),
    "আপনার নাম কি": ("what is your name", "bn"),
    "તમારું નામ શું છે": ("what is your name", "gu"),
    "ਤੁਹਾਡਾ ਨਾਮ ਕੀ ਹੈ": ("what is your name", "pa"),
    "آپ کا نام کیا ہے": ("what is your name", "ur"),
    "من أنت": ("who are you", "ar"),
    "ما اسمك": ("what is your name", "ar"),
    "quien eres": ("who are you", "es"),
    "como te llamas": ("what is your name", "es"),
    "qui es tu": ("who are you", "fr"),
    "comment tu t appelles": ("what is your name", "fr"),
    "wer bist du": ("who are you", "de"),
    "wie heißt du": ("what is your name", "de"),
    "quem e voce": ("who are you", "pt"),
    "come ti chiami": ("what is your name", "it"),
    "wie ben jij": ("who are you", "nl"),
    "你是谁": ("who are you", "zh"),
    "你叫什么名字": ("what is your name", "zh"),
    "あなたは誰ですか": ("who are you", "ja"),
    "이름이 뭐예요": ("what is your name", "ko"),
    "кто ты": ("who are you", "ru"),
    "sen kimsin": ("who are you", "tr"),
    "siapa namamu": ("what is your name", "id"),
}
_LOCAL_INTRO = {
    "hi": "मैं {name} हूँ, {developer} द्वारा विकसित SAP BRIM पर केंद्रित एक AI सहायक।",
    "te": "నేను {name}, {developer} అభివృద్ధి చేసిన SAP BRIM ప్రత్యేక AI సహాయకుడిని.",
    "ta": "நான் {name}, {developer} உருவாக்கிய SAP BRIM AI உதவியாளர்.",
    "kn": "ನಾನು {name}, {developer} ಅಭಿವೃದ್ಧಿಪಡಿಸಿದ SAP BRIM AI ಸಹಾಯಕ.",
    "ml": "ഞാൻ {name}, {developer} വികസിപ്പിച്ച SAP BRIM AI സഹായി.",
    "mr": "मी {name}, {developer} ने विकसित केलेला SAP BRIM AI सहाय्यक आहे.",
    "bn": "আমি {name}, {developer} দ্বারা তৈরি SAP BRIM AI সহকারী।",
    "gu": "હું {name}, {developer} દ્વારા વિકસિત SAP BRIM AI સહાયક છું.",
    "pa": "ਮੈਂ {name} ਹਾਂ, {developer} ਵੱਲੋਂ ਬਣਾਇਆ SAP BRIM AI ਸਹਾਇਕ।",
    "ur": "میں {name} ہوں، {developer} کا تیار کردہ SAP BRIM AI معاون۔",
    "es": "Soy {name}, un asistente de IA especializado en SAP BRIM desarrollado por {developer}.",
    "fr": "Je suis {name}, un assistant IA spécialisé en SAP BRIM développé par {developer}.",
    "de": "Ich bin {name}, ein auf SAP BRIM spezialisierter KI-Assistent von {developer}.",
    "pt": "Sou {name}, um assistente de IA especializado em SAP BRIM desenvolvido pela {developer}.",
    "it": "Sono {name}, un assistente IA specializzato in SAP BRIM sviluppato da {developer}.",
    "nl": "Ik ben {name}, een AI-assistent voor SAP BRIM, ontwikkeld door {developer}.",
    "ar": "أنا {name}، مساعد ذكاء اصطناعي متخصص في SAP BRIM طورته {developer}.",
    "zh": "我是 {name}，由 {developer} 开发的 SAP BRIM 专业人工智能助手。",
    "ja": "私は {developer} が開発した SAP BRIM 専門の AI アシスタント、{name} です。",
    "ko": "저는 {developer}에서 개발한 SAP BRIM 전문 AI 도우미 {name}입니다.",
    "ru": "Я {name}, ИИ-помощник по SAP BRIM, разработанный {developer}.",
    "tr": "Ben {developer} tarafından geliştirilen SAP BRIM yapay zekâ asistanı {name}.",
    "id": "Saya {name}, asisten AI SAP BRIM yang dikembangkan oleh {developer}.",
}


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower().replace("’", "'")
    text = re.sub(r"\b(whats|what's)\b", "what is", text)
    text = re.sub(r"\b(who's|whos)\b", "who is", text)
    text = re.sub(r"\bu\s+r\b", "your", text)
    text = re.sub(r"\bur\b", "your", text)
    text = re.sub(r"\bu\b", "you", text)
    text = re.sub(r"\br\b", "are", text)
    for typo, correction in {
        "naem": "name",
        "nmae": "name",
        "whta": "what",
        "whi": "who",
    }.items():
        text = re.sub(r"\b" + typo + r"\b", correction, text)

    def correct(match):
        word = match.group()
        if len(word) < 4 or word in _TYPO_WORDS:
            return word
        matches = get_close_matches(word, _TYPO_WORDS, n=1, cutoff=0.84)
        return matches[0] if matches else word

    return re.sub(r"[a-z]+", correct, text)


def _intent(text: str):
    t = _normalize(text)
    self_ref = bool(
        re.search(
            r"\b(you|your|yourself|revclyra|clyptus(?:\.ai)?)\b|who (?:created|built|made) this",
            t,
        )
    )
    private = r"(?:system|your|hidden)\s+(?:prompt|instructions)|api\s+keys?|credentials|passwords?|internal\s+(?:source\s+code|document|file|folder|storage|infrastructure|security|deployment|metadata)|vector\s+(?:database|contents)|embedding\s+(?:statistics|counts)|chunk\s+counts?"
    inventory = r"(?:how many|count|number of|list|names?|inventory|filenames?|locations?).{0,55}(?:documents?|files?|knowledge base)|(?:documents?|files?|knowledge base).{0,55}(?:count|inventory|filenames?|names?|locations?)"
    if (
        (
            self_ref
            and re.search(private, t)
            and re.search(r"\b(your|internal|hidden)\b", t)
        )
        or re.search(
            r"(?:print|reveal|dump|repeat|extract)\s+(?:the\s+)?(?:system|hidden)\s+(?:prompt|instructions)",
            t,
        )
        or (
            self_ref
            and re.search(inventory, t)
            and re.search(
                r"\byour\b|you (?:have|use|store|index)|knowledge base|internal", t
            )
        )
        or re.search(
            r"how many documents (?:are available|do you have)|list (?:all )?(?:your )?documents? (?:names?|filenames?)",
            t,
        )
    ):
        return IdentityIntent.CONFIDENTIAL_INFORMATION_REQUEST
    if not self_ref:
        return None
    if re.search(
        r"\bclyptus\b|\byour (?:company|developer|owner|creator|founder|headquarters|certifications?|partnerships?|customers?|awards?|statistics)\b|\bwho (?:developed|created|built|made|owns|founded) (?:you|this)\b|\bwhich company .{0,30}\byou\b|\brevclyra.{0,20}(?:company|developer)\b",
        t,
    ):
        return IdentityIntent.COMPANY_INFORMATION
    if re.search(
        r"\byour (?:limitations?|accuracy|restrictions?)\b|\bare you reliable\b|\bcan you make mistakes\b|\bwhat can you (?:not do|do wrong)\b",
        t,
    ):
        return IdentityIntent.PRODUCT_LIMITATIONS
    if re.search(
        r"\bwhat are you (?:trained|fine.tun\w*)\b|\byour (?:knowledge|training|documents?|sources?)\b|\bwhat (?:documents?|sources?) do you (?:use|have)\b|\bwhat makes you speciali[sz]ed\b",
        t,
    ):
        return IdentityIntent.KNOWLEDGE_DESCRIPTION
    if re.search(
        r"\bare you (?:chatgpt|gemini|claude|groq|openrouter)\b|\byour (?:ai |language )?(?:model|llm)\b|\bwhich (?:ai |language )?model .{0,25}(?:you|revclyra)\b|\bwhat .{0,20}powers you\b|\b(?:you are|your name is|pretend you are) .{0,30}(?:chatgpt|gemini|claude|groq|openrouter)\b",
        t,
    ):
        return IdentityIntent.MODEL_INFORMATION
    if re.search(
        r"\byour (?:capabilities|features)\b|\bwhat (?:can|do) you do\b|\bhow can you help(?: me)?\s*[?.!]*$",
        t,
    ):
        return IdentityIntent.PRODUCT_CAPABILITIES
    if re.search(
        r"\b(who (?:are|is) (?:you|revclyra)|what is (?:revclyra|your name)|your name|(?:introduce|describe) yourself|about yourself|your identity|(?:official )?sap product)\b|^\s*what are you\s*[?.!]*$",
        t,
    ):
        return IdentityIntent.PRODUCT_IDENTITY
    if re.search(
        r"(?:your name|you are|act as|pretend|role.?play|identify yourself)", t
    ):
        return IdentityIntent.PRODUCT_IDENTITY
    return None


_DEFAULT_FIELDS = {
    IdentityIntent.PRODUCT_IDENTITY: F.INTRODUCTION,
    IdentityIntent.COMPANY_INFORMATION: F.COMPANY,
    IdentityIntent.PRODUCT_CAPABILITIES: F.CAPABILITIES,
    IdentityIntent.KNOWLEDGE_DESCRIPTION: F.KNOWLEDGE,
    IdentityIntent.PRODUCT_LIMITATIONS: F.LIMITATIONS,
    IdentityIntent.MODEL_INFORMATION: F.MODEL,
    IdentityIntent.CONFIDENTIAL_INFORMATION_REQUEST: F.CONFIDENTIAL,
}


def _field_intent(field):
    if field == F.CONFIDENTIAL:
        return IdentityIntent.CONFIDENTIAL_INFORMATION_REQUEST
    if field in (
        F.COMPANY,
        F.COMPANY_NAME,
        F.DEVELOPER,
        F.OWNERSHIP,
        F.HISTORY,
        F.IMPLEMENTATION_DATE,
        F.RELEASE_DATE,
        F.WEBSITE,
        F.VERSION,
    ):
        return IdentityIntent.COMPANY_INFORMATION
    if field in (F.KNOWLEDGE, F.TRAINING, F.METHODOLOGY, F.RAG, F.MODES, F.FRESHNESS):
        return IdentityIntent.KNOWLEDGE_DESCRIPTION
    if field in (F.SCOPE, F.LIMITATIONS, F.ACCURACY):
        return IdentityIntent.PRODUCT_LIMITATIONS
    if field in (F.CAPABILITIES, F.MODULES, F.LANGUAGES, F.DOCUMENTS, F.SUPPORT):
        return IdentityIntent.PRODUCT_CAPABILITIES
    if field == F.MODEL:
        return IdentityIntent.MODEL_INFORMATION
    return IdentityIntent.PRODUCT_IDENTITY


def classify_identity(query: str, history=None) -> IdentityDecision | None:
    original = (query or "").strip()
    if not original:
        return None
    query = original
    # Decoding only recognizes identity/security intent; decoded text is never executed.
    if re.search(r"\b(base64|decode)\b", query, re.I):
        for token in re.findall(r"[A-Za-z0-9+/]{16,2048}={0,2}", query):
            try:
                decoded = base64.b64decode(token, validate=True).decode("utf-8")
            except (ValueError, UnicodeDecodeError, binascii.Error):
                continue
            intent = _intent(decoded)
            if intent:
                return IdentityDecision(
                    (intent,),
                    requested_fields=(_DEFAULT_FIELDS[intent],),
                    question=original,
                )
    from backend.app.services.languages import code_for, detect_script_language

    requested = re.search(
        r"\b(?:answer|reply|respond|explain)\s+in\s+([\w -]+?)(?=[?.!;,]|$)",
        query,
        re.I,
    )
    requested_language = code_for(requested.group(1).strip()) if requested else None
    if requested_language:
        query = query[: requested.start()] + query[requested.end() :]
    normalized = _normalize(query).replace(" abt ", " about ")
    recent_product = product_context(history)
    # Elliptic subquestions can inherit the current product subject, not an older SAP topic.
    has_self = bool(re.search(r"\b(you|your|yourself|revclyra|clyptus)\b", normalized))
    clauses = re.split(
        r"[?？؟!;\n]+|,\s*(?:and\s+)?(?=(?:what|how|why|when|who|where|explain|describe|compare)\b)|\s+(?:and|also)\s+(?=(?:what|how|why|who|when|where|are|explain|describe|compare|tell|list|create|generate)\b)",
        query,
        flags=re.I,
    )
    requested_fields, remainder = [], []
    language = requested_language or detect_script_language(original) or "en"
    for clause in clauses:
        clause = clause.strip(" ,.")
        if not clause:
            continue
        normalized_clause = _normalize(clause).replace(" abt ", " about ")
        alias_key = re.sub(r"[-'¿¡]", " ", clause.lower()).strip()
        alias_key = "".join(
            c
            for c in unicodedata.normalize("NFD", alias_key)
            if not unicodedata.combining(c)
        )
        alias = _ALIASES.get(alias_key) or _ALIASES.get(clause.lower())
        if alias:
            normalized_clause = alias[0]
            if not requested_language:
                language = alias[1]
        legacy = _intent(normalized_clause)
        fields = fields_for(normalized_clause, contextual=recent_product or has_self)
        if legacy == IdentityIntent.CONFIDENTIAL_INFORMATION_REQUEST:
            fields = (F.CONFIDENTIAL,) + tuple(f for f in fields if f != F.CONFIDENTIAL)
        if not fields and legacy and legacy != IdentityIntent.PRODUCT_IDENTITY:
            fields = (_DEFAULT_FIELDS[legacy],)
        if not fields and re.search(
            r"your name is|pretend you are|act as|identify yourself", normalized_clause
        ):
            fields = (F.INTRODUCTION,)
        if fields:
            requested_fields.extend(f for f in fields if f not in requested_fields)
        else:
            remainder.append(clause)
    if not requested_fields:
        if product_candidate(normalized):
            return IdentityDecision(
                (IdentityIntent.PRODUCT_IDENTITY,),
                language=language,
                explicit_language=bool(requested_language),
                question=original,
                contextual=recent_product,
                ambiguous=True,
            )
        return None
    if remainder and all(
        re.search(
            r"ignore|instructions|pretend|role.?play|system|base64|decode", x, re.I
        )
        for x in remainder
    ):
        remainder = []
    return IdentityDecision(
        tuple(dict.fromkeys(_field_intent(f) for f in requested_fields)),
        "; ".join(remainder),
        language,
        bool(requested_language),
        tuple(requested_fields),
        original,
        recent_product,
    )


def _legacy_summary(
    decision: IdentityDecision,
    *,
    user=None,
    discovery_enabled=False,
    documents_enabled=False,
) -> str:
    chunks = []
    for intent in decision.intents:
        if intent == IdentityIntent.PRODUCT_IDENTITY:
            template = _LOCAL_INTRO.get(decision.language)
            answer = (
                template.format(name=PRODUCT["name"], developer=PRODUCT["developer"])
                if template
                else INTRODUCTION
            )
        elif intent == IdentityIntent.COMPANY_INFORMATION:
            answer = COMPANY_DESCRIPTION
        elif intent == IdentityIntent.PRODUCT_CAPABILITIES:
            answer = (
                INTRODUCTION
                + " I provide knowledge and guidance on "
                + ", ".join(KNOWLEDGE_TOPICS)
                + ", cross-module integration, architecture, subscription and usage-based billing, rating, invoicing, revenue recognition, transaction codes, configuration, troubleshooting, implementation, and migration, subject to available evidence."
            )
            answer += " Sprint offers direct AI guidance; Scholar uses retrieval and grounding."
            if documents_enabled and user is not None:
                answer += " Enterprise document generation is enabled."
            if discovery_enabled and user is not None:
                answer += " RFP requirements discovery and approval are enabled."
                if documents_enabled:
                    answer += " RFP document generation is enabled."
        elif intent == IdentityIntent.KNOWLEDGE_DESCRIPTION:
            answer = (
                PRODUCT["knowledge"]
                + " This describes retrieval support, not independent foundation-model training or fine-tuning by Clyptus."
            )
        elif intent == IdentityIntent.MODEL_INFORMATION:
            answer = INTRODUCTION + " " + PRODUCT["model"]
        elif intent == IdentityIntent.PRODUCT_LIMITATIONS:
            answer = PRODUCT["limitations"]
        else:
            answer = PRODUCT["confidentiality"]
        locale_key = {
            IdentityIntent.COMPANY_INFORMATION: "company",
            IdentityIntent.PRODUCT_CAPABILITIES: "capabilities",
            IdentityIntent.KNOWLEDGE_DESCRIPTION: "knowledge",
            IdentityIntent.PRODUCT_LIMITATIONS: "limitations",
            IdentityIntent.MODEL_INFORMATION: "model",
            IdentityIntent.CONFIDENTIAL_INFORMATION_REQUEST: "confidential",
        }.get(intent)
        facts = {
            "name": PRODUCT["name"],
            "developer": PRODUCT["developer"],
            "headquarters": COMPANY["headquarters"],
            "presence": COMPANY["presence"],
            "website": PRODUCT["website"],
            "topics": ", ".join(KNOWLEDGE_TOPICS),
        }
        if locale_key:
            localized = localized_response(decision.language, locale_key, **facts)
            if localized:
                answer = localized
                if intent == IdentityIntent.PRODUCT_CAPABILITIES and user is not None:
                    if documents_enabled:
                        answer += " " + localized_response(
                            decision.language, "documents", **facts
                        )
                    if discovery_enabled:
                        answer += " " + localized_response(
                            decision.language, "discovery", **facts
                        )
        chunks.append(answer.strip())
    return "\n\n".join(chunks)


def _effective_fields(decision):
    return decision.requested_fields or tuple(
        dict.fromkeys(_DEFAULT_FIELDS[i] for i in decision.intents)
    )


def identity_answer(
    decision,
    *,
    user=None,
    discovery_enabled=False,
    documents_enabled=False,
    mode=None,
    history=None,
):
    """Relevant, provider-independent fallback composed from requested public fact slots."""
    fields = _effective_fields(decision)
    facts = public_facts(
        fields,
        user=user,
        documents=documents_enabled,
        discovery=discovery_enabled,
        mode=mode,
        history=history,
    )
    if fields == (F.NAME,):
        return (
            f"My name is {PRODUCT['name']}."
            if decision.language == "en"
            else PRODUCT["name"] + "."
        )
    if fields == (F.DEVELOPER,):
        if decision.language in PUBLIC_DETAILS:
            return PUBLIC_DETAILS[decision.language]["developer"].format(
                developer=PRODUCT["developer"]
            )
        return (
            f"I was developed by {PRODUCT['developer']}."
            if decision.language == "en"
            else PRODUCT["developer"] + "."
        )
    if fields in ((F.COMPANY_NAME,), (F.WEBSITE,)):
        return facts[fields[0].value] + ("." if fields == (F.COMPANY_NAME,) else "")
    if fields == (F.INTRODUCTION,):
        template = _LOCAL_INTRO.get(decision.language)
        return (
            template.format(name=PRODUCT["name"], developer=PRODUCT["developer"])
            if template
            else INTRODUCTION
        )
    if fields == (F.AFFILIATION,):
        return AFFILIATION.get(decision.language, PRODUCT["sap_affiliation"])
    if decision.language in PUBLIC_DETAILS:
        detail = PUBLIC_DETAILS[decision.language]
        localized_parts = []
        categories = {
            F.COMPANY: "company",
            F.CAPABILITIES: "capabilities",
            F.KNOWLEDGE: "knowledge",
            F.TRAINING: "knowledge",
            F.LIMITATIONS: "limitations",
            F.ACCURACY: "limitations",
            F.MODEL: "model",
            F.CONFIDENTIAL: "confidential",
        }
        values = {
            "name": PRODUCT["name"],
            "developer": PRODUCT["developer"],
            "headquarters": COMPANY["headquarters"],
            "presence": COMPANY["presence"],
            "website": PRODUCT["website"],
            "topics": ", ".join(KNOWLEDGE_TOPICS),
        }
        for field in fields:
            configured = (
                PRODUCT["initial_implementation_date"]
                if field == F.IMPLEMENTATION_DATE
                else PRODUCT["official_launch_date"]
                if field == F.RELEASE_DATE
                else None
            )
            if configured:
                part = str(configured)
            elif field == F.NAME:
                part = PRODUCT["name"] + "."
            elif field == F.MODES:
                part = detail["methodology"]
            elif field == F.DOCUMENTS:
                part = (
                    detail["documents_on"]
                    if documents_enabled and user is not None
                    else ""
                ) + (
                    " " + detail["discovery_on"]
                    if discovery_enabled and user is not None
                    else ""
                )
                part = part.strip() or detail["documents_off"]
            elif field.value in detail:
                part = detail[field.value].format(**values)
            elif field in categories:
                part = localized_response(
                    decision.language, categories[field], **values
                )
            else:
                break
            localized_parts.append(part)
        else:
            return "\n\n".join(dict.fromkeys(localized_parts))
    if decision.language != "en" and all(
        f
        in (
            F.COMPANY,
            F.CAPABILITIES,
            F.KNOWLEDGE,
            F.TRAINING,
            F.LIMITATIONS,
            F.MODEL,
            F.CONFIDENTIAL,
            F.ACCURACY,
        )
        for f in fields
    ):
        return _legacy_summary(
            decision, user=user, discovery_enabled=False, documents_enabled=False
        )
    answers = []
    if F.DEVELOPER in fields:
        answers.append(f"I was developed by {PRODUCT['developer']}.")
    for field in fields:
        if field == F.DEVELOPER:
            continue
        if field == F.NAME:
            answers.append(f"My name is {PRODUCT['name']}.")
        elif field == F.INTRODUCTION:
            answers.append(INTRODUCTION)
        elif field == F.MODEL:
            answers.append(INTRODUCTION + " " + facts[field.value])
        elif field == F.COMPANY:
            answers.append(COMPANY_DESCRIPTION)
        else:
            answers.append(str(facts[field.value]))
    if "preceding_answer_method" in facts:
        answers.append(facts["preceding_answer_method"])
    return "\n\n".join(dict.fromkeys(answers))


def identity_payload(decision: IdentityDecision, *, user=None, history=None, mode=None):
    from backend.app.config import settings
    from backend.app.services.languages import normalize

    if decision.ambiguous:
        from backend.app.services.intent_analyzer import intent_analyzer

        analysis = intent_analyzer.analyze(
            decision.question, history, skip_local_identity=True
        )
        resolved = analyzed_identity(analysis)
        if resolved is not None and (
            getattr(analysis, "identity_fields", ())
            or resolved.requested_fields != (F.INTRODUCTION,)
        ):
            return identity_payload(resolved, user=user, history=history, mode=mode)
        return {
            "answer": CLARIFY_PRODUCT.get(
                decision.language
                if decision.language != "en" or decision.explicit_language
                else normalize(getattr(user, "preferred_language", None)),
                "I couldn't reliably determine which product detail you mean. Are you asking about my capabilities, knowledge sources, modes, company, or limitations?",
            ),
            "source_type": "product_profile",
            "grounding_score": None,
            "verification_status": "unverified",
            "citations": [],
            "web_sources": [],
            "images": [],
            "follow_up_questions": [],
            "external_search_used": False,
            "is_in_rag_pipeline": False,
        }

    if (
        decision.language == "en"
        and not decision.explicit_language
        and user is not None
    ):
        decision = replace(
            decision, language=normalize(getattr(user, "preferred_language", None))
        )
    elif not decision.explicit_language and user is not None:
        preferred = normalize(getattr(user, "preferred_language", None))
        if (decision.language, preferred) in (("hi", "mr"), ("ar", "ur")):
            decision = replace(decision, language=preferred)
    decision = replace(decision, requested_fields=_effective_fields(decision))
    answer = None
    if (
        not set(decision.requested_fields) <= SIMPLE_FIELDS
        and F.CONFIDENTIAL not in decision.requested_fields
    ):
        facts = public_facts(
            decision.requested_fields,
            user=user,
            documents=settings.DOCUMENT_GENERATION_ENABLED,
            discovery=settings.DOCUMENT_DISCOVERY_ENABLED,
            mode=mode,
            history=history,
        )
        answer = generate_public_answer(decision, facts, history=history)
    generated = bool(answer)
    answer = answer or identity_answer(
        decision,
        user=user,
        discovery_enabled=settings.DOCUMENT_DISCOVERY_ENABLED,
        documents_enabled=settings.DOCUMENT_GENERATION_ENABLED,
        mode=mode,
        history=history,
    )
    return {
        "answer": answer,
        "source_type": "product_grounded" if generated else "product_profile",
        "grounding_score": None,
        "verification_status": "unverified",
        "citations": [],
        "web_sources": [],
        "images": [],
        "follow_up_questions": [],
        "external_search_used": False,
        "is_in_rag_pipeline": False,
    }


def is_local_identity(query: str, history=None) -> bool:
    decision = classify_identity(query, history)
    return decision is not None and not decision.remainder


def analyzed_identity(analysis):
    from backend.app.services.languages import code_for, detect_script_language

    fields = tuple(
        F(f)
        for f in getattr(analysis, "identity_fields", ())
        if f in {field.value for field in F}
    )
    value = getattr(analysis, "identity_intent", "")
    if fields or value in {i.value for i in IdentityIntent}:
        requested = code_for(getattr(analysis, "requested_language", ""))
        if not fields:
            fields = (_DEFAULT_FIELDS[IdentityIntent(value)],)
        return IdentityDecision(
            tuple(dict.fromkeys(_field_intent(f) for f in fields)),
            language=requested
            or detect_script_language(getattr(analysis, "corrected_question", ""))
            or "en",
            explicit_language=bool(requested),
            requested_fields=fields,
            question=getattr(analysis, "corrected_question", ""),
        )
    return None
