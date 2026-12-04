"""
Golden flag-off baseline for the RAG pipeline.

A fixed list of scenarios runs through process_query (and the final `done` event of stream_query for one of
them) with every behaviour-changing stage flag off. A stable projection of each result is compared with
fixtures/rag_flag_off_golden.json, so a later change can prove that with its flag off the pipeline still
behaves as it did when the golden was captured. Everything external (retrieval, rerank, LLM, web) is stubbed
by offline_rag, so no database or network is needed.

Re-capture on purpose only (the diff of the fixture is the review):

    UPDATE_RAG_GOLDEN=1 python -m pytest backend/tests/test_rag_flag_off_compat.py -q
"""

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from backend.app.config import settings
from backend.app.services.rag_service import rag_service
from backend.tests.offline_rag import DEFAULT_ANSWER, KB_ROWS, RAG_QUESTION, offline_rag

GOLDEN_PATH = Path(__file__).parent / "fixtures" / "rag_flag_off_golden.json"

# Projected into the golden. diagnostics, validation_audit, timings and ids are deliberately left out.
PROJECTED_KEYS = (
    "answer", "source_type", "verification_status", "grounding_score", "route",
    "follow_up_questions", "external_search_used",
)

SIMPLE_SAP_QUESTION = "What does FI-CA stand for?"
TWO_PART_QUESTION = (
    "Explain how Convergent Invoicing transfers invoicing documents to FI-CA; "
    "describe how the posting area is configured in Customizing."
)
NO_PASSAGE_QUESTION = "How do I configure the posting area for Convergent Invoicing to FI-CA step by step?"

# A draft that states things the passages never say; in reference mode it is delivered as written.
UNSUPPORTED_DRAFT = (
    "Run transaction ZQQ_FAKE_UNBLOCK and update table ZFAKE_POSTING directly to change the posting area [E1]. "
    "Convergent Invoicing transfers invoicing documents to FI-CA [E1]."
)

OFF_TOPIC_ROWS = [
    {
        "chunk_id": "chunk-off-1",
        "document_id": "doc-9",
        "document_name": "Office handbook.pdf",
        "source_type": "knowledge_base",
        "page_number": 2,
        "section": "Kitchen rota",
        "chunk_text": "The office kitchen is cleaned every Friday afternoon and the coffee machine is descaled monthly.",
        "snippet": "The office kitchen is cleaned every Friday afternoon.",
        "vector_score": 0.41,
        "bm25_score": 0.6,
        "score": 0.44,
    },
    {
        "chunk_id": "chunk-off-2",
        "document_id": "doc-9",
        "document_name": "Office handbook.pdf",
        "source_type": "knowledge_base",
        "page_number": 3,
        "section": "Parking",
        "chunk_text": "Visitor parking spaces must be booked at the front desk one day in advance.",
        "snippet": "Visitor parking spaces must be booked in advance.",
        "vector_score": 0.38,
        "bm25_score": 0.4,
        "score": 0.4,
    },
]

# The mandatory transaction publication guard also applies with optional stages
# disabled. The unsupported-reference golden explicitly records that security fix.
SIMPLE_SAP_DIRECT_REPLY = "FI-CA stands for Contract Accounts Receivable and Payable."

# name -> scenario. query / offline kwargs / settings overrides / whether the stream `done` event is also captured.
SCENARIOS = {
    "supported_answer": dict(query=RAG_QUESTION, offline={}, overrides={"REFERENCE_MODE_ENABLED": True}),
    "supported_answer_stream_done": dict(
        query=RAG_QUESTION, offline={}, overrides={"REFERENCE_MODE_ENABLED": True}, stream=True),
    "unsupported_answer_reference_mode": dict(
        query=RAG_QUESTION, offline={"answer": UNSUPPORTED_DRAFT, "repair": DEFAULT_ANSWER},
        overrides={"REFERENCE_MODE_ENABLED": True}),
    "unsupported_answer_strict_mode": dict(
        query=RAG_QUESTION, offline={"answer": UNSUPPORTED_DRAFT, "repair": DEFAULT_ANSWER},
        overrides={"REFERENCE_MODE_ENABLED": False}),
    "off_topic_passages": dict(
        query=RAG_QUESTION, offline={"rows": OFF_TOPIC_ROWS}, overrides={"REFERENCE_MODE_ENABLED": True}),
    "two_part_question": dict(
        query=TWO_PART_QUESTION, offline={}, overrides={"REFERENCE_MODE_ENABLED": True}),
    "simple_sap_fast_path_off": dict(
        query=SIMPLE_SAP_QUESTION, offline={},
        overrides={"REFERENCE_MODE_ENABLED": True, "SIMPLE_SAP_FAST_PATH_ENABLED": False}),
    "simple_sap_fast_path_on": dict(
        query=SIMPLE_SAP_QUESTION, offline={"answer": SIMPLE_SAP_DIRECT_REPLY},
        overrides={"REFERENCE_MODE_ENABLED": True, "SIMPLE_SAP_FAST_PATH_ENABLED": True}),
    "no_passages": dict(
        query=NO_PASSAGE_QUESTION, offline={"rows": []}, overrides={"REFERENCE_MODE_ENABLED": True}),
}


def _assert_stages_off():
    """The behaviour-changing stages must be off for the golden to mean 'today's behaviour'."""
    assert settings.THIN_EVIDENCE_POLICY_ENABLED is False
    assert settings.ADAPTIVE_RAG_ROUTER_ENABLED is False
    assert settings.CORRECTIVE_RETRIEVAL_ENABLED is False
    assert settings.EVIDENCE_QUALITY_ENABLED is False
    assert getattr(settings, "CONTEXT_PACKING_FOR_GENERATION_ENABLED", False) is False


def _project(payload):
    projected = {key: payload.get(key) for key in PROJECTED_KEYS}
    projected["citation_chunk_ids"] = [c.get("chunk_id") for c in (payload.get("citations") or [])]
    return projected


def _run(scenario):
    overrides = scenario["overrides"]
    patches = [patch.object(settings, name, value) for name, value in overrides.items()]
    for p in patches:
        p.start()
    try:
        _assert_stages_off()
        with offline_rag(**scenario["offline"]):
            if scenario.get("stream"):
                events = list(rag_service.stream_query(db=MagicMock(), query=scenario["query"]))
                assert events[-1]["type"] == "done"
                return _project(events[-1])
            return _project(rag_service.process_query(db=MagicMock(), query=scenario["query"]))
    finally:
        for p in reversed(patches):
            p.stop()


def _capture_all():
    return {name: _run(scenario) for name, scenario in SCENARIOS.items()}


def _load_golden():
    return json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))


def test_capture_mode_rewrites_golden_only_when_requested():
    """Without UPDATE_RAG_GOLDEN=1 this test is inert; with it, the fixture is rewritten from today's behaviour."""
    if os.environ.get("UPDATE_RAG_GOLDEN") != "1":
        pytest.skip("golden is only rewritten with UPDATE_RAG_GOLDEN=1")
    GOLDEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN_PATH.write_text(
        json.dumps(_capture_all(), indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def test_golden_covers_every_scenario():
    assert sorted(_load_golden()) == sorted(SCENARIOS)


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_flag_off_behaviour_matches_golden(name):
    assert _run(SCENARIOS[name]) == _load_golden()[name]


def test_stream_done_matches_process_query_for_the_supported_scenario():
    golden = _load_golden()
    assert golden["supported_answer"] == golden["supported_answer_stream_done"]


def test_supported_scenario_keeps_knowledge_base_citations():
    golden = _load_golden()["supported_answer"]
    assert golden["citation_chunk_ids"], "supported answer must cite retrieved chunks"
    assert set(golden["citation_chunk_ids"]) <= {row["chunk_id"] for row in KB_ROWS}
