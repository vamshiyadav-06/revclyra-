import pytest

from backend.app.config import settings
from backend.app.services import retrieval_thresholds as rt
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.readiness import embedding_settings_errors


@pytest.fixture
def profile_settings(monkeypatch):
    monkeypatch.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "bge_m3")
    monkeypatch.setattr(settings, "INTERNAL_EVIDENCE_THRESHOLD", 0.70)
    monkeypatch.setattr(settings, "DOCUMENT_MATCH_THRESHOLD", 0.70)
    monkeypatch.setattr(settings, "SIMILARITY_THRESHOLD", 0.60)
    return monkeypatch


def test_unset_means_global_values_unchanged(profile_settings):
    profile_settings.setattr(settings, "RAG_PROFILE_THRESHOLDS", "")
    assert rt.retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD") == 0.70
    assert rt.retrieval_threshold("DOCUMENT_MATCH_THRESHOLD") == 0.70
    assert rt.retrieval_threshold("SIMILARITY_THRESHOLD") == 0.60
    assert all(v["source"] == "global" for v in rt.effective_thresholds().values())


def test_override_applies_only_to_the_active_profile(profile_settings):
    profile_settings.setattr(settings, "RAG_PROFILE_THRESHOLDS", '{"bge_m3": {"INTERNAL_EVIDENCE_THRESHOLD": 0.74}}')
    assert rt.retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD") == 0.74
    assert rt.retrieval_threshold("DOCUMENT_MATCH_THRESHOLD") == 0.70  # not overridden
    assert evidence_selection_service.internal_threshold == 0.74
    eff = rt.effective_thresholds()["INTERNAL_EVIDENCE_THRESHOLD"]
    assert eff == {"effective": 0.74, "global": 0.70, "source": "profile:bge_m3"}

    profile_settings.setattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm")
    assert rt.retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD") == 0.70
    assert evidence_selection_service.internal_threshold == 0.70


def test_changed_setting_is_reparsed(profile_settings):
    profile_settings.setattr(settings, "RAG_PROFILE_THRESHOLDS", '{"bge_m3": {"SIMILARITY_THRESHOLD": 0.65}}')
    assert rt.retrieval_threshold("SIMILARITY_THRESHOLD") == 0.65
    profile_settings.setattr(settings, "RAG_PROFILE_THRESHOLDS", '{"bge_m3": {"SIMILARITY_THRESHOLD": 0.66}}')
    assert rt.retrieval_threshold("SIMILARITY_THRESHOLD") == 0.66


@pytest.mark.parametrize("raw, message", [
    ("{not json", "not valid JSON"),
    ('["bge_m3"]', "JSON object"),
    ('{"nope": {"SIMILARITY_THRESHOLD": 0.5}}', "unknown embedding profile"),
    ('{"bge_m3": 0.5}', "must be an object"),
    ('{"bge_m3": {"ANSWER_GROUNDING_THRESHOLD": 0.5}}', "only SIMILARITY_THRESHOLD"),
    ('{"bge_m3": {"SIMILARITY_THRESHOLD": 1.5}}', "between 0 and 1"),
    ('{"bge_m3": {"SIMILARITY_THRESHOLD": 0}}', "between 0 and 1"),
    ('{"bge_m3": {"SIMILARITY_THRESHOLD": true}}', "between 0 and 1"),
    ('{"bge_m3": {"SIMILARITY_THRESHOLD": "0.5"}}', "between 0 and 1"),
])
def test_invalid_configuration_is_refused_at_startup(profile_settings, raw, message):
    with pytest.raises(ValueError, match=message):
        rt.parse_profile_thresholds(raw)
    profile_settings.setattr(settings, "RAG_PROFILE_THRESHOLDS", raw)
    assert any(message in error for error in embedding_settings_errors())


def test_only_retrieval_thresholds_are_resolvable():
    with pytest.raises(KeyError):
        rt.retrieval_threshold("ANSWER_GROUNDING_THRESHOLD")
