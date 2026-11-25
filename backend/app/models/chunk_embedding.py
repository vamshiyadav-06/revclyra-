"""Candidate document vectors kept separate from the stable 384-dimensional baseline column."""
import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from pgvector.sqlalchemy import Vector

from backend.app.database import Base


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"
    __table_args__ = (
        UniqueConstraint("chunk_id", "embedding_key", name="uq_chunk_embedding_profile"),
        CheckConstraint("dimensions IN (384, 1024)", name="ck_chunk_embedding_dimensions"),
        CheckConstraint("vector_dims(embedding) = dimensions", name="ck_chunk_embedding_vector_dimensions"),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    chunk_id = Column(String(36), ForeignKey("document_chunks.id", ondelete="CASCADE"), nullable=False, index=True)
    embedding_key = Column(String(100), nullable=False, index=True)
    model_name = Column(String(255), nullable=False)
    model_revision = Column(String(64), nullable=False)
    embedding_version = Column(String(64), nullable=False)
    dimensions = Column(Integer, nullable=False)
    preprocessing = Column(Text, nullable=False)
    embedding = Column(Vector(), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
