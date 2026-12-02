"""Tests for Phase 1 configurable stage-wise ingestion performance instrumentation."""

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.config import settings
from backend.app.ingestion import executor
from backend.app.ingestion.perf import (
    IngestionPerfTracker,
    bind_tracker,
    get_active_tracker,
    register_perf_sink,
    unregister_perf_sink,
)
from backend.app.security.log_safety import privacy_fingerprint

fitz = pytest.importorskip("fitz")


def _make_sample_pdf(path: Path, pages: int = 5) -> Path:
    doc = fitz.open()
    for i in range(1, pages + 1):
        page = doc.new_page()
        page.insert_text(
            (40, 60),
            f"1.{i} SAP BRIM Convergent Invoicing\n"
            f"Transaction FKKINV_MON processes billable items in DFKKINVDOC_H for page {i}. "
            + ("Convergent invoicing groups billable items by contract account. " * 6),
            fontsize=8,
        )
    doc.save(str(path))
    doc.close()
    return path


def test_perf_tracker_disabled_by_feature_flag(monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_PERF_ENABLED", False)
    tracker = IngestionPerfTracker(pipeline="queue", document_ref="abc123")
    with bind_tracker(tracker) as bound:
        assert bound is None
        assert get_active_tracker() is None


def test_perf_tracker_records_stages_and_redacts_sensitive_content(caplog, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_PERF_ENABLED", True)
    captured = []
    register_perf_sink(captured.append)
    try:
        secret_filename = "Confidential_Client_ACME_BRIM.pdf"
        doc_ref = privacy_fingerprint(secret_filename)
        tracker = IngestionPerfTracker(
            pipeline="queue",
            document_ref=doc_ref,
            task_id="task1234",
            worker_concurrency=2,
            worker_active_slots=1,
            queue_wait_s=0.125,
        )
        with caplog.at_level(logging.INFO, logger="ingestion.perf"):
            with bind_tracker(tracker):
                assert get_active_tracker() is tracker
                tracker.inc_pdf_open(2)
                tracker.add_stage("pdf_open_init_s", 0.01)
                tracker.add_stage("page_extraction_s", 0.05)
                tracker.add_stage("text_preprocessing_s", 0.02)
                tracker.add_stage("metadata_calc_s", 0.005)
                tracker.add_stage("chunking_s", 0.04)
                tracker.add_stage("embedding_s", 0.2)
                tracker.add_stage("embedding_lock_wait_s", 0.01)
                tracker.add_stage("db_staging_s", 0.015)
                tracker.add_stage("db_insert_commit_s", 0.03)
                tracker.add_stage("checkpoint_s", 0.005)
                tracker.pages_processed = 5
                tracker.chunks_generated = 10
                tracker.embeddings_generated = 10
            summary = tracker.finalize("completed")

        assert len(captured) == 1
        assert summary["pdf_open_count"] == 2
        assert summary["chunks_generated"] == 10
        assert summary["embeddings_generated"] == 10
        assert summary["chunks_per_sec"] == 250.0
        assert summary["embeddings_per_sec"] == 50.0
        assert summary["worker_utilization_pct"] == 50.0
        assert summary["document_ref"] == doc_ref
        assert secret_filename not in json.dumps(summary)
        assert any("INGESTION_PERF" in rec.message and secret_filename not in rec.message for rec in caplog.records)
    finally:
        unregister_perf_sink(captured.append)


def test_executor_pdf_instrumentation_counts_pdf_opens_per_segment(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_PERF_ENABLED", True)
    monkeypatch.setattr(settings, "INGESTION_PHASE3_PDF_REUSE_ENABLED", False)
    monkeypatch.setattr(settings, "INGESTION_SEGMENT_PAGES", 2)

    pdf_path = _make_sample_pdf(tmp_path / "SAP_BRIM_Perf_Test.pdf", pages=5)
    monkeypatch.setattr(executor, "_commit", lambda db, task, ctx: None)
    monkeypatch.setattr(executor, "_stage_chunks", lambda db, task, document, chunks: len(chunks))

    task = SimpleNamespace(id="task-perf-1", total_pages=0, next_page=1, chunks_staged=0, stage="")
    doc = SimpleNamespace(
        id="doc-1",
        filename=pdf_path.name,
        title="SAP BRIM Perf Test",
        page_count=None,
        stage="",
        sap_release=None,
        release_checked_at=None,
    )
    ctx = executor.TaskContext("worker-1")

    tracker = IngestionPerfTracker(
        pipeline="queue",
        document_ref=privacy_fingerprint(pdf_path.name),
        task_id="task-per",
    )
    with bind_tracker(tracker):
        executor._process_pdf(None, task, doc, pdf_path, ctx)
    summary = tracker.finalize("completed")

    # 1 open in pdf_page_count + 3 opens for 5 pages with segment_pages=2 (pages 1-2, 3-4, 5)
    assert summary["pdf_open_count"] == 4
    assert summary["pages_processed"] == 5
    assert summary["chunks_generated"] >= 5
    assert summary["page_extraction_s"] > 0
    assert summary["chunking_s"] > 0

