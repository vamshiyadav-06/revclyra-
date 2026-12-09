"""Create, inspect or drop the pgvector HNSW index used by RAG_DENSE_BACKEND=pgvector_hnsw.

  python -m backend.scripts.manage_dense_index status --profile bge_m3
  python -m backend.scripts.manage_dense_index create --profile bge_m3 [--m 16 --ef-construction 64]
  python -m backend.scripts.manage_dense_index drop --profile bge_m3 --yes

The bge_m3 index is a partial expression index on chunk_embeddings
((embedding::vector(1024)) vector_cosine_ops) WHERE embedding_key = 'bge_m3', built with CREATE INDEX
CONCURRENTLY (no write lock; reads and ingestion continue). A failed concurrent build leaves an INVALID index:
`status` reports it, and `drop` followed by `create` rebuilds it. The minilm index belongs to the baseline
migration and is not managed here. Nothing else in the database is changed.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from backend.app.config import settings  # noqa: E402
from backend.app.database import engine as app_engine  # noqa: E402  (same driver/URL handling as the app)
from backend.app.services import dense_backends  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("status", "create", "drop"))
    parser.add_argument("--profile", required=True)
    parser.add_argument("--m", type=int, default=16)
    parser.add_argument("--ef-construction", type=int, default=64)
    parser.add_argument("--maintenance-work-mem", default="512MB",
                        help="Session-only memory for the build (default 512MB)")
    parser.add_argument("--parallel-workers", type=int, default=None,
                        help="Session-only max_parallel_maintenance_workers (default: server setting). 0 builds in "
                             "one process without dynamic shared memory - use it when /dev/shm is small")
    parser.add_argument("--yes", action="store_true", help="Required for drop")
    args = parser.parse_args()

    url = make_url(settings.DATABASE_URL)
    print(f"database={url.database} host={url.host}:{url.port} profile={args.profile} "
          f"index={dense_backends.index_name(args.profile)}")
    engine = app_engine.execution_options(isolation_level="AUTOCOMMIT")  # CONCURRENTLY needs autocommit
    from sqlalchemy.orm import Session

    with engine.connect() as conn:
        if args.action == "status":
            with Session(bind=conn) as db:
                print(dense_backends.index_status(db, args.profile))
            return 0
        if args.action == "drop":
            if not args.yes:
                print("refusing to drop without --yes")
                return 2
            conn.exec_driver_sql(dense_backends.drop_index_sql(args.profile))
            print("dropped")
            return 0
        if not str(args.maintenance_work_mem).replace("MB", "").replace("GB", "").isdigit():
            raise SystemExit("--maintenance-work-mem must look like 512MB or 1GB")
        with Session(bind=conn) as db:
            existing = dense_backends.index_status(db, args.profile)
        if existing.get("exists") and not existing.get("valid"):
            # CREATE INDEX ... IF NOT EXISTS would silently keep the invalid index from a failed build.
            print(f"an INVALID index from a failed build exists: {existing}. Run `drop --yes`, then `create`.")
            return 1
        conn.exec_driver_sql(f"SET maintenance_work_mem = '{args.maintenance_work_mem}'")
        if args.parallel_workers is not None:
            conn.exec_driver_sql(f"SET max_parallel_maintenance_workers = {max(0, int(args.parallel_workers))}")
        rows = conn.execute(text("SELECT count(*) FROM chunk_embeddings WHERE embedding_key = :k"),
                            {"k": args.profile}).scalar()
        started = time.perf_counter()
        try:
            conn.exec_driver_sql(dense_backends.create_index_sql(args.profile, args.m, args.ef_construction))
        except OperationalError as exc:
            if "shared memory" in str(exc):
                print("build failed: the parallel build needs shared memory up to maintenance_work_mem, more than "
                      "the container's /dev/shm. Raise shm_size (docker-compose.prod.yml POSTGRES_SHM_SIZE), or "
                      "retry with --parallel-workers 0 or a smaller --maintenance-work-mem. The failed build left "
                      "an INVALID index: run `drop --yes` first.")
                return 1
            raise
        elapsed = time.perf_counter() - started
        with Session(bind=conn) as db:
            status = dense_backends.index_status(db, args.profile)
        print(f"rows={rows} build_seconds={elapsed:.1f} status={status}")
        return 0 if status.get("valid") else 1


if __name__ == "__main__":
    raise SystemExit(main())
