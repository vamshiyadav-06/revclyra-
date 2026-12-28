"""Persistent document-ingestion queue (migration 0021_ingestion_queue).

An IngestionJob is one "Process all" run; it owns one IngestionTask per document. Tasks are claimed by workers with
row locks (SKIP LOCKED) and a renewable lease, so a crashed worker's task is taken over after the lease expires.
A task's checkpoint (next_page, chunks_staged) and its IngestionStagedChunk rows survive restarts: an interrupted
document resumes at its next unprocessed page segment. Staged chunks are invisible to retrieval until the task
finishes and they are moved into document_chunks in one transaction.
"""

import uuid
from datetime import datetime, timezone

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func, text,
)

from backend.app.database import Base
from backend.app.models.chunk import EmbeddingVector


def utcnow() -> datetime:
    """Naive UTC, like every other timestamp column in this schema."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Job states
JOB_RUNNING = "running"
JOB_PAUSED = "paused"
JOB_CANCELLED = "cancelled"
JOB_COMPLETED = "completed"
JOB_ACTIVE_STATES = (JOB_RUNNING, JOB_PAUSED)

# Task states
TASK_QUEUED = "queued"
TASK_RUNNING = "running"
TASK_RETRY_WAIT = "retry_wait"
TASK_COMPLETED = "completed"
TASK_FAILED = "failed"
TASK_CANCELLED = "cancelled"
TASK_SKIPPED = "skipped"
TASK_OPEN_STATES = (TASK_QUEUED, TASK_RUNNING, TASK_RETRY_WAIT)
TASK_FINAL_STATES = (TASK_COMPLETED, TASK_FAILED, TASK_CANCELLED, TASK_SKIPPED)


class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    status = Column(String(16), nullable=False, default=JOB_RUNNING, index=True)
    created_by = Column(String(64), nullable=True)
    force = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at = Column(DateTime, nullable=False, default=utcnow)
    started_at = Column(DateTime, nullable=True)
    paused_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class IngestionTask(Base):
    __tablename__ = "ingestion_tasks"
    __table_args__ = (
        Index("ix_ingestion_tasks_claim", "job_id", "status", "cost_units"),
        # At most one open task per document (queued, running or waiting for a retry).
        Index(
            "uq_ingestion_tasks_open_document", "document_id", unique=True,
            postgresql_where=text("status IN ('queued', 'running', 'retry_wait')"),
        ),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    job_id = Column(String(36), ForeignKey("ingestion_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id = Column(String(36), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(16), nullable=False, default=TASK_QUEUED, index=True)
    # The document's status before the task started, restored if the task is cancelled.
    previous_status = Column(String(50), nullable=True)
    cost_units = Column(Integer, nullable=False, default=1)
    attempts = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=3)
    next_attempt_at = Column(DateTime, nullable=True)
    lease_owner = Column(String(128), nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    # Checkpoint: the next 1-based page to process, pages in the document (0 until known), chunks staged so far.
    next_page = Column(Integer, nullable=False, default=1)
    total_pages = Column(Integer, nullable=False, default=0)
    chunks_staged = Column(Integer, nullable=False, default=0)
    chunks_indexed = Column(Integer, nullable=False, default=0)
    stage = Column(String(120), nullable=False, default="Queued")
    error_code = Column(String(64), nullable=True)
    enqueued_at = Column(DateTime, nullable=False, default=utcnow)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow, index=True)


class IngestionStagedChunk(Base):
    """A processed chunk waiting for its document to finish. Retrieval never reads this table."""

    __tablename__ = "ingestion_staged_chunks"
    # A segment staged twice (which the lease checks prevent) would fail here instead of corrupting the count.
    __table_args__ = (UniqueConstraint("task_id", "chunk_index", name="uq_ingestion_staged_chunks_task_index"),)

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    task_id = Column(String(36), ForeignKey("ingestion_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    document_id = Column(String(36), ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True)
    document_name = Column(String(255), nullable=False)
    chunk_index = Column(Integer, nullable=False)
    page_number = Column(Integer, nullable=False)
    section = Column(String(255), nullable=True)
    chunk_text = Column(Text, nullable=False)
    metadata_json = Column(Text, nullable=True)
    embedding = Column(EmbeddingVector, nullable=False)
    embedding_model = Column(String(255), nullable=False)
    embedding_version = Column(String(64), nullable=False)


class IngestionStagedEmbedding(Base):
    """The dense-profile (BGE-M3) vector of one staged chunk, committed batch by batch during promotion
    (migration 0030), so a restarted task embeds only what is still missing. Deleted with its staged chunk;
    retrieval never reads this table."""

    __tablename__ = "ingestion_staged_embeddings"
    __table_args__ = (
        UniqueConstraint("staged_chunk_id", "embedding_key", name="uq_ingestion_staged_embedding"),
        CheckConstraint("dimensions IN (384, 1024)", name="ck_ingestion_staged_embedding_dimensions"),
        CheckConstraint("vector_dims(embedding) = dimensions", name="ck_ingestion_staged_embedding_vector_dimensions"),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    staged_chunk_id = Column(String(36), ForeignKey("ingestion_staged_chunks.id", ondelete="CASCADE"), nullable=False)
    task_id = Column(String(36), ForeignKey("ingestion_tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    embedding_key = Column(String(100), nullable=False)
    model_name = Column(String(255), nullable=False)
    model_revision = Column(String(64), nullable=False)
    embedding_version = Column(String(64), nullable=False)
    dimensions = Column(Integer, nullable=False)
    preprocessing = Column(Text, nullable=False)
    embedding = Column(Vector(), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class IngestionWorkerHeartbeat(Base):
    """One row per running worker, so the admin page can tell whether anything is consuming the queue."""

    __tablename__ = "ingestion_workers"

    id = Column(String(128), primary_key=True)
    hostname = Column(String(255), nullable=True)
    pid = Column(Integer, nullable=True)
    mode = Column(String(16), nullable=False, default="embedded")
    concurrency = Column(Integer, nullable=False, default=1)
    active_tasks = Column(Integer, nullable=False, default=0)
    throttle_reason = Column(String(64), nullable=True)
    started_at = Column(DateTime, nullable=False, default=utcnow)
    last_seen_at = Column(DateTime, nullable=False, default=utcnow)
