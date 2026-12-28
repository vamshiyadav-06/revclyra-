"""Direct reading of SAP sites during discovery: robots.txt first, then the SSRF-safe client."""
from __future__ import annotations

from typing import Dict, Optional, Tuple
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from backend.app.security.safe_http import SafeHttpError
from backend.app.services.knowledge_intel import sources
from backend.app.services.knowledge_intel.discovery.base import DiscoveryError

_HTML = {"text/html", "application/xhtml+xml"}
_MAX_PAGE_BYTES = 5 * 1024 * 1024
_MAX_ROBOTS_BYTES = 512 * 1024


class SiteAccess:
    """One scan's view of the sites it reads. robots.txt is fetched once per host and scan; when it cannot be read,
    the site counts as closed."""

    def __init__(self, client=None):
        self.client = client or sources.safe_http("sap")
        self._robots: Dict[str, Optional[RobotFileParser]] = {}

    def _rules(self, host: str) -> Optional[RobotFileParser]:
        if host not in self._robots:
            parser: Optional[RobotFileParser] = RobotFileParser()
            try:
                _, _, body = self.client.get_bytes(f"https://{host}/robots.txt", max_bytes=_MAX_ROBOTS_BYTES,
                                                   headers={"User-Agent": sources.USER_AGENT})
                parser.parse(body.decode("utf-8", errors="replace").splitlines())
            except SafeHttpError as exc:
                if exc.status_code in (404, 410):
                    parser.parse([])  # the site publishes no rules
                else:
                    parser = None
            self._robots[host] = parser
        return self._robots[host]

    def blocked_reason(self, url: str) -> Optional[str]:
        """None when the site's robots.txt allows this application to read the URL."""
        rules = self._rules((urlsplit(url).hostname or "").lower())
        if rules is None:
            return "ROBOTS_UNAVAILABLE"
        return None if rules.can_fetch(sources.USER_AGENT, url) else "ROBOTS_DISALLOWED"

    def page(self, url: str) -> Tuple[str, str]:
        """(final URL, HTML) of a page robots.txt allows."""
        reason = self.blocked_reason(url)
        if reason:
            raise DiscoveryError(reason)
        try:
            final_url, _, body = self.client.get_bytes(
                url, headers={"User-Agent": sources.USER_AGENT, "Accept": ", ".join(sorted(_HTML))},
                max_bytes=_MAX_PAGE_BYTES, allowed_content_types=_HTML)
        except SafeHttpError:
            raise DiscoveryError("OFFICIAL_PAGE_UNAVAILABLE") from None
        reason = self.blocked_reason(final_url)  # after a redirect the destination's rules apply too
        if reason:
            raise DiscoveryError(reason)
        return final_url, body.decode("utf-8", errors="replace")
