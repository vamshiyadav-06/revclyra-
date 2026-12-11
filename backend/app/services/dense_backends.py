"""Dense-retrieval backends: in-process matrix (default) or PostgreSQL pgvector (exact or HNSW).

RAG_DENSE_BACKEND
  memory          every chunk vector is held in RAM and scored with one matrix product (current behaviour).
  pgvector_exact  PostgreSQL computes exact cosine distances (sequential scan); no profile vectors in RAM.
  pgvector_hnsw   PostgreSQL answers from an HNSW index (approximate; iterative scan keeps filtered queries
                  complete). Needs the profile's index (backend/scripts/manage_dense_index.py).

Only the dense channel changes. BM25, exact identifiers, RRF, calibrated scores, near-duplicate suppression
and every access filter stay in the application. Access control is applied twice: inside the SQL (so the
candidate budget is spent on visible documents only) and again by the in-memory eligibility mask, which is
the authoritative check. Candidates found only by other channels get their exact cosine from a primary-key
lookup (`similarities_for`), so calibrated scores match the memory backend.

See docs/PGVECTOR_RETRIEVAL_MIGRATION.md for measurements, index management and rollback.
"""
from __future__ import annotations

import math
import re
from typing import Dict, FrozenSet, List, Optional, Sequence, Tuple

import numpy as np
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.services.embedding_profiles import EmbeddingProfile, get_profile, model_aliases

MEMORY = "memory"
PGVECTOR_EXACT = "pgvector_exact"
PGVECTOR_HNSW = "pgvector_hnsw"
BACKENDS = (MEMORY, PGVECTOR_EXACT, PGVECTOR_HNSW)
_SAFE_KEY = re.compile(r"^[a-z0-9_]{1,60}$")
MAX_EF_SEARCH = 1000


def dense_backend() -> str:
    value = str(getattr(settings, "RAG_DENSE_BACKEND", MEMORY) or MEMORY).strip().lower()
    return value if value in BACKENDS else MEMORY


def uses_database() -> bool:
    return dense_backend() != MEMORY


def index_name(profile_key: str) -> str:
    if profile_key == "minilm":
        return "ix_document_chunks_embedding_hnsw"  # created by the baseline migration
    return f"ix_chunk_embeddings_{_checked_key(profile_key)}_hnsw"


def _checked_key(profile_key: str) -> str:
    # Profile keys come from the registry; checked anyway because the key is inlined into DDL and into the
    # partial-index predicate (a bind parameter cannot prove a partial index's WHERE clause to the planner).
    if not _SAFE_KEY.match(profile_key):
        raise ValueError(f"Unsafe embedding profile key {profile_key!r}.")
    get_profile(profile_key)
    return profile_key


def create_index_sql(profile_key: str, m: int = 16, ef_construction: int = 64) -> str:
    profile = get_profile(_checked_key(profile_key))
    if profile_key == "minilm":
        raise ValueError("The minilm index is managed by the baseline migration.")
    return (f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {index_name(profile_key)} ON chunk_embeddings "
            f"USING hnsw ((embedding::vector({int(profile.dimensions)})) vector_cosine_ops) "
            f"WITH (m = {int(m)}, ef_construction = {int(ef_construction)}) "
            f"WHERE embedding_key = '{profile_key}'")


def drop_index_sql(profile_key: str) -> str:
    if profile_key == "minilm":
        raise ValueError("The minilm index is managed by the baseline migration.")
    return f"DROP INDEX CONCURRENTLY IF EXISTS {index_name(_checked_key(profile_key))}"


def index_status(db: Session, profile_key: str) -> Dict:
    row = db.execute(text(
        "SELECT i.indisvalid, i.indisready, pg_relation_size(c.oid) FROM pg_class c "
        "JOIN pg_index i ON i.indexrelid = c.oid WHERE c.relname = :name"), {"name": index_name(profile_key)}).first()
    if row is None:
        return {"name": index_name(profile_key), "exists": False, "valid": False}
    return {"name": index_name(profile_key), "exists": True, "valid": bool(row[0] and row[1]),
            "size_bytes": int(row[2])}


def _vector_literal(vector: np.ndarray) -> str:
    values = np.asarray(vector, dtype=np.float32).ravel()
    if not np.isfinite(values).all():
        raise ValueError("Query vector has non-finite components.")
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def _source(profile: EmbeddingProfile) -> Tuple[str, str, Dict]:
    """(FROM/JOIN clause, vector expression, compatibility parameters) for a profile's stored vectors."""
    dim = int(profile.dimensions)
    if profile.key == "minilm":
        params = {"models": list(model_aliases(settings.EMBEDDING_MODEL)),
                  "version": str(settings.EMBEDDING_VERSION)}
        return ("FROM document_chunks dc JOIN documents d ON d.id = dc.document_id "
                "WHERE dc.embedding_model = ANY(:models) AND dc.embedding_version = :version",
                "dc.embedding", params)
    key = _checked_key(profile.key)
    params = {"model": profile.model, "revision": profile.revision, "pversion": profile.version,
              "preprocessing": profile.preprocessing, "dim": dim}
    return (f"FROM chunk_embeddings ce JOIN document_chunks dc ON dc.id = ce.chunk_id "
            f"JOIN documents d ON d.id = dc.document_id "
            f"WHERE ce.embedding_key = '{key}' AND ce.model_name = :model AND ce.model_revision = :revision "
            f"AND ce.embedding_version = :pversion AND ce.preprocessing = :preprocessing AND ce.dimensions = :dim",
            f"ce.embedding::vector({dim})", params)


def _filters(allowed_groups: Optional[FrozenSet[str]], document_filter: Optional[str], params: Dict) -> str:
    clauses = ["d.kb_state = 'active'"]  # staged, superseded and rolled-back documents are never retrieved
    if allowed_groups is not None:  # None = administrator (every document), as in security.access
        params["groups"] = sorted(allowed_groups)
        clauses.append("d.allowed_groups && CAST(:groups AS varchar[])")
    if not settings.INCLUDE_SELF_AUTHORED_DOCS:
        clauses.append("COALESCE(NULLIF(d.source_tier, ''), 'self_authored') <> 'self_authored'")
    if document_filter:
        params["document_name"] = document_filter
        clauses.append("dc.document_name = :document_name")
    return "".join(f" AND {c}" for c in clauses)


def nearest(db: Session, profile_key: str, query_vector: np.ndarray, *, limit: int,
            allowed_groups: Optional[FrozenSet[str]] = None, document_filter: Optional[str] = None,
            exact: Optional[bool] = None) -> List[Tuple[str, float]]:
    """Top-`limit` (chunk_id, cosine similarity) for one query, most similar first."""
    profile = get_profile(profile_key)
    exact = dense_backend() == PGVECTOR_EXACT if exact is None else exact
    source, vector_expr, params = _source(profile)
    params.update({"q": _vector_literal(query_vector), "limit": int(limit)})
    distance = f"({vector_expr} <=> CAST(:q AS vector({int(profile.dimensions)})))"
    # "+ 0" makes the ORDER BY expression differ from the index expression: the planner cannot use the
    # HNSW index and computes exact distances (the documented pgvector way to force an exact search).
    order = f"{distance} + 0" if exact else distance
    sql = (f"SELECT dc.id, 1 - {distance} AS similarity {source}{_filters(allowed_groups, document_filter, params)} "
           f"ORDER BY {order} LIMIT :limit")
    conn = db.connection()
    if exact:
        rows = conn.execute(text(sql), params).all()
    else:
        ef_search = max(int(getattr(settings, "RAG_PGVECTOR_EF_SEARCH", 100)), int(limit))
        # SET LOCAL inside a savepoint that is rolled back afterwards: the settings never leak into the rest
        # of the request's transaction, and no ORM state is touched.
        conn.exec_driver_sql("SAVEPOINT rag_dense_search")
        try:
            conn.exec_driver_sql(f"SET LOCAL hnsw.ef_search = {min(ef_search, MAX_EF_SEARCH)}")
            conn.exec_driver_sql("SET LOCAL hnsw.iterative_scan = relaxed_order")
            rows = conn.execute(text(sql), params).all()
        finally:
            conn.exec_driver_sql("ROLLBACK TO SAVEPOINT rag_dense_search")
            conn.exec_driver_sql("RELEASE SAVEPOINT rag_dense_search")
    # relaxed_order may return slightly out of order; ties broken by chunk id for determinism.
    # A zero vector has no direction: pgvector returns NaN for its cosine distance; such rows never rank.
    return sorted(((r[0], float(r[1])) for r in rows if r[1] is not None and math.isfinite(float(r[1]))),
                  key=lambda item: (-item[1], item[0]))


def similarities_for(db: Session, profile_key: str, query_vector: np.ndarray,
                     chunk_ids: Sequence[str]) -> Dict[str, float]:
    """Exact cosine similarity for specific chunks (primary-key lookups; compatible vectors only)."""
    if not chunk_ids:
        return {}
    profile = get_profile(profile_key)
    source, vector_expr, params = _source(profile)
    params.update({"q": _vector_literal(query_vector), "ids": list(chunk_ids)})
    sql = (f"SELECT dc.id, 1 - ({vector_expr} <=> CAST(:q AS vector({int(profile.dimensions)}))) "
           f"{source} AND dc.id = ANY(:ids)")
    return {r[0]: float(r[1]) for r in db.connection().execute(text(sql), params).all()
            if r[1] is not None and math.isfinite(float(r[1]))}
