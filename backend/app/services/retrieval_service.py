import bisect
import heapq
from collections import Counter, defaultdict
from backend.app.services.sap_technical_patterns import (
    detect_sap_modules,
    extract_sap_identifiers,
)
import re
import math
import logging
import threading
import time
import numpy as np
from typing import Callable, List, Dict, Any, FrozenSet, Optional, Set, Tuple
from contextlib import contextmanager
from contextvars import ContextVar
from sqlalchemy import func
from sqlalchemy.orm import Session, defer

from backend.app.config import settings
from backend.app.models.chunk import DocumentChunk
from backend.app.observability.metrics import observe_search
from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.models.document import Document
from backend.app.models.knowledge_update import KnowledgeVersion
from backend.app.services.embedding_profiles import canonical_model_id, get_profile
from backend.app.security.access import document_visible
from backend.app.services.embedding_service import embedding_service
from backend.app.services import dense_backends
from backend.app.services.query_terms import BASE_STOP_WORDS, contains_exact_word, query_tokens

logger = logging.getLogger(__name__)
_LEXICAL_FALLBACK = ContextVar("lexical_fallback_on_embedding_error", default=None)
# Process-wide count of dense-retrieval degradations (admin diagnostics; never reset by a request).
_DEGRADED_COUNTS: Counter = Counter()
_DEGRADED_LOCK = threading.Lock()


class RetrievalModeTracker:
    """Records whether every search inside the fallback scope used dense retrieval (audit M-7).

    A caller that permits lexical-only fallback must read `degraded` and present the result accordingly;
    the fallback is never silent any more."""

    def __init__(self):
        self.dense_searches = 0
        self.lexical_only_searches = 0
        self.failure_types: List[str] = []

    @property
    def degraded(self) -> bool:
        return self.lexical_only_searches > 0

    @property
    def mode(self) -> str:
        if not self.degraded:
            return "hybrid"
        return "lexical_only" if not self.dense_searches else "partially_lexical"

    def to_dict(self) -> Dict[str, Any]:
        return {"mode": self.mode, "dense_searches": self.dense_searches,
                "lexical_only_searches": self.lexical_only_searches,
                "failure_types": sorted(set(self.failure_types))}


@contextmanager
def lexical_fallback_on_embedding_error():
    tracker = RetrievalModeTracker()
    token = _LEXICAL_FALLBACK.set(tracker)
    try:
        yield tracker
    finally:
        _LEXICAL_FALLBACK.reset(token)


def with_lexical_fallback(events, tracker: RetrievalModeTracker):
    """Steps `events` inside the fallback scope, recording on `tracker`. Entered around each step rather than once
    (like llm_service.with_generation_context): a streaming response may run each step in another context, where a
    value set at the start of the stream is gone."""
    iterator = iter(events)
    while True:
        token = _LEXICAL_FALLBACK.set(tracker)
        try:
            item = next(iterator)
        except StopIteration:
            return
        finally:
            _LEXICAL_FALLBACK.reset(token)
        yield item


def degraded_retrieval_counts() -> Dict[str, int]:
    with _DEGRADED_LOCK:
        return dict(_DEGRADED_COUNTS)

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
    def _canonical_cache_query(processed_query: str) -> str:
        """Canonical cache key for semantically equivalent repeated queries (whitespace + trailing punctuation)."""
        return re.sub(r"\s+", " ", (processed_query or "")).strip().rstrip("?!.,;:")

    @staticmethod
    def extract_query_tokens(query: str) -> List[str]:
        return query_tokens(query, STOP_WORDS)

    @staticmethod
    def extract_technical_identifiers(text: str) -> List[str]:
        return [tok for tok in extract_sap_identifiers(text) if tok not in STOP_WORDS]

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
        self._query_result_cache: Dict[Tuple[Any, ...], Tuple[int, List[Dict[str, Any]]]] = {}
        self._query_embedding_cache: Dict[Tuple[str, str], np.ndarray] = {}
        self._metrics_local = threading.local()
        # Separate matrices/query caches per candidate profile; the 384d core vector stays intact.
        self._profile_caches: Dict[str, Tuple[Any, ...]] = {}
        self._profile_coverage: Dict[str, Dict[str, int]] = {}
        # (base index metadata object, sidecar signature) each profile matrix was built from. Revalidation
        # compares these instead of re-reading every profile vector each CACHE_VALIDATION_INTERVAL_SECONDS.
        self._profile_sources: Dict[str, Tuple[Any, ...]] = {}
        # Dense backend the base index was built for (pgvector backends keep no vectors in RAM).
        self._cache_backend: Optional[str] = None
        self._cache_holds_vectors: Optional[bool] = None  # whether the base matrix holds the MiniLM vectors
        # chunk_id -> row position, per metadata list (pgvector results are mapped back by chunk id).
        self._positions: Dict[str, Tuple[Any, Dict[str, int]]] = {}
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
        self._profile_build_lock = threading.Lock()  # one profile-matrix build at a time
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
            self._query_embedding_cache.clear()
            self._profile_caches.clear()
            self._profile_sources.clear()
            self._positions.clear()
        embedding_service.clear_query_cache()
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
        try:
            # Publishing or rolling back knowledge changes what is searchable without changing the chunk count;
            # every such change adds a knowledge version, so each process notices it and rebuilds.
            knowledge_version = db.query(func.max(KnowledgeVersion.number)).scalar()
        except (IndexError, AttributeError, TypeError):
            knowledge_version = None
        if knowledge_version is None:
            return count, newest
        return count, newest, knowledge_version

    @staticmethod
    def _hidden_document_ids(db: Session) -> frozenset:
        """Documents that exist but are not published ('staged', 'superseded', 'rolled_back')."""
        try:
            rows = db.query(Document.id).filter(Document.kb_state != "active").all()
        except (IndexError, AttributeError, TypeError, ValueError):
            return frozenset()  # minimal stand-in sessions in unit tests
        return frozenset(row[0] for row in rows)

    @staticmethod
    def _sidecar_signature(db: Session, profile_key: str) -> Optional[Tuple[int, Any]]:
        """(row count, newest created_at) of a profile's sidecar vectors. Backfill replaces a stale row by
        delete + insert, so any change moves the count or the newest timestamp. None = cannot tell."""
        try:
            count, newest = db.query(func.count(ChunkEmbedding.id), func.max(ChunkEmbedding.created_at)).filter(
                ChunkEmbedding.embedding_key == profile_key).one()
        except (IndexError, AttributeError, TypeError, ValueError):
            return None  # minimal stand-in sessions in unit tests
        return int(count or 0), newest

    def warm_cache(self, session_factory=None) -> None:
        """Build the chunk index now, with its own session, so no user request has to wait for it."""
        if session_factory is None:
            from backend.app.database import SessionLocal
            session_factory = SessionLocal
        try:
            with session_factory() as db:
                self._get_cache(db)
                profile_key = settings.RAG_DENSE_EMBEDDING_PROFILE
                if profile_key != "minilm":
                    self._get_profile_cache(db, profile_key)
        except Exception as exc:
            logger.warning("Retrieval cache warm-up failed (%s); the next query builds it instead.", type(exc).__name__)

    def index_ready(self) -> bool:
        """True once the lexical/identifier index and, for a dense profile, its matrix are installed."""
        with self._cache_lock:
            if self._cache_chunks is None:
                return False
            profile_key = settings.RAG_DENSE_EMBEDDING_PROFILE
            return profile_key == "minilm" or profile_key in self._profile_caches

    def coverage_snapshot(self) -> Dict[str, Any]:
        """Dense-vector coverage of the installed index (in-memory figures; no database query)."""
        with self._cache_lock:
            total = len(self._cache_chunks) if self._cache_chunks is not None else None
            base_compatible = (sum(1 for m in self._cache_chunks if m.get("embedding_compatible"))
                               if self._cache_chunks is not None else None)
            profiles = dict(self._profile_coverage)
        return {"indexed_chunks": total, "base_compatible": base_compatible, "profiles": profiles}

    def warm_up_running(self) -> bool:
        """True while a scheduled cache warm-up is pending or running (it finished, successfully or not, otherwise)."""
        with self._warm_lock:
            timer = self._warm_timer
        return timer is not None and timer.is_alive()

    def schedule_warm_up(self, delay: float = 0.0) -> None:
        """Warm the cache in a background thread after `delay` seconds; a newer call replaces a pending one."""
        with self._warm_lock:
            if self._warm_timer is not None:
                self._warm_timer.cancel()
            self._warm_timer = threading.Timer(delay, self.warm_cache)
            self._warm_timer.daemon = True
            self._warm_timer.start()

    def _revalidate_index(self, db: Session) -> None:
        """Run the throttled corpus check of _get_cache() before a result-cache lookup.

        A result-cache hit never reaches _get_cache(), which is where chunks changed by another process (the
        ingestion worker re-indexing a document) are noticed. Without this, repeated identical questions never
        scheduled the background refresh and kept citing a re-processed document's deleted chunks until some new
        question arrived (2026-12-25 staging). Inside CACHE_VALIDATION_INTERVAL_SECONDS this makes no database
        query, and nothing is built here while no index is installed."""
        with self._cache_lock:
            installed = self._cache_chunks is not None
        if installed:
            self._get_cache(db)

    @staticmethod
    def _base_vectors_wanted() -> bool:
        """The base index holds the MiniLM vectors only when they rank: memory backend and MiniLM profile."""
        return (dense_backends.dense_backend() == dense_backends.MEMORY
                and settings.RAG_DENSE_EMBEDDING_PROFILE == "minilm")

    def _get_cache(self, db: Session, force_rebuild: bool = False):
        with self._cache_lock:
            if (self._cache_chunks is not None and self._cache_backend is not None
                    and self._cache_backend != dense_backends.dense_backend()):
                force_rebuild = True  # matrix shape depends on the backend (none for pgvector)
            if (self._cache_chunks is not None and self._cache_holds_vectors is not None
                    and self._cache_holds_vectors != self._base_vectors_wanted()):
                force_rebuild = True  # the dense profile changed (e.g. a rollback to MiniLM needs its vectors)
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
        backend = dense_backends.dense_backend()
        # The base 384-d MiniLM vectors rank only when MiniLM is the dense profile; with BGE-M3 the profile matrix
        # ranks and these were loaded for nothing (2026-12-24 audit: ~1.5 KB per chunk of unused memory and load
        # time on every rebuild). The lexical and identifier indexes below are built either way.
        keep_vectors = self._base_vectors_wanted()
        chunk_query = db.query(DocumentChunk)
        if not keep_vectors:
            chunk_query = chunk_query.options(defer(DocumentChunk.embedding))  # PostgreSQL scores, or not used
        all_chunks = chunk_query.order_by(DocumentChunk.insertion_order).all()
        # Access groups per document; changing them must call invalidate_cache() (F-01).
        doc_groups = {
            doc_id: frozenset(groups or ())
            for doc_id, groups in db.query(Document.id, Document.allowed_groups).all()
        }
        # Only published documents are searchable: a Knowledge Intelligence update stays 'staged' until it passes
        # validation, and superseded or rolled-back documents are kept but never retrieved (publishing adds a
        # knowledge version, which moves the corpus signature and rebuilds this index).
        hidden_docs = self._hidden_document_ids(db)
        if hidden_docs:
            all_chunks = [c for c in all_chunks if c.document_id not in hidden_docs]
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

        # Stored model names are compared canonically: "all-MiniLM-L6-v2" and its full Hub id are one model.
        running_model = canonical_model_id(embedding_service.embedding_model)
        canonical_names: Dict[Optional[str], str] = {}
        for idx, c in enumerate(all_chunks):
            if keep_vectors:
                emb = c.embedding
                if emb is not None and len(emb) == dim:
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

            doc_mods_list = detect_sap_modules(f"{c.document_name or ''} {c.section or ''}")
            content_mods_list = detect_sap_modules(chunk_text)
            doc_mods = frozenset(doc_mods_list)
            all_mods = doc_mods | frozenset(content_mods_list)
            primary_mod = (doc_mods_list[0] if doc_mods_list else (content_mods_list[0] if content_mods_list else "General"))

            chunks_meta.append({
                "chunk_id": c.id,
                "document_id": c.document_id,
                "document_name": c.document_name,
                "page_number": c.page_number,
                "section": c.section or f"Page {c.page_number}",
                "chunk_text": chunk_text,
                # Lowercased once here; BM25 and coverage scoring read it for every query term.
                "text_lower": text_lower,
                "token_counts": Counter(tokens),
                "tech_ids": tech_ids,
                "doc_modules": doc_mods,
                "modules": all_mods,
                "module": primary_mod,
                "allowed_groups": doc_groups.get(c.document_id, frozenset()),
                "provenance_tier": doc_tiers.get(c.document_id, "self_authored"),
                "sap_release": doc_releases.get(c.document_id),
                "is_off_domain": self._is_off_domain_doc(c.document_name),
                "embedding_compatible": (
                    (canonical_names.get(c.embedding_model)
                     or canonical_names.setdefault(c.embedding_model, canonical_model_id(c.embedding_model)))
                    == running_model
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

        if keep_vectors:
            matrix = np.array(vecs, dtype=np.float32) if vecs else np.zeros((0, dim), dtype=np.float32)
        else:
            matrix = np.zeros((N, 0), dtype=np.float32)  # rows = chunks, no vectors held
        built = (chunks_meta, matrix, dict(token_to_indices), dict(tech_to_indices), doc_lengths_arr,
                 avg_len, idf_dict)
        with self._cache_lock:
            if self._cache_generation != generation:
                return built
            self._cache_chunks = chunks_meta
            self._cache_matrix = matrix
            self._cache_backend = backend
            self._cache_holds_vectors = keep_vectors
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
        base = self._get_cache(db)
        now = time.monotonic()
        with self._cache_lock:
            # Capture the version after _get_cache(): the first call may build and install
            # the baseline index, which increments _index_version.
            index_version = self._index_version
            base_is_current = self._cache_chunks is base[0]
            cached = self._profile_caches.get(profile_key)
            if not force and cached is not None and now - cached[-1] < CACHE_VALIDATION_INTERVAL_SECONDS:
                return cached[:-1]

        backend = dense_backends.dense_backend()
        keep_vectors = backend == dense_backends.MEMORY
        sidecar_signature = self._sidecar_signature(db, profile_key)
        if not force and sidecar_signature is not None:
            with self._cache_lock:
                cached = self._profile_caches.get(profile_key)
                source = self._profile_sources.get(profile_key)
                if (cached is not None and source is not None and source[0] is base[0]
                        and source[1] == sidecar_signature and source[2] == backend
                        and self._cache_chunks is base[0]):
                    # Unchanged since the matrix was built: extend its validity instead of reloading it.
                    self._profile_caches[profile_key] = (*cached[:-1], now)
                    return cached[:-1]

        if not force:
            with self._cache_lock:
                cached = self._profile_caches.get(profile_key)
                source = self._profile_sources.get(profile_key)
                if cached is not None and source is not None and source[2] == backend:
                    # (A matrix built for another dense backend has another shape: never served.)
                    # Out of date (new vectors from the worker, or a rebuilt base index): keep answering from
                    # it, as _get_cache() does, and rebuild in the background. Building it here loaded every
                    # 1024-d vector on the chat request thread, once per concurrent request (2026-12-24 audit).
                    self._profile_caches[profile_key] = (*cached[:-1], now)
                    stale = cached[:-1]
                else:
                    stale = None
            if stale is not None:
                self.schedule_index_refresh()
                return stale

        with self._cache_lock:
            seen = self._profile_caches.get(profile_key)
        with self._profile_build_lock:
            if not force:
                with self._cache_lock:
                    cached = self._profile_caches.get(profile_key)
                    if cached is not None and cached is not seen:
                        return cached[:-1]  # another caller built it while this one waited
            return self._build_profile_cache(db, profile_key, base, index_version, base_is_current,
                                             backend, keep_vectors, sidecar_signature, now)

    def _build_profile_cache(self, db: Session, profile_key: str, base, index_version: int, base_is_current: bool,
                             backend: str, keep_vectors: bool, sidecar_signature, now: float):
        """Loads the profile's vectors and installs the matrix unless the base index changed meanwhile."""
        # pgvector backends score vectors in PostgreSQL: load compatibility metadata only (no 1024-d arrays).
        vector_column = ChunkEmbedding.embedding if keep_vectors else ChunkEmbedding.dimensions
        profile_rows = db.query(
            ChunkEmbedding.chunk_id, vector_column, ChunkEmbedding.dimensions,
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
        matrix = np.zeros((len(meta), dim if keep_vectors else 0), dtype=np.float32)
        compatible_count = 0
        for chunk_id, raw_vector, dimensions, model_name, revision, embedding_version, preprocessing in profile_rows:
            idx = index_by_chunk.get(chunk_id)
            if idx is None or dimensions != dim:
                continue
            if (model_name != profile.model or revision != profile.revision or embedding_version != profile.version
                    or preprocessing != profile.preprocessing):
                continue
            if not keep_vectors:
                meta[idx]["embedding_compatible"] = True
                compatible_count += 1
                continue
            if len(raw_vector) != dim:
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
        with self._cache_lock:
            self._profile_coverage[profile_key] = {
                "compatible": compatible_count, "indexed_chunks": len(meta),
                "missing_or_incompatible": len(meta) - compatible_count,
            }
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
            if (
                base_is_current
                and self._index_version == index_version
                and self._cache_chunks is base[0]
            ):  # do not install a profile matrix built from an index replaced meanwhile
                self._profile_caches[profile_key] = profile_cache
                self._profile_sources[profile_key] = (base[0], sidecar_signature, backend)
                stale_keys = [
                    key for key in self._query_result_cache
                    if len(key) > 4 and key[4] == profile_key
                ]
                for key in stale_keys:
                    self._query_result_cache.pop(key, None)
        return profile_cache[:-1]

    def get_last_metrics(self) -> Dict[str, Any]:
        """Return stage-wise timing and cache-hit metrics for the most recent search on this thread."""
        return dict(getattr(self._metrics_local, "last", None) or {})

    def _set_last_metrics(self, metrics: Dict[str, Any], kind: str = "single") -> None:
        self._metrics_local.last = metrics
        # Every hybrid search ends here: its time, by kind and result-cache use, reaches the metrics (Phase 3).
        observe_search(kind, bool(metrics.get("cache_hit")), float(metrics.get("total_ms") or 0) / 1000)

    @staticmethod
    def _normalize_vector(raw_vec: Any) -> np.ndarray:
        vec = np.array(raw_vec, dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        return (vec / norm) if norm > 0 else vec

    @staticmethod
    def _is_off_domain_doc(document_name: Optional[str]) -> bool:
        try:
            from backend.app.corpus.tier_definitions import DOCUMENT_TIER_MAPPING
            return bool(DOCUMENT_TIER_MAPPING.get(document_name or "", {}).get("is_off_domain", False))
        except Exception:
            return False

    @staticmethod
    def _embedding_identity(profile_key: str) -> Tuple[str, str]:
        """Return the model identity and version for the selected embedding profile."""
        if profile_key == "minilm":
            return (
                str(embedding_service.embedding_model),
                str(embedding_service.embedding_version),
            )

        profile = get_profile(profile_key)
        return (
            f"{profile.model}@{profile.revision}",
            str(profile.version),
        )

    def _get_query_vectors(self, profile_key: str, processed_queries: List[str]) -> Tuple[List[np.ndarray], int]:
        """Return normalized query vectors, reusing _query_embedding_cache and batching misses."""
        vectors: Dict[str, np.ndarray] = {}
        misses: List[str] = []
        emb_id = self._embedding_identity(profile_key)
        with self._cache_lock:
            for q in processed_queries:
                if q in vectors:
                    continue
                cached = self._query_embedding_cache.get((profile_key, emb_id, q))
                if cached is not None:
                    vectors[q] = cached
                elif q not in misses:
                    misses.append(q)

        hits = len(processed_queries) - len(misses)
        if misses:
            if profile_key == "minilm":
                if len(misses) == 1:
                    raw_list = [embedding_service.embed_text(misses[0])]
                else:
                    # Query embeddings are interactive work, also when several are computed together.
                    from backend.app.services.embedding_scheduler import INTERACTIVE
                    raw_list = embedding_service.embed_batch(misses, priority=INTERACTIVE)
            else:
                raw_list = embedding_service.embed_profile_batch(profile_key, misses, query=True)

            with self._cache_lock:
                for q, raw in zip(misses, raw_list):
                    vec = self._normalize_vector(raw)
                    if len(self._query_embedding_cache) >= 512:
                        self._query_embedding_cache.pop(next(iter(self._query_embedding_cache)))
                    self._query_embedding_cache[(profile_key, emb_id, q)] = vec
                    vectors[q] = vec

        return [vectors[q] for q in processed_queries], hits

    def _query_vectors_or_fallback(self, profile_key: str, queries: List[str]):
        """Query vectors, or (None, 0) when lexical-only retrieval is permitted.

        A model that is still loading (cold start) always gives lexical-only retrieval, logged and counted, so a
        request never waits for the load. Outside a fallback scope every other failure propagates (chat fails
        loudly). Inside it, a transient overload or timeout is retried once after a short pause; a remaining
        failure is recorded on the scope's tracker and counted, so the caller can label its output as degraded."""
        tracker = _LEXICAL_FALLBACK.get()
        try:
            vectors, hits = self._get_query_vectors(profile_key, queries)
        except Exception as exc:
            if tracker is None:
                from backend.app.services.embedding_model_loader import ModelStillLoading
                if not isinstance(exc, ModelStillLoading):
                    raise
                with _DEGRADED_LOCK:
                    _DEGRADED_COUNTS[type(exc).__name__] += 1
                logger.warning("Dense retrieval skipped: the embedding model is still loading; lexical-only "
                               "evidence for this search.")
                return None, 0
            from backend.app.services.embedding_scheduler import EmbeddingUnavailable
            if isinstance(exc, EmbeddingUnavailable):
                time.sleep(0.5)
                try:
                    vectors, hits = self._get_query_vectors(profile_key, queries)
                    tracker.dense_searches += 1
                    return vectors, hits
                except Exception as retry_exc:
                    exc = retry_exc
            tracker.lexical_only_searches += 1
            tracker.failure_types.append(type(exc).__name__)
            with _DEGRADED_LOCK:
                _DEGRADED_COUNTS[type(exc).__name__] += 1
            logger.warning("Dense retrieval unavailable; lexical-only evidence for this search (%s).",
                           type(exc).__name__)
            return None, 0
        if tracker is not None:
            tracker.dense_searches += 1
        return vectors, hits

    def _chunk_positions(self, profile_key: str, cached_meta: List[Dict[str, Any]]) -> Dict[str, int]:
        with self._cache_lock:
            entry = self._positions.get(profile_key)
            if entry is not None and entry[0] is cached_meta:
                return entry[1]
        positions = {meta["chunk_id"]: idx for idx, meta in enumerate(cached_meta)}
        with self._cache_lock:
            self._positions[profile_key] = (cached_meta, positions)
        return positions

    def _database_dense(self, db: Session, profile_key: str, query_vector: np.ndarray,
                        cached_meta: List[Dict[str, Any]], allowed_groups: Optional[FrozenSet[str]],
                        document_filter: Optional[str], k: int):
        """Dense scores from PostgreSQL: (sims, known mask, fill callback for candidates of other channels).

        Chunks absent from this process's index (added since it was built) are ignored, as with the memory
        backend. The caller intersects `known` with the in-memory eligibility mask (authoritative access check).
        """
        positions = self._chunk_positions(profile_key, cached_meta)
        limit = max(int(getattr(settings, "RAG_PGVECTOR_CANDIDATES", 200)), max(60, k * 4))
        sims = np.zeros(len(cached_meta), dtype=np.float32)
        known = np.zeros(len(cached_meta), dtype=bool)
        for chunk_id, similarity in dense_backends.nearest(
                db, profile_key, query_vector, limit=limit, allowed_groups=allowed_groups,
                document_filter=document_filter):
            idx = positions.get(chunk_id)
            if idx is not None:
                sims[idx] = similarity
                known[idx] = True

        def fill(indices: List[int]) -> Dict[int, float]:
            wanted = [cached_meta[idx]["chunk_id"] for idx in indices if not known[idx]]
            found = dense_backends.similarities_for(db, profile_key, query_vector, wanted)
            return {positions[chunk_id]: value for chunk_id, value in found.items() if chunk_id in positions}

        return sims, known, fill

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
        t_start = time.perf_counter()
        k = top_k or settings.TOP_K
        processed_query = self.preprocess_query(query)
        groups_key = None if allowed_groups is None else tuple(sorted(allowed_groups))
        profile_key = settings.RAG_DENSE_EMBEDDING_PROFILE

        cache_q = self._canonical_cache_query(processed_query)
        cache_key = (
            cache_q, document_filter, groups_key,
            settings.INCLUDE_SELF_AUTHORED_DOCS, profile_key,
            getattr(settings, "EXCLUDE_OFF_DOMAIN_DOCS", False),
        )
        self._revalidate_index(db)
        with self._cache_lock:
            cached_entry = self._query_result_cache.get(cache_key)
            if cached_entry is not None:
                stored_k, cached_results = cached_entry
                if (
                    stored_k == k
                    or (stored_k >= k and max(60, stored_k * 4) == max(60, k * 4))
                    or len(cached_results) < stored_k
                ):
                    out = [dict(item) for item in cached_results[:k]]
                    self._set_last_metrics({
                        "cache_hit": True,
                        "embedding_cache_hit": True,
                        "embed_ms": 0.0,
                        "cache_load_ms": 0.0,
                        "dense_ms": 0.0,
                        "bm25_ms": 0.0,
                        "tech_id_ms": 0.0,
                        "rrf_dedup_ms": 0.0,
                        "total_ms": round((time.perf_counter() - t_start) * 1000.0, 3),
                        "result_count": len(out),
                    })
                    return out
            generation = self._cache_generation

        t_embed = time.perf_counter()
        emb_hits = 0
        vectors, emb_hits = self._query_vectors_or_fallback(profile_key, [processed_query])
        query_vector = vectors[0] if vectors is not None else None
        embed_ms = (time.perf_counter() - t_embed) * 1000.0

        t_cache = time.perf_counter()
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
        cache_load_ms = (time.perf_counter() - t_cache) * 1000.0
        with self._cache_lock:
            # _get_cache() can install the first index and increment _index_version.
            # Capture the installed version and sorted_tokens atomically after loading.
            index_version = self._index_version
            sorted_tokens = self._cache_sorted_tokens

        if not cached_meta or cached_matrix.shape[0] == 0:
            self._set_last_metrics({
                "cache_hit": False,
                "embedding_cache_hit": emb_hits > 0,
                "embed_ms": round(embed_ms, 3),
                "cache_load_ms": round(cache_load_ms, 3),
                "dense_ms": 0.0,
                "bm25_ms": 0.0,
                "tech_id_ms": 0.0,
                "rrf_dedup_ms": 0.0,
                "total_ms": round((time.perf_counter() - t_start) * 1000.0, 3),
                "result_count": 0,
            })
            return []

        exclude_off_domain = getattr(settings, "EXCLUDE_OFF_DOMAIN_DOCS", False)
        eligible = np.fromiter(
            (
                document_visible(meta["allowed_groups"], allowed_groups)
                and (settings.INCLUDE_SELF_AUTHORED_DOCS or meta["provenance_tier"] != "self_authored")
                and (not exclude_off_domain or not meta.get("is_off_domain", False))
                and (not document_filter or meta["document_name"] == document_filter)
                for meta in cached_meta
            ),
            dtype=bool,
            count=len(cached_meta),
        )
        if not eligible.any():
            self._set_last_metrics({
                "cache_hit": False,
                "embedding_cache_hit": emb_hits > 0,
                "embed_ms": round(embed_ms, 3),
                "cache_load_ms": round(cache_load_ms, 3),
                "dense_ms": 0.0,
                "bm25_ms": 0.0,
                "tech_id_ms": 0.0,
                "rrf_dedup_ms": 0.0,
                "total_ms": round((time.perf_counter() - t_start) * 1000.0, 3),
                "result_count": 0,
            })
            return []

        if query_vector is not None:
            dense_eligible = eligible & np.fromiter(
                (meta["embedding_compatible"] for meta in cached_meta),
                dtype=bool,
                count=len(cached_meta),
            )
            t_dense = time.perf_counter()
            fill_sims = None
            if dense_backends.uses_database():
                sims, known, fill_sims = self._database_dense(
                    db, profile_key, query_vector, cached_meta, allowed_groups, document_filter, k)
                dense_eligible &= known
            else:
                sims = cached_matrix @ query_vector
            dense_ms = (time.perf_counter() - t_dense) * 1000.0
        else:
            # Lexical-only fallback: BM25 and exact-identifier channels remain active.
            dense_eligible = np.zeros(len(cached_meta), dtype=bool)
            sims = np.zeros(len(cached_meta), dtype=np.float32)
            fill_sims = None
            dense_ms = 0.0

        results, stage_ms = self._rank_and_fuse_single(
            processed_query=processed_query,
            k=k,
            sims=sims,
            fill_sims=fill_sims,
            eligible=eligible,
            dense_eligible=dense_eligible,
            cached_meta=cached_meta,
            token_index=token_index,
            tech_index=tech_index,
            sorted_tokens=sorted_tokens,
            doc_lengths=doc_lengths,
            avg_doc_len=avg_doc_len,
            idf_dict=idf_dict,
        )

        if query_vector is not None:
            with self._cache_lock:
                if profile_key != "minilm":
                    active_profile_cache = self._profile_caches.get(profile_key)
                    cache_is_current = (
                        active_profile_cache is not None
                        and active_profile_cache[0] is cached_meta
                    )
                else:
                    cache_is_current = self._cache_chunks is cached_meta
                if (
                    self._cache_generation == generation
                    and self._index_version == index_version
                    and cache_is_current
                ):
                    if len(self._query_result_cache) >= 512:
                        self._query_result_cache.pop(next(iter(self._query_result_cache)))
                    self._query_result_cache[cache_key] = (k, results)

        self._set_last_metrics({
            "cache_hit": False,
            "embedding_cache_hit": emb_hits > 0,
            "embed_ms": round(embed_ms, 3),
            "cache_load_ms": round(cache_load_ms, 3),
            "dense_ms": round(dense_ms + stage_ms["dense_select_ms"], 3),
            "bm25_ms": round(stage_ms["bm25_ms"], 3),
            "tech_id_ms": round(stage_ms["tech_id_ms"], 3),
            "rrf_dedup_ms": round(stage_ms["rrf_dedup_ms"], 3),
            "total_ms": round((time.perf_counter() - t_start) * 1000.0, 3),
            "result_count": len(results),
        })
        return [dict(item) for item in results]

    def batch_hybrid_search(
        self,
        db: Session,
        queries: List[str],
        top_k: Optional[int] = None,
        document_filter: Optional[str] = None,
        allowed_groups: Optional[FrozenSet[str]] = None,
    ) -> List[List[Dict[str, Any]]]:
        """Execute multiple sequential/aspect queries with shared cache reuse, batched embedding, and batched GEMM."""
        if not queries:
            return []
        t_start = time.perf_counter()
        k = top_k or settings.TOP_K
        groups_key = None if allowed_groups is None else tuple(sorted(allowed_groups))
        profile_key = settings.RAG_DENSE_EMBEDDING_PROFILE
        processed = [self.preprocess_query(q) for q in queries]

        outputs: List[Optional[List[Dict[str, Any]]]] = [None] * len(queries)
        miss_positions: Dict[str, List[int]] = defaultdict(list)

        exclude_off_domain = getattr(settings, "EXCLUDE_OFF_DOMAIN_DOCS", False)
        self._revalidate_index(db)
        with self._cache_lock:
            generation = self._cache_generation
            for idx, pq in enumerate(processed):
                canon_q = self._canonical_cache_query(pq)
                ckey = (canon_q, document_filter, groups_key, settings.INCLUDE_SELF_AUTHORED_DOCS, profile_key, exclude_off_domain)
                cached_entry = self._query_result_cache.get(ckey)
                if cached_entry is not None:
                    stored_k, cached_results = cached_entry
                    if (
                        stored_k == k
                        or (stored_k >= k and max(60, stored_k * 4) == max(60, k * 4))
                        or len(cached_results) < stored_k
                    ):
                        outputs[idx] = [dict(item) for item in cached_results[:k]]
                        continue
                miss_positions[pq].append(idx)

        if not miss_positions:
            self._set_last_metrics({
                "batch_size": len(queries),
                "cache_hits": len(queries),
                "cache_hit": True,
                "dense_ms": 0.0,
                "bm25_ms": 0.0,
                "tech_id_ms": 0.0,
                "rrf_dedup_ms": 0.0,
                "total_ms": round((time.perf_counter() - t_start) * 1000.0, 3),
            }, kind="batch")
            return [out or [] for out in outputs]

        unique_misses = list(miss_positions.keys())
        t_embed = time.perf_counter()
        emb_hits = 0
        vectors, emb_hits = self._query_vectors_or_fallback(profile_key, unique_misses)
        embed_ms = (time.perf_counter() - t_embed) * 1000.0

        t_cache = time.perf_counter()
        (
            cached_meta,
            cached_matrix,
            token_index,
            tech_index,
            doc_lengths,
            avg_doc_len,
            idf_dict
        ) = (
            self._get_cache(db) if profile_key == "minilm" or vectors is None else self._get_profile_cache(db, profile_key)
        )
        cache_load_ms = (time.perf_counter() - t_cache) * 1000.0
        with self._cache_lock:
            # As in hybrid_search(), capture index_version and sorted_tokens atomically.
            index_version = self._index_version
            sorted_tokens = self._cache_sorted_tokens

        if not cached_meta or cached_matrix.shape[0] == 0:
            return [out or [] for out in outputs]

        eligible = np.fromiter(
            (
                document_visible(meta["allowed_groups"], allowed_groups)
                and (settings.INCLUDE_SELF_AUTHORED_DOCS or meta["provenance_tier"] != "self_authored")
                and (not exclude_off_domain or not meta.get("is_off_domain", False))
                and (not document_filter or meta["document_name"] == document_filter)
                for meta in cached_meta
            ),
            dtype=bool,
            count=len(cached_meta),
        )
        if not eligible.any():
            return [out or [] for out in outputs]

        if vectors is not None:
            dense_eligible = eligible & np.fromiter(
                (meta["embedding_compatible"] for meta in cached_meta), dtype=bool, count=len(cached_meta)
            )
            t_dense = time.perf_counter()
            q_matrix = np.vstack(vectors)
            column_eligible: List[np.ndarray] = []
            column_fill: List[Optional[Callable]] = []
            if dense_backends.uses_database():
                sims_matrix = np.zeros((len(cached_meta), len(unique_misses)), dtype=np.float32)
                for col_idx in range(len(unique_misses)):
                    column, known, fill = self._database_dense(
                        db, profile_key, q_matrix[col_idx], cached_meta, allowed_groups, document_filter, k)
                    sims_matrix[:, col_idx] = column
                    column_eligible.append(dense_eligible & known)
                    column_fill.append(fill)
            else:
                sims_matrix = cached_matrix @ q_matrix.T
            dense_ms = (time.perf_counter() - t_dense) * 1000.0
        else:
            dense_eligible = np.zeros(len(cached_meta), dtype=bool)
            sims_matrix = np.zeros((len(cached_meta), len(unique_misses)), dtype=np.float32)
            column_eligible, column_fill = [], []
            dense_ms = 0.0

        bm25_total_ms = 0.0
        tech_total_ms = 0.0
        rrf_total_ms = 0.0
        dense_select_total_ms = 0.0
        for col_idx, pq in enumerate(unique_misses):
            results, stage_ms = self._rank_and_fuse_single(
                processed_query=pq,
                k=k,
                sims=sims_matrix[:, col_idx],
                fill_sims=column_fill[col_idx] if column_fill else None,
                eligible=eligible,
                dense_eligible=column_eligible[col_idx] if column_eligible else dense_eligible,
                cached_meta=cached_meta,
                token_index=token_index,
                tech_index=tech_index,
                sorted_tokens=sorted_tokens,
                doc_lengths=doc_lengths,
                avg_doc_len=avg_doc_len,
                idf_dict=idf_dict,
            )
            bm25_total_ms += stage_ms.get("bm25_ms", 0.0)
            tech_total_ms += stage_ms.get("tech_id_ms", 0.0)
            rrf_total_ms += stage_ms.get("rrf_dedup_ms", 0.0)
            dense_select_total_ms += stage_ms.get("dense_select_ms", 0.0)
            if vectors is not None:
                canon_q = self._canonical_cache_query(pq)
                ckey = (canon_q, document_filter, groups_key, settings.INCLUDE_SELF_AUTHORED_DOCS, profile_key, exclude_off_domain)
                with self._cache_lock:
                    if profile_key != "minilm":
                        active_profile_cache = self._profile_caches.get(profile_key)
                        cache_is_current = (
                            active_profile_cache is not None
                            and active_profile_cache[0] is cached_meta
                        )
                    else:
                        cache_is_current = self._cache_chunks is cached_meta
                    if (
                        self._cache_generation == generation
                        and self._index_version == index_version
                        and cache_is_current
                    ):
                        if len(self._query_result_cache) >= 512:
                            self._query_result_cache.pop(next(iter(self._query_result_cache)))
                        self._query_result_cache[ckey] = (k, results)
            for pos in miss_positions[pq]:
                outputs[pos] = [dict(item) for item in results]

        self._set_last_metrics({
            "batch_size": len(queries),
            "cache_hits": len(queries) - sum(len(v) for v in miss_positions.values()),
            "embedding_cache_hits": emb_hits,
            "embed_ms": round(embed_ms, 3),
            "cache_load_ms": round(cache_load_ms, 3),
            "dense_ms": round(dense_ms + dense_select_total_ms, 3),
            "bm25_ms": round(bm25_total_ms, 3),
            "tech_id_ms": round(tech_total_ms, 3),
            "rrf_dedup_ms": round(rrf_total_ms, 3),
            "total_ms": round((time.perf_counter() - t_start) * 1000.0, 3),
        }, kind="batch")
        return [out or [] for out in outputs]

    def _rank_and_fuse_single(
        self,
        *,
        processed_query: str,
        k: int,
        sims: np.ndarray,
        eligible: np.ndarray,
        dense_eligible: np.ndarray,
        fill_sims: Optional[Callable[[List[int]], Dict[int, float]]] = None,
        cached_meta: List[Dict[str, Any]],
        token_index: Dict[str, List[int]],
        tech_index: Dict[str, List[int]],
        sorted_tokens: Optional[List[str]],
        doc_lengths: np.ndarray,
        avg_doc_len: float,
        idf_dict: Dict[str, float],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, float]]:
        query_tokens = self.extract_query_tokens(processed_query)
        query_tech_ids = self.query_identifier_tokens(processed_query)
        query_modules = frozenset(detect_sap_modules(processed_query))
        CANDIDATES_PER_CHANNEL = max(60, k * 4)

        # CHANNEL 1: INDEPENDENT DENSE VECTOR RETRIEVAL
        t_d1 = time.perf_counter()
        normalized_sims = np.clip(sims, 0.0, 1.0)
        top_vec_indices = self._top_score_indices(
            normalized_sims, dense_eligible, CANDIDATES_PER_CHANNEL
        )
        vec_rank_map: Dict[int, int] = {}
        for rank, idx in enumerate(top_vec_indices, start=1):
            vec_rank_map[idx] = rank
        dense_select_ms = (time.perf_counter() - t_d1) * 1000.0

        # CHANNEL 2: INDEPENDENT LEXICAL BM25 RETRIEVAL (FULL CORPUS)
        t_bm25 = time.perf_counter()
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
                    token_counts = cached_meta[d_idx].get("token_counts")
                    tf = token_counts.get(tok, 0) if token_counts is not None else (
                        1 if contains_exact_word(cached_meta[d_idx]["text_lower"], tok) else 0
                    )
                    if tf <= 0:
                        continue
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
        bm25_ms = (time.perf_counter() - t_bm25) * 1000.0

        # CHANNEL 3: EXACT TECHNICAL IDENTIFIER RETRIEVAL
        t_tech = time.perf_counter()
        # An identifier is matched as a whole token of the lexical index (exact, any case) and, when the question
        # gives only the start of a long code, as the few codes that continue it. A chunk holding the exact
        # code outranks one holding only a continuation; ties go to the better BM25 score.
        tech_hits = defaultdict(float)
        per_id_hits: Dict[str, Dict[int, float]] = defaultdict(dict)
        for tid in query_tech_ids:
            exact_hits = set(tech_index.get(tid, ())) | set(token_index.get(tid, ()))
            for d_idx in exact_hits:
                if eligible[d_idx]:
                    tech_hits[d_idx] += 2.0
                    per_id_hits[tid][d_idx] = per_id_hits[tid].get(d_idx, 0.0) + 2.0
            for continuation in self._prefix_tokens(sorted_tokens, tid):
                for d_idx in token_index.get(continuation, ()):
                    if eligible[d_idx]:
                        tech_hits[d_idx] += 1.0
                        per_id_hits[tid][d_idx] = per_id_hits[tid].get(d_idx, 0.0) + 1.0

        tech_cap = max(30, len(query_tech_ids) * 4)
        if len(query_tech_ids) > 1:
            per_id_quota = max(3, tech_cap // len(query_tech_ids))
            selected_tech: List[Tuple[int, float]] = []
            seen_tech_idx: Set[int] = set()
            for tid in query_tech_ids:
                tid_ranked = sorted(
                    per_id_hits.get(tid, {}).items(),
                    key=lambda x: (-x[1], -bm25_scores.get(x[0], 0.0), x[0]),
                )
                for d_idx, _ in tid_ranked[:per_id_quota]:
                    if d_idx not in seen_tech_idx:
                        seen_tech_idx.add(d_idx)
                        selected_tech.append((d_idx, tech_hits[d_idx]))
            for d_idx, score in sorted(
                tech_hits.items(), key=lambda x: (-x[1], -bm25_scores.get(x[0], 0.0), x[0])
            ):
                if len(selected_tech) >= tech_cap:
                    break
                if d_idx not in seen_tech_idx:
                    seen_tech_idx.add(d_idx)
                    selected_tech.append((d_idx, score))
            sorted_tech = selected_tech[:tech_cap]
        else:
            sorted_tech = sorted(
                tech_hits.items(), key=lambda x: (-x[1], -bm25_scores.get(x[0], 0.0), x[0])
            )[:tech_cap]
        tech_rank_map: Dict[int, int] = {}
        for rank, (idx, _) in enumerate(sorted_tech, start=1):
            tech_rank_map[idx] = rank
        tech_id_ms = (time.perf_counter() - t_tech) * 1000.0

        # CHANNEL 4: RECIPROCAL RANK FUSION (RRF)
        t_rrf = time.perf_counter()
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
            if query_modules:
                meta = cached_meta[idx]
                if meta.get("doc_modules") and (meta["doc_modules"] & query_modules):
                    score += 0.002
                elif meta.get("modules") and (meta["modules"] & query_modules):
                    score += 0.001
            rrf_fused_scores[idx] = score

        sorted_candidates = sorted(rrf_fused_scores.items(), key=lambda x: (-x[1], x[0]))

        if fill_sims is not None:
            # Database dense backends return only their top candidates. Candidates found by the other channels
            # still need their exact cosine for the calibrated score (the memory backend has every value).
            t_fill = time.perf_counter()
            missing = [idx for idx in all_candidate_indices
                       if idx not in vec_rank_map and cached_meta[idx]["embedding_compatible"]]
            for idx, value in fill_sims(missing).items():
                normalized_sims[idx] = min(1.0, max(0.0, value))
            dense_select_ms += (time.perf_counter() - t_fill) * 1000.0

        # NEAR-DUPLICATE SUPPRESSION & CALIBRATED SCORES
        results: List[Dict[str, Any]] = []
        seen_passages: List[Tuple[Set[str], Set[str], Optional[str]]] = []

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
            c_tech_ids = set(meta.get("tech_ids") or ())
            c_release = meta.get("sap_release")
            # Include alphanumeric tokens, SAP identifiers, and release years so chunks differing in a T-code
            # (e.g., FP06 vs FP08) or release (2021 vs 2023) are preserved as distinct evidence.
            c_words = set(re.findall(r"\b[a-z0-9]{3,}\b", c_lower)) | c_tech_ids | set(
                re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b|\b(?:19|20)\d{2}\b", c_lower)
            )

            is_duplicate = False
            for prev_words, prev_tech_ids, prev_release in seen_passages:
                if c_release and prev_release and c_release != prev_release:
                    continue
                if c_tech_ids != prev_tech_ids and (c_tech_ids - prev_tech_ids or prev_tech_ids - c_tech_ids):
                    continue
                intersection = len(c_words & prev_words)
                union = len(c_words | prev_words)
                if union > 0 and (intersection / union) > 0.82:
                    is_duplicate = True
                    break

            if is_duplicate:
                continue

            seen_passages.append((c_words, c_tech_ids, c_release))

            c_token_counts = meta.get("token_counts")
            if query_tokens:
                if c_token_counts is not None:
                    matched_toks = sum(1 for token in query_tokens if token in c_token_counts)
                else:
                    matched_toks = sum(1 for token in query_tokens if contains_exact_word(c_lower, token))
                token_coverage = matched_toks / len(query_tokens)
            else:
                token_coverage = 0.5
            identifier_match = 1.0 if query_tech_ids and idx in tech_rank_map else 0.0
            phrase_match = (
                1.0 if len(query_tokens) > 1 and contains_exact_word(c_lower, " ".join(query_tokens[:3])) else 0.0
            )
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
                "module": meta.get("module", "General"),
                "modules": sorted(meta.get("modules", ())),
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

        rrf_dedup_ms = (time.perf_counter() - t_rrf) * 1000.0
        return results, {
            "dense_select_ms": dense_select_ms,
            "bm25_ms": bm25_ms,
            "tech_id_ms": tech_id_ms,
            "rrf_dedup_ms": rrf_dedup_ms,
        }

    def knows_identifier(self, identifier: str) -> Optional[bool]:
        """Does any published chunk contain `identifier` (or a longer name that contains it, so a wildcard such as
        FKKBIX_* is known)? None when the index is not built or empty: then nothing can be said. In-memory only; it
        answers yes or no for a code the caller already has and never returns passages."""
        with self._cache_lock:
            chunks = self._cache_chunks
        if not chunks:
            return None
        needle = (identifier or "").lower()
        return any(needle in chunk["text_lower"] for chunk in chunks)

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
                if (
                    strong_brim_terms_in(m["chunk_text"])
                    or strong_brim_terms_in(m["document_name"])
                    or bool(detect_sap_modules(f"{m['document_name']} {m['chunk_text']}"))
                ):
                    return True
                checked += 1
                if checked >= max_chunks:
                    break
        return False

    def retrieve(self, db: Session, query: str, top_k: int = 15,
                 allowed_groups: Optional[FrozenSet[str]] = None) -> List[Dict[str, Any]]:
        """Standard retrieval interface delegating to hybrid search."""
        return self.hybrid_search(db, query, top_k=top_k, allowed_groups=allowed_groups)

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        if not text:
            return 0
        # Conservative WordPiece-aware estimate (~1.35x whitespace words, min chars/3.5)
        return max(1, int(max(len(text.split()) * 1.35, len(text) / 3.5)))

    @staticmethod
    def merge_same_page_siblings(
        ranked_chunks: List[Dict[str, Any]],
        page_siblings_map: Dict[Tuple[Any, int], List[Dict[str, Any]]],
        window: int = 1,
        max_tokens: int = 1800,
    ) -> List[Dict[str, Any]]:
        """Expand ranked chunks with adjacent same-(document_id, page_number) siblings.

        Preserves original retrieval rankings, avoids duplicates, never crosses
        document or page boundaries, and respects max_tokens for sibling additions.
        """
        if not ranked_chunks:
            return []
        win = max(0, int(window))
        budget = max(0, int(max_tokens))

        def _cid(item: Dict[str, Any]) -> Any:
            return item.get("chunk_id") if item.get("chunk_id") is not None else item.get("id")

        seen: Set[Any] = set()
        used_tokens = 0
        for item in ranked_chunks:
            cid = _cid(item)
            if cid is not None:
                seen.add(cid)
            used_tokens += RetrievalService._estimate_tokens(item.get("chunk_text") or "")

        expanded: List[Dict[str, Any]] = []
        for anchor in ranked_chunks:
            expanded.append(anchor)
            if win <= 0:
                continue
            doc_id = anchor.get("document_id")
            page_num = anchor.get("page_number")
            if doc_id is None or page_num is None:
                continue
            page_list = page_siblings_map.get((str(doc_id), int(page_num))) or []
            if not page_list:
                continue

            anchor_cid = _cid(anchor)
            anchor_pos = None
            for pos, sib in enumerate(page_list):
                if _cid(sib) == anchor_cid:
                    anchor_pos = pos
                    break
            if anchor_pos is None:
                continue

            for offset in range(1, win + 1):
                for pos in (anchor_pos - offset, anchor_pos + offset):
                    if pos < 0 or pos >= len(page_list):
                        continue
                    sib = page_list[pos]
                    scid = _cid(sib)
                    if scid in seen:
                        continue
                    # Strict boundary guard: identical document_id and page_number only
                    if str(sib.get("document_id")) != str(doc_id) or int(sib.get("page_number", -1)) != int(page_num):
                        continue
                    sib_toks = RetrievalService._estimate_tokens(sib.get("chunk_text") or "")
                    if budget > 0 and used_tokens + sib_toks > budget:
                        continue
                    seen.add(scid)
                    used_tokens += sib_toks
                    sib_copy = dict(sib)
                    sib_copy["is_sibling_expansion"] = True
                    sib_copy["sibling_of_chunk_id"] = anchor_cid
                    sib_copy.setdefault("source_type", "knowledge_base")
                    sib_copy.setdefault("score", anchor.get("score", 0.0))
                    sib_copy.setdefault("rerank_score", anchor.get("rerank_score", anchor.get("score", 0.0)))
                    expanded.append(sib_copy)
        return expanded

    def expand_evidence_with_siblings(
        self,
        db: Session,
        ranked_chunks: List[Dict[str, Any]],
        window: Optional[int] = None,
        max_tokens: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Query same-(document_id, page_number) chunks from DB in chunk order and expand."""
        if not ranked_chunks or db is None:
            return list(ranked_chunks or [])
        win = int(window if window is not None else getattr(settings, "RAG_SIBLING_EXPANSION_WINDOW", 1))
        budget = int(max_tokens if max_tokens is not None else getattr(settings, "RAG_SIBLING_EXPANSION_MAX_TOKENS", 1800))
        if win <= 0:
            return list(ranked_chunks)

        pairs = {
            (str(c["document_id"]), int(c["page_number"]))
            for c in ranked_chunks
            if c.get("document_id") is not None and c.get("page_number") is not None
        }
        if not pairs:
            return list(ranked_chunks)

        doc_ids = list({d for d, _ in pairs})
        pages = list({p for _, p in pairs})
        rows = (
            db.query(DocumentChunk, Document.filename, Document.sap_release, Document.source_tier)
            .join(Document, Document.id == DocumentChunk.document_id)
            .filter(DocumentChunk.document_id.in_(doc_ids), DocumentChunk.page_number.in_(pages))
            .order_by(DocumentChunk.document_id, DocumentChunk.page_number, DocumentChunk.insertion_order, DocumentChunk.id)
            .all()
        )
        page_map: Dict[Tuple[Any, int], List[Dict[str, Any]]] = defaultdict(list)
        for chunk, fname, sap_release, source_tier in rows:
            key = (str(chunk.document_id), int(chunk.page_number))
            if key not in pairs:
                continue
            page_map[key].append({
                "chunk_id": chunk.id,
                "document_id": chunk.document_id,
                "document_name": fname,
                "provenance_tier": source_tier or "self_authored",
                "sap_release": sap_release or None,
                "page_number": chunk.page_number,
                "section": chunk.section,
                "chunk_text": chunk.chunk_text,
                "snippet": (chunk.chunk_text or "")[:350],
                "source_type": "knowledge_base",
            })
        return self.merge_same_page_siblings(ranked_chunks, page_map, window=win, max_tokens=budget)


retrieval_service = RetrievalService()
