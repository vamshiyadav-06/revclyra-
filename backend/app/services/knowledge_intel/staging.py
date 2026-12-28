"""Staging resources of Knowledge Intelligence updates, and their removal.

While an update is processed and validated, its content exists as a private staging document (documents.kb_state
'staged', file under DOCUMENTS_DIR/knowledge-updates/<ref>/) with its passages, vectors and ingestion task. The
Documents and Ingestion workflow never sees it (kb_visibility); publication (pipeline._publish) is the only step that
turns it into production knowledge.

An update owns staging only while it is PROCESSING or VALIDATING. When it leaves those states without being
published (validation failed, quarantined, rejected, archived, superseded, deleted), its staging document is removed
with the existing document deletion (file, passages, vectors, queue rows; the update's document_id becomes NULL).
The update itself, its events, its evaluation, the audit log and the version history stay. A retry or an expert
confirmation starts again from the private copy of the approved content, so it always builds a clean staging attempt.

Removal is idempotent: it runs right after the state change, and the monitor's sweep repeats it for anything a crash
or a failed file deletion left behind."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.models.ingestion import IngestionTask
from backend.app.models.knowledge_update import KnowledgeUpdate, KnowledgeUpdateEvent, KnowledgeVersion
from backend.app.services import audit_log
from backend.app.services.kb_visibility import KI_UPLOAD_FOLDER
from backend.app.services.knowledge_intel import states

logger = logging.getLogger("knowledge_intel")
STAGED = "staged"
# The only states in which an update may hold a staging document.
OWNS_STAGING = (states.PROCESSING, states.VALIDATING)


def own_folder(update: KnowledgeUpdate) -> str:
    return f"{KI_UPLOAD_FOLDER}/{update.ref}/"


def unpublished_document(db: Session, update: KnowledgeUpdate) -> Optional[str]:
    """Id of the document registered for this update alone and never published, if there is one."""
    document = db.get(Document, update.document_id) if update.document_id else None
    if document is None or document.kb_state != STAGED:
        return None
    if not (document.source_path or "").startswith(own_folder(update)):
        return None
    versions = db.query(KnowledgeVersion.id).filter(or_(KnowledgeVersion.document_id == document.id,
                                                        KnowledgeVersion.retired_document_id == document.id)).first()
    shared = db.query(KnowledgeUpdate.id).filter(KnowledgeUpdate.document_id == document.id,
                                                 KnowledgeUpdate.id != update.id).first()
    return None if versions or shared else document.id


def _delete_document(db: Session, document_id: str) -> Optional[Dict[str, Any]]:
    """The existing deletion (file, passages, vectors, queue rows). Commits. None when the file could not be
    removed (nothing was deleted; the sweep tries again)."""
    from backend.app.ingestion import task_queue
    from backend.app.services.document_processing_service import document_processing_service
    job_ids = {j for (j,) in db.query(IngestionTask.job_id).filter(IngestionTask.document_id == document_id)}
    chunks = db.query(DocumentChunk.id).filter(DocumentChunk.document_id == document_id).count()
    document = db.get(Document, document_id)
    folder = None
    if document is not None and document.source_path:
        folder = (Path(settings.DOCUMENTS_DIR) / document.source_path).parent
    try:
        document_processing_service.delete_document(document_id, db)
    except ValueError:
        return {"document_id": document_id, "chunks": 0}  # already gone
    except RuntimeError:
        logger.warning("[KI] Staging document %s could not be removed yet; retried later", document_id[:8])
        return None
    for job_id in job_ids:
        task_queue.finish_job_if_done(db, job_id)  # a private job whose only task went with the document
    if folder is not None:
        try:
            folder.rmdir()  # only when empty
        except OSError:
            pass
    return {"document_id": document_id, "chunks": chunks}


def discard(db: Session, update_id: str, reason: str) -> Optional[Dict[str, Any]]:
    """Removes the staging document of an update that no longer owns staging. Commits. Returns what was removed,
    or None when there was nothing to remove (or the update still owns it)."""
    db.rollback()  # start from committed state: the caller has committed its state change
    update = db.get(KnowledgeUpdate, update_id)
    if update is None or update.state in OWNS_STAGING:
        return None
    document_id = unpublished_document(db, update)
    if document_id is None:
        return None
    ref, state = update.ref, update.state
    removed = _delete_document(db, document_id)
    if removed is None:
        return None
    audit_log.record("knowledge_staging_discard", actor_type="system", target=ref,
                     details={"update_id": update_id, "state": state, "reason": reason, **removed})
    logger.info("[KI] %s: staging document removed (%s, %d passages)", ref, reason, removed["chunks"])
    return removed


def sweep(db: Session) -> List[str]:
    """Staging left behind: documents of updates that no longer own staging, and staged documents in the
    Knowledge Intelligence folder that no in-flight update refers to (an interrupted registration). Returns refs."""
    done: List[str] = []
    linked = (db.query(KnowledgeUpdate.id, KnowledgeUpdate.ref).join(Document, Document.id == KnowledgeUpdate.document_id)
              .filter(Document.kb_state == STAGED, KnowledgeUpdate.state.notin_(OWNS_STAGING)).all())
    for update_id, ref in linked:
        if discard(db, update_id, "cleanup") is not None:
            done.append(ref)
    db.rollback()
    in_flight = {ref: document_id for ref, document_id in db.query(KnowledgeUpdate.ref, KnowledgeUpdate.document_id)
                 .filter(KnowledgeUpdate.state.in_(OWNS_STAGING))}
    referenced = {d for (d,) in db.query(KnowledgeUpdate.document_id).filter(KnowledgeUpdate.document_id.isnot(None))}
    orphans = (db.query(Document.id, Document.source_path)
               .filter(Document.kb_state == STAGED,
                       Document.source_path.startswith(f"{KI_UPLOAD_FOLDER}/", autoescape=True)).all())
    for document_id, path in orphans:
        ref = (path or "").split("/")[1] if (path or "").count("/") >= 2 else ""
        # Kept: linked to an update, or in the folder of an in-flight update that has not linked it yet.
        if document_id in referenced or (ref in in_flight and in_flight[ref] is None):
            continue
        if _delete_document(db, document_id) is not None:
            audit_log.record("knowledge_staging_discard", actor_type="system", target=ref or document_id,
                             details={"document_id": document_id, "reason": "orphaned"})
            done.append(ref or document_id)
    db.rollback()
    return done


def describe(db: Session, update: KnowledgeUpdate) -> Dict[str, Any]:
    """Where the update's content is now, for the administrator: 'none' (never staged), 'staging' (private),
    'production' (published), 'retired' (superseded or rolled back, kept for rollback) or 'removed'."""
    document = db.get(Document, update.document_id) if update.document_id else None
    if document is None:
        processed = db.query(KnowledgeUpdateEvent.id).filter(KnowledgeUpdateEvent.update_id == update.id,
                                                             KnowledgeUpdateEvent.to_state == states.PROCESSING).first()
        return {"status": "removed" if processed else "none", "document_id": None, "chunks": 0}
    status = {STAGED: "staging", "active": "production"}.get(document.kb_state, "retired")
    chunks = db.query(DocumentChunk.id).filter(DocumentChunk.document_id == document.id).count()
    return {"status": status, "document_id": document.id, "chunks": chunks, "kb_state": document.kb_state}
