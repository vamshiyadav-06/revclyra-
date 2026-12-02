"""Derive a short topic label from the first question without a provider call."""

import re

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from backend.app.models.chat import Chat
from backend.app.models.message import Message

DEFAULT_CHAT_TITLE = "New SAP Chat"
MAX_TITLE_LENGTH = 64

_INTRO = re.compile(
    r"^(?:(?:hi|hello|hey)[,!]\s*|(?:please\s+|(?:can|could|would) you\s+|"
    r"i (?:want|need|would like) (?:you )?to\s+))+",
    re.IGNORECASE,
)
_COMPARISON = re.compile(
    r"^(?:(?:(?:what (?:is|are)|what['’]s|explain|describe) )?(?:the )?"
    r"(?:differences?|diff) (?:between|btw|b/w) |compare )"
    r"(.+?)\s+(?:and|with|to|vs\.?|versus)\s+(.+)$",
    re.IGNORECASE,
)
_VERSUS = re.compile(r"^(.+?)\s+(?:vs\.?|versus)\s+(.+)$", re.I)
_END_TO_END = re.compile(r"^(?:explain |describe )?(?:the )?end[- ]to[- ]end (?:process|flow) (?:of|for|in) (.+)$", re.I)
_DEFINITION = re.compile(r"^(?:what (?:is|are)|what['’]s|(?:explain|define|describe)(?: to me)?|tell me about) (.+)$", re.I)
_PROCEDURE = re.compile(r"^how (?:(?:can|do|should) (?:i|we|you)|to) (.+)$", re.I)
_EXPLAIN_HOW = re.compile(r"^(?:explain )?how does (.+) work$", re.I)
_POSTING_HANDOFF = re.compile(r"^(?:explain )?(how (?:does|do) .+? post to) .+$", re.I)
_RFP = re.compile(r"^(?:create|draft|write|generate|prepare|build|i (?:want|need|would like)) (?:an? |the )?rfp\b", re.I)
_GREETING = re.compile(r"^(?:hi|hello|hey)(?: there| everyone)?$|^good (?:morning|afternoon|evening)$", re.I)
_ASSISTANT_IDENTITY = re.compile(
    r"^(?:who are (?:you|u)|what(?: is|['’]s) (?:your|ur|u r) name|"
    r"tell me (?:your|ur|u r) name|what should i call you)$", re.I,
)
_CODE_LIST = re.compile(
    r"^(?:list|show|give)(?: me)? (?:all |the )?(?:t[ -]?codes?|transaction codes?)(.*)$", re.I,
)
_LIST = re.compile(r"^(?:list|show|give)(?: me)? (?:all |the )?(.+)$", re.I)
_SAP_TERMS = re.compile(r"\b(?:sap|brim|fi-ca|fica|ci|cc|som|s/4hana|rfp)\b", re.I)
_SAP_CONTEXT = re.compile(r"^(?:in|for) (sap brim|sap ci|sap cc|fi-ca|sap s/4hana),\s*", re.I)


def summarize_question(question: str, *, has_attachments: bool = False) -> str:
    question = re.sub(r"^\[Attached:.*?\]\s*", "", question.lstrip(), flags=re.DOTALL)
    lines = [" ".join(line.split()).strip(" #*?!.,") for line in question.splitlines() if line.strip()]
    if lines and all(_GREETING.fullmatch(line) for line in lines) and not has_attachments:
        return "Greeting"
    topic = next(
        (_INTRO.sub("", line).strip(" #*?!.,") for line in lines if line and not _GREETING.fullmatch(line)), "",
    )
    context = _SAP_CONTEXT.match(topic)
    if context:
        topic = topic[context.end():]
    comparison = _COMPARISON.fullmatch(topic) or _VERSUS.fullmatch(topic)
    end_to_end = _END_TO_END.fullmatch(topic)
    definition = _DEFINITION.fullmatch(topic)
    procedure = _PROCEDURE.fullmatch(topic)
    how = _EXPLAIN_HOW.fullmatch(topic)
    posting_handoff = _POSTING_HANDOFF.fullmatch(topic)
    codes = _CODE_LIST.fullmatch(topic)
    listing = _LIST.fullmatch(topic)
    if _ASSISTANT_IDENTITY.fullmatch(topic):
        return "Assistant Introduction"
    if comparison:
        topic = f"{comparison[1]} vs {comparison[2]}"
    elif end_to_end:
        topic = f"{end_to_end[1]} Process Overview"
    elif posting_handoff:
        # Keep the established compact title for posting handoff questions.
        topic = f"{posting_handoff[1]}..."
    elif definition:
        topic = definition[1]
    elif procedure:
        topic = procedure[1]
    elif how:
        topic = f"{how[1]} Overview"
    elif _RFP.match(topic):
        topic = _RFP.sub("RFP Draft", topic, count=1)
    elif codes:
        topic = f"SAP Transaction Codes{codes[1]}"
    elif listing:
        topic = f"{listing[1]} List"
    else:
        if has_attachments:
            return "Document Discussion"
        if re.fullmatch(r"(?:many )?(?:thanks|thank you)(?: very much)?", topic, re.I):
            return "Thanks"
        return "SAP BRIM Question" if _SAP_TERMS.search(topic) or context else "General Question"

    topic = _SAP_TERMS.sub(lambda match: "FI-CA" if match[0].lower() == "fica" else match[0].upper(), topic)
    topic = topic.strip(" ?!,")
    if not topic or topic.casefold() == DEFAULT_CHAT_TITLE.casefold():
        return "Document Discussion" if has_attachments else "Chat Discussion"
    if len(topic) > MAX_TITLE_LENGTH:
        prefix = topic[:MAX_TITLE_LENGTH - 1]
        word_boundary = prefix.rfind(" ")
        if word_boundary >= MAX_TITLE_LENGTH // 2 and not topic[len(prefix)].isspace():
            prefix = prefix[:word_boundary]
        topic = prefix.rstrip(" ,;:-") + "…"
    return topic[0].upper() + topic[1:]


def name_chat_from_first_question(db: Session, chat: Chat, question: str, *, has_attachments: bool = False) -> None:
    if chat.title and chat.title != DEFAULT_CHAT_TITLE:
        return
    prior_question = select(Message.id).where(Message.chat_id == chat.id, Message.role == "user").exists()
    # The conditional write protects a rename or another first-message request that wins the row lock.
    db.execute(
        update(Chat)
        .where(Chat.id == chat.id, or_(Chat.title == DEFAULT_CHAT_TITLE, Chat.title == ""), ~prior_question)
        .values(title=summarize_question(question, has_attachments=has_attachments))
        .execution_options(synchronize_session=False)
    )
