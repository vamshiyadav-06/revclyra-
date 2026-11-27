"""
Test database isolation.

Many tests create users, chats and documents through SessionLocal, so the suite must
never run against the live database. Tests use "<DATABASE_URL database>_test" on the
same PostgreSQL server (or TEST_DATABASE_URL when set). Create it as a clone of the
live database, which also gives retrieval tests the real indexed knowledge base:

    docker exec sap_assistant_postgres createdb -U sap_assistant -O sap_brim_ai -T sap_brim_ai sap_brim_ai_test

This module runs before any test module imports backend.app.database, so the engine
is bound to the test database from the start.
"""

import os

from sqlalchemy.engine import make_url

from backend.app.config import settings


def _resolve_test_database_url() -> str:
    explicit = os.getenv("TEST_DATABASE_URL")
    if explicit:
        return explicit
    if not settings.DATABASE_URL:
        return ""
    url = make_url(settings.DATABASE_URL)
    if url.database.endswith("_test"):
        return settings.DATABASE_URL
    return url.set(database=f"{url.database}_test").render_as_string(hide_password=False)


TEST_DATABASE_URL = _resolve_test_database_url()
if TEST_DATABASE_URL:
    if not make_url(TEST_DATABASE_URL).database.endswith("_test"):
        raise RuntimeError(
            "Refusing to run tests against a database whose name does not end in '_test' "
            f"({make_url(TEST_DATABASE_URL).database}). Tests write data."
        )
    settings.DATABASE_URL = TEST_DATABASE_URL
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL

# Public self-registration is off by default (AUDIT_REPORT F-01); many tests register throwaway accounts.
# Tests of the default patch it back to False.
settings.REGISTRATION_ENABLED = True

# No background index rebuilds racing the tests that ingest, delete or patch retrieval; tests of the
# warm-up enable it explicitly.
settings.RETRIEVAL_CACHE_WARMUP = False

# No in-process ingestion worker threads polling the test database; tests of the worker start one explicitly.
settings.INGESTION_WORKER_MODE = "off"

# The suite must never reach a live provider. A developer's .env normally holds real provider and web-search
# keys, and a test that runs an unstubbed code path (e.g. a strict-grounding repair call) would spend real tokens.
# Blank them here, before any service is imported (the LLM service reads its keys when it is created); tests that
# need a key set a sentinel with monkeypatch. test_no_live_provider_keys.py pins this guard.
_PROVIDER_KEY_SETTINGS = (
    "GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "LLM_API_KEY", "WEB_SEARCH_API_KEY",
    "GROQ_API_KEY_FALLBACK_1", "GROQ_API_KEY_FALLBACK_2", "GROQ_API_KEY_FALLBACK_3",
    "GEMINI_API_KEY_FALLBACK_1", "GEMINI_API_KEY_FALLBACK_2", "GEMINI_API_KEY_FALLBACK_3",
    "OPENROUTER_API_KEY_FALLBACK_1", "OPENROUTER_API_KEY_FALLBACK_2", "OPENROUTER_API_KEY_FALLBACK_3",
)
for _key_name in _PROVIDER_KEY_SETTINGS:
    setattr(settings, _key_name, "")
    os.environ.pop(_key_name, None)


import pytest


@pytest.fixture(scope="session", autouse=True)
def _test_database_at_head_revision():
    """Bring the *_test database to the latest Alembic revision once per run. Most tests use SessionLocal
    or a TestClient without its lifespan, so nothing else would add columns from new migrations (e.g. the
    users columns of 0006_organisations) before they write rows. Migrations are idempotent."""
    if TEST_DATABASE_URL:
        from sqlalchemy.exc import OperationalError
        from backend.app.database import DatabaseConnectionError, run_migrations
        try:
            run_migrations()
        except (OperationalError, DatabaseConnectionError):
            pass  # tests that need PostgreSQL report the connection problem themselves
    yield


@pytest.fixture
def fx():
    """Organisations and users created through OrgFixtures, removed after the test (was copied into nine test
    modules; audit INF-24)."""
    from backend.tests.org_helpers import OrgFixtures
    fixtures = OrgFixtures()
    yield fixtures
    fixtures.cleanup()


@pytest.fixture(autouse=True)
def _reset_dependency_overrides():
    """A dependency override left behind by one test (e.g. a fake current user) must not
    authenticate requests in later tests; that masked auth regressions in test_security.py."""
    yield
    from backend.app.main import app
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    """Rate limits stay enabled in tests, but every test starts with empty counters, so the shared
    TestClient address cannot exhaust a budget across unrelated tests."""
    from backend.app.security.ratelimit import rate_limiter
    rate_limiter.reset()
    yield


@pytest.fixture(autouse=True)
def _reset_model_cooldowns():
    """A fake 404/429 in one test must not make later tests skip that model name."""
    from backend.app.services.llm_service import model_cooldowns
    model_cooldowns.clear()
    yield
    model_cooldowns.clear()


# Modules that test the strict evidence-only behavior (verify -> repair -> guard -> notice, citation-only
# prompts). Reference mode is the default; the strict behavior stays available with
# REFERENCE_MODE_ENABLED=False, and these modules keep guarding it. test_reference_mode.py covers the default.
_STRICT_GROUNDING_MODULES = {
    "test_adaptive_rag_pipeline", "test_answer_style_router", "test_audit_rag_pipeline",
    "test_bp_block_regression", "test_llm_web_fallback_chain", "test_provider_search_fallbacks",
    "test_solution_design_answers",
}


@pytest.fixture(autouse=True)
def _reference_mode_per_module(request, monkeypatch):
    if request.module.__name__.rsplit(".", 1)[-1] in _STRICT_GROUNDING_MODULES:
        monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", False)
    yield


@pytest.fixture(autouse=True)
def _intent_analyzer_offline(monkeypatch):
    """The LLM intent analyzer is the first call of every question. Tests run offline, so it reports 'model
    unavailable' (None) and the rule-based routing answers; test_intent_analysis.py supplies fake replies."""
    from backend.app.services.llm_service import llm_service
    monkeypatch.setattr(llm_service, "analyze_question_intent", lambda prompt: None)
    yield


class _NoDatabaseSession:
    """The optional-step worker's own session in tests (rag_stages/deadline.py): it never connects."""

    def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _optional_worker_isolation(monkeypatch):
    """Optional RAG steps run in worker threads with their own database session (rag_stages/deadline.py). No test
    opens a real connection there, and a worker slot held by one test (a timed-out stub still running) can never
    make the next test's optional steps busy: a dummy session factory and a fresh slot count for every test."""
    from backend.app.services.rag_stages import deadline
    monkeypatch.setattr(deadline, "worker_session_factory", _NoDatabaseSession)
    deadline.reset_worker_slots()
    yield
    deadline.reset_worker_slots()


@pytest.fixture
def open_scope(monkeypatch):
    """Lets a test exercise the open-scope (SAP_ONLY_SCOPE off) paths that answer non-SAP questions."""
    from backend.app.config import settings
    monkeypatch.setattr(settings, "SAP_ONLY_SCOPE", False)


_RAG_STAGE_FLAGS = (
    "RAG_STAGE_TRACE_ENABLED", "EVIDENCE_QUALITY_ENABLED", "ADAPTIVE_RAG_ROUTER_ENABLED",
    "CORRECTIVE_RETRIEVAL_ENABLED", "THIN_EVIDENCE_POLICY_ENABLED", "CONTEXT_PACKING_FOR_GENERATION_ENABLED",
    # The "no supporting source" notice appends text to an answer built without any passage; the flag-off golden
    # baseline keeps today's answers, and test_brim_scope.py turns the notice on for its own tests.
    "UNSUPPORTED_ANSWER_NOTICE_ENABLED",
)


@pytest.fixture(scope="session", autouse=True)
def _rag_stages_off_for_session():
    """Module- and session-scoped fixtures run before any function-scoped fixture, so the per-test pin below
    would come too late for them (e.g. a module fixture that builds an answer through the pipeline). Pin the
    flags off for the whole session and restore the originals at teardown."""
    originals = {name: getattr(settings, name) for name in _RAG_STAGE_FLAGS}
    for name in _RAG_STAGE_FLAGS:
        setattr(settings, name, False)
    try:
        yield
    finally:
        for name, value in originals.items():
            setattr(settings, name, value)


@pytest.fixture(autouse=True)
def _rag_stages_off(monkeypatch):
    """The RAG stage flags default to on in production. Existing suites pin today's behaviour, so every test
    starts with them off; tests of a stage opt in with the rag_stages_on fixture."""
    for name in _RAG_STAGE_FLAGS:
        monkeypatch.setattr(settings, name, False)
    yield


@pytest.fixture
def rag_stages_on(monkeypatch, _rag_stages_off):
    """Turns the RAG stage flags on (trace, evidence quality, adaptive router, corrective retrieval, thin policy,
    context packing for generation)."""
    for name in _RAG_STAGE_FLAGS:
        monkeypatch.setattr(settings, name, True)
    yield

@pytest.fixture
def tavily_client(monkeypatch):
    """Exercise the production web and image adapters with an offline SDK response."""
    from unittest.mock import MagicMock
    from backend.app.services.search import unified_search_service

    client = MagicMock()
    monkeypatch.setattr(unified_search_service.tavily, "_client", client)
    return client
