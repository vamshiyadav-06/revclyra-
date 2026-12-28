"""Phase 3: the admin operations snapshot (GET /api/admin/operations) and its in-app alerts."""

import json
import logging
import time

import pytest
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.observability import collectors, metrics, operations
from backend.tests.eval_summaries import DAY, ResultsFolder, make_summary
from backend.tests.org_helpers import OrgFixtures, headers_for

client = TestClient(app)

HEALTHY_RESOURCES = {
    "process_cpu_percent": 12.5, "system_cpu_percent": 30.0, "process_memory_bytes": 512 * 2**20,
    "process_threads": 40, "process_cpu_seconds": 100.0, "memory_used_bytes": 2**30,
    "memory_limit_bytes": 3 * 2**30, "memory_used_ratio": 0.4,
}
HEALTHY_INGESTION = {
    "tasks": {"completed": 3}, "jobs": {}, "oldest_queued_seconds": None, "live_workers": 1,
    "chunks_indexed_last_hour": 120,
}


@pytest.fixture
def fx():
    fixtures = OrgFixtures()
    yield fixtures
    fixtures.cleanup()


@pytest.fixture
def stubs(monkeypatch):
    """An idle window, a healthy ingestion queue and host, Groq configured and not paused, and no evaluation run
    (whatever the local results folder holds)."""
    metrics.WINDOW.clear()
    metrics.RECENT_ERRORS.clear()
    monkeypatch.setattr(collectors.INGESTION, "get", lambda: dict(HEALTHY_INGESTION))
    monkeypatch.setattr(collectors, "EVALUATION",
                        collectors.IngestionSnapshotCache(lambda: {"summary": None, "error": False}))
    monkeypatch.setattr(collectors, "resource_snapshot", lambda: dict(HEALTHY_RESOURCES))
    monkeypatch.setattr(operations, "provider_states", lambda: {"groq": {"configured": True, "paused": False}})
    yield
    metrics.WINDOW.clear()
    metrics.RECENT_ERRORS.clear()


def _names(snapshot):
    return [alert["name"] for alert in snapshot["alerts"]]


@pytest.fixture
def evaluation(stubs, tmp_path, monkeypatch):
    """An empty evaluation results folder (read through a 60-second cache on a test clock)."""
    return ResultsFolder(tmp_path, monkeypatch)


# --- the route ----------------------------------------------------------------------------------------------

def test_regular_users_cannot_read_operations(fx):
    user = fx.user()
    assert client.get("/api/admin/operations", headers=headers_for(user.id)).status_code == 403


def test_admins_get_every_section(fx):
    admin = fx.user(is_admin=True)
    response = client.get("/api/admin/operations", headers=headers_for(admin.id))
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"generated_at", "window_minutes", "questions", "degraded", "unavailable", "failed",
                         "retrieval", "providers", "ingestion", "embedding", "errors", "resources", "evaluation",
                         "alerts"}
    assert body["window_minutes"] == 15


# --- the snapshot -------------------------------------------------------------------------------------------

def test_an_idle_process_reports_no_data_and_no_alerts(stubs):
    snap = operations.operations_snapshot()
    assert snap["questions"]["last_15m"] == 0 and snap["degraded"]["share_15m"] is None
    assert snap["unavailable"]["share_15m"] is None and snap["failed"]["share_15m"] is None
    assert snap["retrieval"]["p95_ms"] is None and snap["errors"]["http_5xx_share_15m"] is None
    assert snap["providers"][0]["provider"] == "groq" and snap["providers"][0]["failure_share_15m"] is None
    assert snap["providers"][0]["last_error"] is None and snap["alerts"] == []
    assert snap["ingestion"] == {"available": True, "tasks": {"completed": 3}, "jobs": {},
                                 "oldest_queued_seconds": None, "live_workers": 1, "chunks_per_minute_60m": 2.0}


def test_outcomes_are_listed_only_when_they_happened(stubs):
    metrics.record_answer("chat", "scholar", {"source_type": "knowledge_base", "verification_status": "verified"})
    metrics.record_answer("rag", "scholar", {"source_type": "refusal"})
    questions = operations.operations_snapshot()["questions"]
    assert questions["last_15m"] == 2 and questions["by_outcome_15m"] == {"verified": 1, "refused": 1}


def test_the_degraded_alert_fires_above_ten_percent_with_enough_answers(stubs):
    for _ in range(8):
        metrics.record_answer("chat", "scholar", {"source_type": "knowledge_base", "verification_status": "verified"})
    for _ in range(2):
        metrics.record_answer("chat", "scholar", {"source_type": "knowledge_base", "verification_status": "partial",
                                                  "retrieval_mode": {"mode": "lexical_only"}})
    snap = operations.operations_snapshot()
    assert snap["degraded"]["share_15m"] == 0.2
    assert _names(snap) == ["RevClyraDegradedAnswersHigh"]


def test_no_alert_below_the_minimum_volume(stubs):
    metrics.record_answer("chat", "scholar", {"source_type": "unavailable"})
    snap = operations.operations_snapshot()
    assert snap["unavailable"] == {"last_15m": 1, "share_15m": 1.0}
    assert snap["alerts"] == []  # 1 of 1 unavailable, but fewer than 5 questions


def test_unavailable_answers_above_ten_percent_are_critical(stubs):
    for _ in range(4):
        metrics.record_answer("chat", "scholar", {"source_type": "knowledge_base", "verification_status": "verified"})
    metrics.record_answer("chat", "scholar", {"source_type": "unavailable"})
    alerts = {a["name"]: a["severity"] for a in operations.operations_snapshot()["alerts"]}
    assert alerts == {"RevClyraUnavailableAnswersHigh": "critical"}


def test_failed_answers_above_ten_percent_are_critical(stubs):
    for _ in range(4):
        metrics.record_answer("chat_stream", "scholar", {"source_type": "knowledge_base", "verification_status": "verified"})
    metrics.record_answer("chat_stream", "scholar", {"source_type": "error"})
    snapshot = operations.operations_snapshot()
    assert snapshot["failed"] == {"last_15m": 1, "share_15m": 0.2}
    assert {a["name"]: a["severity"] for a in snapshot["alerts"]} == {"RevClyraFailedAnswersHigh": "critical"}


def test_all_providers_failing_is_critical(stubs):
    metrics.record_llm_failure("groq", "openai/gpt-oss-120b", "rate_limited")
    alerts = {a["name"]: a["severity"] for a in operations.operations_snapshot()["alerts"]}
    assert alerts["RevClyraAllLLMProvidersFailing"] == "critical"


def test_one_failing_provider_is_named(stubs):
    for _ in range(3):
        metrics.record_llm_success("groq", "openai/gpt-oss-120b", 1.0)
    for _ in range(4):
        metrics.record_llm_failure("groq", "openai/gpt-oss-120b", "timeout")
    snap = operations.operations_snapshot()
    groq = snap["providers"][0]
    assert groq["calls_15m"] == 7 and groq["failures_15m"] == 4 and groq["last_error"] == "timeout"
    assert groq["p95_ms"] == 1000.0
    assert any(a["name"] == "RevClyraLLMProviderFailing" and "groq" in a["message"] for a in snap["alerts"])
    assert "RevClyraAllLLMProvidersFailing" not in _names(snap)  # Groq still answers some calls


def test_a_provider_with_activity_is_listed_even_when_not_configured(stubs):
    metrics.record_llm_success("openrouter", "some/model", 0.5)
    assert [p["provider"] for p in operations.operations_snapshot()["providers"]] == ["groq", "openrouter"]


def test_slow_retrieval_alerts_on_the_p95(stubs):
    for ms in (500, 600, 700, 800, 2600):
        metrics.observe_answer_stages({"retrieval": ms})
    snap = operations.operations_snapshot()
    assert snap["retrieval"]["samples_15m"] == 5 and snap["retrieval"]["p95_ms"] > 2000
    assert "RevClyraRetrievalSlow" in _names(snap)


def test_server_errors_above_five_percent_of_enough_requests_alert(stubs):
    for _ in range(19):
        metrics.record_http("GET", "/api/chats", 200, 0.01)
    metrics.record_http("GET", "/api/chats", 500, 0.01)
    assert "RevClyraHttp5xxHigh" not in _names(operations.operations_snapshot())  # exactly 5 %: not above
    metrics.record_http("GET", "/api/chats", 503, 0.01)
    snap = operations.operations_snapshot()
    assert snap["errors"]["http_5xx_15m"] == 2 and "RevClyraHttp5xxHigh" in _names(snap)


def test_ingestion_unavailable_is_reported_not_zero(stubs, monkeypatch):
    monkeypatch.setattr(collectors.INGESTION, "get", lambda: None)
    ing = operations.operations_snapshot()["ingestion"]
    assert ing["available"] is False and ing["live_workers"] is None and ing["tasks"] is None


def test_a_stuck_queue_alerts(stubs, monkeypatch):
    monkeypatch.setattr(collectors.INGESTION, "get", lambda: {
        "tasks": {"queued": 14}, "jobs": {"running": 1}, "oldest_queued_seconds": 2400.0, "live_workers": 0,
        "chunks_indexed_last_hour": 0})
    names = _names(operations.operations_snapshot())
    assert "RevClyraIngestionStuck" in names and "RevClyraIngestionBacklogOld" in names


def test_a_paused_job_waiting_for_a_worker_is_not_stuck(stubs, monkeypatch):
    monkeypatch.setattr(collectors.INGESTION, "get", lambda: {
        "tasks": {"queued": 14, "completed": 2}, "jobs": {"paused": 1}, "oldest_queued_seconds": None,
        "live_workers": 0, "chunks_indexed_last_hour": 0})
    assert operations.operations_snapshot()["alerts"] == []


def test_memory_above_85_percent_alerts(stubs, monkeypatch):
    monkeypatch.setattr(collectors, "resource_snapshot", lambda: {**HEALTHY_RESOURCES, "memory_used_ratio": 0.9})
    assert "RevClyraMemoryHigh" in _names(operations.operations_snapshot())


def test_three_query_embedding_timeouts_alert(stubs):
    for _ in range(2):
        metrics.record_embedding_timeout("bge_m3", "interactive")
    assert "RevClyraQueryEmbeddingTimeouts" not in _names(operations.operations_snapshot())
    metrics.record_embedding_timeout("bge_m3", "interactive")
    assert "RevClyraQueryEmbeddingTimeouts" in _names(operations.operations_snapshot())


def test_recent_errors_show_route_type_and_request_id_only(stubs):
    metrics.record_unhandled_error("/api/chats", RuntimeError("failed for alice@example.com"), "req-12345678")
    recent = operations.operations_snapshot()["errors"]["recent"]
    assert recent[0]["request_id"] == "req-12345678" and recent[0]["route"] == "/api/chats"
    assert "alice@example.com" not in json.dumps(recent)


def test_alert_names_match_the_documented_table():
    assert [check.name for check in operations.ALERT_CHECKS] == [
        "RevClyraAllLLMProvidersFailing", "RevClyraLLMProviderFailing", "RevClyraDegradedAnswersHigh",
        "RevClyraUnavailableAnswersHigh", "RevClyraFailedAnswersHigh", "RevClyraHttp5xxHigh", "RevClyraRetrievalSlow",
        "RevClyraIngestionStuck", "RevClyraIngestionBacklogOld", "RevClyraMemoryHigh", "RevClyraQueryEmbeddingTimeouts",
        "RevClyraEvalRegression", "RevClyraEvalStale",
    ]


# --- the answer-quality evaluation (Phase 4) ------------------------------------------------------------------

def test_the_evaluation_section_reads_the_latest_summary(evaluation):
    evaluation.write(make_summary(label="weekly-2026-12-14", seconds_ago=8 * DAY,
                                  claims={"unsupported_claim_rate": 0.3, "citation_correctness": 0.5}))
    latest = make_summary()
    evaluation.write(latest)
    section = operations.operations_snapshot()["evaluation"]
    assert abs(section.pop("age_seconds") - DAY) <= 5
    assert section == {
        "available": True, "generated_at": latest["generated_at"], "label": "weekly-2026-12-21",
        "dataset_rows": 120, "reviewed_rows": 18, "draft_rows": 100, "provisional": True,
        "unsupported_claim_rate": 0.12, "citation_correctness": 0.85, "recall_at_10": 0.7, "recall_basis": "official",
        "tcode_false_acceptances": 0, "tcode_false_rejections": 1, "unsupported_question_pass_rate": 0.88,
        "questions_evaluated": 120, "questions_judged": 117, "lexical_only_questions": None,
        "regressions": [], "comparison_skipped": "no accepted run",
    }


def test_only_the_runners_comparison_skip_reasons_are_shown():
    from backend.app.observability import evaluation_results
    from backend.evaluation import brim_eval

    base = make_summary(comparison_skipped=None)
    reasons = {brim_eval.compare(base, None)[1],
               brim_eval.compare(base, {**base, "dataset": {**base["dataset"], "sha256": "cd" * 32}})[1],
               brim_eval.compare(base, {**base, "counts": {**base["counts"], "rows": 3}})[1],
               brim_eval.compare(base, {**base, "counts": {**base["counts"], "unscored": 60}})[1],
               brim_eval.compare(base, {**base, "counts": {**base["counts"], "lexical_only_questions": 2}})[1]}
    assert reasons == set(evaluation_results.SKIP_REASONS)

    def shown(reason):
        return evaluation_results.summary_figures(make_summary(comparison_skipped=reason), time.time())["comparison_skipped"]
    assert shown(None) is None and shown("dataset version differs") == "dataset version differs"
    assert shown("ZQX free text from an edited file") == "not compared"


def test_recall_falls_back_to_the_provisional_labels():
    from backend.app.observability import evaluation_results

    provisional = make_summary(retrieval={"official": {"recall_at_10": None, "rows": 0},
                                          "provisional": {"recall_at_10": 0.62, "rows": 80}})
    figures = evaluation_results.summary_figures(provisional, time.time())
    assert (figures["recall_at_10"], figures["recall_basis"]) == (0.62, "provisional")
    figures = evaluation_results.summary_figures(make_summary(retrieval={}), time.time())
    assert (figures["recall_at_10"], figures["recall_basis"]) == (None, None)


def test_the_evaluation_is_read_at_most_once_a_minute(evaluation):
    evaluation.write(make_summary(label="first", seconds_ago=2 * DAY))
    assert operations.operations_snapshot()["evaluation"]["label"] == "first"
    evaluation.write(make_summary(label="second"))
    evaluation.later(59)
    assert operations.operations_snapshot()["evaluation"]["label"] == "first"
    evaluation.later(2)
    assert operations.operations_snapshot()["evaluation"]["label"] == "second"


def test_no_evaluation_yet(evaluation):
    snapshot = operations.operations_snapshot()
    assert snapshot["evaluation"] == {"available": False}
    assert not [name for name in _names(snapshot) if name.startswith("RevClyraEval")]


def test_a_corrupt_summary_is_unavailable_not_an_error(evaluation):
    folder = evaluation.root / "brim_eval" / "weekly-2026-12-21"
    folder.mkdir(parents=True)
    (folder / "summary.json").write_text('{"label": "weekly-2026-12-21", "generated_at": "2026-12', encoding="utf-8")
    snapshot = operations.operations_snapshot()
    assert snapshot["evaluation"] == {"available": False} and snapshot["alerts"] == []


def test_an_unreadable_summary_or_results_folder_is_reported(evaluation, monkeypatch, caplog):
    from backend.app.observability import evaluation_results

    evaluation.write(make_summary(generated_at="last Monday"))  # valid JSON, but its run time cannot be read
    caplog.set_level(logging.WARNING)
    assert operations.operations_snapshot()["evaluation"] == {"available": False, "error": "unreadable"}

    def denied(root=None):
        raise PermissionError("/app/evaluation_results/brim_eval/secret-label")
    monkeypatch.setattr(evaluation_results, "latest_summary", denied)
    evaluation.later()
    snapshot = operations.operations_snapshot()
    assert snapshot["evaluation"] == {"available": False, "error": "unreadable"} and snapshot["alerts"] == []
    assert "secret-label" not in caplog.text and "last Monday" not in caplog.text  # the type only


def test_eval_regression_alert(evaluation):
    evaluation.write(make_summary(comparison_skipped=None, regressions=[
        {"metric": "unsupported_claim_rate", "accepted": 0.1, "latest": 0.17, "change": 0.07,
         "rule": "rise of 0.05 or more"},
        {"metric": "citation_correctness", "accepted": 0.9, "latest": 0.8, "change": -0.1,
         "rule": "drop of 0.05 or more"},
    ]))
    snapshot = operations.operations_snapshot()
    assert snapshot["evaluation"]["regressions"] == [
        {"metric": "unsupported_claim_rate", "accepted": 0.1, "latest": 0.17},
        {"metric": "citation_correctness", "accepted": 0.9, "latest": 0.8},
    ]
    assert [alert for alert in snapshot["alerts"] if alert["name"] == "RevClyraEvalRegression"] == [{
        "name": "RevClyraEvalRegression", "severity": "warning",
        "message": "The latest answer-quality evaluation got worse than the accepted run: "
                   "unsupported_claim_rate, citation_correctness.",
    }]


def test_eval_stale_alert_only_after_a_first_run(evaluation):
    assert "RevClyraEvalStale" not in _names(operations.operations_snapshot())  # never run: nothing is stale
    evaluation.write(make_summary(label="old", seconds_ago=9 * DAY))
    evaluation.later()
    stale = [alert for alert in operations.operations_snapshot()["alerts"] if alert["name"] == "RevClyraEvalStale"]
    assert stale == [{"name": "RevClyraEvalStale", "severity": "warning",
                      "message": "The latest answer-quality evaluation is 9 days old."}]
    evaluation.write(make_summary(label="recent", seconds_ago=7 * DAY))
    evaluation.later()
    assert "RevClyraEvalStale" not in _names(operations.operations_snapshot())


def test_the_snapshot_never_contains_question_or_answer_text(evaluation):
    folder = evaluation.write(make_summary(
        notes="ZQXANSWER the payment lot is posted with FP05",
        claims={**make_summary()["claims"], "example": "ZQXANSWER"},
        regressions=[{"metric": "ZQXQUESTION which transaction posts a payment lot?", "accepted": 1, "latest": 2}],
    ))
    (folder / "records.jsonl").write_text(
        json.dumps({"id": "v3-001", "query": "ZQXQUESTION", "answer": "ZQXANSWER"}) + "\n", encoding="utf-8")
    snapshot = operations.operations_snapshot()
    assert snapshot["evaluation"]["available"] is True
    assert "ZQX" not in json.dumps(snapshot)
