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
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Dict, List, Optional, Tuple

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.ingestion import task_queue as q
from backend.app.ingestion.paths import document_file_path
from backend.app.models.chunk import DocumentChunk
from backend.app.models.chunk_embedding import ChunkEmbedding  # noqa: F401  (table must be mapped)
from backend.app.models.document import Document
from backend.app.models.ingestion import IngestionStagedChunk, IngestionTask, TASK_COMPLETED, utcnow
from backend.app.security.log_safety import privacy_fingerprint
from backend.app.services.document_extractor import (
    PDFPageLimitError, clean_knowledge_text, extract_document, extract_knowledge_pdf_pages, extract_pdf_pages,
    pdf_page_count,
)
from backend.app.services.document_service import document_service
from backend.app.services.embedding_service import embedding_service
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
    ):
        self.worker_id = worker_id
        # Returns None to continue, or "pause" / "cancel" / "release" / "lost".
        self.check_control = check_control
        self.wait_for_resources = wait_for_resources
        self.on_index_changed = on_index_changed


def _embed(texts: List[str]) -> List[List[float]]:
    with EMBED_LOCK:
        return embedding_service.embed_batch(texts)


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


def _stage_chunks(db: Session, task: IngestionTask, document: Document, chunks: List[Dict]) -> int:
    """Embeds and stages chunks (not committed: the caller commits them with the checkpoint)."""
    start_index = task.chunks_staged
    for offset in range(0, len(chunks), EMBED_BATCH_SIZE):
        batch = chunks[offset: offset + EMBED_BATCH_SIZE]
        vectors = _embed([c["chunk_text"] for c in batch])
        if len(vectors) != len(batch):
            raise RuntimeError("Embedding service returned an unexpected vector count.")
        for j, chunk in enumerate(batch):
            meta = dict(chunk.get("metadata", {}))
            meta["document_id"] = document.id
            meta["filename"] = document.filename
            meta["file_type"] = document.file_type
            db.add(IngestionStagedChunk(
                id=str(uuid.uuid4()), task_id=task.id, document_id=document.id, document_name=document.filename,
                chunk_index=start_index + offset + j, page_number=chunk.get("page_number", 1),
                section=chunk.get("section", "Section"), chunk_text=chunk["chunk_text"],
                metadata_json=json.dumps(meta), embedding=vectors[j],
                embedding_model=embedding_service.embedding_model,
                embedding_version=embedding_service.embedding_version,
            ))
    return len(chunks)


def _checkpoint(ctx: TaskContext) -> None:
    """Segment boundary: renew the lease, obey pause/cancel/shutdown, and wait while resources are short."""
    action = ctx.check_control()
    if action:
        raise Interrupted(action)
    if ctx.wait_for_resources():
        action = ctx.check_control()  # the wait may have been long: renew again and re-read the job state
        if action:
            raise Interrupted(action)


def _commit(db: Session, task: IngestionTask, ctx: TaskContext) -> None:
    """Commit only while this worker still holds the task (raises LeaseLost otherwise)."""
    q.lock_owned(db, task.id, ctx.worker_id)
    db.commit()


def _process_pdf(db: Session, task: IngestionTask, document: Document, path: Path, ctx: TaskContext) -> None:
    if not task.total_pages:
        task.total_pages = pdf_page_count(path)
        document.page_count = task.total_pages
        _commit(db, task, ctx)
    # The SAP release is read from the name, title and first three pages, like ingest.py (audit AI-03). A fresh run
    # re-detects it (a re-processed document never keeps the previous version's release) from the front pages the
    # segment reads return anyway; only a task resumed before page 3 was read needs a separate front-page read.
    front_pages: Optional[List[Dict]] = None
    if task.next_page == 1:
        front_pages = []
    elif document.release_checked_at is None:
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
                record_document_release(document, front_pages)
                front_pages = None
        chunks, section_state = _chunk_pages(pages, document.filename, section_state)
        staged = _stage_chunks(db, task, document, chunks)
        task.chunks_staged += staged
        task.next_page = last + 1
        task.stage = f"Processed pages {first}-{last} of {task.total_pages}"
        document.stage = task.stage
        _commit(db, task, ctx)  # chunks and checkpoint together


def _process_whole(db: Session, task: IngestionTask, document: Document, path: Path, ctx: TaskContext) -> None:
    if task.next_page > 1:
        return  # already staged before an interruption
    _checkpoint(ctx)
    task.stage = "Extracting document content..."
    document.stage = task.stage
    _commit(db, task, ctx)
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
    record_document_release(document, pages)
    task.stage = "Creating embeddings..."
    document.stage = task.stage
    _commit(db, task, ctx)
    task.chunks_staged += _stage_chunks(db, task, document, chunks)
    document.page_count = extracted.get("page_count", len(pages) or 1)
    document.file_size_bytes = len(file_bytes)
    task.total_pages = 1
    task.next_page = 2
    task.stage = f"Extracted {task.chunks_staged} chunks"
    document.stage = task.stage
    _commit(db, task, ctx)


def _promote(db: Session, task: IngestionTask, document: Document, ctx: TaskContext) -> int:
    """Replaces the document's live chunks with the staged ones in one transaction and verifies the count."""
    expected = task.chunks_staged
    staged_rows = db.execute(
        select(IngestionStagedChunk.id, IngestionStagedChunk.chunk_text)
        .where(IngestionStagedChunk.task_id == task.id).order_by(IngestionStagedChunk.chunk_index)
    ).all()
    if len(staged_rows) != expected:
        raise RuntimeError(f"Staged chunk count {len(staged_rows)} does not match checkpoint {expected}.")

    # Candidate-profile vectors are computed before the write transaction (embedding is the slow part).
    profile_rows = []
    if settings.RAG_DENSE_EMBEDDING_PROFILE != "minilm":
        for offset in range(0, len(staged_rows), EMBED_BATCH_SIZE):
            # build_active_profile_rows reads only .id and .chunk_text (the staged id becomes the chunk id).
            batch = [SimpleNamespace(id=row.id, chunk_text=row.chunk_text)
                     for row in staged_rows[offset: offset + EMBED_BATCH_SIZE]]
            with EMBED_LOCK:
                profile_rows.extend(build_active_profile_rows(batch))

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
    if profile_rows:
        db.add_all(profile_rows)
        db.flush()
    verified = db.query(DocumentChunk).filter(DocumentChunk.document_id == document.id).count()
    if verified != expected:
        raise RuntimeError(f"Vector database verification failed: expected {expected} chunks, found {verified}.")
    db.query(IngestionStagedChunk).filter(IngestionStagedChunk.task_id == task.id).delete(synchronize_session=False)

    now = utcnow()
    document.status = "completed"
    document.stage = "Indexed"
    document.vector_indexed = True
    document.error_message = None
    document.updated_at = now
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
    try:
        task = db.get(IngestionTask, task_id, populate_existing=True)
        document = db.get(Document, task.document_id) if task is not None else None
        if task is None:
            return OUTCOME_LOST
        if document is None:
            q.record_failure(db, task_id, "DOCUMENT_DELETED", permanent=True, worker_id=ctx.worker_id)
            return OUTCOME_FAILED
        doc_ref = privacy_fingerprint(document.filename)
        logger.info("task=%s document_ref=%s attempt %d/%d starting at page %d",
                    task_ref, doc_ref, task.attempts, task.max_attempts, task.next_page)
        path = document_file_path(document)
        if not path.is_file() or path.stat().st_size == 0:
            raise PermanentError("FILE_MISSING")

        if path.suffix.lower() == ".pdf":
            _process_pdf(db, task, document, path, ctx)
        else:
            _process_whole(db, task, document, path, ctx)

        if task.chunks_staged == 0:
            raise PermanentError("NO_READABLE_TEXT")
        _checkpoint(ctx)
        verified = _promote(db, task, document, ctx)
        logger.info("task=%s document_ref=%s indexed (%d chunks verified)", task_ref, doc_ref, verified)
        try:
            ctx.on_index_changed()
        except Exception as err:  # the index refresh is best effort; the document is already indexed
            logger.warning("Retrieval index refresh not scheduled (%s)", type(err).__name__)
        q._after_final(document.id)
        q.finish_job_if_done(db, task.job_id)
        return OUTCOME_COMPLETED
    except q.LeaseLost:
        db.rollback()
        logger.warning("task=%s was taken over or released; this worker stops without writing", task_ref)
        return OUTCOME_LOST
    except Interrupted as stop:
        db.rollback()
        if stop.action == "cancel":
            q.cancel_running_task(db, task_id, ctx.worker_id)
            return OUTCOME_CANCELLED
        if stop.action in ("pause", "release"):
            q.release_task(db, task_id, ctx.worker_id, stop.action)
            return OUTCOME_PAUSED if stop.action == "pause" else OUTCOME_RELEASED
        return OUTCOME_LOST
    except Exception as err:
        code, permanent = classify_error(err)
        logger.error("task=%s ingestion failed (%s, %s)", task_ref, code, type(err).__name__, exc_info=True)
        try:
            db.rollback()
            status = q.record_failure(db, task_id, code, permanent=permanent, retry_now=retry_now,
                                      worker_id=ctx.worker_id)
            if status == "lost":
                return OUTCOME_LOST
        except Exception as record_err:
            logger.error("task=%s failure could not be recorded (%s); the lease will expire and it is retried",
                         task_ref, type(record_err).__name__)
            return OUTCOME_RETRY
        return OUTCOME_RETRY if status != "failed" else OUTCOME_FAILED
    finally:
        db.close()
