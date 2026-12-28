"""Phase 3: the Prometheus alert rules and scrape example (docker/monitoring) match what the backend exports and
the in-app checks of the operations page, and production logs are JSON."""

import re
from pathlib import Path

import yaml

from backend.app.observability import collectors, metrics, operations
from backend.tests.eval_summaries import make_summary

ROOT = Path(__file__).resolve().parents[2]
RULES = yaml.safe_load((ROOT / "docker" / "monitoring" / "alerts.yml").read_text(encoding="utf-8"))["groups"][0]["rules"]
METRIC = re.compile(r"\brevclyra_[a-z0-9_]+")


def _exported_families(monkeypatch):
    """Every sample name the registry exports once each kind of event has happened, with the ingestion queue, one
    inference queue and an evaluation run with a regression stubbed (tests load no embedding model)."""
    regressed = make_summary(regressions=[{"metric": "recall_at_10", "accepted": 0.7, "latest": 0.6}])
    monkeypatch.setattr(collectors, "EVALUATION",
                        collectors.IngestionSnapshotCache(lambda: {"summary": regressed, "error": False}))
    monkeypatch.setattr(collectors.INGESTION, "get", lambda: {
        "tasks": {"queued": 1, "running": 1}, "jobs": {"running": 1}, "oldest_queued_seconds": 60.0,
        "live_workers": 1, "chunks_indexed_last_hour": 10})
    monkeypatch.setattr(collectors.embedding_service, "runtime_status", lambda: {
        "schedulers": {"bge_m3": {"counters": {"submitted_interactive": 1, "timeouts_interactive": 0}}}})
    metrics.record_answer("chat", "scholar", {"source_type": "knowledge_base", "verification_status": "verified"})
    metrics.record_answer("chat", "scholar", {"source_type": "unavailable", "retrieval_mode": {"mode": "lexical_only"}})
    metrics.record_llm_success("groq", "openai/gpt-oss-120b", 1.0)
    metrics.record_llm_failure("groq", "openai/gpt-oss-120b", "timeout")
    metrics.observe_search("single", False, 0.2)
    metrics.observe_answer_stages({"retrieval": 300.0, "generation": 900.0}, 1200.0)
    metrics.record_embedding_encode("bge_m3", 0.05)
    metrics.record_http("GET", "/api/chats", 200, 0.01)
    names = set()
    for family in metrics.REGISTRY.collect():
        names.update(sample.name for sample in family.samples)
    return names


def test_every_metric_an_alert_uses_is_exported(monkeypatch):
    exported = _exported_families(monkeypatch)
    used = {name for rule in RULES for name in METRIC.findall(rule["expr"])}
    assert used and used <= exported, used - exported


def test_every_in_app_check_has_the_same_prometheus_rule():
    by_name = {rule["alert"]: rule for rule in RULES}
    for check in operations.ALERT_CHECKS:
        rule = by_name[check.name]
        assert rule["labels"]["severity"] == check.severity, check.name
        assert format(check.threshold, "g") in rule["expr"], check.name
        # The evaluation checks read the latest weekly run, not a 15-minute window.
        assert ("[15m]" in rule["expr"] or "revclyra_ingestion_" in rule["expr"] or "memory" in rule["expr"]
                or "revclyra_eval_" in rule["expr"]), check.name


def test_rules_wait_before_firing():
    waits = {rule["alert"]: rule["for"] for rule in RULES}
    assert waits["RevClyraBackendDown"] == "2m"
    assert waits["RevClyraIngestionStuck"] == "10m" and waits["RevClyraLLMProviderFailing"] == "10m"
    assert waits["RevClyraEvalRegression"] == "1h" and waits["RevClyraEvalStale"] == "1h"
    longer = ("RevClyraIngestionStuck", "RevClyraLLMProviderFailing", "RevClyraEvalRegression", "RevClyraEvalStale")
    assert all(waits[c.name] == "5m" for c in operations.ALERT_CHECKS if c.name not in longer)


def test_summaries_name_no_label_but_the_provider():
    for rule in RULES:
        labels_used = set(re.findall(r"\$labels\.([a-z_]+)", rule["annotations"]["summary"]))
        assert labels_used <= {"provider"}, rule["alert"]


def test_the_backend_down_rule_exists():
    assert any(rule["alert"] == "RevClyraBackendDown" and 'job="revclyra-backend"' in rule["expr"] for rule in RULES)


def test_the_scrape_config_uses_a_token_file_not_a_literal():
    config = yaml.safe_load((ROOT / "docker" / "monitoring" / "prometheus.yml").read_text(encoding="utf-8"))
    job = config["scrape_configs"][0]
    assert job["job_name"] == "revclyra-backend" and job["metrics_path"] == "/metrics"
    assert job["authorization"]["credentials_file"] and "credentials" not in job["authorization"]
    assert job["static_configs"][0]["targets"] == ["backend:8000"]
    assert config["rule_files"] == ["alerts.yml"]


def test_production_logs_are_json():
    services = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))["services"]
    assert services["backend"]["environment"]["LOG_FORMAT"] == "json"
    assert services["ingest-worker"]["environment"]["LOG_FORMAT"] == "json"
