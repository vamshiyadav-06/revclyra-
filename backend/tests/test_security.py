
import secrets
from pathlib import Path
from unittest.mock import Mock

import pytest

from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.config import Settings, settings, security_settings_errors

client = TestClient(app)


def test_admin_ingestion_blocked_for_normal_users():
    # Normal user login
    client.post(
        "/api/auth/register",
        json={
            "email": "normal_dev_user@sap.com",
            "name": "Normal User",
            "password": "Password123!",
        },
    )
    login_resp = client.post(
        "/api/auth/login",
        json={
            "email": "normal_dev_user@sap.com",
            "password": "Password123!",
        },
    ).json()
    normal_token = login_resp["access_token"]

    # Attempt to trigger admin ingestion without admin key
    resp = client.post(
        "/api/admin/documents/ingest",
        headers={"Authorization": f"Bearer {normal_token}"},
    )
    assert resp.status_code == 403

    # If the user is not admin and has no X-Admin-Key, it must return 403
    resp_no_token = client.post("/api/admin/documents/ingest")
    assert resp_no_token.status_code == 403


def test_admin_ingestion_allowed_with_admin_key(monkeypatch):
    from backend.app.api import admin

    queued = Mock(return_value={"status": "started", "message": "Queued 2 document(s) for processing.",
                                "job_id": "job-1", "queued": 2, "progress": {"internal": "not returned"}})
    monkeypatch.setattr(admin.document_processing_service, "start_processing", queued)
    key = secrets.token_urlsafe(48)
    monkeypatch.setattr(settings, "ADMIN_API_KEY", key)

    resp = client.post(
        "/api/admin/documents/ingest",
        headers={"X-Admin-Key": key},
    )
    assert resp.status_code == 202
    assert resp.json() == {"status": "started", "message": "Queued 2 document(s) for processing.",
                           "job_id": "job-1", "queued": 2}
    queued.assert_called_once()


def test_legacy_ingest_route_goes_through_the_queue_not_the_in_request_ingestion():
    # 2026-12-24 audit: the route ran ingest.run_ingestion inside the request, bypassing the queue's worker
    # ownership, leases, source-path checks and duplicate protection.
    import inspect
    from backend.app.api import admin

    assert not hasattr(admin, "run_ingestion")
    assert "start_processing" in inspect.getsource(admin.trigger_ingestion)


def test_admin_key_rejected_when_wrong_or_unset(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_API_KEY", secrets.token_urlsafe(48))
    assert client.get(
        "/api/documents",
        headers={"X-Admin-Key": "wrong-key"},
    ).status_code == 403

    # An unset key disables key access; an empty header must not match it.
    monkeypatch.setattr(settings, "ADMIN_API_KEY", "")
    assert client.get(
        "/api/documents",
        headers={"X-Admin-Key": ""},
    ).status_code == 403
    assert client.get(
        "/api/documents",
        headers={"X-Admin-Key": "sap-admin-dev-secret-key-999"},
    ).status_code == 403


def test_published_or_weak_secrets_are_reported():
    good = secrets.token_urlsafe(48)

    # Explicit development environment keeps this test independent
    # of production-only SSRF proxy requirements.
    ok = Settings(
        ENVIRONMENT="development",
        JWT_SECRET=good,
        ADMIN_API_KEY="",
        SUPER_ADMIN_EMAIL="",
        SUPER_ADMIN_PASSWORD="",
    )
    assert security_settings_errors(ok) == []

    for bad in (
        {"JWT_SECRET": "sap-super-secret-jwt-key-2026-production-ready"},
        {"JWT_SECRET": "short"},
        {"ADMIN_API_KEY": "sap-admin-dev-secret-key-999"},
        {"SUPER_ADMIN_EMAIL": "admin@example.com"},
    ):
        values = {
            "ENVIRONMENT": "development",
            "JWT_SECRET": good,
            "ADMIN_API_KEY": "",
            "SUPER_ADMIN_EMAIL": "",
            "SUPER_ADMIN_PASSWORD": "",
            **bad,
        }
        assert security_settings_errors(Settings(**values)), bad


def test_published_admin_password_is_refused_without_storing_it_in_plain_text(
    monkeypatch,
):
    import hashlib
    from backend.app import config

    published = "an-example-published-password"

    monkeypatch.setattr(
        config,
        "PUBLISHED_SECRET_HASHES",
        config.PUBLISHED_SECRET_HASHES
        | {hashlib.sha256(published.encode()).hexdigest()},
    )

    values = {
        "JWT_SECRET": secrets.token_urlsafe(48),
        "ADMIN_API_KEY": "",
        "SUPER_ADMIN_EMAIL": "admin@example.com",
        "SUPER_ADMIN_PASSWORD": published,
    }

    assert any(
        "SUPER_ADMIN_PASSWORD" in error
        for error in security_settings_errors(Settings(**values))
    )
    assert all(len(h) == 64 for h in config.PUBLISHED_SECRET_HASHES)
    assert "PUBLISHED_SECRETS" not in Path(config.__file__).read_text(
        encoding="utf-8"
    )


def test_production_cors_origin_must_match_the_public_app_domain():
    values = {
        "ENVIRONMENT": "production",
        "APP_DOMAIN": "assistant.example.org",
        "ALLOWED_ORIGINS": "https://untrusted.example.org",
        "JWT_SECRET": secrets.token_urlsafe(48),
        "ADMIN_API_KEY": "",
        "SUPER_ADMIN_EMAIL": "",
        "SUPER_ADMIN_PASSWORD": "",
    }

    assert any(
        "ALLOWED_ORIGINS" in error
        for error in security_settings_errors(Settings(**values))
    )


def test_production_debug_mode_is_rejected():
    values = {
        "ENVIRONMENT": "production",
        "APP_DOMAIN": "assistant.example.org",
        "ALLOWED_ORIGINS": "https://assistant.example.org",
        "DEBUG": True,
        "JWT_SECRET": secrets.token_urlsafe(48),
        "ADMIN_API_KEY": "",
        "SUPER_ADMIN_EMAIL": "",
        "SUPER_ADMIN_PASSWORD": "",
    }

    assert any(
        "DEBUG must be False" in error
        for error in security_settings_errors(Settings(**values))
    )


def test_no_document_download_routes_exist():
    """Verify that no public route exists allowing direct document downloads."""
    resp = client.get("/documents/SAP_MM_Materials_Management_Manual.pdf")
    assert resp.status_code == 404

    resp2 = client.get("/api/documents/1/download")
    assert resp2.status_code == 404


def test_invalid_jwt_token_rejected():
    resp = client.get(
        "/api/chats",
        headers={"Authorization": "Bearer invalid_gibberish_token_xyz"},
    )
    assert resp.status_code == 401


@pytest.mark.parametrize("change, expected", [
    ({"PARSER_PROCESS_ISOLATION": False}, "PARSER_PROCESS_ISOLATION"),
    ({"PARSER_REQUIRE_OS_SANDBOX": False}, "PARSER_REQUIRE_OS_SANDBOX"),
    ({"RATE_LIMIT_ENABLED": False}, "RATE_LIMIT_ENABLED"),
    ({"REDIS_URL": ""}, "REDIS_URL"),
    ({"REDIS_URL": "http://redis.test:6379"}, "REDIS_URL"),
    ({"OUTBOUND_HTTP_PROXY_URL": ""}, "OUTBOUND_HTTP_PROXY_URL"),
    ({"OUTBOUND_HTTP_PROXY_URL": "file:///private/proxy"}, "OUTBOUND_HTTP_PROXY_URL"),
    ({"ADMIN_API_KEY": "Zq8" * 16}, "ADMIN_API_KEY"),
])
def test_production_startup_cannot_bypass_required_controls(change, expected):
    from backend.app.config import Settings, security_settings_errors

    values = dict(ENVIRONMENT="production", DEBUG=False, JWT_SECRET="j" * 48, ADMIN_API_KEY="",
                  SUPER_ADMIN_EMAIL="", SUPER_ADMIN_PASSWORD="", APP_DOMAIN="app.test",
                  ALLOWED_ORIGINS="https://app.test", DATABASE_URL="postgresql://app:test-only@postgres/app",
                  RATE_LIMIT_ENABLED=True, REDIS_URL="redis://:test-only@redis:6379/0",
                  PARSER_PROCESS_ISOLATION=True, PARSER_REQUIRE_OS_SANDBOX=True,
                  SSRF_REQUIRE_PROXY=True, OUTBOUND_HTTP_PROXY_URL="http://approved-proxy.test:8080")
    errors = security_settings_errors(Settings(_env_file=None, **{**values, **change}))
    assert any(expected in error for error in errors)


@pytest.mark.parametrize("environment", ["development", "staging"])
def test_a_strong_admin_key_is_still_accepted_outside_production(environment):
    from backend.app.config import Settings, security_settings_errors

    settings = Settings(_env_file=None, ENVIRONMENT=environment, DEBUG=False, JWT_SECRET="j" * 48,
                        ADMIN_API_KEY="Zq8" * 16, SUPER_ADMIN_EMAIL="", SUPER_ADMIN_PASSWORD="")
    assert not [error for error in security_settings_errors(settings) if "ADMIN_API_KEY" in error]
