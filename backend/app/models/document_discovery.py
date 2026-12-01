import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text

from backend.app.database import Base


class DocumentDiscoverySession(Base):
    """Durable, account-owned document discovery state for a chat."""

    __tablename__ = "document_discovery_sessions"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    chat_id = Column(String(36), ForeignKey("chats.id", ondelete="CASCADE"), nullable=False, index=True)
    document_type = Column(String(40), nullable=False, default="rfp")
    status = Column(String(40), nullable=False, default="analyzing")
    initial_request = Column(Text, nullable=False)
    requirements_json = Column(Text, nullable=False, default="{}")
    questions_json = Column(Text, nullable=False, default="[]")
    answers_json = Column(Text, nullable=False, default="{}")
    # Set once at approval. Generation always reads this immutable copy rather than the editable review state.
    approved_snapshot_json = Column(Text, nullable=True)
    approved_snapshot_sha256 = Column(String(64), nullable=True)
    generation_json = Column(Text, nullable=False, default="{}")
    version = Column(Integer, nullable=False, default=1)
    approved_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
