"""BRIM knowledge folders: files documents into folders and reports preliminary topic evidence.

The read functions end with `db.rollback()`: pass them a read-only session (a GET request's session), never one
holding unflushed or flushed writes (checkpoint 2 review L1).

Writes happen only in `classify_document`, `mark_failed` and `set_category`; each serialises per document with a
PostgreSQL transaction advisory lock (spec §10.5). The read functions (`summary`, `folder`) never classify or
rescan: they compare the stored content identity (file hash + chunk signature) with one grouped aggregate of the
live chunks, report missing or stale rows as "awaiting classification", exclude them from evidence figures, and
hand their ids to `on_pending` (the background worker's enqueue) (spec §10.4, §10.6).

Nothing here is read by retrieval or answer generation.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from backend.app.knowledge.brim_classifier import (
    CATEGORY_IDS,
    CATEGORY_NAMES,
    CATEGORY_TO_MODULE,
    CLASSIFIER_VERSION,
    SECONDARY_SHARE,
    classify_chunks,
)
from backend.app.knowledge.brim_coverage_topics import CHECKLIST, TAXONOMY_VERSION, count_topic_hits, topic_status
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.services.kb_visibility import in_production, is_production
from backend.app.models.document_category import DocumentCategory, DocumentModuleMapping, DocumentTopicEvidence
from backend.app.services import audit_log
from backend.app.services.organisations import iso  # UTC with an explicit offset (audit API-09)

logger = logging.getLogger(__name__)

AUTHORITATIVE_TIERS = frozenset({"official_sap", "sap_partner_or_book", "official_sap_domain"})
_TIER_RANK = {"official_sap": 0, "official_sap_domain": 1, "sap_partner_or_book": 2}


def duplicate_rank(tier: Optional[str]) -> int:
    """Which copy of a duplicated file counts: authoritative tiers first."""
    return _TIER_RANK.get(tier or "", 3)
EVIDENCE_KIND = "keyword"
CHUNK_BATCH = 500

OnPending = Optional[Callable[[List[str]], Any]]

LOCKED = object()  # classify_document result: another job holds this document's lock; try again later


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)




def _signature(status: Optional[str], count: int, low: Optional[int], high: Optional[int]) -> str:
    """Content identity of a document's chunks: processing status, count and insertion-order range.

    Re-chunking always issues new insertion_order identities, so changed content with an unchanged chunk count
    still changes the signature (spec §10.4); the status makes 'classified while still processing' go stale.
    """
    return f"{status or ''}|{count}:{low if low is not None else ''}:{high if high is not None else ''}"


# ---------------------------------------------------------------- locking

def _lock(db: Session, document_id: str, *, wait: bool) -> bool:
    """Per-document transaction advisory lock (released at commit/rollback). Always granted off PostgreSQL."""
    if db.get_bind().dialect.name != "postgresql":
        return True
    fn = "pg_advisory_xact_lock" if wait else "pg_try_advisory_xact_lock"
    result = db.execute(text(f"SELECT {fn}(hashtext(:k))"), {"k": f"brim:{document_id}"}).scalar()
    return True if wait else bool(result)


def _get_or_create_row(db: Session, document_id: str) -> DocumentCategory:
    row = db.get(DocumentCategory, document_id)
    if row is None:
        row = DocumentCategory(document_id=document_id, category="unclassified", auto_category="unclassified",
                               source="auto", state="pending", attempts=0, confidence=0.0, updated_at=_utcnow())
        db.add(row)
        db.flush()
    return row


def _live_signature(db: Session, document_id: str, status: Optional[str]) -> str:
    count, low, high = db.query(
        func.count(DocumentChunk.id), func.min(DocumentChunk.insertion_order), func.max(DocumentChunk.insertion_order)
    ).filter(DocumentChunk.document_id == document_id).one()
    return _signature(status, count or 0, low, high)


# ---------------------------------------------------------------- writes

def classify_document(db: Session, document_id: str) -> Optional[DocumentCategory]:
    """Classifies one document and stores the result in one transaction.

    Returns None when the document no longer exists, and LOCKED when another job holds its lock (the caller
    retries later). A manual move keeps its folder; only the automatic answer and the evidence are refreshed.
    """
    if not _lock(db, document_id, wait=False):
        db.rollback()
        return LOCKED
    doc = db.get(Document, document_id)
    if doc is None or not is_production(doc):
        # Knowledge Intelligence staging is not filed; a published update is picked up by the next summary.
        db.rollback()
        return None

    signature = _live_signature(db, document_id, doc.status)
    texts: List[str] = []
    if doc.status == "completed":
        texts = [t for (t,) in db.query(DocumentChunk.chunk_text)
                 .filter(DocumentChunk.document_id == document_id)
                 .order_by(DocumentChunk.chunk_index)
                 .yield_per(CHUNK_BATCH)]
    result = classify_chunks(texts, doc.filename)
    hits = count_topic_hits(texts) if texts else {}
    authoritative = doc.source_tier in AUTHORITATIVE_TIERS

    row = _get_or_create_row(db, document_id)
    row.auto_category = result.category
    if row.source != "manual":
        row.category = result.category
    row.reason = result.reason
    row.confidence = result.confidence
    row.state = "classified"
    row.attempts = 0
    row.last_error = None
    row.classifier_version = CLASSIFIER_VERSION
    row.taxonomy_version = TAXONOMY_VERSION
    row.source_file_hash = doc.file_hash
    row.chunk_signature = signature
    row.classified_at = row.updated_at = _utcnow()

    db.query(DocumentModuleMapping).filter(DocumentModuleMapping.document_id == document_id).delete()
    primary = CATEGORY_TO_MODULE.get(result.category)
    chunks = len(texts)
    for module, share in result.module_shares.items():
        if module in ("integration", "general"):
            continue
        if module == primary or (share >= SECONDARY_SHARE and module in result.secondary_modules):
            db.add(DocumentModuleMapping(
                document_id=document_id, module=module, role="primary" if module == primary else "secondary",
                share=share, chunk_count=round(share * chunks), classifier_version=CLASSIFIER_VERSION))

    db.query(DocumentTopicEvidence).filter(DocumentTopicEvidence.document_id == document_id,
                                           DocumentTopicEvidence.evidence_kind == EVIDENCE_KIND).delete()
    for topic_id, matched in hits.items():
        db.add(DocumentTopicEvidence(
            document_id=document_id, topic_id=topic_id, taxonomy_version=TAXONOMY_VERSION,
            evidence_kind=EVIDENCE_KIND, matched_chunks=matched, authoritative_chunks=matched if authoritative else 0))
    db.commit()
    return row


def mark_failed(db: Session, document_id: str, error_type: str, attempts: int) -> None:
    """Records a classification job that gave up (error type only, never a message)."""
    _lock(db, document_id, wait=True)
    doc = db.get(Document, document_id)
    if doc is None:
        db.rollback()
        return
    row = _get_or_create_row(db, document_id)
    row.state = "failed"
    row.last_error = (error_type or "Exception")[:64]
    row.attempts = attempts
    # The identity it failed on: reads re-queue it only when the content or the classifier changes (review H1).
    row.source_file_hash = doc.file_hash
    row.chunk_signature = _live_signature(db, document_id, doc.status)
    row.classifier_version = CLASSIFIER_VERSION
    row.taxonomy_version = TAXONOMY_VERSION
    row.updated_at = _utcnow()
    db.commit()


def set_category(db: Session, document_id: str, category: Optional[str], principal: Any,
                 request: Any = None) -> DocumentCategory:
    """Moves a document to a folder (manual) or, with None, back to the automatic folder.

    A move that changes nothing is a no-op and is not audited. Raises ValueError for an invalid folder and KeyError
    for an unknown document.
    """
    if category is not None and category not in CATEGORY_IDS:
        raise ValueError(f"unknown category {category!r}")
    if db.get(Document, document_id) is None:
        raise KeyError(document_id)
    _lock(db, document_id, wait=True)
    row = _get_or_create_row(db, document_id)
    before = (row.category, row.source)

    if category is None:
        row.category, row.source, row.moved_by = row.auto_category, "auto", None
    elif category != row.category:
        row.category, row.source = category, "manual"
        row.moved_by = getattr(principal, "id", None)

    changed = (row.category, row.source) != before
    if changed:
        row.updated_at = _utcnow()
    db.commit()
    if changed:
        audit_log.record("document_category_changed", request=request, principal=principal, target=document_id,
                         details={"from": before[0], "to": row.category, "source": row.source})
    return row


# ---------------------------------------------------------------- reads

def _snapshot(db: Session) -> Dict[str, Any]:
    docs = db.query(Document.id, Document.title, Document.filename, Document.status, Document.page_count,
                    Document.file_size_bytes, Document.file_hash, Document.source_tier, Document.created_at
                    ).filter(in_production()).all()
    live = {doc_id: (count, low, high) for doc_id, count, low, high in db.query(
        DocumentChunk.document_id, func.count(DocumentChunk.id),
        func.min(DocumentChunk.insertion_order), func.max(DocumentChunk.insertion_order),
    ).join(Document, Document.id == DocumentChunk.document_id).filter(in_production())
        .group_by(DocumentChunk.document_id)}
    rows = {r.document_id: r for r in db.query(DocumentCategory)}

    entries, pending = [], []
    for d in docs:
        count, low, high = live.get(d.id, (0, None, None))
        signature = _signature(d.status, count, low, high)
        r = rows.get(d.id)
        same_identity = bool(
            r is not None
            and r.classifier_version == CLASSIFIER_VERSION and r.taxonomy_version == TAXONOMY_VERSION
            and r.source_file_hash == d.file_hash and r.chunk_signature == signature
        )
        current = same_identity and r.state == "classified"
        failed_unchanged = same_identity and r.state == "failed"
        if not current and not failed_unchanged:
            pending.append(d.id)

        chunked = d.status == "completed" and count > 0
        if not chunked:
            category, reason = "unclassified", "not_chunked"
        elif r is None:
            category, reason = "unclassified", "awaiting_classification"
        else:
            category, reason = r.category, r.reason
        entries.append({
            "id": d.id, "title": d.title, "filename": d.filename, "status": d.status,
            "pages": d.page_count or 0, "chunks": count, "size_bytes": d.file_size_bytes or 0,
            "source_tier": d.source_tier, "category": category, "reason": reason,
            "auto_category": r.auto_category if r else None,
            "confidence": (r.confidence if r and current and chunked else None),
            "source": r.source if r else "auto",
            "state": r.state if r else "pending",
            "last_error": r.last_error if r else None,
            "awaiting_classification": not current and not failed_unchanged,
            "duplicate_of": None,
            "classified_at": iso(r.classified_at) if r else None,
            "_current": current,
            "_countable": current and chunked and category != "unclassified",
            "_rank": (duplicate_rank(d.source_tier), d.created_at or datetime.min, d.id),
            "_hash": d.file_hash,
        })

    # Duplicates: identical file hash. The original is a copy whose evidence can count (current, chunked, filed;
    # final review I-2), then the most authoritative tier, then the earliest upload (checkpoint 3 review L2).
    originals: Dict[str, Any] = {}
    for e in sorted(entries, key=lambda e: (not e["_countable"], e["_rank"])):
        originals.setdefault(e["_hash"], e["id"])
    for e in entries:
        if originals.get(e["_hash"]) != e["id"]:
            e["duplicate_of"] = originals.get(e["_hash"])
    return {"entries": entries, "pending": pending}


def _evidence(db: Session, entries: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    """Topic evidence from current, chunked, non-duplicate documents outside Unclassified (each file hash once).

    Authority comes from the document's *current* source tier, so a tier change applies without reclassifying
    (checkpoint 2 review M2); the stored authoritative_chunks keeps the value at classification time for audit.
    """
    eligible = {e["id"]: e["source_tier"] in AUTHORITATIVE_TIERS for e in entries
                if e["_current"] and e["category"] != "unclassified" and e["duplicate_of"] is None}
    totals: Dict[str, Dict[str, int]] = {}
    if not eligible:
        return totals
    for doc_id, topic_id, matched in db.query(
        DocumentTopicEvidence.document_id, DocumentTopicEvidence.topic_id, DocumentTopicEvidence.matched_chunks,
    ).filter(DocumentTopicEvidence.taxonomy_version == TAXONOMY_VERSION,
             DocumentTopicEvidence.evidence_kind == EVIDENCE_KIND):
        if doc_id in eligible:
            t = totals.setdefault(topic_id, {"matched": 0, "authoritative": 0})
            t["matched"] += matched
            t["authoritative"] += matched if eligible[doc_id] else 0
    return totals


def _topics(category: str, evidence: Dict[str, Dict[str, int]]) -> List[Dict[str, Any]]:
    out = []
    for topic in CHECKLIST.get(category, ()):
        e = evidence.get(topic.id, {"matched": 0, "authoritative": 0})
        out.append({"id": topic.id, "label": topic.label, "matched_chunks": e["matched"],
                    "authoritative_chunks": e["authoritative"], "min_chunks": topic.min_chunks,
                    "status": topic_status(e["matched"], e["authoritative"], topic.min_chunks)})
    return out


def _coverage(topics: List[Dict[str, Any]], awaiting: int) -> Dict[str, Any]:
    counts = {s: sum(1 for t in topics if t["status"] == s)
              for s in ("matching", "requires_verification", "limited", "none")}
    total = len(topics)
    return {"basis": "keyword_evidence", "percent": round(100 * counts["matching"] / total) if total else 0,
            "total": total, "awaiting_classification": awaiting, **counts}


def _folder_stats(entries: List[Dict[str, Any]]) -> Dict[str, int]:
    return {"documents": len(entries), "pages": sum(e["pages"] for e in entries),
            "chunks": sum(e["chunks"] for e in entries), "size_bytes": sum(e["size_bytes"] for e in entries),
            "awaiting_classification": sum(1 for e in entries if e["awaiting_classification"]),
            "failed": sum(1 for e in entries if e["state"] == "failed")}


def _handoff(pending: List[str], on_pending: OnPending) -> None:
    if on_pending and pending:
        try:
            on_pending(list(pending))
        except Exception as exc:  # a full queue or a stopped worker must never break a read
            logger.warning("BRIM pending hand-off failed (%s)", type(exc).__name__)


def summary(db: Session, on_pending: OnPending = None) -> Dict[str, Any]:
    snap = _snapshot(db)
    entries = snap["entries"]
    evidence = _evidence(db, entries)
    categories = []
    for cid in CATEGORY_IDS:
        members = [e for e in entries if e["category"] == cid]
        stats = _folder_stats(members)
        coverage = None if cid == "unclassified" else _coverage(_topics(cid, evidence), stats["awaiting_classification"])
        categories.append({"id": cid, "name": CATEGORY_NAMES[cid], **stats, "coverage": coverage})
    percents = [c["coverage"]["percent"] for c in categories if c["coverage"] is not None]
    classified_times = [e["classified_at"] for e in entries if e["classified_at"]]
    _handoff(snap["pending"], on_pending)
    db.rollback()  # reads only: end the snapshot transaction
    return {
        "categories": categories,
        "totals": {**_folder_stats(entries),
                   "preliminary_coverage_percent": round(sum(percents) / len(percents)) if percents else 0},
        "classifier_version": CLASSIFIER_VERSION, "taxonomy_version": TAXONOMY_VERSION,
        "last_classified_at": max(classified_times) if classified_times else None,
    }


def folder(db: Session, category: str, on_pending: OnPending = None) -> Dict[str, Any]:
    if category not in CATEGORY_IDS:
        raise KeyError(category)
    snap = _snapshot(db)
    entries = snap["entries"]
    members = [e for e in entries if e["category"] == category]
    secondary: Dict[str, List[str]] = {}
    if members:
        ids = {e["id"] for e in members}
        for doc_id, module in db.query(DocumentModuleMapping.document_id, DocumentModuleMapping.module).filter(
                DocumentModuleMapping.role == "secondary").order_by(DocumentModuleMapping.share.desc()):
            if doc_id in ids:
                secondary.setdefault(doc_id, []).append(module)
    evidence = _evidence(db, entries) if category != "unclassified" else {}
    topics = _topics(category, evidence)
    stats = _folder_stats(members)
    documents = []
    for e in sorted(members, key=lambda e: (e["title"] or e["filename"]).lower()):
        item = {k: v for k, v in e.items() if not k.startswith("_")}
        item["secondary_modules"] = secondary.get(e["id"], [])
        documents.append(item)
    _handoff(snap["pending"], on_pending)
    db.rollback()
    return {
        "id": category, "name": CATEGORY_NAMES[category], **stats,
        "coverage": None if category == "unclassified" else _coverage(topics, stats["awaiting_classification"]),
        "topics": topics, "documents": documents,
        "classifier_version": CLASSIFIER_VERSION, "taxonomy_version": TAXONOMY_VERSION,
    }


def all_document_ids(db: Session) -> List[str]:
    ids = [i for (i,) in db.query(Document.id).filter(in_production())]
    db.rollback()
    return ids
