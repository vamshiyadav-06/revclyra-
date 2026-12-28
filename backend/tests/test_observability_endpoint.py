"""Phase 3: the token-protected GET /metrics route and the collectors behind it (CPU and memory, the answer
limiter, the inference queues, degraded searches and the ingestion queue)."""

import importlib.util
import logging
import time
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from backend.app.config import security_settings_errors, settings
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models.document import Document
from backend.app.models.ingestion import (
    JOB_RUNNING, TASK_COMPLETED, TASK_QUEUED, TASK_RUNNING, IngestionJob, IngestionTask, IngestionWorkerHeartbeat,
    utcnow,
)
from backend.app.observability import collectors, metrics, operations
from backend.tests.eval_summaries import DAY, ResultsFolder, make_summary

ROOT_DIR = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("validate_env_metrics", ROOT_DIR / "scripts" / "production" / "validate_env.py")
validate_env = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(validate_env)

client = TestClient(app)
TOKEN = "m" * 40

# A complete production .env that validate_env accepts (test-only values).
GOOD_ENV = {
    "APP_DOMAIN": "assistant.acme-test.org",
    "ALLOWED_ORIGINS": "https://assistant.acme-test.org",
    "DATABASE_URL": "postgresql://revclyra:Q2v8_private-db-pass@postgres:5432/revclyra",
    "SUPER_ADMIN_EMAIL": "admin@assistant.acme-test.org",
    "POSTGRES_PASSWORD": "Pg_private-root-pass-1",
    "SAP_BRIM_DB_PASSWORD": "Q2v8_private-db-pass",
    "REDIS_PASSWORD": "Redis_private-pass-2",
    "JWT_SECRET": "j" * 48,
    "SUPER_ADMIN_PASSWORD": "a-private-admin-password",
    "ENVIRONMENT": "production",
    "GROQ_API_KEY": "gsk_test_only_value",
}


def _value(name, **labels):
    return metrics.REGISTRY.get_sample_value(name, labels) or 0.0


def _scrape():
    return client.get("/metrics", headers={"Authorization": f"Bearer {TOKEN}"})


# --- the route ----------------------------------------------------------------------------------------------

def test_metrics_is_off_without_a_token(monkeypatch):
    monkeypatch.setattr(settings, "METRICS_TOKEN", "")
    assert _scrape().status_code == 404


@pytest.mark.parametrize("header", [None, "Bearer wrong-token", f"Basic {TOKEN}", TOKEN, f"Bearer {TOKEN}x"])
def test_metrics_refuses_a_missing_or_wrong_token(monkeypatch, header):
    monkeypatch.setattr(settings, "METRICS_TOKEN", TOKEN)
    response = client.get("/metrics", headers={"Authorization": header} if header else {})
    assert response.status_code == 401 and response.headers["WWW-Authenticate"] == "Bearer"
    assert "revclyra_" not in response.text


def test_metrics_answers_prometheus_text_with_the_token(monkeypatch):
    monkeypatch.setattr(settings, "METRICS_TOKEN", TOKEN)
    response = _scrape()
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/plain")
    for family in ("revclyra_build_info", "revclyra_answers_in_progress", "revclyra_memory_used_ratio",
                   "revclyra_process_cpu_seconds_total", "revclyra_questions_total"):
        assert family in response.text


def test_metrics_is_reachable_over_plain_http_in_production(monkeypatch):
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "METRICS_TOKEN", TOKEN)
    assert _scrape().status_code == 200


def test_metrics_is_not_in_the_openapi_schema():
    assert "/metrics" not in app.openapi()["paths"]


def test_one_failing_source_drops_only_its_own_families(monkeypatch):
    def broken():
        raise RuntimeError("inference queue state unavailable")
    monkeypatch.setattr(collectors.embedding_service, "runtime_status", broken)
    monkeypatch.setattr(settings, "METRICS_TOKEN", TOKEN)
    response = _scrape()
    assert response.status_code == 200
    assert "revclyra_embedding_events_total" not in response.text
    assert "revclyra_answers_in_progress" in response.text and "revclyra_memory_used_ratio" in response.text


# --- the answer-quality evaluation (Phase 4) ------------------------------------------------------------------

def test_eval_gauges_are_exported_when_a_summary_exists(tmp_path, monkeypatch):
    results = ResultsFolder(tmp_path, monkeypatch)
    results.write(make_summary(claims={**make_summary()["claims"], "citation_correctness": None},
                               regressions=[{"metric": "recall_at_10", "accepted": 0.7, "latest": 0.6}]))
    monkeypatch.setattr(settings, "METRICS_TOKEN", TOKEN)
    assert _scrape().status_code == 200
    sample = metrics.REGISTRY.get_sample_value
    assert sample("revclyra_eval_last_run_timestamp_seconds") == pytest.approx(time.time() - DAY, abs=5)
    assert sample("revclyra_eval_unsupported_claim_ratio") == 0.12
    assert sample("revclyra_eval_recall_at_10", {"basis": "official"}) == 0.7
    assert sample("revclyra_eval_tcode_false_acceptances") == 0 and sample("revclyra_eval_tcode_false_rejections") == 1
    assert sample("revclyra_eval_unsupported_question_pass_ratio") == 0.88
    assert sample("revclyra_eval_regressions") == 1 and sample("revclyra_eval_provisional") == 1
    assert sample("revclyra_eval_citation_correct_ratio") is None  # a figure the run could not measure is left out


def test_no_eval_gauges_without_a_summary(tmp_path, monkeypatch):
    ResultsFolder(tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "METRICS_TOKEN", TOKEN)
    response = _scrape()
    assert response.status_code == 200 and "revclyra_eval_" not in response.text


# --- memory -------------------------------------------------------------------------------------------------

def test_memory_ratio_uses_the_container_limit_when_one_exists(tmp_path):
    (tmp_path / "memory.current").write_text("1610612736\n")
    (tmp_path / "memory.max").write_text("3221225472\n")
    assert collectors.container_memory(tmp_path) == (1610612736, 3221225472)


def test_an_unlimited_container_reports_no_limit(tmp_path):
    (tmp_path / "memory.current").write_text("1000\n")
    (tmp_path / "memory.max").write_text("max\n")
    assert collectors.container_memory(tmp_path) == (1000, None)


def test_cgroup_v1_and_missing_files(tmp_path):
    v1 = tmp_path / "memory"
    v1.mkdir()
    (v1 / "memory.usage_in_bytes").write_text("500")
    (v1 / "memory.limit_in_bytes").write_text(str(2**63 - 4096))
    assert collectors.container_memory(tmp_path) == (500, None)
    assert collectors.container_memory(tmp_path / "absent") == (None, None)


GIB = 2 ** 30


def _cgroup_v2(root, current, limit, inactive_file):
    (root / "memory.current").write_text(f"{current}\n")
    (root / "memory.max").write_text(f"{limit}\n")
    (root / "memory.stat").write_text(f"anon {GIB}\nfile {2 * GIB}\nactive_file 4096\ninactive_file {inactive_file}\n")


def test_container_memory_leaves_out_the_reclaimable_file_cache(tmp_path):
    # memory.current also counts file cache the kernel reclaims before it would kill the container; docker stats
    # and Kubernetes report the working set (usage minus inactive_file), and so does this figure.
    _cgroup_v2(tmp_path, int(2.9 * GIB), 3 * GIB, int(1.5 * GIB))
    assert collectors.container_memory(tmp_path) == (int(2.9 * GIB) - int(1.5 * GIB), 3 * GIB)


def test_cgroup_v1_memory_leaves_out_the_reclaimable_file_cache(tmp_path):
    v1 = tmp_path / "memory"
    v1.mkdir()
    (v1 / "memory.usage_in_bytes").write_text(str(2 * GIB))
    (v1 / "memory.limit_in_bytes").write_text(str(3 * GIB))
    (v1 / "memory.stat").write_text(f"cache {GIB}\ninactive_file 4096\ntotal_inactive_file {GIB}\n")
    assert collectors.container_memory(tmp_path) == (GIB, 3 * GIB)


def test_the_file_cache_never_makes_memory_negative(tmp_path):
    _cgroup_v2(tmp_path, 1000, 4000, 5000)
    assert collectors.container_memory(tmp_path) == (0, 4000)


def test_a_large_file_cache_raises_no_memory_alert(tmp_path, monkeypatch):
    # 2.9 of 3 GiB charged to the container, 1.5 GiB of it reclaimable cache: 47 % in use, not 97 %.
    _cgroup_v2(tmp_path, int(2.9 * GIB), 3 * GIB, int(1.5 * GIB))
    original = collectors.container_memory
    monkeypatch.setattr(collectors, "container_memory", lambda: original(tmp_path))
    monkeypatch.setattr(collectors.INGESTION, "get", lambda: {
        "tasks": {}, "jobs": {}, "oldest_queued_seconds": None, "live_workers": 1, "chunks_indexed_last_hour": 0})
    monkeypatch.setattr(operations, "provider_states", lambda: {"groq": {"configured": True, "paused": False}})

    snapshot = collectors.resource_snapshot()

    assert snapshot["memory_used_bytes"] == int(2.9 * GIB) - int(1.5 * GIB)
    assert snapshot["memory_used_ratio"] == pytest.approx((2.9 - 1.5) / 3, abs=0.001)
    assert "RevClyraMemoryHigh" not in [alert["name"] for alert in operations.operations_snapshot()["alerts"]]


def test_the_resource_snapshot_reports_a_memory_ratio_between_zero_and_one():
    snapshot = collectors.resource_snapshot()
    assert 0.0 <= snapshot["memory_used_ratio"] <= 1.0
    assert snapshot["process_memory_bytes"] > 0 and snapshot["process_threads"] >= 1


# --- the ingestion snapshot ---------------------------------------------------------------------------------

def test_the_ingestion_snapshot_is_cached_for_fifteen_seconds():
    now, calls = [0.0], []
    cache = collectors.IngestionSnapshotCache(lambda: calls.append(1) or {"live_workers": 1}, clock=lambda: now[0])
    cache.get()
    now[0] = 14.0
    cache.get()
    assert len(calls) == 1
    now[0] = 15.1
    cache.get()
    assert len(calls) == 2


def test_a_failed_snapshot_is_retried_after_five_seconds():
    now, calls = [0.0], []

    def down():
        calls.append(1)
        raise OperationalError("select", {}, Exception("connection refused"))

    cache = collectors.IngestionSnapshotCache(down, clock=lambda: now[0])
    assert cache.get() is None
    now[0] = 4.9
    assert cache.get() is None and len(calls) == 1
    now[0] = 5.1
    assert cache.get() is None and len(calls) == 2


def test_a_database_error_does_not_fail_the_scrape(monkeypatch, caplog):
    def down():
        raise OperationalError("select", {}, Exception("connection refused to db-host"))
    monkeypatch.setattr(collectors, "INGESTION", collectors.IngestionSnapshotCache(down))
    monkeypatch.setattr(settings, "METRICS_TOKEN", TOKEN)
    before = _value("revclyra_ingestion_scrape_errors_total")
    with caplog.at_level(logging.WARNING):
        response = _scrape()
    assert response.status_code == 200 and "revclyra_ingestion_live_workers" not in response.text
    assert _value("revclyra_ingestion_scrape_errors_total") == before + 1
    assert "db-host" not in caplog.text  # the exception text never reaches the log


def test_fetch_ingestion_snapshot_reads_the_queue_tables():
    now = utcnow()
    tag = uuid.uuid4().hex[:12]
    worker_ids = [f"obs-live-{tag}", f"obs-dead-{tag}"]
    with SessionLocal() as db:
        before = collectors.fetch_ingestion_snapshot(db, now)
    with SessionLocal() as db:
        docs = [Document(filename=f"obs-{tag}-{i}.txt", title=f"obs-{tag}-{i}", file_hash=uuid.uuid4().hex * 2,
                         file_type="txt", status="pending") for i in range(4)]
        db.add_all(docs)
        db.flush()
        job = IngestionJob(status=JOB_RUNNING, created_by="obs-test")
        db.add(job)
        db.flush()
        db.add_all([
            IngestionTask(job_id=job.id, document_id=docs[0].id, status=TASK_QUEUED,
                          enqueued_at=now - timedelta(minutes=40)),
            IngestionTask(job_id=job.id, document_id=docs[1].id, status=TASK_RUNNING,
                          enqueued_at=now - timedelta(minutes=5)),
            IngestionTask(job_id=job.id, document_id=docs[2].id, status=TASK_COMPLETED, chunks_indexed=12,
                          enqueued_at=now - timedelta(minutes=30), finished_at=now - timedelta(minutes=10)),
            IngestionTask(job_id=job.id, document_id=docs[3].id, status=TASK_COMPLETED, chunks_indexed=100,
                          enqueued_at=now - timedelta(hours=3), finished_at=now - timedelta(hours=2)),
            IngestionWorkerHeartbeat(id=worker_ids[0], last_seen_at=now),
            IngestionWorkerHeartbeat(id=worker_ids[1], last_seen_at=now - timedelta(minutes=10)),
        ])
        db.commit()
        doc_ids, job_id = [d.id for d in docs], job.id
    try:
        with SessionLocal() as db:
            after = collectors.fetch_ingestion_snapshot(db, now)
        assert after["tasks"].get("queued", 0) == before["tasks"].get("queued", 0) + 1
        assert after["tasks"].get("running", 0) == before["tasks"].get("running", 0) + 1
        assert after["jobs"].get("running", 0) == before["jobs"].get("running", 0) + 1
        assert after["oldest_queued_seconds"] >= 40 * 60
        assert after["live_workers"] == before["live_workers"] + 1  # the 10-minute-old heartbeat is not live
        assert after["chunks_indexed_last_hour"] == before["chunks_indexed_last_hour"] + 12  # not the 2-hour-old 100
    finally:
        with SessionLocal() as db:
            db.query(IngestionWorkerHeartbeat).filter(IngestionWorkerHeartbeat.id.in_(worker_ids)).delete(
                synchronize_session=False)
            db.query(Document).filter(Document.id.in_(doc_ids)).delete(synchronize_session=False)
            db.query(IngestionJob).filter(IngestionJob.id == job_id).delete(synchronize_session=False)
            db.commit()


# --- configuration ------------------------------------------------------------------------------------------

def test_a_short_or_reused_metrics_token_is_refused(monkeypatch):
    monkeypatch.setattr(settings, "METRICS_TOKEN", "short")
    assert any("METRICS_TOKEN" in e for e in security_settings_errors(settings))
    monkeypatch.setattr(settings, "METRICS_TOKEN", settings.JWT_SECRET)
    assert "METRICS_TOKEN must not reuse another secret." in security_settings_errors(settings)
    monkeypatch.setattr(settings, "METRICS_TOKEN", "")
    assert not any("METRICS_TOKEN" in e for e in security_settings_errors(settings))


def test_validate_env_checks_the_metrics_token():
    assert validate_env.check(GOOD_ENV)[0] == []  # optional: a production .env without it is accepted
    assert validate_env.check({**GOOD_ENV, "METRICS_TOKEN": "t" * 40})[0] == []
    errors, _ = validate_env.check({**GOOD_ENV, "METRICS_TOKEN": "x" * 10})
    assert "METRICS_TOKEN must be empty or at least 32 characters" in errors
    errors, _ = validate_env.check({**GOOD_ENV, "METRICS_TOKEN": GOOD_ENV["JWT_SECRET"]})
    assert any("reused" in e for e in errors)
