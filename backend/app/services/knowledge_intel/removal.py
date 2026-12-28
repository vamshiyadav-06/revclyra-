"""Permanent removal of archived updates. Nothing else can be removed, and published knowledge is never touched.

With the update go its history, notifications and approval references (database cascades), its private staging copy
and the document that was ingested for it but never published. Sent and received email records, the discovery history
and the audit log stay. Detection is unchanged, so a source that still lists the content can record it again."""
from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.app.models.knowledge_update import KnowledgeUpdate
from backend.app.models.user import User
from backend.app.services import audit_log
from backend.app.services.knowledge_intel import pipeline, staging, states
from backend.app.services.knowledge_intel.approval import DecisionError

logger = logging.getLogger("knowledge_intel")


def _unpublished_document(db: Session, update: KnowledgeUpdate) -> Optional[str]:
    """Id of the document registered for this update alone and never published, if there is one."""
    return staging.unpublished_document(db, update)


def _locked_archived(db: Session, update_id: str) -> KnowledgeUpdate:
    update = states.lock_update(db, update_id)
    if update is None or update.state != states.ARCHIVED:
        db.rollback()
        raise DecisionError("UPDATE_NOT_FOUND", 404) if update is None else DecisionError("ONLY_ARCHIVED_CAN_BE_DELETED")
    return update


def delete_archived(db: Session, update_id: str, *, user: Optional[User]) -> Dict[str, Any]:
    """Commits on success. Raises DecisionError otherwise; the update is then still there and can be deleted again."""
    from backend.app.services.document_processing_service import document_processing_service
    if user is None or not user.is_admin or not user.is_active:
        raise DecisionError("NOT_AUTHORIZED", 403)
    actor_id = user.id
    update = _locked_archived(db, update_id)
    document_id = _unpublished_document(db, update)
    if document_id:
        # The existing deletion (file, passages, vectors, then the row) commits, which releases the lock. Archived is a
        # final state, so only another deletion can come in between; the second lock notices that.
        try:
            document_processing_service.delete_document(document_id, db)
        except ValueError:
            pass  # already gone
        except RuntimeError:
            raise DecisionError("DOCUMENT_FILE_DELETE_FAILED") from None
        update = _locked_archived(db, update_id)
    record = {"update_id": update.id, "title": update.title[:200], "classification": update.classification,
              "fingerprint": update.fingerprint, "document_id": document_id}
    ref = update.ref
    folder = _own_folder(update)
    db.delete(update)
    db.commit()
    if folder is not None:
        shutil.rmtree(folder, ignore_errors=True)
    audit_log.record("knowledge_update_delete", actor_id=actor_id, actor_type="user", target=ref, details=record)
    logger.info("[KI] %s deleted permanently", ref)
    return {"deleted": ref, "document_deleted": document_id is not None}


def _own_folder(update: KnowledgeUpdate) -> Optional[Path]:
    """The staging folder of this update. Only <staging>/<update id>/ is ever removed, whatever path the row holds."""
    if not update.content_path:
        return None
    folder = Path(update.content_path).resolve().parent
    return folder if folder == (pipeline.staging_dir() / update.id).resolve() else None
