"""Super Admin API for the BRIM knowledge folders (docs/superpowers/specs/2026-11-24-brim-knowledge-folders-design.md).

All endpoints require a Super Administrator (same guard as the documents API). Reads never classify: they report
awaiting documents and hand them to the background worker. Errors return a generic message; details stay in logs
(exception type only).
"""

import logging
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from backend.app.api.documents import authenticate_document_operator
from backend.app.database import get_db
from backend.app.services import audit_log
from backend.app.services import knowledge_classification_service as svc
from backend.app.services import knowledge_classification_worker as kcw
from backend.app.services.document_processing_service import document_processing_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/knowledge/brim", tags=["BRIM Knowledge"])

CategoryId = Literal["som", "cc", "ci", "fica", "cm", "rar", "cross_module", "unclassified"]


class CategoryMove(BaseModel):
    """`category` is required: an explicit null resets the document to its automatic folder, while an empty or
    misspelled body is rejected instead of silently resetting a manual move (checkpoint 3 review L4)."""

    model_config = ConfigDict(extra="forbid")
    category: Optional[CategoryId] = Field(...)


def _queue_state() -> dict:
    worker = kcw.classification_worker
    return {"reclassify_running": worker.full_run_active, "queued": worker.pending_count()}


def _fail(action: str, exc: Exception, message: str = "Could not load BRIM knowledge. Try again.") -> HTTPException:
    logger.error("BRIM %s failed (%s)", action, type(exc).__name__)
    return HTTPException(status_code=500, detail=message)


@router.get("/categories", summary="BRIM folders with stored data and preliminary topic coverage")
def list_categories(db: Session = Depends(get_db), auth: Any = Depends(authenticate_document_operator)):
    try:
        data = svc.summary(db, on_pending=kcw.classification_worker.enqueue_many)
    except Exception as exc:
        raise _fail("summary", exc)
    return {**data, **_queue_state()}


@router.get("/categories/{category_id}", summary="One BRIM folder: its documents and topic evidence")
def get_category(category_id: str, db: Session = Depends(get_db), auth: Any = Depends(authenticate_document_operator)):
    try:
        data = svc.folder(db, category_id, on_pending=kcw.classification_worker.enqueue_many)
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown BRIM folder.")
    except Exception as exc:
        raise _fail("folder", exc)
    return {**data, **_queue_state()}


@router.patch("/documents/{document_id}/category", summary="Move a document to a BRIM folder, or reset it")
def move_document(document_id: str, body: CategoryMove, request: Request, db: Session = Depends(get_db),
                  auth: Any = Depends(authenticate_document_operator)):
    try:
        row = svc.set_category(db, document_id, body.category, principal=auth, request=request)
    except KeyError:
        raise HTTPException(status_code=404, detail="Document not found.")
    except ValueError:
        raise HTTPException(status_code=422, detail="Unknown BRIM folder.")
    except Exception as exc:
        raise _fail("move", exc, "Could not move the document. Try again.")
    return {"document_id": document_id, "category": row.category, "auto_category": row.auto_category,
            "source": row.source}


@router.post("/reclassify", status_code=status.HTTP_202_ACCEPTED,
             summary="Queue every document for classification (runs in the background)")
def reclassify_all(request: Request, db: Session = Depends(get_db),
                   auth: Any = Depends(authenticate_document_operator)):
    if document_processing_service.get_progress_status().get("is_processing"):
        raise HTTPException(status_code=409, detail="Document processing is running. Try again when it finishes.")
    try:
        ids = svc.all_document_ids(db)
        queued = kcw.classification_worker.start_full_run(ids)
    except kcw.FullRunActive:
        raise HTTPException(status_code=409, detail="Reclassification is already running.")
    except Exception as exc:
        raise _fail("reclassify", exc, "Could not start reclassification. Try again.")
    # Same as document_process in the documents API (checkpoint 3 review L5).
    audit_log.record("brim_reclassify_all", request=request, principal=auth, details={"queued": queued})
    return {"status": "queued", "queued": queued}
