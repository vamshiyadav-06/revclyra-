"""
Request ids and HTTP metrics (Phase 3 observability).

RequestContextMiddleware gives every HTTP request an id: the caller's X-Request-ID when it is a plain token of 8
to 64 characters (a proxy or load balancer may set one), otherwise a new 16-character hex id. A malformed inbound
value is never echoed. While the request runs the id is in `current_request_id` (log records get it through
RequestIdLogFilter, also on threads started from a copied context), in the request state (the 500 handler in
main.py reads it there, after this middleware has reset the context variable), and in the X-Request-ID response
header, including on responses an inner middleware refuses (413, 429, the production HTTPS rule). current_route()
gives the matched route template the same way, for failures recorded where no request object is at hand (a
streamed answer's producer thread).

It also records each request's method, route template and status (metrics.record_http; the route template, never
the path, so ids in URLs never become labels) and counts unhandled exceptions before Starlette's error middleware
answers them. Health probes and metric scrapes (UNMEASURED_ROUTES) are not counted as requests.
"""

import logging
import re
import secrets
import time
from contextvars import ContextVar
from typing import Any, Dict, Optional

from backend.app.observability import metrics

REQUEST_ID_HEADER = "X-Request-ID"
_HEADER = b"x-request-id"
_ACCEPTED = re.compile(r"[A-Za-z0-9._-]{8,64}")

current_request_id: ContextVar[Optional[str]] = ContextVar("revclyra_request_id", default=None)
# The request's ASGI scope; routing completes it in place, so it holds the matched route once an endpoint runs.
_current_scope: ContextVar[Optional[Dict[str, Any]]] = ContextVar("revclyra_request_scope", default=None)


def new_request_id() -> str:
    """16 lowercase hex characters."""
    return secrets.token_hex(8)


def accepted_request_id(raw: Optional[str]) -> Optional[str]:
    """An inbound id worth keeping: 8 to 64 letters, digits, dots, underscores or hyphens. Anything else: None."""
    return raw if isinstance(raw, str) and _ACCEPTED.fullmatch(raw) else None


def route_label(scope: Dict[str, Any]) -> str:
    """The route template FastAPI matched, else "unmatched".

    FastAPI 0.162 nests included routers: the matched APIRoute in scope["route"] only knows its path inside its own
    router ("/chats/{chat_id}/messages"). The template with the prefixes it is included under
    ("/api/chats/{chat_id}/messages") is in the effective route context FastAPI keeps in scope["fastapi"], the same
    value its own telemetry reports as http.route. A route declared on the app itself has no such context and
    carries the whole template. test_observability_requests pins both cases, so a FastAPI upgrade that moves the
    context fails a test instead of silently dropping the prefix."""
    fastapi_scope = scope.get("fastapi")
    context = fastapi_scope.get("effective_route_context") if isinstance(fastapi_scope, dict) else None
    route = scope.get("route")
    for path in (
        getattr(getattr(context, "starlette_route", None), "path_format", None),
        getattr(context, "path_format", None),
        getattr(route, "path_format", None),
        getattr(route, "path", None),
    ):
        if isinstance(path, str) and path:
            return path
    return "unmatched"


def current_route() -> str:
    """The route template of the request being handled (route_label), else "unmatched"."""
    scope = _current_scope.get()
    return route_label(scope) if isinstance(scope, dict) else "unmatched"


class RequestIdLogFilter(logging.Filter):
    """Tags a record with the request id while one is set (`record.request_id`). Message and args are never
    touched; a record that already carries an id (the 500 handler passes it explicitly) keeps it."""

    def filter(self, record: logging.LogRecord) -> bool:
        request_id = current_request_id.get()
        if request_id and not getattr(record, "request_id", None):
            record.request_id = request_id
        return True


class RequestContextMiddleware:
    """Pure ASGI, so the id reaches the BaseHTTPMiddleware layers, the endpoints and streamed bodies alike."""

    def __init__(self, app) -> None:
        self.app = app

    # Probes and scrapes are not traffic. Readiness answers 503 while the models load, so counting it would read as
    # a burst of server errors after every start, and probes every few seconds would dilute the share of real
    # requests that failed. Their unhandled exceptions are still counted.
    UNMEASURED_ROUTES = frozenset({"/health", "/health/ready", "/metrics"})

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        raw = next((value.decode("latin-1") for name, value in scope.get("headers") or () if name == _HEADER), None)
        request_id = accepted_request_id(raw) or new_request_id()
        scope.setdefault("state", {})["request_id"] = request_id
        token = current_request_id.set(request_id)
        scope_token = _current_scope.set(scope)
        started = time.perf_counter()
        response: Dict[str, Any] = {"status": None, "seconds": None}

        async def send_with_id(message):
            if message.get("type") == "http.response.start" and response["status"] is None:
                response["status"] = message.get("status", 0)
                response["seconds"] = time.perf_counter() - started
                headers = list(message.get("headers") or [])
                if not any(bytes(name).lower() == _HEADER for name, _ in headers):
                    headers.append((_HEADER, request_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        failed = False
        try:
            await self.app(scope, receive, send_with_id)
        except Exception as exc:
            failed = True
            metrics.record_unhandled_error(route_label(scope), exc, request_id)
            raise
        finally:
            try:
                status = response["status"] if response["status"] is not None else (500 if failed else None)
                route = route_label(scope)
                if status is not None and route not in self.UNMEASURED_ROUTES:
                    seconds = response["seconds"] if response["seconds"] is not None else time.perf_counter() - started
                    metrics.record_http(scope.get("method", ""), route, status, seconds)
            finally:
                current_request_id.reset(token)
                _current_scope.reset(scope_token)
