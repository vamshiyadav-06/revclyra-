"""Admin API for Knowledge Intelligence: monitoring status, source registry, update review and decisions,
knowledge versions and rollback, email status. Administrators only; every change is audited."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.models.ingestion import utcnow
from backend.app.models.knowledge_update import (EmailInbound, EmailOutbox, KnowledgeDiscoveredDocument,
                                                 KnowledgeSource, KnowledgeUpdate, KnowledgeUpdateEvent,
                                                 KnowledgeVersion)
from backend.app.models.user import User
from backend.app.security.auth import get_current_admin_user
from backend.app.services import audit_log
from backend.app.services.knowledge_intel import (approval, catalog, email_replies, failures, monitor, notify,
                                                  pipeline, removal, sources, staging, states)
from backend.app.services.knowledge_intel.discovery import engine as discovery
from backend.app.services.knowledge_intel.email_transport import get_provider

router = APIRouter(prefix="/admin/knowledge-intel", tags=["Admin / Knowledge Intelligence"])
MAX_UPLOAD = 25 * 1024 * 1024
MAX_STATE_FILTER = len(",".join(states.ALL_STATES))  # every state at once


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def _source_json(source: KnowledgeSource, pending: int = 0, last_published: Optional[datetime] = None,
                 discovered: Optional[Dict[str, int]] = None) -> Dict:
    return {
        "id": source.id, "key": source.key, "name": source.name, "product_category": source.product_category,
        "official_location": source.official_location, "access_mechanism": source.access_mechanism,
        "connector_available": source.access_mechanism in sources.IMPLEMENTED,
        "authorization_status": source.authorization_status,
        "permissions": {p: bool(getattr(source, f"may_{p}")) for p in
                        ("discover", "collect", "store", "embed", "redistribute", "train")},
        "usage_notes": source.usage_notes, "authorized_at": _iso(source.authorized_at),
        "allowed_groups": list(source.allowed_groups or []), "config": dict(source.config or {}),
        "enabled": source.enabled, "sync_interval_hours": source.sync_interval_hours, "status": source.status,
        "last_checked_at": _iso(source.last_checked_at), "last_success_at": _iso(source.last_success_at),
        "last_change_at": _iso(source.last_change_at), "next_check_at": _iso(source.next_check_at),
        "consecutive_failures": source.consecutive_failures, "last_error_code": source.last_error_code,
        "pending_updates": pending, "last_published_at": _iso(last_published),
        "freshness": _freshness(source, pending, last_published),
        "discovery": {"last_scan": source.last_scan, "text_extraction_enabled": settings.KI_DISCOVERY_EXTRACT_ENABLED,
                      "documents": {s: int((discovered or {}).get(s, 0)) for s in discovery.STATUSES}}
        if source.access_mechanism == sources.AUTO_DISCOVERY else None,
        "recommended": catalog.recommended(source.key),
        "notes_are_placeholder": catalog.placeholder_notes(source.usage_notes),
    }


def _freshness(source: KnowledgeSource, pending: int, last_published: Optional[datetime]) -> str:
    if source.access_mechanism == sources.NOT_CONFIGURED:
        return "not_configured"
    if not sources.authorized(source):
        return "not_authorized"
    if pending:
        return "pending_approval"
    if source.status == "unavailable":
        return "unavailable"
    if source.access_mechanism in sources.POLLED:
        if not source.enabled or source.last_success_at is None:
            return "unknown"
        if source.last_success_at < utcnow() - timedelta(hours=2 * max(1, source.sync_interval_hours)):
            return "stale"
    if last_published and (source.last_change_at is None or last_published >= source.last_change_at):
        return "published"
    if source.status == "changed":
        return "new_information"
    if source.status == "ok":
        return "checked_no_changes"
    return "unknown"


def _update_json(update: KnowledgeUpdate, source: Optional[KnowledgeSource], full: bool = False) -> Dict:
    data = {
        "id": update.id, "ref": update.ref, "source": {"id": source.id, "key": source.key, "name": source.name}
        if source else None, "title": update.title, "classification": update.classification,
        "state": update.state, "state_changed_at": _iso(update.state_changed_at), "fingerprint": update.fingerprint,
        "sap_product": update.sap_product, "sap_modules": list(update.sap_modules or []),
        "sap_release": update.sap_release, "published_at": _iso(update.published_at),
        "detected_at": _iso(update.detected_at), "relevance": round(update.relevance or 0.0, 3),
        "requires_expert": update.requires_expert, "expires_at": _iso(update.expires_at),
        "progress": update.progress, "error_code": update.error_code, "approved_via": update.approved_via,
        "approved_at": _iso(update.approved_at), "version_id": update.version_id,
        "awaiting_decision": update.state in states.AWAITING_DECISION,
        # Only where the source settings decide what the administrator can do next.
        "readiness": sources.readiness(source)
        if update.state in (*states.AWAITING_DECISION, states.FAILED) else None,
    }
    if full:
        data.update({"summary": update.summary, "canonical_url": update.canonical_url, "item_key": update.item_key,
                     "analysis": update.analysis or {}, "evaluation": update.evaluation or {},
                     "approved_fingerprint": update.approved_fingerprint, "document_id": update.document_id,
                     "previous_update_id": update.previous_update_id, "superseded_by_id": update.superseded_by_id})
    return data


def _per_source_stats(db: Session):
    pending = dict(db.query(KnowledgeUpdate.source_id, func.count(KnowledgeUpdate.id))
                   .filter(KnowledgeUpdate.state.in_(states.AWAITING_DECISION)).group_by(KnowledgeUpdate.source_id).all())
    published = dict(db.query(KnowledgeUpdate.source_id, func.max(KnowledgeUpdate.state_changed_at))
                     .filter(KnowledgeUpdate.state == states.PUBLISHED).group_by(KnowledgeUpdate.source_id).all())
    return pending, published


@router.get("/status")
def status(admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)):
    sources.seed_registry(db)
    row = pipeline.monitor_row(db)
    db.commit()
    counts = dict(db.query(KnowledgeUpdate.state, func.count(KnowledgeUpdate.id)).group_by(KnowledgeUpdate.state).all())
    pending, published = _per_source_stats(db)
    discovered = discovery.status_counts(db)
    registry = db.query(KnowledgeSource).order_by(KnowledgeSource.name).all()
    latest = db.query(KnowledgeVersion).order_by(KnowledgeVersion.number.desc()).first()
    next_due = db.query(func.min(KnowledgeSource.next_check_at)).filter(
        KnowledgeSource.enabled.is_(True), KnowledgeSource.access_mechanism.in_(sources.POLLED)).scalar()
    provider = get_provider()
    now = utcnow()
    lease_live = bool(row.lease_owner and row.lease_expires_at and row.lease_expires_at > now)
    from backend.app.services.capacity import answer_bulkhead
    queued_mail = db.query(func.count(EmailOutbox.id)).filter(EmailOutbox.status == "queued").scalar()
    dead_mail = db.query(func.count(EmailOutbox.id)).filter(EmailOutbox.status == "dead").scalar()
    recipients = notify.admin_recipients()
    approvers = {e for (e,) in db.query(User.email).filter(User.email.in_(recipients), User.is_admin.is_(True),
                                                           User.is_active.is_(True))} if recipients else set()
    sender = email_replies.sender_address(settings.KI_EMAIL_FROM)
    return {
        "enabled": settings.KI_ENABLED,
        "monitor": {
            "running_here": bool(monitor._monitor and monitor._monitor.running),
            "active": lease_live, "paused": row.paused, "last_tick_at": _iso(row.last_tick_at),
            "last_tick_error": row.last_tick_error, "tick_seconds": settings.KI_TICK_SECONDS,
            "next_source_check_at": _iso(next_due),
        },
        "email": {
            "provider": provider.name, "configured": provider.configured(), "status": row.email_status,
            "checked_at": _iso(row.email_checked_at), "last_poll_at": _iso(row.last_email_poll_at),
            "recipients": len(recipients), "mode": settings.KI_EMAIL_MODE,
            "reply_authentication_configured": bool(settings.KI_EMAIL_TRUSTED_AUTHSERV_ID),
            # Replies are refused in both cases: a reply from the sender mailbox to itself never passes the
            # receiving server (no Authentication-Results), and approvers must be active admin accounts.
            "sender_is_recipient": bool(sender) and sender in recipients,
            "recipients_without_admin": len([r for r in recipients if r not in approvers]),
            "queued": int(queued_mail or 0), "undeliverable": int(dead_mail or 0),
        },
        "counts": {s: int(counts.get(s, 0)) for s in states.ALL_STATES},
        "knowledge_version": {"number": latest.number, "kind": latest.kind, "created_at": _iso(latest.created_at)}
        if latest else None,
        "sources": [_source_json(s, int(pending.get(s.id, 0)), published.get(s.id), discovered.get(s.id))
                    for s in registry],
        "resources": {"answers": answer_bulkhead.stats(), "approval_expiry_hours": settings.KI_APPROVAL_EXPIRY_HOURS,
                      "max_sources_per_tick": settings.KI_MAX_SOURCES_PER_TICK},
    }


class SourceBody(BaseModel):
    key: Optional[str] = Field(None, max_length=64)
    name: Optional[str] = Field(None, min_length=2, max_length=200)
    product_category: Optional[str] = Field(None, min_length=2, max_length=64)
    official_location: Optional[str] = Field(None, max_length=1000)
    access_mechanism: Optional[str] = None
    authorization_status: Optional[str] = None
    may_discover: Optional[bool] = None
    may_collect: Optional[bool] = None
    may_store: Optional[bool] = None
    may_embed: Optional[bool] = None
    may_redistribute: Optional[bool] = None
    usage_notes: Optional[str] = Field(None, max_length=4000)
    allowed_groups: Optional[List[str]] = Field(None, max_length=20)
    urls: Optional[List[str]] = Field(None, max_length=sources.MAX_URLS)
    sender_addresses: Optional[List[str]] = Field(None, max_length=20)
    keywords: Optional[List[str]] = Field(None, max_length=sources.MAX_KEYWORDS)
    enabled: Optional[bool] = None
    sync_interval_hours: Optional[int] = None


_SOURCE_FIELDS = ("name", "product_category", "access_mechanism", "authorization_status", "may_discover",
                  "may_collect", "may_store", "may_embed", "may_redistribute", "usage_notes", "enabled",
                  "sync_interval_hours")


def _apply(source: KnowledgeSource, body: SourceBody, admin: User) -> Dict[str, Any]:
    before = {f: getattr(source, f) for f in _SOURCE_FIELDS}
    for name in _SOURCE_FIELDS:
        value = getattr(body, name)
        if value is not None:
            setattr(source, name, value.strip() if isinstance(value, str) else value)
    if body.official_location is not None:
        source.official_location = body.official_location.strip() or None
    if body.allowed_groups is not None:
        source.allowed_groups = [g.strip() for g in body.allowed_groups if g.strip()][:20] or ["all"]
    config = dict(source.config or {})
    if body.urls is not None:
        config["urls"] = [u.strip() for u in body.urls if u.strip()]
    if body.sender_addresses is not None:
        config["sender_addresses"] = [a.strip().lower() for a in body.sender_addresses if a.strip()]
    if body.keywords is not None:
        config["keywords"] = [k.strip() for k in body.keywords if k.strip()]
    source.config = config
    if source.authorization_status == sources.AUTHORIZED and before["authorization_status"] != sources.AUTHORIZED:
        source.authorized_by = admin.id
        source.authorized_at = utcnow()
    if source.authorization_status != sources.AUTHORIZED:
        source.enabled = False  # revoking authorization stops the connector at once
    if source.enabled and not before["enabled"]:
        source.next_check_at = utcnow()
    return {f: (before[f], getattr(source, f)) for f in _SOURCE_FIELDS if before[f] != getattr(source, f)}


@router.get("/sources")
def list_sources(admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)):
    sources.seed_registry(db)
    pending, published = _per_source_stats(db)
    discovered = discovery.status_counts(db)
    return [_source_json(s, int(pending.get(s.id, 0)), published.get(s.id), discovered.get(s.id))
            for s in db.query(KnowledgeSource).order_by(KnowledgeSource.name).all()]


@router.post("/sources", status_code=201)
def create_source(body: SourceBody, request: Request, admin: User = Depends(get_current_admin_user),
                  db: Session = Depends(get_db)):
    if not body.key or not body.name or not body.product_category:
        raise HTTPException(status_code=422, detail="KEY_NAME_AND_PRODUCT_REQUIRED")
    if db.query(KnowledgeSource.id).filter(KnowledgeSource.key == body.key.strip()).first():
        raise HTTPException(status_code=409, detail="SOURCE_KEY_EXISTS")
    source = KnowledgeSource(key=body.key.strip(), name=body.name, product_category=body.product_category,
                             access_mechanism=sources.NOT_CONFIGURED, authorization_status="unauthorized",
                             sync_interval_hours=settings.KI_DEFAULT_SYNC_HOURS, allowed_groups=["all"], config={},
                             fetch_state={}, enabled=False)
    changes = _apply(source, body, admin)
    try:
        sources.validate_source(source)
    except sources.SourceError as exc:
        raise HTTPException(status_code=422, detail=exc.code) from None
    db.add(source)
    db.commit()
    audit_log.record("knowledge_source_create", request=request, principal=admin, target=source.key,
                     details={k: str(v[1]) for k, v in changes.items()})
    return _source_json(source)


@router.patch("/sources/{source_id}")
def update_source(source_id: str, body: SourceBody, request: Request, admin: User = Depends(get_current_admin_user),
                  db: Session = Depends(get_db)):
    source = db.get(KnowledgeSource, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="SOURCE_NOT_FOUND")
    changes = _apply(source, body, admin)
    try:
        sources.validate_source(source)
    except sources.SourceError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=exc.code) from None
    db.commit()
    audit_log.record("knowledge_source_update", request=request, principal=admin, target=source.key,
                     details={k: f"{v[0]} -> {v[1]}" for k, v in changes.items()})
    monitor.wake_monitor()
    return _source_json(source)


@router.post("/sources/{source_id}/sync")
def sync_now(source_id: str, request: Request, admin: User = Depends(get_current_admin_user),
             db: Session = Depends(get_db)):
    source = db.get(KnowledgeSource, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="SOURCE_NOT_FOUND")
    if source.access_mechanism not in sources.POLLED or not source.enabled:
        raise HTTPException(status_code=400, detail="SOURCE_NOT_POLLABLE")
    summary = monitor.sync_source(db, source)
    audit_log.record("knowledge_source_sync", request=request, principal=admin, target=source.key, details=summary)
    monitor.wake_monitor()
    return summary


@router.get("/sources/{source_id}/discovered")
def list_discovered(source_id: str, limit: int = Query(200, ge=1, le=1000),
                    admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)):
    """Discovery history of one source, newest first."""
    if db.get(KnowledgeSource, source_id) is None:
        raise HTTPException(status_code=404, detail="SOURCE_NOT_FOUND")
    rows = (db.query(KnowledgeDiscoveredDocument, KnowledgeUpdate.ref)
            .outerjoin(KnowledgeUpdate, KnowledgeUpdate.id == KnowledgeDiscoveredDocument.update_id)
            .filter(KnowledgeDiscoveredDocument.source_id == source_id)
            .order_by(KnowledgeDiscoveredDocument.first_seen_at.desc(), KnowledgeDiscoveredDocument.title)
            .limit(limit).all())
    return [{"id": r.id, "url": r.url, "title": r.title, "sap_document_id": r.sap_document_id, "version": r.version,
             "source_updated": r.source_updated, "found_by": list(r.found_by or []), "status": r.status,
             "last_outcome": r.last_outcome, "update_ref": ref, "first_seen_at": _iso(r.first_seen_at),
             "last_seen_at": _iso(r.last_seen_at), "last_checked_at": _iso(r.last_checked_at)} for r, ref in rows]


@router.post("/sync")
def sync_all(request: Request, admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)):
    due = db.query(KnowledgeSource).filter(KnowledgeSource.enabled.is_(True),
                                           KnowledgeSource.access_mechanism.in_(sources.POLLED)).all()
    for source in due:
        source.next_check_at = utcnow()
    db.commit()
    audit_log.record("knowledge_sync_all", request=request, principal=admin, details={"sources": len(due)})
    monitor.wake_monitor()
    return {"scheduled": len(due), "monitor_active": bool(monitor._monitor and monitor._monitor.running)}


@router.post("/sources/{source_id}/upload")
async def upload_to_source(source_id: str, request: Request, file: UploadFile = File(...),
                           title: Optional[str] = Form(None, max_length=500),
                           release: Optional[str] = Form(None, max_length=100),
                           admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)):
    from fastapi.concurrency import run_in_threadpool
    from backend.app.services.document_processing_service import allowed_upload_extensions, validate_upload_signature
    source = db.get(KnowledgeSource, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="SOURCE_NOT_FOUND")
    if source.access_mechanism != sources.ADMIN_UPLOAD or not sources.may(source, "discover"):
        raise HTTPException(status_code=400, detail="SOURCE_DOES_NOT_ACCEPT_UPLOADS")
    name = (file.filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    suffix = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if suffix not in allowed_upload_extensions():
        raise HTTPException(status_code=415, detail="UNSUPPORTED_FILE_TYPE")
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > min(MAX_UPLOAD, settings.KI_MAX_CONTENT_BYTES):
        raise HTTPException(status_code=413, detail="FILE_TOO_LARGE")
    try:
        validate_upload_signature(name, data[:2048])
    except ValueError:
        raise HTTPException(status_code=415, detail="FILE_CONTENT_MISMATCH") from None
    item = sources.FetchedItem(item_key=f"upload:{name}", filename=name, title=(title or name.rsplit(".", 1)[0])[:500],
                               data=data, release=(release or "").strip() or None, meta={"content_type": file.content_type})
    try:
        update, outcome = await run_in_threadpool(pipeline.register_item, db, source, item, admin.id)
    except pipeline.PipelineError as exc:
        raise HTTPException(status_code=422, detail=exc.code) from None
    audit_log.record("knowledge_upload", request=request, principal=admin, target=update.ref if update else None,
                     details={"source": source.key, "outcome": outcome})
    return {"outcome": outcome, "update": _update_json(update, source) if update else None}


@router.post("/pause")
def pause(request: Request, admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)):
    row = pipeline.monitor_row(db, lock=True)
    row.paused = True
    db.commit()
    audit_log.record("knowledge_monitor_pause", request=request, principal=admin)
    return {"paused": True}


@router.post("/resume")
def resume(request: Request, admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)):
    row = pipeline.monitor_row(db, lock=True)
    row.paused = False
    db.commit()
    audit_log.record("knowledge_monitor_resume", request=request, principal=admin)
    monitor.wake_monitor()
    return {"paused": False}


@router.get("/updates")
def list_updates(state: Optional[str] = Query(None, max_length=MAX_STATE_FILTER),
                 limit: int = Query(100, ge=1, le=500), admin: User = Depends(get_current_admin_user),
                 db: Session = Depends(get_db)):
    query = db.query(KnowledgeUpdate)
    if state:
        wanted = [s for s in state.split(",") if s in states.ALL_STATES]
        query = query.filter(KnowledgeUpdate.state.in_(wanted))
    else:
        query = query.filter(KnowledgeUpdate.state != states.ARCHIVED)  # archived updates are listed only on request
    rows = query.order_by(KnowledgeUpdate.detected_at.desc()).limit(limit).all()
    by_id = {s.id: s for s in db.query(KnowledgeSource).filter(
        KnowledgeSource.id.in_({r.source_id for r in rows})).all()} if rows else {}
    return [_update_json(r, by_id.get(r.source_id)) for r in rows]


def _find_update(db: Session, key: str) -> Optional[KnowledgeUpdate]:
    return db.get(KnowledgeUpdate, key) or db.query(KnowledgeUpdate).filter(KnowledgeUpdate.ref == key).first()


@router.get("/updates/{update_key}")
def get_update(update_key: str, request: Request, background: bool = False,
               admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)):
    """`background` marks reads nobody asked for (progress refresh, notification popup): they are not audited."""
    update = _find_update(db, update_key)
    if update is None:
        raise HTTPException(status_code=404, detail="UPDATE_NOT_FOUND")
    events = (db.query(KnowledgeUpdateEvent).filter(KnowledgeUpdateEvent.update_id == update.id)
              .order_by(KnowledgeUpdateEvent.created_at).all())
    data = _update_json(update, db.get(KnowledgeSource, update.source_id), full=True)
    data["events"] = [{"from": e.from_state, "to": e.to_state, "actor_type": e.actor_type, "channel": e.channel,
                       "detail": e.detail, "at": _iso(e.created_at)} for e in events]
    data["failure"] = failures.describe(db, update)
    data["duplicate"] = failures.describe_duplicate(db, update)
    # Where the content is: private staging, production, retired, or removed after an unpublished outcome.
    data["staging"] = staging.describe(db, update)
    data["check_limits"] = failures.limits() if (update.evaluation or {}).get("checks") else None
    previous = db.get(KnowledgeUpdate, update.previous_update_id) if update.previous_update_id else None
    data["previous_update_ref"] = previous.ref if previous else None
    if not background:
        audit_log.record("knowledge_update_view", request=request, principal=admin, target=update.ref,
                         details={"update_id": update.id, "state": update.state})
    return data


class DecisionBody(BaseModel):
    decision: str = Field(..., max_length=20)
    fingerprint: str = Field(..., min_length=64, max_length=64)
    note: Optional[str] = Field(None, max_length=300)


@router.post("/updates/{update_key}/decision")
def decide(update_key: str, body: DecisionBody, admin: User = Depends(get_current_admin_user),
           db: Session = Depends(get_db)):
    update = _find_update(db, update_key)
    if update is None:
        raise HTTPException(status_code=404, detail="UPDATE_NOT_FOUND")
    try:
        result = approval.decide(db, update.id, body.decision, user=admin, channel="dashboard",
                                 fingerprint=body.fingerprint, note=body.note)
    except approval.DecisionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None
    monitor.wake_monitor()
    source = db.get(KnowledgeSource, result.update.source_id)
    return {"changed": result.changed, "update": _update_json(result.update, source)}


@router.delete("/updates/{update_key}")
def delete_update(update_key: str, admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)):
    """Permanently removes one archived update; every other state is refused."""
    update = _find_update(db, update_key)
    if update is None:
        raise HTTPException(status_code=404, detail="UPDATE_NOT_FOUND")
    try:
        return removal.delete_archived(db, update.id, user=admin)
    except approval.DecisionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None


@router.get("/versions")
def list_versions(limit: int = Query(50, ge=1, le=200), admin: User = Depends(get_current_admin_user),
                  db: Session = Depends(get_db)):
    rows = db.query(KnowledgeVersion).order_by(KnowledgeVersion.number.desc()).limit(limit).all()
    refs = dict(db.query(KnowledgeUpdate.id, KnowledgeUpdate.ref).filter(
        KnowledgeUpdate.id.in_({r.update_id for r in rows if r.update_id})).all()) if rows else {}
    return [{"id": v.id, "number": v.number, "kind": v.kind, "update_ref": refs.get(v.update_id),
             "sap_modules": list(v.sap_modules or []), "approved_via": v.approved_via,
             "chunks_added": v.chunks_added, "chunks_retired": v.chunks_retired, "created_at": _iso(v.created_at),
             "rolled_back_at": _iso(v.rolled_back_at),
             "can_roll_back": v.kind == "publish" and v.rolled_back_at is None,
             "checks": [{"name": c.get("name"), "passed": c.get("passed")} for c in
                        (v.evaluation or {}).get("checks", [])]} for v in rows]


class RollbackBody(BaseModel):
    confirm: bool


@router.post("/versions/{version_id}/rollback")
def rollback(version_id: str, body: RollbackBody, admin: User = Depends(get_current_admin_user),
             db: Session = Depends(get_db)):
    if not body.confirm:
        raise HTTPException(status_code=400, detail="CONFIRMATION_REQUIRED")
    try:
        entry = pipeline.rollback(db, version_id, admin)
    except pipeline.PipelineError as exc:
        raise HTTPException(status_code=409, detail=exc.code) from None
    return {"version": entry.number}


@router.post("/email/test")
def send_test_email(request: Request, admin: User = Depends(get_current_admin_user), db: Session = Depends(get_db)):
    provider = get_provider()
    if provider.name == "disabled":
        raise HTTPException(status_code=400, detail="EMAIL_DISABLED")
    address = (admin.email or "").lower()
    if address not in notify.admin_recipients():
        raise HTTPException(status_code=400, detail="ADMIN_NOT_A_CONFIGURED_RECIPIENT")
    row = notify.queue_email(db, dedupe_key=f"test:{address}:{utcnow().isoformat()}", kind="test", recipient=address,
                             subject="[RevClyra] Knowledge Intelligence test email",
                             body="This is a test email from RevClyra Knowledge Intelligence. No action is needed.\n")
    db.commit()
    audit_log.record("knowledge_email_test", request=request, principal=admin)
    monitor.wake_monitor()
    return {"queued": row is not None}


@router.get("/email/history")
def email_history(limit: int = Query(50, ge=1, le=200), admin: User = Depends(get_current_admin_user),
                  db: Session = Depends(get_db)):
    outbox = db.query(EmailOutbox).order_by(EmailOutbox.created_at.desc()).limit(limit).all()
    inbound = db.query(EmailInbound).order_by(EmailInbound.received_at.desc()).limit(limit).all()
    refs = dict(db.query(KnowledgeUpdate.id, KnowledgeUpdate.ref).filter(KnowledgeUpdate.id.in_(
        {r.update_id for r in [*outbox, *inbound] if r.update_id})).all()) if (outbox or inbound) else {}
    return {
        "outbox": [{"id": r.id, "kind": r.kind, "recipient": r.recipient, "subject": r.subject, "status": r.status,
                    "attempts": r.attempts, "last_error_code": r.last_error_code, "update_ref": refs.get(r.update_id),
                    "created_at": _iso(r.created_at), "sent_at": _iso(r.sent_at)} for r in outbox],
        "inbound": [{"id": r.id, "sender": r.sender, "command": r.command, "outcome": r.outcome, "reason": r.reason,
                     "update_ref": refs.get(r.update_id), "received_at": _iso(r.received_at)} for r in inbound],
    }
