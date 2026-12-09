"""Real sidecar SQL/provenance checks on synthetic rows in the isolated test DB."""

from dataclasses import replace
import uuid

import pytest

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.ingestion.incremental import (
    current_processing_signature,
    evaluate_document_ingestion,
)
from backend.app.models.chunk import DocumentChunk
from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.models.document import Document
from backend.app.services.embedding_profiles import get_profile
from backend.app.services.embedding_service import embedding_service


@pytest.mark.parametrize(
    "mismatch",
    [
        None,
        "embedding_key",
        "model_name",
        "model_revision",
        "embedding_version",
        "dimensions",
        "preprocessing",
        "missing",
    ],
)
@pytest.mark.parametrize("action", ["backfill", "reingest"])
def test_incremental_bge_profile_requires_complete_compatible_sidecars(
    monkeypatch, mismatch, action
):
    # Default "backfill": a document whose only gap is the dense sidecar keeps its extraction, chunks and base
    # vectors (no re-ingestion, audit M-2) and is reported for backfill. "reingest" is the rollback switch.
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "bge_m3")
    monkeypatch.setattr(settings, "INGESTION_PROFILE_CHANGE_ACTION", action)
    gap_result = (True, "profile_embedding_mismatch") if action == "reingest" else (False, "profile_backfill_required")
    profile = get_profile("bge_m3")
    with SessionLocal() as db:
        doc = Document(
            filename=f"pytest-profile-{uuid.uuid4().hex}.pdf",
            title="Synthetic profile test",
            file_hash=uuid.uuid4().hex * 2,
            status="completed",
            vector_indexed=True,
            version=current_processing_signature(),
        )
        db.add(doc)
        db.flush()
        chunk = DocumentChunk(
            document_id=doc.id,
            document_name=doc.filename,
            chunk_index=0,
            page_number=1,
            chunk_text="Synthetic CI item",
            embedding=[1.0] + [0.0] * 383,
            embedding_model=embedding_service.embedding_model,
            embedding_version=embedding_service.embedding_version,
        )
        db.add(chunk)
        db.flush()
        values = dict(
            embedding_key=profile.key,
            model_name=profile.model,
            model_revision=profile.revision,
            embedding_version=profile.version,
            dimensions=profile.dimensions,
            preprocessing=profile.preprocessing,
        )
        if mismatch and mismatch not in ("dimensions", "missing"):
            values[mismatch] = "different"
        if mismatch == "dimensions":
            values["dimensions"] = 384
        if mismatch != "missing":
            db.add(
                ChunkEmbedding(
                    chunk_id=chunk.id,
                    **values,
                    embedding=[1.0] + [0.0] * (values["dimensions"] - 1),
                )
            )
        db.commit()
        try:
            needs, reason, _ = evaluate_document_ingestion(db, doc)
            assert (needs, reason) == (gap_result if mismatch else (False, "already_up_to_date"))
            # Compatibility with a changed pinned profile is also checked without replacing stored vectors.
            if mismatch is None:
                monkeypatch.setattr(
                    "backend.app.ingestion.incremental.get_profile",
                    lambda key: replace(profile, revision="new-approved-revision"),
                )
                assert evaluate_document_ingestion(db, doc)[:2] == gap_result
                assert (
                    db.query(ChunkEmbedding)
                    .filter_by(chunk_id=chunk.id)
                    .one()
                    .model_revision
                    == profile.revision
                )
        finally:
            db.delete(doc)
            db.commit()


def test_real_bge_retrieval_retains_profile_filters_tenant_filters_and_cache(
    monkeypatch,
):
    from backend.app.services.retrieval_service import RetrievalService

    profile = get_profile("bge_m3")
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", profile.key)
    monkeypatch.setattr(settings, "INCLUDE_SELF_AUTHORED_DOCS", False)
    vector = [1.0] + [0.0] * (profile.dimensions - 1)
    monkeypatch.setattr(
        embedding_service, "embed_profile_batch", lambda *a, **kw: [vector]
    )
    group = "pytest-bge-" + uuid.uuid4().hex
    with SessionLocal() as db:
        documents = []
        try:
            for label, groups, tier in [
                ("public", [group], "official_sap"),
                ("private", [group + "-private"], "official_sap"),
                ("self", [group], "self_authored"),
            ]:
                doc = Document(
                    filename=f"{group}-{label}.pdf",
                    title="Synthetic BGE test",
                    file_hash=uuid.uuid4().hex * 2,
                    allowed_groups=groups,
                    source_tier=tier,
                )
                db.add(doc)
                db.flush()
                documents.append(doc)
                chunk = DocumentChunk(
                    document_id=doc.id,
                    document_name=doc.filename,
                    chunk_index=0,
                    page_number=1,
                    chunk_text="Convergent Invoicing billable item classes",
                    embedding=[1.0] + [0.0] * 383,
                    embedding_model=embedding_service.embedding_model,
                    embedding_version=embedding_service.embedding_version,
                )
                db.add(chunk)
                db.flush()
                db.add(
                    ChunkEmbedding(
                        chunk_id=chunk.id,
                        embedding_key=profile.key,
                        model_name=profile.model,
                        model_revision=profile.revision,
                        embedding_version=profile.version,
                        dimensions=profile.dimensions,
                        preprocessing=profile.preprocessing,
                        embedding=vector,
                    )
                )
            db.commit()
            service = RetrievalService()

            def search(allowed):
                return service.hybrid_search(
                    db,
                    "billable item classes",
                    top_k=5,
                    allowed_groups=frozenset({allowed}),
                )

            first = search(group)
            assert {r["document_id"] for r in first} == {documents[0].id}
            assert first[0]["vector_score"] > 0
            assert (
                search(group) == first
                and service.get_last_metrics()["cache_hit"] is True
            )
            assert {r["document_id"] for r in search(group + "-private")} == {
                documents[1].id
            }
        finally:
            db.rollback()
            for doc in documents:
                db.delete(doc)
            db.commit()
