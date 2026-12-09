"""RAG_DENSE_BACKEND=pgvector_exact / pgvector_hnsw against the isolated PostgreSQL test database.

Synthetic documents with seeded random vectors; every result is compared with the in-memory backend, which
stays the reference implementation. Access control must hold even if the SQL filter were removed.
"""
import uuid
import zlib

import numpy as np
import pytest
from sqlalchemy import text

from backend.app.config import settings
from backend.app.database import SessionLocal, engine as app_engine
from backend.app.models.chunk import DocumentChunk
from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.models.document import Document
from backend.app.services import dense_backends
from backend.app.services.embedding_profiles import get_profile
from backend.app.services.embedding_service import embedding_service
from backend.app.services.retrieval_service import RetrievalService

WORDS = ["billable", "item", "invoicing", "dunning", "payment", "lot", "contract", "account", "revenue",
         "reversal", "installment", "plan", "monitor", "transfer", "raw", "data"]
CHUNKS_PER_DOC = 50


def _unit(rng, dim):
    """A unit vector near a shared topic direction.

    Real embeddings of one corpus are positively correlated; independent random vectors are not, and give about
    half the chunks a negative cosine. The retrieval score clips those to 0, so memory and pgvector would then
    break the resulting ties differently (both orders are correct) and the parity comparison would be noise.
    """
    topic = np.random.default_rng(dim).standard_normal(dim)
    noise = rng.standard_normal(dim)
    v = 0.8 * topic / np.linalg.norm(topic) + 0.6 * noise / np.linalg.norm(noise)
    return (v / np.linalg.norm(v)).astype(np.float32)


@pytest.fixture
def corpus(monkeypatch):
    """Three documents (group A, group B, self-authored in A) x 50 chunks, both vector spaces filled."""
    rng = np.random.default_rng(20261209)
    profile = get_profile("bge_m3")
    tag = uuid.uuid4().hex[:10]
    groups = {"a": f"pgv-a-{tag}", "b": f"pgv-b-{tag}"}
    ids = {}
    with SessionLocal() as db:
        docs = []
        for label, group, tier in (("a", groups["a"], "official_sap"), ("b", groups["b"], "official_sap"),
                                   ("self", groups["a"], "self_authored")):
            doc = Document(filename=f"pgv-{label}-{tag}.pdf", title="pgvector test", file_hash=uuid.uuid4().hex * 2,
                           allowed_groups=[group], source_tier=tier, status="completed")
            db.add(doc)
            db.flush()
            docs.append(doc)
            ids[label] = doc.id
            for i in range(CHUNKS_PER_DOC):
                words = rng.choice(WORDS, size=12)
                chunk = DocumentChunk(
                    document_id=doc.id, document_name=doc.filename, chunk_index=i, page_number=1 + i // 5,
                    chunk_text=" ".join(words) + f" FKKBIX{i:02d}",
                    embedding=_unit(rng, 384).tolist(),
                    embedding_model=embedding_service.embedding_model,
                    embedding_version=embedding_service.embedding_version)
                db.add(chunk)
                db.flush()
                db.add(ChunkEmbedding(
                    chunk_id=chunk.id, embedding_key=profile.key, model_name=profile.model,
                    model_revision=profile.revision, embedding_version=profile.version,
                    dimensions=profile.dimensions, preprocessing=profile.preprocessing,
                    embedding=_unit(rng, profile.dimensions).tolist()))
        db.commit()

    def query_vector(dim, query):
        local = np.random.default_rng(zlib.crc32(query.encode()))
        return _unit(local, dim).tolist()

    monkeypatch.setattr(embedding_service, "embed_profile_batch",
                        lambda key, texts, **kw: [query_vector(get_profile(key).dimensions, t) for t in texts])
    monkeypatch.setattr(embedding_service, "embed_text", lambda t: query_vector(384, t))
    monkeypatch.setattr(embedding_service, "embed_batch", lambda texts, **kw: [query_vector(384, t) for t in texts])
    monkeypatch.setattr(settings, "RETRIEVAL_CACHE_WARMUP", False)
    monkeypatch.setattr(settings, "INCLUDE_SELF_AUTHORED_DOCS", False)
    monkeypatch.setattr(settings, "RAG_PGVECTOR_CANDIDATES", 60)  # < chunks, so the fill path is exercised
    yield {"groups": groups, "doc_ids": ids}
    with SessionLocal() as db:
        for doc in db.query(Document).filter(Document.id.in_(list(ids.values()))).all():
            db.delete(doc)
        db.commit()


QUERIES = ["billable item invoicing", "dunning payment lot", "revenue contract monitor FKKBIX07",
           "transfer raw data", "installment plan reversal"]


def _run(monkeypatch, backend, profile_key, allowed, query, **kwargs):
    monkeypatch.setattr(settings, "RAG_DENSE_BACKEND", backend)
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", profile_key)
    service = RetrievalService()
    with SessionLocal() as db:
        return service, service.hybrid_search(db, query, top_k=10, allowed_groups=allowed, **kwargs)


def _signature(results):
    return [(r["chunk_id"], round(r["score"], 4), round(r["vector_score"], 4)) for r in results]


@pytest.mark.parametrize("profile_key", ["bge_m3", "minilm"])
@pytest.mark.parametrize("backend", [dense_backends.PGVECTOR_EXACT, dense_backends.PGVECTOR_HNSW])
def test_database_backends_return_the_memory_backend_results(monkeypatch, corpus, backend, profile_key):
    allowed = frozenset({corpus["groups"]["a"], corpus["groups"]["b"]})
    for query in QUERIES:
        _, reference = _run(monkeypatch, "memory", profile_key, allowed, query)
        service, candidate = _run(monkeypatch, backend, profile_key, allowed, query)
        assert reference, query
        assert _signature(candidate) == _signature(reference), (backend, profile_key, query)
    # No profile vectors are held in memory by a database backend.
    if profile_key == "bge_m3":
        assert service._profile_caches["bge_m3"][1].shape == (service._profile_caches["bge_m3"][1].shape[0], 0)
    assert service._cache_matrix.shape[1] == 0


@pytest.mark.parametrize("backend", [dense_backends.PGVECTOR_EXACT, dense_backends.PGVECTOR_HNSW])
def test_access_filters_apply_in_sql_and_again_in_memory(monkeypatch, corpus, backend):
    a, b = corpus["groups"]["a"], corpus["groups"]["b"]
    _, only_a = _run(monkeypatch, backend, "bge_m3", frozenset({a}), "billable item invoicing")
    assert only_a and {r["document_id"] for r in only_a} == {corpus["doc_ids"]["a"]}  # self-authored excluded
    _, nothing = _run(monkeypatch, backend, "bge_m3", frozenset(), "billable item invoicing")
    assert nothing == []

    # Even if the SQL access filter were lost, the in-memory eligibility mask still decides.
    monkeypatch.setattr(dense_backends, "_filters", lambda allowed, document_filter, params: "")
    _, still_a = _run(monkeypatch, backend, "bge_m3", frozenset({a}), "billable item invoicing")
    assert {r["document_id"] for r in still_a} == {corpus["doc_ids"]["a"]}
    assert b not in {g for r in still_a for g in [r["document_id"]] if g == corpus["doc_ids"]["b"]}


def test_document_filter_and_self_authored_are_pushed_down(monkeypatch, corpus):
    with SessionLocal() as db:
        name = db.get(Document, corpus["doc_ids"]["b"]).filename
        vector = np.asarray(embedding_service.embed_profile_batch("bge_m3", ["x"])[0], dtype=np.float32)
        rows = dense_backends.nearest(db, "bge_m3", vector, limit=500, allowed_groups=None, document_filter=name,
                                      exact=True)
        assert len(rows) == CHUNKS_PER_DOC
        monkeypatch.setattr(settings, "INCLUDE_SELF_AUTHORED_DOCS", False)
        group_a = dense_backends.nearest(db, "bge_m3", vector, limit=500,
                                         allowed_groups=frozenset({corpus["groups"]["a"]}), exact=True)
        assert len(group_a) == CHUNKS_PER_DOC  # the self-authored document in group A is excluded
        sims = [s for _, s in group_a]
        assert sims == sorted(sims, reverse=True)


def test_hnsw_session_settings_do_not_leak_into_the_request_transaction(monkeypatch, corpus):
    monkeypatch.setattr(settings, "RAG_DENSE_BACKEND", dense_backends.PGVECTOR_HNSW)
    with SessionLocal() as db:
        before = db.execute(text("SHOW hnsw.ef_search")).scalar()
        vector = np.asarray(embedding_service.embed_profile_batch("bge_m3", ["x"])[0], dtype=np.float32)
        assert dense_backends.nearest(db, "bge_m3", vector, limit=20)
        assert db.execute(text("SHOW hnsw.ef_search")).scalar() == before
        assert db.execute(text("SHOW hnsw.iterative_scan")).scalar() == "off"


def test_partial_hnsw_index_is_used_by_the_hnsw_query(monkeypatch, corpus):
    engine = app_engine.execution_options(isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.exec_driver_sql(dense_backends.create_index_sql("bge_m3"))
    try:
        with SessionLocal() as db:
            assert dense_backends.index_status(db, "bge_m3")["valid"] is True
            profile = get_profile("bge_m3")
            source, expr, params = dense_backends._source(profile)
            params["q"] = dense_backends._vector_literal(np.ones(profile.dimensions, np.float32))
            conn = db.connection()
            # A 150-row table is cheaper to scan and sort; disable both so the plan shows whether the index *can*
            # serve the query (expression and partial predicate match).
            conn.exec_driver_sql("SET LOCAL enable_seqscan = off")
            conn.exec_driver_sql("SET LOCAL enable_sort = off")
            plan = "\n".join(r[0] for r in conn.execute(text(
                f"EXPLAIN SELECT dc.id {source} ORDER BY {expr} <=> CAST(:q AS vector(1024)) LIMIT 10"), params))
            assert dense_backends.index_name("bge_m3") in plan
            exact_plan = "\n".join(r[0] for r in conn.execute(text(
                f"EXPLAIN SELECT dc.id {source} ORDER BY ({expr} <=> CAST(:q AS vector(1024))) + 0 LIMIT 10"),
                params))
            assert dense_backends.index_name("bge_m3") not in exact_plan
            db.rollback()
    finally:
        with engine.connect() as conn:
            conn.exec_driver_sql(dense_backends.drop_index_sql("bge_m3"))


def test_switching_backend_rebuilds_the_index_shape(monkeypatch, corpus):
    allowed = frozenset({corpus["groups"]["a"]})
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    service = RetrievalService()
    with SessionLocal() as db:
        monkeypatch.setattr(settings, "RAG_DENSE_BACKEND", "memory")
        service.hybrid_search(db, "billable", top_k=5, allowed_groups=allowed)
        assert service._cache_matrix.shape[1] == 384
        monkeypatch.setattr(settings, "RAG_DENSE_BACKEND", dense_backends.PGVECTOR_EXACT)
        service._query_result_cache.clear()
        service.hybrid_search(db, "billable", top_k=5, allowed_groups=allowed)
        assert service._cache_matrix.shape[1] == 0


def test_readiness_requires_a_valid_hnsw_index(monkeypatch, corpus):
    from backend.app.services import readiness

    monkeypatch.setattr(settings, "RAG_DENSE_BACKEND", dense_backends.PGVECTOR_HNSW)
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "bge_m3")
    monkeypatch.setattr(readiness, "_dense_index_cache", {})
    with SessionLocal() as db:
        _, checks = readiness.readiness_report(db)
    assert checks["dense_index"] is False


def test_profile_keys_are_checked_before_reaching_sql():
    with pytest.raises(ValueError):
        dense_backends.index_name("bge_m3'; DROP TABLE documents; --")
    with pytest.raises(ValueError):
        dense_backends.create_index_sql("minilm")
