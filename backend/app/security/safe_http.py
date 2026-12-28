"""Bounded, redirect-safe HTTPS client with DNS/IP pinning."""

from __future__ import annotations

import logging
import json
from contextlib import contextmanager
from typing import Iterator, Mapping
from urllib.parse import urljoin, urlsplit

import httpx

from backend.app.security.ssrf_protection import OutboundPolicy, policy_for, proxy_required, proxy_url, validate_destination
from backend.app.security.url_policy import UrlPolicyError, pin_url

logger = logging.getLogger(__name__)

# A redirect to another approved origin is not permission to disclose credentials
# intended for the first origin. Retain only ordinary resource-negotiation headers.
_CROSS_ORIGIN_HEADERS = frozenset({
    "accept", "accept-language", "user-agent", "range", "if-none-match", "if-modified-since",
})


def _origin(url: str) -> tuple:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        return parsed.scheme.lower(), host, parsed.port or 443
    except (ValueError, UnicodeError) as exc:
        raise SafeHttpError("The redirect destination is invalid.") from exc


class SafeHttpError(RuntimeError):
    """Safe outbound HTTP failure without leaking credentials or response bodies.

    For an HTTP error status, status_code is set and rate_limit carries only the rate-limit/retry headers
    (never the body), so a caller can back off."""

    def __init__(self, message: str, status_code: int | None = None, rate_limit: Mapping[str, str] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.rate_limit = dict(rate_limit or {})


_RATE_LIMIT_HEADERS = ("retry-after", "x-ratelimit-remaining", "x-ratelimit-reset", "x-ratelimit-limit")

class SafeHttpResponse:
    def __init__(self, response: httpx.Response, client: httpx.Client, response_context, final_url: str):
        self._response = response
        self._client = client
        self._response_context = response_context
        self.url = final_url

    @property
    def status_code(self) -> int:
        return self._response.status_code

    @property
    def headers(self):
        return self._response.headers

    def iter_bytes(self, chunk_size: int = 65536) -> Iterator[bytes]:
        yield from self._response.iter_bytes(chunk_size=chunk_size)

    def close(self) -> None:
        self._response_context.__exit__(None, None, None)
        self._client.close()


class SafeHttpClient:
    def __init__(self, policy: str | OutboundPolicy, *, max_redirects: int = 5):
        self.policy = policy_for(policy) if isinstance(policy, str) else policy
        self.max_redirects = max_redirects

    @contextmanager
    def stream(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
        content: bytes | None = None,
        allowed_content_types: set[str] | None = None,
    ) -> Iterator[SafeHttpResponse]:
        current = url
        forward_headers = dict(headers or {})
        for redirect_count in range(self.max_redirects + 1):
            try:
                validated = validate_destination(current, self.policy)
            except UrlPolicyError as exc:
                raise SafeHttpError(str(exc)) from exc

            proxy = proxy_url()
            if proxy_required() and not proxy:
                raise SafeHttpError("Outbound HTTP proxy is required but not configured.")
            client_kwargs = {
                "timeout": self.policy.timeout_seconds,
                "follow_redirects": False,
                "trust_env": False,
            }
            if proxy:
                client_kwargs["proxy"] = proxy
                request_url = validated.url
                request_headers = dict(forward_headers)
            else:
                request_url = pin_url(validated, validated.pinned_address)
                request_headers = dict(forward_headers)
                request_headers["Host"] = validated.hostname
            request_headers.setdefault("User-Agent", "Clyptus-SafeHttp/1.0")
            client = httpx.Client(**client_kwargs)
            try:
                response_context = client.stream(
                    method,
                    request_url,
                    headers=request_headers,
                    content=content,
                    extensions={"sni_hostname": validated.hostname},
                )
                response = response_context.__enter__()
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    response_context.__exit__(None, None, None)
                    client.close()
                    if not location:
                        raise SafeHttpError("The redirect did not include a destination.")
                    next_url = urljoin(validated.url, location)
                    if urlsplit(next_url).scheme.lower() != "https":
                        raise SafeHttpError("HTTPS redirects cannot downgrade to HTTP.")
                    if _origin(next_url) != _origin(validated.url):
                        if method.upper() not in {"GET", "HEAD"} or content is not None:
                            # JSON bodies can contain API keys and private prompts;
                            # removing Authorization alone cannot protect them.
                            raise SafeHttpError("Refusing a cross-origin redirect of a request body or unsafe method.")
                        forward_headers = {
                            key: value for key, value in forward_headers.items()
                            if key.lower() in _CROSS_ORIGIN_HEADERS
                        }
                    current = next_url
                    continue
                if response.status_code >= 400:
                    status = response.status_code
                    limits = {name: response.headers[name] for name in _RATE_LIMIT_HEADERS if name in response.headers}
                    response_context.__exit__(None, None, None)
                    client.close()
                    raise SafeHttpError(f"Outbound HTTP returned status {status}.", status_code=status, rate_limit=limits)
                declared = response.headers.get("content-length")
                limit = max_bytes or self.policy.max_bytes
                if declared and declared.isdigit() and int(declared) > limit:
                    response_context.__exit__(None, None, None)
                    client.close()
                    raise SafeHttpError("The response exceeds the configured size limit.")
                if allowed_content_types:
                    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    if content_type and content_type not in allowed_content_types:
                        response_context.__exit__(None, None, None)
                        client.close()
                        raise SafeHttpError("The destination returned an unsupported content type.")
                wrapped = SafeHttpResponse(response, client, response_context, validated.url)
                try:
                    yield wrapped
                finally:
                    wrapped.close()
                return
            except SafeHttpError:
                raise
            except (httpx.HTTPError, OSError) as exc:
                client.close()
                logger.info("Safe HTTP request failed (%s)", type(exc).__name__)
                raise SafeHttpError("The approved destination could not be reached.") from exc
        raise SafeHttpError("The destination redirected too many times.")

    def get_bytes(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
        allowed_content_types: set[str] | None = None,
    ) -> tuple[str, httpx.Headers, bytes]:
        limit = max_bytes or self.policy.max_bytes
        with self.stream("GET", url, headers=headers, max_bytes=limit, allowed_content_types=allowed_content_types) as response:
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > limit:
                    raise SafeHttpError("The response exceeds the configured size limit.")
            return response.url, response.headers, bytes(body)

    def post_json(
        self,
        url: str,
        payload: object,
        *,
        headers: Mapping[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> tuple[int, httpx.Headers, bytes]:
        request_headers = {"Content-Type": "application/json", **dict(headers or {})}
        with self.stream(
            "POST",
            url,
            headers=request_headers,
            max_bytes=max_bytes,
            content=json.dumps(payload).encode("utf-8"),
        ) as response:
            limit = max_bytes or self.policy.max_bytes
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > limit:
                    raise SafeHttpError("The response exceeds the configured size limit.")
            return response.status_code, response.headers, bytes(body)


def safe_http(policy: str, *, max_redirects: int = 5) -> SafeHttpClient:
    return SafeHttpClient(policy, max_redirects=max_redirects)
