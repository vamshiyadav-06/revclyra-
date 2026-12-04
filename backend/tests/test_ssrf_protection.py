import httpx
import pytest

from backend.app.security import safe_http as safe_http_module
from backend.app.security.safe_http import SafeHttpError, safe_http
from backend.app.security.url_policy import UrlPolicyError, validate_url


PUBLIC = "93.184.216.34"


def resolve_to(monkeypatch, mapping):
    def fake_getaddrinfo(host, port, **kwargs):
        value = mapping[host]
        return [(2, 1, 6, "", (value, port))]

    monkeypatch.setattr("backend.app.security.url_policy.socket.getaddrinfo", fake_getaddrinfo)


def test_approved_domain_and_subdomain_boundary(monkeypatch):
    resolve_to(monkeypatch, {"help.sap.com": PUBLIC, "help.sap.com.attacker.test": PUBLIC})
    validated = validate_url("https://help.sap.com/docs/brim", allowed_domains=("sap.com",))
    assert validated.hostname == "help.sap.com"
    with pytest.raises(UrlPolicyError):
        validate_url("https://help.sap.com.attacker.test/", allowed_domains=("sap.com",))


@pytest.mark.parametrize("host", [
    "127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "fc00::1", "fe80::1",
])
def test_private_loopback_link_local_and_metadata_are_blocked(monkeypatch, host):
    resolve_to(monkeypatch, {"help.sap.com": host})
    with pytest.raises(UrlPolicyError):
        validate_url("https://help.sap.com/", allowed_domains=("help.sap.com",))


def test_private_address_is_rejected_before_domain_allowlist(monkeypatch):
    resolve_to(monkeypatch, {"internal.example.test": "10.0.0.1"})
    with pytest.raises(UrlPolicyError, match="private or internal"):
        validate_url("https://internal.example.test/", allowed_domains=("help.sap.com",))


def test_all_dns_answers_must_be_public(monkeypatch):
    monkeypatch.setattr(
        "backend.app.security.url_policy.socket.getaddrinfo",
        lambda *args, **kwargs: [
            (2, 1, 6, "", (PUBLIC, 443)),
            (2, 1, 6, "", ("10.0.0.2", 443)),
        ],
    )
    with pytest.raises(UrlPolicyError):
        validate_url("https://help.sap.com/", allowed_domains=("help.sap.com",))


def test_ip_literals_malformed_urls_and_non_https_are_blocked(monkeypatch):
    with pytest.raises(UrlPolicyError):
        validate_url("https://93.184.216.34/", allowed_domains=("93.184.216.34",))
    with pytest.raises(UrlPolicyError):
        validate_url("http://help.sap.com/", allowed_domains=("help.sap.com",))
    with pytest.raises(UrlPolicyError):
        validate_url("https://user:pass@help.sap.com/", allowed_domains=("help.sap.com",))


class FakeResponse:
    def __init__(self, status_code, headers=None, body=b""):
        self.status_code = status_code
        self.headers = httpx.Headers(headers or {})
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_bytes(self, chunk_size=65536):
        yield self._body


class FakeClient:
    responses = []
    calls = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def stream(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)

    def close(self):
        pass


def test_redirects_are_revalidated_and_http_downgrade_rejected(monkeypatch):
    resolve_to(monkeypatch, {"help.sap.com": PUBLIC, "community.sap.com": "10.0.0.4"})
    FakeClient.responses = [FakeResponse(302, {"location": "https://community.sap.com/next"})]
    FakeClient.calls = []
    monkeypatch.setattr(safe_http_module.httpx, "Client", FakeClient)
    with pytest.raises(SafeHttpError):
        safe_http("sap").get_bytes("https://help.sap.com/start")
    assert len(FakeClient.calls) == 1

    FakeClient.responses = [FakeResponse(302, {"location": "http://help.sap.com/insecure"})]
    with pytest.raises(SafeHttpError, match="downgrade"):
        safe_http("sap").get_bytes("https://help.sap.com/start")


def test_response_size_limit_is_enforced(monkeypatch):
    resolve_to(monkeypatch, {"help.sap.com": PUBLIC})
    FakeClient.responses = [FakeResponse(200, {"content-length": "11"}, b"hello world")]
    monkeypatch.setattr(safe_http_module.httpx, "Client", FakeClient)
    with pytest.raises(SafeHttpError, match="size limit"):
        safe_http("sap").get_bytes("https://help.sap.com/", max_bytes=10)


def test_proxy_requirement_fails_closed(monkeypatch):
    resolve_to(monkeypatch, {"help.sap.com": PUBLIC})
    monkeypatch.setattr("backend.app.security.ssrf_protection.settings.SSRF_REQUIRE_PROXY", True)
    monkeypatch.setattr("backend.app.security.ssrf_protection.settings.OUTBOUND_HTTP_PROXY_URL", "")
    with pytest.raises(SafeHttpError, match="proxy"):
        safe_http("sap").get_bytes("https://help.sap.com/")


def test_cross_origin_get_redirect_does_not_forward_credentials(monkeypatch):
    resolve_to(monkeypatch, {"help.sap.com": PUBLIC, "community.sap.com": PUBLIC})
    FakeClient.responses = [FakeResponse(302, {"location": "https://community.sap.com/next"}), FakeResponse(200, body=b"ok")]
    FakeClient.calls = []
    monkeypatch.setattr(safe_http_module.httpx, "Client", FakeClient)
    _, _, body = safe_http("sap").get_bytes("https://help.sap.com/start", headers={
        "aUtHoRiZaTiOn": "Bearer test-credential", "Cookie": "session=test", "X-Api-Key": "test-key",
        "Accept": "text/plain",
    })
    assert body == b"ok"
    sent = {key.lower(): value for key, value in FakeClient.calls[1][2]["headers"].items()}
    assert not {"authorization", "cookie", "x-api-key"} & sent.keys()
    assert sent["accept"] == "text/plain"


def test_same_origin_redirect_preserves_credentials(monkeypatch):
    resolve_to(monkeypatch, {"help.sap.com": PUBLIC})
    FakeClient.responses = [FakeResponse(307, {"location": "/next"}), FakeResponse(200, body=b"ok")]
    FakeClient.calls = []
    monkeypatch.setattr(safe_http_module.httpx, "Client", FakeClient)
    safe_http("sap").get_bytes("https://help.sap.com/start", headers={"Authorization": "Bearer test-credential"})
    assert FakeClient.calls[1][2]["headers"]["Authorization"] == "Bearer test-credential"


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_cross_origin_post_redirect_cannot_replay_secrets_or_prompts(monkeypatch, status):
    resolve_to(monkeypatch, {"help.sap.com": PUBLIC, "community.sap.com": PUBLIC})
    FakeClient.responses = [FakeResponse(status, {"location": "https://community.sap.com/next"}), FakeResponse(200)]
    FakeClient.calls = []
    monkeypatch.setattr(safe_http_module.httpx, "Client", FakeClient)
    with pytest.raises(SafeHttpError, match="cross-origin"):
        safe_http("sap").post_json("https://help.sap.com/start", {"api_key": "test-secret", "prompt": "private synthetic text"})
    assert len(FakeClient.calls) == 1
