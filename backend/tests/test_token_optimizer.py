"""Token optimization engine (services/token_optimizer) through the real LLMService prompt builders and provider walk.

Providers are the fake SDKs of test_llm_routing (no network, no key). What is sent to a provider is captured at
_prepare_external_prompts, the last step before every provider call, so "the optimized payload" below is the
payload a provider would really receive. Scenarios follow the acceptance list (1-20) of the token optimizer task.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from backend.app.database import SessionLocal
from backend.app.models.llm_resources import LlmUsageEvent, TokenOptimizationEvent, TokenOptimizerSettings
from backend.app.services.llm_resources.accounting import accounting
from backend.app.services.llm_resources.manager import resource_manager
from backend.app.services.token_optimizer import analytics, budget, text_ops
from backend.app.services.token_optimizer import pipeline as pipeline_module
from backend.app.services.token_optimizer.cache import optimizer_cache
from backend.app.services.token_optimizer.config import DEFAULT_PROFILES, env_defaults, optimizer_config, validate_overrides
from backend.app.services.token_optimizer.tokenizer import tokenizers
from backend.tests.test_llm_resources import RateLimited, configure
from backend.tests.test_llm_routing import (GEMINI_KEY, GROQ_KEY, OR_KEY, Fakes, llm_module, service,
                                            tiers as _tiers)

tiers = _tiers

QUESTION = "How are billable items transferred from SAP Convergent Charging to Convergent Invoicing and which table stores them?"
RELEVANT = ("SAP Convergent Charging rates usage events with charge plans and sends the rated records to Convergent "
            "Invoicing as billable items. Billable items are stored in table DFKKBIX_BIT_IT and monitored with "
            "transaction FKKBIXBIT_MON. ")
FILLER = ("This chapter also describes the document history, the copyright notice, the typographic conventions and "
          "the list of figures used in this guide. ")


def passage(i, text=None, **extra):
    return {"evidence_id": f"E{i}", "chunk_text": text or (RELEVANT + FILLER * 8 + f" Section {i}."),
            "document_name": f"brim_guide_{i}.pdf", "page_number": i, "section": f"S{i}", **extra}


def long_history(turns, answer_text=None):
    history = []
    for i in range(turns):
        history.append({"role": "user", "content": f"Question {i}: how does the invoicing run {i} pick up billing documents?"})
        history.append({"role": "assistant", "content": answer_text or (
            f"Answer {i}: the invoicing run FKKINV_MON reads billing documents from DFKKINVBILL_H. " + FILLER * 10)})
    return history


@pytest.fixture(autouse=True)
def optimizer_state(monkeypatch):
    optimizer_config.set_for_tests({})
    optimizer_cache.clear()
    tokenizers.reset()
    tokenizers.disabled = False
    tokenizers.warm(wait=True)
    analytics.activate(None)
    analytics.set_conversation(None)
    yield
    optimizer_config.set_for_tests(None)
    tokenizers.disabled = False
    tokenizers.reset()
    analytics.activate(None)
    accounting.clear()
    db = SessionLocal()
    try:
        db.query(TokenOptimizationEvent).delete(synchronize_session=False)
        db.query(LlmUsageEvent).filter(LlmUsageEvent.optimization_id.isnot(None)).delete(synchronize_session=False)
        db.query(TokenOptimizerSettings).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


@pytest.fixture
def sent(tiers, monkeypatch):
    """Every (provider, model, user prompt, system prompt) handed to a provider call."""
    log = []

    def spy(provider, model, prompt, system):
        log.append((provider, model, prompt, system))
        return prompt, system

    monkeypatch.setattr(service, "_prepare_external_prompts", spy)
    return log


def mode(value, **more):
    optimizer_config.set_for_tests({"mode": value, **more})


def ask(question=QUESTION, evidence=None, history=None, summary=None, person=None, chat=None):
    meta = llm_module.GenerationResult()
    analytics.set_conversation(chat)
    if person is None:
        text = service.generate_answer(question, evidence or [], chat_history=history, summary=summary, result=meta)
    else:
        with resource_manager.scoped(person):
            text = service.generate_answer(question, evidence or [], chat_history=history, summary=summary, result=meta)
    return text, meta, analytics.current()


def stored_rows():
    accounting.flush()
    db = SessionLocal()
    try:
        return db.query(TokenOptimizationEvent).all(), db.query(LlmUsageEvent).filter(
            LlmUsageEvent.optimization_id.isnot(None)).all()
    finally:
        db.close()


def person(n):
    return SimpleNamespace(id=f"tok-test-user-{n}", is_admin=False)


# ------------------------------------------------------------------------------------------- 1, 2, 3 complexity
def test_1_2_3_questions_are_classified_without_an_llm_call(sent):
    assert budget.classify("What is SOM?") == "SIMPLE"
    assert budget.classify("How do I configure the dunning procedure for contract accounts in FI-CA?") == "MEDIUM"
    complex_q = ("Design an end-to-end SAP BRIM architecture integrating SOM, Convergent Charging and Convergent "
                 "Invoicing with FI-CA, and compare the replication options for billable items across S/4HANA systems.")
    assert budget.classify(complex_q) == "COMPLEX"
    assert budget.classify("Short", SimpleNamespace(answer_type="solution_design")) == "COMPLEX"
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    _, _, record = ask("What is SOM?", [passage(1)])
    assert record.complexity == "SIMPLE"
    assert len(Fakes.calls) == 1  # classification made no extra provider call


# ------------------------------------------------------------------------------------------- 4 long conversation
def test_4_fifty_plus_messages_keep_the_latest_six_and_summarize_the_rest(sent):
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    history = long_history(30)  # 60 messages
    summary = "\n".join(f"User: earlier decision {i}: we must use FKKINV_MON for invoicing" for i in range(40))
    _, meta, record = ask(evidence=[passage(1)], history=history, summary=summary, chat="chat-4")
    assert meta.available
    prompt = sent[0][2]
    assert prompt.count("Question 29:") >= 1 and "Question 3:" not in prompt.split("RECENT CONVERSATION CONTEXT")[-1]
    assert record.details["history"]["messages_kept"] <= 6
    assert record.applied and record.optimized_tokens < record.original_tokens
    assert QUESTION in prompt  # the current question is never removed
    assert record.details["sections"]["summary"]["optimized"] <= record.details["sections"]["summary"]["allocated"]


def test_history_keeps_the_last_exchange_and_removes_repeated_messages():
    count = lambda t: tokenizers.tokens(t)
    work = pipeline_module._Work(env_defaults(), count, analytics.OptimizationRecord())
    history = [{"role": "user", "content": "same question about FKKINV_MON?"},
               {"role": "assistant", "content": "same answer"}] * 4 + [
              {"role": "user", "content": "and the second one?"}, {"role": "assistant", "content": "It is DFKKINVDOC_H."}]
    kept, older, stats = pipeline_module.token_optimizer._optimize_history(history, "and the second one?", 5, work)
    assert kept[-1]["content"] == "It is DFKKINVDOC_H." and kept[-2]["content"] == "and the second one?"
    assert stats["duplicates_removed"] == 6


# ------------------------------------------------------------------------------------------- 5 large RAG
def test_5_large_rag_context_keeps_top_relevant_chunks_with_their_identifiers(sent):
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    evidence = [passage(i) for i in range(4)] + [
        passage(10 + i, text=f"Unrelated passage {i} about holiday calendars and printer settings. " * 30) for i in range(12)]
    _, _, record = ask(evidence=evidence)
    rag = record.details["rag"]
    assert rag["chunks_kept"] <= 5 + 0 and rag["chunks_original"] == 16
    assert record.details["sections"]["rag"]["optimized"] <= record.details["sections"]["rag"]["allocated"]
    prompt = sent[0][2]
    assert "DFKKBIX_BIT_IT" in prompt and "FKKBIXBIT_MON" in prompt
    assert "printer settings" not in prompt


# ------------------------------------------------------------------------------------------- 6 GitHub repository
def test_6_github_evidence_keeps_relevant_files_with_links_and_names(sent):
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    code = "```abap\nSELECT * FROM dfkkbix_bit_it INTO TABLE @DATA(items).\n```\n"
    evidence = [{"evidence_id": "E1", "source_type": "github_repo", "repo_url": "https://github.com/SAP-samples/brim",
                 "file_path": "src/zbit_transfer.abap", "commit_hash": "abc123",
                 "chunk_text": RELEVANT + code + FILLER * 6}] + [
        {"evidence_id": f"E{i}", "source_type": "github_repo", "repo_url": "https://github.com/SAP-samples/brim",
         "file_path": f"docs/unrelated_{i}.md", "commit_hash": "abc123",
         "chunk_text": f"Contributor guide {i}: code of conduct, issue labels and release notes. " * 20}
        for i in range(2, 14)]
    _, _, record = ask(evidence=evidence)
    prompt = sent[0][2]
    assert "src/zbit_transfer.abap" in prompt and "https://github.com/SAP-samples/brim" in prompt
    assert "SELECT * FROM dfkkbix_bit_it" in prompt  # code is kept whole
    assert record.details["rag"]["chunks_kept"] < 13


# ------------------------------------------------------------------------------------------- 7 concurrent users
def test_7_concurrent_users_get_isolated_records_and_summaries(sent, monkeypatch):
    configure(monkeypatch)
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}

    def run(n):
        summary = "\n".join(f"User: user {n} secret project {n} line {i}" for i in range(80))
        _, meta, record = ask(evidence=[passage(1)], summary=summary, person=person(n), chat=f"chat-{n}",
                              history=long_history(5))
        return n, meta, record

    with ThreadPoolExecutor(12) as pool:
        results = list(pool.map(run, range(24)))
    for n, meta, record in results:
        assert meta.available
        assert record.user_id == f"tok-test-user-{n}" and record.conversation_id == f"chat-{n}"
    for provider, model, prompt, _ in sent:  # no prompt carries another user's summary
        owners = {n for n in range(24) if f"user {n} secret project {n} " in prompt}
        assert len(owners) <= 1
    rows, calls = stored_rows()
    assert len(rows) == 24 and len({r.id for r in rows}) == 24
    assert len(calls) == 24 and {c.optimization_id for c in calls} == {r.id for r in rows}
    by_id = {r.id: r for r in rows}
    assert all(by_id[c.optimization_id].user_id == c.user_id for c in calls)  # attribution never crosses users


# ------------------------------------------------------------------------------------------- 8, 9 fallback
@pytest.mark.parametrize("failing", [[GROQ_KEY], [GROQ_KEY, GEMINI_KEY]], ids=["groq_to_gemini", "gemini_to_openrouter"])
def test_8_9_fallback_reuses_the_same_optimized_prompt(sent, monkeypatch, failing):
    configure(monkeypatch)
    Fakes.behaviour = {key: (lambda m: RateLimited()) for key in failing}
    Fakes.behaviour.update({k: (lambda m, k=k: f"answer from {k}") for k in (GROQ_KEY, GEMINI_KEY, OR_KEY) if k not in failing})
    _, meta, record = ask(evidence=[passage(i) for i in range(10)], history=long_history(12), person=person(1))
    assert meta.available
    expected = "gemini" if len(failing) == 1 else "openrouter"
    assert meta.provider == expected
    prompts = {prompt for _, _, prompt, _ in sent}
    assert len(prompts) == 1  # every provider/key/model got the very same optimized payload
    assert len({provider for provider, *_ in sent}) == len(failing) + 1
    rows, calls = stored_rows()
    assert len(rows) == 1 and rows[0].applied
    mine = [c for c in calls if c.optimization_id == record.id]
    assert {c.provider for c in mine} >= {"groq", expected}
    assert sum(1 for c in mine if c.status == "success") == 1
    assert any(c.status != "success" for c in mine)  # failed attempts are tracked separately


# ------------------------------------------------------------------------------------------- 10 system prompt
def test_10_large_system_prompt_only_loses_exact_duplicates():
    work = pipeline_module._Work(env_defaults(), tokenizers.tokens, analytics.OptimizationRecord())
    base = "\n".join(f"Rule {i}: always cite the evidence id for statement type {i}." for i in range(80))
    system = base + "\n\n\n\n" + base + "\nNever invent transaction codes."
    result = pipeline_module.token_optimizer._optimize_system_prompt(system, work)
    assert tokenizers.tokens(result) < tokenizers.tokens(system)
    for i in range(80):
        assert result.count(f"Rule {i}: always cite") == 1
    assert "Never invent transaction codes." in result
    real = llm_module.answer_system_prompt()
    assert pipeline_module.token_optimizer._optimize_system_prompt(real, work) == real  # no duplicates: unchanged


# ------------------------------------------------------------------------------------------- 11 duplicate retrieval
def test_11_duplicate_retrieval_results_are_sent_once(sent):
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    same = RELEVANT + FILLER * 5
    evidence = [passage(i, text=same) for i in range(6)] + [passage(9, text=RELEVANT + " Also DFKKBIX_BIP_IT is used.")]
    _, _, record = ask(evidence=evidence)
    assert record.details["rag"]["duplicates_removed"] >= 5
    prompt = sent[0][2]
    assert prompt.count("typographic conventions") <= 5  # once (the passage's own repeats), not six times
    assert "DFKKBIX_BIP_IT" in prompt  # a passage with a different identifier is not a duplicate
    assert not text_ops.is_duplicate("Table DFKKBIX_BIT_IT holds items.", "Table DFKKBIX_BIP_IT holds items.")


# ------------------------------------------------------------------------------------------- 12 budget exceeded
def test_12_budget_exceeded_keeps_the_question_and_instructions_within_a_strict_total(sent):
    mode("on", strict_total=True, profiles={"MEDIUM": {"total": 4000}, "COMPLEX": {"total": 4000},
                                            "SIMPLE": {"total": 4000}})
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    _, _, record = ask(evidence=[passage(i) for i in range(12)], history=long_history(20),
                       summary="\n".join(f"User: line {i}" for i in range(200)))
    alloc = record.details["allocation"]
    assert alloc["effective_total"] == 4000
    prompt = sent[0][2]
    assert QUESTION in prompt and "TASK:" in prompt  # mandatory parts survive
    if alloc["fixed"] + alloc["question"] <= 4000:
        assert record.optimized_tokens <= 4000 + 50  # chat-format slack of the rebuilt prompt
        assert record.budget_ok, (record.details["validation"], record.details["sections"], record.details["history"], record.details["allocation"])


def test_budget_allocation_lends_unused_room_and_never_pads():
    cfg = env_defaults()
    alloc = budget.allocate("MEDIUM", cfg, fixed=800, question=20, needs={"rag": 3000, "history": 100, "summary": 0})
    assert alloc.sections["history"] == 100 and alloc.sections["summary"] == 0  # no padding to the allocation
    assert alloc.sections["rag"] > DEFAULT_PROFILES["MEDIUM"]["rag"]  # 18: complex needs get the unused room
    assert sum(alloc.sections.values()) + 800 + 20 <= alloc.effective_total
    small = budget.allocate("SIMPLE", cfg, fixed=300, question=10, needs={"rag": 100, "history": 0, "summary": 0})
    assert small.sections["rag"] == 100  # 19: simple question gets only what it needs


def test_components_include_memory_totals():
    from backend.app.api.token_optimizer import _components

    row = SimpleNamespace(details=json.dumps({
        "sections": {
            "memory": {"original": 600, "optimized": 240, "allocated": 300},
            "rag": {"original": 1200, "optimized": 500, "allocated": 900},
        }
    }))
    components = _components([row])
    assert components["sections"]["memory"]["original"] == 600
    assert components["sections"]["memory"]["optimized"] == 240
    assert components["sections"]["memory"]["saved"] == 360


# ------------------------------------------------------------------------------------------- 13 missing tokenizer
def test_13_missing_tokenizer_falls_back_to_a_labelled_heuristic(sent):
    tokenizers.disabled = True
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    _, meta, record = ask(evidence=[passage(1)])
    assert meta.available and record.token_method == "heuristic"
    rows, _ = stored_rows()
    assert rows[0].token_method == "heuristic"


# ------------------------------------------------------------------------------------------- 14 provider mismatch
def test_14_provider_token_mismatch_is_reported_and_does_not_skew_calibration():
    assert tokenizers.count("hello world", "groq", "openai/gpt-oss-120b").method == "exact"
    approx = tokenizers.count("SAP BRIM billing " * 50, "gemini", "gemini-2.5-flash")
    assert approx.method == "approximate"
    assert tokenizers.observe("gemini", "gemini-2.5-flash", 1000, 5000) == 5.0
    assert tokenizers.mismatches() == {"gemini:gemini-2.5-flash": 1}
    assert tokenizers.calibration() == {}
    tokenizers.observe("gemini", "gemini-2.5-flash", 1000, 1100)
    assert 1.0 < tokenizers.calibration()["gemini:gemini-2.5-flash"] < 1.1
    again = tokenizers.count("SAP BRIM billing " * 50, "gemini", "gemini-2.5-flash")
    assert again.tokens > approx.tokens


# ------------------------------------------------------------------------------------------- 15 caching
def test_15_cached_results_are_reused_and_provider_cached_tokens_recorded(sent, monkeypatch):
    configure(monkeypatch)

    class CachingClient:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        def create(self, **kwargs):
            usage = SimpleNamespace(prompt_tokens=900, completion_tokens=30,
                                    prompt_tokens_details=SimpleNamespace(cached_tokens=512))
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="answer"),
                                                            finish_reason="stop")], usage=usage)

    import groq
    monkeypatch.setattr(groq, "Groq", CachingClient)
    summary = "\n".join(f"User: earlier question {i} about dunning levels" for i in range(120))
    evidence = [passage(i) for i in range(8)]
    ask(evidence=evidence, summary=summary, person=person(1), chat="chat-15")
    _, _, second = ask(evidence=evidence, summary=summary, person=person(1), chat="chat-15")
    assert second.details["cache"].get("summary_hit", 0) >= 1
    assert second.details["prefix_repeat"] is True
    _, calls = stored_rows()
    assert calls and all(c.cached_tokens == 512 and c.input_tokens == 900 for c in calls)  # cached stays in input
    # another conversation with the same text does not reuse chat-15's summary entry
    _, _, other = ask(evidence=evidence, summary=summary, person=person(2), chat="chat-other")
    assert other.details["cache"].get("summary_hit", 0) == 0


# ------------------------------------------------------------------------------------------- 16 summary failure
def test_16_summarization_failure_keeps_the_latest_summary_lines(sent, monkeypatch):
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}

    def broken(*args, **kwargs):
        raise RuntimeError("selection failed")

    monkeypatch.setattr(pipeline_module, "dedupe_segments", broken)
    summary = "\n".join(f"User: summary line {i:03d} about billing" for i in range(300))
    _, meta, record = ask(evidence=[passage(1)], summary=summary)
    assert meta.available
    assert record.details["summary"].get("fallback") is True
    prompt = sent[0][2]
    assert "summary line 299" in prompt and "summary line 000" not in prompt


# ------------------------------------------------------------------------------------------- 17 persistence
def test_17_analytics_survive_a_restart_and_feed_the_admin_api(sent, monkeypatch):
    configure(monkeypatch)
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    ask(evidence=[passage(i) for i in range(10)], history=long_history(15), person=person(1), chat="chat-17")
    accounting.flush()
    optimizer_cache.clear()  # "restart": nothing in process memory
    accounting.clear()
    client = _admin_client()
    body = client.get("/api/admin/llm/token-optimizer").json()
    summary = body["summary"]
    assert summary["requests"] == 1 and summary["applied"] == 1
    assert summary["estimated_saved_tokens"] > 0
    assert summary["actual_input_tokens"] == 100 and summary["calls_with_actual_usage"] == 1  # fake SDK usage
    assert summary["estimate_vs_actual"]["calls"] == 1
    providers = client.get("/api/admin/llm/token-optimizer/providers").json()["items"]
    assert providers[0]["provider"] == "groq" and providers[0]["actual_input_tokens"] == 100
    assert not any(secret in json.dumps(providers) for secret in (GROQ_KEY, GEMINI_KEY, OR_KEY))  # labels only
    users = client.get("/api/admin/llm/token-optimizer/users").json()["items"]
    assert users[0]["user_id"] == "tok-test-user-1"
    requests = client.get("/api/admin/llm/token-optimizer/requests").json()["items"]
    assert requests[0]["calls"][0]["tokens_estimated"] is False
    assert "DFKKBIX" not in json.dumps(body) + json.dumps(requests)  # no prompt text in analytics


# ------------------------------------------------------------------------------------------- 20 context window
def test_20_output_reserve_and_context_window_cap_the_input(sent):
    mode("on", output_reserve_tokens=2048)
    optimizer_config.set_for_tests({"mode": "on", "output_reserve_tokens": 2048})
    cfg = optimizer_config.current()
    cfg["context_windows"] = {"groq": 5000}
    alloc = budget.allocate("COMPLEX", cfg, fixed=1500, question=30, needs={"rag": 6000, "history": 0, "summary": 0},
                            window=budget.smallest_window(cfg, [("groq", "gq-a"), ("gemini", "gm-a")]))
    assert alloc.window_capped and alloc.effective_total == 5000 - 2048
    assert 1500 + 30 + sum(alloc.sections.values()) <= alloc.effective_total


# ------------------------------------------------------------------------------------------- modes, safety
def test_off_mode_sends_the_unchanged_prompt_and_records_nothing(sent):
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    evidence, history = [passage(i) for i in range(10)], long_history(15)
    mode("off")
    ask(evidence=evidence, history=history)
    off_prompt = sent[-1][2]
    assert analytics.current() is None
    mode("shadow")
    _, _, record = ask(evidence=evidence, history=history)
    assert sent[-1][2] == off_prompt  # shadow sends exactly what "off" sends
    assert record.mode == "shadow" and not record.applied and record.optimized_tokens < record.original_tokens
    mode("on")
    ask(evidence=evidence, history=history)
    assert len(sent[-1][2]) < len(off_prompt)


def test_rollout_percent_zero_measures_without_applying(sent):
    mode("on", rollout_percent=0)
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    _, _, record = ask(evidence=[passage(i) for i in range(10)])
    assert record.mode == "shadow" and not record.applied


def test_optimizer_error_sends_the_original_prompt(sent, monkeypatch):
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    monkeypatch.setattr(pipeline_module.TokenOptimizer, "_optimize_evidence",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    _, meta, record = ask(evidence=[passage(i) for i in range(6)])
    assert meta.available and record.reason == "optimizer_error" and not record.applied


def test_compression_validation_rejects_losing_question_identifiers():
    original = "Use table DFKKBIX_BIT_IT for items. " + FILLER * 5
    ok, _ = text_ops.validate_compression(original, FILLER, "Which table is DFKKBIX_BIT_IT?")
    assert not ok
    compressed = text_ops.compress(original, 30, tokenizers.tokens, "Which table is DFKKBIX_BIT_IT?")
    assert "DFKKBIX_BIT_IT" in compressed and tokenizers.tokens(compressed) < tokenizers.tokens(original)


def test_sprint_and_general_paths_are_optimized_too(sent):
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    service.generate_sprint_reply("What does FKKINV_MON do?", long_history(30),
                                  summary="\n".join(f"User: old {i}" for i in range(200)))
    record = analytics.current()
    assert record.path == "sprint" and record.applied and record.optimized_tokens < record.original_tokens
    assert "What does FKKINV_MON do?" in sent[-1][2]
    service.generate_general_reply("Tell me a fun fact about the moon", long_history(30))
    assert analytics.current().path == "general"


def test_streamed_answer_records_provider_usage_as_actual(sent, monkeypatch):
    configure(monkeypatch)

    class UsageStream:
        def __iter__(self):
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="streamed"), finish_reason=None)])
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=" answer"), finish_reason="stop")],
                                  x_groq=SimpleNamespace(usage=SimpleNamespace(prompt_tokens=777, completion_tokens=5)))

        def close(self):
            pass

    class StreamClient:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: UsageStream()))

    import groq
    monkeypatch.setattr(groq, "Groq", StreamClient)
    with resource_manager.scoped(person(3)):
        text = "".join(service.stream_sprint_reply("What is FKKINV_MON?", long_history(3)))
    assert "streamed answer" in text
    _, calls = stored_rows()
    assert len(calls) == 1 and calls[0].input_tokens == 777 and calls[0].tokens_estimated is False


# ------------------------------------------------------------------------------------------- admin settings API
def _admin_client():
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app.security.auth import get_current_admin_user
    app.dependency_overrides[get_current_admin_user] = lambda: SimpleNamespace(id="tok-test-admin", is_admin=True,
                                                                               email="admin@example.invalid")
    return TestClient(app)


def test_admin_settings_validate_and_switch_modes(monkeypatch):
    optimizer_config.set_for_tests(None)
    client = _admin_client()
    assert client.put("/api/admin/llm/token-optimizer/settings", json={"mode": "maybe"}).status_code == 422
    bad = {"profiles": {"SIMPLE": {"rag": 5000}}}
    assert client.put("/api/admin/llm/token-optimizer/settings", json=bad).status_code == 422
    good = client.put("/api/admin/llm/token-optimizer/settings",
                      json={"mode": "shadow", "rollout_percent": 25, "profiles": {"COMPLEX": {"total": 9000, "rag": 5000}}})
    assert good.status_code == 200
    effective = good.json()["effective"]
    assert effective["mode"] == "shadow" and effective["rollout_percent"] == 25
    assert effective["profiles"]["COMPLEX"]["rag"] == 5000
    assert client.get("/api/admin/llm/token-optimizer/settings").json()["overrides"]["mode"] == "shadow"
    assert validate_overrides({"rag_min_chunks": 6, "rag_max_chunks": 3})[1]


def test_admin_api_requires_an_admin():
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app.security.auth import get_current_admin_user
    app.dependency_overrides.pop(get_current_admin_user, None)
    assert TestClient(app).get("/api/admin/llm/token-optimizer").status_code in (401, 403)


def test_relevance_matches_word_forms_so_relevant_passages_are_not_dropped(sent):
    """Real-provider finding: "determinations" in the question did not match "determination" in the passages, the
    relevant passages fell below the relevance threshold and the optimized answer lost its evidence."""
    Fakes.behaviour = {GROQ_KEY: lambda m: "answer"}
    topics = ["travel status", "booking fee", "customer id", "agency", "currency code", "begin date", "end date", "price"]
    evidence = [passage(i, text=f"For the {topic} field, a determination is declared in the behavior definition and "
                                f"implemented in the behavior pool class; the {topic} validation checks it on save. "
                                f"Example {i}: the {topic} logic uses EML MODIFY ENTITIES IN LOCAL MODE.")
                for i, topic in enumerate(topics)]
    _, _, record = ask("How do validations and determinations work in a RAP business object?", evidence,
                       history=long_history(10))
    assert record.details["rag"]["below_threshold"] == 0
    assert record.details["rag"]["chunks_kept"] >= 5
    assert text_ops.terms("determinations validated") == text_ops.terms("determination validate")
