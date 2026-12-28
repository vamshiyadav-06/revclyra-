"""Automatic discovery: run the providers, merge and deduplicate, compare with the discovery history, and hand new or
changed documents to the existing workflow (pipeline.register_item: relevance classification, pending update,
approval, ingestion). Nothing here classifies, approves or ingests."""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.ingestion import utcnow
from backend.app.models.knowledge_update import KnowledgeDiscoveredDocument, KnowledgeSource, KnowledgeUpdate
from backend.app.security.safe_http import SafeHttpError
from backend.app.services.knowledge_intel import sources
from backend.app.services.knowledge_intel.discovery import extracted_text
from backend.app.services.knowledge_intel.discovery.base import (Deadline, DiscoveredDocument, DiscoveryError,
                                                                 DiscoveryProvider, version_rank)
from backend.app.services.knowledge_intel.discovery.help_search import SapHelpSearchProvider
from backend.app.services.knowledge_intel.discovery.official_page import OfficialPageProvider
from backend.app.services.knowledge_intel.discovery.site import SiteAccess

logger = logging.getLogger("knowledge_intel")

# The order decides whose title and URL win when two providers find the same document.
PROVIDERS: Tuple[DiscoveryProvider, ...] = (OfficialPageProvider(), SapHelpSearchProvider())

PENDING = "pending"  # new or changed; its content has not been read yet
CHECKED = "checked"  # handed to the workflow; last_outcome says what it decided
NO_ACCESS = "no_access"  # known, but its text cannot be obtained under the current settings
FAILED = "failed"
STATUSES = (PENDING, CHECKED, NO_ACCESS, FAILED)
MAX_ATTEMPTS = 5


def merge(found: Sequence[DiscoveredDocument]) -> List[DiscoveredDocument]:
    """One entry per document, matched by SAP document id or canonical URL (key), then by metadata hash."""
    merged: List[DiscoveredDocument] = []
    index: Dict[str, DiscoveredDocument] = {}
    for item in found:
        known = index.get(item.key) or (index.get(item.metadata_hash) if item.metadata_hash else None)
        if known is None:
            known = DiscoveredDocument(**vars(item))
            merged.append(known)
        else:
            known.found_by = tuple(dict.fromkeys((*known.found_by, *item.found_by)))
            if item.version and (not known.version or version_rank(item.version) > version_rank(known.version)):
                known.version, known.url = item.version, item.url  # published files carry the version in the URL
            known.updated = known.updated or item.updated
        index[item.key] = known
        if item.metadata_hash:
            index.setdefault(item.metadata_hash, known)
    return merged


def record_findings(db: Session, source: KnowledgeSource, found: Sequence[DiscoveredDocument]) -> Dict[str, int]:
    """Compares this scan with the history: unseen documents, and known ones with a newer stated version or
    another timestamp, become PENDING. Documents missing from a scan are kept (search ranking varies). Commits."""
    now = utcnow()
    counts = {"new": 0, "updated": 0}
    history = {row.doc_key: row for row in db.query(KnowledgeDiscoveredDocument)
               .filter(KnowledgeDiscoveredDocument.source_id == source.id)}
    for item in found:
        row = history.get(item.key)
        if row is None:
            db.add(KnowledgeDiscoveredDocument(
                source_id=source.id, doc_key=item.key, url=item.url, title=item.title,
                sap_document_id=item.document_id, version=item.version, source_updated=item.updated,
                found_by=list(item.found_by), status=PENDING, attempts=0, first_seen_at=now, last_seen_at=now))
            counts["new"] += 1
            continue
        # A value that is missing this time, or an older version that search happened to rank, is not a change.
        newer = bool(item.version and row.version and version_rank(item.version) > version_rank(row.version))
        changed = newer or bool(item.updated and row.source_updated and item.updated != row.source_updated)
        if newer:
            row.url = item.url
        if newer or not row.version:
            row.version = item.version
        row.source_updated = item.updated or row.source_updated
        row.found_by = list(item.found_by)
        row.last_seen_at = now
        if changed and row.status != PENDING:
            row.status, row.attempts = PENDING, 0
            counts["updated"] += 1
    db.commit()
    return counts


def _due(db: Session, source: KnowledgeSource) -> List[KnowledgeDiscoveredDocument]:
    """What to read now: new and changed documents first, then retries, then re-checks (oldest first). A document
    with an ETag or Last-Modified is re-checked every scan, because an unchanged one costs only a 304 answer;
    others wait KI_DISCOVERY_RECHECK_DAYS."""
    stale = utcnow() - timedelta(days=max(1, settings.KI_DISCOVERY_RECHECK_DAYS))
    validators = source.fetch_state or {}
    picked = []
    for row in db.query(KnowledgeDiscoveredDocument).filter(KnowledgeDiscoveredDocument.source_id == source.id):
        state = validators.get(row.url) or {}
        old = row.last_checked_at is None or row.last_checked_at <= stale
        if row.status == PENDING:
            rank = 0
        elif row.status == FAILED and (row.attempts < MAX_ATTEMPTS or old):
            rank = 1
        elif row.status == NO_ACCESS and (extracted_text.enabled() or old):
            rank = 1
        elif row.status == CHECKED and (old or state.get("etag") or state.get("last_modified")):
            rank = 2
        else:
            continue
        picked.append(((rank, row.last_checked_at or row.first_seen_at, row.id), row))
    return [row for _, row in sorted(picked, key=lambda entry: entry[0])]


def _close(row: KnowledgeDiscoveredDocument, status: str, outcome: str) -> None:
    row.status = status
    row.last_outcome = outcome[:64]
    row.last_checked_at = utcnow()
    row.attempts = int(row.attempts or 0) + 1 if status == FAILED else 0


def _as_item(row: KnowledgeDiscoveredDocument, data: bytes, suffix: str, meta: Dict[str, Any]) -> sources.FetchedItem:
    if suffix == ".md" and re.fullmatch(r"[0-9a-f]{32}", row.title) and data.startswith(b"# "):
        row.title = data.decode("utf-8").split("\n", 1)[0][2:].strip()[:500] or row.title  # no title was found earlier
    stem = re.sub(r"[^\w\-]+", "_", row.title)[:100].strip("_") or "document"
    return sources.FetchedItem(item_key=row.url, filename=f"{stem}{suffix}", title=row.title, data=data,
                               canonical_url=row.url, meta={**meta, "discovered_id": row.id})


def _read_documents(db: Session, source: KnowledgeSource, site: SiteAccess, deadline: Deadline,
                    result: sources.PollResult) -> Optional[str]:
    """Reads due documents into result.items, at most KI_DISCOVERY_MAX_DOCUMENTS. Returns a text-provider error."""
    budget = max(1, settings.KI_DISCOVERY_MAX_DOCUMENTS)
    to_extract: List[KnowledgeDiscoveredDocument] = []
    for row in _due(db, source):
        if budget <= 0 or deadline.passed:
            break
        reason = site.blocked_reason(row.url)
        if reason and not extracted_text.enabled():
            _close(row, NO_ACCESS, reason)
            continue
        budget -= 1
        if reason:
            to_extract.append(row)
            continue
        try:
            fetched = sources.fetch_http_document(source, row.url, client=site.client)
        except SafeHttpError:
            _close(row, FAILED, "DOCUMENT_UNAVAILABLE")
            result.failures.append(row.url)
            continue
        if fetched is None:
            _close(row, CHECKED, "unchanged")
            result.unchanged += 1
        else:
            result.items.append(_as_item(row, fetched.data, "." + fetched.filename.rsplit(".", 1)[-1], fetched.meta))
    for start in range(0, len(to_extract), extracted_text.BATCH):
        if deadline.passed:
            break
        batch = to_extract[start:start + extracted_text.BATCH]
        try:
            texts = extracted_text.read([row.url for row in batch])
        except DiscoveryError as exc:
            return exc.code  # the documents keep their status and are read in a later scan
        for row in batch:
            if row.url in texts:
                result.items.append(_as_item(row, texts[row.url].encode("utf-8"), ".md",
                                             {"content_type": "text/markdown"}))
            else:
                _close(row, FAILED, "TEXT_NOT_AVAILABLE")
                result.failures.append(row.url)
    return None


def scan(db: Session, source: KnowledgeSource, client=None) -> sources.PollResult:
    """One discovery scan. Provider failures are independent: the source counts as unavailable only when every
    configured provider failed. Commits the history before reading any document."""
    deadline = Deadline(settings.KI_LEASE_SECONDS / 2)
    site = SiteAccess(client)
    found: List[DiscoveredDocument] = []
    report: Dict[str, Dict[str, Any]] = {}
    working = 0
    for provider in PROVIDERS:
        if not provider.configured(source):
            continue
        try:
            outcome = provider.discover(source, site, deadline)
            working += 1
            found.extend(outcome.documents)
            report[provider.name] = {"found": len({d.key for d in outcome.documents}), "error": outcome.error}
        except DiscoveryError as exc:
            report[provider.name] = {"found": 0, "error": exc.code}
        except Exception as exc:  # one broken provider must not stop the others
            logger.error("[KI] Discovery provider %s failed (%s)", provider.name, type(exc).__name__, exc_info=True)
            report[provider.name] = {"found": 0, "error": "PROVIDER_ERROR"}
    documents = merge(found)
    counts = record_findings(db, source, documents)
    result = sources.PollResult(items=[], unavailable=working == 0)
    result.failures = [name for name, entry in report.items() if entry["error"]]
    text_error = _read_documents(db, source, site, deadline, result)
    if text_error:
        result.failures.append("document_text")
    errors = [entry["error"] for entry in report.values() if entry["error"]] + ([text_error] if text_error else [])
    source.last_error_code = errors[0] if errors else None
    source.last_scan = {"at": utcnow().isoformat() + "Z", "found": len(documents), **counts, "providers": report,
                        "text_error": text_error}
    db.commit()
    return result


def record_outcome(db: Session, item: sources.FetchedItem, update: Optional[KnowledgeUpdate], outcome: str,
                   *, failed: bool = False) -> None:
    """Writes what the existing workflow decided about a document back to the history. Commits."""
    row = db.get(KnowledgeDiscoveredDocument, item.meta["discovered_id"])
    if row is None:
        return
    _close(row, FAILED if failed else CHECKED, outcome)
    if update is not None:
        row.update_id = update.id
    db.commit()


def status_counts(db: Session) -> Dict[str, Dict[str, int]]:
    """{source id: {status: number of documents}}"""
    counts: Dict[str, Dict[str, int]] = {}
    rows = db.query(KnowledgeDiscoveredDocument.source_id, KnowledgeDiscoveredDocument.status,
                    func.count(KnowledgeDiscoveredDocument.id)).group_by(
        KnowledgeDiscoveredDocument.source_id, KnowledgeDiscoveredDocument.status)
    for source_id, status, number in rows:
        counts.setdefault(source_id, {})[status] = int(number)
    return counts
