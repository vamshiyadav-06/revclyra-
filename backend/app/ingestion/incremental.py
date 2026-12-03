
"""Shared SHA-256 + provenance incremental ingestion decision logic for both pipelines."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.chunk import DocumentChunk
from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.models.document import Document
from backend.app.services.document_service import document_service
from backend.app.services.embedding_profiles import get_profile
from backend.app.services.embedding_service import embedding_service


def current_processing_signature() -> str:
    """Compact fingerprint of extraction, chunking, and embedding settings (fits Document.version <= 50 chars)."""
    parts = [
        f"ext={getattr(settings, 'INGESTION_EXTRACTION_VERSION', '1')}",
        f"cs={getattr(settings, 'INGESTION_CHUNK_SIZE', 1200)}",
        f"co={getattr(settings, 'INGESTION_CHUNK_OVERLAP', 200)}",
        f"em={embedding_service.embedding_model}",
        f"ev={embedding_service.embedding_version}",
        f"ep={settings.RAG_DENSE_EMBEDDING_PROFILE}",
    ]

    if getattr(settings, "INGESTION_TOKEN_AWARE_CHUNKING_ENABLED", False):
        parts.append(
            f"ta=1:{getattr(settings, 'INGESTION_TOKEN_CHUNK_TARGET', 230)}:"
            f"{getattr(settings, 'INGESTION_TOKEN_CHUNK_OVERLAP', 35)}:"
            f"{getattr(settings, 'INGESTION_TOKEN_MAX_CONTENT', 254)}"
        )

    raw = "|".join(parts)
    return f"p3:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]}"


def evaluate_document_ingestion(
    db: Session,
    doc: Document,
    disk_path: Optional[Path] = None,
    force: bool = False,
) -> Tuple[bool, str, Optional[str]]:
    """Determine whether ``doc`` requires (re)processing.

    Returns ``(needs_processing, reason, disk_hash)``.

    Never treats a failed, pending, processing, or unindexed document
    as up-to-date. Missing status and vector-index attributes are
    handled conservatively.
    """
    disk_hash: Optional[str] = None

    if disk_path is not None and disk_path.is_file():
        disk_hash = document_service.compute_file_hash(disk_path)

    if force:
        return True, "forced", disk_hash

    # Missing or empty status must never be interpreted as completed.
    status = str(getattr(doc, "status", None) or "").strip().lower()

    # Missing vector-index information means the document is not indexed.
    vector_indexed = bool(getattr(doc, "vector_indexed", False))

    if status != "completed" or not vector_indexed:
        if disk_hash is not None and disk_hash != doc.file_hash:
            return True, "content_changed", disk_hash

        if status != "completed":
            return True, f"status_{status or 'pending'}", disk_hash

        return True, "vector_not_indexed", disk_hash

    if disk_hash is not None and disk_hash != doc.file_hash:
        return True, "content_changed", disk_hash

    version = doc.version or ""
    sig = current_processing_signature()
    default_raw = (
        f"ext=1|cs=1200|co=200|em={embedding_service.embedding_model}|"
        f"ev={embedding_service.embedding_version}|ep={settings.RAG_DENSE_EMBEDDING_PROFILE}"
    )
    default_sig = f"p3:{hashlib.sha256(default_raw.encode('utf-8')).hexdigest()[:16]}"
    if (version.startswith("p3:") and version != sig) or (version in ("", "1.0") and sig != default_sig):
        return True, "config_changed", disk_hash

    chunk_count = (
        db.query(func.count(DocumentChunk.id))
        .filter(DocumentChunk.document_id == doc.id)
        .scalar()
        or 0
    )

    if chunk_count == 0:
        return True, "no_chunks", disk_hash

    compatible_count = (
        db.query(func.count(DocumentChunk.id))
        .filter(
            DocumentChunk.document_id == doc.id,
            DocumentChunk.embedding_model == embedding_service.embedding_model,
            DocumentChunk.embedding_version == embedding_service.embedding_version,
        )
        .scalar()
        or 0
    )

    if compatible_count != chunk_count:
        return True, "embedding_mismatch", disk_hash

    if settings.RAG_DENSE_EMBEDDING_PROFILE != "minilm":
        profile = get_profile(settings.RAG_DENSE_EMBEDDING_PROFILE)

        profile_count = (
            db.query(func.count(ChunkEmbedding.id))
            .join(DocumentChunk, DocumentChunk.id == ChunkEmbedding.chunk_id)
            .filter(
                DocumentChunk.document_id == doc.id,
                ChunkEmbedding.embedding_key == profile.key,
                ChunkEmbedding.model_name == profile.model,
                ChunkEmbedding.model_revision == profile.revision,
                ChunkEmbedding.embedding_version == profile.version,
                ChunkEmbedding.dimensions == profile.dimensions,
                ChunkEmbedding.preprocessing == profile.preprocessing,
            )
            .scalar()
            or 0
        )

        if profile_count != chunk_count:
            return True, "profile_embedding_mismatch", disk_hash

    return False, "already_up_to_date", disk_hash
