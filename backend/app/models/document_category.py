"""BRIM knowledge folders (migration 0020). Admin-only bookkeeping; no retrieval code reads these tables.

* DocumentCategory: the one folder a document is in (automatic or moved by an admin) and the identity of the
  content it was classified from (file hash + chunk signature), so stale rows are detected without rescanning.
* DocumentModuleMapping: primary and secondary BRIM modules of a document (no data is duplicated).
* DocumentTopicEvidence: per-document preliminary topic evidence. Phase 1 writes evidence_kind='keyword';
  Phase 2 can add verified kinds and a taxonomy without changing this table.
"""

from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Float, ForeignKey, Index, Integer, String

from backend.app.database import Base


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DocumentCategory(Base):
    __tablename__ = "document_categories"

    document_id = Column(String(36), ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    category = Column(String(32), nullable=False, index=True)
    auto_category = Column(String(32), nullable=False)
    source = Column(String(10), nullable=False, default="auto", server_default="auto")  # auto | manual
    reason = Column(String(32), nullable=True)  # not_chunked | weak_evidence | classified
    confidence = Column(Float, nullable=False, default=0.0, server_default="0")
    state = Column(String(16), nullable=False, default="pending", server_default="pending")  # pending | classified | failed
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    last_error = Column(String(64), nullable=True)  # exception type only, never a message
    classifier_version = Column(String(16), nullable=True)
    taxonomy_version = Column(String(16), nullable=True)
    source_file_hash = Column(String(64), nullable=True)
    chunk_signature = Column(String(64), nullable=True)
    moved_by = Column(String(36), nullable=True)
    classified_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)


class DocumentModuleMapping(Base):
    __tablename__ = "document_module_mappings"

    document_id = Column(String(36), ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    module = Column(String(16), primary_key=True)
    role = Column(String(10), nullable=False)  # primary | secondary
    share = Column(Float, nullable=False)
    chunk_count = Column(Integer, nullable=False)
    classifier_version = Column(String(16), nullable=False)


class DocumentTopicEvidence(Base):
    __tablename__ = "document_topic_evidence"
    __table_args__ = (Index("ix_document_topic_evidence_topic", "topic_id"),)  # same name as migration 0020

    document_id = Column(String(36), ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    topic_id = Column(String(64), primary_key=True)
    taxonomy_version = Column(String(16), primary_key=True)
    evidence_kind = Column(String(16), primary_key=True)  # 'keyword' in Phase 1
    matched_chunks = Column(Integer, nullable=False)
    authoritative_chunks = Column(Integer, nullable=False)
