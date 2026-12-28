"""Phase 3 observability: request ids on every response, HTTP metrics by route template, JSON logs
(observability/request_context.py, logging_config.py, main.py)."""

import contextvars
import json
import logging
import re
import sys
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import generate_latest

from backend.app import main
from backend.app.config import settings
from backend.app.logging_config import UVICORN_LOGGERS, VERBOSE_LOGGERS, AppLogFormatter, JsonLogFormatter, setup_logging
from backend.app.main import app
from backend.app.observability import metrics
from backend.app.observability.request_context import RequestContextMiddleware, RequestIdLogFilter, current_request_id
from backend.app.security.auth import get_current_user
from backend.app.security.log_safety import PrivacyLogFilter
from backend.app.services.rag_stages.trace_context import TraceLogFilter, current_trace_id

client = TestClient(app)
errors_client = TestClient(app, raise_server_exceptions=False)
HEX16 = re.compile(r"^[0-9a-f]{16}$")


def _value(name, **labels):
    return metrics.REGISTRY.get_sample_value(name, labels) or 0.0


def _is_pytest_handler(handler):
    return type(handler).__module__.startswith("_pytest")


@pytest.fixture
def restore_logging():
    """setup_logging() rewires global loggers; put the session's configuration back afterwards."""
    names = ["", *VERBOSE_LOGGERS, *UVICORN_LOGGERS]
    saved = {}
    for name in names:
        lg = logging.getLogger(name)
        saved[name] = ([h for h in lg.handlers if not _is_pytest_handler(h)], list(lg.filters), lg.level, lg.propagate)
    last_resort = list(logging.lastResort.filters)
    yield
    for name, (handlers, filters, level, propagate) in saved.items():
        lg = logging.getLogger(name)
        lg.handlers[:] = [h for h in lg.handlers if _is_pytest_handler(h)] + handlers
        lg.filters[:] = filters
        lg.setLevel(level)
        lg.propagate = propagate
    logging.lastResort.filters[:] = last_resort


def test_every_response_carries_a_request_id():
    assert HEX16.match(client.get("/health").headers["X-Request-ID"])


def test_an_inbound_request_id_is_kept():
    assert client.get("/health", headers={"X-Request-ID": "lb-req.1234_ab"}).headers["X-Request-ID"] == "lb-req.1234_ab"


@pytest.mark.parametrize("raw", ["short", "a" * 65, "has spaces 123", "ünïcödé-12345", ""])
def test_a_malformed_inbound_request_id_is_replaced(raw):
    got = client.get("/health", headers={"X-Request-ID": raw.encode("utf-8")}).headers["X-Request-ID"]
    assert got != raw and HEX16.match(got)


def test_inner_refusals_carry_the_request_id(monkeypatch):
    monkeypatch.setattr(settings, "MAX_REQUEST_BODY_BYTES", 1024)  # read per request by request_security_controls
    too_big = client.post("/api/auth/login", content=b"x" * 2048, headers={"content-type": "application/json"})
    assert too_big.status_code == 413 and HEX16.match(too_big.headers["X-Request-ID"])
    monkeypatch.setattr(main.rate_limiter, "allow", lambda *a, **k: False)
    limited = client.post("/api/auth/login", json={"email": "a@b.c", "password": "x"})
    assert limited.status_code == 429 and HEX16.match(limited.headers["X-Request-ID"])
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    refused = client.get("/api/chats")
    assert refused.status_code == 400 and HEX16.match(refused.headers["X-Request-ID"])


def test_an_unhandled_error_reports_one_request_id_in_body_header_log_and_metrics(caplog):
    def broken():
        raise RuntimeError("boom")
    app.dependency_overrides[get_current_user] = broken
    before = _value("revclyra_unhandled_errors_total", route="/api/chats", error="RuntimeError")
    with caplog.at_level(logging.ERROR, logger="server"):
        response = errors_client.get("/api/chats")
    assert response.status_code == 500
    rid = response.headers["X-Request-ID"]
    assert HEX16.match(rid) and response.json()["request_id"] == rid
    assert any(getattr(r, "request_id", None) == rid for r in caplog.records if "[API ERROR]" in r.getMessage())
    assert _value("revclyra_unhandled_errors_total", route="/api/chats", error="RuntimeError") == before + 1
    assert metrics.recent_errors()[0]["request_id"] == rid


def test_http_metrics_use_the_route_template_not_the_path():
    client.get("/api/chats/chat-abc-123/messages")  # 401 without a token is fine
    exposed = generate_latest(metrics.REGISTRY).decode()
    assert 'route="/api/chats/{chat_id}/messages"' in exposed and "chat-abc-123" not in exposed


def test_routes_declared_on_an_app_keep_their_own_template():
    # A route declared on the app itself has no effective route context (FastAPI keeps one only for the routes of
    # included routers), so the label comes from the route.
    side = FastAPI()
    side.add_middleware(RequestContextMiddleware)

    @side.get("/side-check/{item}")
    def side_check(item: str):
        return {"item": item}

    before = _value("revclyra_http_requests_total", method="GET", route="/side-check/{item}", status="200")
    TestClient(side).get("/side-check/abc")
    assert _value("revclyra_http_requests_total", method="GET", route="/side-check/{item}", status="200") == before + 1


def test_the_current_route_is_known_inside_a_request_and_its_threads():
    # A failure recorded where no request object is at hand (a streamed answer's producer thread) takes its route
    # label from here.
    from backend.app.observability.request_context import current_route

    side = FastAPI()
    side.add_middleware(RequestContextMiddleware)

    @side.get("/side-route/{item}")
    def side_route(item: str):
        seen = {}
        context = contextvars.copy_context()
        worker = threading.Thread(target=lambda: seen.update(route=context.run(current_route)))
        worker.start()
        worker.join()
        return {"here": current_route(), "thread": seen["route"]}

    assert TestClient(side).get("/side-route/abc").json() == {"here": "/side-route/{item}", "thread": "/side-route/{item}"}
    assert current_route() == "unmatched"


def _http_request_counts():
    exported = sum(sample.value for family in metrics.REGISTRY.collect() for sample in family.samples
                   if sample.name == "revclyra_http_requests_total")
    return exported, metrics.WINDOW.total("http_requests", 60), metrics.WINDOW.total("http_5xx", 60)


@pytest.mark.parametrize("path", ["/health", "/health/ready", "/metrics"])
def test_probe_and_scrape_requests_are_not_counted(path):
    # Readiness answers 503 while the models load: counted, every start would read as a burst of server errors, and
    # probes and scrapes every few seconds would dilute the share of real requests that failed.
    before = _http_request_counts()
    response = client.get(path)
    assert response.headers["x-request-id"]
    assert _http_request_counts() == before


def test_unknown_paths_are_labelled_unmatched():
    before = _value("revclyra_http_requests_total", method="GET", route="unmatched", status="404")
    client.get("/no/such/path-xyz")
    assert _value("revclyra_http_requests_total", method="GET", route="unmatched", status="404") == before + 1
    assert "path-xyz" not in generate_latest(metrics.REGISTRY).decode()


def _json_line(msg, *args, exc_info=None):
    record = logging.LogRecord("svc", logging.INFO, __file__, 1, msg, args, exc_info)
    for log_filter in (PrivacyLogFilter(), TraceLogFilter(), RequestIdLogFilter()):
        log_filter.filter(record)
    return json.loads(JsonLogFormatter().format(record))


def test_json_log_lines_carry_both_ids_and_redacted_text():
    rid, tid = current_request_id.set("req-12345678"), current_trace_id.set("trace-abc")
    try:
        line = _json_line("mail %s token Bearer abc.def.ghi", "alice@example.com")
    finally:
        current_request_id.reset(rid)
        current_trace_id.reset(tid)
    assert line["request_id"] == "req-12345678" and line["trace_id"] == "trace-abc"
    assert line["message"] == "mail [REDACTED_EMAIL] token Bearer [REDACTED_TOKEN]"
    assert line["level"] == "INFO" and line["logger"] == "svc" and line["ts"].endswith("Z")
    assert isinstance(line["pid"], int) and "exception" not in line


def test_a_json_line_outside_a_request_has_null_ids():
    line = _json_line("plain")
    assert line["request_id"] is None and line["trace_id"] is None


def test_json_exception_text_is_redacted():
    try:
        raise ValueError("failed for alice@example.com")
    except ValueError:
        line = _json_line("oops", exc_info=sys.exc_info())
    assert "alice@example.com" not in line["exception"] and "ValueError" in line["exception"]


def test_text_format_stays_as_it_was():
    record = logging.LogRecord("svc", logging.INFO, __file__, 1, "hello", (), None)
    record.trace_id, record.request_id = "t1", "req-12345678"
    assert AppLogFormatter().format(record).endswith("[INFO] trace=t1 hello")


def test_setup_logging_switches_formats(restore_logging):
    def console():
        return [h for h in logging.getLogger().handlers if not _is_pytest_handler(h)][0]

    setup_logging(log_format="json")
    assert isinstance(console().formatter, JsonLogFormatter)
    assert any(isinstance(f, RequestIdLogFilter) for f in console().filters)
    setup_logging(log_format="text")
    assert isinstance(console().formatter, AppLogFormatter)
    assert any(isinstance(f, RequestIdLogFilter) for f in console().filters)


def test_the_request_id_follows_a_copied_context_into_a_thread():
    token = current_request_id.set("req-thread-01")
    try:
        context = contextvars.copy_context()
    finally:
        current_request_id.reset(token)
    seen = []

    def produce():
        record = logging.LogRecord("svc", logging.INFO, __file__, 1, "x", (), None)
        RequestIdLogFilter().filter(record)
        seen.append(record.request_id)

    thread = threading.Thread(target=context.run, args=(produce,))
    thread.start()
    thread.join()
    assert seen == ["req-thread-01"]
