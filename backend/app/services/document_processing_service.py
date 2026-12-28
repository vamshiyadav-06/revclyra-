import io
import os
import re
import uuid
import hashlib
import logging
import threading
import asyncio
import time
from pathlib import Path
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Set

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy import or_, desc, func

from backend.app.config import settings
from backend.app.security.log_safety import privacy_fingerprint
from backend.app.security.uploads import scan_upload
from backend.app.database import SessionLocal
from backend.app.models.document import Document
from backend.app.models.chunk import DocumentChunk
from backend.app.models.ingestion import IngestionTask, TASK_OPEN_STATES
from backend.app.services.document_service import document_service
from backend.app.services.corpus_service import corpus_service
from backend.app.services.kb_visibility import in_production, is_ki_managed_path
from backend.app.services.embedding_service import embedding_service  # noqa: F401  (tests patch it here)
from backend.app.services.retrieval_service import retrieval_service
from backend.app.ingestion import task_queue
from backend.app.ingestion.paths import (
    document_file_path, documents_root, folder_of, resolve_inside_root, safe_relative_folder,
)

logger = logging.getLogger("document_processing")

SUPPORTED_EXTENSIONS = {
    ".pdf", ".docx", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff",
    ".txt", ".md", ".markdown", ".csv", ".log", ".tsv"
}
EXTENDED_UPLOAD_EXTENSIONS = {".json", ".xml", ".sql", ".yaml", ".yml"}

# The admin page polls the listing every few seconds while processing; walking a large knowledge-base folder
# that often is wasted work, so the listing syncs the disk at most this often (Process all always syncs).
DISK_SYNC_MIN_INTERVAL_SECONDS = 30.0
LISTING_SYNC_LIMIT = 200
SNAPSHOT_TTL_SECONDS = 1.0
STREAM_POLL_SECONDS = 1.0


def allowed_upload_extensions() -> Set[str]:
    if settings.ALLOW_EXTENDED_UPLOAD_TYPES:
        return SUPPORTED_EXTENSIONS | EXTENDED_UPLOAD_EXTENSIONS
    return SUPPORTED_EXTENSIONS


def validate_upload_signature(filename: str, prefix: bytes) -> None:
    """Reject common extension/content mismatches before a document is registered."""
    suffix = Path(filename).suffix.lower()
    signatures = {
        ".jpg": prefix.startswith(b"\xff\xd8\xff"),
        ".jpeg": prefix.startswith(b"\xff\xd8\xff"),
        ".png": prefix.startswith(b"\x89PNG\r\n\x1a\n"),
        ".webp": prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP",
        ".bmp": prefix.startswith(b"BM"),
        ".tiff": prefix.startswith((b"II*\x00", b"MM\x00*")),
        ".docx": prefix.startswith(b"PK\x03\x04"),
    }
    if suffix == ".pdf":
        valid = b"%PDF-" in prefix[:1024]
    elif suffix in signatures:
        valid = signatures[suffix]
    else:
        try:
            prefix.decode("utf-8-sig")
            valid = b"\x00" not in prefix
        except UnicodeDecodeError:
            valid = False
    if not valid:
        raise ValueError("File content does not match the selected document format.")


def queue_brim_classification(document_id: str) -> None:
    """BRIM knowledge folders: hands a processed (or failed) document to the background classifier.

    Only enqueues an id: no database work in the ingestion session, and it never raises, so filing can never
    interrupt or fail document processing (docs/superpowers/specs/2026-11-24-brim-knowledge-folders-design.md §10.5).
    """
    try:
        from backend.app.services.knowledge_classification_worker import classification_worker
        classification_worker.enqueue(document_id)
    except Exception as err:
        logger.warning("document_ref=%s BRIM classification not queued (%s)", str(document_id)[:8], type(err).__name__)


def _principal_label(principal: Any) -> Optional[str]:
    if principal is None:
        return None
    if isinstance(principal, str):
        return principal[:64]
    return str(getattr(principal, "id", "") or "")[:64] or None


class DocumentProcessingService:
    """Admin document management: registration, listing, deletion and the ingestion queue's front door.

    Processing itself runs in the persistent queue (backend/app/ingestion): this service enqueues work, starts the
    embedded worker when configured, and turns the queue's database state into the live progress snapshot that the
    admin page reads over GET /processing-status and the SSE stream.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._listeners: Dict[asyncio.Queue, asyncio.AbstractEventLoop] = {}
        self._snapshot_at = 0.0
        self._snapshot_lock = threading.Lock()
        self._poller: Optional[threading.Thread] = None
        self._last_disk_sync = 0.0
        self._skipped_duplicate_paths: Set[str] = set()

        # Live Progress State (last snapshot; also the fallback when the database cannot be read)
        self._progress_state: Dict[str, Any] = {
            "is_processing": False,
            "is_paused": False,
            "job_status": "idle",
            "total_selected": 0,
            "completed_count": 0,
            "processing_count": 0,
            "pending_count": 0,
            "failed_count": 0,
            "total_chunks_generated": 0,
            "total_embeddings_stored": 0,
            "overall_progress_pct": 0,
            "current_document_id": None,
            "current_document_name": None,
            "current_stage": "Idle",
            "verification_status": "Pending",
            "summary": None,
            "per_document_status": {},
            "recent_logs": [],
        }

    # ------------------------------------------------------------------ live progress fan-out

    def subscribe(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> asyncio.Queue:
        loop = loop or asyncio.get_running_loop()
        # Progress is a latest-state snapshot, not a lossless event log. A bounded queue
        # prevents slow/disconnected SSE clients from accumulating every intermediate update.
        q: asyncio.Queue = asyncio.Queue(maxsize=1)
        with self._lock:
            self._listeners[q] = loop
        return q

    def unsubscribe(self, q: asyncio.Queue):
        with self._lock:
            self._listeners.pop(q, None)

    @staticmethod
    def _deliver_latest(q: asyncio.Queue, payload: Dict[str, Any]) -> None:
        """Runs on the subscriber's event loop and coalesces stale progress snapshots."""
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            # Another loop callback won the race; its snapshot is at least as recent.
            pass

    def _broadcast(self, event_data: Dict[str, Any]):
        with self._lock:
            # Add timestamp to event
            event_data["timestamp"] = datetime.now(timezone.utc).isoformat()
            self._progress_state.update(event_data)
            payload = dict(self._progress_state)
            listeners = list(self._listeners.items())

        for q, loop in listeners:
            try:
                # asyncio.Queue is not thread-safe. The pipeline worker must schedule
                # delivery onto the loop that owns each subscriber queue.
                loop.call_soon_threadsafe(self._deliver_latest, q, payload)
            except RuntimeError:
                # The client loop has closed; remove that stale listener.
                self.unsubscribe(q)

    def ensure_progress_stream(self) -> None:
        """One thread per process turns queue state into SSE events while anyone is listening.
        The queue may be worked by another process, so the database is the only source of progress."""
        with self._lock:
            if self._poller is not None and self._poller.is_alive():
                return
            self._poller = threading.Thread(target=self._poll_progress, daemon=True, name="IngestionProgressPoller")
            self._poller.start()

    def _poll_progress(self) -> None:
        last_sent = None
        while True:
            with self._lock:
                if not self._listeners:
                    self._poller = None
                    return
            snapshot = self._load_snapshot()
            if snapshot is not None:
                comparable = {k: v for k, v in snapshot.items() if k not in ("timestamp", "eta_seconds")}
                if comparable != last_sent:
                    last_sent = comparable
                    with self._snapshot_lock:
                        self._snapshot_at = time.monotonic()
                    self._broadcast(snapshot)
            time.sleep(STREAM_POLL_SECONDS)

    def _load_snapshot(self) -> Optional[Dict[str, Any]]:
        try:
            with SessionLocal() as db:
                return task_queue.progress_snapshot(db)
        except Exception as err:
            logger.warning("Ingestion progress could not be read (%s)", type(err).__name__)
            return None

    def get_progress_status(self) -> Dict[str, Any]:
        with self._snapshot_lock:
            fresh = time.monotonic() - self._snapshot_at < SNAPSHOT_TTL_SECONDS
        if not fresh:
            snapshot = self._load_snapshot()
            if snapshot is not None:
                with self._lock:
                    self._progress_state.update(snapshot)
                with self._snapshot_lock:
                    self._snapshot_at = time.monotonic()
        with self._lock:
            return dict(self._progress_state)

    def _invalidate_snapshot(self) -> None:
        with self._snapshot_lock:
            self._snapshot_at = 0.0

    def _log_event(self, message: str):
        logger.info(message)

    # ------------------------------------------------------------------ disk discovery

    def sync_disk_documents_with_db(self, db: Session, limit: Optional[int] = None) -> int:
        """
        Discovers files anywhere under settings.DOCUMENTS_DIR (nested folders included) that are not yet in the
        documents table and registers them as pending with their relative path. A file whose content is already
        registered is skipped as a duplicate; a pre-0021 row whose file moved into a subfolder gets its path back.
        """
        source_dir = documents_root()
        if not source_dir.exists():
            try:
                source_dir.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                logger.warning("Could not create DOCUMENTS_DIR (%s)", type(e).__name__)
                return 0

        rows = db.query(Document.id, Document.filename, Document.source_path, Document.file_hash, Document.status,
                        Document.kb_state).all()
        known_paths = {r.source_path or r.filename for r in rows}
        by_path = {(r.source_path or r.filename): r for r in rows}
        known_names = {r.filename for r in rows}
        # Duplicates are judged against production documents only: Knowledge Intelligence staging is invisible here.
        rows = [r for r in rows if (r.kb_state or "active") == "active"]
        by_hash: Optional[Dict[str, Any]] = None
        allowed = allowed_upload_extensions()
        synced_count = 0

        for path in source_dir.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in allowed:
                continue
            relative = path.relative_to(source_dir).as_posix()
            if is_ki_managed_path(relative):
                continue  # Knowledge Intelligence registers and removes its own files; the scan never adopts them
            if relative in known_paths:
                if getattr(settings, "INGESTION_PHASE3_INCREMENTAL_ENABLED", True):
                    existing_row = by_path.get(relative)
                    if existing_row is not None and (existing_row.status or "").lower() == "completed":
                        try:
                            disk_hash = document_service.compute_file_hash(path)
                            if disk_hash != existing_row.file_hash:
                                # Only the stage changes. The document stays completed with the hash of the
                                # version it holds: the queue then sees a changed file and re-processes it as a
                                # replacement, which keeps the current chunks searchable and keeps them if the
                                # new version fails (then the edit is found again next time). Setting it pending
                                # with the new hash deleted the good chunks on a failed re-process
                                # (2026-12-24 audit).
                                db.query(Document).filter(Document.id == existing_row.id).update(
                                    {"stage": "Modified on disk (re-processing pending; current version stays searchable)"},
                                    synchronize_session=False,
                                )
                                synced_count += 1
                        except Exception as err:
                            logger.warning("Could not hash known document_ref=%s (%s)", privacy_fingerprint(relative), type(err).__name__)
                continue
            if relative in self._skipped_duplicate_paths:
                continue
            try:
                file_hash = document_service.compute_file_hash(path)
                if by_hash is None:
                    by_hash = {r.file_hash: r for r in rows}
                existing = by_hash.get(file_hash)
                if existing is not None:
                    if (not existing.source_path and existing.filename == path.name
                            and not (source_dir / existing.filename).exists()):
                        # Registered before folders were supported, with only its bare name: point it at the file.
                        db.query(Document).filter(Document.id == existing.id).update(
                            {"source_path": relative}, synchronize_session=False)
                        known_paths.add(relative)
                        synced_count += 1
                    else:
                        self._skipped_duplicate_paths.add(relative)
                        logger.info("Skipped duplicate file on disk document_ref=%s", privacy_fingerprint(relative))
                    continue

                suffix = path.suffix.lower()
                filename = path.name
                if filename in known_names or len(filename) > 255:
                    stem = re.sub(r"[^\w\s\-\.]", "_", path.stem).strip()[:200] or "document"
                    filename = f"{stem}_{uuid.uuid4().hex[:6]}{suffix}"
                doc_info = document_service.get_document_info(filename)
                new_doc = Document(
                    id=str(uuid.uuid4()),
                    filename=filename,
                    source_path=relative,
                    title=doc_info["title"][:255],
                    file_hash=file_hash,
                    file_type=suffix.lstrip("."),
                    file_size_bytes=path.stat().st_size,
                    version="1.0",
                    page_count=0,
                    status="pending",
                    stage="Discovered on disk (Pending processing)",
                    vector_indexed=False,
                    source_tier=corpus_service.initial_source_tier(filename),
                )
                try:
                    with db.begin_nested():
                        db.add(new_doc)
                except IntegrityError:
                    # An upload registered this file while the folder was being scanned.
                    known_paths.add(relative)
                    continue
                known_names.add(filename)
                known_paths.add(relative)
                by_hash[file_hash] = new_doc
                synced_count += 1
            except Exception as e:
                logger.error("Could not register discovered document_ref=%s (%s)", privacy_fingerprint(relative), type(e).__name__)
            if limit is not None and synced_count >= limit:
                break

        if synced_count > 0:
            db.commit()
            logger.info("Synchronized %d new files from the knowledge base folder.", synced_count)
        self._last_disk_sync = time.monotonic()
        return synced_count

    # ------------------------------------------------------------------ listing

    def get_documents(
        self,
        db: Session,
        status_filter: Optional[str] = None,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 50
    ) -> Dict[str, Any]:
        """Returns paginated documents with status filters, search, and aggregate metrics."""
        if time.monotonic() - self._last_disk_sync >= DISK_SYNC_MIN_INTERVAL_SECONDS:
            self.sync_disk_documents_with_db(db, limit=LISTING_SYNC_LIMIT)

        # Production knowledge only: Knowledge Intelligence staging and retired revisions are not documents here.
        query = db.query(Document).filter(in_production())

        if status_filter and status_filter.lower() != "all":
            query = query.filter(Document.status == status_filter.lower())

        if search:
            s = f"%{search.strip().lower()}%"
            query = query.filter(or_(Document.filename.ilike(s), Document.title.ilike(s),
                                     Document.source_path.ilike(s)))

        total_matching = query.count()
        documents = (
            query.order_by(desc(Document.created_at))
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )

        doc_ids = [d.id for d in documents]
        chunk_count_map: Dict[str, int] = {}
        open_tasks: Dict[str, IngestionTask] = {}
        if doc_ids:
            chunk_count_map = dict(
                db.query(DocumentChunk.document_id, func.count(DocumentChunk.id))
                .filter(DocumentChunk.document_id.in_(doc_ids))
                .group_by(DocumentChunk.document_id)
                .all()
            )
            open_tasks = {
                t.document_id: t for t in db.query(IngestionTask).filter(
                    IngestionTask.document_id.in_(doc_ids), IngestionTask.status.in_(TASK_OPEN_STATES))
            }

        docs_data = []
        for doc in documents:
            c_count = chunk_count_map.get(doc.id, 0)
            task = open_tasks.get(doc.id)
            docs_data.append({
                "id": str(doc.id),
                "filename": doc.filename,
                "title": doc.title,
                "folder": folder_of(doc),
                "file_type": doc.file_type or Path(doc.filename).suffix.lstrip(".").lower() or "pdf",
                "file_size_bytes": doc.file_size_bytes or 0,
                "file_size_formatted": self._format_size(doc.file_size_bytes or 0),
                "page_count": doc.page_count,
                "chunk_count": c_count,
                "status": doc.status or "completed",
                "stage": doc.stage or ("Indexed" if c_count > 0 else "Pending"),
                "error_message": doc.error_message,
                "vector_indexed": bool(doc.vector_indexed and c_count > 0),
                "allowed_groups": list(doc.allowed_groups or []),
                "source_tier": doc.source_tier,
                "queue": None if task is None else {
                    "status": task.status,
                    "stage": task.stage,
                    "attempts": task.attempts,
                    "max_attempts": task.max_attempts,
                    "progress_pct": task_queue._pct(task),
                },
                "created_at": doc.created_at.isoformat() if doc.created_at else None,
                "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
            })

        status_counts = {
            (status or "").lower(): count
            for status, count in db.query(Document.status, func.count(Document.id)).filter(in_production())
            .group_by(Document.status).all()
        }
        total_chunks = (db.query(func.count(DocumentChunk.id)).join(Document, Document.id == DocumentChunk.document_id)
                        .filter(in_production()).scalar() or 0)

        counts = {
            "all": sum(status_counts.values()),
            "pending": status_counts.get("pending", 0),
            "processing": status_counts.get("processing", 0),
            "completed": status_counts.get("completed", 0),
            "failed": status_counts.get("failed", 0),
            "total_chunks": total_chunks,
        }

        return {
            "documents": docs_data,
            "total": total_matching,
            "page": page,
            "page_size": page_size,
            "counts": counts,
        }

    def _format_size(self, size_bytes: int) -> str:
        if size_bytes < 1024:
            return f"{size_bytes} B"
        elif size_bytes < 1024 * 1024:
            return f"{size_bytes / 1024:.1f} KB"
        else:
            return f"{size_bytes / (1024 * 1024):.2f} MB"

    # ------------------------------------------------------------------ registration

    def register_uploaded_file(
        self,
        filename: str,
        file_bytes: Any,
        db: Session,
        relative_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Saves an uploaded file under settings.DOCUMENTS_DIR (inside its uploaded folder, when one is given) and
        registers a pending Document. A file whose content is already registered is not stored again: the result
        has "result": "duplicate" and names the existing document (a failed one is queued again instead). A
        different file with an existing name gets a unique name; nothing is ever overwritten.
        """
        suffix = Path(filename).suffix.lower()
        allowed_extensions = allowed_upload_extensions()
        if suffix not in allowed_extensions:
            raise ValueError(
                f"Unsupported file format '{suffix}'. Supported formats are: {', '.join(sorted(allowed_extensions))}"
            )

        source = io.BytesIO(file_bytes) if isinstance(file_bytes, bytes) else file_bytes
        source.seek(0)
        prefix = source.read(2048)
        source.seek(0)
        validate_upload_signature(filename, prefix)
        scan_upload(source, filename)

        hasher = hashlib.sha256()
        file_size = 0
        while True:
            block = source.read(1024 * 1024)
            if not block:
                break
            file_size += len(block)
            if file_size > settings.MAX_UPLOAD_BYTES:
                raise ValueError("Uploaded file exceeds the configured per-file size limit.")
            hasher.update(block)
        if file_size == 0:
            raise ValueError("Uploaded file is empty (0 bytes).")
        file_hash = hasher.hexdigest()
        source.seek(0)

        folder = safe_relative_folder(relative_path)
        stem = Path(filename).stem
        sanitized_stem = re.sub(r"[^\w\s\-\.]", "_", stem).strip()[:200]
        if not sanitized_stem:
            sanitized_stem = "uploaded_doc"
        target_filename = f"{sanitized_stem}{suffix}"

        # Same content among production documents; Knowledge Intelligence staging of other updates is private and
        # never makes an upload a "duplicate". A Knowledge Intelligence registration also finds its own folder's copy.
        same_scope = in_production()
        if folder and is_ki_managed_path(folder):
            same_scope = or_(same_scope, Document.source_path.startswith(f"{folder}/", autoescape=True))
        same_content = db.query(Document).filter(Document.file_hash == file_hash, same_scope).first()
        if same_content is not None:
            if (same_content.status or "").lower() == "failed":
                self._restore_missing_file(same_content, source)
                same_content.status = "pending"
                same_content.stage = "Ready for processing"
                same_content.error_message = None
                same_content.updated_at = datetime.now(timezone.utc)
                db.commit()
                result = "requeued"
            else:
                result = "duplicate"
            self._log_event(f"Upload matches existing document_ref={privacy_fingerprint(same_content.filename)} ({result})")
            return {
                "result": result,
                "id": str(same_content.id),
                "filename": same_content.filename,
                "title": same_content.title,
                "folder": folder_of(same_content),
                "file_type": same_content.file_type,
                "file_size_bytes": same_content.file_size_bytes,
                "status": same_content.status,
                "stage": same_content.stage,
            }

        def relative_for(name: str) -> str:
            return f"{folder}/{name}" if folder else name

        name_taken = db.query(Document.id).filter(Document.filename == target_filename).first() is not None
        target_path = resolve_inside_root(relative_for(target_filename))
        if name_taken or target_path.exists():
            # Different file with the same name: create a safe unique name.
            unique_suffix = uuid.uuid4().hex[:6]
            target_filename = f"{sanitized_stem}_{unique_suffix}{suffix}"
            target_path = resolve_inside_root(relative_for(target_filename))

        # Write to a temporary name first: the disk scan ignores it, and a crash never leaves half a document.
        target_path.parent.mkdir(parents=True, exist_ok=True)
        partial_path = target_path.with_name(target_path.name + f".{uuid.uuid4().hex[:8]}.part")
        try:
            with open(partial_path, "wb") as f:
                while True:
                    block = source.read(1024 * 1024)
                    if not block:
                        break
                    f.write(block)
            os.replace(partial_path, target_path)
        finally:
            if partial_path.exists():
                partial_path.unlink()
        source.seek(0)

        doc_info = document_service.get_document_info(target_filename)
        doc_record = Document(
            id=str(uuid.uuid4()),
            filename=target_filename,
            source_path=relative_for(target_filename),
            title=doc_info["title"][:255],
            file_hash=file_hash,
            file_type=suffix.lstrip("."),
            file_size_bytes=file_size,
            version="1.0",
            page_count=0,
            status="pending",
            stage="Ready for processing",
            vector_indexed=False,
            source_tier=corpus_service.initial_source_tier(target_filename),
        )
        db.add(doc_record)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            # The disk scan may have registered the file between os.replace and this commit: keep that row and
            # its file instead of deleting the file it points at.
            scanned = db.query(Document).filter(Document.source_path == relative_for(target_filename)).first()
            if scanned is None:
                target_path.unlink(missing_ok=True)
                raise
            doc_record = scanned
        except Exception:
            db.rollback()
            target_path.unlink(missing_ok=True)
            raise
        db.refresh(doc_record)

        self._log_event(f"Registered uploaded document_ref={privacy_fingerprint(target_filename)} (ID: {doc_record.id}, Size: {self._format_size(file_size)})")

        return {
            "result": "registered",
            "id": str(doc_record.id),
            "filename": doc_record.filename,
            "title": doc_record.title,
            "folder": folder,
            "file_type": doc_record.file_type,
            "file_size_bytes": doc_record.file_size_bytes,
            "status": doc_record.status,
            "stage": doc_record.stage,
        }

    @staticmethod
    def _restore_missing_file(document: Document, source: Any) -> None:
        """A failed document whose source file is gone (FILE_MISSING) is repaired by uploading the same file."""
        try:
            path = document_file_path(document)
        except ValueError:
            return
        if path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + f".{uuid.uuid4().hex[:8]}.part")
        try:
            source.seek(0)
            with open(partial, "wb") as f:
                while True:
                    block = source.read(1024 * 1024)
                    if not block:
                        break
                    f.write(block)
            os.replace(partial, path)
        finally:
            if partial.exists():
                partial.unlink()
            source.seek(0)

    # ------------------------------------------------------------------ queue control

    def start_processing(
        self,
        document_ids: Optional[List[str]] = None,
        force: bool = False,
        created_by: Any = None,
    ) -> Dict[str, Any]:
        """Queues the selected (or all pending/failed) documents and makes sure a worker consumes the queue.

        Never holds the progress lock while it works, so status reads can't deadlock against it.
        """
        with SessionLocal() as db:
            if not document_ids:
                self.sync_disk_documents_with_db(db)
            job, added, outcome = task_queue.enqueue(
                db, document_ids=document_ids, force=force, created_by=_principal_label(created_by))
            job_id = job.id
        self._wake_worker()
        self._invalidate_snapshot()
        messages = {
            "started": f"Queued {added} document(s) for processing.",
            "extended": f"Added {added} document(s) to the running ingestion job.",
            "resumed": f"Resumed the paused ingestion job and added {added} document(s).",
            "already_running": "A document processing job is already in progress.",
        }
        if outcome == "started" and added == 0:
            message = "No pending or failed documents found for processing."
        else:
            message = messages.get(outcome, "Document processing queued.")
        self._log_event(message)
        return {
            "status": outcome,
            "job_id": job_id,
            "queued": added,
            "message": message,
            "progress": self.get_progress_status(),
        }

    def pause_processing(self) -> Dict[str, Any]:
        with SessionLocal() as db:
            job = task_queue.pause_job(db)
            status = job.status if job is not None else "idle"
        self._invalidate_snapshot()
        return {"status": status, "progress": self.get_progress_status()}

    def resume_processing(self) -> Dict[str, Any]:
        with SessionLocal() as db:
            job = task_queue.resume_job(db)
            status = job.status if job is not None else "idle"
        self._wake_worker()
        self._invalidate_snapshot()
        return {"status": status, "progress": self.get_progress_status()}

    def cancel_processing(self) -> Dict[str, Any]:
        with SessionLocal() as db:
            job = task_queue.cancel_job(db)
            status = job.status if job is not None else "idle"
        self._invalidate_snapshot()
        return {"status": status, "progress": self.get_progress_status()}

    @staticmethod
    def _wake_worker() -> None:
        try:
            from backend.app.ingestion.worker import ensure_embedded_worker
            ensure_embedded_worker()
        except Exception as err:
            logger.error("Embedded ingestion worker could not start (%s)", type(err).__name__, exc_info=True)

    def _execute_pipeline(
        self,
        db: Session,
        document_ids: Optional[List[str]],
        force: bool
    ):
        """Synchronous processing of the selected documents in the calling thread (scripts and tests).

        Uses the same queue, executor and checkpoints as the background worker, in a job of its own, retrying
        transient failures immediately. The retrieval index is invalidated at the end, as before.
        """
        self.sync_disk_documents_with_db(db)
        job, added, _ = task_queue.enqueue(db, document_ids=document_ids, force=force, dedicated=True)
        if added:
            from backend.app.ingestion.worker import drain_job_inline
            drain_job_inline(job.id)
        try:
            retrieval_service.invalidate_cache()
        except Exception as e:
            logger.warning("Could not invalidate retrieval cache (%s)", type(e).__name__)
        self._invalidate_snapshot()
        db.expire_all()

    # ------------------------------------------------------------------ deletion

    def delete_document(self, document_id: str, db: Session) -> Dict[str, Any]:
        """
        Permanently deletes a document, purges all associated chunks and vectors,
        removes the file from disk, and invalidates retrieval memory caches.
        """
        doc = db.query(Document).filter(Document.id == document_id).first()
        if not doc:
            raise ValueError(f"Document with ID '{document_id}' not found.")

        filename = doc.filename
        try:
            file_path: Optional[Path] = document_file_path(doc)
        except ValueError:
            file_path = None

        # 1. Remove the source first. If this fails, keep the database rows so the caller can retry
        # instead of reporting a successful privacy deletion with a confidential file still on disk.
        file_deleted_from_disk = True
        if file_path is not None and file_path.exists():
            try:
                file_path.unlink()
            except OSError as exc:
                db.rollback()
                logger.error("Could not remove document_ref=%s (%s)", privacy_fingerprint(filename), type(exc).__name__)
                raise RuntimeError("DOCUMENT_FILE_DELETE_FAILED") from exc
            file_deleted_from_disk = True

        # 2. Database transaction: delete chunks and document (queue tasks and staged chunks cascade)
        chunk_count = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).count()
        db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).delete()
        db.delete(doc)
        db.commit()

        # 2. Verify zero chunks remain for this document ID
        remaining_chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == document_id).count()
        if remaining_chunks > 0:
            logger.error(f"Transaction warning: {remaining_chunks} chunks remained for deleted doc ID '{document_id}'")

        # 3. Invalidate retrieval cache immediately so RAG chatbot never retrieves this document
        try:
            retrieval_service.invalidate_cache()
            logger.info("Retrieval cache invalidated following document deletion (document_ref=%s)", privacy_fingerprint(filename))
        except Exception as e:
            logger.warning(f"Could not invalidate retrieval cache: {e}")

        self._log_event(f"Permanently deleted document_ref={privacy_fingerprint(filename)} (purged {chunk_count} vectors).")
        self._invalidate_snapshot()

        return {
            "success": True,
            "deleted_document_id": document_id,
            "deleted_filename": filename,
            "deleted_chunks": chunk_count,
            "file_deleted_from_disk": file_deleted_from_disk,
            "vector_database_status": "Synchronized (All vectors purged)",
        }


document_processing_service = DocumentProcessingService()
