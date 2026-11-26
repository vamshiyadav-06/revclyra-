"""A follow-up in a chat whose previous answer was in scope is answered, even when the intent model is unavailable
(owner report 2026-11-26: "what do you mean by t codes?" was answered, then "hoo nice explain me breefly" and
"explain me in detail man" were refused). Also: the intent model's reply must not be eaten by hidden reasoning."""

from types import SimpleNamespace

from backend.app.api import messages as messages_api
from backend.app.services import llm_service as llm_module
from backend.app.services.llm_service import llm_service
from backend.app.services.sap_classifier import NON_SAP_REFUSAL_RESPONSE, sap_classifier

TCODE_CHAT = [
    {"id": "u1", "role": "user", "content": "hey what do you mean by t codes ?"},
    {"id": "a1", "role": "assistant",
     "content": "T-codes are short SAP transaction codes that quickly open specific screens or functions."},
]
# The same chat after the follow-up was wrongly refused: the refusal must not count as context.
TCODE_CHAT_AFTER_REFUSAL = TCODE_CHAT + [
    {"id": "u2", "role": "user", "content": "hoo nice explain me breefly"},
    {"id": "a2", "role": "assistant", "content": NON_SAP_REFUSAL_RESPONSE},
]


# ---- the rule-based fallback recognises transaction codes however they are written ---------------------------------

def test_transaction_code_spellings_are_sap():
    for question in ("hey what do you mean by t codes ?", "what are t-codes", "list the tcodes for billing",
                     "what is a T code", "which transaction codes are used?"):
        assert sap_classifier.classify(question)[0] is True, question


# ---- the rule-based fallback keeps the conversation's topic for a follow-up ----------------------------------------

def test_follow_ups_in_an_answered_chat_are_in_scope_without_a_model():
    for question in ("hoo nice explain me breefly", "explain me in detail man", "ok cool, give me some examples",
                     "can you explain it simply?", "elaborate please"):
        assert messages_api._sprint_route(question, TCODE_CHAT, [], {}) == "sprint", question


def test_a_follow_up_still_works_after_an_earlier_follow_up_was_refused():
    assert messages_api._sprint_route("explain me in detail man", TCODE_CHAT_AFTER_REFUSAL, [], {}) == "sprint"


def test_a_new_subject_in_an_answered_chat_is_not_answered_as_sap_without_a_model():
    # Refused, or (for a joke) the small-talk reply, which declines anything but SAP; never the SAP answer path.
    for question in ("What is the capital of France?", "Tell me a joke", "Who won the cricket match yesterday?"):
        assert messages_api._sprint_route(question, TCODE_CHAT, [], {}) in ("refusal", "conversational"), question
    assert messages_api._sprint_route("What is the capital of France?", TCODE_CHAT, [], {}) == "refusal"


def test_a_follow_up_with_no_answered_sap_context_is_refused():
    refused_chat = [{"role": "user", "content": "tell me a joke"},
                    {"role": "assistant", "content": NON_SAP_REFUSAL_RESPONSE}]
    assert messages_api._sprint_route("explain me in detail", refused_chat, [], {}) == "refusal"


def test_a_plain_thanks_in_an_answered_chat_stays_small_talk():
    for question in ("ok thanks", "thank you!", "nice"):
        assert messages_api._sprint_route(question, TCODE_CHAT, [], {}) != "sprint", question


def test_scholar_resolver_treats_a_request_for_more_as_a_follow_up():
    from backend.app.services.query_rewriter import query_rewriter
    for question in ("hoo nice explain me breefly", "ok cool, give me some examples", "explain me in detail man"):
        assert query_rewriter.is_follow_up_candidate(question, TCODE_CHAT)[0] is True, question
    for question in ("ok thanks", "What is the capital of France?", "Tell me a joke"):
        assert query_rewriter.is_follow_up_candidate(question, TCODE_CHAT)[0] is False, question


def test_scholar_fallback_uses_the_same_conversation_rule():
    allowed, _ = sap_classifier.classify_in_conversation("hoo nice explain me breefly", TCODE_CHAT)
    assert allowed is True
    allowed, _ = sap_classifier.classify_in_conversation("What is the capital of France?", TCODE_CHAT)
    assert allowed is False


# ---- the intent model's tokens go to the JSON, not to hidden reasoning ---------------------------------------------

def _capture_groq_call(monkeypatch):
    seen = {}

    class FakeCompletions:
        def create(self, **kwargs):
            seen.update(kwargs)
            message = SimpleNamespace(content='{"category": "sap_brim"}')
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    class FakeGroq:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    import groq
    monkeypatch.setattr(groq, "Groq", FakeGroq)
    monkeypatch.setattr(llm_service, "_provider_enabled", lambda provider: True)
    monkeypatch.setattr(llm_service, "_has_api_key", lambda provider: True)
    monkeypatch.setattr(llm_service, "_usable_slots", lambda provider, models: [SimpleNamespace(name="k", key="x")])
    monkeypatch.setattr(llm_service, "_prepare_external_prompts", lambda provider, model, prompt, purpose: (prompt, None))
    return seen


def test_the_intent_call_asks_gpt_oss_for_low_reasoning_and_leaves_room_for_the_json(monkeypatch):
    seen = _capture_groq_call(monkeypatch)
    monkeypatch.setattr(llm_module.settings, "INTENT_ANALYZER_MODEL", "openai/gpt-oss-20b")
    type(llm_service).analyze_question_intent(llm_service, "prompt")  # conftest stubs the instance attribute
    assert seen["reasoning_effort"] == "low"
    assert seen["max_tokens"] >= 1000


def test_a_model_without_reasoning_gets_no_reasoning_argument(monkeypatch):
    seen = _capture_groq_call(monkeypatch)
    model = next(m for m in llm_service.GROQ_MODELS if not m.startswith("openai/gpt-oss"))
    llm_service._fast_groq_reply("prompt", model, 5.0, 600, "test")
    assert "reasoning_effort" not in seen
