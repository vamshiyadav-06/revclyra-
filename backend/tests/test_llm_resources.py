"""Multi-user LLM resource management (services/llm_resources) through the real LLMService provider walk.

Providers are the fake SDKs of test_llm_routing (no network, no real key). Scenarios follow the acceptance list:
concurrent users, one heavy user, Groq -> Gemini -> OpenRouter failover under rate limits, all providers only
temporarily unavailable (queue, no fabricated answer), recovery, two backend instances on one Redis (atomic
reservations), restart (history in PostgreSQL), one failing key, a user at their daily limit, an ambiguous timeout
and 100 concurrent users. The two-instance test needs a Redis: LLM_TEST_REDIS_URL (default
redis://127.0.0.1:6391/15, a throwaway instance); it is skipped when none answers.
"""

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.models.llm_resources import LlmResourceEvent, LlmResourceSettings, LlmUsageEvent, LlmUserLimit
from backend.app.services import llm_state
from backend.app.services.llm_resources import atomic
from backend.app.services.llm_resources.accounting import accounting
from backend.app.services.llm_resources.manager import (LLMResourceManager, ResourceLimitExceeded, key_label,
                                                        resource_manager)
from backend.app.services.llm_resources.policy import registry, validate_overrides
from backend.app.services.llm_resources.queue import request_queue
from backend.tests.test_llm_routing import (GEMINI_KEY, GROQ_KEY, OR_KEY, Fakes, StatusError, llm_module, service,
                                            tiers as _tiers)

tiers = _tiers

UNAVAILABLE = llm_module.UNAVAILABLE_RESPONSE


class RateLimited(Exception):
    def __init__(self, retry_after=None):
        super().__init__("Error code: 429 - Rate limit reached")
        self.status_code = 429
        self.response = SimpleNamespace(status_code=429, headers={"retry-after": str(retry_after)} if retry_after else {})


class Gauge:
    """Counts calls running at the same time (peak = the most at once)."""

    def __init__(self):
        self.lock, self.now, self.peak, self.total = threading.Lock(), 0, 0, 0

    def run(self, reply, seconds=0.02):
        with self.lock:
            self.now += 1
            self.total += 1
            self.peak = max(self.peak, self.now)
        try:
            time.sleep(seconds)
            return reply
        finally:
            with self.lock:
                self.now -= 1


def user(n, admin=False):
    return SimpleNamespace(id=f"res-test-user-{n}", is_admin=admin)


def configure(monkeypatch, **values):
    defaults = {"LLM_RESOURCE_MANAGER_ENABLED": True, "LLM_USER_DAILY_TOKEN_LIMIT": 0, "LLM_USER_MONTHLY_TOKEN_LIMIT": 0,
                "LLM_USER_MAX_CONCURRENT": 0, "LLM_GLOBAL_MAX_CONCURRENT": 0, "LLM_REQUEST_TOKEN_ESTIMATE": 4000,
                "LLM_PROVIDER_LIMITS": "", "LLM_KEY_LIMITS": "", "LLM_KEY_QUOTA_GROUPS": "", "LLM_FAIR_SHARE": 0.5, "LLM_QUEUE_ENABLED": True,
                "LLM_QUEUE_MAX_WAIT_SECONDS": 5.0, "LLM_QUEUE_MAX_PER_USER": 2, "LLM_QUEUE_MAX_SIZE": 200,
                "LLM_QUEUE_MAX_RETRIES": 2, "LLM_QUEUE_FAIRNESS_SECONDS": 5.0, "LLM_ROUTING_WEIGHTS": "",
                "LLM_USAGE_ACCOUNTING_ENABLED": True}
    defaults.update(values)
    for name, value in defaults.items():
        monkeypatch.setattr(settings, name, value)
    registry.invalidate()


def ask(person=None, question="What is SAP CI?"):
    meta = llm_module.GenerationResult()
    if person is None:
        return service.generate_answer(question, [], result=meta), meta
    with resource_manager.scoped(person):
        return service.generate_answer(question, [], result=meta), meta


def calls(key):
    return [model for k, model, _ in Fakes.calls if k == key]


@pytest.fixture(autouse=True)
def clean_tables():
    yield
    accounting.clear()
    db = SessionLocal()
    try:
        db.query(LlmUsageEvent).filter(LlmUsageEvent.user_id.like("res-test-%") | LlmUsageEvent.user_id.is_(None)).delete(synchronize_session=False)
        db.query(LlmResourceEvent).delete(synchronize_session=False)
        db.query(LlmUserLimit).filter(LlmUserLimit.user_id.like("res-test-%")).delete(synchronize_session=False)
        db.query(LlmResourceSettings).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()
    registry.invalidate()


def live(key):
    return resource_manager.live_members(key)


# ------------------------------------------------------------------------------------------------ TEST 1
def test_ten_users_at_once_share_the_provider_pools_within_their_limits(tiers, monkeypatch):
    configure(monkeypatch, LLM_PROVIDER_LIMITS='{"groq": {"max_concurrent": 4}, "gemini": {"max_concurrent": 4}}')
    groq, gemini, other = Gauge(), Gauge(), Gauge()
    Fakes.behaviour = {GROQ_KEY: lambda m: groq.run("groq answer", 0.15),
                       GEMINI_KEY: lambda m: gemini.run("gemini answer", 0.15),
                       OR_KEY: lambda m: other.run("openrouter answer", 0.15)}
    with ThreadPoolExecutor(10) as pool:
        results = list(pool.map(lambda n: ask(user(n)), range(10)))
    assert all(meta.available for _, meta in results)
    assert groq.peak <= 4 and gemini.peak <= 4  # the configured concurrency of each pool was never exceeded
    assert groq.total + gemini.total + other.total == 10  # every answer used one call: no capacity was double-booked
    assert {meta.provider for _, meta in results} >= {"groq"}
    for provider in ("groq", "gemini", "openrouter"):
        assert live(resource_manager.provider_live_key(provider)) == []  # every lease released
    assert live(resource_manager.GLOBAL_LIVE) == []


# ------------------------------------------------------------------------------------------------ TEST 2
def test_one_user_cannot_take_every_answer_slot_or_every_provider_slot(tiers, monkeypatch):
    configure(monkeypatch, LLM_USER_MAX_CONCURRENT=3, LLM_PROVIDER_LIMITS='{"groq": {"max_concurrent": 4}}',
              LLM_FAIR_SHARE=0.5)
    heavy, light = user(1), user(2)
    scopes, refused = [], 0
    for _ in range(100):  # user 1 submits 100 questions at once
        try:
            scopes.append(resource_manager.begin_request(heavy))
        except ResourceLimitExceeded as exc:
            assert exc.status == 429 and exc.reason == "user_concurrency"
            refused += 1
    assert len(scopes) == 3 and refused == 97
    other = resource_manager.begin_request(light)  # another user still gets in
    assert other.member

    # Fair share of a provider: with 4 Groq slots and a 0.5 share, user 1's three running answers (three
    # threads, as in production) hold at most 2 Groq slots at once ...
    hold, results = threading.Event(), []

    def call_while_holding(scope):
        token = resource_manager.activate(scope)
        results.append(resource_manager.acquire_call("groq", "gq-a", 100))
        hold.wait(5)
        resource_manager.deactivate(token)

    workers = [threading.Thread(target=call_while_holding, args=(scope,)) for scope in scopes]
    for worker in workers:
        worker.start()
        time.sleep(0.05)
    assert sorted(results) == [False, True, True]
    assert any(scope.refusals.get("groq") == "fair_share" for scope in scopes)
    # ... and user 2 can still use the free capacity.
    token = resource_manager.activate(other)
    assert resource_manager.acquire_call("groq", "gq-a", 100)
    resource_manager.deactivate(token)
    hold.set()
    for worker in workers:
        worker.join()
    for scope in scopes + [other]:
        resource_manager.end_request(scope)
    assert live(resource_manager.provider_live_key("groq")) == []
    assert live(resource_manager.user_live_key(heavy.id)) == []


# ------------------------------------------------------------------------------------------------ TEST 3 / 4
def test_groq_rate_limited_gemini_answers_and_the_calls_are_recorded(tiers, monkeypatch):
    configure(monkeypatch)
    Fakes.behaviour = {GROQ_KEY: lambda m: RateLimited(30), GEMINI_KEY: lambda m: "gemini answer",
                       OR_KEY: lambda m: "openrouter answer"}
    text, meta = ask(user(3))
    assert meta.provider == "gemini" and "gemini answer" in text
    rows = list(accounting._usage)
    assert [(r["provider"], r["status"]) for r in rows] == [("groq", "failure"), ("groq", "failure"), ("gemini", "success")]
    assert all(r["user_id"] == user(3).id for r in rows)
    assert rows[0]["failure_category"] == "rate_limited"
    assert [e["reason"] for e in accounting._events if e["kind"] == "fallback_answer"] == ["gemini"]


def test_groq_and_gemini_rate_limited_openrouter_answers(tiers, monkeypatch):
    configure(monkeypatch)
    Fakes.behaviour = {GROQ_KEY: lambda m: RateLimited(30), GEMINI_KEY: lambda m: RateLimited(30),
                       OR_KEY: lambda m: "openrouter answer"}
    text, meta = ask(user(4))
    assert meta.provider == "openrouter" and "openrouter answer" in text
    success = [r for r in accounting._usage if r["status"] == "success"]
    assert [(r["provider"], r["model"], r["input_tokens"], r["output_tokens"], r["tokens_estimated"]) for r in success] == [
        ("openrouter", "or-paid", 100, 20, False)]  # provider-reported usage, not an estimate


# ------------------------------------------------------------------------------------------------ TEST 5 / 6
def test_all_providers_temporarily_rate_limited_queue_then_no_fabricated_answer(tiers, monkeypatch):
    configure(monkeypatch, LLM_QUEUE_MAX_WAIT_SECONDS=4.0, LLM_QUEUE_MAX_RETRIES=1)
    Fakes.behaviour = {key: (lambda m: RateLimited(1)) for key in (GROQ_KEY, GEMINI_KEY, OR_KEY)}
    seen_in_queue = []

    def watch():
        deadline = time.time() + 4
        while time.time() < deadline and not seen_in_queue:
            if request_queue.size():
                seen_in_queue.append(request_queue.tickets_of(user(11).id))
            time.sleep(0.05)

    watcher = threading.Thread(target=watch)
    watcher.start()
    text, meta = ask(user(11))  # user 11 arrives while every provider is rate limited
    watcher.join()
    assert seen_in_queue and seen_in_queue[0][0]["status"] in ("queued", "processing")  # it waited in the queue
    assert text == UNAVAILABLE and meta.available is False  # and no answer was invented
    assert request_queue.size() == 0
    exhausted = [e for e in accounting._events if e["kind"] == "exhausted"]
    assert exhausted and exhausted[-1]["reason"] == "retries_exhausted"
    stats = resource_manager.stats()
    assert stats["queue"].get("joined", 0) >= 1 and stats["exhaustion"].get("retries_exhausted") == 1


def test_permanently_unavailable_providers_are_not_queued(tiers, monkeypatch):
    configure(monkeypatch)
    Fakes.behaviour = {key: (lambda m: StatusError(401, "invalid api key")) for key in (GROQ_KEY, GEMINI_KEY, OR_KEY)}
    started = time.time()
    text, meta = ask(user(12))
    assert text == UNAVAILABLE and time.time() - started < 2  # rejected keys: no point waiting
    assert request_queue.size() == 0 and resource_manager.stats()["queue"] == {}
    exhausted = [e for e in accounting._events if e["kind"] == "exhausted"]
    assert [e["reason"] for e in exhausted] == ["not_temporary"]  # recorded for the administrators


# ------------------------------------------------------------------------------------------------ TEST 7
def test_queued_answer_resumes_when_capacity_returns(tiers, monkeypatch):
    configure(monkeypatch, LLM_QUEUE_MAX_WAIT_SECONDS=5.0)
    attempts = {"n": 0}

    def groq_reply(model):
        attempts["n"] += 1
        return RateLimited(1) if attempts["n"] <= 2 else "groq answer after the wait"

    Fakes.behaviour = {GROQ_KEY: groq_reply, GEMINI_KEY: lambda m: RateLimited(1), OR_KEY: lambda m: RateLimited(1)}
    started = time.time()
    text, meta = ask(user(13))
    assert "groq answer after the wait" in text and meta.available
    assert time.time() - started >= 0.9  # it waited for the retry-after before calling again
    assert resource_manager.stats()["queue"].get("released") == 1


def test_streamed_answer_waits_for_capacity_without_sending_text_first(tiers, monkeypatch):
    configure(monkeypatch, LLM_QUEUE_MAX_WAIT_SECONDS=5.0)
    state = {"n": 0}

    def groq_reply(model):
        state["n"] += 1
        return RateLimited(1) if state["n"] <= 2 else "streamed after wait"

    Fakes.behaviour = {GROQ_KEY: groq_reply, GEMINI_KEY: lambda m: RateLimited(1), OR_KEY: lambda m: RateLimited(1)}
    meta = llm_module.GenerationResult()
    with resource_manager.scoped(user(14)):
        text = "".join(service.stream_answer("What is SAP CI?", [], result=meta))
    assert text == "streamed after wait" and meta.available


# ------------------------------------------------------------------------------------------------ TEST 8
def _test_redis():
    url = os.getenv("LLM_TEST_REDIS_URL", "redis://127.0.0.1:6391/15")
    try:
        import redis
        client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=1, socket_connect_timeout=1)
        client.ping()
    except Exception:
        pytest.skip("no test Redis (set LLM_TEST_REDIS_URL)")
    return url, client


def _instance(url):
    import redis
    return LLMResourceManager(store=llm_state.SharedStore(llm_state.RedisStore(
        redis.Redis.from_url(url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2))))


def _clear_redis(client):
    for key in client.scan_iter(match=llm_state.PREFIX + "r:*"):
        client.delete(key)


def test_two_backend_instances_never_reserve_the_same_capacity(monkeypatch):
    url, client = _test_redis()
    _clear_redis(client)
    configure(monkeypatch, LLM_PROVIDER_LIMITS='{"groq": {"max_concurrent": 5, "tpm": 10000}}', LLM_FAIR_SHARE=0.0,
              LLM_USER_DAILY_TOKEN_LIMIT=10000, LLM_REQUEST_TOKEN_ESTIMATE=4000)
    instances = [_instance(url), _instance(url)]  # two processes' worth of clients on one Redis
    try:
        barrier = threading.Barrier(40)

        def take(n):
            barrier.wait()
            return instances[n % 2].acquire_call("groq", "gq-a", 100)

        with ThreadPoolExecutor(40) as pool:
            granted = list(pool.map(take, range(40)))
        assert granted.count(True) == 5  # exactly the configured concurrency, across both instances

        # Token window: 1000-token calls against a 10000-token minute window (no concurrency limit this time).
        _clear_redis(client)
        configure(monkeypatch, LLM_PROVIDER_LIMITS='{"groq": {"tpm": 10000}}', LLM_FAIR_SHARE=0.0,
                  LLM_USER_DAILY_TOKEN_LIMIT=10000, LLM_REQUEST_TOKEN_ESTIMATE=4000)
        barrier = threading.Barrier(30)

        def take_tokens(n):
            barrier.wait()
            manager = instances[n % 2]
            ok = manager.acquire_call("groq", "gq-a", 1000)
            if ok:  # release the concurrency slot but keep the tokens (actual = estimate)
                lease = manager._thread_leases(None).pop()
                manager._release(lease, 0)
            return ok

        with ThreadPoolExecutor(30) as pool:
            granted = list(pool.map(take_tokens, range(30)))
        assert granted.count(True) == 10

        # User budget: 4000-token reservations against a 10000 daily limit: 4000 + 4000 + the 2000 left, then no
        # room -> exactly 3 concurrent answers, and never more than the budget reserved in total.
        _clear_redis(client)
        person = user(8)
        barrier = threading.Barrier(20)

        def admit(n):
            barrier.wait()
            try:
                instances[n % 2].begin_request(person)
                return True
            except ResourceLimitExceeded:
                return False

        monkeypatch.setattr(accounting, "user_totals", lambda user_id: {"day": 0, "month": 0})
        with ThreadPoolExecutor(20) as pool:
            admitted = list(pool.map(admit, range(20)))
        assert admitted.count(True) == 3
        members = client.zrange(llm_state.PREFIX + resource_manager.user_live_key(person.id), 0, -1)
        assert sorted(int(m.rsplit("|", 1)[1]) for m in members) == [2000, 4000, 4000]
    finally:
        _clear_redis(client)


def test_in_process_store_is_atomic_across_threads(monkeypatch):
    configure(monkeypatch, LLM_PROVIDER_LIMITS='{"groq": {"max_concurrent": 7}}', LLM_FAIR_SHARE=0.0)
    barrier = threading.Barrier(50)

    def take(_):
        barrier.wait()
        return resource_manager.acquire_call("groq", "gq-a", 10)

    with ThreadPoolExecutor(50) as pool:
        assert list(pool.map(take, range(50))).count(True) == 7


def test_expired_reservations_of_a_crashed_worker_free_themselves():
    store = llm_state.MemoryStore()
    now = time.time()
    keys = ["p", "r", "t", "d"]
    assert store.script("call_acquire", keys, ["a|u|1", "u", now, now + 0.2, 1, 0, 0, 0, 0, 1])[0] == "ok"
    assert store.script("call_acquire", keys, ["b|u|1", "u", now, now + 60, 1, 0, 0, 0, 0, 1])[0] == "provider_concurrency"
    later = now + 1  # the first worker never released its slot; after the expiry it is free again
    assert store.script("call_acquire", keys, ["b|u|1", "u", later, later + 60, 1, 0, 0, 0, 0, 1])[0] == "ok"


# ------------------------------------------------------------------------------------------------ TEST 9
def test_usage_history_and_limits_survive_a_restart(tiers, monkeypatch):
    configure(monkeypatch, LLM_USER_DAILY_TOKEN_LIMIT=240, LLM_REQUEST_TOKEN_ESTIMATE=100)
    Fakes.behaviour = {GROQ_KEY: lambda m: "groq answer", GEMINI_KEY: lambda m: "x", OR_KEY: lambda m: "x"}
    person = user(9)
    ask(person)  # 100 + 20 provider-reported tokens
    ask(person)
    assert accounting.flush() >= 2
    db = SessionLocal()
    try:
        rows = db.query(LlmUsageEvent).filter(LlmUsageEvent.user_id == person.id).all()
        assert len(rows) == 2 and sum(r.input_tokens + r.output_tokens for r in rows) == 240
        assert {r.key_label for r in rows} == {"groq key 1"} and all(GROQ_KEY not in (r.key_label or "") for r in rows)
    finally:
        db.close()
    llm_state.reset_local_state()  # the restart: every live counter is gone
    assert resource_manager.store.get(resource_manager.user_day_key(person.id)) is None
    with pytest.raises(ResourceLimitExceeded) as refused:  # 240 of 240 used: recovered from the history
        resource_manager.begin_request(person)
    assert refused.value.reason == "user_daily_tokens" and refused.value.status == 429
    assert resource_manager.store.get(resource_manager.user_day_key(person.id)) == "240"


# ------------------------------------------------------------------------------------------------ TEST 10
def test_one_failing_key_leaves_the_other_keys_and_models_available(tiers, monkeypatch):
    configure(monkeypatch)
    monkeypatch.setattr(settings, "GROQ_API_KEY_FALLBACK_1", "test-groq-key-0002")
    Fakes.behaviour = {GROQ_KEY: lambda m: StatusError(401, "invalid api key"),
                       "test-groq-key-0002": lambda m: "answer from the second key",
                       GEMINI_KEY: lambda m: "x", OR_KEY: lambda m: "x"}
    text, meta = ask(user(10))
    assert meta.provider == "groq" and "second key" in text
    assert resource_manager.key_status("groq")["last_failure_category"] == "auth_error"
    assert resource_manager.key_status("groq#1")["successes"] == 1
    assert [(r["key_label"], r["status"]) for r in accounting._usage] == [("groq key 1", "failure"), ("groq key 2", "success")]
    assert key_label("groq#1") == "groq key 2"


# ------------------------------------------------------------------------------------------------ TEST 11
def test_a_user_at_their_daily_limit_does_not_stop_other_users(tiers, monkeypatch):
    configure(monkeypatch, LLM_USER_DAILY_TOKEN_LIMIT=1000, LLM_REQUEST_TOKEN_ESTIMATE=200)
    Fakes.behaviour = {GROQ_KEY: lambda m: "groq answer", GEMINI_KEY: lambda m: "x", OR_KEY: lambda m: "x"}
    spent, fresh = user(21), user(22)
    resource_manager.store.set(resource_manager.user_day_key(spent.id), "1000", ttl=3600)
    resource_manager.store.set(resource_manager.user_month_key(spent.id), "1000", ttl=3600)
    with pytest.raises(ResourceLimitExceeded) as refused:
        resource_manager.begin_request(spent)
    assert refused.value.reason == "user_daily_tokens" and "today's AI usage limit" in refused.value.detail
    assert refused.value.retry_after > 0
    assert [e["reason"] for e in accounting._events if e["kind"] == "user_limit"] == ["user_daily_tokens"]
    text, meta = ask(fresh)
    assert meta.available and "groq answer" in text


def test_answer_endpoints_turn_a_limit_into_a_clear_http_429(monkeypatch):
    from backend.app.services.capacity import answer_capacity
    configure(monkeypatch, LLM_USER_DAILY_TOKEN_LIMIT=500, LLM_REQUEST_TOKEN_ESTIMATE=100)
    spent = user(23)
    resource_manager.store.set(resource_manager.user_day_key(spent.id), "500", ttl=3600)
    resource_manager.store.set(resource_manager.user_month_key(spent.id), "500", ttl=3600)

    @answer_capacity
    def endpoint(current_user=None, db=None):
        return "answered"

    with pytest.raises(HTTPException) as refused:
        endpoint(current_user=spent, db=None)
    assert refused.value.status_code == 429 and refused.value.headers["Retry-After"]
    assert endpoint(current_user=user(24), db=None) == "answered"
    assert live(resource_manager.user_live_key(user(24).id)) == []  # released when the answer ended
    assert resource_manager.current_scope() is None  # the request scope does not leak into later work


# ------------------------------------------------------------------------------------------------ TEST 12
def test_ambiguous_timeout_is_accounted_safely_and_not_retried_on_the_same_provider(tiers, monkeypatch):
    configure(monkeypatch, LLM_PROVIDER_LIMITS='{"groq": {"tpm": 100000}}')
    Fakes.behaviour = {GROQ_KEY: lambda m: TimeoutError("Request timed out"), GEMINI_KEY: lambda m: "gemini answer",
                       OR_KEY: lambda m: "x"}
    person = user(25)
    text, meta = ask(person)
    assert meta.provider == "gemini"
    assert calls(GROQ_KEY) == ["gq-a"]  # the timed-out provider was not tried again (gq-b skipped) in this request
    groq_row, gemini_row = list(accounting._usage)
    assert groq_row["status"] == "ambiguous_timeout" and groq_row["tokens_estimated"] is True
    assert groq_row["input_tokens"] > 0
    # The provider may have processed it: its reservation stays in Groq's minute window ...
    assert resource_manager.group_usage("groq")["tokens_this_minute"] == groq_row["input_tokens"]
    # ... but the user is charged only for the answer they got.
    used = int(resource_manager.store.get(resource_manager.user_day_key(person.id)) or 0)
    assert used == gemini_row["input_tokens"] + gemini_row["output_tokens"]


# ------------------------------------------------------------------------------------------------ TEST 13
def test_one_hundred_concurrent_users_are_all_served_within_the_limits(tiers, monkeypatch):
    configure(monkeypatch, LLM_USER_MAX_CONCURRENT=2, LLM_QUEUE_MAX_WAIT_SECONDS=20.0, LLM_QUEUE_MAX_PER_USER=1,
              LLM_QUEUE_MAX_RETRIES=20,
              LLM_PROVIDER_LIMITS='{"groq": {"max_concurrent": 5}, "gemini": {"max_concurrent": 5}, '
                                  '"openrouter": {"max_concurrent": 5}}')
    gauges = {GROQ_KEY: Gauge(), GEMINI_KEY: Gauge(), OR_KEY: Gauge()}
    Fakes.behaviour = {key: (lambda m, g=gauge, k=key: g.run(f"answer via {k[5:9]}", 0.03)) for key, gauge in gauges.items()}
    started = time.time()
    with ThreadPoolExecutor(100) as pool:
        results = list(pool.map(lambda n: ask(user(100 + n)), range(100)))
    elapsed = time.time() - started
    assert all(meta.available for _, meta in results), [meta.failure_category for _, meta in results if not meta.available]
    assert all(g.peak <= 5 for g in gauges.values())  # never more than each provider's configured slots
    assert sum(g.total for g in gauges.values()) == 100  # one call per answer: no duplicate reservations
    assert elapsed < 30
    successes = [r for r in accounting._usage if r["status"] == "success"]
    assert len(successes) == 100 and len({r["user_id"] for r in successes}) == 100
    for provider in ("groq", "gemini", "openrouter"):
        assert live(resource_manager.provider_live_key(provider)) == []
    assert request_queue.size() == 0


# ------------------------------------------------------------------------------------------------ routing
def test_scored_strategy_prefers_free_capacity_and_admin_priorities_apply(tiers, monkeypatch):
    from backend.app.services import llm_routing
    configure(monkeypatch, LLM_PROVIDER_LIMITS='{"groq": {"max_concurrent": 2}}',
              LLM_ROUTING_WEIGHTS='{"priority": 0.1, "reliability": 0, "latency": 0, "cost": 0, "capacity": 1}')
    monkeypatch.setattr(settings, "LLM_ROUTING_STRATEGY", "scored")
    assert llm_routing.order_providers(["groq", "gemini", "openrouter"])[0] == "groq"
    assert resource_manager.acquire_call("groq", "gq-a", 10)
    assert resource_manager._thread_leases(None)  # one Groq slot of 2 busy -> Groq's free capacity halves
    lease = resource_manager._thread_leases(None)[-1]
    order = llm_routing.order_providers(["groq", "gemini", "openrouter"])
    assert order[0] == "gemini" and order[-1] == "groq"
    resource_manager._release(lease, -lease.tokens)
    resource_manager._thread_leases(None).clear()

    monkeypatch.setattr(settings, "LLM_ROUTING_STRATEGY", "priority")
    db = SessionLocal()
    try:
        db.add(LlmResourceSettings(id=1, settings='{"provider_priority": ["openrouter"], "provider_enabled": {"gemini": false},'
                                                   ' "model_priority": {"groq": ["gq-b"]}}'))
        db.commit()
    finally:
        db.close()
    registry.invalidate()
    assert llm_routing.order_providers(["groq", "gemini", "openrouter"]) == ["openrouter", "groq"]
    assert llm_routing.order_models("groq", ["gq-a", "gq-b"]) == ["gq-b", "gq-a"]
    assert not resource_manager.acquire_call("gemini", "gm-a", 10)  # disabled providers are refused everywhere


def test_disabled_resource_manager_changes_nothing(tiers, monkeypatch):
    configure(monkeypatch, LLM_RESOURCE_MANAGER_ENABLED=False, LLM_USER_DAILY_TOKEN_LIMIT=1)
    Fakes.behaviour = {GROQ_KEY: lambda m: "groq answer", GEMINI_KEY: lambda m: "x", OR_KEY: lambda m: "x"}
    text, meta = ask(user(30))
    assert meta.available and list(accounting._usage) == []


# ------------------------------------------------------------------------------------------------ policy
def test_admin_overrides_are_validated():
    assert validate_overrides({"user_daily_tokens": 5000, "fair_share": 0.25, "queue_enabled": False,
                               "provider_limits": {"groq": {"rpm": 30, "tpm": 12000}},
                               "quota_groups": {"groq#1": "team-b"}, "routing_strategy": "scored"})["fair_share"] == 0.25
    for bad in ({"unknown": 1}, {"user_daily_tokens": -1}, {"fair_share": 2}, {"queue_enabled": "yes"},
                {"provider_limits": {"anthropic": {"rpm": 1}}}, {"provider_limits": {"groq": {"rpm": 1.5}}},
                {"provider_priority": ["groq", "groq"]}, {"quota_groups": {"other#1": "x"}},
                {"routing_strategy": "fastest"}, {"routing_weights": {"speed": 1}}):
        with pytest.raises(ValueError):
            validate_overrides(bad)


def test_keys_share_one_quota_group_unless_configured(monkeypatch):
    configure(monkeypatch, LLM_KEY_QUOTA_GROUPS='{"groq#1": "groq-account-b"}')
    policy = registry.policy()
    assert policy.quota_group("groq") == "groq" and policy.quota_group("groq#2") == "groq"
    assert policy.quota_group("groq#1") == "groq-account-b"


def test_fair_queue_orders_other_users_before_a_users_second_answer():
    store = llm_state.MemoryStore()
    now = time.time()
    keys = ["q", "qe"]
    assert store.script("queue_join", keys, ["t1|heavy", "heavy", now, now + 60, 5, 100, 5.0, 0])[1] == 0
    store.script("queue_join", keys, ["t2|heavy", "heavy", now + 0.1, now + 60, 5, 100, 5.0, 0])
    store.script("queue_join", keys, ["t3|light", "light", now + 0.2, now + 60, 5, 100, 5.0, 0])
    assert atomic._members(atomic._zset(store, "q")) == ["t1|heavy", "t3|light", "t2|heavy"]
    assert store.script("queue_join", keys, ["t4|heavy", "heavy", now, now + 60, 2, 100, 5.0, 0])[0] == "user_queue_full"


# ------------------------------------------------------------------------------------------------ APIs
def _admin_client(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app.security.auth import get_current_admin_user
    app.dependency_overrides[get_current_admin_user] = lambda: SimpleNamespace(id="res-test-admin", is_admin=True,
                                                                               email="admin@example.invalid")
    return TestClient(app)


def test_admin_overview_and_settings_never_expose_keys(tiers, monkeypatch):
    configure(monkeypatch, LLM_PROVIDER_LIMITS='{"groq": {"max_concurrent": 3, "tpm": 6000}}')
    client = _admin_client(monkeypatch)
    body = client.get("/api/admin/llm/resources").json()
    groq = next(p for p in body["providers"] if p["provider"] == "groq")
    assert groq["keys"][0]["label"] == "groq key 1" and groq["limits"]["max_concurrent"] == 3
    assert groq["quota_groups"][0]["remaining"]["tpm"] == 6000
    text = str(body)
    assert GROQ_KEY not in text and GEMINI_KEY not in text and OR_KEY not in text

    assert client.put("/api/admin/llm/resources/settings", json={"fair_share": 3}).status_code == 422
    saved = client.put("/api/admin/llm/resources/settings", json={"user_daily_tokens": 50000, "queue_max_per_user": 1})
    assert saved.status_code == 200 and saved.json()["effective"]["user_daily_tokens"] == 50000
    assert registry.policy().queue_max_per_user == 1
    assert client.get("/api/admin/llm/resources/routing").status_code == 200


def test_admin_user_limits_and_usage_report(tiers, monkeypatch):
    from backend.app.models.user import User
    configure(monkeypatch, LLM_USER_DAILY_TOKEN_LIMIT=1000)
    db = SessionLocal()
    person = User(id="res-test-person", email="res-test-person@example.invalid", name="Res Test", password_hash="x")
    db.add(person)
    db.commit()
    try:
        client = _admin_client(monkeypatch)
        assert client.put("/api/admin/llm/resources/users/res-test-person/limits",
                          json={"daily_tokens": 200, "priority": 2}).status_code == 200
        assert registry.user_limits("res-test-person")["daily_tokens"] == 200
        Fakes.behaviour = {GROQ_KEY: lambda m: "groq answer", GEMINI_KEY: lambda m: "x", OR_KEY: lambda m: "x"}
        ask(SimpleNamespace(id="res-test-person", is_admin=False))  # 120 tokens of 200
        rows = client.get("/api/admin/llm/resources/users").json()["users"]
        mine = next(r for r in rows if r["user_id"] == "res-test-person")
        assert mine["day_tokens"] == 120 and mine["remaining_today"] == 80 and mine["approaching_limit"] is False
        assert mine["priority_label"] == "high" and mine["has_own_limits"]
        assert client.delete("/api/admin/llm/resources/users/res-test-person/limits").json()["cleared"] is True
        assert client.put("/api/admin/llm/resources/users/nobody/limits", json={}).status_code == 404
    finally:
        db.query(LlmUserLimit).filter(LlmUserLimit.user_id == "res-test-person").delete()
        db.query(User).filter(User.id == "res-test-person").delete()
        db.commit()
        db.close()


def test_users_see_and_cancel_only_their_own_waiting_answers(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app.security.auth import get_current_user
    configure(monkeypatch)
    store = resource_manager.store
    store.script("queue_join", ["r:queue", "r:queue:exp"], ["tk1|res-test-a", "res-test-a", time.time(), time.time() + 60, 2, 10, 5.0, 0])
    store.hset("r:queue:t:tk1", {"owner": "res-test-a", "status": "queued", "retry_at": time.time() + 5})
    client = TestClient(app)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id="res-test-b", is_admin=False)
    assert client.get("/api/llm/queue").json()["tickets"] == []
    assert client.delete("/api/llm/queue/tk1").status_code == 404
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id="res-test-a", is_admin=False)
    tickets = client.get("/api/llm/queue").json()["tickets"]
    assert [t["id"] for t in tickets] == ["tk1"] and tickets[0]["position"] == 0
    assert client.delete("/api/llm/queue/tk1").status_code == 200
    assert store.get("r:queue:cancel:tk1") == "1"


# ------------------------------------------------------------------------------------------------ attribution
def test_streamed_rag_answer_attributes_provider_calls_to_the_signed_in_user(tiers, monkeypatch):
    """/api/rag/query/stream used to lose the request scope while the response streamed (each event read on
    another pool thread): calls were recorded without a user and a lease taken while one event was produced
    was looked up on another thread. Now the generator runs on one thread with the user's scope."""
    import json as _json
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app.api import rag as rag_api
    from backend.app.services.conversation_memory_service import conversation_memory_service
    from backend.tests.org_helpers import OrgFixtures, headers_for
    configure(monkeypatch)
    monkeypatch.setattr(conversation_memory_service, "embed_message_content", lambda *a, **k: None)
    threads, scopes = set(), []

    def stream(*args, **kwargs):
        # A provider stream spans several events: acquired while producing the first, finished at the last.
        threads.add(threading.get_ident())
        scopes.append(resource_manager.current_scope())
        assert resource_manager.acquire_call("groq", "llama-test", 100)
        yield {"type": "token", "content": "Convergent "}
        threads.add(threading.get_ident())
        yield {"type": "token", "content": "Invoicing."}
        threads.add(threading.get_ident())
        resource_manager.finish_call("groq", "llama-test", ok=True, slot_name="groq", input_tokens=40, output_tokens=8)
        yield {"type": "done", "answer": "Convergent Invoicing.", "source_type": "knowledge_base", "citations": [],
               "web_sources": [], "images": [], "follow_up_questions": [], "grounding_score": 0.9}

    monkeypatch.setattr(rag_api.rag_service, "stream_query", stream)
    fixtures = OrgFixtures()
    person = fixtures.user()
    try:
        response = TestClient(app).post("/api/rag/query/stream", headers=headers_for(person.id),
                                        json={"query": "What is Convergent Invoicing?"})
        events = [_json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        assert response.status_code == 200 and events[-1]["type"] == "done"
        assert len(threads) == 1 and scopes[0] is not None and scopes[0].user_id == person.id
        assert live(resource_manager.provider_live_key("groq")) == []  # the lease found and released
        assert live(resource_manager.user_live_key(person.id)) == []   # the answer reservation released
        assert resource_manager.user_live(person.id)["day_tokens_live"] == 48
        accounting.flush()
        with SessionLocal() as db:
            rows = db.query(LlmUsageEvent).filter(LlmUsageEvent.model == "llama-test").all()
            assert [(r.user_id, r.status, r.input_tokens, r.output_tokens) for r in rows] == [(person.id, "success", 40, 8)]
            assert rows[0].request_id == scopes[0].request_id
    finally:
        with SessionLocal() as db:
            db.query(LlmUsageEvent).filter(LlmUsageEvent.user_id == person.id).delete(synchronize_session=False)
            db.commit()
        fixtures.cleanup()


# ------------------------------------------------------------------------------------------------ Redis required
class FlakyRedis:
    """Stands in for RedisStore: the in-process store, unless `down` (then every operation fails like Redis)."""

    def __init__(self):
        self.inner, self.down, self.calls = llm_state.MemoryStore(), False, 0

    def __getattr__(self, operation):
        target = getattr(self.inner, operation)

        def call(*args, **kwargs):
            self.calls += 1
            if self.down:
                raise ConnectionError("redis down")
            return target(*args, **kwargs)
        return call


def _strict_store(monkeypatch, flaky=None):
    shared = llm_state.SharedStore(flaky)
    monkeypatch.setattr(llm_state, "store", shared)
    monkeypatch.setattr(llm_state.StrictStore, "RETRY_SECONDS", 0.0)
    return shared


def test_production_requires_redis_and_never_limits_per_process(monkeypatch):
    from backend.app.services.llm_resources.manager import require_shared_state
    monkeypatch.setattr(settings, "LLM_RESOURCE_REQUIRE_REDIS", "auto")
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert require_shared_state() is True
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    assert require_shared_state() is False
    monkeypatch.setattr(settings, "LLM_RESOURCE_REQUIRE_REDIS", "true")
    assert require_shared_state() is True

    configure(monkeypatch, LLM_USER_MAX_CONCURRENT=1)
    shared = _strict_store(monkeypatch)  # REDIS_URL not configured at all
    with pytest.raises(ResourceLimitExceeded) as refused:
        resource_manager.begin_request(user(40))
    assert refused.value.status == 503 and refused.value.reason == "shared_state_unavailable"
    assert shared.local.smembers("anything") == [] and shared.fallbacks == 0  # nothing kept in this process


def test_redis_failure_refuses_new_answers_and_recovery_restores_shared_limits(monkeypatch):
    configure(monkeypatch, LLM_USER_MAX_CONCURRENT=1, LLM_PROVIDER_LIMITS='{"groq": {"max_concurrent": 1}}')
    monkeypatch.setattr(settings, "LLM_RESOURCE_REQUIRE_REDIS", "true")
    flaky = FlakyRedis()
    shared = _strict_store(monkeypatch, flaky)
    person = user(41)

    first = resource_manager.begin_request(person)  # Redis up: reserved in Redis
    assert flaky.inner.script("live_members", [resource_manager.user_live_key(person.id)], [time.time()])

    flaky.down = True  # Redis stops
    with pytest.raises(ResourceLimitExceeded) as refused:
        resource_manager.begin_request(user(42))
    assert refused.value.status == 503 and refused.value.retry_after == 5
    token = resource_manager.activate(first)
    try:
        assert resource_manager.acquire_call("groq", "gq-a", 10) is False  # no provider call on local state
        assert first.refusals["groq"] == "shared_state_unavailable"
    finally:
        resource_manager.deactivate(token)
    assert shared.strict.failures >= 2 and shared.strict.available is False
    assert shared.local.script("live_members", [resource_manager.user_live_key(user(42).id)], [time.time()]) == []

    flaky.down = False  # Redis is back: no restart needed, and the limits are the shared ones again
    with pytest.raises(ResourceLimitExceeded) as busy:
        resource_manager.begin_request(person)  # the reservation made before the outage still counts
    assert busy.value.reason == "user_concurrency"
    assert shared.strict.available is True and shared.strict.last_recovered_at
    resource_manager.end_request(first)
    second = resource_manager.begin_request(person)
    resource_manager.end_request(second)
    assert flaky.inner.script("live_members", [resource_manager.user_live_key(person.id)], [time.time()]) == []


def test_readiness_and_admin_view_report_a_missing_required_redis(monkeypatch):
    from backend.app.services import readiness
    monkeypatch.setattr(settings, "LLM_RESOURCE_REQUIRE_REDIS", "true")
    flaky = FlakyRedis()
    _strict_store(monkeypatch, flaky)
    with SessionLocal() as db:
        assert readiness.readiness_report(db)[1]["shared_state"] is True
        flaky.down = True
        ready, checks = readiness.readiness_report(db)
    assert ready is False and checks["shared_state"] is False
    from backend.app.api.llm_resources import _shared_state
    view = _shared_state()
    assert view["mode"] == "refusing_new_answers" and view["required"] and "redis://" not in str(view)


# ------------------------------------------------------------------------------------------------ durable queue
def _run_wait(scope, retry_in=30.0, max_wait=30.0):
    outcome = {}

    def run():
        token = resource_manager.activate(scope)
        try:
            outcome["reason"] = request_queue.wait(scope, time.time() + retry_in, max_wait)
        finally:
            resource_manager.deactivate(token)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, outcome


def _wait_for(predicate, seconds=5.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture(params=["memory", "redis"])
def queue_store(request, monkeypatch):
    """The durable-queue scenarios run on the in-process store and on a real Redis (Lua scripts)."""
    if request.param == "memory":
        yield None
        return
    url, client = _test_redis()
    _clear_redis(client)
    monkeypatch.setattr(llm_state, "store", llm_state.SharedStore(llm_state.RedisStore(client)))
    try:
        yield client
    finally:
        _clear_redis(client)


def test_waiting_answer_of_a_stopped_worker_is_recovered_once_and_its_reservation_released(queue_store, monkeypatch):
    from backend.app.services.llm_resources import queue as queue_module
    configure(monkeypatch, LLM_USER_MAX_CONCURRENT=1)
    # A worker that stops renewing its ticket (it died or hangs): its lease runs out after 0.5 s.
    monkeypatch.setattr(queue_module, "LEASE_SECONDS", 0.5)
    monkeypatch.setattr(queue_module, "TOUCH_EVERY_SECONDS", 3600.0)
    frozen = threading.Event()
    monkeypatch.setattr(request_queue, "_sleep", lambda seconds: frozen.wait(10))  # the worker stops polling
    person = user(43)
    scope = resource_manager.begin_request(person)
    thread, outcome = _run_wait(scope)
    assert _wait_for(lambda: request_queue.tickets_of(person.id))
    ticket = request_queue.tickets_of(person.id)[0]
    assert ticket["status"] == "queued" and ticket["position"] == 0
    stored = resource_manager.store.hgetall(f"r:queue:t:{ticket['id']}")
    assert stored["reservation"] == scope.member and stored["worker"] == queue_module.WORKER_ID

    time.sleep(0.6)
    assert request_queue.recover_orphans() == 0  # its own worker is alive: never taken over
    # The worker that holds it stops (its heartbeat is gone), as seen from another worker.
    resource_manager.store.hset(f"r:queue:t:{ticket['id']}", {"worker": "stopped-worker"})
    assert request_queue.recover_orphans() == 1
    assert request_queue.recover_orphans() == 0  # taken over once (other workers find it claimed)
    frozen.set()  # the stalled worker wakes up
    thread.join(5)
    assert outcome["reason"] == "interrupted"  # the stalled worker does not go on to answer
    assert live(resource_manager.user_live_key(person.id)) == []  # released now, not after the lease expiry
    assert request_queue.size() == 0
    listed = request_queue.tickets_of(person.id)
    assert [(t["id"], t["status"]) for t in listed] == [(ticket["id"], "interrupted")]
    assert request_queue.cancel(user(44).id, ticket["id"]) is False  # only its owner may dismiss it
    assert request_queue.cancel(person.id, ticket["id"]) is True
    assert request_queue.tickets_of(person.id) == []
    resource_manager.end_request(scope)  # releasing again is harmless
    recovered = [e for e in accounting._events if e["kind"] == "queue_recovered"]
    assert len(recovered) == 1 and recovered[0]["user_id"] == person.id


def test_a_ticket_released_to_run_is_never_recovered_and_leaves_nothing_behind(queue_store, monkeypatch):
    configure(monkeypatch)
    scope = resource_manager.begin_request(user(45))
    thread, outcome = _run_wait(scope, retry_in=0.3, max_wait=5.0)
    thread.join(5)
    assert outcome["reason"] == "retry"
    store = resource_manager.store
    assert store.smembers("r:queue:tickets") == [] and request_queue.tickets_of(user(45).id) == []
    assert request_queue.recover_orphans() == 0
    resource_manager.end_request(scope)
    # The claim decides: a ticket claimed "run" cannot also be recovered.
    store.hset("r:queue:t:raced", {"owner": "res-test-x", "status": "queued", "heartbeat_at": 0})
    store.sadd("r:queue:tickets", "raced")
    assert store.hsetnx("r:queue:t:raced", "claim", "run") is True
    assert request_queue.recover_orphans() == 0
    assert store.hgetall("r:queue:t:raced")["claim"] == "run"


def test_live_workers_keep_their_place_while_a_stopped_workers_ticket_frees_its_position(queue_store, monkeypatch):
    from backend.app.services.llm_resources import queue as queue_module
    configure(monkeypatch, LLM_QUEUE_FAIRNESS_SECONDS=0.0)
    monkeypatch.setattr(queue_module, "LEASE_SECONDS", 1.0)
    monkeypatch.setattr(queue_module, "TOUCH_EVERY_SECONDS", 0.2)
    store = resource_manager.store
    now = time.time()
    # A ticket of a worker that died: first in line, lease already run out, never renewed.
    store.hset("r:queue:t:dead", {"owner": "res-test-dead", "status": "queued", "heartbeat_at": now - 5,
                                  "joined_at": now - 5})
    store.sadd("r:queue:tickets", "dead")
    store.script("queue_join", ["r:queue", "r:queue:exp"], ["dead|res-test-dead", "res-test-dead", now - 5, now + 0.3, 2, 100, 0.0, 0])
    scope = resource_manager.begin_request(user(46))
    thread, outcome = _run_wait(scope, retry_in=30.0, max_wait=30.0)
    assert _wait_for(lambda: request_queue.tickets_of(user(46).id))
    assert _wait_for(lambda: request_queue.tickets_of(user(46).id)[0]["position"] == 0, 3)  # moved up
    time.sleep(1.5)  # longer than the lease: the live worker renewed its ticket, so it is still waiting
    assert request_queue.recover_orphans() == 1 and request_queue.tickets_of(user(46).id)[0]["status"] == "queued"
    request_queue.cancel(user(46).id, request_queue.tickets_of(user(46).id)[0]["id"])
    thread.join(5)
    assert outcome["reason"] == "cancelled"
    resource_manager.end_request(scope)


def test_workers_sharing_the_limits_are_counted_and_expire(queue_store, monkeypatch):
    from backend.app.services.llm_resources import queue as queue_module
    assert request_queue.heartbeat() == 1
    other = queue_module.RequestQueueManager(clock=lambda: time.time())
    monkeypatch.setattr(queue_module, "WORKER_ID", "other-worker")
    assert other.heartbeat() == 2 and len(request_queue.workers()) == 2
    stale = queue_module.RequestQueueManager(clock=lambda: time.time() + 3600)  # an hour later: both expired
    monkeypatch.setattr(queue_module, "WORKER_ID", "late-worker")
    assert stale.heartbeat() == 1


def test_admin_and_user_views_stay_up_while_required_redis_is_down(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app.security.auth import get_current_user
    monkeypatch.setattr(settings, "LLM_RESOURCE_REQUIRE_REDIS", "true")
    flaky = FlakyRedis()
    flaky.down = True
    _strict_store(monkeypatch, flaky)
    assert resource_manager.stats()["refusals"] == {}  # reads show nothing instead of raising
    assert resource_manager.key_status("groq")["successes"] in (0, None)
    assert resource_manager.user_live("res-test-x")["in_flight"] == 0
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id="res-test-a", is_admin=False)
    client = TestClient(app)
    assert client.get("/api/llm/queue").status_code == 503
    assert client.delete("/api/llm/queue/abc").status_code == 503
    admin = _admin_client(monkeypatch).get("/api/admin/llm/resources")
    assert admin.status_code == 200 and admin.json()["shared_state"]["mode"] == "refusing_new_answers"


def test_restart_seeding_counts_unsaved_usage_without_flushing():
    def call(event_id, tokens, status="success"):
        accounting.record_call(event_id=event_id, user_id="res-test-seed", request_id=None, provider="groq",
                               model="gq-a", key_label="groq key 1", quota_group="groq", purpose=None, status=status,
                               failure_category=None, input_tokens=tokens, output_tokens=0, tokens_estimated=False,
                               latency_ms=1.0)

    call("seed-saved", 100)
    accounting.flush()
    call("seed-buffered", 30)
    call("seed-failed", 500, status="failure")
    assert accounting.user_totals("res-test-seed") == {"day": 130, "month": 130}
    assert accounting.pending() == 2  # counted from memory, not written to seed the counter


def test_reservations_whose_release_failed_during_an_outage_are_released_when_redis_returns(monkeypatch):
    configure(monkeypatch, LLM_USER_MAX_CONCURRENT=1, LLM_PROVIDER_LIMITS='{"groq": {"max_concurrent": 1}}')
    monkeypatch.setattr(settings, "LLM_RESOURCE_REQUIRE_REDIS", "true")
    flaky = FlakyRedis()
    _strict_store(monkeypatch, flaky)
    person = user(47)
    scope = resource_manager.begin_request(person)
    token = resource_manager.activate(scope)
    try:
        assert resource_manager.acquire_call("groq", "gq-a", 10)
    finally:
        resource_manager.deactivate(token)
    flaky.down = True  # Redis hangs while the answer ends: nothing can be released
    resource_manager.end_request(scope)
    assert resource_manager.retry_failed_releases() == 0  # still down: kept for later
    flaky.down = False
    assert resource_manager.retry_failed_releases() == 2  # the call lease and the user reservation
    members = lambda key: flaky.inner.script("live_members", [key], [time.time()])  # noqa: E731
    assert members(resource_manager.user_live_key(person.id)) == [] and members(resource_manager.provider_live_key("groq")) == []
    resource_manager.end_request(resource_manager.begin_request(person))  # the user can answer again at once


def test_an_admission_that_timed_out_after_reserving_is_released_later(monkeypatch):
    configure(monkeypatch, LLM_USER_MAX_CONCURRENT=1)
    monkeypatch.setattr(settings, "LLM_RESOURCE_REQUIRE_REDIS", "true")
    flaky = FlakyRedis()
    _strict_store(monkeypatch, flaky)
    person = user(48)
    real_script = flaky.inner.script

    def admit_then_time_out(name, keys, args):
        result = real_script(name, keys, args)
        if name == "user_admit":
            raise TimeoutError("reply lost")  # the reservation was stored, the caller never learns it
        return result

    monkeypatch.setattr(flaky.inner, "script", admit_then_time_out)
    with pytest.raises(ResourceLimitExceeded) as refused:
        resource_manager.begin_request(person)
    assert refused.value.status == 503
    monkeypatch.setattr(flaky.inner, "script", real_script)
    assert len(real_script("live_members", [resource_manager.user_live_key(person.id)], [time.time()])) == 1
    assert resource_manager.retry_failed_releases() == 1
    assert real_script("live_members", [resource_manager.user_live_key(person.id)], [time.time()]) == []
    resource_manager.end_request(resource_manager.begin_request(person))  # not blocked by the lost reservation


def test_usage_history_is_recorded_even_when_redis_is_down(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setattr(settings, "LLM_RESOURCE_REQUIRE_REDIS", "true")
    flaky = FlakyRedis()
    _strict_store(monkeypatch, flaky)
    scope = resource_manager.begin_request(user(49))
    token = resource_manager.activate(scope)
    try:
        assert resource_manager.acquire_call("groq", "gq-a", 10)
        flaky.down = True  # Redis stops while the provider answers
        resource_manager.finish_call("groq", "gq-a", ok=True, slot_name="groq", input_tokens=40, output_tokens=5)
    finally:
        resource_manager.deactivate(token)
    rows = [r for r in accounting._usage if r["user_id"] == user(49).id]
    assert [(r["status"], r["input_tokens"], r["output_tokens"]) for r in rows] == [("success", 40, 5)]


def test_a_live_worker_that_could_not_renew_during_an_outage_keeps_its_waiting_answer(queue_store, monkeypatch):
    from backend.app.services.llm_resources import queue as queue_module
    configure(monkeypatch)
    store = resource_manager.store
    now = time.time()
    # Another worker, still alive (heartbeat renewed), whose ticket missed its renewals while Redis hung.
    store.script("heartbeat", ["r:workers"], ["other-live-worker", now + 30, now])
    store.hset("r:queue:t:stalled", {"owner": "res-test-s", "worker": "other-live-worker", "status": "queued",
                                     "heartbeat_at": now - 60, "joined_at": now - 60})
    store.sadd("r:queue:tickets", "stalled")
    assert request_queue.recover_orphans() == 0
    assert "claim" not in store.hgetall("r:queue:t:stalled")
    # Once that worker's heartbeat has expired too, the ticket is taken over.
    later = queue_module.RequestQueueManager(clock=lambda: now + 31)
    assert later.recover_orphans() == 1


def test_a_redis_error_drops_stale_pooled_connections(monkeypatch):
    class Pool:
        disconnects = 0

        def disconnect(self):
            Pool.disconnects += 1

    class Client:
        connection_pool = Pool()

        def get(self, key):
            raise TimeoutError("stale connection")

    monkeypatch.setattr(llm_state.StrictStore, "RETRY_SECONDS", 0.0)
    shared = llm_state.SharedStore(llm_state.RedisStore(Client()))
    with pytest.raises(llm_state.SharedStateUnavailable):
        shared.strict.get("x")
    assert Pool.disconnects == 1  # the next command opens a fresh connection instead of reusing a dead one
    assert shared.get("x") is None and Pool.disconnects == 2  # monitoring path: falls back, also drops the pool


def test_ticket_cleanup_that_failed_during_an_outage_is_retried(monkeypatch):
    monkeypatch.setattr(settings, "LLM_RESOURCE_REQUIRE_REDIS", "true")
    flaky = FlakyRedis()
    _strict_store(monkeypatch, flaky)
    flaky.inner.sadd("r:queue:tickets", "gone")
    flaky.inner.hset("r:queue:t:gone", {"owner": "res-test-g", "status": "queued", "heartbeat_at": 0})
    flaky.down = True
    assert request_queue._forget("gone", "res-test-g") is False
    assert request_queue.retry_forget() == 0
    flaky.down = False
    assert request_queue.retry_forget() == 1
    assert flaky.inner.smembers("r:queue:tickets") == [] and flaky.inner.hgetall("r:queue:t:gone") == {}
    assert request_queue.recover_orphans() == 0  # nothing left to be mistaken for an interrupted answer
