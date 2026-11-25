import logging

import pytest

from backend.app.config import settings
from backend.app.services.rag_stages import cross_encoder
from backend.app.services.reranking_service import reranking_service


class FakeModel:
    """Scores a (query, text) pair by the number embedded in the text ('score=N')."""

    def __init__(self):
        self.calls = []

    def predict(self, pairs):
        self.calls.append(list(pairs))
        return [float(text.split("score=")[1]) for _query, text in pairs]


def _candidates(scores_and_ce):
    """Chunks whose vector score is the first number and cross-encoder score the second."""
    return [
        {"chunk_id": f"c{i}", "chunk_text": f"SAP billing text score={ce}", "section": "", "score": vec}
        for i, (vec, ce) in enumerate(scores_and_ce)
    ]


@pytest.fixture(autouse=True)
def _reset_cross_encoder_state(monkeypatch):
    monkeypatch.setattr(cross_encoder, "_model", None, raising=False)
    monkeypatch.setattr(cross_encoder, "_load_failed", False, raising=False)
    monkeypatch.setattr(cross_encoder, "_warned", False, raising=False)


def test_flag_off_order_unchanged(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(cross_encoder, "_load", lambda: fake)
    monkeypatch.setattr(settings, "CROSS_ENCODER_RERANK_ENABLED", False)
    chunks = _candidates([(0.9, 1), (0.8, 5), (0.7, 9)])

    top, top_score, _ = reranking_service.rerank_kb("billing run", chunks, top_n=3, threshold=0.5)

    assert [c["chunk_id"] for c in top] == ["c0", "c1", "c2"]
    assert all("cross_encoder_score" not in c for c in top)
    assert fake.calls == []
    assert top_score == pytest.approx(0.9)


def test_reorders_by_cross_encoder_score_keeping_rerank_scores(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(cross_encoder, "_load", lambda: fake)
    monkeypatch.setattr(settings, "CROSS_ENCODER_RERANK_ENABLED", True)
    chunks = _candidates([(0.9, 1), (0.8, 5), (0.7, 9)])

    monkeypatch.setattr(settings, "CROSS_ENCODER_RERANK_ENABLED", False)
    baseline, base_top, base_ok = reranking_service.rerank_kb("billing run", chunks, top_n=3, threshold=0.5)
    base_scores = {c["chunk_id"]: c["rerank_score"] for c in baseline}

    monkeypatch.setattr(settings, "CROSS_ENCODER_RERANK_ENABLED", True)
    top, top_score, ok = reranking_service.rerank_kb("billing run", chunks, top_n=3, threshold=0.5)

    assert [c["chunk_id"] for c in top] == ["c2", "c1", "c0"]
    assert [c["cross_encoder_score"] for c in top] == [9.0, 5.0, 1.0]
    assert {c["chunk_id"]: c["rerank_score"] for c in top} == base_scores
    assert top_score == base_top
    assert ok == base_ok


def test_only_top_candidates_scored(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(cross_encoder, "_load", lambda: fake)
    monkeypatch.setattr(settings, "CROSS_ENCODER_RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "CROSS_ENCODER_CANDIDATES", 20)
    # Vector scores strictly descending, so ranked order is c0..c29.
    chunks = _candidates([(0.95 - i * 0.01, i) for i in range(30)])

    top, _, _ = reranking_service.rerank_kb("billing run", chunks, top_n=30, threshold=0.5)

    assert len(fake.calls) == 1 and len(fake.calls[0]) == 20
    ids = [c["chunk_id"] for c in top]
    # The first 20 are reordered by cross-encoder score (descending index); the
    # remaining 10 keep their relative order after them.
    assert ids[:20] == [f"c{i}" for i in range(19, -1, -1)]
    assert ids[20:] == [f"c{i}" for i in range(20, 30)]
    assert all("cross_encoder_score" not in c for c in top[20:])


def test_load_failure_falls_back_without_exception(monkeypatch, caplog):
    def boom():
        raise RuntimeError("model files not found for secret query text")

    monkeypatch.setattr(cross_encoder, "_load", boom)
    monkeypatch.setattr(settings, "CROSS_ENCODER_RERANK_ENABLED", True)
    chunks = _candidates([(0.9, 1), (0.8, 5), (0.7, 9)])

    with caplog.at_level(logging.WARNING):
        first, first_score, _ = reranking_service.rerank_kb("secret query text", chunks, top_n=3, threshold=0.5)
        second, _, _ = reranking_service.rerank_kb("secret query text", chunks, top_n=3, threshold=0.5)

    assert [c["chunk_id"] for c in first] == ["c0", "c1", "c2"]
    assert [c["chunk_id"] for c in second] == ["c0", "c1", "c2"]
    assert first_score == pytest.approx(0.9)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "cross" in r.getMessage().lower()]
    assert len(warnings) == 1
    assert "secret query text" not in warnings[0].getMessage()


def test_inference_failure_returns_none(monkeypatch):
    class Broken:
        def predict(self, pairs):
            raise RuntimeError("boom")

    monkeypatch.setattr(cross_encoder, "_load", lambda: Broken())
    assert cross_encoder.reorder("q", _candidates([(0.9, 1)])) is None


def test_too_few_scores_is_an_inference_failure(monkeypatch, caplog):
    """Final review M5: zip(head, scores) would silently drop the chunks without a score. A score count that does
    not match the candidates is an inference failure: None, the old order and every chunk kept, one warning."""
    class TooFewScores:
        def predict(self, pairs):
            return [9.0] * (len(pairs) - 1)

    # A loaded model (the real _load returns it), so the failure is not mistaken for a failed load.
    monkeypatch.setattr(cross_encoder, "_model", TooFewScores())
    monkeypatch.setattr(settings, "CROSS_ENCODER_RERANK_ENABLED", True)
    chunks = _candidates([(0.9, 1), (0.8, 5), (0.7, 9)])

    with caplog.at_level(logging.WARNING):
        top, top_score, _ = reranking_service.rerank_kb("billing run", chunks, top_n=3, threshold=0.5)
        direct = cross_encoder.reorder("billing run", top)

    assert direct is None
    assert [c["chunk_id"] for c in top] == ["c0", "c1", "c2"]
    assert all("cross_encoder_score" not in c for c in top)
    assert top_score == pytest.approx(0.9)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "cross" in r.getMessage().lower()]
    assert len(warnings) == 1


def test_load_is_lazy_singleton_and_local_only(monkeypatch):
    import sys
    import types

    created = []

    class FakeCE:
        def __init__(self, name, **kwargs):
            created.append((name, kwargs))

    fake_mod = types.SimpleNamespace(CrossEncoder=FakeCE)
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_mod)
    monkeypatch.setattr(settings, "CROSS_ENCODER_MODEL", "cross-encoder/test-model")

    first = cross_encoder._load()
    second = cross_encoder._load()

    assert first is second
    assert len(created) == 1
    assert created[0][0] == "cross-encoder/test-model"
    assert created[0][1].get("local_files_only") is True
