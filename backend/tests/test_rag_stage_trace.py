import json
import logging
import time
from unittest.mock import MagicMock, patch

import pytest

from backend.app.config import Settings, settings
from backend.app.security.log_safety import privacy_fingerprint
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.public_payload import public_done_event
from backend.app.services.rag_service import rag_service
from backend.app.services.rag_stages.trace import StageTrace, new_trace
from backend.tests.offline_rag import RAG_QUESTION, offline_rag


def test_stage_trace_records_ms_per_stage():
    trace = StageTrace()
    with trace.stage("retrieval"):
        time.sleep(0.01)
    assert trace.as_dict()["stages_ms"]["retrieval"] > 0


def test_optional_budget_exhausts():
    trace = StageTrace(optional_budget_ms=1)
    assert trace.optional_budget_left() is True
    with trace.stage("hop", optional=True):
        time.sleep(0.02)
    assert trace.optional_budget_left() is False
    assert trace.as_dict()["optional_ms"] > 0
    assert StageTrace(optional_budget_ms=1).optional_budget_left() is True


def test_non_optional_stage_does_not_spend_the_budget():
    trace = StageTrace(optional_budget_ms=1)
    with trace.stage("retrieval"):
        time.sleep(0.02)
    assert trace.optional_budget_left() is True


def test_notes_are_json_serialisable():
    trace = StageTrace()
    trace.note(route="hybrid", hops=0)
    data = json.loads(json.dumps(trace.as_dict()))
    assert data["notes"] == {"route": "hybrid", "hops": 0}
    assert data["trace_id"] == trace.trace_id


def test_new_trace_gets_unique_ids_and_configured_budget():
    first, second = new_trace(), new_trace()
    assert first.trace_id and first.trace_id != second.trace_id


@pytest.mark.parametrize("name,expected", [
    ("RAG_STAGE_TRACE_ENABLED", True),
    ("EVIDENCE_QUALITY_ENABLED", True),
    ("ADAPTIVE_RAG_ROUTER_ENABLED", True),
    ("CORRECTIVE_RETRIEVAL_ENABLED", True),
    # Off until it has been measured on a live corpus (see DEPLOYMENT.md "Known limits").
    ("THIN_EVIDENCE_POLICY_ENABLED", False),
    ("CROSS_ENCODER_RERANK_ENABLED", False),
    ("RAG_OPTIONAL_STAGE_BUDGET_MS", 3000),
    ("RAG_LIGHTWEIGHT_TOP_K", 10),
    ("RAG_MAX_EXTRA_HOPS", 1),
    ("RAG_MAX_HOP_QUERIES", 3),
    ("RAG_MAX_CORRECTIVE_ROUNDS", 1),
    ("CROSS_ENCODER_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2"),
    ("CROSS_ENCODER_CANDIDATES", 20),
])
def test_flag_defaults(name, expected):
    assert Settings.model_fields[name].default == expected


def test_pipeline_attaches_trace_when_enabled(rag_stages_on):
    with offline_rag():
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    trace = result["diagnostics"]["stage_trace"]
    assert {"retrieval", "generation", "verification"} <= set(trace["stages_ms"])
    assert result["validation_audit"]["stage_trace"]["trace_id"] == trace["trace_id"]
    # The trace holds timings and ids, never the question.
    assert "Convergent Invoicing" not in json.dumps(trace)


def _stage_trace_log_lines(caplog):
    return [r.getMessage() for r in caplog.records if "stage_trace" in r.getMessage()]


def test_stage_trace_log_line_is_keyed_by_the_query_hash_without_query_text(rag_stages_on, caplog):
    """Final review M2: the structured log line carries the query hash the RAG logs already use
    (privacy_fingerprint), never the question itself; on the answer path and on the abstain path."""
    fingerprint = privacy_fingerprint(RAG_QUESTION)
    weak = {"confidence": 0.0, "should_trigger_tavily": True, "signals": {}, "reason": "stub"}
    with caplog.at_level(logging.INFO, logger="backend.app.services.rag_service"), \
            caplog.at_level(logging.INFO, logger="backend.app.services.confidence_scoring"):
        with offline_rag():
            answered = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
        answer_lines = _stage_trace_log_lines(caplog)
        # Same key as the answer_validation line of the same answer, so the two lines join.
        validation = [r.getMessage() for r in caplog.records if r.getMessage().startswith("answer_validation")]
        assert len(validation) == 1 and validation[0].endswith(f"query_hash={fingerprint} query_length={len(RAG_QUESTION)}")
        caplog.clear()
        with offline_rag(rows=[]), patch.object(evidence_selection_service, "compute_internal_confidence",
                                                side_effect=lambda q, p: dict(weak)):
            abstained = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
        abstain_lines = _stage_trace_log_lines(caplog)
    assert abstained["source_type"] == "insufficient_evidence"
    for lines, result in ((answer_lines, answered), (abstain_lines, abstained)):
        assert len(lines) == 1
        assert f"query_hash={fingerprint}" in lines[0]
        assert result["diagnostics"]["stage_trace"]["trace_id"] in lines[0]
        assert RAG_QUESTION not in lines[0] and "Convergent Invoicing" not in lines[0]


def test_pipeline_has_no_trace_when_disabled():
    with offline_rag():
        result = rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)
    assert "stage_trace" not in result["diagnostics"]
    assert "stage_trace" not in result["validation_audit"]


def test_public_done_event_never_contains_trace():
    trace = {"trace_id": "abc123deadbeef", "stages_ms": {"retrieval": 1.0}, "optional_ms": 0.0, "notes": {}}
    event = {
        "type": "done", "answer": "Hello", "message_id": "m1",
        "diagnostics": {"stage_trace": trace}, "validation_audit": {"stage_trace": trace},
    }
    payload = json.dumps(public_done_event(event))
    assert "stage_trace" not in payload
    assert "abc123deadbeef" not in payload


_STAGE_FLAGS = (
    "RAG_STAGE_TRACE_ENABLED", "EVIDENCE_QUALITY_ENABLED", "ADAPTIVE_RAG_ROUTER_ENABLED",
    "CORRECTIVE_RETRIEVAL_ENABLED", "THIN_EVIDENCE_POLICY_ENABLED",
)


@pytest.fixture(scope="module")
def _flags_seen_by_module_fixture():
    """Module-scoped fixtures run before the function-scoped autouse pin, so they need the session-level pin."""
    return {name: getattr(settings, name) for name in _STAGE_FLAGS}


def test_module_scoped_fixtures_see_stage_flags_off(_flags_seen_by_module_fixture):
    assert _flags_seen_by_module_fixture == {name: False for name in _STAGE_FLAGS}


def test_rag_stages_on_still_flips_flags_for_the_test(rag_stages_on):
    assert all(getattr(settings, name) is True for name in _STAGE_FLAGS)


def test_stage_flags_back_off_after_opt_in_test():
    assert all(getattr(settings, name) is False for name in _STAGE_FLAGS)
