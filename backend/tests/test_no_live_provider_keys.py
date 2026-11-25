"""
The test suite must never reach a live provider.

A developer's repository-root .env normally holds real Groq/Gemini/OpenRouter and web-search keys. A test that
runs a code path it did not stub (for example a strict-grounding repair call) would then spend real tokens.
conftest.py blanks every provider key before any service is imported; these tests pin that guard.
"""

import os

import pytest

from backend.app.config import settings
from backend.app.services import provider_keys
from backend.app.services.llm_service import llm_service

PROVIDER_KEY_SETTINGS = (
    "GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "LLM_API_KEY", "WEB_SEARCH_API_KEY",
    "GROQ_API_KEY_FALLBACK_1", "GROQ_API_KEY_FALLBACK_2", "GROQ_API_KEY_FALLBACK_3",
    "GEMINI_API_KEY_FALLBACK_1", "GEMINI_API_KEY_FALLBACK_2", "GEMINI_API_KEY_FALLBACK_3",
    "OPENROUTER_API_KEY_FALLBACK_1", "OPENROUTER_API_KEY_FALLBACK_2", "OPENROUTER_API_KEY_FALLBACK_3",
)


@pytest.mark.parametrize("name", PROVIDER_KEY_SETTINGS)
def test_provider_key_settings_are_blank_during_tests(name):
    assert getattr(settings, name) == ""
    assert not os.environ.get(name)


def test_the_llm_service_has_no_usable_key():
    assert llm_service.groq_api_key == ""
    assert llm_service.gemini_api_key == ""
    assert llm_service.openrouter_api_key == ""
    for provider in ("groq", "gemini", "openrouter"):
        assert provider_keys.fallback_keys(provider) == []
