"""Greeting patterns shared by scope checks, routing and follow-up rewriting."""

_SHARED = (
    r"^(hi+|hey+|hello+|howdy|hola|namaste|greetings)\b",
    r"^(good\s+(morning|afternoon|evening|night|day))\b",
    r"\b(what\s+are\s+you\s+doing|what're\s+you\s+doing|what\s+are\s+u\s+doing|what\s+r\s+u\s+doing)\b",
    r"\b(who\s+are\s+you|what\s+is\s+your\s+name|what's\s+your\s+name|introduce\s+yourself)\b",
    r"\b(thank\s+you|thanks|thx|thank\s+u)\b",
    r"^(ok|okay|cool|nice|great|awesome|fine|alright|sure)\b",
)

ROUTER_GREETINGS = (*_SHARED,
    r"\b(how\s+are\s+you|how\s+r\s+u|how're\s+you|how\s+is\s+it\s+going|how\s+do\s+you\s+feel)\b",
    r"\b(how\s+(was|is)\s+your\s+(day|week|weekend|morning|evening)|how('s|\s+has)\s+your\s+(day|week)\s+(been|going)|how\s+have\s+you\s+been|what'?s\s+up|wassup)\b",
    r"\b(what\s+can\s+you\s+do|what\s+do\s+you\s+do|tell\s+me\s+about\s+yourself|how\s+can\s+you\s+help\s+me)\b",
    r"\b(bye|goodbye|see\s+you|cya|have a (good|great|nice) day)\b",
    r"\b(tell\s+me\s+a\s+joke|make\s+me\s+laugh|sing\s+a\s+song|write\s+a\s+poem)\b",
    r"\b(are\s+you\s+(happy|sad|real|human|ai|bot))\b",
)

CLASSIFIER_GREETINGS = (*_SHARED,
    r"\b(how\s+are\s+you|how're\s+you|how\s+is\s+it\s+going|how\s+do\s+you\s+feel)\b",
    r"\b(what\s+can\s+you\s+do|what\s+do\s+you\s+do|tell\s+me\s+about\s+yourself|how\s+can\s+you\s+help\s+me|how\s+to\s+use\s+you|use\s+me)\b",
    r"\b(tell\s+me\s+a\s+joke|make\s+me\s+laugh|sing\s+a\s+song|write\s+a\s+story|write\s+a\s+poem)\b",
    r"\b(bye|goodbye|see\s+you|cya)\b",
    r"\b(i\s+love\s+you|i\s+hate\s+you|do\s+you\s+love\s+me|are\s+you\s+(happy|sad|real|human|ai|bot))\b",
    r"\b(help|start|get\s+started)\b",
)

REWRITER_GREETINGS = (*_SHARED,
    r"\b(how\s+are\s+you|how're\s+you|how\s+is\s+it\s+going|how\s+do\s+you\s+feel)\b",
    r"\b(what\s+can\s+you\s+do|what\s+do\s+you\s+do|tell\s+me\s+about\s+yourself|how\s+to\s+use\s+you|use\s+me)\b",
    r"\b(bye|goodbye|see\s+you|cya)\b",
    r"\b(love\s+you|hate\s+you|are\s+you\s+(happy|sad|real|human|ai|bot))\b",
)
