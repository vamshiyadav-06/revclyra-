import sys
import json
import time
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional
from sqlalchemy import insert
from sqlalchemy.orm import Session

# Ensure project root is on sys.path if invoked directly
ROOT_DIR = Path(__file__).resolve().parent.parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.app.config import settings
from backend.app.database import NUL, NUL_REPLACEMENT, SessionLocal, init_db
from backend.app.models.document import Document
from backend.app.models.chunk import DocumentChunk
from backend.app.ingestion.embedding_cache import build_embed_cache_context, embedding_cache
from backend.app.services.embedding_storage import build_active_profile_rows
from backend.app.services.document_service import bind_document_metadata_cache, document_service
from backend.app.services.corpus_service import corpus_service
from backend.app.services.embedding_service import embedding_service
from backend.app.services.embedding_profiles import model_aliases
from backend.app.services.retrieval_service import retrieval_service
# Shared with the upload queue (executor.py); imported here so run_ingestion keeps calling them by these names
# (tests patch ingest.reset_document_release / ingest.record_document_release).
from backend.app.services.sap_release import record_document_release, release_for_document, reset_document_release  # noqa: F401
from backend.app.ingestion.incremental import current_processing_signature, evaluate_document_ingestion
from backend.app.ingestion.perf import (
    IngestionPerfTracker, bind_tracker, is_perf_enabled, measure_active,
)
from backend.app.security.log_safety import privacy_fingerprint

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger("ingestion")

SUPPORTED_EXTENSIONS = {".pdf", ".txt", ".md", ".markdown"}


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


def run_ingestion(db: Session = None, force: bool = False) -> List[Dict[str, Any]]:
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
        tracker: Optional[IngestionPerfTracker] = (
            IngestionPerfTracker(pipeline="legacy_ingest", document_ref=file_ref, embeddings_enabled=True)
            if is_perf_enabled() else None
        )
        doc_status = "failed"
        try:
            with bind_tracker(tracker), bind_document_metadata_cache(filename, "", ""):
                file_hash = document_service.compute_file_hash(doc_path)
                file_ext = doc_path.suffix.lstrip(".").lower() or "pdf"
                file_size_bytes = int(doc_path.stat().st_size)

                # Idempotency & incremental check (filename primary, file_hash fallback)
                existing_doc = db.query(Document).filter(Document.filename == filename).first()
                if existing_doc is None:
                    existing_doc = db.query(Document).filter(Document.file_hash == file_hash).first()
                if existing_doc is not None:
                    if getattr(settings, "INGESTION_PHASE3_INCREMENTAL_ENABLED", True):
                        needs, reason, _ = evaluate_document_ingestion(db, existing_doc, disk_path=doc_path, force=force)
                        if not needs:
                            logger.info("Skipping document_ref=%s: unchanged (%s).", file_ref, reason)
                            backfill_release_if_unchecked(db, existing_doc, doc_path, file_ref)
                            results.append({
                                "filename": filename,
                                "status": "skipped",
                                "reason": reason,
                                "chunks": db.query(DocumentChunk).filter(DocumentChunk.document_id == existing_doc.id).count(),
                            })
                            doc_status = "skipped"
                            continue
                        logger.info("Reprocessing document_ref=%s (%s).", file_ref, reason)
                    elif existing_doc.file_hash == file_hash and not force:
                        chunks = db.query(DocumentChunk).filter(DocumentChunk.document_id == existing_doc.id)
                        chunk_count = chunks.count()
                        compatible_count = chunks.filter(
                            DocumentChunk.embedding_model.in_(model_aliases(embedding_service.embedding_model)),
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
                            doc_status = "skipped"
                            continue
                        if chunk_count:
                            logger.info("Re-embedding document_ref=%s: stored embeddings do not match configured provenance.", file_ref)

                if file_ext == "pdf":
                    from backend.app.services.document_extractor import PDFPageLimitError, pdf_page_count
                    actual_pages = pdf_page_count(doc_path)
                    if actual_pages > settings.MAX_PDF_PAGES:
                        raise PDFPageLimitError(f"PDF exceeds the configured {settings.MAX_PDF_PAGES}-page limit.")
                logger.info("Processing document_ref=%s size_mb=%.2f.", file_ref, file_size_bytes / (1024 * 1024))
                pages = document_service.extract_document_pages(doc_path)
                page_count = len(pages)
                if page_count > settings.MAX_PDF_PAGES:
                    from backend.app.services.document_extractor import PDFPageLimitError
                    raise PDFPageLimitError(f"Document exceeds the configured {settings.MAX_PDF_PAGES}-page limit.")
                if tracker:
                    tracker.pages_processed += page_count

                # Generate structure-aware hierarchical chunks before mutating existing indexed chunks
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
                if tracker:
                    tracker.chunks_generated += total_chunks
                logger.info("Generated %d structure-aware chunks for document_ref=%s; generating embeddings.", total_chunks, file_ref)

                if existing_doc:
                    doc_record = existing_doc
                    doc_record.file_type = file_ext
                    doc_record.file_size_bytes = file_size_bytes
                    is_existing = True
                else:
                    with measure_active("metadata_calc_s"):
                        doc_info = document_service.get_document_info(filename)
                    doc_record = Document(
                        filename=filename,
                        title=doc_info["title"],
                        file_type=file_ext,
                        file_size_bytes=file_size_bytes,
                        file_hash=file_hash,
                        version="1.0",
                        page_count=page_count,
                        source_tier=corpus_service.initial_source_tier(filename),
                    )
                    with measure_active("metadata_calc_s"):
                        record_document_release(doc_record, pages)
                    with measure_active("db_insert_commit_s"):
                        db.add(doc_record)
                        db.commit()
                        db.refresh(doc_record)
                    is_existing = False

                # Compute all embeddings before replacing old chunks on existing docs so failures never lose live data
                use_cache = bool(getattr(settings, "INGESTION_EMBED_CACHE_ENABLED", True)) and (
                    not force or bool(getattr(settings, "INGESTION_EMBED_CACHE_ON_FORCE", True))
                )
                cache_ctx = build_embed_cache_context(
                    getattr(doc_record, "allowed_groups", None), profile_key="minilm"
                )
                if use_cache and is_existing:
                    try:
                        embedding_cache.seed_from_document_chunks(db, doc_record, cache_ctx)
                    except Exception as err:
                        logger.warning("Legacy ingest cache seed skipped (%s)", type(err).__name__)

                all_embeddings: List[List[float]] = []
                embed_bs = (
                    max(1, int(getattr(settings, "INGESTION_EMBED_BATCH_SIZE", BATCH_EMBED_SIZE)))
                    if getattr(settings, "INGESTION_PHASE2_BATCH_OPT_ENABLED", True)
                    else BATCH_EMBED_SIZE
                )
                for i in range(0, total_chunks, embed_bs):
                    batch = all_chunk_dicts[i : i + embed_bs]
                    texts_to_embed = [c["chunk_text"] for c in batch]
                    if use_cache:
                        cache_ok = False
                        hits: Dict[int, List[float]] = {}
                        misses: List[int] = []
                        keys: List[str] = []
                        try:
                            t_lu = time.perf_counter()
                            hits, misses, keys = embedding_cache.lookup_batch(texts_to_embed, cache_ctx)
                            cache_ok = True
                            if tracker:
                                tracker.add_stage("cache_lookup_s", time.perf_counter() - t_lu)
                                tracker.cache_hits += len(hits)
                                tracker.cache_misses += len(misses)
                        except Exception as err:
                            logger.warning("Legacy ingest cache fallback (%s)", type(err).__name__)

                        if cache_ok:
                            if misses:
                                miss_texts = [texts_to_embed[idx] for idx in misses]
                                t_emb = time.perf_counter() if tracker else 0.0
                                computed = embedding_service.embed_batch(miss_texts)
                                if tracker:
                                    tracker.add_stage("embedding_s", time.perf_counter() - t_emb)
                                    tracker.embeddings_generated += len(computed)
                                try:
                                    embedding_cache.store_batch([keys[idx] for idx in misses], computed, cache_ctx.embedding_dim)
                                except Exception as store_err:
                                    logger.warning("Legacy ingest cache store skipped (%s)", type(store_err).__name__)
                                for pos, idx in enumerate(misses):
                                    hits[idx] = computed[pos]
                            embs = [hits[idx] for idx in range(len(texts_to_embed))]
                        else:
                            t_emb = time.perf_counter() if tracker else 0.0
                            embs = embedding_service.embed_batch(texts_to_embed)
                            if tracker:
                                tracker.add_stage("embedding_s", time.perf_counter() - t_emb)
                                tracker.embeddings_generated += len(embs)
                    else:
                        t_emb = time.perf_counter() if tracker else 0.0
                        embs = embedding_service.embed_batch(texts_to_embed)
                        if tracker:
                            tracker.add_stage("embedding_s", time.perf_counter() - t_emb)
                            tracker.embeddings_generated += len(embs)
                    all_embeddings.extend(embs)

                if is_existing:
                    logger.info("Updating document_ref=%s (reindexing changed contents).", file_ref)
                    with measure_active("db_insert_commit_s"):
                        db.query(DocumentChunk).filter(DocumentChunk.document_id == existing_doc.id).delete(synchronize_session=False)
                    existing_doc.file_hash = file_hash
                    existing_doc.page_count = page_count
                    reset_document_release(existing_doc)
                    with measure_active("metadata_calc_s"):
                        record_document_release(existing_doc, pages)

                def _clean_nul(v):
                    return v.replace(NUL, NUL_REPLACEMENT) if isinstance(v, str) and NUL in v else v

                inserted_chunks = 0
                use_bulk = bool(getattr(settings, "INGESTION_PHASE4_BULK_INSERT_ENABLED", True)) and settings.RAG_DENSE_EMBEDDING_PROFILE == "minilm"
                if use_bulk:
                    import uuid as _uuid
                    bulk_bs = max(1, int(getattr(settings, "INGESTION_DB_BULK_BATCH_SIZE", 500)))
                    t_stage = time.perf_counter() if tracker else 0.0
                    mappings = []
                    for idx, chunk_data in enumerate(all_chunk_dicts):
                        meta = dict(chunk_data["metadata"])
                        meta["document_id"] = doc_record.id
                        mappings.append({
                            "id": str(_uuid.uuid4()),
                            "document_id": doc_record.id,
                            "document_name": _clean_nul(filename),
                            "chunk_index": idx,
                            "page_number": chunk_data["page_number"],
                            "section": _clean_nul(chunk_data["section"]),
                            "chunk_text": _clean_nul(chunk_data["chunk_text"]),
                            "metadata_json": _clean_nul(json.dumps(meta)),
                            "embedding": all_embeddings[idx],
                            "embedding_model": embedding_service.embedding_model,
                            "embedding_version": embedding_service.embedding_version,
                        })
                        inserted_chunks += 1
                    for b_off in range(0, len(mappings), bulk_bs):
                        db.execute(insert(DocumentChunk), mappings[b_off: b_off + bulk_bs])
                    if tracker:
                        tracker.add_stage("db_staging_s", time.perf_counter() - t_stage)
                else:
                    for i in range(0, total_chunks, BATCH_EMBED_SIZE):
                        batch = all_chunk_dicts[i : i + BATCH_EMBED_SIZE]
                        batch_embs = all_embeddings[i : i + BATCH_EMBED_SIZE]
                        inserted_batch = []

                        t_stage = time.perf_counter() if tracker else 0.0
                        for j, chunk_data in enumerate(batch):
                            meta = dict(chunk_data["metadata"])
                            meta["document_id"] = doc_record.id
                            meta["file_type"] = file_ext

                            chunk_record = DocumentChunk(
                                document_id=doc_record.id,
                                document_name=_clean_nul(filename),
                                chunk_index=i + j,
                                page_number=chunk_data["page_number"],
                                section=_clean_nul(chunk_data["section"]),
                                chunk_text=_clean_nul(chunk_data["chunk_text"]),
                                metadata_json=_clean_nul(json.dumps(meta)),
                                embedding=batch_embs[j],
                                embedding_model=embedding_service.embedding_model,
                                embedding_version=embedding_service.embedding_version,
                            )
                            db.add(chunk_record)
                            inserted_batch.append(chunk_record)
                            inserted_chunks += 1
                        if tracker:
                            tracker.add_stage("db_staging_s", time.perf_counter() - t_stage)

                        if settings.RAG_DENSE_EMBEDDING_PROFILE != "minilm":
                            with measure_active("db_insert_commit_s"):
                                db.flush()  # materialize chunk IDs before creating sidecar foreign-key rows
                            with measure_active("embedding_s"):
                                profile_rows = build_active_profile_rows(inserted_batch)
                            with measure_active("db_staging_s"):
                                db.add_all(profile_rows)

                doc_record.status = "completed"
                doc_record.stage = "Indexed"
                doc_record.vector_indexed = True
                doc_record.error_message = None
                if getattr(settings, "INGESTION_PHASE3_INCREMENTAL_ENABLED", True):
                    doc_record.version = current_processing_signature()
                with measure_active("db_insert_commit_s"):
                    db.commit()
                if tracker:
                    tracker.sample_memory()

                logger.info("Successfully ingested document_ref=%s pages=%d chunks=%d.", file_ref, page_count, inserted_chunks)
                results.append({
                    "filename": filename,
                    "status": "ingested",
                    "page_count": page_count,
                    "chunks": inserted_chunks
                })
                doc_status = "ingested"
        except (ValueError, OSError) as doc_err:
            doc_status = "failed"
            logger.error("Failed ingesting document_ref=%s (%s): %s", file_ref, type(doc_err).__name__, doc_err)
            try:
                db.rollback()
            except Exception:
                pass
            results.append({
                "filename": filename,
                "status": "failed",
                "error": str(doc_err),
            })
        except Exception:
            doc_status = "failed"
            try:
                db.rollback()
            except Exception:
                pass
            raise
        finally:
            if tracker is not None:
                tracker.finalize(doc_status)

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
