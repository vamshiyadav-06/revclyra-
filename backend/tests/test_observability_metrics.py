"""Phase 3 observability: the metric registry, its label rules and the rolling window (observability/metrics.py,
observability/recent.py). Label values must never carry identifiers or text."""

import threading

import pytest
from prometheus_client import generate_latest

from backend.app.observability import metrics
from backend.app.observability.recent import RecentWindow, percentile


def _value(name, **labels):
    return metrics.REGISTRY.get_sample_value(name, labels) or 0.0


def test_window_totals_only_count_the_requested_minutes():
    now = [600.0]
    w = RecentWindow(clock=lambda: now[0])
    w.add("q")
    now[0] += 60 * 20
    w.add("q", 2)
    assert w.total("q", 15) == 2 and w.total("q", 60) == 3


def test_window_forgets_minutes_older_than_an_hour():
    now = [0.0]
    w = RecentWindow(clock=lambda: now[0])
    w.observe("s", 1.0)
    now[0] += 61 * 60
    assert w.samples("s", 60) == [] and w.total("s", 60) == 0


def test_window_caps_samples_per_minute():
    w = RecentWindow(clock=lambda: 0.0, max_samples_per_minute=3)
    for v in range(5):
        w.observe("s", v)
    assert len(w.samples("s", 1)) == 3


def test_window_is_safe_under_parallel_writers():
    w = RecentWindow()
    threads = [threading.Thread(target=lambda: [w.add("q") for _ in range(1000)]) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert w.total("q", 1) == 10_000


def test_window_lists_the_keys_seen_under_a_prefix():
    now = [0.0]
    w = RecentWindow(clock=lambda: now[0])
    w.add("llm_calls:groq")
    w.observe("llm_seconds:gemini", 1.0)
    now[0] += 30 * 60
    w.add("llm_calls:openrouter")
    assert w.keys("llm_calls:", 60) == {"llm_calls:groq", "llm_calls:openrouter"}
    assert w.keys("llm_calls:", 15) == {"llm_calls:openrouter"}


def test_percentile_of_no_samples_is_none():
    assert percentile([], 95) is None and percentile([1.0, 2.0, 3.0, 4.0], 50) == 2.5


@pytest.mark.parametrize("name, label", [("groq", "groq"), ("groq#2", "groq"), ("gemini", "gemini"),
                                         ("openrouter#1", "openrouter"), ("mistral", "other"), (None, "other")])
def test_provider_label_maps_fallback_keys_and_unknown_names(name, label):
    assert metrics.provider_label(name) == label


@pytest.mark.parametrize("model, label", [("openai/gpt-oss-120b", "openai/gpt-oss-120b"),
                                          ("liquid/lfm-2.5-2.6b:free", "liquid/lfm-2.5-2.6b:free"),
                                          ("x" * 81, "other"), ("bad model", "other"), ("", "other")])
def test_name_label_keeps_configured_names_and_drops_odd_ones(model, label):
    assert metrics.name_label(model) == label


@pytest.mark.parametrize("result, outcome", [
    ({"source_type": "knowledge_base", "verification_status": "verified"}, "verified"),
    ({"source_type": "knowledge_base", "verification_status": "partial"}, "partial"),
    ({"source_type": "insufficient_evidence", "verification_status": "insufficient"}, "insufficient"),
    ({"source_type": "refusal", "verification_status": "verified"}, "refused"),
    ({"source_type": "unavailable"}, "unavailable"),
    ({"source_type": "interrupted", "verification_status": "partial"}, "unavailable"),
    ({"source_type": "error"}, "error"),
    ({"source_type": "web", "verification_status": "abstention"}, "abstained"),
    ({"source_type": "web", "verification_status": "rejected"}, "refused"),
    ({"source_type": "conversational"}, "conversational"),
    ({"source_type": "direct_llm", "verification_status": "not_applicable"}, "other"),
    ({}, "other"),
])
def test_answer_outcome_table(result, outcome):
    assert metrics.answer_outcome(result) == outcome


def test_record_answer_counts_the_outcome_and_a_degraded_answer():
    before = _value("revclyra_questions_total", endpoint="chat", mode="scholar", outcome="partial")
    degraded = _value("revclyra_answers_degraded_total", endpoint="chat")
    metrics.record_answer("chat", "scholar", {"source_type": "knowledge_base", "verification_status": "partial",
                                              "retrieval_mode": {"mode": "lexical_only"}})
    assert _value("revclyra_questions_total", endpoint="chat", mode="scholar", outcome="partial") == before + 1
    assert _value("revclyra_answers_degraded_total", endpoint="chat") == degraded + 1


def test_an_ordinary_answer_is_not_counted_as_degraded():
    metrics.WINDOW.clear()
    degraded = _value("revclyra_answers_degraded_total", endpoint="rag")
    metrics.record_answer("rag", "scholar", {"source_type": "knowledge_base", "verification_status": "verified"})
    assert _value("revclyra_answers_degraded_total", endpoint="rag") == degraded
    assert metrics.WINDOW.total("questions", 1) == 1 and metrics.WINDOW.total("degraded", 1) == 0
    assert metrics.WINDOW.total("outcome:verified", 1) == 1


def test_labels_never_carry_identifiers_or_text():
    metrics.record_answer("chat", "Scholar mode for chat-123", {
        "answer": "the secret answer text", "chat_id": "chat-123", "user_id": "user-987",
        "source_type": "knowledge_base", "verification_status": "verified"})
    metrics.record_llm_failure("groq", "user-987 prompt text", "boom for alice@example.com")
    exposed = generate_latest(metrics.REGISTRY).decode()
    for secret in ("secret answer text", "chat-123", "user-987", "alice@example.com", "prompt text"):
        assert secret not in exposed


def test_record_llm_failure_keeps_only_known_categories():
    before = _value("revclyra_llm_failures_total", provider="gemini", model="gemini-2.5-flash", error="other")
    metrics.record_llm_failure("gemini", "gemini-2.5-flash", "weird")
    assert _value("revclyra_llm_failures_total", provider="gemini", model="gemini-2.5-flash", error="other") == before + 1


def test_provider_calls_feed_the_window_and_the_last_error():
    metrics.WINDOW.clear()
    metrics.record_llm_success("groq#2", "openai/gpt-oss-120b", 1.5)
    metrics.record_llm_failure("groq", "openai/gpt-oss-120b", "rate_limited")
    assert metrics.WINDOW.total("llm_calls:groq", 1) == 2 and metrics.WINDOW.total("llm_failures:groq", 1) == 1
    assert metrics.WINDOW.samples("llm_seconds:groq", 1) == [1.5]
    when, category = metrics.last_provider_error("groq")
    assert category == "rate_limited" and when > 0
    assert metrics.last_provider_error("mistral") is None


def test_unhandled_errors_keep_the_last_ten_with_their_request_ids():
    metrics.RECENT_ERRORS.clear()
    for i in range(12):
        metrics.record_unhandled_error("/api/chats", RuntimeError(f"boom {i}"), f"req-{i:08d}")
    recent = metrics.recent_errors()
    assert len(recent) == 10 and recent[0]["request_id"] == "req-00000011"
    assert set(recent[0]) == {"at", "route", "error", "request_id"} and recent[0]["error"] == "RuntimeError"


def test_http_requests_count_server_errors_separately():
    metrics.WINDOW.clear()
    metrics.record_http("GET", "/api/chats", 200, 0.01)
    metrics.record_http("BREW", "/api/chats", 503, 0.02)
    assert metrics.WINDOW.total("http_requests", 1) == 2 and metrics.WINDOW.total("http_5xx", 1) == 1
    assert _value("revclyra_http_requests_total", method="other", route="/api/chats", status="503") >= 1


def test_questions_since_start_sums_every_label_combination():
    before = metrics.questions_since_start()
    metrics.record_answer("chat_stream", "sprint", {"source_type": "conversational"})
    metrics.record_answer("rag_stream", "scholar", {"source_type": "unavailable"})
    assert metrics.questions_since_start() == before + 2


def test_a_broken_metric_never_breaks_the_caller(monkeypatch):
    monkeypatch.setattr(metrics, "QUESTIONS", None)  # any exception inside the helper
    metrics.record_answer("chat", "scholar", {"source_type": "knowledge_base"})  # must not raise
