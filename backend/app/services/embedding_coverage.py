"""Stored-vector coverage and compatibility, measured in the database (admin diagnostics, backfill reports).

Classification:
* base column (document_chunks.embedding, 384-d): compatible when the stored model name is canonically the
  running base model and the version matches. These rows record no revision: rows written by an identical-
  weight revision are indistinguishable, so they are reported as "compatible_unversioned" (provenance
  limitation), never silently re-labelled with a revision that cannot be proven.
* sidecar (chunk_embeddings): compatible when model, revision, version, dimensions and preprocessing all match
  the profile exactly; rows of the profile that differ are "stale"; chunks with no row are "missing".
* messages (chat memory, 384-d): same rule as the base column.
"""
from typing import Any, Dict, Optional

from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from backend.app.models.chunk import DocumentChunk
from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.models.message import Message
from backend.app.services.embedding_profiles import canonical_model_id, get_profile


def compatible_sidecar(profile):
    return and_(
        ChunkEmbedding.chunk_id == DocumentChunk.id,
        ChunkEmbedding.embedding_key == profile.key,
        ChunkEmbedding.model_name == profile.model,
        ChunkEmbedding.model_revision == profile.revision,
        ChunkEmbedding.embedding_version == profile.version,
        ChunkEmbedding.dimensions == profile.dimensions,
        ChunkEmbedding.preprocessing == profile.preprocessing,
    )


def sidecar_coverage(db: Session, profile_key: str, document_id: Optional[str] = None) -> Dict[str, Any]:
    profile = get_profile(profile_key)
    total_q = db.query(func.count(DocumentChunk.id))
    compatible_q = db.query(func.count(ChunkEmbedding.id)).join(DocumentChunk, compatible_sidecar(profile))
    any_row_q = db.query(func.count(ChunkEmbedding.id)).join(
        DocumentChunk, ChunkEmbedding.chunk_id == DocumentChunk.id).filter(ChunkEmbedding.embedding_key == profile.key)
    if document_id:
        total_q = total_q.filter(DocumentChunk.document_id == document_id)
        compatible_q = compatible_q.filter(DocumentChunk.document_id == document_id)
        any_row_q = any_row_q.filter(DocumentChunk.document_id == document_id)
    total = total_q.scalar() or 0
    compatible = compatible_q.scalar() or 0
    with_row = any_row_q.scalar() or 0
    return {
        "profile": profile.key, "model": profile.model_ref, "total_chunks": total, "compatible": compatible,
        "stale": max(0, with_row - compatible), "missing": max(0, total - with_row),
        "coverage": round(compatible / total, 4) if total else 1.0,
    }


def _grouped(db: Session, model_col, version_col, vector_col, running_model: str, running_version: str):
    compatible = legacy_spelling = incompatible = without_vector = 0
    for model_name, version, has_vector, count in db.query(
        model_col, version_col, vector_col.isnot(None), func.count()
    ).group_by(model_col, version_col, vector_col.isnot(None)):
        if not has_vector:
            without_vector += count
            continue
        if canonical_model_id(model_name) == running_model and version == running_version:
            compatible += count
            if model_name != running_model:
                legacy_spelling += count
        else:
            incompatible += count
    return {"compatible_unversioned": compatible, "compatible_legacy_spelling": legacy_spelling,
            "incompatible": incompatible, "without_vector": without_vector}


def coverage_report(db: Session, dense_profile: str, base_model: str, base_version: str) -> Dict[str, Any]:
    running = canonical_model_id(base_model)
    report = {
        "base_model": running,
        "document_chunks": _grouped(db, DocumentChunk.embedding_model, DocumentChunk.embedding_version,
                                    DocumentChunk.embedding, running, base_version),
        "messages": _grouped(db, Message.embedding_model, Message.embedding_version, Message.embedding,
                             running, base_version),
    }
    if dense_profile != "minilm":
        report["dense_sidecar"] = sidecar_coverage(db, dense_profile)
        report["dense_sidecar"]["backfill_command"] = (
            f"python -m backend.scripts.backfill_embedding_profile --profile {dense_profile} --batch-size 8")
    else:
        report["dense_sidecar"] = None
    return report
