"""Types shared by the discovery providers, and the identity of a discovered document.

A provider only answers "which documents exist?" with lightweight metadata; it never downloads one. To add a provider
(official API, licensed feed, RSS, ...): implement DiscoveryProvider and add it to engine.PROVIDERS."""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import List, Optional, Protocol, Tuple
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from backend.app.models.knowledge_update import KnowledgeSource
from backend.app.retrieval.source_registry import normalize_canonical_url
from backend.app.security.ssrf_protection import policy_for
from backend.app.security.url_policy import hostname_allowed

SAP_HELP_HOST = "help.sap.com"
MAX_URL_LENGTH = 1000
_DOCUMENT_SUFFIXES = ("", ".html", ".htm", ".pdf", ".docx", ".txt", ".md")
_SAP_ID = re.compile(r"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])")
_TRACKING = re.compile(r"^(?:utm_.*|q|locale|state|gclid|fbclid)$", re.IGNORECASE)
_TITLE_NOISE = re.compile(r"\s*\|\s*SAP (?:Help Portal|Online Help)\s*", re.IGNORECASE)


class DiscoveryError(RuntimeError):
    """A provider could not run; `code` is shown to administrators."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Deadline:
    """Bounds one scan so it finishes well inside the scheduler lease; unfinished work continues in the next scan."""

    def __init__(self, seconds: float):
        self._end = time.monotonic() + seconds

    @property
    def passed(self) -> bool:
        return time.monotonic() >= self._end


@dataclass
class DiscoveredDocument:
    url: str
    title: str
    found_by: Tuple[str, ...]
    document_id: Optional[str] = None
    version: Optional[str] = None  # as stated by the source
    updated: Optional[str] = None  # as stated by the source; compared for equality only, never parsed

    @property
    def key(self) -> str:
        return hashlib.sha256((self.document_id or normalize_canonical_url(self.url)).encode("utf-8")).hexdigest()

    @property
    def metadata_hash(self) -> Optional[str]:
        """Identity by metadata alone. None unless title, version and timestamp are all known: many different SAP
        pages share a title ("Convergent Invoicing"), and merging those would silently lose documents."""
        if not (self.title and self.version and self.updated):
            return None
        return hashlib.sha256("|".join((self.title.lower(), self.version, self.updated)).encode("utf-8")).hexdigest()


@dataclass
class ProviderResult:
    documents: List[DiscoveredDocument] = field(default_factory=list)
    error: Optional[str] = None  # set when only part of the provider's work succeeded


class DiscoveryProvider(Protocol):
    name: str

    def configured(self, source: KnowledgeSource) -> bool: ...

    def discover(self, source: KnowledgeSource, site, deadline: Deadline) -> ProviderResult: ...


def version_rank(version: str) -> Tuple[int, ...]:
    """Orders stated versions numerically (2608.1000 is newer than 2608.500)."""
    return tuple(int(part) if part.isdigit() else -1 for part in re.split(r"[.\-_ ]", version))


def clean_url(url: str) -> str:
    """The URL without fragment and query noise. SAP Help queries only select a version, language or search term, so
    they are dropped and the latest English version is read."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    query = "" if host == SAP_HELP_HOST else urlencode([(k, v) for k, v in parse_qsl(parts.query)
                                                       if not _TRACKING.match(k)])
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, query, ""))


def sap_document_id(url: str) -> Optional[str]:
    """SAP Help's own id: <deliverable>/<topic>, or <deliverable>/<file path> for published files
    (/doc/<deliverable>/<version>/<language>/<file path>). The product name and the version are not part of it: one
    topic linked under two product names is one document, and a new version is a change of the same document."""
    parts = urlsplit(url)
    if (parts.hostname or "").lower() != SAP_HELP_HOST:
        return None
    path = parts.path.lower().rstrip("/")
    published = re.match(r"^/doc/([0-9a-f]{32})/[^/]+/[^/]+/(.+)$", path)
    ids = list(published.groups()) if published else list(dict.fromkeys(_SAP_ID.findall(path)))[-2:]
    return "/".join(ids) or None


def stated_version(url: str) -> Optional[str]:
    parts = urlsplit(url)
    version = dict(parse_qsl(parts.query)).get("version", "")
    if not version:
        found = re.match(r"^/doc/[0-9a-f]{32}/([^/]+)/", parts.path, re.IGNORECASE)
        version = found.group(1) if found else ""
    return version[:64] if version and version.upper() != "LATEST" else None


def is_document_url(url: str) -> bool:
    """Whether a cleaned URL can be a document: https, approved SAP domain, a readable type and, on SAP Help, a
    document id (its other pages are product landing pages, search and login)."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if (parts.scheme != "https" or len(url) > MAX_URL_LENGTH or parts.port not in (None, 443)
                or not hostname_allowed(host, policy_for("sap").allowed_domains)):
            return False
    except ValueError:
        return False
    last = parts.path.rstrip("/").rsplit("/", 1)[-1]
    suffix = re.search(r"\.[A-Za-z]{2,5}$", last)
    if (suffix.group(0).lower() if suffix else "") not in _DOCUMENT_SUFFIXES:
        return False
    if host == SAP_HELP_HOST:
        return parts.path.startswith(("/docs/", "/doc/")) and sap_document_id(url) is not None
    return bool(last)


def make_document(url: str, title: str, provider: str, *, base: str = "",
                  updated: Optional[str] = None) -> Optional[DiscoveredDocument]:
    """None when the URL is not a document this application may read."""
    try:
        absolute = urljoin(base, url.strip())
        cleaned = clean_url(absolute)
    except ValueError:
        return None
    if not is_document_url(cleaned):
        return None
    name = " ".join(_TITLE_NOISE.sub(" ", title or "").split())
    if not name or name.lower().startswith(("http://", "https://")):
        name = urlsplit(cleaned).path.rstrip("/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return DiscoveredDocument(url=cleaned, title=name[:500], found_by=(provider,),
                              document_id=sap_document_id(cleaned), version=stated_version(absolute),
                              updated=str(updated)[:64] if updated else None)
