import bisect
import heapq
from backend.app.services.sap_technical_patterns import TECH_ID_PATTERN
import re
import math
import logging
import threading
import time
import numpy as np
from typing import List, Dict, Any, FrozenSet, Optional, Set, Tuple
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.models.chunk import DocumentChunk
from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.models.document import Document
from backend.app.services.embedding_profiles import get_profile
from backend.app.security.access import document_visible
from backend.app.services.embedding_service import embedding_service
from backend.app.services.query_terms import BASE_STOP_WORDS, query_tokens

logger = logging.getLogger(__name__)
_LEXICAL_FALLBACK = ContextVar("lexical_fallback_on_embedding_error", default=False)


@contextmanager
def lexical_fallback_on_embedding_error():
    token = _LEXICAL_FALLBACK.set(True)
    try:
        yield
    finally:
        _LEXICAL_FALLBACK.reset(token)

# Uploads and re-indexing invalidate in bursts; one rebuild after they settle is enough.
REWARM_DELAY_SECONDS = 5.0
# Avoid an exact PostgreSQL COUNT(*) on every RAG request. API-driven corpus changes call
# invalidate_cache immediately; this interval also catches out-of-process DB edits.
CACHE_VALIDATION_INTERVAL_SECONDS = 30.0

STOP_WORDS = set(BASE_STOP_WORDS) | {"been", "being", "could", "had", "has", "have", "onto", "should", "would"}  # base set plus auxiliary verbs

# High-precision SAP technical identifier patterns


# Identifier-shaped words are looked up as whole tokens of the lexical index, so a code the fixed pattern above
# does not know (a customer Z-object, a short transaction such as FPL9) is still matched exactly.
MAX_PARTIAL_IDENTIFIER_EXPANSIONS = 8
MIN_PARTIAL_IDENTIFIER_LENGTH = 8


class RetrievalService:
    @staticmethod
    def query_identifier_tokens(query: str) -> List[str]:
        """Lowercase identifiers the question names, in the form they have in the lexical index.

        Union of the known SAP patterns and every identifier the claim validator recognises (so `FPL9`,
        `SM37`, `/SAPAPO/X`, `KNB1-SPERR`, underscore codes in any typing case). Case is folded and
        underscores are kept, the same way chunk text is tokenised.
        """
        found = set(RetrievalService.extract_technical_identifiers(query))
        try:
            from backend.app.services.rag_stages.identifier_lookup import query_identifiers
            found.update(i.lower() for i in query_identifiers(query))
        except Exception:  # identifier recognition must never fail a retrieval
            logger.debug("Identifier extraction failed; using the fixed patterns only.")
        return sorted(found)

    @staticmethod
    def _prefix_tokens(sorted_tokens: Optional[List[str]], prefix: str) -> List[str]:
        """Index tokens that continue `prefix` (a partial identifier); empty when it is ambiguous."""
        if not sorted_tokens or len(prefix) < MIN_PARTIAL_IDENTIFIER_LENGTH or not (
            "_" in prefix or re.search(r"\d", prefix)
        ):
            return []
        start = bisect.bisect_left(sorted_tokens, prefix)
        out: List[str] = []
        for tok in sorted_tokens[start:start + MAX_PARTIAL_IDENTIFIER_EXPANSIONS + 2]:
            if not tok.startswith(prefix):
                break
            if tok != prefix:
                out.append(tok)
        return out if len(out) <= MAX_PARTIAL_IDENTIFIER_EXPANSIONS else []

    @staticmethod
    def _top_score_indices(scores: np.ndarray, eligible: np.ndarray, limit: int) -> List[int]:
        """Select and order the best eligible scores without sorting the full corpus."""
        candidate_indices = np.flatnonzero(eligible)
        if limit <= 0 or candidate_indices.size == 0:
            return []
        if candidate_indices.size > limit:
            candidate_scores = scores[candidate_indices]
            partition = np.argpartition(candidate_scores, candidate_scores.size - limit)[-limit:]
            candidate_indices = candidate_indices[partition]
        return sorted(candidate_indices.tolist(), key=lambda idx: (-float(scores[idx]), idx))

    @staticmethod
    def preprocess_query(query: str) -> str:
        """Normalizes whitespace and standardizes common punctuation."""
        return re.sub(r"[ \t]+", " ", query).strip()

    @staticmethod
    def extract_query_tokens(query: str) -> List[str]:
        return query_tokens(query, STOP_WORDS)

    @staticmethod
    def extract_technical_identifiers(text: str) -> List[str]:
        found = set()
        for m in TECH_ID_PATTERN.finditer(text):
            tok = m.group(0).lower()
            if tok not in STOP_WORDS:
                found.add(tok)
        return list(found)

    def __init__(self):
        self._cache_chunks: Optional[List[Dict[str, Any]]] = None
        self._cache_matrix: Optional[np.ndarray] = None
        self._cache_token_index: Optional[Dict[str, List[int]]] = None
        self._cache_tech_id_index: Optional[Dict[str, List[int]]] = None
        self._cache_sorted_tokens: Optional[List[str]] = None
        self._cache_doc_lengths: Optional[np.ndarray] = None
        self._avg_doc_len: float = 100.0
        self._cache_idf: Optional[Dict[str, float]] = None
        self._cache_count: int = -1
        self._cache_checked_at: float = 0.0
        self._query_result_cache: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = {}
        # Separate matrices/query caches per candidate profile; the 384d core vector stays intact.
        self._profile_caches: Dict[str, Tuple[Any, ...]] = {}
        self._cache_lock = threading.Lock()
        self._warm_timer: Optional[threading.Timer] = None
        self._warm_lock = threading.Lock()
        # (chunk count, newest insertion_order) the cache was built from; catches chunks replaced by another
        # process (the ingestion worker) even when the count is unchanged.
        self._cache_signature: Optional[Tuple[int, Any]] = None
        # Bumped by invalidate_cache(): a rebuild that started before an invalidation must not be installed.
        self._cache_generation = 0
        # Bumped by every invalidation and every newly installed index: results and profile matrices computed
        # from an older index are not stored (a deleted or newly forbidden document must not come back).
        self._index_version = 0
        # One rebuild at a time; queries that already have an index never wait for it.
        self._build_lock = threading.Lock()
        self._refresh_timer: Optional[threading.Timer] = None
        self._refresh_again = False
        self._last_refresh_at = 0.0

    def invalidate_cache(self, rewarm_delay: float = REWARM_DELAY_SECONDS):
        with self._cache_lock:
            self._cache_chunks = None
            self._cache_matrix = None
            self._cache_token_index = None
            self._cache_tech_id_index = None
            self._cache_sorted_tokens = None
            self._cache_doc_lengths = None
            self._cache_idf = None
            self._cache_count = -1
            self._cache_signature = None
            self._cache_generation += 1
            self._index_version += 1
            self._cache_checked_at = 0.0
            self._query_result_cache.clear()
            self._profile_caches.clear()
        if settings.RETRIEVAL_CACHE_WARMUP:
            self.schedule_warm_up(delay=rewarm_delay)

    def schedule_index_refresh(self) -> None:
        """Rebuild the index in the background after chunks were added or replaced (document ingestion).

        Unlike invalidate_cache(), queries keep using the current index until the new one is ready, so a long
        ingestion run never makes chat requests rebuild the index themselves. Rebuilds run at most every
        INGESTION_INDEX_REFRESH_SECONDS; a request during a rebuild schedules one more afterwards. Deletions and
        access changes must still call invalidate_cache(), which drops the old index at once.
        """
        with self._warm_lock:
            if self._refresh_timer is not None and self._refresh_timer.is_alive():
                self._refresh_again = True
                return
            elapsed = time.monotonic() - self._last_refresh_at
            delay = max(0.0, settings.INGESTION_INDEX_REFRESH_SECONDS - elapsed)
            self._refresh_again = False
            self._refresh_timer = threading.Timer(delay, self._refresh_index_now)
            self._refresh_timer.daemon = True
            self._refresh_timer.start()

    def _refresh_index_now(self, session_factory=None) -> None:
        if session_factory is None:
            from backend.app.database import SessionLocal
            session_factory = SessionLocal
        try:
            with session_factory() as db:
                self._get_cache(db, force_rebuild=True)
                profile_key = settings.RAG_DENSE_EMBEDDING_PROFILE
                if profile_key != "minilm":
                    # Build the profile matrix here too, so the next chat query does not build it.
                    self._get_profile_cache(db, profile_key, force=True)
        except Exception as exc:
            logger.warning("Background retrieval index refresh failed (%s); the current index stays in use.",
                           type(exc).__name__)
        finally:
            with self._warm_lock:
                self._last_refresh_at = time.monotonic()
                self._refresh_timer = None
                again, self._refresh_again = self._refresh_again, False
            if again:
                self.schedule_index_refresh()

    def _cached_tuple(self):
        return (
            self._cache_chunks,
            self._cache_matrix,
            self._cache_token_index,
            self._cache_tech_id_index,
            self._cache_doc_lengths,
            self._avg_doc_len,
            self._cache_idf
        )

    @staticmethod
    def _corpus_signature(db: Session) -> Tuple[int, Any]:
        count = db.query(DocumentChunk).count()
        try:
            newest = db.query(func.max(DocumentChunk.insertion_order)).scalar()
        except (IndexError, AttributeError, TypeError):
            newest = None  # minimal stand-in sessions in unit tests only support counting chunks
        return count, newest

    def warm_cache(self, session_factory=None) -> None:
        """Build the chunk index now, with its own session, so no user request has to wait for it."""
        if session_factory is None:
            from backend.app.database import SessionLocal
            session_factory = SessionLocal
        try:
            with session_factory() as db:
                self._get_cache(db)
        except Exception as exc:
            logger.warning("Retrieval cache warm-up failed (%s); the next query builds it instead.", type(exc).__name__)

    def schedule_warm_up(self, delay: float = 0.0) -> None:
        """Warm the cache in a background thread after `delay` seconds; a newer call replaces a pending one."""
        with self._warm_lock:
            if self._warm_timer is not None:
                self._warm_timer.cancel()
            self._warm_timer = threading.Timer(delay, self.warm_cache)
            self._warm_timer.daemon = True
            self._warm_timer.start()

    def _get_cache(self, db: Session, force_rebuild: bool = False):
        with self._cache_lock:
            now = time.monotonic()
            if (
                not force_rebuild
                and self._cache_chunks is not None
                and now - self._cache_checked_at < CACHE_VALIDATION_INTERVAL_SECONDS
            ):
                return self._cached_tuple()
            generation = self._cache_generation

        signature = self._corpus_signature(db)
        current_count = signature[0]
        with self._cache_lock:
            if not force_rebuild and self._cache_chunks is not None:
                self._cache_checked_at = now
                if self._cache_signature in (None, signature) and self._cache_count == current_count:
                    self._cache_signature = signature
                    return self._cached_tuple()
                # The corpus changed outside this process (e.g. the ingestion worker indexed a document):
                # answer from the current index and rebuild in the background.
                stale = self._cached_tuple()
            else:
                stale = None
        if stale is not None:
            self.schedule_index_refresh()
            return stale

        with self._build_lock:
            with self._cache_lock:
                if (not force_rebuild and self._cache_chunks is not None
                        and self._cache_signature == signature):
                    return self._cached_tuple()  # another caller built it while this one waited
            return self._build_cache(db, signature, generation)

    def _build_cache(self, db: Session, signature: Tuple[int, Any], generation: int):
        """Loads every chunk and builds the dense/lexical/identifier indexes outside the cache lock, then installs
        them unless invalidate_cache() ran meanwhile (then the result serves only this caller)."""
        current_count = signature[0]
        # Explicit, stable order: tie-breaking in the ranking channels depends on position.
        all_chunks = db.query(DocumentChunk).order_by(DocumentChunk.insertion_order).all()
        # Access groups per document; changing them must call invalidate_cache() (F-01).
        doc_groups = {
            doc_id: frozenset(groups or ())
            for doc_id, groups in db.query(Document.id, Document.allowed_groups).all()
        }
        doc_tiers = {
            doc_id: tier or "self_authored"
            for doc_id, tier in db.query(Document.id, Document.source_tier).all()
        }
        # The stored release of each document (None when unknown, never ""); internal retrieval metadata only.
        doc_releases = {
            doc_id: release or None
            for doc_id, release in db.query(Document.id, Document.sap_release).all()
        }
        chunks_meta = []
        vecs = []
        dim = settings.EMBEDDING_DIM

        token_to_indices = defaultdict(list)
        tech_to_indices = defaultdict(list)
        doc_lengths = []

        for idx, c in enumerate(all_chunks):
            emb = c.embedding
            if emb and len(emb) == dim:
                v = np.array(emb, dtype=np.float32)
                norm = float(np.linalg.norm(v))
                v = v / norm if norm > 0 else np.zeros(dim, dtype=np.float32)
            else:
                v = np.zeros(dim, dtype=np.float32)
            vecs.append(v)

            chunk_text = c.chunk_text or ""
            text_lower = chunk_text.lower()
            tokens = query_tokens(text_lower, STOP_WORDS)  # same tokens as the query side
            doc_lengths.append(len(tokens))

            unique_tokens = set(tokens)
            for tok in unique_tokens:
                token_to_indices[tok].append(idx)

            tech_ids = self.extract_technical_identifiers(chunk_text)
            for tid in tech_ids:
                tech_to_indices[tid].append(idx)

            chunks_meta.append({
                "chunk_id": c.id,
                "document_id": c.document_id,
                "document_name": c.document_name,
                "page_number": c.page_number,
                "section": c.section or f"Page {c.page_number}",
                "chunk_text": chunk_text,
                # Lowercased once here; BM25 and coverage scoring read it for every query term.
                "text_lower": text_lower,
                "tech_ids": tech_ids,
                "allowed_groups": doc_groups.get(c.document_id, frozenset()),
                "provenance_tier": doc_tiers.get(c.document_id, "self_authored"),
                "sap_release": doc_releases.get(c.document_id),
                "embedding_compatible": (
                    c.embedding_model == embedding_service.embedding_model
                    and c.embedding_version == embedding_service.embedding_version
                ),
            })

        N = len(chunks_meta)
        doc_lengths_arr = np.array(doc_lengths, dtype=np.float32)
        avg_len = float(np.mean(doc_lengths_arr)) if N > 0 else 100.0

        idf_dict = {}
        for tok, doc_list in token_to_indices.items():
            df = len(doc_list)
            idf_dict[tok] = max(0.1, math.log(1.0 + (N - df + 0.5) / (df + 0.5)))

        matrix = np.array(vecs, dtype=np.float32) if vecs else np.zeros((0, dim), dtype=np.float32)
        built = (chunks_meta, matrix, dict(token_to_indices), dict(tech_to_indices), doc_lengths_arr,
                 avg_len, idf_dict)
        with self._cache_lock:
            if self._cache_generation != generation:
                return built
            self._cache_chunks = chunks_meta
            self._cache_matrix = matrix
            self._cache_token_index = built[2]
            self._cache_tech_id_index = built[3]
            self._cache_sorted_tokens = sorted(token_to_indices)
            self._cache_doc_lengths = doc_lengths_arr
            self._avg_doc_len = avg_len
            self._cache_idf = idf_dict
            self._cache_count = current_count
            self._cache_signature = signature
            self._cache_checked_at = time.monotonic()
            self._index_version += 1
            # Cached results refer to the previous index. Profile matrices are self-consistent (they carry
            # their own metadata), so they keep serving until the refresh rebuilds them.
            self._query_result_cache.clear()
            return self._cached_tuple()

    def _get_profile_cache(self, db: Session, profile_key: str, force: bool = False):
        """Return the baseline lexical metadata with a profile-specific dense matrix."""
        with self._cache_lock:
            version = self._index_version
        base = self._get_cache(db)
        now = time.monotonic()
        with self._cache_lock:
            cached = self._profile_caches.get(profile_key)
            if not force and cached is not None and now - cached[-1] < CACHE_VALIDATION_INTERVAL_SECONDS:
                return cached[:-1]

        profile_rows = db.query(
            ChunkEmbedding.chunk_id, ChunkEmbedding.embedding, ChunkEmbedding.dimensions,
            ChunkEmbedding.model_name, ChunkEmbedding.model_revision, ChunkEmbedding.embedding_version,
            ChunkEmbedding.preprocessing,
        ).filter(
            ChunkEmbedding.embedding_key == profile_key
        ).yield_per(512)
        profile = get_profile(profile_key)
        meta = [dict(item) for item in base[0]]
        dim = profile.dimensions
        index_by_chunk = {item["chunk_id"]: idx for idx, item in enumerate(meta)}
        for item in meta:
            item["embedding_compatible"] = False
        matrix = np.zeros((len(meta), dim), dtype=np.float32)
        compatible_count = 0
        for chunk_id, raw_vector, dimensions, model_name, revision, version, preprocessing in profile_rows:
            idx = index_by_chunk.get(chunk_id)
            if idx is None or dimensions != dim or len(raw_vector) != dim:
                continue
            if (model_name != profile.model or revision != profile.revision or version != profile.version
                    or preprocessing != profile.preprocessing):
                continue
            vector = np.asarray(raw_vector, dtype=np.float32)
            if not np.isfinite(vector).all():
                continue
            norm = float(np.linalg.norm(vector))
            if norm <= 0:
                continue
            matrix[idx] = vector / norm
            meta[idx]["embedding_compatible"] = True
            compatible_count += 1
        if compatible_count < len(meta):
            logger.warning(
                "Embedding profile %s is incomplete: %d vectors for %d chunks; dense retrieval skips missing rows.",
                profile_key, compatible_count, len(meta),
            )
        profile_cache = (
            meta, matrix,
            *base[2:], now,
        )
        with self._cache_lock:
            if self._index_version == version:  # not built from an index replaced or invalidated meanwhile
                self._profile_caches[profile_key] = profile_cache
        return profile_cache[:-1]

    def hybrid_search(
        self,
        db: Session,
        query: str,
        top_k: Optional[int] = None,
        document_filter: Optional[str] = None,
        allowed_groups: Optional[FrozenSet[str]] = None,
        **kwargs
    ) -> List[Dict[str, Any]]:
        """
        Independent Multi-Channel Enterprise Retrieval Pipeline:
        1. Channel A: Dense Semantic Vector Retrieval
        2. Channel B: Independent Full-Corpus Lexical BM25 Retrieval
        3. Channel C: Exact SAP Technical Identifier Retrieval
        4. Multi-Channel Reciprocal Rank Fusion (RRF) with identifier boosting
        5. Near-duplicate chunk suppression

        allowed_groups: None = every document (admins); otherwise only chunks of documents sharing a
        group. Applied in every channel before ranking, so restricted chunks can never be returned.
        """
        k = top_k or settings.TOP_K
        processed_query = self.preprocess_query(query)
        groups_key = None if allowed_groups is None else tuple(sorted(allowed_groups))

        cache_key = (
            processed_query, k, document_filter, groups_key,
            settings.INCLUDE_SELF_AUTHORED_DOCS, settings.RAG_DENSE_EMBEDDING_PROFILE,
        )
        with self._cache_lock:
            if cache_key in self._query_result_cache:
                return list(self._query_result_cache[cache_key])
            index_version = self._index_version

        query_tokens = self.extract_query_tokens(processed_query)
        query_tech_ids = self.query_identifier_tokens(processed_query)

        profile_key = settings.RAG_DENSE_EMBEDDING_PROFILE
        query_vector = None
        try:
            values = (embedding_service.embed_text(processed_query) if profile_key == "minilm"
                      else embedding_service.embed_profile_batch(profile_key, [processed_query], query=True)[0])
            query_vector = np.array(values, dtype=np.float32)
            norm = float(np.linalg.norm(query_vector))
            if norm > 0:
                query_vector /= norm
        except Exception as exc:
            if not _LEXICAL_FALLBACK.get():
                raise
            query_vector = None
            logger.info("Using lexical retrieval after query-embedding failure (%s).", type(exc).__name__)

        (
            cached_meta,
            cached_matrix,
            token_index,
            tech_index,
            doc_lengths,
            avg_doc_len,
            idf_dict
        ) = (
            self._get_cache(db) if profile_key == "minilm" or query_vector is None else self._get_profile_cache(db, profile_key)
        )
        sorted_tokens = self._cache_sorted_tokens

        if not cached_meta or cached_matrix.shape[0] == 0:
            return []

        CANDIDATES_PER_CHANNEL = max(60, k * 4)

        # Eligibility (access groups, optional document filter) is decided before any ranking.
        eligible = np.fromiter(
            (
                document_visible(meta["allowed_groups"], allowed_groups)
                and (settings.INCLUDE_SELF_AUTHORED_DOCS or meta["provenance_tier"] != "self_authored")
                and (not document_filter or meta["document_name"] == document_filter)
                for meta in cached_meta
            ),
            dtype=bool,
            count=len(cached_meta),
        )
        if not eligible.any():
            return []

        # CHANNEL 1: INDEPENDENT DENSE VECTOR RETRIEVAL
        normalized_sims = np.zeros(len(cached_meta), dtype=np.float32)
        vec_rank_map: Dict[int, int] = {}
        if query_vector is not None:
            # Capping at zero preserves the meaning of an unrelated cosine score.
            normalized_sims = np.clip(cached_matrix @ query_vector, 0.0, 1.0)
            dense_eligible = eligible & np.fromiter(
                (meta["embedding_compatible"] for meta in cached_meta), dtype=bool, count=len(cached_meta)
            )
            top_vec_indices = self._top_score_indices(normalized_sims, dense_eligible, CANDIDATES_PER_CHANNEL)
            vec_rank_map = {idx: rank for rank, idx in enumerate(top_vec_indices, start=1)}

        # CHANNEL 2: INDEPENDENT LEXICAL BM25 RETRIEVAL (FULL CORPUS)
        bm25_scores = defaultdict(float)
        k1 = 1.5
        b = 0.75

        for tok in query_tokens:
            if tok in token_index:
                tok_idf = idf_dict.get(tok, 0.5)
                doc_list = token_index[tok]
                for d_idx in doc_list:
                    if not eligible[d_idx]:
                        continue
                    tf = cached_meta[d_idx]["text_lower"].count(tok)
                    d_len = doc_lengths[d_idx]
                    denom = tf + k1 * (1.0 - b + b * (d_len / avg_doc_len))
                    score = tok_idf * ((tf * (k1 + 1.0)) / max(0.001, denom))
                    if len(tok) in (2, 3, 4) and (tok in {"som", "cc", "ci", "fica", "bit", "cit", "rar", "mm", "sd", "fi", "co"}):
                        score *= 1.4
                    bm25_scores[d_idx] += score

        sorted_bm25 = heapq.nsmallest(
            CANDIDATES_PER_CHANNEL,
            bm25_scores.items(),
            key=lambda item: (-item[1], item[0]),
        )
        lex_rank_map: Dict[int, int] = {}
        for rank, (idx, _) in enumerate(sorted_bm25, start=1):
            lex_rank_map[idx] = rank

        # CHANNEL 3: EXACT TECHNICAL IDENTIFIER RETRIEVAL
        # An identifier is matched as a whole token of the lexical index (exact, any case) and, when the question
        # gives only the start of a long code, as the few codes that continue it. A chunk holding the exact
        # code outranks one holding only a continuation; ties go to the better BM25 score.
        tech_hits = defaultdict(float)
        for tid in query_tech_ids:
            exact_hits = set(tech_index.get(tid, ())) | set(token_index.get(tid, ()))
            for d_idx in exact_hits:
                if eligible[d_idx]:
                    tech_hits[d_idx] += 2.0
            for continuation in self._prefix_tokens(sorted_tokens, tid):
                for d_idx in token_index.get(continuation, ()):
                    if eligible[d_idx]:
                        tech_hits[d_idx] += 1.0

        sorted_tech = sorted(
            tech_hits.items(), key=lambda x: (-x[1], -bm25_scores.get(x[0], 0.0), x[0])
        )[:30]
        tech_rank_map: Dict[int, int] = {}
        for rank, (idx, _) in enumerate(sorted_tech, start=1):
            tech_rank_map[idx] = rank

        # CHANNEL 4: RECIPROCAL RANK FUSION (RRF)
        RRF_K = 60
        all_candidate_indices = set(vec_rank_map.keys()) | set(lex_rank_map.keys()) | set(tech_rank_map.keys())
        rrf_fused_scores: Dict[int, float] = {}

        w_vec = 1.0
        w_lex = 0.85
        w_tech = 1.30

        for idx in all_candidate_indices:
            score = 0.0
            if idx in vec_rank_map:
                score += w_vec / (RRF_K + vec_rank_map[idx])
            if idx in lex_rank_map:
                score += w_lex / (RRF_K + lex_rank_map[idx])
            if idx in tech_rank_map:
                score += w_tech / (RRF_K + tech_rank_map[idx])
            rrf_fused_scores[idx] = score

        sorted_candidates = sorted(rrf_fused_scores.items(), key=lambda x: x[1], reverse=True)

        # NEAR-DUPLICATE SUPPRESSION & CALIBRATED SCORES
        results: List[Dict[str, Any]] = []
        seen_passages: List[Set[str]] = []

        for idx, fused_score in sorted_candidates:
            meta = cached_meta[idx]
            
            # Phase 1: Exclude off-domain documents when flag is enabled (default False)
            if getattr(settings, "EXCLUDE_OFF_DOMAIN_DOCS", False):
                try:
                    from backend.app.corpus.tier_definitions import DOCUMENT_TIER_MAPPING
                    if DOCUMENT_TIER_MAPPING.get(meta["document_name"], {}).get("is_off_domain", False):
                        continue
                except Exception:
                    pass

            v_score = float(normalized_sims[idx]) if meta["embedding_compatible"] else 0.0
            b_score = float(bm25_scores.get(idx, 0.0))
            
            c_text = meta["chunk_text"]
            c_lower = meta["text_lower"]
            # Plain words, plus identifier-shaped tokens and release years: two passages that differ only in a code
            # or a release (rows of two documents, "... 2021" / "... 2023") are different evidence, not duplicates.
            c_words = set(re.findall(r"\b[a-z]{3,}\b", c_lower)) | set(
                re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b|\b(?:19|20)\d{2}\b", c_lower)
            )

            is_duplicate = False
            for prev_words in seen_passages:
                intersection = len(c_words & prev_words)
                union = len(c_words | prev_words)
                if union > 0 and (intersection / union) > 0.82:
                    is_duplicate = True
                    break

            if is_duplicate:
                continue

            seen_passages.append(c_words)

            token_coverage = (
                sum(1 for token in query_tokens if token in c_lower) / len(query_tokens)
                if query_tokens else 0.5
            )
            identifier_match = 1.0 if query_tech_ids and idx in tech_rank_map else 0.0
            phrase_match = 1.0 if len(query_tokens) > 1 and " ".join(query_tokens[:3]) in c_lower else 0.0
            calibrated_score = round(min(0.99, max(0.0, (
                0.60 * v_score + 0.25 * token_coverage +
                0.10 * identifier_match + 0.05 * phrase_match
            ))), 4)

            results.append({
                "chunk_id": meta["chunk_id"],
                "document_id": meta["document_id"],
                "document_name": meta["document_name"],
                "provenance_tier": meta["provenance_tier"],
                "sap_release": meta["sap_release"],
                "source_type": "knowledge_base",
                "page_number": meta["page_number"],
                "section": meta["section"],
                "chunk_text": c_text,
                "snippet": c_text[:350],
                "vector_score": round(v_score, 4),
                "bm25_score": round(b_score, 4),
                "rrf_score": round(fused_score, 6),
                "has_tech_id_match": bool(idx in tech_rank_map),
                "score": calibrated_score,
            })

            if len(results) >= k:
                break

        with self._cache_lock:
            if query_vector is not None and self._index_version == index_version:
                if len(self._query_result_cache) >= 512:
                    self._query_result_cache.pop(next(iter(self._query_result_cache)))
                self._query_result_cache[cache_key] = results
        return results

    def documents_brim_identifier(
        self, db: Session, text: str, allowed_groups: Optional[FrozenSet[str]] = None, max_chunks: int = 20,
    ) -> bool:
        """True when `text` names a technical identifier (a code, table, program) that an authorized document
        mentions next to unambiguous BRIM subject matter. A question that names such an identifier is about
        the knowledge base's own subject even when the model, which does not know the code, cannot tell."""
        from backend.app.services.brim_scope import strong_brim_terms_in

        identifiers = self.query_identifier_tokens(self.preprocess_query(text))
        if not identifiers:
            return False
        meta, _matrix, token_index, tech_index, *_rest = self._get_cache(db)
        for tid in identifiers:
            positions = list(dict.fromkeys([*token_index.get(tid, ()), *tech_index.get(tid, ())]))
            checked = 0
            for idx in positions:
                m = meta[idx]
                if not document_visible(m["allowed_groups"], allowed_groups):
                    continue
                if not settings.INCLUDE_SELF_AUTHORED_DOCS and m["provenance_tier"] == "self_authored":
                    continue
                if strong_brim_terms_in(m["chunk_text"]) or strong_brim_terms_in(m["document_name"]):
                    return True
                checked += 1
                if checked >= max_chunks:
                    break
        return False

    def retrieve(self, db: Session, query: str, top_k: int = 15,
                 allowed_groups: Optional[FrozenSet[str]] = None) -> List[Dict[str, Any]]:
        """Standard retrieval interface delegating to hybrid search."""
        return self.hybrid_search(db, query, top_k=top_k, allowed_groups=allowed_groups)


retrieval_service = RetrievalService()
