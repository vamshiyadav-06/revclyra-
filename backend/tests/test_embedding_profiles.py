from types import SimpleNamespace

import numpy as np
import pytest

from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.config import settings
from backend.app.services import embedding_storage
from backend.app.services.embedding_profiles import PROFILES, get_profile
from backend.app.services.embedding_service import EmbeddingService
from backend.app.services.retrieval_service import RetrievalService


class _ProfileQuery:
    def __init__(self, rows):
        self.rows = rows

    def filter(self, *_args):
        return self

    def all(self):
        return self.rows

    def yield_per(self, _size):
        return self

    def __iter__(self):
        return iter(self.rows)


class _ProfileSession:
    def __init__(self, rows):
        self.rows = rows

    def query(self, *_columns):
        return _ProfileQuery(self.rows)


def test_candidate_models_are_pinned_and_dimensioned_separately():
    assert get_profile("bge_m3").dimensions == 1024
    assert get_profile("bge_m3").revision == "5617a9f61b028005a4858fdac845db406aefb181"
    assert get_profile("bge_small_en_v1_5").dimensions == 384
    assert get_profile("bge_small_en_v1_5").revision == "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
    assert ChunkEmbedding.embedding.type.dim is None  # sidecar keeps both candidates out of core vector(384)


def test_profile_loader_pins_revision_and_reuses_models_across_services(monkeypatch):
    calls = []

    class FakeSentenceTransformer:
        def __init__(self, model, revision=None, device=None, **kwargs):
            self.model, self.revision, self.device = model, revision, device
            self.max_seq_length = None
            calls.append(self)

    from backend.app.services import embedding_model_loader as loader
    monkeypatch.setattr(loader, "_runtimes", {})
    import importlib
    monkeypatch.setattr(importlib.import_module("backend.app.services.embedding_service"),
                        "load_sentence_transformer", FakeSentenceTransformer)
    service = EmbeddingService()
    first_profile, first_model = service._get_profile_model("bge_small_en_v1_5")
    second_profile, second_model = service._get_profile_model("bge_m3")

    assert first_model.revision == first_profile.revision
    assert first_model.max_seq_length == first_profile.max_length
    assert second_model.revision == second_profile.revision
    assert EmbeddingService()._get_profile_model("bge_small_en_v1_5")[1] is first_model
    assert service._get_profile_model("bge_m3")[1] is second_model
    assert len(calls) == 2


@pytest.mark.parametrize("profile_key", ["bge_m3", "bge_small_en_v1_5"])
def test_profile_batch_normalizes_and_uses_same_profile_for_query_and_document(monkeypatch, profile_key):
    service = EmbeddingService()
    profile = PROFILES[profile_key]
    observed = []

    class FakeModel:
        def encode(self, texts, **kwargs):
            observed.append((texts, kwargs))
            return np.ones((len(texts), profile.dimensions), dtype=np.float32) * 3

    fake = FakeModel()
    monkeypatch.setattr(service, "_get_profile_model", lambda key, **_: (profile, fake))

    documents = service.embed_profile_batch(profile_key, ["  billable item  "], query=False)
    query = service.embed_profile_batch(profile_key, ["billable item"], query=True)

    assert observed[0][0] == ["billable item"]
    assert observed[1][0] == [profile.query_prefix + "billable item"]
    assert observed[0][1]["normalize_embeddings"] is True
    assert np.linalg.norm(documents[0]) == pytest.approx(1.0)
    assert np.linalg.norm(query[0]) == pytest.approx(1.0)


def test_candidate_retrieval_matrix_is_isolated_from_baseline_and_checks_provenance():
    service = RetrievalService()
    chunk_id = "chunk-1"
    baseline_meta = [{"chunk_id": chunk_id, "embedding_compatible": True, "chunk_text": "Billable item"}]
    matrix = np.ones((1, 384), dtype=np.float32)
    service._get_cache = lambda _db: (baseline_meta, matrix, {}, {}, np.array([2]), 2.0, {})
    profile = PROFILES["bge_m3"]
    vector = [1.0] + [0.0] * (profile.dimensions - 1)
    row = (chunk_id, vector, profile.dimensions, profile.model, profile.revision,
           profile.version, profile.preprocessing)
    cache = service._get_profile_cache(_ProfileSession([row]), "bge_m3")

    assert cache[0][0]["embedding_compatible"] is True
    assert cache[1].shape == (1, 1024)
    assert cache[0] is not baseline_meta
    assert baseline_meta[0]["embedding_compatible"] is True
    assert cache[1][0, 0] == pytest.approx(1.0)


def test_candidate_retrieval_skips_mismatched_revision():
    service = RetrievalService()
    service._get_cache = lambda _db: ([{"chunk_id": "chunk-1", "embedding_compatible": True}],
                                      np.ones((1, 384), dtype=np.float32), {}, {}, np.array([1]), 1.0, {})
    profile = PROFILES["bge_m3"]
    wrong_row = ("chunk-1", [1.0] * 1024, 1024, profile.model, "wrong-revision", profile.version,
                 profile.preprocessing)
    cache = service._get_profile_cache(_ProfileSession([wrong_row]), "bge_m3")
    assert cache[0][0]["embedding_compatible"] is False
    assert cache[1].shape == (1, 1024)
    assert not cache[1].any()


def test_candidate_profile_writes_sidecar_for_new_chunks_but_minilm_does_not(monkeypatch):
    chunk = SimpleNamespace(id="new-chunk", chunk_text="Billable item")
    profile = PROFILES["bge_m3"]
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "bge_m3")
    monkeypatch.setattr(embedding_storage.embedding_service, "embed_profile_batch",
                        lambda key, texts, **kwargs: [[1.0] + [0.0] * 1023])

    rows = embedding_storage.build_active_profile_rows([chunk])
    assert len(rows) == 1
    assert rows[0].chunk_id == chunk.id
    assert rows[0].embedding_key == profile.key
    assert rows[0].model_revision == profile.revision
    assert rows[0].dimensions == 1024

    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    monkeypatch.setattr(embedding_storage.embedding_service, "embed_profile_batch",
                        lambda *_args, **_kwargs: pytest.fail("MiniLM ingestion must not create candidate vectors"))
    assert embedding_storage.build_active_profile_rows([chunk]) == []


class _SignatureQuery:
    def __init__(self, signature):
        self.signature = signature

    def filter(self, *_args):
        return self

    def one(self):
        return self.signature


class _SignatureSession(_ProfileSession):
    """Two-column queries are the sidecar signature (count, newest created_at); others load vectors."""

    def __init__(self, rows, signature):
        super().__init__(rows)
        self.signature = signature
        self.vector_loads = 0

    def query(self, *columns):
        if len(columns) == 2:
            return _SignatureQuery(self.signature)
        self.vector_loads += 1
        return _ProfileQuery(self.rows)


def test_profile_matrix_is_not_reloaded_while_base_index_and_sidecar_rows_are_unchanged(monkeypatch):
    """Revalidation every CACHE_VALIDATION_INTERVAL_SECONDS used to re-read every profile vector."""
    from backend.app.services import retrieval_service as rs_module

    monkeypatch.setattr(rs_module, "CACHE_VALIDATION_INTERVAL_SECONDS", -1.0)  # every call revalidates
    service = RetrievalService()
    profile = PROFILES["bge_m3"]
    base = [{"chunk_id": "chunk-1", "embedding_compatible": True, "chunk_text": "Billable item"}]
    service._cache_chunks = base
    service._get_cache = lambda _db: (service._cache_chunks, np.ones((1, 384), np.float32), {}, {},
                                      np.array([2]), 2.0, {})
    row = ("chunk-1", [1.0] + [0.0] * (profile.dimensions - 1), profile.dimensions, profile.model,
           profile.revision, profile.version, profile.preprocessing)
    db = _SignatureSession([row], (1, "2026-12-09T10:00:00"))

    refreshes = []
    monkeypatch.setattr(service, "schedule_index_refresh", lambda: refreshes.append(1))

    first = service._get_profile_cache(db, "bge_m3")
    second = service._get_profile_cache(db, "bge_m3")
    assert db.vector_loads == 1
    assert second[1] is first[1]

    # Since 2026-12-24 an out-of-date matrix keeps answering and the rebuild runs in the background
    # (schedule_index_refresh -> _get_profile_cache(force=True)), never on the request thread.
    db.signature = (1, "2026-12-09T10:05:00")  # a backfill replaced a row
    third = service._get_profile_cache(db, "bge_m3")
    assert db.vector_loads == 1 and third[1] is first[1] and refreshes == [1]
    rebuilt = service._get_profile_cache(db, "bge_m3", force=True)  # what the background refresh runs
    assert db.vector_loads == 2 and rebuilt[1] is not first[1]

    service._cache_chunks = [dict(base[0])]  # the base index was rebuilt
    service._get_profile_cache(db, "bge_m3")
    assert db.vector_loads == 2 and refreshes == [1, 1]

    service._get_profile_cache(db, "bge_m3", force=True)
    assert db.vector_loads == 3

    service.invalidate_cache(rewarm_delay=0)
    assert service._profile_sources == {}
