"""Documents the assistant created for the signed-in user (see services/document_generator.py).

- ``GET /files/{id}``: download the original file (unchanged; the chat's existing download link).
- ``GET /chats/{chat_id}/documents``: the documents created in one conversation, with their preview state.
- ``GET /generated-documents/{id}``: one document's metadata and preview state.
- ``GET /generated-documents/{id}/preview``: the PDF preview (inline; ``?download=1`` as an attachment).
- ``POST /generated-documents/{id}/preview/retry``: queue a failed preview conversion again.

Every route answers 404 alike for unknown, expired and other users' documents (admins included), and no
response carries a storage path.
"""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from backend.app.database import get_db
from backend.app.models.chat import Chat
from backend.app.models.user import User
from backend.app.security.auth import get_current_user
from backend.app.services import generated_documents
from backend.app.services.document_generator import load_file

router = APIRouter(prefix="/files", tags=["Files"])
documents_router = APIRouter(tags=["Files"])

_GONE = "This file is no longer available. Ask for it again to get a new copy."
_NOT_FOUND = "Document not found."
_NO_STORE = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"}


@router.get("/{file_id}")
def download_generated_file(file_id: str, current_user: User = Depends(get_current_user)):
    """The file only for the user it was created for; expired, unknown and other users' files all look like 404."""
    found = load_file(current_user.id, file_id)
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_GONE)
    path, meta = found
    return FileResponse(path, media_type=meta["media_type"], filename=meta["filename"], headers=dict(_NO_STORE))


def _owned(db: Session, user: User, file_id: str):
    row = generated_documents.owned_document(db, user.id, file_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
    return row


@documents_router.get("/chats/{chat_id}/documents")
def list_chat_documents(chat_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The conversation's documents, oldest first. Files linked in older answers are recorded on first listing."""
    chat = db.query(Chat).filter(Chat.id == chat_id, Chat.user_id == current_user.id).first()
    if chat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat not found")
    rows = generated_documents.chat_documents(db, current_user.id, chat_id)
    return {"documents": [generated_documents.public_document(row) for row in rows]}


@documents_router.get("/generated-documents/{file_id}")
def get_generated_document(file_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return generated_documents.public_document(_owned(db, current_user, file_id))


@documents_router.get("/generated-documents/{file_id}/preview")
def get_document_preview(
    file_id: str,
    download: bool = Query(False, description="Send the PDF as an attachment instead of inline."),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = _owned(db, current_user, file_id)
    if not generated_documents.is_available(row):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_GONE)
    path = generated_documents.preview_file(row)
    if path is None:
        state = generated_documents.public_document(row)["preview"]
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": state["error"] or "The preview is not ready yet.", "status": state["status"]},
        )
    filename = f"{Path(row.filename).stem or 'document'}.pdf"
    return FileResponse(
        path, media_type="application/pdf", filename=filename,
        content_disposition_type="attachment" if download else "inline", headers=dict(_NO_STORE),
    )


@documents_router.post("/generated-documents/{file_id}/preview/retry")
def retry_document_preview(file_id: str, current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = _owned(db, current_user, file_id)
    if not generated_documents.is_available(row):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_GONE)
    generated_documents.retry_preview(db, row)
    return generated_documents.public_document(row)
