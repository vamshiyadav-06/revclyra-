"""Tests for Phase 2 embedding batch configuration, CPU thread tuning, and cross-platform resource monitoring."""

import numpy as np

from backend.app.config import settings
from backend.app.ingestion import executor, resources
from backend.app.ingestion.worker import IngestionWorker
from backend.app.services.embedding_service import EmbeddingService


def test_cross_platform_cpu_and_resource_snapshot(monkeypatch):
    snap = resources.resource_snapshot()
    assert snap["logical_cores"] >= 1
    assert snap["physical_cores"] >= 1
    assert snap["available_memory_mb"] is not None and snap["available_memory_mb"] > 0
    assert snap["system_cpu_utilization"] is not None and snap["system_cpu_utilization"] >= 0.0
    assert snap["process_cpu_utilization"] is not None and snap["process_cpu_utilization"] >= 0.0
    assert snap["cpu_load_per_core"] is not None


def test_throttle_reason_and_slot_zero_anti_starvation(monkeypatch):
    monkeypatch.setattr(resources, "available_memory_mb", lambda: 100.0)
    monkeypatch.setattr(settings, "INGESTION_MIN_FREE_MEMORY_MB", 512)
    assert resources.throttle_reason(embedded=True) == resources.LOW_MEMORY

    worker = IngestionWorker(mode="external", concurrency=2)
    assert worker._resource_block(0) is None
    assert worker._resource_block(1) == resources.LOW_MEMORY

    monkeypatch.setattr(resources, "available_memory_mb", lambda: 4096.0)
    monkeypatch.setattr(resources, "cpu_load_per_core", lambda: 0.99)
    monkeypatch.setattr(settings, "INGESTION_MAX_CPU_LOAD", 0.9)
    assert resources.throttle_reason(embedded=False) == resources.HIGH_CPU
    assert worker._resource_block(0) is None
    assert worker._resource_block(1) == resources.HIGH_CPU


def test_embed_batch_vectorized_norm_matches_legacy_within_tolerance(monkeypatch):
    svc = EmbeddingService()
    rng = np.random.default_rng(42)
    raw = rng.normal(size=(5, svc.embedding_dim)).astype(np.float32)

    class FakeModel:
        # A real encoder is a function of each text; bulk work may be encoded in scheduler slices.
        def encode(self, texts, batch_size=32, convert_to_numpy=True, show_progress_bar=False):
            return raw[["abcde".index(t) for t in texts]]

    monkeypatch.setattr(svc, "_get_model", lambda **_: ("st", FakeModel()))

    monkeypatch.setattr(settings, "INGESTION_PHASE2_BATCH_OPT_ENABLED", True)
    monkeypatch.setattr(settings, "EMBEDDING_INTERNAL_BATCH_SIZE", 16)
    opt_vecs = svc.embed_batch(["a", "b", "c", "d", "e"])

    monkeypatch.setattr(settings, "INGESTION_PHASE2_BATCH_OPT_ENABLED", False)
    leg_vecs = svc.embed_batch(["a", "b", "c", "d", "e"])

    assert len(opt_vecs) == len(leg_vecs) == 5
    for v1, v2 in zip(opt_vecs, leg_vecs):
        assert len(v1) == svc.embedding_dim
        assert abs(np.linalg.norm(v1) - 1.0) < 1e-5
        assert np.allclose(v1, v2, atol=1e-6)


def test_executor_batch_size_respects_feature_flag(monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_PHASE2_BATCH_OPT_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_EMBED_BATCH_SIZE", 128)
    assert executor._embed_batch_size() == 128

    monkeypatch.setattr(settings, "INGESTION_PHASE2_BATCH_OPT_ENABLED", False)
    assert executor._embed_batch_size() == executor.EMBED_BATCH_SIZE


def test_configure_worker_torch_threads_respects_mode_and_flag(monkeypatch):
    import torch

    monkeypatch.setattr(settings, "INGESTION_PHASE2_BATCH_OPT_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_TORCH_THREADS", 0)
    monkeypatch.setattr(resources, "effective_cpu_cores", lambda logical=True: 8)
    orig = torch.get_num_threads()
    try:
        assert EmbeddingService.configure_worker_torch_threads("embedded") == 6
        assert torch.get_num_threads() == 6
        assert EmbeddingService.configure_worker_torch_threads("external") == 8
        assert torch.get_num_threads() == 8
        monkeypatch.setattr(settings, "INGESTION_TORCH_THREADS", 4)
        assert EmbeddingService.configure_worker_torch_threads("embedded") == 4
        assert torch.get_num_threads() == 4
        monkeypatch.setattr(settings, "INGESTION_PHASE2_BATCH_OPT_ENABLED", False)
        assert EmbeddingService.configure_worker_torch_threads("external") is None
    finally:
        torch.set_num_threads(orig)


def test_psutil_cpu_rollback_restores_none_on_windows(monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_USE_PSUTIL_CPU", False)
    monkeypatch.delattr(resources.os, "getloadavg", raising=False)
    assert resources.cpu_load_per_core() is None


def test_legacy_run_ingestion_pipeline_with_phase2_flags(tmp_path, monkeypatch):
    import uuid
    from backend.app.database import SessionLocal
    from backend.app.ingestion.ingest import run_ingestion
    from backend.app.models.chunk import DocumentChunk
    from backend.app.models.document import Document
    from backend.app.services.embedding_service import embedding_service

    monkeypatch.setattr(settings, "DOCUMENTS_DIR", tmp_path)
    monkeypatch.setattr(settings, "INGESTION_PHASE2_BATCH_OPT_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_EMBED_BATCH_SIZE", 128)
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")

    unique = uuid.uuid4().hex[:8]
    fname = f"legacy_phase2_{unique}.md"
    (tmp_path / fname).write_text(
        f"# 1.1 SAP BRIM FI-CA {unique}\n\n"
        "Transaction FKKINV_MON posts billable items into DFKKOP for convergent invoicing.\n" * 4,
        encoding="utf-8",
    )
    dim = settings.EMBEDDING_DIM
    monkeypatch.setattr(embedding_service, "embed_batch", lambda texts: [[1.0] + [0.0] * (dim - 1) for _ in texts])

    with SessionLocal() as db:
        try:
            res = run_ingestion(db)
            assert any(r["filename"] == fname and r["status"] == "ingested" and r["chunks"] >= 1 for r in res)
        finally:
            doc = db.query(Document).filter(Document.filename == fname).first()
            if doc:
                db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).delete(synchronize_session=False)
                db.delete(doc)
                db.commit()
