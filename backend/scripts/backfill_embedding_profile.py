"""Resumably embed existing document chunks into the dense-profile sidecar table (chunk_embeddings).

This is the supported way to adopt or repair a dense retrieval profile: it never re-extracts, re-OCRs,
re-chunks or re-embeds the base column (see ingestion/incremental.py, audit M-2).

Examples (run from repository root):
  python -m backend.scripts.backfill_embedding_profile --profile bge_m3 --report
  python -m backend.scripts.backfill_embedding_profile --profile bge_m3 --batch-size 8
  python -m backend.scripts.backfill_embedding_profile --profile bge_m3 --batch-size 8 --run-id <RUN_ID>
  python -m backend.scripts.backfill_embedding_profile --profile bge_m3 --document-id <DOCUMENT_ID>

A chunk is pending when it has no sidecar row for the profile, or only a stale one (different model, revision,
version, dimensions or preprocessing). Stale rows are replaced inside the same transaction that writes the new
vector, so a chunk always has at most one row per profile (unique constraint) and never loses its vector before
the replacement is committed. Committed batches are checkpoints: a rerun selects only what is still pending,
so the command is idempotent and resumes after any interruption (Ctrl+C / SIGTERM finish the current batch's
transaction boundary: the batch either committed or rolled back). The core document_chunks and message
embeddings and all document access metadata are read-only throughout.
"""
import argparse
import sys
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import or_

from backend.app.database import SessionLocal
from backend.app.models.chunk import DocumentChunk
from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.models.embedding_backfill_run import EmbeddingBackfillRun
from backend.app.services.embedding_coverage import compatible_sidecar, sidecar_coverage
from backend.app.services.embedding_profiles import PROFILES, get_profile
from backend.app.services.embedding_service import embedding_service


def _pending_query(db, profile, document_id=None):
    query = (
        db.query(DocumentChunk.id, DocumentChunk.chunk_text)
        .outerjoin(ChunkEmbedding, compatible_sidecar(profile))
        .filter(ChunkEmbedding.id.is_(None))
    )
    if document_id:
        query = query.filter(DocumentChunk.document_id == document_id)
    return query


def _pending_chunks(db, profile_key, limit: int, document_id=None):
    profile = get_profile(profile_key) if isinstance(profile_key, str) else profile_key
    return _pending_query(db, profile, document_id).order_by(DocumentChunk.insertion_order).limit(limit).all()


def coverage(db, profile_key: str, document_id=None) -> dict:
    """Counts of compatible, stale and missing sidecar vectors for one profile."""
    return sidecar_coverage(db, profile_key, document_id)


def _write_batch(db, profile, rows, vectors):
    chunk_ids = [row.id for row in rows]
    # Replace stale rows of this profile for exactly these chunks, in the same transaction as the insert.
    db.query(ChunkEmbedding).filter(
        ChunkEmbedding.chunk_id.in_(chunk_ids), ChunkEmbedding.embedding_key == profile.key,
    ).filter(or_(
        ChunkEmbedding.model_name != profile.model, ChunkEmbedding.model_revision != profile.revision,
        ChunkEmbedding.embedding_version != profile.version, ChunkEmbedding.dimensions != profile.dimensions,
        ChunkEmbedding.preprocessing != profile.preprocessing,
    )).delete(synchronize_session=False)
    for row, vector in zip(rows, vectors):
        if len(vector) != profile.dimensions:
            raise ValueError(f"invalid vector dimension for chunk {row.id}")
        db.add(ChunkEmbedding(
            chunk_id=row.id, embedding_key=profile.key, model_name=profile.model,
            model_revision=profile.revision, embedding_version=profile.version,
            dimensions=profile.dimensions, preprocessing=profile.preprocessing, embedding=vector,
        ))
    db.flush()


def run(profile_key: str, batch_size: int, run_id: str | None = None, document_id: str | None = None,
        max_batches: int | None = None) -> int:
    profile = get_profile(profile_key)
    if profile.key == "minilm":
        raise ValueError("minilm vectors live in the core column; there is no sidecar to backfill")
    if batch_size < 1 or batch_size > 128:
        raise ValueError("batch-size must be between 1 and 128")
    run_id = run_id or str(uuid.uuid4())
    with SessionLocal() as db:
        run_row = db.get(EmbeddingBackfillRun, run_id)
        if run_row and run_row.embedding_key != profile.key:
            raise ValueError("run-id belongs to a different embedding profile")
        if not run_row:
            run_row = EmbeddingBackfillRun(
                run_id=run_id, embedding_key=profile.key, status="running", processed_count=0, failed_count=0
            )
            db.add(run_row)
            db.commit()
        else:
            run_row.status = "running"
            run_row.last_error = None
            db.commit()
        print(f"run_id={run_id} profile={profile.key} model={profile.model_ref} dim={profile.dimensions} "
              f"runtime={embedding_service.dense_runtime()}")

        batches = 0
        try:
            while True:
                rows = _pending_chunks(db, profile, batch_size, document_id)
                if not rows:
                    run_row.status = "complete"
                    run_row.updated_at = datetime.now(timezone.utc)
                    db.commit()
                    report = coverage(db, profile.key, document_id)
                    if report["missing"] or report["stale"]:
                        print(f"status=incomplete missing={report['missing']} stale={report['stale']} run_id={run_id}")
                        return 2
                    print(f"status=complete processed={run_row.processed_count} failed={run_row.failed_count} "
                          f"coverage={report['coverage']} run_id={run_id}")
                    return 0
                if max_batches is not None and batches >= max_batches:
                    run_row.status = "paused"
                    run_row.updated_at = datetime.now(timezone.utc)
                    db.commit()
                    print(f"status=paused processed={run_row.processed_count} run_id={run_id}")
                    return 3

                chunk_ids = [row.id for row in rows]
                try:
                    encode_started = time.perf_counter()
                    vectors = embedding_service.embed_profile_batch(
                        profile.key, [row.chunk_text for row in rows], batch_size=batch_size,
                    )
                    encode_seconds = max(time.perf_counter() - encode_started, 1e-9)
                    if len(vectors) != len(rows):
                        raise ValueError(f"encoder returned {len(vectors)} vectors for {len(rows)} chunks")
                    _write_batch(db, profile, rows, vectors)
                    run_row.processed_count += len(rows)
                    run_row.last_chunk_id = chunk_ids[-1]
                    run_row.updated_at = datetime.now(timezone.utc)
                    db.commit()
                except Exception as exc:
                    db.rollback()
                    run_row = db.get(EmbeddingBackfillRun, run_id)
                    run_row.failed_count += len(rows)
                    run_row.status = "failed"
                    run_row.last_chunk_id = chunk_ids[-1]
                    # Keep error reporting actionable without storing chunk text or provider credentials:
                    # the stored record names the exception types only (the wrapper alone, RuntimeError, does
                    # not tell a memory failure from a bad input); the console also gets the cause message.
                    cause = exc.__cause__ or exc.__context__
                    kind = type(exc).__name__ + (f" (cause: {type(cause).__name__})" if cause is not None else "")
                    run_row.last_error = f"{kind}: batch failed ({len(rows)} chunks)"[:500]
                    run_row.updated_at = datetime.now(timezone.utc)
                    db.commit()
                    detail = " ".join(str(cause if cause is not None else exc).split())[:200]
                    print(f"status=failed batch_size={len(rows)} chunk_ids={','.join(chunk_ids)} error={kind} "
                          f"detail={detail!r} run_id={run_id}", file=sys.stderr)
                    return 1
                batches += 1
                print(
                    f"checkpoint processed={run_row.processed_count} last_chunk_id={run_row.last_chunk_id} "
                    f"batch_embedding_seconds={encode_seconds:.3f} "
                    f"batch_embeddings_per_second={len(rows) / encode_seconds:.2f} run_id={run_id}"
                )
        except KeyboardInterrupt:
            db.rollback()
            run_row = db.get(EmbeddingBackfillRun, run_id)
            run_row.status = "interrupted"
            run_row.updated_at = datetime.now(timezone.utc)
            db.commit()
            print(f"status=interrupted processed={run_row.processed_count} run_id={run_id} (rerun to resume)")
            return 130


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", required=True, choices=tuple(k for k in PROFILES if k != "minilm"))
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--run-id", help="Resume/report against an existing run id; pending vectors are always re-queried")
    parser.add_argument("--document-id", help="Only backfill chunks of this document")
    parser.add_argument("--max-batches", type=int, help="Stop (resumably) after this many batches")
    parser.add_argument("--report", action="store_true", help="Print coverage and exit without embedding")
    args = parser.parse_args()
    if args.report:
        with SessionLocal() as db:
            print(coverage(db, args.profile, args.document_id))
        return 0
    return run(args.profile, args.batch_size, args.run_id, args.document_id, args.max_batches)


if __name__ == "__main__":
    raise SystemExit(main())
