"""The suite runs on the documented defaults, not on a developer's local .env choices.

A local .env selecting another dense retrieval profile (for example RAG_DENSE_EMBEDDING_PROFILE=bge_m3 for an
evaluation database) made five unrelated ingestion/retrieval/readiness tests fail on 2026-12-10. conftest.py pins
the profile; tests of other profiles set it explicitly with monkeypatch.
"""

from backend.app.config import settings


def test_dense_profile_is_the_code_default_during_tests():
    assert settings.RAG_DENSE_EMBEDDING_PROFILE == "minilm"
