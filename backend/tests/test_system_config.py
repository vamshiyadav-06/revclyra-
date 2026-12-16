"""GET /rag-inspect/system-config reports the settings the system actually runs with (admin System page)."""
from types import SimpleNamespace

import pytest

from backend.app.api import rag_inspect
from backend.app.config import settings
from backend.app.services.llm_service import llm_service

ADMIN = SimpleNamespace(email="system-config-admin@example.com")


def _config():
    return rag_inspect.get_system_config(current_user=ADMIN)


def test_retrieval_embedding_reports_the_active_dense_profile(monkeypatch):
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "bge_small_en_v1_5")
    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "all-MiniLM-L6-v2")

    config = _config()

    assert config["retrieval_embedding"] == {
        "profile": "bge_small_en_v1_5", "model": "BAAI/bge-small-en-v1.5", "dimensions": 384,
        "revision": "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a", "runtime": "pytorch",
    }
    # The base model is still reported: chunk, chat-memory and relevance-gate vectors use it.
    assert config["embedding_model"] == "all-MiniLM-L6-v2"


def test_retrieval_embedding_minilm_profile_uses_the_base_model(monkeypatch):
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "base-model-x")
    monkeypatch.setattr(settings, "EMBEDDING_DIM", 512)

    # Reported canonically (a bare name resolves to the sentence-transformers namespace, audit H-3).
    assert _config()["retrieval_embedding"] == {
        "profile": "minilm", "model": "sentence-transformers/base-model-x", "dimensions": 512,
        "revision": None, "runtime": "pytorch"}  # unregistered base model: no pinned revision to report


def test_registered_base_model_reports_its_pinned_revision(monkeypatch):
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "all-MiniLM-L6-v2")

    reported = _config()["retrieval_embedding"]
    assert reported["model"] == "sentence-transformers/all-MiniLM-L6-v2"
    assert reported["revision"] == "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"


def test_unknown_dense_profile_does_not_break_the_page(monkeypatch):
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "no_such_profile")

    assert _config()["retrieval_embedding"] == {"profile": "no_such_profile", "model": None, "dimensions": None}


def test_grounding_threshold_is_the_answer_gate(monkeypatch):
    monkeypatch.setattr(settings, "ANSWER_GROUNDING_THRESHOLD", 0.8)

    assert _config()["grounding_threshold"] == pytest.approx(0.8)


@pytest.fixture
def chain_setup(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "LLM_LAST_RESORT_MODELS", "groq-last")
    monkeypatch.setattr(llm_service, "GROQ_MODELS", ["groq-a", "groq-last", "groq-b"])
    monkeypatch.setattr(llm_service, "GEMINI_MODELS", ["gem-a"])
    monkeypatch.setattr(llm_service, "OPENROUTER_MODELS", ["or-a"])
    monkeypatch.setattr(llm_service, "allowed_providers", {"groq", "gemini"})
    keys = {"groq", "gemini", "openrouter"}
    monkeypatch.setattr(llm_service, "_has_api_key", lambda provider: provider in keys)
    return keys


def test_answer_model_chain_follows_the_generation_order(chain_setup):
    # Preferred provider first, providers outside LLM_ALLOWED_PROVIDERS never, last-resort models in a final pass.
    assert _config()["answer_model_chain"] == [
        {"provider": "gemini", "model": "gem-a", "last_resort": False},
        {"provider": "groq", "model": "groq-a", "last_resort": False},
        {"provider": "groq", "model": "groq-b", "last_resort": False},
        {"provider": "groq", "model": "groq-last", "last_resort": True},
    ]


def test_answer_model_chain_skips_providers_without_a_key(chain_setup):
    chain_setup.discard("gemini")

    assert [step["provider"] for step in _config()["answer_model_chain"]] == ["groq", "groq", "groq"]
