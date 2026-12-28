"""Source registry, permissions and connectors.

Each permission is separate: discovering that something changed, collecting (downloading) it, storing it, embedding
it, and redistributing it to regular users through answers. Nothing happens unless the source is "authorized" and
the specific permission is granted; unauthorized or unconfigured sources stay disabled. Only connectors that really
exist can be enabled: there is no SAP API or feed connector, because no public one is assumed (SAP Notes and
SAP for Me need an S-user under SAP's terms). Supported: administrator uploads, explicitly listed documents on
allowlisted SAP domains fetched through the SSRF-safe client, automatic discovery from one official page and search
keywords (discovery/), and official notification emails."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.ingestion import utcnow
from backend.app.models.knowledge_update import KnowledgeSource
from backend.app.security.safe_http import SafeHttpError, safe_http
from backend.app.security.ssrf_protection import policy_for
from backend.app.security.url_policy import hostname_allowed

ADMIN_UPLOAD = "admin_upload"
HTTP_DOCUMENT = "http_document"
AUTO_DISCOVERY = "auto_discovery"
EMAIL_SUBSCRIPTION = "email_subscription"
OFFICIAL_API = "official_api"
LICENSED_FEED = "licensed_feed"
NOT_CONFIGURED = "not_configured"
MECHANISMS = (ADMIN_UPLOAD, HTTP_DOCUMENT, AUTO_DISCOVERY, EMAIL_SUBSCRIPTION, OFFICIAL_API, LICENSED_FEED,
              NOT_CONFIGURED)
# Mechanisms with a working connector. The others can be registered (to document an agreement) but not enabled.
IMPLEMENTED = (ADMIN_UPLOAD, HTTP_DOCUMENT, AUTO_DISCOVERY, EMAIL_SUBSCRIPTION)
# Mechanisms the scheduler polls; uploads and emails arrive on their own.
POLLED = (HTTP_DOCUMENT, AUTO_DISCOVERY)

AUTHORIZED = "authorized"
# Documents of a source without redistribution permission are visible to administrators only.
INTERNAL_GROUP = "ki-internal"
MAX_URLS = 50
MAX_KEYWORDS = 30
MAX_KEYWORD_LENGTH = 80
USER_AGENT = "RevClyra-KnowledgeMonitor/1.0"
_KEY = re.compile(r"^[a-z0-9][a-z0-9_\-]{1,62}$")

SEED_NOTE = ("Registered for coverage tracking only. Not authorized and no access configured. Enter the official "
             "location and the permissions your organisation holds before enabling.")
SEED_SOURCES = (
    ("sap-brim", "SAP BRIM (overall)", "SAP BRIM"),
    ("sap-s4hana", "SAP S/4HANA", "SAP S/4HANA"),
    ("sap-cc", "SAP Convergent Charging", "SAP Convergent Charging"),
    ("sap-ci", "SAP Convergent Invoicing", "SAP Convergent Invoicing"),
    ("sap-som", "SAP Subscription Order Management", "SAP Subscription Order Management"),
    ("sap-fica", "SAP Contract Accounts Receivable and Payable (FI-CA)", "SAP FI-CA"),
    ("sap-cm", "SAP Convergent Mediation", "SAP Convergent Mediation"),
    ("sap-rar", "SAP Revenue Accounting and Reporting", "SAP RAR"),
    ("sap-subscription-billing", "SAP Subscription Billing", "SAP Subscription Billing"),
    ("sap-sd-integration", "SAP SD integration", "SAP SD"),
    ("sap-crm-integration", "SAP CRM integration", "SAP CRM"),
    ("sap-notes", "SAP Notes and technical corrections", "SAP Notes"),
    ("sap-security-notes", "SAP security-related product announcements", "SAP Security Notes"),
    ("sap-release-notes", "SAP product releases, feature, API and configuration updates, deprecations",
     "SAP Release Information"),
)


class SourceError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def seed_registry(db: Session) -> int:
    """Adds missing catalogue entries (disabled, unauthorized). Never changes an existing row."""
    existing = {key for (key,) in db.query(KnowledgeSource.key).all()}
    added = 0
    for key, name, product in SEED_SOURCES:
        if key in existing:
            continue
        db.add(KnowledgeSource(key=key, name=name, product_category=product, access_mechanism=NOT_CONFIGURED,
                               authorization_status="unauthorized", usage_notes=SEED_NOTE, enabled=False,
                               sync_interval_hours=settings.KI_DEFAULT_SYNC_HOURS, allowed_groups=["all"], config={},
                               fetch_state={}))
        added += 1
    if added:
        db.commit()
    return added


def authorized(source: KnowledgeSource) -> bool:
    return source.authorization_status == AUTHORIZED


def may(source: KnowledgeSource, permission: str) -> bool:
    """permission: discover | collect | store | embed | redistribute (training is never used)."""
    return authorized(source) and bool(getattr(source, f"may_{permission}", False))


def processing_blockers(source: KnowledgeSource) -> List[str]:
    """Why approved content of this source may not be collected, stored and embedded right now (empty = allowed)."""
    problems = []
    if not authorized(source):
        problems.append("SOURCE_NOT_AUTHORIZED")
    for permission in ("collect", "store", "embed"):
        if not getattr(source, f"may_{permission}", False):
            problems.append(f"NO_{permission.upper()}_PERMISSION")
    return problems


def readiness(source: Optional[KnowledgeSource]) -> Dict[str, Any]:
    """Whether an update of this source can be approved. `missing` stops the approval; `warnings` do not: without
    redistribution permission the document is published for administrators only."""
    if source is None:
        return {"ready": False, "missing": ["SOURCE_NOT_FOUND"], "warnings": []}
    missing = processing_blockers(source)
    return {"ready": not missing, "missing": missing,
            "warnings": [] if source.may_redistribute else ["NO_REDISTRIBUTE_PERMISSION"]}


def document_groups(source: KnowledgeSource) -> List[str]:
    if not may(source, "redistribute"):
        return [INTERNAL_GROUP]
    groups = [str(g).strip() for g in (source.allowed_groups or ["all"]) if str(g).strip()]
    return groups or ["all"]


def configured_urls(source: KnowledgeSource) -> List[str]:
    return [str(u).strip() for u in (source.config or {}).get("urls", []) if str(u).strip()][:MAX_URLS]


def keywords(source: KnowledgeSource) -> List[str]:
    """Search keywords of an auto_discovery source, without blanks and repeats (case-insensitive, first wins)."""
    unique: Dict[str, str] = {}
    for raw in (source.config or {}).get("keywords", []):
        word = " ".join(str(raw).split())
        if word:
            unique.setdefault(word.lower(), word)
    return list(unique.values())


def sender_addresses(source: KnowledgeSource) -> List[str]:
    return [str(a).strip().lower() for a in (source.config or {}).get("sender_addresses", []) if str(a).strip()]


def validate_source(source: KnowledgeSource) -> None:
    """Raises SourceError when the registration is inconsistent. Called before every save."""
    if not _KEY.match(source.key or ""):
        raise SourceError("INVALID_SOURCE_KEY")
    if source.access_mechanism not in MECHANISMS:
        raise SourceError("UNKNOWN_ACCESS_MECHANISM")
    if source.authorization_status not in ("unauthorized", AUTHORIZED, "revoked"):
        raise SourceError("UNKNOWN_AUTHORIZATION_STATUS")
    if not 1 <= int(source.sync_interval_hours or 0) <= 168:
        raise SourceError("SYNC_INTERVAL_OUT_OF_RANGE")
    if source.may_train:
        raise SourceError("TRAINING_NOT_SUPPORTED")
    if source.official_location:
        parts = urlsplit(source.official_location)
        if parts.scheme != "https" or not parts.hostname:
            raise SourceError("OFFICIAL_LOCATION_MUST_BE_HTTPS")
    if source.access_mechanism == HTTP_DOCUMENT:
        allowed = policy_for("sap").allowed_domains
        for url in configured_urls(source):
            parts = urlsplit(url)
            if parts.scheme != "https" or not parts.hostname or not hostname_allowed(parts.hostname, allowed):
                raise SourceError("URL_NOT_ON_APPROVED_SAP_DOMAIN")
    if source.access_mechanism == AUTO_DISCOVERY:
        if source.official_location and not hostname_allowed(urlsplit(source.official_location).hostname or "",
                                                             policy_for("sap").allowed_domains):
            raise SourceError("URL_NOT_ON_APPROVED_SAP_DOMAIN")
        words = keywords(source)
        if len(words) > MAX_KEYWORDS or any(len(w) > MAX_KEYWORD_LENGTH for w in words):
            raise SourceError("INVALID_KEYWORDS")
    if source.access_mechanism == EMAIL_SUBSCRIPTION:
        for address in sender_addresses(source):
            if not re.match(r"^[^@\s]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$", address):
                raise SourceError("INVALID_SENDER_ADDRESS")
    if source.enabled:
        if source.access_mechanism not in IMPLEMENTED:
            raise SourceError("CONNECTOR_NOT_AVAILABLE")
        if not may(source, "discover"):
            raise SourceError("ENABLE_REQUIRES_AUTHORIZED_DISCOVERY")
        if source.access_mechanism == HTTP_DOCUMENT and not configured_urls(source):
            raise SourceError("NO_URLS_CONFIGURED")
        if source.access_mechanism == AUTO_DISCOVERY and not source.official_location and not keywords(source):
            raise SourceError("NO_PAGE_OR_KEYWORDS_CONFIGURED")
        if source.access_mechanism in (*POLLED, EMAIL_SUBSCRIPTION) and not may(source, "collect"):
            # Detecting a change of a listed document or email means reading it: that is collection.
            raise SourceError("POLLING_REQUIRES_COLLECT_PERMISSION")
        if source.access_mechanism == EMAIL_SUBSCRIPTION and not sender_addresses(source):
            raise SourceError("NO_SENDER_ADDRESSES_CONFIGURED")


@dataclass
class FetchedItem:
    item_key: str
    filename: str
    title: str
    data: bytes
    canonical_url: Optional[str] = None
    published_at: Optional[datetime] = None
    release: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class PollResult:
    items: List[FetchedItem]
    unchanged: int = 0
    failures: List[str] = field(default_factory=list)
    # Set by discovery: whether the whole source failed. None = derived from the configured URLs.
    unavailable: Optional[bool] = None


_HTML_TYPES = {"text/html", "application/xhtml+xml"}
_TYPE_SUFFIX = {"application/pdf": ".pdf", "text/plain": ".txt", "text/markdown": ".md",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx"}


def fetch_http_document(source: KnowledgeSource, url: str, *, conditional: bool = True,
                        client=None) -> Optional[FetchedItem]:
    """GETs one listed document. None = unchanged (HTTP 304). Raises SafeHttpError when unreachable."""
    state = dict((source.fetch_state or {}).get(url) or {})
    headers = {"User-Agent": USER_AGENT, "Accept": ", ".join(sorted(_HTML_TYPES | set(_TYPE_SUFFIX)))}
    if conditional and state.get("etag"):
        headers["If-None-Match"] = state["etag"]
    if conditional and state.get("last_modified"):
        headers["If-Modified-Since"] = state["last_modified"]
    client = client or safe_http("sap")
    limit = settings.KI_MAX_CONTENT_BYTES
    with client.stream("GET", url, headers=headers, max_bytes=limit,
                       allowed_content_types=_HTML_TYPES | set(_TYPE_SUFFIX)) as response:
        if response.status_code == 304:
            return None
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > limit:
                raise SafeHttpError("The response exceeds the configured size limit.")
        content_type = (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        etag = response.headers.get("etag")
        last_modified = response.headers.get("last-modified")
    path_name = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1] or urlsplit(url).hostname or "document"
    stem = re.sub(r"[^\w\-.]", "_", path_name.rsplit(".", 1)[0])[:120] or "document"
    suffix = ".html" if content_type in _HTML_TYPES else _TYPE_SUFFIX.get(content_type, ".txt")
    item = FetchedItem(item_key=url, filename=f"{stem}{suffix}", title=stem.replace("_", " "), data=bytes(body),
                       canonical_url=url,
                       # Last-Modified is the server's statement of when the content changed, not a release date;
                       # it is kept as metadata and never presented as the official publication date.
                       meta={"etag": etag, "last_modified": last_modified, "content_type": content_type})
    return item


def poll_source(source: KnowledgeSource, *, client=None) -> PollResult:
    if source.access_mechanism != HTTP_DOCUMENT:
        return PollResult(items=[])
    result = PollResult(items=[])
    for url in configured_urls(source):
        try:
            item = fetch_http_document(source, url, client=client)
        except SafeHttpError:
            result.failures.append(url)
            continue
        if item is None:
            result.unchanged += 1
        else:
            result.items.append(item)
    return result


def remember_fetch(source: KnowledgeSource, item: FetchedItem, fingerprint: str) -> None:
    state = dict(source.fetch_state or {})
    state[item.item_key] = {"etag": item.meta.get("etag"), "last_modified": item.meta.get("last_modified"),
                            "fingerprint": fingerprint, "checked_at": utcnow().isoformat()}
    source.fetch_state = state
