"""Thread-safe, bounded LRU embedding cache keyed by exact model, config, tenant, and input hash."""

from __future__ import annotations

import hashlib
import logging
import math
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.chunk import DocumentChunk
from backend.app.models.document import Document
from backend.app.services.embedding_profiles import get_profile, model_aliases
from backend.app.services.embedding_service import embedding_service

logger = logging.getLogger("ingestion.embed_cache")


@dataclass(frozen=True)
class EmbedCacheContext:
    """Compatibility boundary for embedding cache keys."""

    model_id: str
    model_revision: str
    embedding_version: str
    embedding_dim: int
    normalize: bool
    preprocessing: str
    tokenizer_max_len: int
    profile: str
    tenant_scope: str


def build_embed_cache_context(
    allowed_groups: Optional[Iterable[str]] = None,
    profile_key: Optional[str] = None,
) -> EmbedCacheContext:
    prof_key = (profile_key or settings.RAG_DENSE_EMBEDDING_PROFILE or "minilm").strip()
    if prof_key != "minilm":
        prof = get_profile(prof_key)
        model_id = prof.model
        model_rev = prof.revision
        emb_ver = prof.version
        emb_dim = prof.dimensions
        preproc = prof.preprocessing
        tok_max = prof.max_length
    else:
        model_id = embedding_service.embedding_model
        model_rev = "default"
        emb_ver = embedding_service.embedding_version
        emb_dim = embedding_service.embedding_dim
        preproc = "strip_v1"
        tok_max = 256

    groups = tuple(sorted({str(g).strip() for g in (allowed_groups or ["all"]) if str(g).strip()})) or ("all",)
    tenant_scope = ",".join(groups)

    return EmbedCacheContext(
        model_id=model_id,
        model_revision=model_rev,
        embedding_version=emb_ver,
        embedding_dim=emb_dim,
        normalize=True,
        preprocessing=preproc,
        tokenizer_max_len=tok_max,
        profile=prof_key,
        tenant_scope=tenant_scope,
    )


def make_cache_key(ctx: EmbedCacheContext, text: str) -> str:
    cleaned = (text or "").strip()
    text_hash = hashlib.sha256(cleaned.encode("utf-8", errors="replace")).hexdigest()
    raw = "|".join([
        ctx.model_id,
        ctx.model_revision,
        ctx.embedding_version,
        str(ctx.embedding_dim),
        "1" if ctx.normalize else "0",
        ctx.preprocessing,
        str(ctx.tokenizer_max_len),
        ctx.profile,
        ctx.tenant_scope,
        text_hash,
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_valid_vector(vec: object, expected_dim: int) -> bool:
    if not isinstance(vec, (list, tuple)) or len(vec) != expected_dim:
        return False
    sq_sum = 0.0
    for val in vec:
        if not isinstance(val, (int, float)) or not math.isfinite(val):
            return False
        sq_sum += float(val) * float(val)
    return sq_sum > 0.0


class EmbeddingCache:
    """Thread-safe bounded LRU cache for dense chunk embeddings."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: "OrderedDict[str, List[float]]" = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._invalid_evictions = 0

    def _max_entries(self) -> int:
        return max(0, int(getattr(settings, "INGESTION_EMBED_CACHE_MAX_ENTRIES", 10000)))

    def lookup_batch(
        self,
        texts: Sequence[str],
        ctx: EmbedCacheContext,
    ) -> Tuple[Dict[int, List[float]], List[int], List[str]]:
        """Batch lookup returning (hits_by_index, miss_indices, keys_by_index)."""
        keys = [make_cache_key(ctx, t) for t in texts]
        hits: Dict[int, List[float]] = {}
        misses: List[int] = []
        with self._lock:
            for idx, key in enumerate(keys):
                vec = self._entries.get(key)
                if vec is None:
                    misses.append(idx)
                    self._misses += 1
                    continue
                if not is_valid_vector(vec, ctx.embedding_dim):
                    self._entries.pop(key, None)
                    self._invalid_evictions += 1
                    self._misses += 1
                    misses.append(idx)
                    continue
                self._entries.move_to_end(key)
                hits[idx] = list(vec)
                self._hits += 1
        return hits, misses, keys

    def store_batch(self, keys: Sequence[str], vectors: Sequence[List[float]], expected_dim: int) -> int:
        max_entries = self._max_entries()
        if max_entries <= 0:
            return 0
        stored = 0
        with self._lock:
            for key, vec in zip(keys, vectors):
                if not is_valid_vector(vec, expected_dim):
                    continue
                self._entries[key] = [float(x) for x in vec]
                self._entries.move_to_end(key)
                stored += 1
            while len(self._entries) > max_entries:
                self._entries.popitem(last=False)
        return stored

    def seed_from_document_chunks(self, db: Session, document: Document, ctx: EmbedCacheContext) -> int:
        """Single indexed query per document to seed unchanged chunks on modified/force reprocessing."""
        if ctx.profile != "minilm":
            return 0
        rows = db.execute(
            select(DocumentChunk.chunk_text, DocumentChunk.embedding)
            .where(
                DocumentChunk.document_id == document.id,
                DocumentChunk.embedding_model.in_(model_aliases(ctx.model_id)),
                DocumentChunk.embedding_version == ctx.embedding_version,
            )
        ).all()
        if not rows:
            return 0
        keys = [make_cache_key(ctx, r.chunk_text) for r in rows]
        vecs = [list(r.embedding) if r.embedding is not None else [] for r in rows]
        return self.store_batch(keys, vecs, ctx.embedding_dim)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._hits = 0
            self._misses = 0
            self._invalid_evictions = 0

    def stats(self) -> Dict[str, object]:
        with self._lock:
            total = self._hits + self._misses
            hit_pct = round((self._hits / total) * 100.0, 2) if total > 0 else 0.0
            approx_bytes = len(self._entries) * (settings.EMBEDDING_DIM * 8 + 128)
            return {
                "entries": len(self._entries),
                "max_entries": self._max_entries(),
                "hits": self._hits,
                "misses": self._misses,
                "hit_pct": hit_pct,
                "invalid_evictions": self._invalid_evictions,
                "approx_ram_mb": round(approx_bytes / (1024 * 1024), 3),
            }


embedding_cache = EmbeddingCache()
