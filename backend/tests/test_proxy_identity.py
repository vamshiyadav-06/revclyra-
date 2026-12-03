"""Trusted forwarding resolves before the rate identity; raw bearer text is never trusted."""

import pytest
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from backend.app.main import _rate_limit_identity
from backend.app.security.ratelimit import client_ip


@pytest.mark.parametrize(
    "peer,trusted,forwarded,expected",
    [
        ("127.0.0.1", [], "198.51.100.8", "127.0.0.1"),
        ("127.0.0.1", ["127.0.0.1"], "198.51.100.8", "198.51.100.8"),
        ("192.0.2.5", ["127.0.0.1"], "198.51.100.8", "192.0.2.5"),
        ("127.0.0.1", ["127.0.0.1"], "203.0.113.4, 198.51.100.8", "198.51.100.8"),
    ],
)
def test_proxy_resolution_precedes_unverified_rate_identity(
    peer, trusted, forwarded, expected
):
    async def inspect_request(request):
        return JSONResponse(
            {"ip": client_ip(request), "identity": _rate_limit_identity(request)}
        )

    application = ProxyHeadersMiddleware(
        Starlette(routes=[Route("/", inspect_request)]), trusted_hosts=trusted
    )
    client = TestClient(application, client=(peer, 12345))
    for fake in ("random-a", "random-b"):
        response = client.get(
            "/",
            headers={"X-Forwarded-For": forwarded, "Authorization": "Bearer " + fake},
        )
        assert response.json() == {"ip": expected, "identity": "ip:" + expected}
