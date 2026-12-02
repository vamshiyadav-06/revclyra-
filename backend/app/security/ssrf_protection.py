"""SSRF policy helpers and egress controls."""

from __future__ import annotations

from dataclasses import dataclass

from backend.app.config import settings
from backend.app.security.url_policy import UrlPolicyError, ValidatedUrl, validate_url


DEFAULT_SAP_DOMAINS = (
    "help.sap.com",
    "learning.sap.com",
    "community.sap.com",
    "developers.sap.com",
    "support.sap.com",
)
DEFAULT_GITHUB_DOMAINS = ("github.com", "api.github.com", "raw.githubusercontent.com")


@dataclass(frozen=True)
class OutboundPolicy:
    name: str
    allowed_domains: tuple[str, ...]
    max_bytes: int
    timeout_seconds: float


def _configured_domains() -> tuple[str, ...]:
    configured = getattr(settings, "SSRF_ALLOWED_DOMAINS", "")
    if configured:
        return tuple(x.strip().lower() for x in configured.split(",") if x.strip())
    return DEFAULT_SAP_DOMAINS + DEFAULT_GITHUB_DOMAINS


def policy_for(name: str) -> OutboundPolicy:
    configured = _configured_domains()
    if name == "sap":
        allowed = tuple(d for d in configured if d in DEFAULT_SAP_DOMAINS or d.endswith(".sap.com"))
        if not allowed:
            allowed = DEFAULT_SAP_DOMAINS
    elif name == "github":
        allowed = tuple(d for d in configured if d in DEFAULT_GITHUB_DOMAINS or d.endswith(".github.com"))
        if not allowed:
            allowed = DEFAULT_GITHUB_DOMAINS
    elif name == "llm":
        allowed = tuple(d for d in configured if d in {"api.groq.com", "openrouter.ai", "generativelanguage.googleapis.com"})
    elif name == "tavily":
        allowed = tuple(d for d in configured if d in {"api.tavily.com"})
    else:
        allowed = configured
    if not allowed:
        raise UrlPolicyError(f"No approved outbound domains are configured for policy {name!r}.")
    return OutboundPolicy(
        name=name,
        allowed_domains=allowed,
        max_bytes=int(getattr(settings, "SSRF_MAX_RESPONSE_BYTES", 10 * 1024 * 1024)),
        timeout_seconds=float(getattr(settings, "SSRF_TIMEOUT_SECONDS", 15.0)),
    )


def validate_destination(url: str, policy: str | OutboundPolicy) -> ValidatedUrl:
    selected = policy_for(policy) if isinstance(policy, str) else policy
    return validate_url(url, allowed_domains=selected.allowed_domains)


def proxy_url() -> str:
    return str(getattr(settings, "OUTBOUND_HTTP_PROXY_URL", "") or "").strip()


def proxy_required() -> bool:
    return bool(getattr(settings, "SSRF_REQUIRE_PROXY", False))
