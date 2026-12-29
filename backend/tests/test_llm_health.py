"""LLM provider health monitoring (services/llm_health.py) and the admin monitoring API (api/llm_monitoring.py).

Active checks run against fake SDK clients (no network, no real key); passive health comes from recorded
call outcomes and circuit state."""

import importlib
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.config import settings
from backend.app.main import app
from backend.app.security.auth import get_current_admin_user, get_current_user
from backend.app.services import audit_log, llm_health, llm_metrics, llm_monitor, provider_clients, provider_keys
from backend.app.services.llm_circuit import circuit_breaker
from backend.app.services.llm_service import model_cooldowns

service = importlib.import_module("backend.app.services.llm_service").llm_service
GROQ_KEY, GROQ_KEY_2, OR_KEY, GM_KEY = "groq-test-key-0001", "groq-test-key-0002", "or-test-key-0001", "gm-test-key-0001"
SECRETS = (GROQ_KEY, GROQ_KEY_2, OR_KEY, GM_KEY)


class StatusError(Exception):
    def __init__(self, status, message="error"):
        super().__init__(f"Error code: {status} - {message}")
        self.status_code = status


def connection_error():
    import groq
    return groq.APIConnectionError(request=httpx.Request("GET", "https://api.groq.com/openai/v1/models"))


def timeout_error():
    import groq
    return groq.APITimeoutError(request=httpx.Request("GET", "https://api.groq.com/openai/v1/models"))


class FakeListClient:
    """groq_client / openrouter_text_client stand-in: models.list() answers per key (list of ids or exception)."""

    behaviour = {}

    def __init__(self, key):
        self.key = key
        self.models = SimpleNamespace(list=self._list)

    def _list(self):
        reply = FakeListClient.behaviour[self.key]
        if isinstance(reply, BaseException):
            raise reply
        return SimpleNamespace(data=[SimpleNamespace(id=m) for m in reply])

    def get(self, path, cast_to=None):
        reply = FakeListClient.behaviour[self.key]
        if isinstance(reply, BaseException):
            raise reply
        return {"data": {"label": "fake"}}


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    FakeListClient.behaviour = {}
    monkeypatch.setattr(provider_clients, "groq_client", lambda key, timeout: FakeListClient(key))
    monkeypatch.setattr(provider_clients, "openrouter_text_client", lambda key, timeout: FakeListClient(key))
    monkeypatch.setattr(service, "allowed_providers", {"groq", "gemini", "openrouter"})
    monkeypatch.setattr(service, "groq_api_key", GROQ_KEY)
    monkeypatch.setattr(service, "openrouter_api_key", OR_KEY)
    monkeypatch.setattr(service, "gemini_api_key", "")
    monkeypatch.setattr(service, "GROQ_MODELS", ["gq-a", "gq-b"])
    monkeypatch.setattr(service, "OPENROUTER_MODELS", ["or-a"])
    monkeypatch.setattr(settings, "LLM_GROQ_MODELS", "gq-a,gq-b")
    monkeypatch.setattr(settings, "LLM_OPENROUTER_MODELS", "or-a")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "LLM_MODEL", "")
    monkeypatch.setattr(settings, "LLM_HEALTH_CHECK_INTERVAL_SECONDS", 300)
    for provider in provider_keys.PROVIDERS:
        for number in (1, 2, 3):
            monkeypatch.setattr(settings, f"{provider.upper()}_API_KEY_FALLBACK_{number}", "")
    model_cooldowns.clear()
    yield
    model_cooldowns.clear()


def provider(name):
    return next(p for p in llm_health.provider_health()["providers"] if p["provider"] == name)


def no_secret(payload):
    text = json.dumps(payload)
    return not any(secret in text for secret in SECRETS)


# ----------------------------------------------------------------------------------- active checks

def test_healthy_provider():
    FakeListClient.behaviour = {GROQ_KEY: ["gq-a", "gq-b", "other"], OR_KEY: ["or-a"]}
    check = llm_health.check_provider("groq")
    assert check["keys"][0]["status"] == "ok" and check["authenticated_keys"] == 1
    assert check["models"] == {"gq-a": True, "gq-b": True} and check["reachable"] is True
    assert llm_health.run_checks()["ran"]
    groq = provider("groq")
    assert groq["status"] == "healthy" and groq["reasons"] == []
    assert [m["status"] for m in groq["models"]] == ["healthy", "healthy"]
    assert no_secret(llm_health.provider_health())


def test_invalid_api_key_marks_the_key_rejected_and_the_provider_down():
    FakeListClient.behaviour = {GROQ_KEY: StatusError(401, "invalid api key"), OR_KEY: ["or-a"]}
    llm_health.run_checks()
    groq = provider("groq")
    assert groq["active_check"]["keys"] == [{"key": 1, "status": "auth_rejected", "latency_ms": groq["active_check"]["keys"][0]["latency_ms"]}]
    assert groq["status"] == "down" and "auth_rejected" in groq["reasons"][0]
    assert provider("openrouter")["status"] == "healthy"


def test_one_rejected_key_of_two_is_degraded_not_down(monkeypatch):
    monkeypatch.setattr(settings, "GROQ_API_KEY_FALLBACK_1", GROQ_KEY_2)
    FakeListClient.behaviour = {GROQ_KEY: StatusError(401, "invalid api key"), GROQ_KEY_2: ["gq-a", "gq-b"], OR_KEY: ["or-a"]}
    llm_health.run_checks()
    groq = provider("groq")
    assert groq["status"] == "degraded" and "1 key(s) rejected" in groq["reasons"]
    assert [k["key"] for k in groq["active_check"]["keys"]] == [1, 2]  # keys by ordinal only
    assert no_secret(llm_health.provider_health())


def test_unreachable_provider_is_down():
    FakeListClient.behaviour = {GROQ_KEY: connection_error(), OR_KEY: ["or-a"]}
    llm_health.run_checks()
    groq = provider("groq")
    assert groq["active_check"]["keys"][0]["status"] == "unreachable" and groq["active_check"]["reachable"] is False
    assert groq["status"] == "down"


def test_timeout_is_reported():
    FakeListClient.behaviour = {GROQ_KEY: timeout_error(), OR_KEY: ["or-a"]}
    llm_health.run_checks()
    assert provider("groq")["active_check"]["keys"][0]["status"] == "timeout"
    assert provider("groq")["status"] == "down"


def test_rate_limited_check_is_degraded_not_down():
    FakeListClient.behaviour = {GROQ_KEY: StatusError(429, "rate limit exceeded"), OR_KEY: ["or-a"]}
    llm_health.run_checks()
    groq = provider("groq")
    assert groq["active_check"]["keys"][0]["status"] == "rate_limited"
    assert groq["status"] == "degraded"


def test_a_model_the_provider_no_longer_offers_is_unavailable_but_the_provider_is_only_degraded():
    FakeListClient.behaviour = {GROQ_KEY: ["gq-a"], OR_KEY: ["or-a"]}
    llm_health.run_checks()
    groq = provider("groq")
    assert {m["model"]: m["status"] for m in groq["models"]} == {"gq-a": "healthy", "gq-b": "unavailable"}
    assert groq["status"] == "degraded" and "models not offered: gq-b" in groq["reasons"]


def test_a_failing_health_check_never_raises():
    FakeListClient.behaviour = {GROQ_KEY: ValueError("unexpected payload"), OR_KEY: ["or-a"]}
    check = llm_health.check_provider("groq")
    assert check["authenticated_keys"] == 0 and check["keys"][0]["status"]
    assert llm_health.run_checks(force=True)["ran"]


def test_scheduled_checks_take_a_shared_lease_and_manual_checks_are_throttled():
    FakeListClient.behaviour = {GROQ_KEY: ["gq-a", "gq-b"], OR_KEY: ["or-a"]}
    assert llm_health.run_checks()["ran"]
    assert llm_health.run_checks() == {"ran": False, "reason": "another worker is checking"}
    assert llm_health.run_checks(force=True)["ran"]
    assert llm_health.run_checks(force=True)["ran"] is False


def test_gemini_check_uses_the_model_list(monkeypatch):
    import google.generativeai as genai
    monkeypatch.setattr(service, "gemini_api_key", GM_KEY)
    monkeypatch.setattr(service, "GEMINI_MODELS", ["gemini-x"])
    monkeypatch.setattr(settings, "LLM_GEMINI_MODELS", "gemini-x")
    monkeypatch.setattr(genai, "configure", lambda api_key: None)
    options = {}
    monkeypatch.setattr(genai, "list_models", lambda request_options: options.update(request_options) or [
        SimpleNamespace(name="models/gemini-x")])
    check = llm_health.check_provider("gemini")
    assert check["keys"][0]["status"] == "ok" and check["models"] == {"gemini-x": True}
    # Bounded: the SDK would otherwise repeat a refused connection for a minute.
    assert options == {"timeout": llm_health.CHECK_TIMEOUT_SECONDS, "retry": None}


def test_a_server_error_is_an_outage_not_a_connection_failure():
    FakeListClient.behaviour = {GROQ_KEY: StatusError(503, "service unavailable"), OR_KEY: ["or-a"]}
    llm_health.run_checks()
    groq = provider("groq")
    assert groq["active_check"]["keys"][0]["status"] == "provider_outage" and groq["active_check"]["reachable"] is True
    assert groq["status"] == "down"


@pytest.mark.parametrize("name, message, expected", [
    ("ServiceUnavailable", "failed to connect to all addresses; last error: HTTP proxy returned response code 403", "unreachable"),
    ("ServiceUnavailable", "The model is overloaded. Please try again later.", "provider_outage"),
    ("InternalServerError", "An internal error has occurred.", "provider_outage"),
    ("DeadlineExceeded", "Deadline Exceeded", "timeout"),
    ("InvalidArgument", "API key not valid. Please pass a valid API key.", "auth_rejected"),
    ("InvalidArgument", "API key expired. Please renew the API key.", "auth_rejected"),
    ("PermissionDenied", "Your project has been denied access.", "auth_rejected"),
    ("Unauthenticated", "Request had missing credentials.", "auth_rejected"),
    ("ResourceExhausted", "Quota exceeded.", "rate_limited"),
])
def test_gemini_errors_are_told_apart(name, message, expected):
    from google.api_core import exceptions
    assert llm_health._category(getattr(exceptions, name)(message)) == expected


# ----------------------------------------------------------------------------------- passive health

def test_without_traffic_or_checks_health_is_unknown_not_invented():
    groq = provider("groq")
    assert groq["status"] == "unknown" and groq["active_check"] is None
    assert groq["requests"] == 0 and groq["last_success_at"] is None
    assert provider("gemini")["status"] == "not_configured"


def test_real_traffic_success_makes_a_provider_healthy():
    llm_monitor.call_succeeded("groq", "gq-a", 420.0, 100, 20)
    groq = provider("groq")
    assert groq["status"] == "healthy" and groq["avg_latency_ms"] == 420.0 and groq["last_success_at"]


def test_an_open_circuit_is_down_and_half_open_is_degraded(monkeypatch):
    clock = SimpleNamespace(now=1_000_000.0)
    monkeypatch.setattr(circuit_breaker, "_clock", lambda: clock.now)
    for _ in range(5):
        llm_monitor.call_failed("groq", "gq-a", StatusError(503, "unavailable"))
    assert provider("groq")["status"] == "down" and provider("groq")["circuit"]["state"] == "open"
    clock.now += 61
    groq = provider("groq")
    assert groq["status"] == "degraded" and groq["circuit"]["state"] == "half_open"


def test_one_failing_model_does_not_make_the_provider_unhealthy():
    for _ in range(4):
        llm_monitor.call_failed("groq", "gq-a", StatusError(404, "model not found"))
        llm_monitor.call_succeeded("groq", "gq-b", 300.0, 10, 5)
    groq = provider("groq")
    assert groq["status"] == "healthy" and groq["circuit"]["consecutive_failures"] == 0
    models = {m["model"]: m for m in groq["models"]}
    assert models["gq-a"]["failures"] == 4 and models["gq-a"]["status"] == "degraded"
    assert models["gq-b"]["status"] == "healthy"


def test_a_model_cooling_down_on_every_key_is_shown_as_cooling_down():
    model_cooldowns.record_failure("groq", "gq-a", StatusError(429, "rate limit exceeded"))
    assert {m["model"]: m["status"] for m in provider("groq")["models"]}["gq-a"] == "cooling_down"


# ----------------------------------------------------------------------------------- admin API

@pytest.fixture
def api(monkeypatch):
    audited = []
    monkeypatch.setattr(audit_log, "record", lambda *a, **k: audited.append((a, k)))
    client = TestClient(app)
    yield client, audited
    app.dependency_overrides.clear()


def as_admin():
    app.dependency_overrides[get_current_admin_user] = lambda: SimpleNamespace(id="admin-1", is_admin=True)


def test_monitoring_endpoints_require_an_administrator(api):
    client, audited = api
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id="user-1", is_admin=False)
    for method, path in [("get", "/api/admin/llm/providers/health"), ("get", "/api/admin/llm/providers/metrics"),
                         ("get", "/api/admin/llm/circuit-breakers"), ("post", "/api/admin/llm/providers/groq/reset"),
                         ("post", "/api/admin/llm/circuit-breakers/groq/reset"),
                         ("post", "/api/admin/llm/providers/health/check")]:
        assert getattr(client, method)(path).status_code == 403, path
    app.dependency_overrides.clear()
    assert TestClient(app).get("/api/admin/llm/providers/health").status_code == 401


def test_health_metrics_and_breakers_for_an_administrator(api):
    client, _ = api
    as_admin()
    llm_monitor.call_succeeded("groq", "gq-a", 250.0, 1000, 200)
    health = client.get("/api/admin/llm/providers/health")
    assert health.status_code == 200
    body = health.json()
    assert [p["provider"] for p in body["providers"]] == ["groq", "gemini", "openrouter"]
    assert body["routing_strategy"] == "priority" and no_secret(body)
    metrics = client.get("/api/admin/llm/providers/metrics").json()
    assert metrics["providers"]["groq"]["requests"] == 1 and metrics["cost_is_estimate"] is True
    assert metrics["models"][0]["input_tokens"] == 1000 and no_secret(metrics)
    breakers = client.get("/api/admin/llm/circuit-breakers").json()["breakers"]
    assert [b["state"] for b in breakers] == ["closed", "closed", "closed"]


def test_resets_are_audited_and_validate_the_provider(api):
    client, audited = api
    as_admin()
    for _ in range(5):
        llm_monitor.call_failed("groq", "gq-a", StatusError(503))
    model_cooldowns.record_failure("groq", "gq-b", StatusError(429, "rate limit"))
    assert circuit_breaker.snapshot("groq")["state"] == "open"
    response = client.post("/api/admin/llm/circuit-breakers/groq/reset")
    assert response.status_code == 200 and response.json()["breaker"]["state"] == "closed"
    assert not model_cooldowns.available("groq", "gq-b")  # circuit reset keeps model cooldowns
    response = client.post("/api/admin/llm/providers/groq/reset")
    assert response.status_code == 200 and model_cooldowns.available("groq", "gq-b")
    assert [a[0][0] for a in audited] == ["llm_circuit_reset", "llm_provider_reset"]
    assert all(a[1]["target"] == "groq" for a in audited)
    assert client.post("/api/admin/llm/circuit-breakers/not-a-provider/reset").status_code == 422
    assert client.post("/api/admin/llm/providers/..%2Fadmin/reset").status_code in (404, 422)


def test_manual_health_check_endpoint(api):
    client, audited = api
    as_admin()
    FakeListClient.behaviour = {GROQ_KEY: ["gq-a", "gq-b"], OR_KEY: ["or-a"]}
    first = client.post("/api/admin/llm/providers/health/check").json()
    assert first["check"]["ran"] is True
    assert next(p for p in first["providers"] if p["provider"] == "groq")["status"] == "healthy"
    assert client.post("/api/admin/llm/providers/health/check").json()["check"]["ran"] is False
    assert audited[0][0][0] == "llm_health_check"


def test_metrics_reports_unknown_cost_without_pricing_and_estimates_with_it(monkeypatch):
    llm_monitor.call_succeeded("groq", "gq-a", 100.0, 1_000_000, 500_000)
    row = llm_metrics.model_metrics()[0]
    assert row["estimated_cost_usd"] == 0 and row["calls_with_unknown_cost"] == 1 and row["priced"] is False
    monkeypatch.setattr(settings, "LLM_MODEL_PRICING", json.dumps({"groq:gq-a": {"input": 0.15, "output": 0.6}}))
    llm_monitor.call_succeeded("groq", "gq-a", 100.0, 1_000_000, 500_000)
    row = llm_metrics.model_metrics()[0]
    assert row["estimated_cost_usd"] == pytest.approx(0.45) and row["priced"] is True
