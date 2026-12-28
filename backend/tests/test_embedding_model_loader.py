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
    # About sharing one load and one encoder: the interactive callers wait for the load here instead of
    # degrading (the cold load imports torch, which can outlast the default interactive wait).
    from backend.app.config import settings
    monkeypatch.setattr(settings, "EMBEDDING_LOAD_WAIT_SECONDS", 60)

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



# ---- cold start: a model that is still loading never holds a caller ------------------------------------------------

class _SlowLoad:
    """A model load that blocks until released (a cold start can take minutes), counting its calls."""

    def __init__(self, model=None):
        self.release = threading.Event()
        self.started = threading.Event()
        self.calls = 0
        self.model = model if model is not None else object()

    def __call__(self):
        self.calls += 1
        self.started.set()
        assert self.release.wait(10)
        return self.model


class _FakeEncoder:
    def __init__(self, dim):
        self.dim = dim

    def encode(self, texts, **_kw):
        return np.ones((len(texts), self.dim), dtype=np.float32)


def test_load_runs_once_in_the_background_and_waiters_give_up_after_their_wait():
    key, load = ("cold",), _SlowLoad()
    try:
        for _ in range(2):
            started = time.perf_counter()
            with pytest.raises(loader.ModelStillLoading) as raised:
                loader.load_once(key, load, wait_timeout=0.1)
            assert time.perf_counter() - started < 2
        from backend.app.services.embedding_scheduler import EmbeddingUnavailable
        assert isinstance(raised.value, EmbeddingUnavailable)  # callers' existing degraded paths apply
        # The model's inference lock is free while it loads: nothing queues behind a load.
        assert loader.model_runtime(key).lock.acquire(timeout=0.1)
        loader.model_runtime(key).lock.release()
    finally:
        load.release.set()
    assert loader.load_once(key, load, wait_timeout=5) is load.model
    assert loader.load_once(key, load, wait_timeout=0) is load.model
    assert load.calls == 1


def test_load_failure_reaches_the_waiting_caller_and_stays_retryable():
    def broken():
        raise ValueError("snapshot missing")

    with pytest.raises(ValueError, match="snapshot missing"):
        loader.load_once(("retry",), broken, wait_timeout=5)
    model = object()
    assert loader.load_once(("retry",), lambda: model, wait_timeout=5) is model


@pytest.fixture
def cold_service(monkeypatch):
    """The base model is loading (the startup preload) and does not finish until released."""
    from backend.app.config import settings
    monkeypatch.setattr(settings, "EMBEDDING_LOAD_WAIT_SECONDS", 0.2)
    service = EmbeddingService()
    load = _SlowLoad(("st", _FakeEncoder(service.embedding_dim)))
    monkeypatch.setattr(service, "_load_model", load)
    preload = threading.Thread(target=service.warm_up, daemon=True)
    preload.start()
    assert load.started.wait(5)
    yield service, load, preload
    load.release.set()
    preload.join(5)


def test_interactive_embedding_does_not_wait_for_the_startup_preload(cold_service, monkeypatch):
    from backend.app.services import conversation_memory_service as memory_module

    service, load, preload = cold_service
    monkeypatch.setattr(memory_module, "embedding_service", service)
    started = time.perf_counter()
    with pytest.raises(loader.ModelStillLoading):
        service.embed_text("What is convergent charging?")
    # The chat endpoint's call: the message is saved without an embedding instead of waiting.
    assert memory_module.conversation_memory_service.embed_message_content("What is convergent charging?") is None
    assert time.perf_counter() - started < 3
    assert load.calls == 1  # the preload's load is shared, never started twice

    load.release.set()
    preload.join(5)
    assert len(service.embed_text("What is convergent charging?")) == service.embedding_dim


def test_bulk_embedding_and_the_preload_wait_for_a_slow_load(cold_service, monkeypatch):
    from backend.app.config import settings
    service, load, preload = cold_service
    monkeypatch.setattr(settings, "EMBEDDING_BULK_TIMEOUT_SECONDS", 10)
    threading.Timer(0.6, load.release.set).start()  # longer than the interactive wait
    assert len(service.embed_batch(["chunk one", "chunk two"])) == 2
    preload.join(5)
    assert service.warm_up()["base"] == "ready"


def test_chat_retrieval_is_lexical_only_while_the_model_loads():
    from backend.app.services.retrieval_service import RetrievalService

    retrieval = RetrievalService()

    def still_loading(*_a):
        raise loader.ModelStillLoading("loading")

    retrieval._get_query_vectors = still_loading
    assert retrieval._query_vectors_or_fallback("minilm", ["billing"]) == (None, 0)

    def broken(*_a):
        raise RuntimeError("model files missing")

    retrieval._get_query_vectors = broken
    with pytest.raises(RuntimeError):  # a genuine failure still fails loudly outside a fallback scope
        retrieval._query_vectors_or_fallback("minilm", ["billing"])


def test_cross_encoder_keeps_the_order_until_its_model_has_loaded(monkeypatch):
    from backend.app.config import settings
    from backend.app.services.rag_stages import cross_encoder

    class Model:
        def predict(self, pairs):
            return [float(i) for i in range(len(pairs))]

    load = _SlowLoad(Model())
    monkeypatch.setattr(settings, "EMBEDDING_LOAD_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(cross_encoder, "_model", None)
    monkeypatch.setattr(cross_encoder, "_loading", None)
    monkeypatch.setattr(cross_encoder, "_load_failed", False)
    monkeypatch.setattr(cross_encoder, "_load", load)
    ranked = [{"chunk_text": "a"}, {"chunk_text": "b"}]
    try:
        started = time.perf_counter()
        assert cross_encoder.reorder("q", ranked) is None  # current order kept, not a failure
        assert time.perf_counter() - started < 2 and cross_encoder._load_failed is False
    finally:
        load.release.set()
    for _ in range(50):
        if cross_encoder._model is not None:
            break
        time.sleep(0.05)
    assert [c["chunk_text"] for c in cross_encoder.reorder("q", ranked)] == ["b", "a"]
    assert load.calls == 1


def test_chat_request_returns_while_the_startup_preload_is_still_loading(fx, monkeypatch, cold_service):
    """Regression: the chat endpoint embedded the question while the startup preload was importing the model
    (minutes on a cold start) and waited for it, so no response was sent and the browser reported "The server
    stopped responding". It now answers at once and saves the question without an embedding."""
    from fastapi.responses import StreamingResponse
    from fastapi.testclient import TestClient
    from backend.app.api import messages
    from backend.app.database import SessionLocal
    from backend.app.main import app
    from backend.app.models import Message
    from backend.app.services import conversation_memory_service as memory_module
    from backend.tests.org_helpers import headers_for

    service, load, _preload = cold_service
    monkeypatch.setattr(memory_module, "embedding_service", service)
    monkeypatch.setattr(messages, "handle_streaming_response", lambda *a, **k: StreamingResponse(
        iter(['data: {"type":"done"}\n\n']), media_type="text/event-stream"))
    headers = headers_for(fx.user().id)
    with TestClient(app) as client:
        chat_id = client.post("/api/chats", json={}, headers=headers).json()["id"]
        started = time.perf_counter()
        response = client.post(f"/api/chats/{chat_id}/messages/stream", headers=headers,
                               json={"content": "What is convergent charging in SAP BRIM?", "mode": "scholar"})
        elapsed = time.perf_counter() - started
    assert response.status_code == 200 and elapsed < 5
    assert not load.release.is_set()  # answered while the model was still loading
    with SessionLocal() as db:
        saved = db.query(Message).filter(Message.chat_id == chat_id, Message.role == "user").one()
        assert saved.embedding is None


# ---- startup order --------------------------------------------------------------------------------------------------

def test_background_services_start_after_startup_work_in_order():
    from backend.app.services import readiness

    done, started = threading.Event(), []
    readiness.start_after_startup_work(
        [("worker", lambda: started.append("worker")), ("monitor", lambda: started.append("monitor"))],
        done.is_set, max_delay=10)
    time.sleep(0.8)
    assert started == []  # still waiting for the preload / index warm-up
    done.set()
    for _ in range(40):
        if len(started) == 2:
            break
        time.sleep(0.05)
    assert started == ["worker", "monitor"]


def test_background_services_start_after_the_max_delay_and_not_after_shutdown():
    from backend.app.services import readiness

    started = []
    readiness.start_after_startup_work([("worker", lambda: started.append("worker"))], lambda: False, max_delay=0.3)
    for _ in range(40):
        if started:
            break
        time.sleep(0.05)
    assert started == ["worker"]  # a stuck preload never keeps background work from starting

    late = []
    readiness.start_after_startup_work([("worker", lambda: late.append("worker"))], lambda: False, max_delay=5)
    readiness.cancel_deferred_startup()
    time.sleep(0.8)
    assert late == []


def test_a_service_that_fails_to_start_does_not_stop_the_next(caplog):
    from backend.app.services import readiness

    started = []

    def broken():
        raise RuntimeError("no database")

    readiness.start_after_startup_work([("worker", broken), ("monitor", lambda: started.append("monitor"))],
                                       lambda: True, max_delay=5)
    for _ in range(40):
        if started:
            break
        time.sleep(0.05)
    assert started == ["monitor"]


def test_model_preload_starts_after_the_index_warm_up(monkeypatch):
    """Measured on the dev host: run together, the model import took 231 s and the index warm-up 214 s instead of
    33 s and 94 s, and questions waited for the index past the browser's 120 s limit."""
    from backend.app.config import settings
    from backend.app.services import readiness
    from backend.app.services.retrieval_service import retrieval_service

    warming = threading.Event()
    warming.set()
    order = []
    monkeypatch.setattr(settings, "RETRIEVAL_CACHE_WARMUP", True)
    monkeypatch.setattr(settings, "STARTUP_BACKGROUND_MAX_DELAY_SECONDS", 10)
    monkeypatch.setattr(retrieval_service, "warm_up_running", warming.is_set)
    monkeypatch.setattr(service_module.embedding_service, "warm_up", lambda: order.append("models") or {"base": "ready"})
    monkeypatch.setattr(readiness, "_preload_state", {"started": False, "finished": False, "outcome": {}})

    readiness.start_model_preload()
    time.sleep(0.8)
    assert order == [] and not readiness.preload_settled()
    order.append("index")
    warming.clear()
    for _ in range(40):
        if readiness.preload_settled():
            break
        time.sleep(0.05)
    assert order == ["index", "models"] and readiness.preload_settled()


def test_model_preload_does_not_wait_past_the_max_delay(monkeypatch):
    from backend.app.config import settings
    from backend.app.services import readiness
    from backend.app.services.retrieval_service import retrieval_service

    monkeypatch.setattr(settings, "RETRIEVAL_CACHE_WARMUP", True)
    monkeypatch.setattr(settings, "STARTUP_BACKGROUND_MAX_DELAY_SECONDS", 0.3)
    monkeypatch.setattr(retrieval_service, "warm_up_running", lambda: True)  # a warm-up that never ends
    started = time.perf_counter()
    readiness._wait_for_index_warm_up()
    assert time.perf_counter() - started < 2


def test_warm_up_running_follows_the_scheduled_warm_up(monkeypatch):
    from backend.app.services.retrieval_service import RetrievalService

    retrieval = RetrievalService()
    release = threading.Event()
    monkeypatch.setattr(retrieval, "warm_cache", lambda: release.wait(5))
    assert retrieval.warm_up_running() is False
    retrieval.schedule_warm_up(delay=0.0)
    assert retrieval.warm_up_running() is True
    release.set()
    for _ in range(40):
        if not retrieval.warm_up_running():
            break
        time.sleep(0.05)
    assert retrieval.warm_up_running() is False
