"""Embedding production hardening: identity, integrity, scheduling, readiness, lazy features, backfill."""
import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from backend.app.config import settings
from backend.app.services import embedding_model_loader as loader
from backend.app.services.embedding_profiles import (
    PROFILES, canonical_model_id, get_profile, manifest_path, model_aliases, profile_for_model, same_model,
)
from backend.app.services.embedding_scheduler import (
    BULK, INTERACTIVE, EmbeddingOverloaded, EmbeddingTimeout, EmbeddingUnavailable, InferenceScheduler,
    SchedulerConfig,
)


# ----------------------------------------------------------------------------- identity (audit H-3, M-1)

@pytest.mark.parametrize("spelling", [
    "all-MiniLM-L6-v2", "sentence-transformers/all-MiniLM-L6-v2", " all-minilm-l6-v2 ",
    "SENTENCE-TRANSFORMERS/ALL-MINILM-L6-V2",
])
def test_minilm_spellings_are_one_canonical_identity(spelling):
    assert canonical_model_id(spelling) == "sentence-transformers/all-MiniLM-L6-v2"
    assert same_model(spelling, "all-MiniLM-L6-v2")
    assert profile_for_model(spelling) is PROFILES["minilm"]


def test_aliases_cover_every_stored_spelling_and_other_models_stay_distinct():
    aliases = model_aliases("all-MiniLM-L6-v2")
    assert aliases[0] == "sentence-transformers/all-MiniLM-L6-v2"
    assert "all-MiniLM-L6-v2" in aliases
    assert not same_model("all-MiniLM-L6-v2", "BAAI/bge-m3")
    assert not same_model("all-MiniLM-L6-v2", "all-MiniLM-L12-v2")
    assert not same_model("", "")
    assert canonical_model_id("BAAI/bge-m3") == "BAAI/bge-m3"


def test_registered_profiles_are_pinned_with_verified_manifests():
    for key in ("minilm", "bge_m3"):
        profile = get_profile(key)
        assert len(profile.revision) == 40 and all(c in "0123456789abcdef" for c in profile.revision)
        manifest = json.loads(manifest_path(profile).read_text(encoding="utf-8"))
        assert manifest["repo"] == profile.model and manifest["revision"] == profile.revision
        assert all(len(entry["sha256"]) == 64 for entry in manifest["files"].values())
    assert PROFILES["minilm"].revision == "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
    assert PROFILES["bge_m3"].revision == "5617a9f61b028005a4858fdac845db406aefb181"
    # Stored sidecar rows are compared on this exact text; it must never change for an existing profile.
    assert PROFILES["bge_m3"].preprocessing == "strip whitespace; dense-only; truncate at 8192 model tokens"


def test_existing_short_form_rows_stay_compatible_in_the_retrieval_index():
    from backend.app.services.retrieval_service import RetrievalService
    from backend.app.services.embedding_service import embedding_service

    class Chunk:
        def __init__(self, cid, model):
            self.id, self.document_id, self.document_name = cid, "doc", "doc.pdf"
            self.page_number, self.section, self.chunk_text = 1, None, "FP08 reverses documents"
            self.embedding = [1.0] + [0.0] * 383
            self.embedding_model, self.embedding_version = model, embedding_service.embedding_version

    class Query:
        def __init__(self, rows):
            self.rows = rows

        def order_by(self, *_a):
            return self

        def all(self):
            return self.rows

    class Session:
        def query(self, *cols):
            if len(cols) == 1:
                return Query([Chunk("a", "all-MiniLM-L6-v2"), Chunk("b", "sentence-transformers/all-MiniLM-L6-v2"),
                              Chunk("c", "some-other-model")])
            return Query([])

    built = RetrievalService()._build_cache(Session(), (3, None), 0)
    assert [m["embedding_compatible"] for m in built[0]] == [True, True, False]


# ----------------------------------------------------------------------------- integrity (audit M-3)

def _fake_snapshot(tmp_path: Path):
    (tmp_path / "a.json").write_text("{}", encoding="utf-8")
    (tmp_path / "w.bin").write_bytes(b"weights" * 10)
    manifest = {"schema": 1, "files": {
        "a.json": {"size": 2, "sha256": loader._sha256(tmp_path / "a.json")},
        "w.bin": {"size": 70, "sha256": loader._sha256(tmp_path / "w.bin")},
    }}
    return manifest


def test_integrity_detects_missing_corrupted_and_resized_artifacts(tmp_path):
    manifest = _fake_snapshot(tmp_path)
    assert loader.verify_snapshot_integrity(tmp_path, manifest, "full")["status"] == "verified"
    (tmp_path / "w.bin").write_bytes(b"WEIGHTS" * 10)  # same size, different bytes
    with pytest.raises(loader.ModelIntegrityError):
        loader.verify_snapshot_integrity(tmp_path, manifest, "full")
    (tmp_path / "w.bin").write_bytes(b"x")
    with pytest.raises(loader.ModelIntegrityError):
        loader.verify_snapshot_integrity(tmp_path, manifest, "standard")
    (tmp_path / "a.json").unlink()
    with pytest.raises(loader.MissingModelFiles):
        loader.verify_snapshot_integrity(tmp_path, manifest, "standard")
    assert loader.verify_snapshot_integrity(tmp_path, manifest, "off")["status"] == "skipped"


def test_manifest_scoped_download_requests_only_listed_files(tmp_path, monkeypatch):
    import huggingface_hub
    from huggingface_hub import constants

    calls = {}
    monkeypatch.setattr(constants, "HF_HUB_OFFLINE", False)
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)
    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda *a, **k: None)

    def fake_download(repo, **kwargs):
        calls.update(kwargs, repo=repo)
        raise RuntimeError("stop after recording the request")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_download)
    manifest = {"schema": 1, "files": {"modules.json": {}, "pytorch_model.bin": {}}}
    with pytest.raises(RuntimeError, match="stop after"):
        loader.resolve_snapshot("BAAI/bge-m3", revision="5617a9f61b028005a4858fdac845db406aefb181", manifest=manifest)
    assert calls["allow_patterns"] == ["modules.json", "pytorch_model.bin"]
    assert calls["ignore_patterns"] is None


# ----------------------------------------------------------------------------- scheduler (audit H-1)

def _slow_encoder(delay=0.0, dims=4, log=None, gate=None):
    def encode(texts):
        if gate is not None:
            gate.wait(5)
        if log is not None:
            log.append(list(texts))
        time.sleep(delay)
        return np.ones((len(texts), dims), dtype=np.float32)
    return encode


def test_concurrent_queries_are_batched_together():
    log, gate = [], threading.Event()
    sched = InferenceScheduler("t", _slow_encoder(log=log, gate=gate), SchedulerConfig(max_interactive_batch=16))
    results = []
    threads = [threading.Thread(target=lambda i=i: results.append(sched.submit([f"q{i}"]))) for i in range(6)]
    blocker = threading.Thread(target=lambda: sched.submit(["first"]))
    blocker.start()
    time.sleep(0.05)
    for t in threads:
        t.start()
    time.sleep(0.1)
    gate.set()
    blocker.join(5)
    for t in threads:
        t.join(5)
    assert len(results) == 6 and all(r.shape == (1, 4) for r in results)
    # The first call encoded alone; the six queued behind it shared one forward pass.
    assert log[0] == ["first"] and sorted(log[1]) == sorted(f"q{i}" for i in range(6))
    sched.shutdown()


def test_full_queue_rejects_immediately_and_expired_requests_are_never_encoded():
    gate = threading.Event()
    log = []
    sched = InferenceScheduler("t", _slow_encoder(log=log, gate=gate),
                               SchedulerConfig(max_interactive_queue=2, interactive_timeout_s=0.3))
    holder = threading.Thread(target=lambda: pytest.raises(Exception, sched.submit, ["busy"]))
    holder.start()
    time.sleep(0.05)  # worker is now blocked encoding "busy"
    outcomes = []

    def waiter(text):
        try:
            sched.submit([text])
            outcomes.append("ok")
        except EmbeddingTimeout:
            outcomes.append("timeout")

    waiters = [threading.Thread(target=waiter, args=(f"w{i}",)) for i in range(2)]
    for t in waiters:
        t.start()
    time.sleep(0.05)
    with pytest.raises(EmbeddingOverloaded):
        sched.submit(["third"])
    for t in waiters:
        t.join(2)
    assert outcomes == ["timeout", "timeout"]
    gate.set()
    holder.join(2)
    time.sleep(0.1)
    assert all("w0" not in batch and "w1" not in batch for batch in log)
    status = sched.status()
    assert status["counters"]["rejected_interactive"] == 1
    assert status["counters"]["timeouts_interactive"] >= 2
    sched.shutdown()


def test_bulk_work_is_sliced_and_queries_are_served_between_slices():
    log = []
    sched = InferenceScheduler("t", _slow_encoder(delay=0.05, log=log), SchedulerConfig(bulk_slice=2))
    bulk_result = {}
    bulk = threading.Thread(target=lambda: bulk_result.update(v=sched.submit([f"d{i}" for i in range(8)], priority=BULK)))
    bulk.start()
    time.sleep(0.07)
    query = sched.submit(["question"], priority=INTERACTIVE)
    bulk.join(5)
    assert query.shape == (1, 4) and bulk_result["v"].shape == (8, 4)
    position = log.index(["question"])
    assert 0 < position < len(log) - 1  # served before the bulk request finished
    assert all(len(batch) <= 2 for batch in log if batch != ["question"])
    sched.shutdown()


def test_encoder_errors_reach_every_caller_and_shutdown_fails_waiters():
    def broken(texts):
        raise ValueError("boom")
    sched = InferenceScheduler("t", broken, SchedulerConfig())
    with pytest.raises(ValueError, match="boom"):
        sched.submit(["x"])
    assert sched.status()["last_error"] == "ValueError"
    sched.shutdown()
    with pytest.raises(EmbeddingUnavailable):
        sched.submit(["y"])


def test_service_scheduler_preserves_vectors_and_can_be_disabled(monkeypatch):
    from backend.app.services.embedding_service import EmbeddingService, shutdown_embedding_runtimes

    profile = PROFILES["bge_m3"]

    class Model:
        def encode(self, texts, **kwargs):
            assert kwargs["normalize_embeddings"] is True
            rng = np.random.default_rng(len(texts[0]))
            return np.stack([rng.standard_normal(profile.dimensions).astype(np.float32) for _ in texts])

    model = Model()
    service = EmbeddingService()
    monkeypatch.setattr(service, "_get_profile_model", lambda key, **_: (profile, model))
    scheduled = service.embed_profile_batch("bge_m3", ["abc", "abcdef"], query=True)
    monkeypatch.setattr(settings, "EMBEDDING_SCHEDULER_ENABLED", False)
    direct = service.embed_profile_batch("bge_m3", ["abc", "abcdef"], query=True)
    assert np.allclose(scheduled, direct)
    shutdown_embedding_runtimes()


# ----------------------------------------------------------------------------- readiness (audit M-4)

def test_embedding_configuration_errors_are_actionable(monkeypatch):
    from backend.app.services.readiness import embedding_settings_errors

    assert embedding_settings_errors() == []
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "bge_m4")
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_RUNTIME", "fastembed")
    errors = " ".join(embedding_settings_errors())
    assert "bge_m4" in errors and "fastembed" in errors
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "bge_small_en_v1_5")
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_RUNTIME", "onnx_fp32")
    assert "not validated" in " ".join(embedding_settings_errors())


def test_models_ready_reads_state_without_loading(monkeypatch):
    from backend.app.services import embedding_service as module

    service = module.EmbeddingService()
    monkeypatch.setattr(module, "_status", {})
    monkeypatch.setattr(service, "_get_model", lambda **_: pytest.fail("readiness must not load a model"))
    ready, states = service.models_ready()
    assert ready is False and states == {"base": "not_loaded"}
    module._status[service._model_key()] = {"state": "ready"}
    assert service.models_ready() == (True, {"base": "ready"})
    module._status[service._model_key()] = {"state": "failed", "error": "MissingModelFiles: x"}
    assert service.models_ready()[0] is False


def test_readiness_endpoint_reports_not_ready_until_models_load(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app.services import embedding_service as module

    monkeypatch.setattr(settings, "EMBEDDING_PRELOAD", True)
    monkeypatch.setattr(module, "_status", {})
    monkeypatch.setattr("backend.app.services.readiness.start_model_preload", lambda: None)
    monkeypatch.setattr("backend.app.main.start_model_preload", lambda: None)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        response = client.get("/health/ready")
        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "not_ready" and body["checks"]["embedding_models"] is False
        assert body["checks"]["database"] is True and body["checks"]["schema"] is True
        assert set(body) == {"status", "checks"}  # no model names, counts or versions for anonymous callers
        for _label, key in module.embedding_service.required_models():
            module._status[key] = {"state": "ready"}
        response = client.get("/health/ready")
        assert response.status_code == 200 and response.json()["status"] == "ready"


# ----------------------------------------------------------------------------- relevance gate (audit M-6)

def test_relevance_gate_is_lazy_and_never_uses_zero_anchors(monkeypatch):
    import importlib
    gate_module = importlib.import_module("backend.app.retrieval.brim_relevance_gate")

    calls = []

    def failing_batch(texts, **_kw):
        calls.append(len(texts))
        raise RuntimeError("model missing")

    monkeypatch.setattr(gate_module.embedding_service, "embed_batch", failing_batch)
    gate = gate_module.BRIMRelevanceGate()
    assert calls == []  # constructing (importing) the gate loads no model
    assert gate.status()["anchors"] == "not_loaded"
    with pytest.raises(gate_module.AnchorEmbeddingsUnavailable):
        gate.compute_anchor_similarity("Convergent Invoicing billable items")
    assert gate.status()["anchors"] == "failed"
    with pytest.raises(gate_module.AnchorEmbeddingsUnavailable):
        gate.evaluate_chunk("SAP Convergent Invoicing table DFKK_VT_I stores rating parameters.")


def test_cross_encoder_status_is_observable(monkeypatch):
    from backend.app.services.rag_stages import cross_encoder

    monkeypatch.setattr(settings, "CROSS_ENCODER_RERANK_ENABLED", False)
    assert cross_encoder.status()["state"] == "disabled"
    monkeypatch.setattr(settings, "CROSS_ENCODER_RERANK_ENABLED", True)
    monkeypatch.setattr(cross_encoder, "_model", None)
    monkeypatch.setattr(cross_encoder, "_load_failed", True)
    assert cross_encoder.status()["state"] == "failed"


# ----------------------------------------------------------------------------- processing signature (M-2, H-3)

def _pre_upgrade_signature(model: str, profile: str) -> str:
    """current_processing_signature() as it was before this change (raw model string + ep=)."""
    import hashlib
    parts = [f"ext={getattr(settings, 'INGESTION_EXTRACTION_VERSION', '1')}",
             f"cs={getattr(settings, 'INGESTION_CHUNK_SIZE', 1200)}",
             f"co={getattr(settings, 'INGESTION_CHUNK_OVERLAP', 200)}",
             f"em={model}", f"ev={settings.EMBEDDING_VERSION}", f"ep={profile}"]
    if getattr(settings, "INGESTION_TOKEN_AWARE_CHUNKING_ENABLED", False):
        parts.append(f"ta=1:{getattr(settings, 'INGESTION_TOKEN_CHUNK_TARGET', 230)}:"
                     f"{getattr(settings, 'INGESTION_TOKEN_CHUNK_OVERLAP', 35)}:"
                     f"{getattr(settings, 'INGESTION_TOKEN_MAX_CONTENT', 254)}")
    return f"p3:{hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()[:16]}"


@pytest.mark.parametrize("stored_model", ["all-MiniLM-L6-v2", "sentence-transformers/all-MiniLM-L6-v2"])
@pytest.mark.parametrize("stored_profile", ["minilm", "bge_m3"])
def test_documents_processed_before_the_upgrade_are_not_reprocessed(monkeypatch, stored_model, stored_profile):
    from backend.app.ingestion import incremental

    monkeypatch.setattr(incremental.embedding_service, "embedding_model", "sentence-transformers/all-MiniLM-L6-v2")
    accepted = incremental.accepted_processing_signatures()
    assert _pre_upgrade_signature(stored_model, stored_profile) in accepted
    # The dense profile is no longer part of the current signature (a profile switch never re-ingests).
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "bge_m3")
    with_bge = incremental.current_processing_signature()
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    assert incremental.current_processing_signature() == with_bge


def test_a_real_processing_change_is_still_detected(monkeypatch):
    from backend.app.ingestion import incremental

    before = incremental.current_processing_signature()
    stored_legacy = _pre_upgrade_signature("all-MiniLM-L6-v2", "minilm")  # written with the old chunk size
    monkeypatch.setattr(settings, "INGESTION_CHUNK_SIZE", 900)
    assert incremental.current_processing_signature() != before
    assert stored_legacy not in incremental.accepted_processing_signatures()


# ----------------------------------------------------------------------------- degraded retrieval (M-7)

def test_lexical_fallback_retries_once_then_records_the_degradation(monkeypatch):
    from backend.app.services import retrieval_service as module
    from backend.app.services.embedding_scheduler import EmbeddingOverloaded

    service = module.RetrievalService()
    calls = []

    def flaky(profile_key, queries):
        calls.append(queries)
        raise EmbeddingOverloaded("busy")

    monkeypatch.setattr(service, "_get_query_vectors", flaky)
    monkeypatch.setattr(module.time, "sleep", lambda _s: None)
    with pytest.raises(EmbeddingOverloaded):  # outside a fallback scope the error reaches the caller
        service._query_vectors_or_fallback("bge_m3", ["q"])
    assert len(calls) == 1

    calls.clear()
    before = module.degraded_retrieval_counts().get("EmbeddingOverloaded", 0)
    with module.lexical_fallback_on_embedding_error() as tracker:
        vectors, hits = service._query_vectors_or_fallback("bge_m3", ["q"])
    assert (vectors, hits) == (None, 0)
    assert len(calls) == 2  # one retry for a transient overload
    assert tracker.degraded and tracker.mode == "lexical_only"
    assert tracker.to_dict()["failure_types"] == ["EmbeddingOverloaded"]
    assert module.degraded_retrieval_counts()["EmbeddingOverloaded"] == before + 1


def test_lexical_fallback_recovers_when_the_retry_succeeds(monkeypatch):
    from backend.app.services import retrieval_service as module
    from backend.app.services.embedding_scheduler import EmbeddingTimeout

    service = module.RetrievalService()
    outcomes = [EmbeddingTimeout("slow"), ([np.ones(4, np.float32)], 0)]

    def sometimes(profile_key, queries):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(service, "_get_query_vectors", sometimes)
    monkeypatch.setattr(module.time, "sleep", lambda _s: None)
    with module.lexical_fallback_on_embedding_error() as tracker:
        vectors, _ = service._query_vectors_or_fallback("bge_m3", ["q"])
    assert vectors is not None and not tracker.degraded and tracker.mode == "hybrid"


def test_rfp_section_built_from_keyword_search_only_is_flagged(monkeypatch):
    from types import SimpleNamespace
    from backend.app.services import rfp_generation_service as generation
    from backend.app.services import retrieval_service as module
    from backend.app.services.embedding_scheduler import EmbeddingUnavailable

    def failing(profile_key, queries):
        raise EmbeddingUnavailable("model not loaded")

    monkeypatch.setattr(module.retrieval_service, "_get_query_vectors", failing)
    monkeypatch.setattr(module.time, "sleep", lambda _s: None)

    def rag(_db, query, **kwargs):  # retrieval inside the section's fallback scope
        module.retrieval_service._query_vectors_or_fallback("bge_m3", [query])
        return {"answer": "", "citations": [], "web_sources": [], "verification_status": "unverified"}

    monkeypatch.setattr(generation.rag_service, "process_query", rag)
    section = {"id": "topic_billing", "title": "Billing", "purpose": "Billing requirements.",
               "generation_instructions": "Draft.", "requirement_ids": [], "technical": True,
               "retrieval_query": "SAP BRIM convergent invoicing billing"}
    result = generation._run_section(None, SimpleNamespace(), "chat-1", {"requirements": {}}, section)
    assert result["retrieval_mode"]["mode"] == "lexical_only"
    assert any(f["claim"] == "Retrieval mode" for f in result["verification_failures"])


# ----------------------------------------------------------------------------- ONNX artefact checks

def _onnx_dir(tmp_path, profile, **overrides):
    from backend.app.services.embedding_model_loader import manifest_sha256

    directory = tmp_path / f"{profile.key}@{profile.revision}"
    directory.mkdir()
    (directory / "model.onnx").write_bytes(b"not-a-real-graph")
    manifest = {"schema": 1, "kind": "onnx_export", "profile": profile.key, "model": profile.model,
                "revision": profile.revision, "pooling": profile.pooling, "dimensions": profile.dimensions,
                "precision": "fp32", "max_length": profile.max_length, "model_file": "model.onnx",
                "pad_token": "<pad>", "source_manifest_sha256": manifest_sha256(manifest_path(profile)),
                "files": {"model.onnx": {"size": 16, "sha256": loader._sha256(directory / "model.onnx")}}}
    manifest.update(overrides)
    (directory / "onnx_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory


@pytest.mark.parametrize("field, value", [
    ("revision", "0" * 40), ("pooling", "mean"), ("dimensions", 768), ("precision", "int8"),
    ("source_manifest_sha256", "f" * 64),
])
def test_onnx_artifact_for_other_weights_or_settings_is_refused(tmp_path, field, value):
    from backend.app.services.embedding_runtime import OnnxSentenceEncoder

    profile = get_profile("bge_m3")
    with pytest.raises(loader.ModelIntegrityError):
        OnnxSentenceEncoder(_onnx_dir(tmp_path, profile, **{field: value}), profile)


def test_onnx_artifact_that_was_modified_or_is_missing_is_refused(tmp_path):
    from backend.app.services.embedding_runtime import OnnxSentenceEncoder

    profile = get_profile("bge_m3")
    directory = _onnx_dir(tmp_path, profile)
    (directory / "model.onnx").write_bytes(b"tampered-graph!!")  # same size, different bytes
    with pytest.raises(loader.ModelIntegrityError):
        OnnxSentenceEncoder(directory, profile, integrity_mode="standard")
    with pytest.raises(loader.MissingModelFiles):
        OnnxSentenceEncoder(tmp_path / "absent", profile)


def test_onnx_runtime_needs_a_configured_artifact_directory():
    from backend.app.services.embedding_runtime import load_encoder

    with pytest.raises(loader.MissingModelFiles):
        load_encoder(get_profile("bge_m3"), "onnx_fp32", allow_remote=False, integrity_mode="standard", onnx_dir="")


def test_profile_models_use_their_own_smaller_bulk_slice(monkeypatch):
    # 2026-12-24 audit: BGE-M3 bulk work shared MiniLM's slice of 4 texts, so a chat question queued behind
    # ingestion waited for four BGE-M3 encodings (query p95 8.4 s measured; 3.3 s with a slice of 1).
    from backend.app.services.embedding_service import _scheduler_config

    monkeypatch.setattr(settings, "EMBEDDING_BULK_SLICE", 4)
    monkeypatch.setattr(settings, "EMBEDDING_PROFILE_BULK_SLICE", 1)
    assert _scheduler_config().bulk_slice == 4
    assert _scheduler_config(profile=True).bulk_slice == 1
    monkeypatch.setattr(settings, "EMBEDDING_PROFILE_BULK_SLICE", 0)
    assert _scheduler_config(profile=True).bulk_slice == 1  # never below one text


def test_the_profile_scheduler_is_built_with_the_profile_slice(monkeypatch):
    from backend.app.services import embedding_service as module

    built = []

    class FakeScheduler:
        def __init__(self, name, encode, config):
            built.append((name, config.bulk_slice))

        def shutdown(self, timeout=0.5):
            pass

    monkeypatch.setattr(module, "InferenceScheduler", FakeScheduler)
    monkeypatch.setattr(module, "_schedulers", {})
    monkeypatch.setattr(settings, "EMBEDDING_SCHEDULER_ENABLED", True)
    monkeypatch.setattr(settings, "EMBEDDING_BULK_SLICE", 4)
    monkeypatch.setattr(settings, "EMBEDDING_PROFILE_BULK_SLICE", 1)
    profile = get_profile("bge_m3")
    service = module.EmbeddingService.__new__(module.EmbeddingService)
    service._scheduler(("base", "torch"), object(), lambda texts: texts)
    service._scheduler(("profile", profile, "torch"), object(), lambda texts: texts)
    assert [slice_ for _, slice_ in built] == [4, 1]
