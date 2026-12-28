"""Routing intent for RFP requests: a change to an RFP the user already has, versus a request for a new RFP.

One rule, mirrored by the chat page (frontend/src/components/chat/documentDiscovery.ts), so the browser and the
API route a message the same way. A message asks to change an existing RFP when it refers to an RFP that already
exists ("the attached RFP", "my RFP", "a corrected RFP", "an updated version of ...") and contains an instruction
to change it. Questions and requests for advice about an RFP ("What should I add to this proposal?") are not
change requests: they are answered in the chat and the document is left alone.
"""
import re

_DOC = r"(?:rfp|request\s+for\s+proposal|proposal|tender(?:\s+document)?|existing\s+document)"
DOC_TERM = re.compile(rf"\b{_DOC}\b", re.I)

# The RFP already exists: a determiner or upload word in front of it.
_EXISTING = re.compile(
    rf"\b(?:the|this|that|these|my|our|your|attached|uploaded|enclosed|provided|shared|existing|current|original|"
    rf"previous|old|draft|above)\b(?:\s+[\w-]+){{0,3}}?\s+{_DOC}\b", re.I)

_CHANGED = (r"updated|revised|corrected|improved|modified|amended|edited|fixed|enhanced|rewritten|reworked|refined|"
            r"completed|cleaned[-\s]up|polished|finali[sz]ed|redlined|marked[-\s]up|strengthened|expanded")
# "an improved version", "the corrected RFP", "a revised copy".
_CHANGED_TARGET = re.compile(
    rf"\b(?:{_CHANGED})\s+(?:[\w-]+\s+){{0,2}}?(?:version|copy|edition|draft|document|file|{_DOC})\b", re.I)
# "the attached RFP, corrected", "my RFP to be updated".
_TARGET_CHANGED = re.compile(rf"\b{_DOC}\b[\s,]+(?:to\s+be\s+|be\s+)?(?:{_CHANGED})\b", re.I)
_VERSION_OF = re.compile(r"\b(?:version|copy|edition)\s+of\b", re.I)

_CHANGE_VERBS = (r"modify|update|revise|edit|change|add|insert|include|remove|delete|drop|replace|correct|fix|adjust|"
                 r"amend|improve|enhance|strengthen|refine|re-?write|redraft|rework|restructure|reorgani[sz]e|"
                 r"complete|fill\s+in|expand|extend|clarify|tighten|clean\s+up|de-?duplicate|consolidate|"
                 r"harmoni[sz]e|standardi[sz]e|polish|proofread|resolve|make")
# A change verb used as an instruction: at the start of a sentence or clause, after "and"/"then"/"please", or after
# "can you"/"I need you to". "What should I add" is not an instruction: the verb follows "I".
_INSTRUCTION = re.compile(
    rf"(?:^|[.!;:,\n(]|\b(?:and|then|also|please|kindly|plus)\b|\b(?:can|could|would|will)\s+you\b|"
    rf"\bi\s+(?:want|need|would\s+like|'d\s+like)\s+you\s+to\b|\bhelp\s+me\b)\s*"
    rf"(?:please\s+|also\s+|then\s+|just\s+)?(?:{_CHANGE_VERBS})\b", re.I)

# A request for a new RFP: "create an RFP", "draft the request for proposal for ..." (not "make the uploaded RFP ...").
_NEW_RFP = re.compile(
    rf"\b(?:create|draft|prepare|write|build|develop|generate|produce|make)\s+(?:me\s+)?"
    rf"(?:(?!(?:attached|uploaded|enclosed|existing|current|original|this|that|my|your)\b)[\w-]+\s+){{0,4}}?{_DOC}\b",
    re.I)

_QUESTION = re.compile(
    r"^\s*(?:what|which|why|how|when|where|who|whom|whose|is|are|was|were|does|do|did|has|have|should|shall|"
    r"(?:can|could|may|would|will)\s+(?:i|we|it|this|they)|am\s+i|isn't|aren't|doesn't|don't)\b", re.I)
_ADVICE = re.compile(
    r"^\s*(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+)?(?:tell\s+me|explain|describe|suggest|recommend|"
    r"advise|list|identify|point\s+out|highlight|summari[sz]e|assess|evaluate|analy[sz]e|critique|comment\s+on|"
    r"give\s+me\s+(?:feedback|suggestions|recommendations|a\s+list)|let\s+me\s+know)\b", re.I)
_SENTENCES = re.compile(r"(?<=[.?!])\s+|\n+")


def is_rfp_change_request(text: str) -> bool:
    """The message asks to change an RFP that already exists (the attachment check is the caller's)."""
    text = (text or "").strip()
    if not DOC_TERM.search(text):
        return False
    changed_target = bool(_CHANGED_TARGET.search(text) or _TARGET_CHANGED.search(text))
    if not (_EXISTING.search(text) or changed_target):
        return False
    if _NEW_RFP.search(text) and not changed_target and not _VERSION_OF.search(text):
        return False  # "Create an RFP from the attached brief and add a testing section" asks for a new RFP
    for sentence in _SENTENCES.split(text):
        if not sentence.strip() or _QUESTION.match(sentence):
            continue
        if _ADVICE.match(sentence):
            # "Identify the gaps and add the missing criteria" still instructs a change after the advice verb.
            if _INSTRUCTION.search(sentence[1:]):
                return True
            continue
        if _INSTRUCTION.search(sentence) or _CHANGED_TARGET.search(sentence) or _TARGET_CHANGED.search(sentence):
            return True
    return False
