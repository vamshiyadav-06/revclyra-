"""Runs one ingestion task: extract -> chunk -> embed in page segments with a checkpoint after each, then promote.

PDFs are read SEGMENT_PAGES pages at a time straight from the file, so memory stays bounded however large the
document is. Each segment's chunks and the task's checkpoint (next_page, chunks_staged) are committed together,
so an interrupted task resumes at its next segment. Other formats are extracted whole, as before, in one segment.

Staged chunks are invisible to retrieval. Promotion replaces the document's chunks in one transaction: the chat
keeps answering from the previous version of a re-processed document until the new one is complete, and never
sees a half-indexed document. Chunking, metadata, embeddings and verification match the original pipeline.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Dict, List, Optional, Tuple

from sqlalchemy import and_, func, insert, select
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.database import NUL, NUL_REPLACEMENT
from backend.app.ingestion import task_queue as q
from backend.app.ingestion.embedding_cache import build_embed_cache_context, embedding_cache
from backend.app.ingestion.paths import document_file_path
from backend.app.ingestion.perf import (
    IngestionPerfTracker, bind_tracker, get_active_tracker, is_perf_enabled, measure_active,
)
from backend.app.models.chunk import DocumentChunk
from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.models.document import Document
from backend.app.models.ingestion import (
    IngestionStagedChunk, IngestionStagedEmbedding, IngestionTask, TASK_COMPLETED, utcnow,
)
from backend.app.security.log_safety import privacy_fingerprint
from backend.app.services.document_extractor import (
    PDFPageLimitError, clean_knowledge_text, extract_document, extract_knowledge_pdf_pages, extract_pdf_pages,
    open_knowledge_pdf_reader, pdf_page_count,
)
from backend.app.services.document_service import bind_document_metadata_cache, document_service
from backend.app.services.embedding_service import embedding_service
from backend.app.services.embedding_profiles import get_profile
from backend.app.services.embedding_storage import build_active_profile_rows
from backend.app.services.sap_release import record_document_release

logger = logging.getLogger("ingestion.executor")

EMBED_BATCH_SIZE = 64
# The embedding model already uses every core for one batch; running two batches at once only adds memory.
EMBED_LOCK = threading.Lock()

OUTCOME_COMPLETED = "completed"
OUTCOME_FAILED = "failed"
OUTCOME_RETRY = "retry"
OUTCOME_PAUSED = "paused"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_RELEASED = "released"
OUTCOME_LOST = "lost"


class PermanentError(ValueError):
    """Retrying cannot help (missing file, no readable text, page limit, corrupt file)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Interrupted(Exception):
    """The task must stop at this segment boundary; `action` is pause, cancel, release (shutdown) or lost."""

    def __init__(self, action: str):
        super().__init__(action)
        self.action = action


def classify_error(err: BaseException) -> tuple:
    """(error_code, permanent). Codes are generic; details stay in the server log."""
    if isinstance(err, PermanentError):
        return err.code, True
    if isinstance(err, PDFPageLimitError):
        return "PAGE_LIMIT_EXCEEDED", True
    if isinstance(err, (FileNotFoundError, IsADirectoryError)):
        return "FILE_MISSING", True
    if isinstance(err, (ValueError, UnicodeDecodeError)):
        return "EXTRACTION_FAILED", True
    if isinstance(err, MemoryError):
        return "OUT_OF_MEMORY", False
    return "PROCESSING_ERROR", False


class TaskContext:
    """What the executor needs from the worker that runs it."""

    def __init__(
        self,
        worker_id: str,
        check_control: Callable[[], Optional[str]] = lambda: None,
        wait_for_resources: Callable[[], bool] = lambda: False,
        on_index_changed: Callable[[], None] = lambda: None,
        worker_concurrency: int = 1,
        worker_active_slots: Callable[[], int] = lambda: 1,
    ):
        self.worker_id = worker_id
        # Returns None to continue, or "pause" / "cancel" / "release" / "lost".
        self.check_control = check_control
        self.wait_for_resources = wait_for_resources
        self.on_index_changed = on_index_changed
        self.worker_concurrency = worker_concurrency
        self.worker_active_slots = worker_active_slots


def _embed(texts: List[str]) -> List[List[float]]:
    tracker = get_active_tracker()
    if tracker is None:
        with EMBED_LOCK:
            return embedding_service.embed_batch(texts)
    t_wait = time.perf_counter()
    EMBED_LOCK.acquire()
    tracker.add_stage("embedding_lock_wait_s", time.perf_counter() - t_wait)
    try:
        t_emb = time.perf_counter()
        vectors = embedding_service.embed_batch(texts)
        tracker.add_stage("embedding_s", time.perf_counter() - t_emb)
        tracker.embeddings_generated += len(vectors)
        return vectors
    finally:
        EMBED_LOCK.release()


# Text formats that ingest.py splits on their markdown headings; the queue reads them the same way.
_HEADING_SPLIT_TEXT = {".txt", ".md", ".markdown"}
_START_SECTION: Tuple[str, str] = ("Overview", "")
_LEGACY_PAGE_SECTION = re.compile(r"^Page \d+$")


def _chunk_pages(pages: List[Dict], filename: str,
                 section_state: Tuple[str, str] = _START_SECTION) -> Tuple[List[Dict], Tuple[str, str]]:
    """Chunks cleaned pages with the detected chapter/section carried across pages, exactly as ingest.py does
    (audit AI-04: chunks used to get section "Page N"). Returns the chunks and the section state after the last
    page, which the next segment of the same document continues from."""
    annotated, section_state = document_service.annotate_sections(pages, *section_state)
    chunks: List[Dict] = []
    for page in annotated:
        text = page["text"]
        if not text or len(text.strip()) < 10:
            continue
        chunks.extend(document_service.chunk_page_text(
            text=text, page_number=page["page_number"], document_name=filename,
            active_section=page["active_section"], active_subsection=page["active_subsection"],
        ))
    return chunks, section_state


_RELEASE_FRONT_PAGES = 3  # release_for_document reads the first three pages


def _front_pages(path: Path, total_pages: int) -> List[Dict]:
    """The first pages release detection reads, for a task resumed before its segments covered them. A separate,
    bounded read (at most three pages) with the same reader and cleaner as the segments."""
    return extract_pdf_pages(path, 1, min(_RELEASE_FRONT_PAGES, total_pages), clean=clean_knowledge_text)


def _resume_section_state(db: Session, task: IngestionTask) -> Tuple[str, str]:
    """The section a resumed task continues with: that of its last staged chunk (committed with the checkpoint).
    Chunks staged by the old executor carry "Page N", which is not a heading, so those start from Overview."""
    row = db.execute(
        select(IngestionStagedChunk.section, IngestionStagedChunk.metadata_json)
        .where(IngestionStagedChunk.task_id == task.id)
        .order_by(IngestionStagedChunk.chunk_index.desc()).limit(1)
    ).first()
    if row is None or not row.section or _LEGACY_PAGE_SECTION.match(row.section):
        return _START_SECTION
    try:
        subsection = (json.loads(row.metadata_json or "{}") or {}).get("subsection", "") or ""
    except (TypeError, ValueError):
        subsection = ""
    return row.section, subsection


def _embed_batch_size() -> int:
    if getattr(settings, "INGESTION_PHASE2_BATCH_OPT_ENABLED", True):
        return max(1, int(getattr(settings, "INGESTION_EMBED_BATCH_SIZE", EMBED_BATCH_SIZE)))
    return EMBED_BATCH_SIZE


def _sanitize_nul(value: Optional[str]) -> Optional[str]:
    if isinstance(value, str) and NUL in value:
        return value.replace(NUL, NUL_REPLACEMENT)
    return value


def _embed_with_cache(
    texts: List[str],
    allowed_groups=None,
    use_cache: bool = True,
) -> List[List[float]]:
    if not texts:
        return []
    if not (use_cache and getattr(settings, "INGESTION_EMBED_CACHE_ENABLED", True)):
        return _embed(texts)
    tracker = get_active_tracker()
    try:
        ctx = build_embed_cache_context(allowed_groups, profile_key="minilm")
        t_lu = time.perf_counter()
        hits, misses, keys = embedding_cache.lookup_batch(texts, ctx)
        if tracker:
            tracker.add_stage("cache_lookup_s", time.perf_counter() - t_lu)
            tracker.cache_hits += len(hits)
    except Exception as err:
        logger.warning("Embedding cache lookup fallback triggered (%s)", type(err).__name__)
        return _embed(texts)

    if not misses:
        return [hits[i] for i in range(len(texts))]

    # Deduplicate repeated miss keys within this batch and re-check under EMBED_LOCK
    # so simultaneous workers do not recompute identical inputs.
    t_wait = time.perf_counter() if tracker else 0.0
    EMBED_LOCK.acquire()
    if tracker:
        tracker.add_stage("embedding_lock_wait_s", time.perf_counter() - t_wait)
    try:
        try:
            post_hits, _, _ = embedding_cache.lookup_batch([texts[i] for i in misses], ctx)
        except Exception:
            post_hits = {}
        still_missing_indices: List[int] = []
        for pos, orig_idx in enumerate(misses):
            if pos in post_hits:
                hits[orig_idx] = post_hits[pos]
            else:
                still_missing_indices.append(orig_idx)
        if tracker:
            tracker.cache_hits += len(post_hits)
            tracker.cache_misses += len(still_missing_indices)

        unique_keys: List[str] = []
        unique_texts: List[str] = []
        seen_key_to_vec_idx: Dict[str, int] = {}
        for orig_idx in still_missing_indices:
            k = keys[orig_idx]
            if k not in seen_key_to_vec_idx:
                seen_key_to_vec_idx[k] = len(unique_texts)
                unique_keys.append(k)
                unique_texts.append(texts[orig_idx])

        if unique_texts:
            t_emb = time.perf_counter() if tracker else 0.0
            computed = embedding_service.embed_batch(unique_texts)
            if tracker:
                tracker.add_stage("embedding_s", time.perf_counter() - t_emb)
                tracker.embeddings_generated += len(computed)
            if len(computed) != len(unique_texts):
                raise RuntimeError("Embedding service returned an unexpected vector count.")
            try:
                embedding_cache.store_batch(unique_keys, computed, ctx.embedding_dim)
            except Exception as err:
                logger.warning("Embedding cache store skipped (%s)", type(err).__name__)
            for orig_idx in still_missing_indices:
                hits[orig_idx] = computed[seen_key_to_vec_idx[keys[orig_idx]]]
    finally:
        EMBED_LOCK.release()
    return [hits[i] for i in range(len(texts))]


_USE_CACHE_LOCAL = threading.local()


def _stage_chunks(
    db: Session,
    task: IngestionTask,
    document: Document,
    chunks: List[Dict],
) -> int:
    """Embeds and stages chunks (not committed: the caller commits them with the checkpoint)."""
    start_index = task.chunks_staged
    tracker = get_active_tracker()
    batch_size = _embed_batch_size()
    use_cache = bool(getattr(_USE_CACHE_LOCAL, "enabled", True))
    use_bulk = bool(getattr(settings, "INGESTION_PHASE4_BULK_INSERT_ENABLED", True))
    bulk_bs = max(1, int(getattr(settings, "INGESTION_DB_BULK_BATCH_SIZE", 500)))
    allowed_groups = getattr(document, "allowed_groups", None)
    for offset in range(0, len(chunks), batch_size):
        batch = chunks[offset: offset + batch_size]
        texts = [c["chunk_text"] for c in batch]
        vectors = _embed_with_cache(texts, allowed_groups=allowed_groups, use_cache=use_cache)
        del texts
        if len(vectors) != len(batch):
            raise RuntimeError("Embedding service returned an unexpected vector count.")
        t_stage = time.perf_counter() if tracker else 0.0
        if use_bulk:
            mappings = []
            for j, chunk in enumerate(batch):
                meta = dict(chunk.get("metadata", {}))
                meta["document_id"] = document.id
                meta["filename"] = document.filename
                meta["file_type"] = document.file_type
                mappings.append({
                    "id": str(uuid.uuid4()),
                    "task_id": task.id,
                    "document_id": document.id,
                    "document_name": _sanitize_nul(document.filename),
                    "chunk_index": start_index + offset + j,
                    "page_number": chunk.get("page_number", 1),
                    "section": _sanitize_nul(chunk.get("section", "Section")),
                    "chunk_text": _sanitize_nul(chunk["chunk_text"]),
                    "metadata_json": _sanitize_nul(json.dumps(meta)),
                    "embedding": vectors[j],
                    "embedding_model": embedding_service.embedding_model,
                    "embedding_version": embedding_service.embedding_version,
                })
            for b_off in range(0, len(mappings), bulk_bs):
                db.execute(insert(IngestionStagedChunk), mappings[b_off: b_off + bulk_bs])
            del mappings
        else:
            for j, chunk in enumerate(batch):
                meta = dict(chunk.get("metadata", {}))
                meta["document_id"] = document.id
                meta["filename"] = document.filename
                meta["file_type"] = document.file_type
                db.add(IngestionStagedChunk(
                    id=str(uuid.uuid4()), task_id=task.id, document_id=document.id,
                    document_name=_sanitize_nul(document.filename),
                    chunk_index=start_index + offset + j, page_number=chunk.get("page_number", 1),
                    section=_sanitize_nul(chunk.get("section", "Section")),
                    chunk_text=_sanitize_nul(chunk["chunk_text"]),
                    metadata_json=_sanitize_nul(json.dumps(meta)), embedding=vectors[j],
                    embedding_model=embedding_service.embedding_model,
                    embedding_version=embedding_service.embedding_version,
                ))
        del vectors
        if tracker:
            tracker.add_stage("db_staging_s", time.perf_counter() - t_stage)
    return len(chunks)


def _checkpoint(ctx: TaskContext) -> None:
    """Segment boundary: renew the lease, obey pause/cancel/shutdown, and wait while resources are short."""
    with measure_active("checkpoint_s"):
        action = ctx.check_control()
    if action:
        raise Interrupted(action)
    with measure_active("resource_wait_s"):
        waited = ctx.wait_for_resources()
    if waited:
        with measure_active("checkpoint_s"):
            action = ctx.check_control()  # the wait may have been long: renew again and re-read the job state
        if action:
            raise Interrupted(action)


def _commit(db: Session, task: IngestionTask, ctx: TaskContext) -> None:
    """Commit only while this worker still holds the task (raises LeaseLost otherwise)."""
    tracker = get_active_tracker()
    with measure_active("db_insert_commit_s"):
        q.lock_owned(db, task.id, ctx.worker_id)
        db.commit()
    if tracker:
        tracker.sample_memory()


def _process_pdf(db: Session, task: IngestionTask, document: Document, path: Path, ctx: TaskContext) -> None:
    with open_knowledge_pdf_reader(path):
        if not task.total_pages:
            task.total_pages = pdf_page_count(path)
            document.page_count = task.total_pages
            _commit(db, task, ctx)
        # The SAP release is read from the name, title and first three pages, like ingest.py (audit AI-03). A fresh run
        # re-detects it (a re-processed document never keeps the previous version's release) from the front pages the
        # segment reads return anyway; only a task resumed before page 3 was read needs a separate front-page read.
        tracker = get_active_tracker()
        front_pages: Optional[List[Dict]] = None
        if task.next_page == 1:
            front_pages = []
        elif document.release_checked_at is None:
            with measure_active("metadata_calc_s"):
                record_document_release(document, _front_pages(path, task.total_pages))
        segment = max(1, settings.INGESTION_SEGMENT_PAGES)
        section_state = None
        while task.next_page <= task.total_pages:
            _checkpoint(ctx)
            first = task.next_page
            last = min(task.total_pages, first + segment - 1)
            if section_state is None:
                section_state = _START_SECTION if first == 1 else _resume_section_state(db, task)
            pages = extract_knowledge_pdf_pages(path, first, last)
            if front_pages is not None:
                front_pages.extend(page for page in pages if page.get("page", 0) <= _RELEASE_FRONT_PAGES)
                if len(front_pages) >= min(_RELEASE_FRONT_PAGES, task.total_pages):
                    with measure_active("metadata_calc_s"):
                        record_document_release(document, front_pages)
                    front_pages = None
            chunks, section_state = _chunk_pages(pages, document.filename, section_state)
            staged = _stage_chunks(db, task, document, chunks)
            task.chunks_staged += staged
            task.next_page = last + 1
            task.stage = f"Processed pages {first}-{last} of {task.total_pages}"
            document.stage = task.stage
            _commit(db, task, ctx)  # chunks and checkpoint together
            if tracker:
                tracker.pages_processed += len(pages)
                tracker.chunks_generated += len(chunks)
                tracker.log_segment(first, last, len(chunks))
            del pages, chunks


def _process_whole(db: Session, task: IngestionTask, document: Document, path: Path, ctx: TaskContext) -> None:
    if task.next_page > 1:
        return  # already staged before an interruption
    _checkpoint(ctx)
    task.stage = "Extracting document content..."
    document.stage = task.stage
    _commit(db, task, ctx)
    tracker = get_active_tracker()
    with measure_active("page_extraction_s"):
        file_bytes = path.read_bytes()
        if path.suffix.lower() in _HEADING_SPLIT_TEXT:
            # Text and Markdown: split on their headings into sections, exactly as ingest.py reads them (audit AI-03).
            pages = document_service.extract_text_file(path)
            extracted = {"page_count": len(pages) or 1}
            full_text = "\n\n".join(page["text"] for page in pages)
        else:
            extracted = extract_document(document.filename, file_bytes)
            pages = extracted.get("pages", []) or []
            full_text = extracted.get("text", "") or ""
    if not full_text or len(full_text.strip()) < 10:
        raise PermanentError("NO_READABLE_TEXT")
    if pages and "active_section" in pages[0]:
        chunks = [chunk for page in pages for chunk in document_service.chunk_page_text(
            text=page["text"], page_number=page["page_number"], document_name=document.filename,
            active_section=page["active_section"], active_subsection=page["active_subsection"],
        )]
    elif pages:
        chunks, _ = _chunk_pages(pages, document.filename)
    else:
        chunks = document_service.chunk_page_text(
            text=full_text, page_number=1, document_name=document.filename, active_section="Overview",
        )
    if not chunks:
        raise PermanentError("NO_READABLE_TEXT")
    with measure_active("metadata_calc_s"):
        record_document_release(document, pages)
    task.stage = "Creating embeddings..."
    document.stage = task.stage
    _commit(db, task, ctx)
    task.chunks_staged += _stage_chunks(db, task, document, chunks)
    if tracker:
        tracker.pages_processed += extracted.get("page_count", len(pages) or 1)
        tracker.chunks_generated += len(chunks)
    document.page_count = extracted.get("page_count", len(pages) or 1)
    document.file_size_bytes = len(file_bytes)
    task.total_pages = 1
    task.next_page = 2
    task.stage = f"Extracted {task.chunks_staged} chunks"
    document.stage = task.stage
    _commit(db, task, ctx)


def _profile_match(model, profile):
    """SQL conditions for a stored vector made by exactly this profile (the same fields retrieval compares)."""
    return (
        model.embedding_key == profile.key,
        model.model_name == profile.model,
        model.model_revision == profile.revision,
        model.embedding_version == profile.version,
        model.dimensions == profile.dimensions,
        model.preprocessing == profile.preprocessing,
    )


def _staged_embedding(staged_chunk_id: str, task_id: str, profile, vector) -> IngestionStagedEmbedding:
    return IngestionStagedEmbedding(
        staged_chunk_id=staged_chunk_id, task_id=task_id, embedding_key=profile.key, model_name=profile.model,
        model_revision=profile.revision, embedding_version=profile.version, dimensions=profile.dimensions,
        preprocessing=profile.preprocessing, embedding=vector,
    )


def _build_staged_profile_vectors(db: Session, task: IngestionTask, document: Document, ctx: TaskContext,
                                  profile, staged_rows, tracker) -> None:
    """Makes sure every staged chunk has a saved vector of the active profile, embedding only what is missing."""
    total = len(staged_rows)
    # Vectors saved by an earlier run under another profile (or another revision of it) can never be stored.
    db.query(IngestionStagedEmbedding).filter(
        IngestionStagedEmbedding.task_id == task.id, ~and_(*_profile_match(IngestionStagedEmbedding, profile)),
    ).delete(synchronize_session=False)
    done = set(db.execute(
        select(IngestionStagedEmbedding.staged_chunk_id).where(IngestionStagedEmbedding.task_id == task.id)
    ).scalars())
    pending = [row for row in staged_rows if row.id not in done]

    reused = 0
    if pending:
        # Text that did not change since the version being replaced keeps its vector (same profile, same text, same
        # vector: the profile embeds the chunk text alone). Read before anything is replaced.
        live = {}
        for text, vector in db.execute(
            select(DocumentChunk.chunk_text, ChunkEmbedding.embedding)
            .join(ChunkEmbedding, ChunkEmbedding.chunk_id == DocumentChunk.id)
            .where(DocumentChunk.document_id == document.id, *_profile_match(ChunkEmbedding, profile))
        ):
            live.setdefault(text, vector)
        if live:
            still_pending = []
            for row in pending:
                vector = live.get(row.chunk_text)
                if vector is None:
                    still_pending.append(row)
                else:
                    db.add(_staged_embedding(row.id, task.id, profile, vector))
                    reused += 1
            pending = still_pending
            if reused:
                _commit(db, task, ctx)
    if tracker:
        tracker.profile_embeddings_reused += len(done) + reused
    if done or reused:
        logger.info("task=%s search vectors: %d saved earlier, %d reused, %d to make",
                    task.id[:8], len(done), reused, len(pending))

    made = total - len(pending)
    for offset in range(0, len(pending), EMBED_BATCH_SIZE):
        if offset:
            _checkpoint(ctx)  # the first batch follows the checkpoint run_task makes just before _promote
        task.stage = f"Creating search vectors {made} of {total}"
        document.stage = task.stage
        _commit(db, task, ctx)
        # build_active_profile_rows reads only .id and .chunk_text.
        batch = [SimpleNamespace(id=row.id, chunk_text=row.chunk_text)
                 for row in pending[offset: offset + EMBED_BATCH_SIZE]]
        t_wait = time.perf_counter() if tracker else 0.0
        EMBED_LOCK.acquire()
        if tracker:
            tracker.add_stage("profile_embedding_lock_wait_s", time.perf_counter() - t_wait)
        try:
            t_emb = time.perf_counter() if tracker else 0.0
            rows = build_active_profile_rows(batch)
            if tracker:
                tracker.add_stage("profile_embedding_s", time.perf_counter() - t_emb)
                tracker.profile_embeddings_generated += len(batch)
        finally:
            EMBED_LOCK.release()
        wanted = {item.id for item in batch}
        if len(rows) != len(batch) or {row.chunk_id for row in rows} != wanted:
            raise RuntimeError(f"Embedding profile {profile.key} returned vectors for the wrong chunks.")
        for row in rows:
            db.add(_staged_embedding(row.chunk_id, task.id, profile, row.embedding))
        made += len(batch)
        _commit(db, task, ctx)  # this batch is now kept even if the worker stops


def _store_staged_profile_vectors(db: Session, task: IngestionTask, document: Document, profile) -> int:
    """Copies the saved vectors to chunk_embeddings (the staged chunk id is the live chunk id); returns the count."""
    columns = ("id", "staged_chunk_id", "embedding_key", "model_name", "model_revision", "embedding_version",
               "dimensions", "preprocessing", "embedding")
    targets = ("id", "chunk_id", "embedding_key", "model_name", "model_revision", "embedding_version",
               "dimensions", "preprocessing", "embedding")
    source = select(*[getattr(IngestionStagedEmbedding, c) for c in columns]).where(
        IngestionStagedEmbedding.task_id == task.id, *_profile_match(IngestionStagedEmbedding, profile),
    )
    db.execute(insert(ChunkEmbedding).from_select([getattr(ChunkEmbedding, c) for c in targets], source))
    return db.execute(
        select(func.count()).select_from(ChunkEmbedding)
        .join(DocumentChunk, DocumentChunk.id == ChunkEmbedding.chunk_id)
        .where(DocumentChunk.document_id == document.id, *_profile_match(ChunkEmbedding, profile))
    ).scalar_one()


def _promote(db: Session, task: IngestionTask, document: Document, ctx: TaskContext,
             processed_hash: Optional[str] = None, processed_size: Optional[int] = None) -> int:
    """Replaces the document's live chunks with the staged ones in one transaction and verifies the count."""
    tracker = get_active_tracker()
    expected = task.chunks_staged
    staged_rows = db.execute(
        select(IngestionStagedChunk.id, IngestionStagedChunk.chunk_text)
        .where(IngestionStagedChunk.task_id == task.id).order_by(IngestionStagedChunk.chunk_index)
    ).all()
    if len(staged_rows) != expected:
        raise RuntimeError(f"Staged chunk count {len(staged_rows)} does not match checkpoint {expected}.")

    # Candidate-profile (BGE-M3) vectors are the slow part: about one chunk a second on a laptop CPU. Each batch is
    # saved as it is made (ingestion_staged_embeddings), so a pause, a restart or a lost worker keeps the finished
    # batches and the resumed task embeds only the rest. Vectors of unchanged text are copied from the document's
    # current version instead of being made again. The stage shows the count after every batch, and every batch is a
    # checkpoint, so pause, cancel and shutdown take effect within one batch. Nothing becomes searchable before the
    # final transaction below.
    profile = None
    if settings.RAG_DENSE_EMBEDDING_PROFILE != "minilm":
        profile = get_profile(settings.RAG_DENSE_EMBEDDING_PROFILE)
        _build_staged_profile_vectors(db, task, document, ctx, profile, staged_rows, tracker)

    with measure_active("db_insert_commit_s"):
        task.stage = "Storing vectors..."
        document.stage = "Storing vectors..."
        db.query(DocumentChunk).filter(DocumentChunk.document_id == document.id).delete(synchronize_session=False)
        columns = ("id", "document_id", "document_name", "chunk_index", "page_number", "section", "chunk_text",
                   "metadata_json", "embedding", "embedding_model", "embedding_version")
        source = (
            select(*[getattr(IngestionStagedChunk, c) for c in columns])
            .where(IngestionStagedChunk.task_id == task.id).order_by(IngestionStagedChunk.chunk_index)
        )
        db.execute(insert(DocumentChunk).from_select([getattr(DocumentChunk, c) for c in columns], source))
        verified = db.query(DocumentChunk).filter(DocumentChunk.document_id == document.id).count()
        if verified != expected:
            raise RuntimeError(f"Vector database verification failed: expected {expected} chunks, found {verified}.")
        if profile is not None:
            stored = _store_staged_profile_vectors(db, task, document, profile)
            if stored != expected:
                raise RuntimeError(
                    f"Search vector verification failed: expected {expected} {profile.key} vectors, found {stored}."
                )
        db.query(IngestionStagedChunk).filter(IngestionStagedChunk.task_id == task.id).delete(synchronize_session=False)

        now = utcnow()
        if processed_hash:
            # Recorded with the chunks it describes, in the same transaction (see task_queue.select_target_documents).
            document.file_hash = processed_hash
            if processed_size is not None:
                document.file_size_bytes = processed_size
        document.status = "completed"
        document.stage = "Indexed"
        document.vector_indexed = True
        document.error_message = None
        document.updated_at = now
        if getattr(settings, "INGESTION_PHASE3_INCREMENTAL_ENABLED", True):
            from backend.app.ingestion.incremental import current_processing_signature
            document.version = current_processing_signature()
        task.status = TASK_COMPLETED
        task.chunks_indexed = verified
        task.stage = "Indexed"
        q.lock_owned(db, task.id, ctx.worker_id)
        task.lease_owner = None
        task.lease_expires_at = None
        task.finished_at = now
        task.error_code = None
        db.commit()
    return verified


class _LeaseKeeper:
    """Renews the lease in the background, so one long step (a large Word file, profile vectors for a big
    document) cannot outlast the lease and let a second worker start the same task."""

    def __init__(self, task_id: str, worker_id: str, session_factory):
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(task_id, worker_id, session_factory),
                                        daemon=True, name="IngestionLeaseKeeper")

    def _run(self, task_id, worker_id, session_factory):
        interval = max(1.0, settings.INGESTION_LEASE_SECONDS / 3.0)
        while not self._stop.wait(interval):
            try:
                with session_factory() as db:
                    if q.renew_lease(db, task_id, worker_id) == "lost":
                        return
            except Exception as err:
                logger.warning("task=%s lease renewal failed (%s)", task_id[:8], type(err).__name__)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._stop.set()
        self._thread.join(timeout=5)
        return False


def run_task(task_id: str, session_factory, ctx: TaskContext, retry_now: bool = False) -> str:
    """Runs a claimed task to an outcome. Never raises: every failure is recorded on the task (fault isolation)."""
    with _LeaseKeeper(task_id, ctx.worker_id, session_factory):
        return _run_task(task_id, session_factory, ctx, retry_now)


def _run_task(task_id: str, session_factory, ctx: TaskContext, retry_now: bool) -> str:
    db: Session = session_factory()
    task_ref = task_id[:8]
    tracker: Optional[IngestionPerfTracker] = None
    outcome = OUTCOME_FAILED
    try:
        task = db.get(IngestionTask, task_id, populate_existing=True)
        document = db.get(Document, task.document_id) if task is not None else None
        if task is None:
            outcome = OUTCOME_LOST
            return outcome
        if document is None:
            q.record_failure(db, task_id, "DOCUMENT_DELETED", permanent=True, worker_id=ctx.worker_id)
            outcome = OUTCOME_FAILED
            return outcome
        doc_ref = privacy_fingerprint(document.filename)
        if is_perf_enabled():
            queue_wait_s = 0.0
            if task.enqueued_at and task.started_at:
                queue_wait_s = max(0.0, (task.started_at - task.enqueued_at).total_seconds())
            tracker = IngestionPerfTracker(
                pipeline="queue",
                document_ref=doc_ref,
                task_id=task_ref,
                embeddings_enabled=True,
                worker_concurrency=ctx.worker_concurrency,
                worker_active_slots=ctx.worker_active_slots(),
                queue_wait_s=queue_wait_s,
            )
        logger.info("task=%s document_ref=%s attempt %d/%d starting at page %d",
                    task_ref, doc_ref, task.attempts, task.max_attempts, task.next_page)
        path = document_file_path(document)
        if not path.is_file() or path.stat().st_size == 0:
            raise PermanentError("FILE_MISSING")

        if (getattr(settings, "INGESTION_PHASE3_INCREMENTAL_ENABLED", True)
                and task.chunks_staged > 0 and (document.file_size_bytes or 0) > 0
                and path.stat().st_size != document.file_size_bytes):
            logger.info("task=%s document_ref=%s file size changed since checkpoint; restarting from page 1",
                        task_ref, doc_ref)
            db.query(IngestionStagedChunk).filter(IngestionStagedChunk.task_id == task.id).delete(synchronize_session=False)
            document.file_size_bytes = path.stat().st_size  # the hash is recorded at promote (processed_hash)
            task.chunks_staged = 0
            task.next_page = 1
            task.total_pages = 0
            _commit(db, task, ctx)

        # The version this attempt reads. A completed document still carries the hash of the version its live
        # chunks hold; the new hash is stored only when the replacement is promoted.
        processed_hash = document_service.compute_file_hash(path)
        processed_size = path.stat().st_size

        use_cache = bool(getattr(settings, "INGESTION_EMBED_CACHE_ENABLED", True))
        if use_cache:
            try:
                job = db.get(q.IngestionJob, task.job_id) if task.job_id else None
                is_forced = bool(getattr(job, "force", False))
                if is_forced and not getattr(settings, "INGESTION_EMBED_CACHE_ON_FORCE", True):
                    use_cache = False
                else:
                    embedding_cache.seed_from_document_chunks(
                        db, document, build_embed_cache_context(getattr(document, "allowed_groups", None), "minilm")
                    )
            except Exception as err:
                logger.warning("Embedding cache seed skipped (%s)", type(err).__name__)

        prev_use_cache = getattr(_USE_CACHE_LOCAL, "enabled", True)
        _USE_CACHE_LOCAL.enabled = use_cache
        try:
            with bind_tracker(tracker), bind_document_metadata_cache(
                document.filename, processed_hash or document.file_hash or "", str(document.id)
            ):
                if path.suffix.lower() == ".pdf":
                    _process_pdf(db, task, document, path, ctx)
                else:
                    _process_whole(db, task, document, path, ctx)
        finally:
            _USE_CACHE_LOCAL.enabled = prev_use_cache

        if task.chunks_staged == 0:
            raise PermanentError("NO_READABLE_TEXT")
        _checkpoint(ctx)
        with bind_tracker(tracker):  # the search-vector step and the final store belong in the timing record too
            verified = _promote(db, task, document, ctx, processed_hash=processed_hash, processed_size=processed_size)
        logger.info("task=%s document_ref=%s indexed (%d chunks verified)", task_ref, doc_ref, verified)
        try:
            ctx.on_index_changed()
        except Exception as err:  # the index refresh is best effort; the document is already indexed
            logger.warning("Retrieval index refresh not scheduled (%s)", type(err).__name__)
        q._after_final(document.id)
        q.finish_job_if_done(db, task.job_id)
        outcome = OUTCOME_COMPLETED
        return outcome
    except q.LeaseLost:
        db.rollback()
        logger.warning("task=%s was taken over or released; this worker stops without writing", task_ref)
        outcome = OUTCOME_LOST
        return outcome
    except Interrupted as stop:
        db.rollback()
        if stop.action == "cancel":
            q.cancel_running_task(db, task_id, ctx.worker_id)
            outcome = OUTCOME_CANCELLED
            return outcome
        if stop.action in ("pause", "release"):
            q.release_task(db, task_id, ctx.worker_id, stop.action)
            outcome = OUTCOME_PAUSED if stop.action == "pause" else OUTCOME_RELEASED
            return outcome
        outcome = OUTCOME_LOST
        return outcome
    except Exception as err:
        code, permanent = classify_error(err)
        logger.error("task=%s ingestion failed (%s, %s)", task_ref, code, type(err).__name__, exc_info=True)
        try:
            db.rollback()
            status = q.record_failure(db, task_id, code, permanent=permanent, retry_now=retry_now,
                                      worker_id=ctx.worker_id)
            if status == "lost":
                outcome = OUTCOME_LOST
                return outcome
        except Exception as record_err:
            logger.error("task=%s failure could not be recorded (%s); the lease will expire and it is retried",
                         task_ref, type(record_err).__name__)
            outcome = OUTCOME_RETRY
            return outcome
        outcome = OUTCOME_RETRY if status != "failed" else OUTCOME_FAILED
        return outcome
    finally:
        if tracker is not None:
            tracker.finalize(outcome)
        db.close()
