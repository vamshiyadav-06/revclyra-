"""Deployment preflight (backend/app/preflight.py) and the tester-account script (backend/scripts/create_user.py)."""

import importlib.util
import uuid

import pytest

from backend.app.config import ROOT_DIR, Settings
from backend.app.database import SessionLocal
from backend.app.models.user import User
from backend.app.preflight import check_database, check_settings, main
from backend.app.security.auth import verify_password

PRIVATE = {
    "PARSER_PROCESS_ISOLATION": True, "PARSER_REQUIRE_OS_SANDBOX": True,
    "JWT_SECRET": "j" * 48,
    "ADMIN_API_KEY": "",
    "SUPER_ADMIN_EMAIL": "admin@staging.example.com",
    "SUPER_ADMIN_PASSWORD": "a-private-admin-password",
    "DATABASE_URL": "postgresql://sap_brim_ai:Q2v8_private-db@postgres:5432/sap_brim_ai",
    "APP_DOMAIN": "staging.example.com",
    "ALLOWED_ORIGINS": "https://staging.example.com",
    "ENVIRONMENT": "production",
    "SSRF_REQUIRE_PROXY": True,
    "OUTBOUND_HTTP_PROXY_URL": "http://proxy.staging.example.com:8080",
    "REGISTRATION_ENABLED": False,
    "RATE_LIMIT_ENABLED": True,
    "REDIS_URL": "redis://:test-only@redis:6379/0",
    "LLM_ALLOWED_PROVIDERS": "groq,gemini,openrouter",
    "GROQ_API_KEY": "", "GEMINI_API_KEY": "", "OPENROUTER_API_KEY": "or-test-key", "LLM_API_KEY": "",
    "WEB_FALLBACK_ENABLED": False, "WEB_SEARCH_API_KEY": "",
}


def _settings(**overrides):
    return Settings(_env_file=None, **{**PRIVATE, **overrides})


def test_parser_preflight_exercises_child_and_fails_closed(monkeypatch, capsys):
    from backend.app.services import parser_isolation
    seen = []
    def parse(*args, **kwargs):
        seen.append((args, kwargs))
        return {'text': 'Synthetic parser preflight'}
    monkeypatch.setattr(parser_isolation, 'parse', parse)
    factory = lambda: _settings(PARSER_PROCESS_ISOLATION=True, PARSER_REQUIRE_OS_SANDBOX=True)
    assert main(['--expect-production', '--check-parser'], settings_factory=factory) == 0
    assert len(seen) == 1 and seen[0][1]['data'] == b'Synthetic parser preflight'
    def fail(*args, **kwargs):
        raise RuntimeError('synthetic private diagnostic must not be printed')
    monkeypatch.setattr(parser_isolation, 'parse', fail)
    assert main(['--expect-production', '--check-parser'], settings_factory=factory) == 1
    output = capsys.readouterr().out
    assert 'isolated document parser unavailable' in output
    assert 'synthetic private diagnostic' not in output


def test_preflight_rejects_an_administrator_address_that_cannot_sign_in():
    report = check_settings(_settings(SUPER_ADMIN_EMAIL='invalid-private-value'))
    assert report.failed and any('SUPER_ADMIN_EMAIL must be accepted' in value for value in report.lines)
    assert all('invalid-private-value' not in value for value in report.lines)


def test_a_complete_staging_configuration_passes(monkeypatch):
    monkeypatch.setenv("ACCESS_MODE", "basic_auth")
    monkeypatch.setenv("STAGING_BASIC_AUTH_USER", "stage")
    monkeypatch.setenv("STAGING_BASIC_AUTH_HASH", "hashed-password")
    monkeypatch.setenv("WEB_BIND", "127.0.0.1")
    report = check_settings(_settings(), expect_staging=True)
    assert not report.failed, report.lines
    assert any("LLM providers with a key: openrouter" in line for line in report.lines)


@pytest.mark.parametrize("overrides, expected", [
    ({"JWT_SECRET": "short"}, "JWT_SECRET"),
    ({"DATABASE_URL": "postgresql://sap_brim_ai:change-me-app-password@postgres:5432/sap_brim_ai"}, "template database password"),
    ({"ALLOWED_ORIGINS": "https://localhost"}, "ALLOWED_ORIGINS"),
    ({"OPENROUTER_API_KEY": ""}, "no allowed LLM provider has an API key"),
    ({"LLM_ALLOWED_PROVIDERS": "groq,acme"}, "unknown providers: acme"),
    ({"DATABASE_URL": "sqlite:///x.db"}, "DATABASE_URL must be postgresql"),
])
def test_unsafe_or_incomplete_settings_fail(overrides, expected):
    report = check_settings(_settings(**overrides))
    assert report.failed
    assert any(expected in line for line in report.lines), report.lines


def test_staging_requires_closed_sign_up_and_production_mode():
    open_signup = check_settings(_settings(REGISTRATION_ENABLED=True), expect_staging=True)
    assert open_signup.failed and any("REGISTRATION_ENABLED" in line for line in open_signup.lines)
    dev_mode = check_settings(_settings(ENVIRONMENT="development", ALLOWED_ORIGINS="http://localhost:5173"),
                              expect_staging=True)
    assert dev_mode.failed and any("ENVIRONMENT" in line for line in dev_mode.lines)


def test_report_never_contains_secret_values():
    settings = _settings(JWT_SECRET="short-secret-value")
    lines = "\n".join(check_settings(settings).lines + check_database(
        settings, connect=lambda s: (_ for _ in ()).throw(RuntimeError(s.DATABASE_URL))).lines)
    for value in ("short-secret-value", "Q2v8_private-db", "or-test-key", "a-private-admin-password"):
        assert value not in lines


def test_database_preflight_uses_the_shipped_psycopg2_driver(monkeypatch):
    from sqlalchemy.engine import make_url
    import sqlalchemy
    from backend.app.preflight import _connect

    observed = []

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, statement): observed.append(str(statement))

    class Engine:
        def connect(self): return Connection()
        def dispose(self): observed.append("disposed")

    def create(url, **kwargs):
        observed.append(make_url(url).drivername)
        return Engine()

    monkeypatch.setattr(sqlalchemy, "create_engine", create)
    _connect(_settings())
    assert observed == ["postgresql+psycopg2", "SELECT 1", "disposed"]


def test_main_exit_codes_and_database_check(capsys, monkeypatch):
    monkeypatch.setenv("ACCESS_MODE", "basic_auth")
    monkeypatch.setenv("STAGING_BASIC_AUTH_USER", "stage")
    monkeypatch.setenv("STAGING_BASIC_AUTH_HASH", "hashed-password")
    monkeypatch.setenv("WEB_BIND", "127.0.0.1")
    assert main(["--expect-staging"], settings_factory=_settings) == 0
    assert "PREFLIGHT PASSED" in capsys.readouterr().out
    assert main([], settings_factory=lambda: _settings(JWT_SECRET="x")) == 1
    assert "PREFLIGHT FAILED" in capsys.readouterr().out
    unreachable = check_database(_settings(), connect=lambda s: (_ for _ in ()).throw(OSError("down")))
    assert unreachable.failed and "database not reachable (OSError)" in unreachable.lines[0]


def _create_user_module():
    spec = importlib.util.spec_from_file_location("create_user", ROOT_DIR / "backend" / "scripts" / "create_user.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_create_user_script_creates_a_usable_individual_account_once():
    module = _create_user_module()
    email = f"Tester-{uuid.uuid4().hex[:10]}@Staging.Example.com"
    db = SessionLocal()
    try:
        user = module.create_individual_user(db, email, "  Staging Tester ", "tester-pass-1")
        assert user.email == email.lower() and user.name == "Staging Tester"
        assert not user.is_admin and user.account_type == "individual" and user.is_active
        assert verify_password("tester-pass-1", user.password_hash)
        with pytest.raises(module.AccountError, match="already exists"):
            module.create_individual_user(db, email.upper(), "Other", "tester-pass-2")
        with pytest.raises(module.AccountError, match="password"):
            module.create_individual_user(db, f"x{uuid.uuid4().hex[:8]}@example.com", "Name", "short")
    finally:
        db.query(User).filter(User.email == email.lower()).delete()
        db.commit()
        db.close()


def test_production_mode_requires_rate_limits_and_a_shared_store():
    ok = check_settings(_settings(REDIS_URL="redis://:x@redis:6379/0"), expect_production=True)
    assert not ok.failed, ok.lines

    bad = check_settings(_settings(ENVIRONMENT="development", RATE_LIMIT_ENABLED=False, REDIS_URL=""),
                         expect_production=True)
    text = " ".join(bad.lines)
    assert bad.failed
    assert "ENVIRONMENT must be 'production'" in text
    assert "RATE_LIMIT_ENABLED must be True" in text
    assert "REDIS_URL is not set" in text


def test_production_mode_warns_about_open_sign_up(monkeypatch):
    monkeypatch.delenv("ACCESS_MODE", raising=False)
    report = check_settings(_settings(REGISTRATION_ENABLED=True, REDIS_URL="redis://:x@redis:6379/0"),
                            expect_production=True)
    assert not report.failed
    assert any(line.startswith("WARN") and "REGISTRATION_ENABLED" in line for line in report.lines)


FREE_ONLY = "liquid/lfm-2.5-2.6b:free,nvidia/nemotron-3.5-lightning:free"


def _no_model_warnings(report):
    return [line for line in report.lines if line.startswith("WARN") and "no eligible model" in line]


def test_preflight_warns_when_a_keyed_provider_has_only_free_models_and_free_tier_is_off():
    # Live finding 2026-12-16: OpenRouter had 4 keys, but every configured model was ':free' with
    # LLM_ALLOW_FREE_TIER=False, so the Groq -> Gemini -> OpenRouter chain could never reach OpenRouter.
    report = check_settings(_settings(LLM_OPENROUTER_MODELS=FREE_ONLY, LLM_ALLOW_FREE_TIER=False,
                                      OPENROUTER_API_KEY="or-test-key"))
    warnings = _no_model_warnings(report)
    assert len(warnings) == 1 and warnings[0].startswith("WARN  openrouter has an API key")
    assert not report.failed  # a warning only: deploy gates are unchanged
    assert "or-test-key" not in "\n".join(report.lines)


@pytest.mark.parametrize("overrides", [
    {"LLM_ALLOW_FREE_TIER": True},
    {"LLM_OPENROUTER_MODELS": FREE_ONLY + ",openai/gpt-4.1-mini"},
    {"LLM_PROVIDER": "openrouter", "LLM_MODEL": "openai/gpt-4.1-mini"},
    {"OPENROUTER_API_KEY": "", "GROQ_API_KEY": "gsk-test"},  # no OpenRouter key: nothing to warn about
])
def test_preflight_stays_quiet_when_the_keyed_provider_has_an_eligible_model(overrides):
    settings = _settings(**{"LLM_OPENROUTER_MODELS": FREE_ONLY, "LLM_ALLOW_FREE_TIER": False, **overrides})
    assert _no_model_warnings(check_settings(settings)) == []


@pytest.mark.parametrize("provider", ["groq", "gemini", "openrouter"])
@pytest.mark.parametrize("allow_free", [False, True])
def test_preflight_model_eligibility_matches_the_router(monkeypatch, provider, allow_free):
    from backend.app.config import settings as live_settings
    from backend.app.preflight import _eligible_models
    from backend.app.services.llm_service import LLMService

    values = {"LLM_PROVIDER": provider, "LLM_MODEL": "primary/model", "LLM_ALLOW_FREE_TIER": allow_free,
              f"LLM_{provider.upper()}_MODELS": "a/model,b/model:free,primary/model"}
    for name, value in values.items():
        monkeypatch.setattr(live_settings, name, value, raising=False)
    expected = LLMService._configured_models(provider, [])
    assert _eligible_models(_settings(**values), provider) == expected


# ----------------------------------------------------------------------------- smart routing settings

def _routing_warnings(report):
    names = ("LLM_ROUTING_STRATEGY", "LLM_MODEL_PRICING", "LLM_DAILY_BUDGET_USD", "LLM_REQUIRE_FREE_MODELS")
    return [line for line in report.lines if line.startswith("WARN") and line[6:].startswith(names)]


@pytest.mark.parametrize("overrides, expected", [
    ({"LLM_ROUTING_STRATEGY": "fastest"}, "LLM_ROUTING_STRATEGY"),
    ({"LLM_MODEL_PRICING": "{not json"}, "LLM_MODEL_PRICING"),
    ({"LLM_DAILY_BUDGET_USD": 5.0}, "LLM_DAILY_BUDGET_USD"),
    ({"LLM_REQUIRE_FREE_MODELS": True, "LLM_ALLOW_FREE_TIER": False}, "LLM_REQUIRE_FREE_MODELS"),
])
def test_preflight_warns_about_routing_settings_that_cannot_work(overrides, expected):
    report = check_settings(_settings(GROQ_API_KEY="gsk-test", **overrides))
    warnings = _routing_warnings(report)
    assert len(warnings) == 1 and warnings[0][6:].startswith(expected), report.lines
    assert not report.failed
    assert "gsk-test" not in "\n".join(report.lines)


@pytest.mark.parametrize("overrides", [
    {},
    {"LLM_ROUTING_STRATEGY": "Adaptive"},
    {"LLM_DAILY_BUDGET_USD": 5.0, "LLM_MODEL_PRICING": '{"groq:m": {"input": 1, "output": 2}}'},
    {"LLM_REQUIRE_FREE_MODELS": True, "LLM_GROQ_MODELS": "m", "LLM_MODEL_PRICING": '{"groq:m": {"input": 0, "output": 0}}'},
    {"LLM_REQUIRE_FREE_MODELS": True, "LLM_ALLOW_FREE_TIER": True, "LLM_GROQ_MODELS": "m:free"},
])
def test_preflight_accepts_workable_routing_settings(overrides):
    report = check_settings(_settings(GROQ_API_KEY="gsk-test", **{"LLM_PROVIDER": "groq", "LLM_MODEL": "", **overrides}))
    assert _routing_warnings(report) == [], report.lines
