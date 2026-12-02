"""Phase 4 tests: safe embedding cache, tenant isolation, bulk DB insertion, and rollback."""

import math
import threading
import uuid
from pathlib import Path

import pytest

from backend.app.config import settings
from backend.app.database import NUL_REPLACEMENT, SessionLocal
from backend.app.ingestion import executor, task_queue as tq
from backend.app.ingestion.embedding_cache import (
    EmbeddingCache,
    build_embed_cache_context,
    embedding_cache,
    make_cache_key,
)
from backend.app.ingestion.ingest import run_ingestion
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.models.ingestion import IngestionJob, IngestionStagedChunk, IngestionTask
from backend.app.services import knowledge_classification_worker as kcw
from backend.app.services.document_service import document_service
from backend.app.services.embedding_service import embedding_service

fitz = pytest.importorskip("fitz")


def _make_pdf(path: Path, pages: int = 4, prefix: str = "FKKINV_MON") -> Path:
    doc = fitz.open()
    for i in range(1, pages + 1):
        page = doc.new_page()
        page.insert_text(
            (40, 60),
            f"1.{i} SAP BRIM Convergent Invoicing\n"
            f"Transaction {prefix} page {i} DFKKINVDOC_H. "
            + ("Convergent invoicing groups billable items by contract account. " * 6),
            fontsize=8,
        )
    doc.save(str(path))
    doc.close()
    return path


def test_embedding_cache_hits_misses_invalidation_and_tenant_isolation(monkeypatch):
    cache = EmbeddingCache()
    dim = settings.EMBEDDING_DIM
    vec_a = [1.0] + [0.0] * (dim - 1)

    ctx_a = build_embed_cache_context(allowed_groups=["group_a"], profile_key="minilm")
    ctx_b = build_embed_cache_context(allowed_groups=["group_b"], profile_key="minilm")

    k_a = make_cache_key(ctx_a, "SAP BRIM FKKINV_MON")
    cache.store_batch([k_a], [vec_a], dim)

    # Exact hit in group_a
    hits, misses, _ = cache.lookup_batch(["SAP BRIM FKKINV_MON", "New chunk"], ctx_a)
    assert list(hits.keys()) == [0] and misses == [1]

    # Tenant isolation: group_b MUST miss
    hits_b, misses_b, _ = cache.lookup_batch(["SAP BRIM FKKINV_MON"], ctx_b)
    assert hits_b == {} and misses_b == [0]

    # Model/version incompatibility MUST miss
    monkeypatch.setattr(embedding_service, "embedding_version", "999")
    ctx_v2 = build_embed_cache_context(allowed_groups=["group_a"], profile_key="minilm")
    hits_v2, misses_v2, _ = cache.lookup_batch(["SAP BRIM FKKINV_MON"], ctx_v2)
    assert hits_v2 == {} and misses_v2 == [0]

    # Invalid vector (NaN / wrong dim) evicted safely
    k_bad_dim = make_cache_key(ctx_a, "bad_dim")
    k_nan = make_cache_key(ctx_a, "nan_vec")
    with cache._lock:
        cache._entries[k_bad_dim] = [1.0, 2.0]
        cache._entries[k_nan] = [math.nan] + [0.0] * (dim - 1)
    h_bad, m_bad, _ = cache.lookup_batch(["bad_dim", "nan_vec"], ctx_a)
    assert h_bad == {} and m_bad == [0, 1]
    assert cache.stats()["invalid_evictions"] == 2

    # LRU bound respected
    monkeypatch.setattr(settings, "INGESTION_EMBED_CACHE_MAX_ENTRIES", 2)
    cache.clear()
    for i in range(4):
        cache.store_batch([make_cache_key(ctx_a, f"txt-{i}")], [vec_a], dim)
    assert cache.stats()["entries"] == 2


def test_concurrent_duplicate_embedding_inputs_and_cache_fallback(monkeypatch):
    embedding_cache.clear()
    monkeypatch.setattr(settings, "INGESTION_EMBED_CACHE_ENABLED", True)
    dim = settings.EMBEDDING_DIM
    calls = {"count": 0}
    lock = threading.Lock()

    def counting_embed(texts):
        with lock:
            calls["count"] += len(texts)
        return [[1.0] + [0.0] * (dim - 1) for _ in texts]

    monkeypatch.setattr(embedding_service, "embed_batch", counting_embed)

    # Simultaneous threads requesting identical inputs
    barrier = threading.Barrier(2)
    out = []

    def run_embed():
        barrier.wait(timeout=5)
        res = executor._embed_with_cache(["Repeated SAP BRIM chunk", "Repeated SAP BRIM chunk"], allowed_groups=["all"])
        out.append(res)

    t1 = threading.Thread(target=run_embed)
    t2 = threading.Thread(target=run_embed)
    t1.start(); t2.start(); t1.join(); t2.join()
    assert len(out) == 2 and len(out[0]) == 2 and len(out[1]) == 2
    # Only 1 unique embedding should have been computed across both threads + intra-batch dup!
    assert calls["count"] == 1

    # Cache failure falls back cleanly to normal _embed
    monkeypatch.setattr(embedding_cache, "lookup_batch", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("cache err")))
    res_fb = executor._embed_with_cache(["Fallback text"], allowed_groups=["all"])
    assert len(res_fb) == 1 and len(res_fb[0]) == dim


def test_bulk_insert_nul_sanitization_rollback_and_partial_reuse(tmp_path, monkeypatch):
    embedding_cache.clear()
    monkeypatch.setattr(settings, "DOCUMENTS_DIR", tmp_path)
    monkeypatch.setattr(settings, "INGESTION_EMBED_CACHE_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_PHASE4_BULK_INSERT_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_DB_BULK_BATCH_SIZE", 2)
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    monkeypatch.setattr(kcw.classification_worker, "enqueue", lambda doc_id: True)

    dim = settings.EMBEDDING_DIM
    embed_calls = {"texts": 0}

    def counting_embed(texts):
        embed_calls["texts"] += len(texts)
        return [[1.0] + [0.0] * (dim - 1) for _ in texts]

    monkeypatch.setattr(embedding_service, "embed_batch", counting_embed)

    unique = uuid.uuid4().hex[:8]
    fname = f"p4_bulk_{unique}.md"
    md_path = tmp_path / fname
    md_path.write_text(
        "# 1.1 Section One\n\n" + ("SAP BRIM FKKINV_MON\x00 test content. " * 4)
        + "\n\n# 1.2 Section Two\n\n" + ("SAP BRIM DFKKOP unchanged content. " * 4),
        encoding="utf-8",
    )

    with SessionLocal() as db:
        try:
            # 1. First ingestion via legacy run_ingestion (bulk insert + NUL sanitization)
            res1 = run_ingestion(db)
            assert any(r["filename"] == fname and r["status"] == "ingested" for r in res1)
            doc = db.query(Document).filter(Document.filename == fname).one()
            chunks1 = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).order_by(DocumentChunk.chunk_index).all()
            assert len(chunks1) == 2
            assert NUL_REPLACEMENT in chunks1[0].chunk_text and "\x00" not in chunks1[0].chunk_text
            assert embed_calls["texts"] == 2

            # 2. Modified document: Section One modified, Section Two unchanged -> only 1 miss!
            embedding_cache.clear()
            embed_calls["texts"] = 0
            md_path.write_text(
                "# 1.1 Section One\n\n" + ("SAP BRIM FKKINV_MON updated content. " * 4)
                + "\n\n# 1.2 Section Two\n\n" + ("SAP BRIM DFKKOP unchanged content. " * 4),
                encoding="utf-8",
            )
            res2 = run_ingestion(db)
            assert any(r["filename"] == fname and r["status"] == "ingested" for r in res2)
            assert embed_calls["texts"] == 1  # Section Two reused from seeded DocumentChunk!

            # 3. Rollback flags independently (bulk=False, cache=False)
            monkeypatch.setattr(settings, "INGESTION_PHASE4_BULK_INSERT_ENABLED", False)
            monkeypatch.setattr(settings, "INGESTION_EMBED_CACHE_ENABLED", False)
            embed_calls["texts"] = 0
            res3 = run_ingestion(db, force=True)
            assert any(r["filename"] == fname and r["status"] == "ingested" for r in res3)
            assert embed_calls["texts"] == 2
        finally:
            doc = db.query(Document).filter(Document.filename == fname).first()
            if doc:
                db.query(IngestionStagedChunk).filter(IngestionStagedChunk.document_id == doc.id).delete(synchronize_session=False)
                db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).delete(synchronize_session=False)
                db.query(IngestionTask).filter(IngestionTask.document_id == doc.id).delete(synchronize_session=False)
                db.delete(doc)
                db.commit()

