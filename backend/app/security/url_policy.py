"""Central URL policy for all server-initiated outbound HTTP requests."""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import SplitResult, urlsplit, urlunsplit


class UrlPolicyError(ValueError):
    """Raised when an outbound URL is not permitted."""


@dataclass(frozen=True)
class ValidatedUrl:
    url: str
    scheme: str
    hostname: str
    port: int
    addresses: tuple[str, ...]

    @property
    def pinned_address(self) -> str:
        return self.addresses[0]


def _normalise_domains(domains: str | list[str] | tuple[str, ...]) -> tuple[str, ...]:
    values = domains.split(",") if isinstance(domains, str) else domains
    result = []
    for value in values:
        domain = str(value).strip().lower().rstrip(".")
        if domain:
            result.append(domain.removeprefix("*."))
    return tuple(dict.fromkeys(result))


def hostname_allowed(hostname: str, allowed_domains: str | list[str] | tuple[str, ...]) -> bool:
    """Match a domain and its subdomains, never a look-alike suffix."""
    host = hostname.rstrip(".").lower()
    return any(host == domain or host.endswith("." + domain) for domain in _normalise_domains(allowed_domains))


def _is_safe_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # is_global excludes private, loopback, link-local, multicast and reserved ranges.
    # Explicit metadata protection documents the cloud-specific invariant.
    metadata = ipaddress.ip_address("169.254.169.254")
    return ip != metadata and ip.is_global and not ip.is_multicast


def _resolve_public(hostname: str, port: int, proxied: bool = False) -> tuple[str, ...]:
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        if proxied:
            return ()  # a container on internal networks cannot look up public names; its proxy does
        raise UrlPolicyError("The destination hostname could not be resolved.") from exc
    addresses = tuple(dict.fromkeys(info[4][0] for info in infos))
    if not addresses or not all(_is_safe_ip(address) for address in addresses):
        raise UrlPolicyError("The destination resolves to a private or internal address.")
    return addresses


def _canonical_parts(url: str) -> tuple[SplitResult, str, int]:
    if not isinstance(url, str) or len(url.encode("utf-8")) > 8192:
        raise UrlPolicyError("The destination URL is invalid.")
    parsed = urlsplit(url.strip())
    if parsed.scheme.lower() != "https":
        raise UrlPolicyError("Only HTTPS destinations are allowed.")
    if not parsed.hostname or parsed.username or parsed.password:
        raise UrlPolicyError("The destination URL is invalid.")
    hostname = parsed.hostname.rstrip(".").lower()
    try:
        hostname = hostname.encode("idna").decode("ascii")
        port = parsed.port or 443
    except (UnicodeError, ValueError) as exc:
        raise UrlPolicyError("The destination URL is invalid.") from exc
    if port != 443:
        raise UrlPolicyError("Only HTTPS port 443 is allowed.")
    if parsed.fragment:
        parsed = parsed._replace(fragment="")
    return parsed, hostname, port


def validate_url(
    url: str,
    *,
    allowed_domains: str | list[str] | tuple[str, ...],
    resolve: bool = True,
    proxied: bool = False,
) -> ValidatedUrl:
    """proxied: the caller connects through the outbound proxy, which resolves the name and applies the same
    address rules. A failed local lookup is then accepted, but an address found locally must still be public."""
    parsed, hostname, port = _canonical_parts(url)
    # IP literals are never accepted, even if a future allowlist accidentally contains one.
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise UrlPolicyError("IP-literal destinations are not allowed.")
    addresses = _resolve_public(hostname, port, proxied) if resolve else ()
    if not hostname_allowed(hostname, allowed_domains):
        raise UrlPolicyError("The destination domain is not approved.")
    canonical = urlunsplit(("https", hostname, parsed.path or "/", parsed.query, ""))
    return ValidatedUrl(canonical, "https", hostname, port, addresses)


def pin_url(validated: ValidatedUrl, address: str) -> str:
    """Replace only the network address; TLS/SNI remains the approved hostname."""
    netloc = f"[{address}]" if ":" in address else address
    parsed = urlsplit(validated.url)
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, ""))
