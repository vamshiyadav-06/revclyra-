"""Compatibility imports for the shared, approved identity profile."""
from backend.app.core.product_identity import COMPANY_DESCRIPTION
from backend.app.services.identity_service import IdentityIntent, classify_identity

COMPANY_ANSWER = COMPANY_DESCRIPTION


def is_company_question(text: str) -> bool:
    decision = classify_identity(text)
    return bool(decision and not decision.remainder and IdentityIntent.COMPANY_INFORMATION in decision.intents)
