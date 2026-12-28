"""Links assistant-created files to their conversation and answer, and describes them for the chat UI.

A generated file is announced in its answer as a Markdown link ``[name](/generated-files/<id>)`` (see
document_generator.create_documents). After an answer is saved, ``register_message`` records every such file
once in ``generated_documents`` with the user, chat and message, and queues the PDF preview of Word documents.
``reconcile_chat`` does the same for answers saved before this table existed, so reopening an older
conversation restores its documents.

Only files the user owns are recorded: ``document_generator.load_file`` checks the owner stored with the file,
so a link copied into another account's chat is ignored. Registration is best effort and never fails an answer.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models.generated_document import (
    PREVIEW_FAILED, PREVIEW_NOT_APPLICABLE, PREVIEW_PENDING, PREVIEW_PROCESSING, PREVIEW_READY, GeneratedDocument,
    _utcnow,
)
from backend.app.models.message import Message
from backend.app.services import document_generator, document_preview

logger = logging.getLogger(__name__)

_LINK = re.compile(r"\]\(" + re.escape(document_generator.LINK_PREFIX) + r"([0-9a-f]{32})\)")
MAX_FILES_PER_MESSAGE = 10


def file_ids_in(content: Optional[str]) -> List[str]:
    """Generated-file ids linked in a message, in order, without duplicates."""
    seen: List[str] = []
    for file_id in _LINK.findall(content or ""):
        if file_id not in seen:
            seen.append(file_id)
    return seen[:MAX_FILES_PER_MESSAGE]


def _format_of(filename: str, media_type: str) -> str:
    suffix = Path(filename or "").suffix.lower().lstrip(".")
    if suffix in document_generator.FORMATS:
        return suffix
    for fmt, (_ext, known_type, _label) in document_generator.FORMATS.items():
        if known_type == media_type:
            return fmt
    return suffix[:16] or "file"


def _new_row(user_id: str, chat_id: Optional[str], message_id: Optional[str], file_id: str) -> Optional[GeneratedDocument]:
    found = document_generator.load_file(str(user_id), file_id)
    if found is None:  # unknown, expired or someone else's file
        return None
    path, meta = found
    fmt = _format_of(meta.get("filename", ""), meta.get("media_type", ""))
    row = GeneratedDocument(
        id=file_id, user_id=str(user_id), chat_id=chat_id, message_id=message_id,
        filename=str(meta.get("filename") or f"document.{fmt}")[:255], file_format=fmt,
        size_bytes=path.stat().st_size, preview_status=PREVIEW_NOT_APPLICABLE, preview_attempts=0,
    )
    if fmt in document_preview.NATIVE_PDF_FORMATS:
        try:
            row.preview_page_count = document_preview.pdf_page_count(path.read_bytes())
            row.preview_size_bytes = row.size_bytes
            row.preview_status = PREVIEW_READY
        except document_preview.PreviewError as exc:
            row.preview_status, row.preview_error = PREVIEW_FAILED, exc.code
    elif document_preview.needs_conversion(fmt):
        row.preview_status = PREVIEW_PENDING
    return row


def register_files(db: Session, user_id: str, chat_id: Optional[str], message_id: Optional[str],
                   file_ids: Iterable[str]) -> List[GeneratedDocument]:
    """Record the given files for this user, chat and message; returns the rows (new and existing) in order.

    An existing row keeps its chat (a file never moves between conversations); a row without one adopts it.
    """
    ids = [file_id for file_id in dict.fromkeys(file_ids) if file_id]
    if not ids:
        return []
    existing = {row.id: row for row in db.query(GeneratedDocument).filter(GeneratedDocument.id.in_(ids)).all()}
    rows: List[GeneratedDocument] = []
    queued: List[str] = []
    # Files of one answer get strictly increasing timestamps, so the chat lists them in the answer's order even
    # where the clock does not advance between rows.
    base_time = _utcnow()
    for position, file_id in enumerate(ids):
        row = existing.get(file_id)
        if row is not None:
            if row.user_id != str(user_id):
                continue
            if row.chat_id is None and chat_id:
                row.chat_id = chat_id
            if row.message_id is None and message_id and row.chat_id == chat_id:
                row.message_id = message_id
            rows.append(row)
            continue
        row = _new_row(user_id, chat_id, message_id, file_id)
        if row is None:
            continue
        row.created_at = row.updated_at = base_time + timedelta(microseconds=position)
        db.add(row)
        rows.append(row)
        if row.preview_status == PREVIEW_PENDING:
            queued.append(file_id)
    try:
        db.commit()
    except IntegrityError:
        # Another request registered the same file (or the chat/message disappeared) meanwhile.
        db.rollback()
        return db.query(GeneratedDocument).filter(
            GeneratedDocument.id.in_(ids), GeneratedDocument.user_id == str(user_id)).all()
    if queued:
        from backend.app.services.document_preview_worker import preview_worker
        for file_id in queued:
            preview_worker.enqueue(file_id)
    return rows


def register_message(db: Session, user_id: Any, message: Message) -> List[GeneratedDocument]:
    """Record the files linked in a just-saved assistant message. Never raises."""
    try:
        file_ids = file_ids_in(getattr(message, "content", None))
        if not file_ids or not user_id:
            return []
        return register_files(db, str(user_id), message.chat_id, message.id, file_ids)
    except Exception as exc:
        logger.warning("Recording generated documents for an answer failed (%s)", type(exc).__name__)
        try:
            db.rollback()
        except Exception:
            pass
        return []


def reconcile_chat(db: Session, user_id: str, chat_id: str) -> None:
    """Record files linked in this chat's saved answers that have no row yet (answers saved before this table)."""
    messages = (
        db.query(Message.id, Message.content)
        .filter(Message.chat_id == chat_id, Message.role == "assistant",
                Message.content.contains(document_generator.LINK_PREFIX))
        .order_by(Message.created_at)
        .all()
    )
    if not messages:
        return
    known = {row_id for (row_id,) in db.query(GeneratedDocument.id).filter(GeneratedDocument.chat_id == chat_id).all()}
    for message_id, content in messages:
        missing = [file_id for file_id in file_ids_in(content) if file_id not in known]
        if missing:
            for row in register_files(db, user_id, chat_id, message_id, missing):
                known.add(row.id)


def chat_documents(db: Session, user_id: str, chat_id: str) -> List[GeneratedDocument]:
    reconcile_chat(db, user_id, chat_id)
    return (
        db.query(GeneratedDocument)
        .filter(GeneratedDocument.chat_id == chat_id, GeneratedDocument.user_id == str(user_id))
        .order_by(GeneratedDocument.created_at, GeneratedDocument.id)
        .all()
    )


def owned_document(db: Session, user_id: Any, file_id: str) -> Optional[GeneratedDocument]:
    """The row only for its owner; other users' and unknown ids are None (the API answers 404 for both)."""
    if not document_generator._FILE_ID.match(file_id or ""):
        return None
    row = db.get(GeneratedDocument, file_id)
    return row if row is not None and row.user_id == str(user_id) else None


def is_available(row: GeneratedDocument) -> bool:
    """The original file still exists and has not expired."""
    return document_generator.load_file(row.user_id, row.id) is not None


def preview_file(row: GeneratedDocument) -> Optional[Path]:
    """The PDF to show for a document whose preview is ready (a PDF original is its own preview)."""
    if row.preview_status != PREVIEW_READY:
        return None
    found = document_generator.load_file(row.user_id, row.id)
    if found is None:
        return None
    if row.file_format in document_preview.NATIVE_PDF_FORMATS:
        return found[0]
    path = document_preview.preview_path(row.id)
    return path if path.is_file() else None


def public_document(row: GeneratedDocument) -> Dict[str, Any]:
    """What the chat UI receives: no paths, no converter details, only a user-safe failure message."""
    available = is_available(row)
    status = row.preview_status
    if status == PREVIEW_READY and available and preview_file(row) is None:
        status = PREVIEW_FAILED  # the preview file vanished (purged); the user can ask for it again
    error = row.preview_error if status == PREVIEW_FAILED else None
    if status == PREVIEW_FAILED and not error:
        error = document_preview.CONVERSION_FAILED
    return {
        "id": row.id,
        "chat_id": row.chat_id,
        "message_id": row.message_id,
        "filename": row.filename,
        "format": row.file_format,
        "size_bytes": row.size_bytes,
        "available": available,
        "created_at": row.created_at.isoformat() + "Z" if row.created_at else None,
        "preview": {
            "status": status,
            "page_count": row.preview_page_count if status == PREVIEW_READY else None,
            "error": document_preview.ERROR_MESSAGES.get(error) if error else None,
            "can_retry": status == PREVIEW_FAILED and available and document_preview.needs_conversion(row.file_format),
        },
    }


def retry_preview(db: Session, row: GeneratedDocument) -> GeneratedDocument:
    """Queue a failed (or vanished) preview conversion again."""
    if not document_preview.needs_conversion(row.file_format):
        return row
    if row.preview_status in (PREVIEW_PENDING, PREVIEW_PROCESSING):
        from backend.app.services.document_preview_worker import preview_worker
        preview_worker.enqueue(row.id)
        return row
    if row.preview_status == PREVIEW_READY and preview_file(row) is not None:
        return row
    row.preview_status = PREVIEW_PENDING
    row.preview_attempts = 0
    row.preview_error = None
    row.preview_next_attempt_at = None
    row.preview_lease_until = None
    db.commit()
    from backend.app.services.document_preview_worker import preview_worker
    preview_worker.enqueue(row.id)
    return row
