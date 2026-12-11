from sqlalchemy import Column, DateTime, Integer, String, func
from backend.app.database import Base


class EmbeddingBackfillRun(Base):
    __tablename__ = "embedding_backfill_runs"

    run_id = Column(String(36), primary_key=True)
    # Unindexed, as migration 0019 created it: one row per backfill run.
    embedding_key = Column(String(100), nullable=False)
    status = Column(String(24), nullable=False)
    processed_count = Column(Integer, nullable=False, default=0)
    failed_count = Column(Integer, nullable=False, default=0)
    last_chunk_id = Column(String(36), nullable=True)
    last_error = Column(String(500), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
