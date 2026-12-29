"""AI provider traffic leaves through the outbound proxy (services/provider_clients.py).

The real SDKs talk to a local CONNECT proxy that tunnels every host name to one local TLS server, so nothing here
can reach a provider, and the server only sees what really went through the proxy."""

import datetime
import json
import os
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from backend.app.config import settings
from backend.app.security.ssrf_protection import OutboundProxyError, proxy_for
from backend.app.services import provider_clients
from backend.app.services.llm_service import GenerationResult, llm_service, model_cooldowns
from backend.app.services.search.base import SearchProviderUnavailableError
from backend.app.services.search.tavily_provider import TavilySearchProvider

HOSTS = ["api.groq.com", "openrouter.ai", "api.tavily.com"]
PROXY_VARIABLES = ("grpc_proxy", "no_grpc_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                   "http_proxy", "https_proxy", "all_proxy", "no_proxy")


def _certificate(folder):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test provider")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(hours=1)).not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host) for host in HOSTS]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = folder / "ca.pem", folder / "key.pem"
    cert_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return str(cert_file), str(key_file)


class Provider(BaseHTTPRequestHandler):
    """Speaks just enough of the Groq, OpenRouter and Tavily APIs."""

    release = threading.Event()  # the second streamed piece waits for this
    hang = False

    def log_message(self, *args):
        pass

    def _json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json({"object": "list", "data": [{"id": "model-a", "object": "model", "created": 0, "owned_by": "t"}]})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if Provider.hang:
            Provider.release.wait(20)
            return
        if self.path == "/search":
            return self._json({"results": [{"title": "T", "url": "https://help.sap.com/x", "content": "c", "score": 1}]})
        chunk = {"id": "1", "object": "chat.completion", "created": 0, "model": request["model"]}
        if not request.get("stream"):
            message = {"role": "assistant", "content": "Answer from " + self.headers["Host"]}
            return self._json({**chunk, "choices": [{"index": 0, "message": message, "finish_reason": "stop"}]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for index, piece in enumerate(("first", "second")):
            if index:
                Provider.release.wait(20)
            event = {**chunk, "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]}
            self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")


class Proxy:
    """A CONNECT proxy: records each requested host and tunnels it to the local provider, or refuses it."""

    def __init__(self, target_port):
        self.target_port, self.connects, self.refuse = target_port, [], set()
        self.closed = threading.Event()  # a client dropped its tunnel
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client):
        head = b""
        while b"\r\n\r\n" not in head:
            data = client.recv(4096)
            if not data:
                return client.close()
            head += data
        method, target = head.split(b" ")[:2]
        self.connects.append(f"{method.decode()} {target.decode()}")
        if target.decode().split(":")[0] in self.refuse:
            client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return client.close()
        upstream = socket.create_connection(("127.0.0.1", self.target_port))
        client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        threading.Thread(target=self._pump, args=(upstream, client), daemon=True).start()
        self._pump(client, upstream)
        self.closed.set()

    @staticmethod
    def _pump(source, sink):
        try:
            while data := source.recv(65536):
                sink.sendall(data)
        except OSError:
            pass
        for end in (source, sink):
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


@pytest.fixture(scope="module")
def tls_files(tmp_path_factory):
    return _certificate(tmp_path_factory.mktemp("tls"))


@pytest.fixture
def proxy(monkeypatch, tls_files):
    """Production settings: the proxy is required, and the host's own proxy variables must not matter."""
    cert_file, key_file = tls_files
    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    server.daemon_threads = True
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Provider.release, Provider.hang = threading.Event(), False
    running = Proxy(server.server_port)
    for name in PROXY_VARIABLES:
        monkeypatch.setenv(name, "")  # so monkeypatch also undoes what gemini_sdk sets
        monkeypatch.delenv(name)
    monkeypatch.setenv("NO_PROXY", ",".join(HOSTS))
    monkeypatch.setenv("SSL_CERT_FILE", cert_file)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", cert_file)
    monkeypatch.setattr(settings, "SSRF_REQUIRE_PROXY", True)
    monkeypatch.setattr(settings, "OUTBOUND_HTTP_PROXY_URL", running.url)
    yield running
    Provider.release.set()
    running.listener.close()
    server.shutdown()
    server.server_close()


def _groq(timeout=10.0):
    return provider_clients.groq_client("test-key", timeout)


def _openrouter(timeout=10.0):
    return provider_clients.openrouter_text_client("test-key", timeout)


CLIENTS = pytest.mark.parametrize("make, host", [(_groq, "api.groq.com"), (_openrouter, "openrouter.ai")])
MESSAGES = [{"role": "user", "content": "synthetic question"}]


# --- routing ---------------------------------------------------------------------------------------------

@CLIENTS
def test_requests_go_through_the_proxy_even_if_the_host_says_no_proxy(proxy, make, host):
    assert [m.id for m in make().models.list().data] == ["model-a"]
    assert proxy.connects == [f"CONNECT {host}:443"]


def test_vision_clients_go_through_the_proxy(proxy):
    client = provider_clients.compatible_client("test-key", "https://api.groq.com/openai/v1", 10.0)
    reply = client.chat.completions.create(model="m", messages=MESSAGES)
    assert reply.choices[0].message.content == "Answer from api.groq.com"
    assert proxy.connects == ["CONNECT api.groq.com:443"]


def test_tavily_goes_through_the_proxy(proxy, monkeypatch):
    monkeypatch.delenv("NO_PROXY")
    hits = TavilySearchProvider(api_key="test-key").search("synthetic query")
    assert [hit.url for hit in hits] == ["https://help.sap.com/x"]
    assert proxy.connects == ["CONNECT api.tavily.com:443"]


def test_gemini_grpc_sends_the_unresolved_name_to_the_proxy(proxy, monkeypatch):
    # An unresolvable endpoint proves that no local lookup is needed, and keeps the test offline if routing breaks.
    endpoint = "gemini-test.invalid"
    monkeypatch.setenv("no_proxy", endpoint)
    proxy.refuse.add(endpoint)
    genai = provider_clients.gemini_sdk("test-key")
    genai.configure(api_key="test-key", client_options={"api_endpoint": endpoint})
    with pytest.raises(Exception, match="403"):
        list(genai.list_models(request_options={"timeout": 10, "retry": None}))
    assert proxy.connects and set(proxy.connects) == {f"CONNECT {endpoint}:443"}


@CLIENTS
def test_the_proxied_client_keeps_the_sdk_defaults(proxy, make, host):
    client = make(7.0)
    assert client.timeout == 7.0 and client.max_retries == 0
    default = type(client)(api_key="test-key", timeout=7.0, max_retries=0)
    assert client._client.follow_redirects == default._client.follow_redirects

    def pool(sdk_client, transport):
        return transport._pool._max_connections, transport._pool._max_keepalive_connections

    proxied = next(iter(client._client._mounts.values()))
    assert pool(client, proxied) == pool(default, default._client._transport)


# --- behaviour through the tunnel ------------------------------------------------------------------------

@CLIENTS
def test_streaming_is_not_buffered_by_the_tunnel(proxy, make, host):
    stream = iter(make().chat.completions.create(model="m", messages=MESSAGES, stream=True))
    # The provider holds the second piece back until the first one has arrived here.
    assert next(stream).choices[0].delta.content == "first"
    Provider.release.set()
    assert [chunk.choices[0].delta.content for chunk in stream] == ["second"]


@CLIENTS
def test_closing_a_stream_drops_the_tunnel(proxy, make, host):
    client = make()
    stream = client.chat.completions.create(model="m", messages=MESSAGES, stream=True)
    assert next(iter(stream)).choices[0].delta.content == "first"
    stream.close()
    assert proxy.closed.wait(5)


@CLIENTS
def test_a_silent_provider_times_out_with_the_sdk_timeout_error(proxy, make, host):
    Provider.hang = True
    with pytest.raises(Exception) as caught:
        make(0.5).chat.completions.create(model="m", messages=MESSAGES)
    assert type(caught.value).__name__ == "APITimeoutError"


def test_a_host_the_proxy_refuses_falls_back_to_the_next_provider(proxy, monkeypatch):
    proxy.refuse.add("api.groq.com")
    monkeypatch.setattr(llm_service, "allowed_providers", {"groq", "openrouter"})
    for provider in ("groq", "openrouter"):
        monkeypatch.setattr(llm_service, f"{provider}_api_key", "test-key")
        monkeypatch.setattr(llm_service, f"{provider.upper()}_MODELS", ["model-a"])
    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(llm_service, "_prepare_external_prompts", lambda provider, model, prompt, system: (prompt, system))
    model_cooldowns.clear()
    try:
        result = GenerationResult()
        text = llm_service.generate_answer("What is SAP CI?", [], result=result)
    finally:
        model_cooldowns.clear()
    assert (result.provider, text) == ("openrouter", "Answer from openrouter.ai")
    assert "CONNECT api.groq.com:443" in proxy.connects


# --- required, missing and local --------------------------------------------------------------------------

def test_a_required_but_missing_proxy_refuses_every_client(monkeypatch):
    monkeypatch.setattr(settings, "SSRF_REQUIRE_PROXY", True)
    monkeypatch.setattr(settings, "OUTBOUND_HTTP_PROXY_URL", "")
    for make in (_groq, _openrouter, lambda: provider_clients.gemini_sdk("test-key"),
                 lambda: provider_clients.tavily_client("test-key")):
        with pytest.raises(OutboundProxyError, match="required but not configured"):
            make()
    search = TavilySearchProvider(api_key="test-key")
    assert not search.is_available
    with pytest.raises(SearchProviderUnavailableError):
        search.search("synthetic query")


def test_gemini_refuses_a_proxy_type_that_grpc_would_ignore(monkeypatch):
    monkeypatch.setattr(settings, "OUTBOUND_HTTP_PROXY_URL", "https://proxy.example.com:3128")
    with pytest.raises(OutboundProxyError, match="http://"):
        provider_clients.gemini_sdk("test-key")


def test_without_a_proxy_the_sdks_build_their_usual_clients(monkeypatch):
    for name in PROXY_VARIABLES:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(settings, "SSRF_REQUIRE_PROXY", False)
    monkeypatch.setattr(settings, "OUTBOUND_HTTP_PROXY_URL", "")
    assert _groq()._client._mounts == {} and _openrouter()._client._mounts == {}
    assert provider_clients.tavily_client("test-key").proxies is None
    provider_clients.gemini_sdk("test-key")
    assert "grpc_proxy" not in os.environ


@pytest.mark.parametrize("url, direct", [
    ("http://stub-llm:9100/v1", True), ("http://localhost:9100", True), ("http://127.0.0.1:9100", True),
    ("https://openrouter.ai/api/v1", False), ("https://stub-llm/v1", False),
    ("http://openrouter.ai/api/v1", False), ("http://10.0.0.5/v1", False), ("http://169.254.169.254/", False),
    ("http://2130706433/", False), ("http://[fd00::1]/", False), ("", False),
])
def test_only_a_plain_http_stub_on_the_private_network_skips_the_proxy(monkeypatch, url, direct):
    monkeypatch.setattr(settings, "OUTBOUND_HTTP_PROXY_URL", "http://egress-proxy:3128")
    assert proxy_for(url) == ("" if direct else "http://egress-proxy:3128")
