"""Resumably embed existing document chunks into the isolated candidate sidecar table.

Examples (run from repository root):
  python -m backend.scripts.backfill_embedding_profile --profile bge_m3 --batch-size 8
  python -m backend.scripts.backfill_embedding_profile --profile bge_small_en_v1_5 --batch-size 32
  python -m backend.scripts.backfill_embedding_profile --profile bge_m3 --batch-size 8 --run-id <RUN_ID>

Committed sidecar rows are checkpoints; reruns only select missing vectors. The core document_chunks
and message embeddings are read-only throughout this command.
"""
import argparse
import sys
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import func

from backend.app.database import SessionLocal
from backend.app.models.chunk import DocumentChunk
from backend.app.models.chunk_embedding import ChunkEmbedding
from backend.app.models.embedding_backfill_run import EmbeddingBackfillRun
from backend.app.services.embedding_profiles import get_profile
from backend.app.services.embedding_service import embedding_service


def _pending_chunks(db, profile_key: str, limit: int):
    return (
        db.query(DocumentChunk.id, DocumentChunk.chunk_text)
        .outerjoin(ChunkEmbedding, (ChunkEmbedding.chunk_id == DocumentChunk.id)
                   & (ChunkEmbedding.embedding_key == profile_key))
        .filter(ChunkEmbedding.id.is_(None))
        .order_by(DocumentChunk.insertion_order)
        .limit(limit)
        .all()
    )


def run(profile_key: str, batch_size: int, run_id: str | None = None) -> int:
    profile = get_profile(profile_key)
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
        print(f"run_id={run_id} profile={profile.key} model={profile.model}@{profile.revision} dim={profile.dimensions}")

        while True:
            rows = _pending_chunks(db, profile.key, batch_size)
            if not rows:
                run_row.status = "complete"
                run_row.updated_at = datetime.now(timezone.utc)
                db.commit()
                remaining = db.query(func.count(DocumentChunk.id)).outerjoin(
                    ChunkEmbedding,
                    (ChunkEmbedding.chunk_id == DocumentChunk.id) & (ChunkEmbedding.embedding_key == profile.key),
                ).filter(ChunkEmbedding.id.is_(None)).scalar()
                if remaining:
                    print(f"status=incomplete missing={remaining} run_id={run_id}")
                    return 2
                print(f"status=complete processed={run_row.processed_count} failed={run_row.failed_count} run_id={run_id}")
                return 0

            chunk_ids = [row.id for row in rows]
            try:
                encode_started = time.perf_counter()
                vectors = embedding_service.embed_profile_batch(
                    profile.key, [row.chunk_text for row in rows], batch_size=batch_size,
                )
                encode_seconds = max(time.perf_counter() - encode_started, 1e-9)
                if len(vectors) != len(rows):
                    raise ValueError(f"encoder returned {len(vectors)} vectors for {len(rows)} chunks")
                for row, vector in zip(rows, vectors):
                    if len(vector) != profile.dimensions:
                        raise ValueError(f"invalid vector dimension for chunk {row.id}")
                    db.add(ChunkEmbedding(
                        chunk_id=row.id, embedding_key=profile.key, model_name=profile.model,
                        model_revision=profile.revision, embedding_version=profile.version,
                        dimensions=profile.dimensions, preprocessing=profile.preprocessing, embedding=vector,
                    ))
                db.flush()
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
                # Keep error reporting actionable without storing chunk text or provider credentials.
                run_row.last_error = f"{type(exc).__name__}: batch failed ({len(rows)} chunks)"[:500]
                run_row.updated_at = datetime.now(timezone.utc)
                db.commit()
                print(f"status=failed batch_size={len(rows)} chunk_ids={','.join(chunk_ids)} error={type(exc).__name__} run_id={run_id}", file=sys.stderr)
                return 1
            print(
                f"checkpoint processed={run_row.processed_count} last_chunk_id={run_row.last_chunk_id} "
                f"batch_embedding_seconds={encode_seconds:.3f} "
                f"batch_embeddings_per_second={len(rows) / encode_seconds:.2f} run_id={run_id}"
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=("bge_m3", "bge_small_en_v1_5"))
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--run-id", help="Resume/report against an existing run id; missing vectors are always re-queried")
    args = parser.parse_args()
    return run(args.profile, args.batch_size, args.run_id)


if __name__ == "__main__":
    raise SystemExit(main())
