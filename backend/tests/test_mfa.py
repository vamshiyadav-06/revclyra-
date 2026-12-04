"""Authenticator lifecycle on the isolated test DB; no real credentials or provider calls."""
import base64
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from fastapi import Request, Response
from sqlalchemy import event
import pytest

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models.refresh_token import RefreshToken
from backend.app.models.user_mfa import UserMfa
from backend.app.security import mfa
from backend.tests.org_helpers import PASSWORD, headers_for


@pytest.fixture
def enabled_key(monkeypatch):
    monkeypatch.setattr(settings, "MFA_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(mfa, "_counter_now", lambda: 1)


def test_rfc6238_sha1_reference_vector():
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert mfa.totp(secret, 59 // 30) == "287082"
    assert mfa.totp(secret, 1111111109 // 30) == "081804"
    assert mfa.totp(secret, 20000000000 // 30) == "353130"


def test_encryption_key_configuration_rejects_invalid_and_reused_values():
    from backend.app.config import Settings, security_settings_errors
    key = Fernet.generate_key().decode()
    configured = Settings(_env_file=None, JWT_SECRET=key, MFA_ENCRYPTION_KEY=key)
    errors = security_settings_errors(configured)
    assert any('must not be reused' in value for value in errors)
    assert all(key not in value for value in errors)
    configured.MFA_ENCRYPTION_KEY = 'synthetic-invalid-key'
    errors = security_settings_errors(configured)
    assert any('valid Fernet key' in value for value in errors)
    assert all('synthetic-invalid-key' not in value for value in errors)


def _enroll(client, user, password=PASSWORD):
    headers = headers_for(user.id)
    begin = client.post("/api/auth/mfa/begin", headers=headers, json={"current_password": password})
    assert begin.status_code == 200, begin.text
    secret = begin.json()["secret"]
    result = client.post("/api/auth/mfa/confirm", headers=headers, json={
        "current_password": password, "code": mfa.totp(secret, 1)})
    assert result.status_code == 200, result.text
    return secret, result.json(), headers


def test_enrollment_stores_only_ciphertext_and_hashed_recovery_material(fx, enabled_key):
    user = fx.user()
    client = TestClient(app)
    secret, result, old_headers = _enroll(client, user)
    assert len(result["recovery_codes"]) == len(set(result["recovery_codes"])) == 10
    with SessionLocal() as db:
        row = db.get(UserMfa, user.id)
        assert row.enabled and row.secret_ciphertext != secret
        assert row.pending_ciphertext is None and row.last_counter == 1
        assert all(value not in row.recovery_hashes for value in result["recovery_codes"])
    assert client.get("/api/auth/me", headers=old_headers).status_code == 401
    headers = {"Authorization": "Bearer " + result["session"]["access_token"]}
    state = client.get("/api/auth/mfa", headers=headers)
    assert state.json() == {"enabled": True, "enrollment_available": True, "recovery_codes_remaining": 10}
    assert secret not in state.text and not any(code in state.text for code in result["recovery_codes"])


@pytest.mark.parametrize("kind,path", [("individual", "/api/auth/login"), ("admin", "/api/auth/admin-login"),
                                       ("organisation", "/api/org/auth/login")])
def test_all_login_flows_require_factor_and_reject_replay(fx, enabled_key, monkeypatch, kind, path):
    org = fx.organisation() if kind == "organisation" else None
    user = fx.user(org=org, role="member" if org else None, is_admin=kind == "admin")
    client = TestClient(app)
    secret, _, _ = _enroll(client, user)
    client.cookies.clear()
    body = {"email": user.email, "password": PASSWORD}
    missing = client.post(path, json=body)
    assert missing.status_code == 401 and missing.json()["detail"] == mfa.MFA_REQUIRED
    assert not missing.headers.get("set-cookie") and "access_token" not in missing.text
    bad = client.post(path, json={**body, "mfa_code": "not-a-factor"})
    assert bad.status_code == 401
    monkeypatch.setattr(mfa, "_counter_now", lambda: 2)
    code = mfa.totp(secret, 2)
    good = client.post(path, json={**body, "mfa_code": code})
    assert good.status_code == 200, good.text
    replay = client.post(path, json={**body, "mfa_code": code})
    assert replay.status_code == 401


def test_one_time_recovery_is_atomic_and_disabling_revokes_other_sessions(fx, enabled_key):
    user = fx.user()
    client = TestClient(app)
    _, result, _ = _enroll(client, user)
    code = result["recovery_codes"][0]

    def login():
        return TestClient(app).post("/api/auth/login", json={"email": user.email, "password": PASSWORD, "mfa_code": code})

    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: login(), range(2)))
    assert sorted(reply.status_code for reply in replies) == [200, 401]
    token = next(reply.json()["access_token"] for reply in replies if reply.status_code == 200)
    headers = {"Authorization": "Bearer " + token}
    bad = client.post("/api/auth/mfa/disable", headers=headers, json={"current_password": PASSWORD, "code": "invalid"})
    assert bad.status_code == 401
    disabled = client.post("/api/auth/mfa/disable", headers=headers, json={
        "current_password": PASSWORD, "code": result["recovery_codes"][1]})
    assert disabled.status_code == 200, disabled.text
    assert client.get("/api/auth/me", headers=headers).status_code == 401
    assert TestClient(app).post("/api/auth/login", json={"email": user.email, "password": PASSWORD}).status_code == 200
    with SessionLocal() as db:
        assert db.get(UserMfa, user.id) is None
        assert db.query(RefreshToken).filter(RefreshToken.user_id == user.id, RefreshToken.revoked_at.isnot(None)).count() >= 2


def test_enrollment_is_password_protected_and_missing_or_wrong_key_fails_closed(fx, enabled_key, monkeypatch):
    user = fx.user()
    client = TestClient(app)
    headers = headers_for(user.id)
    assert client.post("/api/auth/mfa/begin", headers=headers, json={"current_password": "wrong"}).status_code == 401
    _, result, _ = _enroll(client, user)
    monkeypatch.setattr(settings, "MFA_ENCRYPTION_KEY", Fernet.generate_key().decode())
    response = TestClient(app).post("/api/auth/login", json={"email": user.email, "password": PASSWORD, "mfa_code": "123456"})
    assert response.status_code == 503 and "access_token" not in response.text
    assert not any(code in response.text for code in result["recovery_codes"])


def test_missing_encryption_key_cannot_start_enrollment(fx, monkeypatch):
    monkeypatch.setattr(settings, "MFA_ENCRYPTION_KEY", "")
    user = fx.user()
    response = TestClient(app).post("/api/auth/mfa/begin", headers=headers_for(user.id), json={"current_password": PASSWORD})
    assert response.status_code == 503
    with SessionLocal() as db:
        assert db.get(UserMfa, user.id) is None


def test_enrollment_cannot_upgrade_a_racing_password_only_login_to_the_new_version(fx, enabled_key, monkeypatch):
    from backend.app.api import auth
    from backend.app.schemas.auth import UserLogin
    user = fx.user()
    client = TestClient(app)
    headers = headers_for(user.id)
    begin = client.post('/api/auth/mfa/begin', headers=headers, json={'current_password': PASSWORD})
    assert begin.status_code == 200
    secret = begin.json()['secret']
    checked = threading.Event()
    resume = threading.Event()
    commits = []
    original_issue = auth.issue_login_token

    def paused_issue(*args, **kwargs):
        checked.set()
        assert resume.wait(5)
        return original_issue(*args, **kwargs)

    monkeypatch.setattr(auth, 'issue_login_token', paused_issue)

    def sign_in():
        with SessionLocal() as db:
            # A sign-in commit must already include its refresh token. In
            # particular, first-touch wallet initialization cannot commit early.
            event.listen(db, 'before_commit', lambda session: commits.append(
                any(isinstance(row, RefreshToken) for row in session.new)))
            request = Request({'type': 'http', 'headers': [], 'client': ('127.0.0.1', 1234),
                               'server': ('testserver', 80), 'scheme': 'http', 'method': 'POST',
                               'path': '/api/auth/login', 'query_string': b''})
            return auth.login(UserLogin(email=user.email, password=PASSWORD), request, Response(), db)

    with ThreadPoolExecutor(max_workers=2) as pool:
        login_future = pool.submit(sign_in)
        assert checked.wait(5)
        confirmation = pool.submit(lambda: client.post('/api/auth/mfa/confirm', headers=headers,
            json={'current_password': PASSWORD, 'code': mfa.totp(secret, 1)}))
        try:
            time.sleep(.1)
            assert not confirmation.done()
        finally:
            resume.set()
        token = login_future.result(timeout=8)
        enabled = confirmation.result(timeout=8)
    assert enabled.status_code == 200
    assert commits == [True]
    assert client.get('/api/auth/me', headers={'Authorization': 'Bearer ' + token.access_token}).status_code == 401
    with SessionLocal() as db:
        old_sessions = db.query(RefreshToken).filter(RefreshToken.user_id == user.id, RefreshToken.token_version == 0).all()
        assert old_sessions and all(row.revoked_at is not None for row in old_sessions)
