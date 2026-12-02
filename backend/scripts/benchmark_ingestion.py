"""Isolated ingestion benchmark runner for Phase 1+ baseline and phase-over-phase comparisons.

Runs against an isolated ``*_test`` PostgreSQL database and a temporary copy of representative
SAP BRIM PDFs so production/dev knowledge-base data is never modified.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

from sqlalchemy.engine import make_url

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

DEFAULT_BENCHMARK_PDFS = [
    ("small", "SAP_BRIM_CC_RAG_Knowledge_Base.pdf"),
    ("medium", "SAP_BRIM_FICA_RAG_Knowledge_Base.pdf"),
    ("large", "CC_Administration_and_Operation_Guide-1-260.pdf"),
]

NUMERIC_METRICS = [
    "pages_processed",
    "chunks_generated",
    "embeddings_generated",
    "pdf_open_count",
    "pdf_open_init_s",
    "page_extraction_s",
    "text_preprocessing_s",
    "metadata_calc_s",
    "chunking_s",
    "embedding_s",
    "embedding_lock_wait_s",
    "db_staging_s",
    "db_insert_commit_s",
    "queue_wait_s",
    "resource_wait_s",
    "checkpoint_s",
    "total_s",
    "chunks_per_sec",
    "embeddings_per_sec",
    "cpu_percent",
    "peak_rss_mb",
    "available_ram_mb",
    "worker_utilization_pct",
]


def _configure_isolated_test_db() -> str:
    from backend.app.config import settings

    explicit = os.getenv("TEST_DATABASE_URL", "").strip()
    if explicit:
        url = make_url(explicit)
    else:
        url = make_url(settings.DATABASE_URL)
        if not url.database.endswith("_test"):
            url = url.set(database=f"{url.database}_test")
    if not url.database.endswith("_test"):
        raise RuntimeError(f"Refusing to run benchmark against non-test database '{url.database}'.")
    resolved = url.render_as_string(hide_password=False)
    settings.DATABASE_URL = resolved
    os.environ["DATABASE_URL"] = resolved
    settings.INGESTION_WORKER_MODE = "off"
    settings.RETRIEVAL_CACHE_WARMUP = False
    settings.INGESTION_PERF_ENABLED = True
    return resolved


def _cleanup_bench_docs(db, doc_ids: List[str], job_ids: List[str]) -> None:
    from backend.app.models.chunk import DocumentChunk
    from backend.app.models.document import Document
    from backend.app.models.ingestion import IngestionJob, IngestionStagedChunk, IngestionTask

    if doc_ids:
        db.query(IngestionStagedChunk).filter(IngestionStagedChunk.document_id.in_(doc_ids)).delete(synchronize_session=False)
        db.query(DocumentChunk).filter(DocumentChunk.document_id.in_(doc_ids)).delete(synchronize_session=False)
        db.query(IngestionTask).filter(IngestionTask.document_id.in_(doc_ids)).delete(synchronize_session=False)
        db.query(Document).filter(Document.id.in_(doc_ids)).delete(synchronize_session=False)
    if job_ids:
        db.query(IngestionJob).filter(IngestionJob.id.in_(job_ids)).delete(synchronize_session=False)
    db.commit()


def _median_summary(runs: List[Dict[str, Any]], tier: str, filename: str, size_bytes: int) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "tier": tier,
        "filename": filename,
        "size_mb": round(size_bytes / (1024 * 1024), 4),
        "repeats": len(runs),
        "succeeded": sum(1 for r in runs if r.get("status") in ("completed", "ingested")),
        "failed": sum(1 for r in runs if r.get("status") not in ("completed", "ingested")),
        "embeddings_enabled": all(bool(r.get("embeddings_enabled", True)) for r in runs),
    }
    for key in NUMERIC_METRICS:
        vals = [float(r[key]) for r in runs if r.get(key) is not None]
        out[key] = round(statistics.median(vals), 4) if vals else None
    return out


def run_benchmarks(repeats: int = 3, output_dir: Path | None = None) -> Dict[str, Any]:
    _configure_isolated_test_db()

    from backend.app.config import settings
    from backend.app.database import SessionLocal, run_migrations
    from backend.app.ingestion import task_queue as tq
    from backend.app.ingestion.perf import register_perf_sink, unregister_perf_sink
    from backend.app.ingestion.worker import drain_job_inline
    from backend.app.models.document import Document
    from backend.app.services.document_service import document_service
    from backend.app.services.embedding_service import embedding_service

    run_migrations()

    # Warm the embedding model once so repeated runs measure steady-state document ingestion.
    t_warm = time.perf_counter()
    embedding_service.embed_batch(["SAP BRIM benchmark warmup FKKINV_MON"])
    warmup_s = round(time.perf_counter() - t_warm, 3)

    source_docs_dir = settings.DOCUMENTS_DIR
    out_dir = output_dir or ROOT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    all_runs: List[Dict[str, Any]] = []
    medians: List[Dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="brim_bench_") as tmp_dir:
        tmp_docs = Path(tmp_dir)
        orig_docs_dir = settings.DOCUMENTS_DIR
        settings.DOCUMENTS_DIR = tmp_docs
        try:
            for tier, filename in DEFAULT_BENCHMARK_PDFS:
                src = source_docs_dir / filename
                if not src.is_file():
                    raise FileNotFoundError(f"Benchmark PDF missing: {src}")
                dst = tmp_docs / filename
                shutil.copy2(src, dst)
                size_bytes = dst.stat().st_size

                tier_runs: List[Dict[str, Any]] = []
                for run_idx in range(1, repeats + 1):
                    captured: List[Dict[str, Any]] = []
                    register_perf_sink(captured.append)
                    created_doc_ids: List[str] = []
                    created_job_ids: List[str] = []
                    try:
                        with SessionLocal() as db:
                            doc = Document(
                                id=str(uuid.uuid4()),
                                filename=filename,
                                title=document_service.get_document_info(filename)["title"],
                                file_hash=f"bench-{uuid.uuid4().hex}",
                                file_type="pdf",
                                status="pending",
                                file_size_bytes=size_bytes,
                                source_tier="official_sap",
                            )
                            db.add(doc)
                            db.commit()
                            created_doc_ids.append(doc.id)

                            job, added, _ = tq.enqueue(db, document_ids=[doc.id], force=True, dedicated=True)
                            created_job_ids.append(job.id)
                            assert added == 1

                        drain_job_inline(job.id, session_factory=SessionLocal)
                    finally:
                        unregister_perf_sink(captured.append)
                        with SessionLocal() as db:
                            _cleanup_bench_docs(db, created_doc_ids, created_job_ids)

                    if not captured:
                        raise RuntimeError(f"No perf summary captured for {filename} run {run_idx}")
                    rec = dict(captured[-1])
                    rec["tier"] = tier
                    rec["filename"] = filename
                    rec["run_index"] = run_idx
                    rec["size_mb"] = round(size_bytes / (1024 * 1024), 4)
                    tier_runs.append(rec)
                    all_runs.append(rec)
                    print(
                        f"[{tier}] {filename} run {run_idx}/{repeats}: "
                        f"total={rec['total_s']}s pages={rec['pages_processed']} "
                        f"chunks={rec['chunks_generated']} pdf_opens={rec['pdf_open_count']} "
                        f"emb={rec['embedding_s']}s peak_rss={rec['peak_rss_mb']}MB",
                        flush=True,
                    )

                medians.append(_median_summary(tier_runs, tier, filename, size_bytes))
        finally:
            settings.DOCUMENTS_DIR = orig_docs_dir

    payload = {
        "phase": "phase_1_baseline",
        "pipeline": "queue (drain_job_inline)",
        "embeddings_enabled": True,
        "embedding_model": embedding_service.embedding_model,
        "embedding_warmup_s": warmup_s,
        "segment_pages": settings.INGESTION_SEGMENT_PAGES,
        "repeats": repeats,
        "medians": medians,
        "runs": all_runs,
    }

    json_path = out_dir / "PHASE_1_BASELINE_BENCHMARK.json"
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    csv_path = out_dir / "PHASE_1_BASELINE_BENCHMARK.csv"
    fieldnames = [
        "tier", "filename", "size_mb", "repeats", "succeeded", "failed", "embeddings_enabled",
        *NUMERIC_METRICS,
    ]
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in medians:
            writer.writerow({k: row.get(k) for k in fieldnames})

    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Run isolated ingestion baseline benchmarks.")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--output-dir", type=Path, default=ROOT_DIR)
    args = parser.parse_args()
    run_benchmarks(repeats=args.repeats, output_dir=args.output_dir)


if __name__ == "__main__":
    main()

