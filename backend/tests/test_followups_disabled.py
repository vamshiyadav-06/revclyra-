"""'Recommended follow-up questions' are off by default (owner request, 2026-11-25): no suggestions and no LLM call."""

from unittest.mock import patch

from backend.app.config import settings
from backend.app.services.followup_service import FollowupService, followup_service


def _forbid(*_args, **_kwargs):
    raise AssertionError("no LLM call may be made for follow-up suggestions")


def test_follow_up_suggestions_are_off_by_default():
    assert settings.FOLLOWUP_QUESTION_COUNT == 0
    assert followup_service.enabled is False


def test_a_disabled_service_returns_no_questions_and_never_calls_the_model():
    assert followup_service.generate_followup_questions("What is CI?", "CI bills items.", [], _forbid) == []
    assert followup_service.generate_starter_followups() == []
    assert followup_service.generate_deterministic_followups("What is CI?", "CI bills items.", []) == []


def test_setting_a_count_turns_them_back_on():
    with patch.object(settings, "FOLLOWUP_QUESTION_COUNT", 3):
        service = FollowupService()
    assert service.enabled is True
    assert len(service.generate_starter_followups()) == 3
    assert len(service.generate_deterministic_followups("How does dunning work?", "Dunning runs.", [])) == 3
