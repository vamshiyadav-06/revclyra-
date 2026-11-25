import os
import sys
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, List, Optional
from sqlalchemy.orm import Session

# Ensure project root is on sys.path if invoked directly
ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.config import settings
from backend.app.database import SessionLocal, init_db
from backend.app.models.document import Document
from backend.app.models.chunk import DocumentChunk
from backend.app.services.embedding_storage import build_active_profile_rows
from backend.app.services.document_service import document_service
from backend.app.services.corpus_service import corpus_service
from backend.app.services.embedding_service import embedding_service
from backend.app.services.retrieval_service import retrieval_service
from backend.app.services.sap_release import detect_sap_release
from backend.app.security.log_safety import privacy_fingerprint

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("ingestion")

SUPPORTED_EXTENSIONS = {".pdf", ".txt", ".md", ".markdown"}


def release_for_document(filename: str, title: str, pages: List[Dict[str, Any]]) -> Optional[str]:
    """The explicit SAP release a document is for, read from its name, title and first three pages; None if unknown."""
    front_text = "\n".join(str(page.get("text") or "") for page in pages[:3])
    return detect_sap_release(filename, title, front_text) or None


def reset_document_release(doc: Document) -> None:
    """Forget release metadata so a changed document is re-detected from its new contents."""
    doc.sap_release = None
    doc.release_checked_at = None


def record_document_release(doc: Document, pages: List[Dict[str, Any]]) -> None:
    """Detect and store the release (NULL when unknown) and mark the document as examined."""
    doc.sap_release = release_for_document(doc.filename, doc.title, pages)
    doc.release_checked_at = datetime.now(timezone.utc)


def backfill_release_if_unchecked(db: Session, doc: Document, doc_path: Path, file_ref: str) -> bool:
    """Examine an unchanged document once for its release. No chunks or embeddings are touched.

    Returns True when the document was examined and committed. A document already examined is not re-parsed; a
    failed extraction leaves release_checked_at NULL so the next run retries, and never fails ingestion.
    """
    if doc.release_checked_at is not None:
        return False
    try:
        pages = document_service.extract_document_pages(doc_path)
        record_document_release(doc, pages)
        db.commit()
    except Exception as exc:
        reset_document_release(doc)
        try:
            db.rollback()
        except Exception:
            pass
        logger.warning("Release backfill skipped for document_ref=%s (%s); will retry next run.", file_ref, type(exc).__name__)
        return False
    return True


def discover_knowledge_base_files() -> List[Path]:
    """
    Recursively scans the one canonical knowledge-base source directory.

    Documents must live in ``knowledge_base/documents``.  Keeping a single source
    location prevents a document from being indexed from an obsolete folder and
    makes the inspector's source inventory reproducible.
    """
    source_dir = settings.DOCUMENTS_DIR
    if not source_dir.exists():
        logger.warning("Canonical knowledge-base directory does not exist: %s", source_dir)
        return []

    logger.info("Scanning the canonical knowledge-base directory recursively.")
    file_list = sorted(
        (path for path in source_dir.rglob("*") if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS),
        key=lambda path: (path.name.lower(), str(path).lower()),
    )
    logger.info(f"Total supported documents discovered: {len(file_list)}")
    return file_list


def run_ingestion(db: Session = None) -> List[Dict[str, Any]]:
    """
    Executes the enterprise idempotent ingestion pipeline:
    1. Recursively discovers all PDF, TXT, and Markdown files across the knowledge base.
    2. Computes SHA-256 hashes for strict idempotency (skips unchanged documents).
    3. Safely purges and re-indexes modified documents.
    4. Applies structure-aware, hierarchical chunking for procedures, tables, and sections.
    5. Generates 384-dimensional dense embeddings in high-throughput batches.
    6. Stores chunk records and invalidates retrieval memory caches.
    """
    should_close_db = False
    if db is None:
        init_db()
        db = SessionLocal()
        should_close_db = True

    results = []
    doc_files = discover_knowledge_base_files()

    if not doc_files:
        logger.warning("No documents found in knowledge base directories.")
        if should_close_db:
            db.close()
        return results

    BATCH_EMBED_SIZE = 64

    for doc_path in doc_files:
        filename = doc_path.name
        file_ref = privacy_fingerprint(filename)
        file_hash = document_service.compute_file_hash(doc_path)

        # Idempotency check: check if document already exists with same hash and valid chunks
        existing_doc = db.query(Document).filter(Document.filename == filename).first()
        if existing_doc and existing_doc.file_hash == file_hash:
            chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == existing_doc.id)
            chunk_count = chunks.count()
            compatible_count = chunks.filter(
                DocumentChunk.embedding_model == embedding_service.embedding_model,
                DocumentChunk.embedding_version == embedding_service.embedding_version,
            ).count()
            if chunk_count > 0 and compatible_count == chunk_count:
                logger.info("Skipping document_ref=%s: unchanged (%d chunks).", file_ref, chunk_count)
                backfill_release_if_unchecked(db, existing_doc, doc_path, file_ref)
                results.append({
                    "filename": filename,
                    "status": "skipped",
                    "reason": "already_up_to_date",
                    "chunks": chunk_count
                })
                continue
            if chunk_count:
                logger.info("Re-embedding document_ref=%s: stored embeddings do not match configured provenance.", file_ref)

        logger.info("Processing document_ref=%s size_mb=%.2f.", file_ref, doc_path.stat().st_size / (1024 * 1024))
        pages = document_service.extract_document_pages(doc_path)
        page_count = len(pages)

        # If document already exists with different hash, purge old chunks safely
        if existing_doc:
            logger.info("Updating document_ref=%s (reindexing changed contents).", file_ref)
            db.query(DocumentChunk).filter(DocumentChunk.document_id == existing_doc.id).delete()
            existing_doc.file_hash = file_hash
            existing_doc.page_count = page_count
            reset_document_release(existing_doc)
            record_document_release(existing_doc, pages)
            doc_record = existing_doc
        else:
            doc_info = document_service.get_document_info(filename)
            doc_record = Document(
                filename=filename,
                title=doc_info["title"],
                file_hash=file_hash,
                version="1.0",
                page_count=page_count,
                source_tier=corpus_service.initial_source_tier(filename),
            )
            record_document_release(doc_record, pages)
            db.add(doc_record)
            db.commit()
            db.refresh(doc_record)

        # Generate structure-aware hierarchical chunks
        all_chunk_dicts = []
        for page_data in pages:
            page_num = page_data["page_number"]
            page_text = page_data["text"]
            active_section = page_data.get("active_section", "Overview")
            active_subsection = page_data.get("active_subsection", "")

            chunks = document_service.chunk_page_text(
                text=page_text,
                page_number=page_num,
                document_name=filename,
                active_section=active_section,
                active_subsection=active_subsection
            )
            all_chunk_dicts.extend(chunks)

        total_chunks = len(all_chunk_dicts)
        logger.info("Generated %d structure-aware chunks for document_ref=%s; generating embeddings.", total_chunks, file_ref)

        # Process embeddings and database insertion in streaming batches
        inserted_chunks = 0
        for i in range(0, total_chunks, BATCH_EMBED_SIZE):
            batch = all_chunk_dicts[i : i + BATCH_EMBED_SIZE]
            texts_to_embed = [c["chunk_text"] for c in batch]
            embeddings = embedding_service.embed_batch(texts_to_embed)
            inserted_batch = []

            for j, chunk_data in enumerate(batch):
                meta = dict(chunk_data["metadata"])
                meta["document_id"] = doc_record.id

                chunk_record = DocumentChunk(
                    document_id=doc_record.id,
                    document_name=filename,
                    chunk_index=i + j,
                    page_number=chunk_data["page_number"],
                    section=chunk_data["section"],
                    chunk_text=chunk_data["chunk_text"],
                    metadata_json=json.dumps(meta),
                    embedding=embeddings[j],
                    embedding_model=embedding_service.embedding_model,
                    embedding_version=embedding_service.embedding_version,
                )
                db.add(chunk_record)
                inserted_batch.append(chunk_record)
                inserted_chunks += 1

            if settings.RAG_DENSE_EMBEDDING_PROFILE != "minilm":
                db.flush()  # materialize chunk IDs before creating sidecar foreign-key rows
                db.add_all(build_active_profile_rows(inserted_batch))
            db.commit()
            if total_chunks > 100:
                logger.info("Progress document_ref=%s: %d/%d chunks embedded.", file_ref, inserted_chunks, total_chunks)

        logger.info("Successfully ingested document_ref=%s pages=%d chunks=%d.", file_ref, page_count, inserted_chunks)
        results.append({
            "filename": filename,
            "status": "ingested",
            "page_count": page_count,
            "chunks": inserted_chunks
        })

    # Invalidate retrieval in-memory cache to make all newly indexed vectors immediately searchable
    try:
        retrieval_service.invalidate_cache()
        logger.info("Retrieval service cache invalidated. New vectors are live.")
    except Exception as e:
        logger.warning(f"Could not invalidate retrieval cache: {e}")

    if should_close_db:
        db.close()

    return results


if __name__ == "__main__":
    logger.info("Starting Enterprise RAG Ingestion Pipeline...")
    res = run_ingestion()
    logger.info(f"Ingestion finished. Summary: {res}")
