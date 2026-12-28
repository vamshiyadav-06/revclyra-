"""A document the assistant created for a user, linked to the conversation and answer it appeared in.

The file bytes stay where services/document_generator.py stores them (GENERATED_FILES_DIR, owner-checked,
expiring after GENERATED_FILE_TTL_DAYS); this row adds what the file store cannot answer: which chat and
message a file belongs to, and the state of its PDF preview (services/document_preview.py). The id is the
generated file's own 32-hex id, so the existing download link and this row name the same file.
"""

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import relationship

from backend.app.database import Base

# preview_status values
PREVIEW_NOT_APPLICABLE = "not_applicable"  # a format the preview does not cover (xlsx, csv, ...)
PREVIEW_PENDING = "pending"                # waiting for the worker (first attempt or a retry after backoff)
PREVIEW_PROCESSING = "processing"          # claimed by a worker; preview_lease_until bounds a crashed claim
PREVIEW_READY = "ready"
PREVIEW_FAILED = "failed"                  # attempts exhausted or a permanent error; the user may retry


def _utcnow() -> datetime:
    """Naive UTC, like the rest of the schema's DateTime columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class GeneratedDocument(Base):
    __tablename__ = "generated_documents"
    __table_args__ = (
        Index("ix_generated_documents_chat_created", "chat_id", "created_at"),
        Index("ix_generated_documents_preview_status", "preview_status"),
    )

    id = Column(String(32), primary_key=True)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    chat_id = Column(String(36), ForeignKey("chats.id", ondelete="CASCADE"), nullable=True)
    message_id = Column(String(36), ForeignKey("messages.id", ondelete="SET NULL"), nullable=True, index=True)
    filename = Column(String(255), nullable=False)
    file_format = Column(String(16), nullable=False)
    size_bytes = Column(Integer, nullable=True)

    preview_status = Column(String(20), nullable=False, default=PREVIEW_NOT_APPLICABLE)
    preview_attempts = Column(Integer, nullable=False, default=0)
    # A short, user-safe failure code (document_preview.ERROR_MESSAGES); never a path or exception text.
    preview_error = Column(String(64), nullable=True)
    preview_page_count = Column(Integer, nullable=True)
    preview_size_bytes = Column(Integer, nullable=True)
    preview_next_attempt_at = Column(DateTime, nullable=True)
    preview_lease_until = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=_utcnow, nullable=False)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow, nullable=False)

    chat = relationship("Chat")
