"""Model lifecycle regressions; real cached weights are explicit offline opt-ins."""
import json
import importlib
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from backend.app.services import embedding_model_loader as loader
from backend.app.services.embedding_profiles import PROFILES
from backend.app.services.embedding_service import EmbeddingService

service_module = importlib.import_module("backend.app.services.embedding_service")


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch):
    monkeypatch.setattr(loader, "_runtimes", {})


@pytest.fixture
def snapshot(tmp_path):
    modules = [{"path": "", "type": "sentence_transformers.models.Transformer"},
               {"path": "1_Pooling", "type": "sentence_transformers.models.Pooling"},
               {"path": "2_Normalize", "type": "sentence_transformers.models.Normalize"}]
    (tmp_path / "modules.json").write_text(json.dumps(modules))
    (tmp_path / "1_Pooling").mkdir()
    for name in ("config.json", "tokenizer_config.json", "tokenizer.json", "1_Pooling/config.json"):
        (tmp_path / name).write_text("{}")
    (tmp_path / "pytorch_model.bin").write_bytes(b"synthetic test artifact, never deserialized")
    return tmp_path


@pytest.fixture
def hub(monkeypatch, snapshot):
    state = SimpleNamespace(downloads=[], constructions=[], cached=str(snapshot / "modules.json"))

    def download(repo, **kwargs):
        state.downloads.append((repo, kwargs))
        return str(snapshot)

    def construct(path, **kwargs):
        state.constructions.append((path, kwargs))
        return object()

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
        constants=SimpleNamespace(HF_HUB_OFFLINE=False), snapshot_download=download,
        try_to_load_from_cache=lambda *a, **k: state.cached,
    ))
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=construct))
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)
    return state


def test_cached_pinned_snapshot_never_downloads_optional_normalize(snapshot, hub):
    profile = PROFILES["bge_m3"]
    model = loader.load_sentence_transformer(profile.model, revision=profile.revision, device="cpu")
    assert model is not None
    assert not (snapshot / "2_Normalize").exists()
    assert hub.downloads == []
    assert hub.constructions == [(str(snapshot), dict(revision=profile.revision, device="cpu", local_files_only=True))]


def test_uncached_snapshot_downloads_once_then_constructs_locally(hub):
    hub.cached = None
    profile = PROFILES["bge_m3"]
    loader.load_sentence_transformer(profile.model, revision=profile.revision)
    assert len(hub.downloads) == 1
    assert hub.downloads[0][1]["revision"] == profile.revision
    assert hub.constructions[0][1]["local_files_only"] is True


@pytest.mark.parametrize("missing", ["modules.json", "pytorch_model.bin", "tokenizer_config.json", "1_Pooling/config.json"])
def test_incomplete_snapshot_is_not_published_and_remote_can_repair(snapshot, hub, missing, monkeypatch):
    path = snapshot / missing
    data = path.read_bytes()
    path.unlink()

    def repair(repo, **kwargs):
        hub.downloads.append((repo, kwargs))
        path.write_bytes(data)
        return str(snapshot)

    monkeypatch.setattr(sys.modules["huggingface_hub"], "snapshot_download", repair)
    loader.load_sentence_transformer("BAAI/bge-m3", revision=PROFILES["bge_m3"].revision)
    assert len(hub.downloads) == len(hub.constructions) == 1


@pytest.mark.parametrize("offline", ["setting", "hub", "transformers"])
def test_missing_files_fail_closed_without_network_when_offline(hub, monkeypatch, offline):
    hub.cached = None
    if offline == "hub":
        sys.modules["huggingface_hub"].constants.HF_HUB_OFFLINE = True
    if offline == "transformers":
        monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    with pytest.raises(loader.MissingModelFiles):
        loader.load_sentence_transformer("BAAI/bge-m3", allow_remote=offline != "setting")
    assert hub.downloads == hub.constructions == []


def test_explicit_local_directory_is_never_repaired_from_hub(snapshot, hub):
    (snapshot / "pytorch_model.bin").unlink()
    with pytest.raises(loader.MissingModelFiles):
        loader.load_sentence_transformer(str(snapshot))
    assert hub.downloads == hub.constructions == []


def test_corrupt_configuration_does_not_trigger_download(snapshot, hub):
    (snapshot / "modules.json").write_text("{bad json")
    with pytest.raises(ValueError):
        loader.load_sentence_transformer("BAAI/bge-m3")
    assert hub.downloads == hub.constructions == []


def test_deserialization_failure_does_not_trigger_download(hub, monkeypatch):
    def fail(*a, **k):
        raise OSError("corrupt weights")
    monkeypatch.setattr(sys.modules["sentence_transformers"], "SentenceTransformer", fail)
    with pytest.raises(OSError, match="corrupt weights"):
        loader.load_sentence_transformer("BAAI/bge-m3")
    assert hub.downloads == []


def test_sharded_weights_require_every_referenced_file(snapshot):
    (snapshot / "pytorch_model.bin").unlink()
    (snapshot / "model.safetensors.index.json").write_text(json.dumps({"weight_map": {"a": "part1.safetensors"}}))
    with pytest.raises(loader.MissingModelFiles):
        loader.validate_snapshot(snapshot)
    (snapshot / "part1.safetensors").write_bytes(b"synthetic")
    loader.validate_snapshot(snapshot)


def test_manifest_path_cannot_escape_snapshot(snapshot):
    (snapshot / "modules.json").write_text(json.dumps([{"path": "../outside", "type": "Pooling"}]))
    with pytest.raises(ValueError, match="escapes"):
        loader.validate_snapshot(snapshot)


def test_sharded_hub_cache_symlinks_to_blobs_are_valid(snapshot, tmp_path):
    (snapshot / "pytorch_model.bin").unlink()
    (snapshot / "model.safetensors.index.json").write_text(json.dumps({"weight_map": {"a": "part1.safetensors"}}))
    blob = tmp_path.parent / f"{tmp_path.name}-blob"
    blob.write_bytes(b"synthetic cached shard")
    try:
        (snapshot / "part1.safetensors").symlink_to(blob)
    except OSError:
        pytest.skip("host does not permit file symlinks")
    loader.validate_snapshot(snapshot)


def test_concurrent_cold_chat_and_ingestion_share_one_profile_encoder(monkeypatch):
    calls, active, peak = [], 0, 0
    gate = threading.Barrier(8)
    guard = threading.Lock()

    class Encoder:
        def encode(self, texts, **kwargs):
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
            time.sleep(.005)
            with guard:
                active -= 1
            return np.ones((len(texts), 1024), dtype=np.float32)

    def construct(*a, **kw):
        calls.append(kw)
        time.sleep(.02)
        return Encoder()

    monkeypatch.setattr(service_module, "load_sentence_transformer", construct)

    def request(i):
        gate.wait(timeout=5)
        return EmbeddingService().embed_profile_batch("bge_m3", [f"billable item {i}"], query=bool(i % 2))

    with ThreadPoolExecutor(max_workers=8) as pool:
        vectors = list(pool.map(request, range(8)))
    assert len(calls) == peak == 1
    assert all(np.linalg.norm(v[0]) == pytest.approx(1) for v in vectors)
    assert calls[0]["revision"] == PROFILES["bge_m3"].revision


def test_concurrent_legacy_services_share_one_encoder_and_retry_failed_load(monkeypatch):
    calls = []

    def construct(self):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("temporary load failure")
        time.sleep(.01)
        return ("st", object())

    monkeypatch.setattr(EmbeddingService, "_load_model", construct)
    with pytest.raises(RuntimeError):
        EmbeddingService()._get_model()
    with ThreadPoolExecutor(max_workers=8) as pool:
        models = list(pool.map(lambda _: EmbeddingService()._get_model(), range(8)))
    assert len(calls) == 2
    assert all(model is models[0] for model in models)


def test_profile_identity_includes_revision_and_preprocessing(monkeypatch):
    calls = []
    monkeypatch.setattr(service_module, "load_sentence_transformer", lambda *a, **k: calls.append(k) or SimpleNamespace())
    first = EmbeddingService()._get_profile_model("bge_m3")[1]
    for changes in ({"revision": "different"}, {"preprocessing": "different"}):
        monkeypatch.setitem(PROFILES, "bge_m3", replace(PROFILES["bge_m3"], **changes))
        assert EmbeddingService()._get_profile_model("bge_m3")[1] is not first
    assert len(calls) == 3


def test_child_process_registry_does_not_reuse_parent_models():
    key = ("test",)
    parent = loader.load_once(key, object)
    loader._reset_after_fork()
    assert loader.load_once(key, object) is not parent


def test_startup_repeated_and_concurrent_answer_requests_reuse_profile(fx, monkeypatch, cached_encoder_check):
    from fastapi.testclient import TestClient
    from backend.app.config import settings
    from backend.app.main import app
    from backend.app.api import rag
    from backend.app.services.retrieval_service import RetrievalService
    from backend.tests.org_helpers import headers_for

    calls = []
    retrieval = RetrievalService()

    class Encoder:
        def __init__(self, dimensions):
            self.dimensions = dimensions

        def encode(self, texts, **kwargs):
            shape = (self.dimensions,) if isinstance(texts, str) else (len(texts), self.dimensions)
            return np.ones(shape, dtype=np.float32)

    def construct(*a, **kw):
        calls.append(a[0])
        return loader.load_sentence_transformer(*a, **kw) if cached_encoder_check else Encoder(
            1024 if a[0] == PROFILES["bge_m3"].model else settings.EMBEDDING_DIM,
        )

    def answer(db, query, **kwargs):
        vectors, _ = retrieval._get_query_vectors("bge_m3", [query])
        assert len(vectors[0]) == 1024
        return {"answer": "SAP BRIM uses Convergent Invoicing.", "source_type": "knowledge_base",
                "grounding_score": .9, "citations": [], "web_sources": [], "images": [],
                "follow_up_questions": [], "verification_status": "verified"}

    def stream(db, query, **kwargs):
        result = answer(db, query, **kwargs)
        yield {"type": "token", "content": result["answer"]}
        yield {"type": "done", **result}

    monkeypatch.setattr(service_module, "load_sentence_transformer", construct)
    monkeypatch.setattr(rag.rag_service, "process_query", answer)
    monkeypatch.setattr(rag.rag_service, "stream_query", stream)
    user = fx.user()
    headers = headers_for(user.id)
    concurrent_headers = [headers_for(fx.user().id) for _ in range(4)]
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert calls == []
        for path in ("/api/rag/query", "/api/rag/query/stream"):
            for _ in range(3):
                response = client.post(path, headers=headers, json={"query": "How does SAP BRIM invoice?"})
                assert response.status_code == 200, response.text

        chat = client.post("/api/chats", headers=headers, json={"title": "Encoder lifecycle check"})
        assert chat.status_code == 201
        chat_id = chat.json()["id"]
        for i, suffix in enumerate(("", "", "/stream", "/stream")):
            response = client.post(f"/api/chats/{chat_id}/messages{suffix}", headers=headers,
                                   json={"content": f"Explain Convergent Invoicing integration with FI-CA for billing scenario {i}.",
                                         "mode": "scholar"})
            assert response.status_code == 200, response.text

        def request(i):
            return client.post("/api/rag/query", headers=concurrent_headers[i],
                               json={"query": f"How does SAP BRIM invoice scenario {i}?"}).status_code
        with ThreadPoolExecutor(max_workers=4) as pool:
            assert list(pool.map(request, range(4))) == [200] * 4
    assert calls.count(PROFILES["bge_m3"].model) == 1
    assert calls.count(settings.EMBEDDING_MODEL) == 1
    assert len(calls) == 2
