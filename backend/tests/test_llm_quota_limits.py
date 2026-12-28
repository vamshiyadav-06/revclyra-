"""Provider and per-key quota limits (services/llm_resources): three states (limited / unlimited / not configured),
per-key limits enforced in the shared store on top of the provider's, the admin API that reports them with the live
use and what is left, and admin changes that persist in PostgreSQL.

No real provider limit is assumed anywhere: every value below is a test value. Provider calls go to the fake SDKs
of test_llm_routing. The two-worker test needs the throwaway Redis of test_llm_resources (LLM_TEST_REDIS_URL);
it is skipped when none answers.
"""

import contextvars
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.models.llm_resources import LlmResourceSettings
from backend.app.services.llm_resources import manager as manager_module
from backend.app.services.llm_resources.manager import resource_manager
from backend.app.services.llm_resources.policy import (UNLIMITED, ProviderRegistry, env_policy, registry,
                                                        validate_overrides)
from backend.tests.test_llm_resources import (_admin_client, _clear_redis, _instance, _test_redis, ask, calls,
                                              clean_tables, configure, user)  # noqa: F401  (fixture)
from backend.tests.test_llm_routing import GEMINI_KEY, GROQ_KEY, OR_KEY, Fakes, tiers as _tiers

tiers = _tiers

PROVIDER_KEYS = {"groq": GROQ_KEY, "gemini": GEMINI_KEY, "openrouter": OR_KEY}
SLOTS = ("", "#1", "#2", "#3")


@pytest.fixture(autouse=True)
def one_minute_window(monkeypatch):
    """Every counter in one minute window, so a test never straddles a minute boundary."""
    fixed = manager_module._minute()
    monkeypatch.setattr(manager_module, "_minute", lambda now_ts=None: fixed)


def four_keys_each(monkeypatch):
    """Every provider with its normal key and three fallback keys (fake values)."""
    secrets = []
    for provider in PROVIDER_KEYS:
        for number in (1, 2, 3):
            value = f"test-{provider}-key-fallback-{number:04d}"
            monkeypatch.setattr(settings, f"{provider.upper()}_API_KEY_FALLBACK_{number}", value)
            secrets.append(value)
    return secrets


# ------------------------------------------------------------------------------------------------ policy
def test_limits_have_three_states_and_none_is_assumed(monkeypatch):
    configure(monkeypatch, LLM_PROVIDER_LIMITS=json.dumps({"groq": {"rpm": 30, "tpm": "unlimited", "daily_tokens": 0}}))
    policy = registry.policy()
    assert policy.provider_limit_detail("groq", "rpm") == {"state": "limited", "value": 30, "source": "environment"}
    assert policy.provider_limit_detail("groq", "tpm") == {"state": "unlimited", "value": None, "source": "environment"}
    # 0 is the older spelling of "no limit": explicitly unlimited, not "not configured".
    assert policy.provider_limit_detail("groq", "daily_tokens")["state"] == "unlimited"
    assert policy.provider_limit_detail("groq", "max_concurrent") == {"state": "not_configured", "value": None,
                                                                      "source": None}
    for provider in ("gemini", "openrouter"):
        for name in ("max_concurrent", "rpm", "tpm", "daily_tokens"):
            assert policy.provider_limit_detail(provider, name)["state"] == "not_configured"
            assert policy.limit(provider, name) == 0  # nothing enforced, nothing invented
    # Only a number is enforced; unlimited and not configured both enforce nothing.
    assert (policy.limit("groq", "rpm"), policy.limit("groq", "tpm"), policy.limit("groq", "max_concurrent")) == (30, 0, 0)
    assert policy.key_limit("groq#1", "rpm") == 0 and policy.key_limit_detail("groq#1", "rpm")["state"] == "not_configured"


def test_invalid_environment_limits_are_ignored_not_guessed(monkeypatch):
    configure(monkeypatch, LLM_PROVIDER_LIMITS=json.dumps({"groq": {"rpm": "lots", "tpm": -5, "speed": 3, "daily_tokens": 900}}),
              LLM_KEY_LIMITS=json.dumps({"groq#9x": {"rpm": 1}, "gemini#2": {"tpm": 500}}))
    policy = registry.policy()
    assert policy.provider_limits == {"groq": {"daily_tokens": 900}}
    assert policy.key_limits == {"gemini#2": {"tpm": 500}}


def test_key_limit_overrides_are_validated():
    stored = validate_overrides({"provider_limits": {"groq": {"rpm": 30, "tpm": None, "daily_tokens": "Unlimited"}},
                                 "key_limits": {"groq": {"rpm": 10}, "groq#3": {"max_concurrent": 0}, "gemini#1": {"rpm": None}}})
    # null = not set by the administrator (inherits the environment); empty rows are not stored.
    assert stored["provider_limits"] == {"groq": {"rpm": 30, "daily_tokens": UNLIMITED}}
    assert stored["key_limits"] == {"groq": {"rpm": 10}, "groq#3": {"max_concurrent": UNLIMITED}}
    for bad in ({"key_limits": {"groq#0": {"rpm": 1}}}, {"key_limits": {"anthropic": {"rpm": 1}}},
                {"key_limits": {"groq#x": {"rpm": 1}}}, {"key_limits": {"groq": {"rpm": -1}}},
                {"key_limits": {"groq": {"rpm": 1.5}}}, {"key_limits": {"groq": {"rpm": True}}},
                {"key_limits": {"groq": {"rpm": "plenty"}}}, {"key_limits": {"groq": {"burst": 1}}},
                {"key_limits": {"groq": 5}}, {"key_limits": []}, {"provider_limits": {"groq": {"rpm": "x"}}}):
        with pytest.raises(ValueError):
            validate_overrides(bad)


def _store_overrides(overrides):
    db = SessionLocal()
    try:
        row = db.get(LlmResourceSettings, 1) or LlmResourceSettings(id=1, settings="{}")
        row.settings = json.dumps(overrides)
        db.merge(row)
        db.commit()
    finally:
        db.close()
    registry.invalidate()


def test_admin_values_replace_environment_values_field_by_field(monkeypatch):
    configure(monkeypatch, LLM_PROVIDER_LIMITS=json.dumps({"groq": {"rpm": 30, "tpm": 6000}}),
              LLM_KEY_LIMITS=json.dumps({"groq#1": {"rpm": 5}}))
    _store_overrides({"provider_limits": {"groq": {"tpm": "unlimited", "daily_tokens": 100000}},
                      "key_limits": {"groq#1": {"tpm": 2000}, "gemini#2": {"max_concurrent": 2}}})
    policy = registry.policy()
    assert policy.provider_limit_detail("groq", "rpm") == {"state": "limited", "value": 30, "source": "environment"}
    assert policy.provider_limit_detail("groq", "tpm") == {"state": "unlimited", "value": None, "source": "admin"}
    assert policy.provider_limit_detail("groq", "daily_tokens") == {"state": "limited", "value": 100000, "source": "admin"}
    assert policy.key_limit_detail("groq#1", "rpm") == {"state": "limited", "value": 5, "source": "environment"}
    assert policy.key_limit_detail("groq#1", "tpm") == {"state": "limited", "value": 2000, "source": "admin"}
    assert policy.key_limit("gemini#2", "max_concurrent") == 2
    assert env_policy().provider_limits == {"groq": {"rpm": 30, "tpm": 6000}}  # the environment is untouched


# ------------------------------------------------------------------------------------------------ enforcement
def test_key_limit_refuses_only_that_key_and_counts_every_key(monkeypatch):
    configure(monkeypatch, LLM_KEY_LIMITS=json.dumps({"groq": {"rpm": 2}}))
    with resource_manager.scoped(user(60)):
        scope = resource_manager.current_scope()
        granted = []
        for _ in range(3):
            granted.append(resource_manager.acquire_call("groq", "gq-a", 100))
            resource_manager.finish_call("groq", "gq-a", ok=True, slot_name="groq", input_tokens=60, output_tokens=40)
        assert granted == [True, True, False]
        assert scope.refusals["groq"] == "key_requests_per_minute" and resource_manager.slot_refused("groq")
        # The provider's other key has no limit of its own: still callable.
        assert resource_manager.acquire_call("groq#1", "gq-a", 100)
        resource_manager.finish_call("groq", "gq-a", ok=True, slot_name="groq#1", input_tokens=10, output_tokens=5)
        assert not resource_manager.slot_refused("groq#1")
    assert resource_manager.key_usage("groq") == {"in_flight": 0, "requests_this_minute": 2,
                                                  "tokens_this_minute": 200, "tokens_today": 200}
    assert resource_manager.key_usage("groq#1")["tokens_this_minute"] == 15  # actual use replaced the estimate
    assert resource_manager.group_usage("groq")["requests_this_minute"] == 3  # provider counter: every key


def test_key_token_and_concurrency_limits(monkeypatch):
    configure(monkeypatch, LLM_KEY_LIMITS=json.dumps({"gemini#2": {"max_concurrent": 1, "tpm": 1000, "daily_tokens": 1500}}))
    with resource_manager.scoped(user(61)):
        assert resource_manager.acquire_call("gemini#2", "gm-a", 600)
        assert resource_manager.current_scope().refusals == {}
        # A second call on another thread while the first is running: the key's concurrency is full.
        result = []
        context = contextvars.copy_context()  # the same request, another worker thread
        thread = threading.Thread(target=lambda: result.append(
            context.run(resource_manager.acquire_call, "gemini#2", "gm-a", 10)))
        thread.start()
        thread.join()
        assert result == [False] and resource_manager.current_scope().refusals["gemini"] == "key_concurrency"
        resource_manager.finish_call("gemini", "gm-a", ok=True, slot_name="gemini#2", input_tokens=500, output_tokens=200)
        assert not resource_manager.acquire_call("gemini#2", "gm-a", 400)  # 700 + 400 > 1000 this minute
        assert resource_manager.current_scope().refusals["gemini"] == "key_tokens_per_minute"
    assert resource_manager.refusal_retry_at("key_tokens_per_minute") is not None
    assert resource_manager.refusal_retry_at("key_concurrency") is not None
    assert resource_manager.refusal_retry_at("key_daily_tokens") is None


def test_router_moves_to_the_next_key_when_a_key_reaches_its_own_limit(tiers, monkeypatch):
    configure(monkeypatch, LLM_KEY_LIMITS=json.dumps({"groq": {"rpm": 1}}))
    monkeypatch.setattr(settings, "GROQ_API_KEY_FALLBACK_1", "test-groq-key-0002")
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer from key 1", "test-groq-key-0002": lambda m: "answer from key 2",
                       GEMINI_KEY: lambda m: "gemini answer", OR_KEY: lambda m: "openrouter answer"}
    first, meta1 = ask(user(62))
    second, meta2 = ask(user(63))
    assert "key 1" in first and meta1.provider == "groq"
    assert "key 2" in second and meta2.provider == "groq"  # same provider, next key: no needless fallback
    assert len(calls(GROQ_KEY)) == 1 and len(calls("test-groq-key-0002")) == 1 and calls(GEMINI_KEY) == []


def test_without_limits_routing_and_fallback_are_unchanged(tiers, monkeypatch):
    configure(monkeypatch)
    Fakes.behaviour = {GROQ_KEY: lambda m: "groq answer", GEMINI_KEY: lambda m: "x", OR_KEY: lambda m: "x"}
    for n in range(3):
        text, meta = ask(user(70 + n))
        assert meta.provider == "groq" and "groq answer" in text
    assert resource_manager.key_usage("groq")["requests_this_minute"] == 3  # use is still counted per key


# ------------------------------------------------------------------------------------------------ admin API
def test_overview_reports_configured_unconfigured_and_unlimited_for_all_twelve_keys(tiers, monkeypatch):
    secrets = four_keys_each(monkeypatch)
    configure(monkeypatch,
              LLM_PROVIDER_LIMITS=json.dumps({"groq": {"rpm": 30, "tpm": "unlimited"}, "gemini": {"daily_tokens": 50000}}),
              LLM_KEY_LIMITS=json.dumps({"groq#2": {"rpm": 7, "max_concurrent": "unlimited"},
                                         "openrouter#3": {"tpm": 900}, "gemini": {"daily_tokens": 20000}}))
    Fakes.behaviour = {GROQ_KEY: lambda m: "groq answer", GEMINI_KEY: lambda m: "x", OR_KEY: lambda m: "x"}
    ask(user(64))  # one real (fake-provider) call on groq key 1
    client = _admin_client(monkeypatch)
    body = client.get("/api/admin/llm/resources").json()
    providers = {p["provider"]: p for p in body["providers"]}
    assert set(providers) == {"groq", "gemini", "openrouter"}
    for provider, row in providers.items():
        assert [k["slot"] for k in row["keys"]] == [provider + suffix for suffix in SLOTS]
        assert [k["label"] for k in row["keys"]] == [f"{provider} key {n}" for n in (1, 2, 3, 4)]

    groq = providers["groq"]
    assert groq["limit_details"]["rpm"] == {"state": "limited", "value": 30, "source": "environment"}
    assert groq["limit_details"]["tpm"]["state"] == "unlimited"
    assert groq["limit_details"]["max_concurrent"]["state"] == "not_configured"
    assert groq["limits"]["rpm"] == 30 and groq["limits"]["tpm"] is None
    assert groq["quota_groups"][0]["remaining"]["rpm"] == 29  # 30 - the one call
    assert providers["openrouter"]["limit_details"]["rpm"]["state"] == "not_configured"

    keys = {k["slot"]: k for p in providers.values() for k in p["keys"]}
    assert keys["groq"]["usage"]["requests_this_minute"] == 1 and keys["groq"]["usage"]["tokens_this_minute"] > 0
    assert keys["groq"]["limits"]["rpm"]["state"] == "not_configured" and keys["groq"]["remaining"]["rpm"] is None
    assert keys["groq#2"]["limits"]["rpm"] == {"state": "limited", "value": 7, "source": "environment"}
    assert keys["groq#2"]["remaining"]["rpm"] == 7 and keys["groq#2"]["usage"]["requests_this_minute"] == 0
    assert keys["groq#2"]["limits"]["max_concurrent"]["state"] == "unlimited"
    assert keys["openrouter#3"]["remaining"]["tpm"] == 900
    assert keys["gemini"]["limits"]["daily_tokens"]["value"] == 20000
    unconfigured = [slot for slot, k in keys.items()
                    if all(d["state"] == "not_configured" for d in k["limits"].values())]
    assert sorted(unconfigured) == sorted(set(keys) - {"groq#2", "openrouter#3", "gemini"})

    text = json.dumps(body)
    for secret in [GROQ_KEY, GEMINI_KEY, OR_KEY, *secrets]:
        assert secret not in text


def test_admin_limit_updates_persist_across_a_restart(tiers, monkeypatch):
    four_keys_each(monkeypatch)
    configure(monkeypatch, LLM_PROVIDER_LIMITS=json.dumps({"groq": {"rpm": 30}}))
    client = _admin_client(monkeypatch)
    before = client.get("/api/admin/llm/resources/settings").json()
    assert before["admin_overrides"] == {"provider_limits": {}, "key_limits": {}}
    assert [s["slot"] for s in before["key_slots"]] == [p + s for p in ("groq", "gemini", "openrouter") for s in SLOTS]
    assert all(set(s) == {"slot", "label", "provider"} for s in before["key_slots"])  # never the key itself

    bad = client.put("/api/admin/llm/resources/settings", json={"key_limits": {"groq#7x": {"rpm": 1}}})
    assert bad.status_code == 422
    saved = client.put("/api/admin/llm/resources/settings", json={
        "provider_limits": {"groq": {"rpm": None, "tpm": 12000}, "gemini": {"max_concurrent": "unlimited"}},
        "key_limits": {"groq#1": {"rpm": 3}, "openrouter#2": {"daily_tokens": 0}},
    })
    assert saved.status_code == 200
    body = saved.json()
    assert body["admin_overrides"]["provider_limits"] == {"groq": {"tpm": 12000}, "gemini": {"max_concurrent": "unlimited"}}
    assert body["effective"]["provider_limits"]["groq"] == {"rpm": 30, "tpm": 12000}  # rpm still from the environment
    assert body["limit_sources"]["groq"] == {"rpm": "environment", "tpm": "admin"}
    assert body["effective"]["key_limits"] == {"groq#1": {"rpm": 3}, "openrouter#2": {"daily_tokens": "unlimited"}}

    # A restart: a new registry (new process) reads the stored overrides from PostgreSQL.
    fresh = ProviderRegistry().policy()
    assert fresh.limit("groq", "tpm") == 12000 and fresh.key_limit("groq#1", "rpm") == 3
    assert fresh.provider_limit_detail("gemini", "max_concurrent")["state"] == "unlimited"
    assert fresh.key_limit_detail("openrouter#2", "daily_tokens") == {"state": "unlimited", "value": None, "source": "admin"}
    overview = client.get("/api/admin/llm/resources").json()
    keys = {k["slot"]: k for p in overview["providers"] for k in p["keys"]}
    assert keys["groq#1"]["limits"]["rpm"] == {"state": "limited", "value": 3, "source": "admin"}

    # Clearing the overrides returns every limit to the environment (gemini back to "not configured").
    cleared = client.put("/api/admin/llm/resources/settings", json={}).json()
    assert cleared["admin_overrides"] == {"provider_limits": {}, "key_limits": {}}
    assert ProviderRegistry().policy().provider_limit_detail("gemini", "max_concurrent")["state"] == "not_configured"


# ------------------------------------------------------------------------------------------------ two workers
def test_two_backend_instances_share_one_key_limit(monkeypatch):
    url, client = _test_redis()
    _clear_redis(client)
    configure(monkeypatch, LLM_KEY_LIMITS=json.dumps({"groq#1": {"max_concurrent": 3, "rpm": 50}}), LLM_FAIR_SHARE=0.0)
    instances = [_instance(url), _instance(url)]
    try:
        barrier = threading.Barrier(40)

        def take(n):
            barrier.wait()
            return instances[n % 2].acquire_call("groq#1", "gq-a", 100)

        with ThreadPoolExecutor(40) as pool:
            granted = list(pool.map(take, range(40)))
        assert granted.count(True) == 3  # the key's concurrency, across both instances
        assert instances[0].key_usage("groq#1")["in_flight"] == 3
        # The provider itself has no limit configured: its other keys are not held back.
        assert instances[1].acquire_call("groq#2", "gq-a", 100)

        _clear_redis(client)
        barrier = threading.Barrier(80)

        def take_and_release(n):
            barrier.wait()
            manager = instances[n % 2]
            ok = manager.acquire_call("groq#1", "gq-a", 10)
            if ok:
                lease = manager._thread_leases(None).pop()
                manager._release(lease, 0)
            return ok

        configure(monkeypatch, LLM_KEY_LIMITS=json.dumps({"groq#1": {"rpm": 50}}), LLM_FAIR_SHARE=0.0)
        with ThreadPoolExecutor(80) as pool:
            granted = list(pool.map(take_and_release, range(80)))
        assert granted.count(True) == 50  # requests per minute of that key, counted once for both workers
        assert instances[1].key_usage("groq#1") == {"in_flight": 0, "requests_this_minute": 50,
                                                     "tokens_this_minute": 500, "tokens_today": 500}
    finally:
        _clear_redis(client)
