"""What is recorded about a failed update (the stage it stopped in, the reason code, the recorded message, the failed
checks) and about a duplicate (the records holding the same content). Read only. Every value comes from the update,
its history, its notification or its ingestion task; what was not recorded is reported as None."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.document import Document
from backend.app.models.ingestion import IngestionTask
from backend.app.models.knowledge_update import KnowledgeUpdate, KnowledgeUpdateEvent, Notification
from backend.app.services.knowledge_intel import analysis, states

_STAGES = {
    # Checked again when processing starts, before anything is read or stored.
    "SOURCE_NOT_AUTHORIZED": "validation", "NO_COLLECT_PERMISSION": "validation",
    "NO_STORE_PERMISSION": "validation", "NO_EMBED_PERMISSION": "validation",
    "APPROVAL_NOT_FOR_THIS_REVISION": "validation", "INTEGRITY_CHECK_FAILED": "validation",
    "VALIDATION_FAILED": "validation",
    "SOURCE_UNAVAILABLE": "download", "STAGED_CONTENT_MISSING": "download",
    "DOCUMENT_REGISTRATION_FAILED": "registration", "DUPLICATE_CONTENT": "registration",
}
# The ingestion worker parses, chunks and embeds in one run. Only these codes say which part failed.
_PARSING = ("PAGE_LIMIT_EXCEEDED", "FILE_MISSING", "EXTRACTION_FAILED", "NO_READABLE_TEXT")
# The pipeline records an exception only as its type, inside one of these two texts.
_EXCEPTION = re.compile(r"(?:could not run|Registration failed) \((\w+)\)")
_MAX_MATCHES = 5


def limits() -> Dict[str, Any]:
    """The validation limits of this server now. The values used in an earlier validation were not recorded."""
    return {"relevance_min": settings.KI_RELEVANCE_MIN, "probe_min_similarity": settings.KI_PROBE_MIN_SIMILARITY,
            "probe_top_k": max(1, settings.KI_PROBE_TOP_K), "max_displacement": settings.KI_MAX_DISPLACEMENT,
            "max_regression_drop": settings.KI_MAX_REGRESSION_DROP}


def _exception_type(code: Optional[str], message: Optional[str], update: KnowledgeUpdate) -> Optional[str]:
    texts = [message or ""]
    if code == "VALIDATION_FAILED":
        texts += [c["detail"] for c in (update.evaluation or {}).get("checks", []) if isinstance(c.get("detail"), str)]
    return next((found.group(1) for found in map(_EXCEPTION.search, texts) if found), None)


def describe(db: Session, update: KnowledgeUpdate) -> Optional[Dict[str, Any]]:
    """None unless the update is FAILED."""
    if update.state != states.FAILED:
        return None
    event = (db.query(KnowledgeUpdateEvent)
             .filter(KnowledgeUpdateEvent.update_id == update.id, KnowledgeUpdateEvent.to_state == states.FAILED)
             .order_by(KnowledgeUpdateEvent.created_at.desc()).first())
    recorded = (event.detail or {}) if event else {}
    code = update.error_code or recorded.get("error")
    stage = _STAGES.get(code or "")
    if (code or "").startswith("INGESTION_"):
        task = (db.query(IngestionTask).filter(IngestionTask.document_id == update.document_id)
                .order_by(IngestionTask.enqueued_at.desc()).first()) if update.document_id else None
        # The task goes with the removed staging document; its code was recorded in the FAILED event.
        code = (task.error_code if task else None) or recorded.get("ingestion_error_code") or code
        stage = "parsing" if code in _PARSING else "ingestion"
    # The message written when it failed. Its key holds the attempt, so a retried update has one for each failure.
    message = db.query(Notification.body).filter(
        Notification.dedupe_key == f"failed:{update.id}:{update.attempts}").scalar()
    return {"stage": stage, "code": code, "message": message,
            "exception_type": _exception_type(code, message, update),
            "failed_checks": list(recorded.get("failed") or []) if code == "VALIDATION_FAILED" else [],
            "at": event.created_at.isoformat() + "Z" if event else None,
            "can_retry": bool(update.approved_fingerprint) and update.approved_fingerprint == update.fingerprint}


def describe_duplicate(db: Session, update: KnowledgeUpdate) -> Optional[Dict[str, Any]]:
    """None unless the update was found to be a duplicate. Which record it matched was not stored, so the same exact
    comparison is repeated; the lists are empty when that record no longer exists. There is no similarity score."""
    if update.classification != analysis.DUPLICATE and update.error_code != "DUPLICATE_CONTENT":
        return None
    updates = (db.query(KnowledgeUpdate)
               .filter(KnowledgeUpdate.fingerprint == update.fingerprint, KnowledgeUpdate.id != update.id,
                       KnowledgeUpdate.detected_at <= update.detected_at)
               .order_by(KnowledgeUpdate.detected_at, KnowledgeUpdate.ref).limit(_MAX_MATCHES).all())
    query = db.query(Document).filter(Document.file_hash == update.content_sha256)
    if update.document_id:
        query = query.filter(Document.id != update.document_id)
    documents = query.order_by(Document.created_at).limit(_MAX_MATCHES).all()
    origin = {u.document_id: u for u in db.query(KnowledgeUpdate).filter(
        KnowledgeUpdate.document_id.in_([d.id for d in documents])).all()} if documents else {}

    def document_json(document: Document) -> Dict[str, Any]:
        source = origin.get(document.id)
        return {"title": document.title, "filename": document.filename, "kb_state": document.kb_state,
                "update_ref": source.ref if source else None, "url": source.canonical_url if source else None}
    matches: List[Dict[str, Any]] = [{"ref": u.ref, "title": u.title, "state": u.state, "url": u.canonical_url}
                                     for u in updates]
    return {"content_fingerprint": update.fingerprint, "file_sha256": update.content_sha256,
            "updates": matches, "documents": [document_json(d) for d in documents]}
