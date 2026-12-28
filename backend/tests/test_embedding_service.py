import numpy as np
import pytest
import sys
from types import SimpleNamespace

from backend.app.config import settings
from backend.app.models.message import Message, set_embedding_provenance
from backend.app.services.embedding_service import EmbeddingService
from backend.app.services.embedding_profiles import canonical_model_id


def test_embedding_failure_does_not_generate_hash_vectors(monkeypatch):
    service = EmbeddingService()
    monkeypatch.setattr(service, "_get_model", lambda **_: (_ for _ in ()).throw(RuntimeError("model unavailable")))

    with pytest.raises(RuntimeError, match="model unavailable"):
        service.embed_text("billing document")
    with pytest.raises(RuntimeError, match="model unavailable"):
        service.embed_batch(["billing document"])


def test_installed_fastembed_never_changes_the_runtime(monkeypatch):
    """Audit H-4: installing fastembed (even transitively) must not switch the base model's runtime."""
    seen = []

    class FakeTextEmbedding:
        def __init__(self, model_name):
            seen.append(model_name)

    class FakeST:
        def __init__(self, *args, **kwargs):
            self.args, self.kwargs = args, kwargs
            self.max_seq_length = None

        def encode(self, texts, **_kwargs):
            return np.ones((len(texts), settings.EMBEDDING_DIM), dtype=np.float32) * 2

    import importlib
    from backend.app.services import embedding_model_loader as loader
    monkeypatch.setattr(loader, "_runtimes", {})
    monkeypatch.setitem(sys.modules, "fastembed", SimpleNamespace(TextEmbedding=FakeTextEmbedding))
    monkeypatch.setattr(importlib.import_module("backend.app.services.embedding_service"),
                        "load_sentence_transformer", FakeST)
    service = EmbeddingService()

    tag, model = service._get_model()
    assert tag == "st" and isinstance(model, FakeST)
    assert seen == []
    # The base model loads at its pinned, manifest-verified revision.
    assert model.kwargs["revision"] == "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
    vector = service.embed_text("billing document")
    assert np.linalg.norm(vector) == pytest.approx(1.0)


def test_unknown_runtime_is_refused_not_substituted(monkeypatch):
    from backend.app.services.embedding_runtime import RuntimeNotAllowed, check_runtime
    from backend.app.services.embedding_profiles import get_profile

    with pytest.raises(RuntimeNotAllowed):
        check_runtime(get_profile("minilm"), "fastembed")
    with pytest.raises(RuntimeNotAllowed):
        check_runtime(get_profile("bge_small_en_v1_5"), "onnx_fp32")  # no parity evidence for this profile
    # Validated with measured parity (docs/EMBEDDING_RUNTIME_BENCHMARKS.md); pytorch stays the default.
    check_runtime(get_profile("minilm"), "onnx_fp32")
    check_runtime(get_profile("bge_m3"), "onnx_fp32")
    assert settings.EMBEDDING_RUNTIME == "pytorch" and settings.RAG_DENSE_EMBEDDING_RUNTIME == "pytorch"


def test_message_embeddings_are_stamped_with_configured_provenance():
    message = Message(content="history", role="user", chat_id="chat", embedding=[0.0] * settings.EMBEDDING_DIM)
    set_embedding_provenance(None, None, message)
    assert message.embedding_model == canonical_model_id(settings.EMBEDDING_MODEL)
    assert message.embedding_version == settings.EMBEDDING_VERSION
