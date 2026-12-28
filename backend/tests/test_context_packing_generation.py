"""
Task 11 (AC3): context packing for generation, validated on the final context.

With CONTEXT_PACKING_FOR_GENERATION_ENABLED (default off) the evidence in the answer and repair prompts follows the
context packer's order, near-duplicate removal and token budget. The packed list goes through the same passage cap
and character cap ("..." truncation) as today, and that FINAL string is validated: every question part and block
type keeps a complete block, every [E#] label is its own passage's id with its own document label, and no label is
cut. Anything wrong (or a packer that is insufficient, empty, raises or returns something else) means today's
bounding of the unpacked evidence is used.
"""

import copy
import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.app.config import Settings, settings
from backend.app.schemas.grounded_generation import ContextPackingResult, PackedChunk
from backend.app.services.answer_style_router import AnswerPlan
from backend.app.services.context_packing_service import context_packing_service
from backend.app.services.data_redaction import redact_external_text
from backend.app.services.llm_service import SYSTEM_PROMPT, LLMService, llm_service
from backend.app.services.rag_service import RAGService, rag_service
from backend.tests import test_rag_flag_off_compat as golden
from backend.tests.offline_rag import offline_rag

FLAG = "CONTEXT_PACKING_FOR_GENERATION_ENABLED"
QUERY = "How does Convergent Invoicing post invoicing documents to FI-CA?"
PART_A = "Explain the invoicing run"
PART_B = "Describe the FI-CA posting"
SOLUTION_DESIGN = AnswerPlan(answer_type="solution_design", detail_level="detailed", max_sections=8)
BLOCK_ID = re.compile(r"^\[(E\d+) \|", re.M)


@pytest.fixture
def packing_on(monkeypatch):
    monkeypatch.setattr(settings, FLAG, True)
    yield


@pytest.fixture(autouse=True)
def _builder_without_token_optimizer():
    # These tests pin the prompt builder's own evidence packing and trimming; the token optimizer (which selects
    # and compresses the evidence before the builder runs) is covered by test_token_optimizer.py.
    from backend.app.services.token_optimizer.config import optimizer_config
    optimizer_config.set_for_tests({"mode": "off"})
    yield
    optimizer_config.set_for_tests(None)


@pytest.fixture(autouse=True)
def _no_answer_style_classifier(monkeypatch):
    # _format_guidance may route the question; never let it reach a classifier model.
    monkeypatch.setattr(settings, "ANSWER_STYLE_LLM_CLASSIFIER_ENABLED", False)
    yield


def _old_bounding(evidence, answer_plan=None, budget=None):
    """Today's _bounded_evidence_context, verbatim: the reference for flag-off output and for every fallback."""
    limit, max_context_len = budget or LLMService._evidence_budget(evidence, answer_plan)
    context = LLMService._format_evidence_context(evidence, limit=limit)
    if len(context) > max_context_len:
        context = context[:max_context_len] + "..."
    return context


def _kb(n, *, aspect=None, scope=None, text=None, chars=None, score=0.9, tier="official_sap", doc=None):
    body = text or f"Passage {n}: " + " ".join(f"term{n}x{i}" for i in range(14))
    if chars:
        body = ((body + " ") * (chars // (len(body) + 1) + 1))[:chars]
    row = {
        "chunk_id": f"chunk-{n}",
        "document_id": f"doc-{n}",
        "document_name": doc or f"Billing manual {n}.pdf",
        "provenance_tier": tier,
        "source_type": "knowledge_base",
        "page_number": n,
        "section": "Posting",
        "chunk_text": body,
        "snippet": body[:80],
        "score": score,
        "rerank_score": score,
    }
    if aspect:
        row["question_aspect"] = aspect
    if scope:
        row["restriction_scope"] = scope
    return row


def _web(n, aspect=None):
    row = {"source_type": "web", "url": f"https://help.sap.com/docs/page{n}", "title": f"Help page {n}",
           "domain": "help.sap.com", "snippet": f"Web snippet {n}.", "chunk_text": f"Web passage {n} about invoicing."}
    if aspect:
        row["question_aspect"] = aspect
    return row


def _gap(aspect):
    return {"source_type": "retrieval_gap", "question_aspect": aspect, "retrieval_gap": True,
            "chunk_text": "No relevant internal evidence was retrieved for this question part. "
                          "This is not evidence that the SAP functionality is unsupported."}


def _attached(n):
    return {"source_type": "attached_document", "document": f"upload-{n}.pdf", "page_number": 1, "page_count": 2,
            "chunk_text": f"Attached page {n} text about billing."}


def _github(n):
    return {"source_type": "github_repo", "repo_url": "https://github.com/example/brim", "file_path": f"src/f{n}.abap",
            "commit_hash": "abc123", "chunk_text": f"Code passage {n}."}


def _prepare(rows):
    """Copies and E1..En numbering exactly as the pipeline prepares evidence for generation."""
    return RAGService._prepare_evidence(rows)


def _by_chunk(evidence):
    return {p["chunk_id"]: p for p in evidence if p.get("chunk_id")}


def _stub_packer(monkeypatch, chunk_ids, insufficient=False):
    """The packer selects `chunk_ids` in that order; records (query, chunk ids it was given)."""
    calls = []

    def fake(query, retrieved_chunks, token_limit=None):
        calls.append((query, [c.get("chunk_id") for c in retrieved_chunks]))
        return ContextPackingResult(
            packed_chunks=[PackedChunk(chunk_id=cid, tier="official_sap", module="General", source="s", page=1, text="t")
                           for cid in chunk_ids],
            is_insufficient=insufficient,
        )

    monkeypatch.setattr(context_packing_service, "pack_context", fake)
    return calls


def _mixed_evidence():
    """Long passages for two parts and a block type, plus web and a retrieval gap: both caps cut it."""
    rows = [_kb(n, aspect=PART_A if n % 2 else PART_B, scope="posting_block" if n in (3, 4) else None, chars=1200)
            for n in range(1, 19)]
    return _prepare(rows[:5] + [_web(1, aspect=PART_A), _gap("Explain dunning")] + rows[5:])


def _reference_bounding(monkeypatch):
    monkeypatch.setattr(llm_service, "_bounded_evidence_context",
                        lambda evidence, answer_plan=None, query="": _old_bounding(evidence, answer_plan))


def _capture_completion(monkeypatch):
    captured = []

    def fake(prompt, system_prompt=None, regeneration_index=None):
        captured.append(prompt)
        return ""

    monkeypatch.setattr(llm_service, "generate_completion", fake)
    return captured


def _repair(evidence, answer_plan=None):
    llm_service.repair_answer(query=QUERY, candidate_answer="A candidate answer that failed verification. " * 3,
                              unsupported_claims=[], critical_unsupported_ids=[], evidence=evidence,
                              answer_plan=answer_plan)


# --------------------------------------------------------------------------------------------------------------
# Flag off: byte-identical
# --------------------------------------------------------------------------------------------------------------

def test_packing_flag_defaults_off_and_tests_start_with_it_off():
    assert Settings.model_fields[FLAG].default is False
    assert getattr(settings, FLAG) is False


def test_flag_off_returns_the_exact_old_context(monkeypatch):
    monkeypatch.setattr(context_packing_service, "pack_context", MagicMock(side_effect=AssertionError("packer ran")))
    monkeypatch.setattr(llm_service, "_pack_evidence", MagicMock(side_effect=AssertionError("packing ran")))
    evidence = _mixed_evidence()
    for plan in (None, SOLUTION_DESIGN):
        expected = _old_bounding(evidence, plan)
        assert expected.endswith("...")  # the character cap is exercised
        assert llm_service._bounded_evidence_context(evidence, plan) == expected
        assert llm_service._bounded_evidence_context(evidence, plan, query=QUERY) == expected

    # The answer prompt and the repair prompt that embed it are byte-identical to today's.
    prompts = [llm_service._build_answer_prompt(QUERY, evidence, "knowledge_base", None, plan)
               for plan in (None, SOLUTION_DESIGN)]
    repairs = _capture_completion(monkeypatch)
    for plan in (None, SOLUTION_DESIGN):
        _repair(evidence, plan)
    with monkeypatch.context() as m:
        _reference_bounding(m)
        assert prompts == [llm_service._build_answer_prompt(QUERY, evidence, "knowledge_base", None, plan)
                           for plan in (None, SOLUTION_DESIGN)]
        for plan in (None, SOLUTION_DESIGN):
            _repair(evidence, plan)
    assert len(repairs) == 4 and repairs[:2] == repairs[2:]


@pytest.mark.parametrize("name", sorted(golden.SCENARIOS))
def test_flag_off_golden_scenarios_keep_their_answers_and_prompts(name, monkeypatch):
    """The golden baseline's scenarios still project to the golden, and every prompt they generate is today's."""
    scenario = golden.SCENARIOS[name]
    monkeypatch.setattr(context_packing_service, "pack_context", MagicMock(side_effect=AssertionError("packer ran")))
    for key, value in scenario["overrides"].items():
        monkeypatch.setattr(settings, key, value)
    golden._assert_stages_off()
    with offline_rag(**scenario["offline"]):
        if scenario.get("stream"):
            payload = list(rag_service.stream_query(db=MagicMock(), query=scenario["query"]))[-1]
        else:
            payload = rag_service.process_query(db=MagicMock(), query=scenario["query"])
        generations = list(llm_service.generate_answer.call_args_list) + list(llm_service.stream_answer.call_args_list)
        repairs = list(llm_service.repair_answer.call_args_list)
    assert golden._project(payload) == golden._load_golden()[name]
    if name == "supported_answer":
        assert generations, "the supported scenario must build an answer prompt"

    def prompt_args(call):
        kwargs = call.kwargs
        return (call.args[0], call.args[1], kwargs.get("source_type", "knowledge_base"), kwargs.get("guidance"),
                kwargs.get("answer_plan")), dict(chat_history=kwargs.get("chat_history"),
                                                 historical_memory=kwargs.get("historical_memory"),
                                                 summary=kwargs.get("summary"))

    built = [llm_service._build_answer_prompt(*args, **kw) for args, kw in map(prompt_args, generations)]
    contexts = [llm_service._bounded_evidence_context(c.kwargs["evidence"], c.kwargs.get("answer_plan"),
                                                      query=c.kwargs["query"]) for c in repairs]
    with monkeypatch.context() as m:
        _reference_bounding(m)
        assert built == [llm_service._build_answer_prompt(*args, **kw) for args, kw in map(prompt_args, generations)]
    assert contexts == [_old_bounding(c.kwargs["evidence"], c.kwargs.get("answer_plan")) for c in repairs]


# --------------------------------------------------------------------------------------------------------------
# Flag on: caps, validation on the final string, fallbacks
# --------------------------------------------------------------------------------------------------------------

def test_the_passage_and_character_caps_apply_to_packed_output(monkeypatch, packing_on):
    # The real numbers, once: default 12 passages / 9,000 characters; solution design 16 / 12,000.
    assert LLMService._evidence_budget([_kb(1)], None) == (12, 9000)
    assert LLMService._evidence_budget([_kb(1)], SOLUTION_DESIGN) == (16, 12000)

    # Passage cap: 20 short passages, the packer reverses them.
    evidence = _prepare([_kb(n) for n in range(1, 21)])
    packed = list(reversed(evidence))
    _stub_packer(monkeypatch, [p["chunk_id"] for p in packed])
    for plan in (None, SOLUTION_DESIGN):
        limit, max_context_len = LLMService._evidence_budget(evidence, plan)
        context = llm_service._bounded_evidence_context(evidence, plan, query=QUERY)
        assert context == LLMService._format_evidence_context(packed, limit=limit)
        assert BLOCK_ID.findall(context) == [p["evidence_id"] for p in packed[:limit]]
        assert len(context) <= max_context_len

    # Character cap: 20 long passages, the packer reverses them; the cut falls inside a block's content.
    long_evidence = _prepare([_kb(n, chars=1200) for n in range(1, 21)])
    packed = list(reversed(long_evidence))
    _stub_packer(monkeypatch, [p["chunk_id"] for p in packed])
    for plan in (None, SOLUTION_DESIGN):
        limit, max_context_len = LLMService._evidence_budget(long_evidence, plan)
        full = LLMService._format_evidence_context(packed, limit=limit)
        assert len(full) > max_context_len
        context = llm_service._bounded_evidence_context(long_evidence, plan, query=QUERY)
        assert context == full[:max_context_len] + "..."
        assert len(context) == max_context_len + 3
        assert context != _old_bounding(long_evidence, plan)


def test_validation_runs_on_the_final_string_after_the_character_cap(monkeypatch, packing_on):
    rows = [_kb(n, aspect=PART_A, chars=1200) for n in range(1, 7)] + [_kb(7, aspect=PART_B, chars=1200)]
    evidence = _prepare([rows[6]] + rows[:6])  # today's order: part B first, so today's bounding keeps it whole
    by_chunk = _by_chunk(evidence)
    packed = [by_chunk[r["chunk_id"]] for r in rows]  # the packer puts part B's only passage 7th
    _stub_packer(monkeypatch, [p["chunk_id"] for p in packed])

    limit, max_context_len = LLMService._evidence_budget(evidence, None)
    full = LLMService._format_evidence_context(packed, limit=limit)
    cut = full[:max_context_len] + "..."
    part_b_block = LLMService._format_evidence_context([packed[-1]], limit=1)
    start = full.index(part_b_block)
    assert start < max_context_len < start + len(part_b_block)  # the character cap cuts part B's block...
    assert f"Evidence for question part: {PART_B}" in cut  # ...in its content, after its label
    assert llm_service._context_is_valid(full, evidence) is True  # before the cap the packed context is fine
    assert llm_service._context_is_valid(cut, evidence) is False  # the final string is not

    context = llm_service._bounded_evidence_context(evidence, None, query=QUERY)
    assert context == _old_bounding(evidence)
    assert part_b_block in context


def test_a_question_part_lost_to_the_passage_cap_falls_back(monkeypatch, packing_on):
    rows = [_kb(n, aspect=PART_A) for n in range(1, 13)] + [_kb(13, aspect=PART_B)]
    evidence = _prepare([rows[12]] + rows[:12])
    by_chunk = _by_chunk(evidence)
    packed_ids = [r["chunk_id"] for r in rows]  # part B 13th: past the 12-passage cap
    _stub_packer(monkeypatch, packed_ids)

    packed = llm_service._pack_evidence(QUERY, evidence)
    assert packed == [by_chunk[cid] for cid in packed_ids]  # packing kept it; the passage cap drops it
    assert PART_B not in LLMService._format_evidence_context(packed, limit=12)
    context = llm_service._bounded_evidence_context(evidence, None, query=QUERY)
    assert context == _old_bounding(evidence)
    assert f"Evidence for question part: {PART_B}" in context


def test_a_restriction_scope_lost_to_the_passage_cap_falls_back(monkeypatch, packing_on):
    rows = [_kb(n) for n in range(1, 13)] + [_kb(13, scope="posting_block")]
    evidence = _prepare([rows[12]] + rows[:12])
    _stub_packer(monkeypatch, [r["chunk_id"] for r in rows])

    assert "posting_block" not in LLMService._format_evidence_context(
        llm_service._pack_evidence(QUERY, evidence), limit=12)
    context = llm_service._bounded_evidence_context(evidence, None, query=QUERY)
    assert context == _old_bounding(evidence)
    assert "retrieved for block type: posting_block" in context


def test_a_question_part_the_packer_drops_falls_back(packing_on):
    """The real packer removes a near-duplicate; when that copy was a part's only passage, the part would vanish."""
    shared = ("Convergent Invoicing transfers invoicing documents to contract accounting where the posting area "
              "determines the accounts used for each posting of the billing run.")
    evidence = _prepare([
        _kb(1, aspect=PART_A, text=shared, tier="official_sap", score=0.9),
        _kb(2, aspect=PART_B, text=shared, tier="self_authored", score=0.95, doc="Team notes.pdf"),
        _kb(3, aspect=PART_A, score=0.8),
    ])
    packed = llm_service._pack_evidence(QUERY, evidence)
    assert packed is not None and not any(p is evidence[1] for p in packed)
    context = llm_service._bounded_evidence_context(evidence, None, query=QUERY)
    assert context == _old_bounding(evidence)
    assert "Team notes.pdf" in context


def test_evidence_ids_and_labels_are_preserved(monkeypatch, packing_on):
    evidence = _prepare([_kb(n, aspect=PART_A if n < 4 else PART_B, doc=f"Manual {n}.pdf") for n in range(1, 6)])
    ids_before = [p["evidence_id"] for p in evidence]
    order = [evidence[i]["chunk_id"] for i in (3, 0, 4, 2, 1)]
    _stub_packer(monkeypatch, order)

    packed = llm_service._pack_evidence(QUERY, evidence)
    assert [p["chunk_id"] for p in packed] == order
    assert all(any(p is e for e in evidence) for p in packed)  # the original dicts, never copies
    context = llm_service._bounded_evidence_context(evidence, None, query=QUERY)
    labels = re.findall(r"^\[(E\d+) \| .*?Document: ([^|]+?) \|", context, re.M)
    assert labels == [(p["evidence_id"], p["document_name"]) for p in packed]
    assert context != _old_bounding(evidence)
    assert [p["evidence_id"] for p in evidence] == ids_before


def test_a_label_cut_by_truncation_or_a_foreign_evidence_id_falls_back(monkeypatch, packing_on):
    evidence = _prepare([_kb(n) for n in range(1, 6)])
    packed = list(reversed(evidence))
    _stub_packer(monkeypatch, [p["chunk_id"] for p in packed])
    full = LLMService._format_evidence_context(packed, limit=12)
    second = LLMService._format_evidence_context([packed[1]], limit=1)
    start = full.index(second)
    in_label, in_content = start + 6, start + len(second) - 40

    # Direct: a cut inside a label is invalid; a cut inside the content, after a whole label, is not.
    assert llm_service._context_is_valid(full[:in_label] + "...", evidence) is False
    assert llm_service._context_is_valid(full[:in_content] + "...", evidence) is True

    with monkeypatch.context() as m:
        m.setattr(llm_service, "_evidence_budget", lambda ev, plan=None: (12, in_label))
        context = llm_service._bounded_evidence_context(evidence, None, query=QUERY)
        assert context == _old_bounding(evidence, budget=(12, in_label))
        assert context.startswith(f"[{evidence[0]['evidence_id']} |")
        m.setattr(llm_service, "_evidence_budget", lambda ev, plan=None: (12, in_content))
        assert llm_service._bounded_evidence_context(evidence, None, query=QUERY) == full[:in_content] + "..."

    # A foreign id, another passage's id, or this id with another passage's document label: all fall back.
    foreign = dict(evidence[0], evidence_id="E99")
    borrowed = dict(evidence[0], evidence_id=evidence[1]["evidence_id"])
    swapped = dict(evidence[0], document_name=evidence[1]["document_name"])
    for bad, rest in ((foreign, evidence[1:]), (borrowed, evidence[2:]), (swapped, evidence[1:])):
        selection = [bad] + list(rest)
        assert llm_service._context_is_valid(LLMService._format_evidence_context(selection), evidence) is False
        monkeypatch.setattr(llm_service, "_pack_evidence", lambda q, ev, selection=selection: selection)
        assert llm_service._bounded_evidence_context(evidence, None, query=QUERY) == _old_bounding(evidence)


def test_insufficient_packer_result_falls_back(monkeypatch, packing_on):
    # Real packer: the top score is below RETRIEVAL_CALIBRATED_THRESHOLD.
    weak = _prepare([_kb(n, score=0.2) for n in range(1, 4)])
    assert context_packing_service.pack_context(QUERY, [dict(p) for p in weak]).is_insufficient
    assert llm_service._pack_evidence(QUERY, weak) is None
    assert llm_service._bounded_evidence_context(weak, None, query=QUERY) == _old_bounding(weak)

    evidence = _prepare([_kb(n) for n in range(1, 4)])
    reversed_ids = [p["chunk_id"] for p in reversed(evidence)]
    _stub_packer(monkeypatch, reversed_ids, insufficient=True)  # insufficient, although it selected passages
    assert llm_service._pack_evidence(QUERY, evidence) is None
    assert llm_service._bounded_evidence_context(evidence, None, query=QUERY) == _old_bounding(evidence)

    _stub_packer(monkeypatch, [])  # sufficient but empty selection
    assert llm_service._pack_evidence(QUERY, evidence) is None
    assert llm_service._bounded_evidence_context(evidence, None, query=QUERY) == _old_bounding(evidence)

    calls = _stub_packer(monkeypatch, reversed_ids)  # nothing from the knowledge base to pack
    web_only = _prepare([_web(1), _web(2)])
    assert llm_service._pack_evidence(QUERY, web_only) is None
    assert calls == []
    assert llm_service._bounded_evidence_context(web_only, None, query=QUERY) == _old_bounding(web_only)


def test_packer_exception_falls_back_without_propagating(monkeypatch, packing_on, caplog):
    evidence = _prepare([_kb(n) for n in range(1, 4)])
    monkeypatch.setattr(context_packing_service, "pack_context", MagicMock(side_effect=RuntimeError(f"boom {QUERY}")))
    assert llm_service._pack_evidence(QUERY, evidence) is None
    assert llm_service._bounded_evidence_context(evidence, None, query=QUERY) == _old_bounding(evidence)
    assert QUERY not in caplog.text  # no question text in the log

    # Packing never breaks generation, whatever step fails.
    _stub_packer(monkeypatch, [p["chunk_id"] for p in reversed(evidence)])
    monkeypatch.setattr(llm_service, "_context_is_valid", MagicMock(side_effect=RuntimeError("validator")))
    assert llm_service._bounded_evidence_context(evidence, None, query=QUERY) == _old_bounding(evidence)


def test_non_original_item_falls_back(monkeypatch, packing_on):
    evidence = _prepare([_kb(n) for n in range(1, 4)])

    _stub_packer(monkeypatch, ["chunk-3", "chunk-unknown"])  # a chunk id that is none of the passages
    assert llm_service._pack_evidence(QUERY, evidence) is None
    assert llm_service._bounded_evidence_context(evidence, None, query=QUERY) == _old_bounding(evidence)

    def returning(select):
        return lambda query, chunks, token_limit=None: SimpleNamespace(is_insufficient=False,
                                                                       packed_chunks=select(chunks))

    monkeypatch.setattr(context_packing_service, "pack_context", returning(lambda chunks: [dict(chunks[1])]))
    assert llm_service._pack_evidence(QUERY, evidence) is None  # a new dict, not one it was given
    assert llm_service._bounded_evidence_context(evidence, None, query=QUERY) == _old_bounding(evidence)

    monkeypatch.setattr(context_packing_service, "pack_context", returning(lambda chunks: list(reversed(chunks))))
    packed = llm_service._pack_evidence(QUERY, evidence)  # the dicts it was given map back to the originals
    assert [id(p) for p in packed] == [id(p) for p in reversed(evidence)]

    ambiguous = _prepare([_kb(1), dict(_kb(2), chunk_id="chunk-1")])  # two passages share a chunk id
    _stub_packer(monkeypatch, ["chunk-1"])
    assert llm_service._pack_evidence(QUERY, ambiguous) is None


def test_attached_web_github_and_gap_items_keep_their_original_order_first(monkeypatch, packing_on):
    evidence = _prepare([
        _kb(1, aspect=PART_A), _web(1, aspect=PART_A), _kb(2, aspect=PART_A), _gap(PART_B), _attached(1),
        _kb(3, aspect=PART_A), _github(1),
    ])
    by_chunk = _by_chunk(evidence)
    calls = _stub_packer(monkeypatch, ["chunk-3", "chunk-1", "chunk-2"])

    packed = llm_service._pack_evidence(QUERY, evidence)
    expected = [evidence[i] for i in (1, 3, 4, 6)] + [by_chunk[c] for c in ("chunk-3", "chunk-1", "chunk-2")]
    assert [id(p) for p in packed] == [id(p) for p in expected]
    assert calls == [(QUERY, ["chunk-1", "chunk-2", "chunk-3"])]  # only knowledge-base passages are packed

    context = llm_service._bounded_evidence_context(evidence, None, query=QUERY)
    assert context == LLMService._format_evidence_context(expected, limit=12)
    def kind(header):
        return next(m for m in ("RETRIEVAL LIMITATION", "Attached Document:", "Web:", "GitHub:", "Document:")
                    if m in header)

    headers = [line for line in context.split("\n") if line.startswith("[")]
    assert [kind(h) for h in headers] == [
        "Web:", "RETRIEVAL LIMITATION", "Attached Document:", "GitHub:", "Document:", "Document:", "Document:"]


def test_untagged_near_duplicate_is_removed_and_the_higher_tier_copy_kept(packing_on):
    shared = ("Convergent Invoicing transfers invoicing documents to contract accounting where the posting area "
              "determines the accounts used for each posting of the billing run.")
    evidence = _prepare([
        _kb(1, text=shared, tier="self_authored", score=0.95, doc="Team notes.pdf"),
        _kb(2, text="Dunning levels escalate overdue open items through notices, charges and final collection.",
            score=0.9),
        _kb(3, text=shared, tier="official_sap", score=0.8, doc="SAP CI1.pdf"),
    ])  # no question part or block type on any passage
    packed = llm_service._pack_evidence(QUERY, evidence)
    assert len(packed) == 2 and {id(p) for p in packed} == {id(evidence[1]), id(evidence[2])}

    context = llm_service._bounded_evidence_context(evidence, None, query=QUERY)
    assert context == LLMService._format_evidence_context(packed, limit=12)
    assert "Team notes.pdf" not in context
    assert f"[{evidence[2]['evidence_id']} | Document: SAP CI1.pdf |" in context


def test_the_input_list_and_dicts_are_not_mutated(monkeypatch, packing_on):
    shared = ("Convergent Invoicing transfers invoicing documents to contract accounting where the posting area "
              "determines the accounts used for each posting of the billing run.")
    evidence = _prepare([
        _kb(1, aspect=PART_A, text=shared, tier="self_authored", score=0.95),
        _kb(2, aspect=PART_A, text=shared), _web(1, aspect=PART_A), _gap(PART_B), _kb(3, scope="posting_block"),
    ])
    snapshot, ids = copy.deepcopy(evidence), [id(p) for p in evidence]
    as_list = evidence

    llm_service._pack_evidence(QUERY, evidence)
    llm_service._bounded_evidence_context(evidence, None, query=QUERY)
    llm_service._context_is_valid(LLMService._format_evidence_context(evidence), evidence)
    assert evidence is as_list and evidence == snapshot and [id(p) for p in evidence] == ids

    def mutating(query, chunks, token_limit=None):  # a packer that edits what it receives cannot reach the inputs
        for chunk in chunks:
            chunk["chunk_text"] = "changed"
        chunks.reverse()
        return SimpleNamespace(is_insufficient=False, packed_chunks=list(chunks))

    monkeypatch.setattr(context_packing_service, "pack_context", mutating)
    llm_service._bounded_evidence_context(evidence, None, query=QUERY)
    assert evidence == snapshot and [id(p) for p in evidence] == ids


def test_context_is_valid_accepts_only_whole_evidence_blocks():
    evidence = _prepare([_kb(1, aspect=PART_A), _kb(2, aspect=PART_A, scope="posting_block"), _gap(PART_B),
                         _web(1, aspect=PART_A)])
    full = LLMService._format_evidence_context(evidence)
    assert llm_service._context_is_valid(full, evidence) is True
    assert llm_service._context_is_valid(full + "\n" + "...", evidence) is True  # cut inside a separator
    assert llm_service._context_is_valid("", evidence) is False
    assert llm_service._context_is_valid("Some text the formatter never wrote.", evidence) is False
    stranger = _prepare([_kb(1), _kb(7)])[1]
    assert llm_service._context_is_valid(full + "\n\n" + LLMService._format_evidence_context([stranger]),
                                         evidence) is False
    without_gap = [p for p in evidence if p.get("source_type") != "retrieval_gap"]
    assert llm_service._context_is_valid(LLMService._format_evidence_context(without_gap), evidence) is False
    without_scope = [p for p in evidence if not p.get("restriction_scope")]
    assert llm_service._context_is_valid(LLMService._format_evidence_context(without_scope), evidence) is False


def test_answer_and_repair_prompts_use_the_validated_packed_context(monkeypatch, packing_on):
    evidence = _prepare([_kb(n) for n in range(1, 6)])
    calls = _stub_packer(monkeypatch, [p["chunk_id"] for p in reversed(evidence)])
    packed_context = LLMService._format_evidence_context(list(reversed(evidence)), limit=12)
    assert packed_context != _old_bounding(evidence)

    prompt = llm_service._build_answer_prompt(QUERY, evidence, "knowledge_base", None, None)
    assert packed_context in prompt and calls[-1][0] == QUERY

    repairs = _capture_completion(monkeypatch)
    _repair(evidence)
    assert packed_context in repairs[-1] and calls[-1][0] == QUERY


# --------------------------------------------------------------------------------------------------------------
# Fix round 1: no trim after validation may cut a packed context (AC3 "final context sent to the model")
# --------------------------------------------------------------------------------------------------------------

STRICT_EVIDENCE_HEADER = "RETRIEVED EVIDENCE (each block starts with its evidence ID):\n"


def _evidence_section(prompt):
    """The evidence context exactly as placed in a strict-mode answer prompt."""
    return prompt.split(STRICT_EVIDENCE_HEADER, 1)[1].split("\n\nQUESTION TO ANSWER NOW:", 1)[0]


def _answer_prompt(monkeypatch, evidence, flag, **kwargs):
    monkeypatch.setattr(settings, FLAG, flag)
    return llm_service._build_answer_prompt(QUERY, evidence, "knowledge_base", None, None, **kwargs)


def _trim_case(monkeypatch):
    """Today's order keeps part B's short block first and ends on a long part-A block; the packer moves part B's
    short block to the end, where a tail trim of the context cuts into its label."""
    monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", False)
    rows_a = [_kb(n, aspect=PART_A, chars=1200) for n in range(1, 5)]
    row_b = _kb(5, aspect=PART_B)
    evidence = _prepare([row_b] + rows_a)
    by_chunk = _by_chunk(evidence)
    packed = [by_chunk[r["chunk_id"]] for r in rows_a + [row_b]]
    _stub_packer(monkeypatch, [p["chunk_id"] for p in packed])
    return evidence, packed


def test_a_packed_context_the_prompt_budget_trim_would_cut_falls_back_to_the_unpacked_bounding(monkeypatch):
    evidence, packed = _trim_case(monkeypatch)
    untrimmed = _answer_prompt(monkeypatch, evidence, False)
    # A budget 150 characters short: the prompt builder cuts excess + 100 = 250 characters off the context's end.
    monkeypatch.setattr(settings, "MAX_PROMPT_CHARS", len(SYSTEM_PROMPT) + len(untrimmed) - 150)
    flag_off = _answer_prompt(monkeypatch, evidence, False)
    flag_on = _answer_prompt(monkeypatch, evidence, True)

    assert flag_on == flag_off  # the unpacked bounding, trimmed exactly as today
    section = _evidence_section(flag_on)
    assert len(section) == len(_old_bounding(evidence)) - 250
    assert llm_service._context_is_valid(section + "...", evidence) is True  # no cut label, every part's block whole
    # What packing alone would have sent: valid before the trim, a cut part-B label after it.
    packed_context = LLMService._format_evidence_context(packed, limit=12)
    assert llm_service._context_is_valid(packed_context, evidence) is True
    assert llm_service._context_is_valid(packed_context[:-250] + "...", evidence) is False
    assert packed_context[:-250] not in flag_on


def test_a_packed_context_the_provider_trim_would_cut_falls_back_to_the_unpacked_bounding(monkeypatch):
    """_prepare_external_prompts redacts (a 10-digit number grows to [REDACTED_SAP_ACCOUNT]) and then cuts the
    middle of a prompt over MAX_PROMPT_CHARS: a prompt that fits the builder's budget can still be cut there."""
    monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", False)
    rows = [_kb(n, aspect=PART_A, text=f"Billing document 12345678{n:02d} posts open items in run {n}.")
            for n in range(1, 6)]
    evidence = _prepare(rows)
    _stub_packer(monkeypatch, [r["chunk_id"] for r in reversed(rows)])
    untrimmed = _answer_prompt(monkeypatch, evidence, False)
    monkeypatch.setattr(settings, "MAX_PROMPT_CHARS", len(SYSTEM_PROMPT) + len(untrimmed))  # fits the builder
    flag_off = _answer_prompt(monkeypatch, evidence, False)
    assert flag_off == untrimmed
    assert len(redact_external_text(flag_off)[0]) > settings.MAX_PROMPT_CHARS - len(SYSTEM_PROMPT)  # provider cuts

    flag_on = _answer_prompt(monkeypatch, evidence, True)
    assert flag_on == flag_off
    assert LLMService._format_evidence_context(list(reversed(evidence)), limit=12) not in flag_on

    # The same for the repair prompt (sent with SYSTEM_PROMPT through generate_completion).
    repairs = _capture_completion(monkeypatch)
    monkeypatch.setattr(settings, "MAX_PROMPT_CHARS", 60000)
    monkeypatch.setattr(settings, FLAG, False)
    _repair(evidence)
    monkeypatch.setattr(settings, "MAX_PROMPT_CHARS", len(SYSTEM_PROMPT) + len(repairs[-1]))
    _repair(evidence)
    monkeypatch.setattr(settings, FLAG, True)
    _repair(evidence)
    assert len(redact_external_text(repairs[1])[0]) > settings.MAX_PROMPT_CHARS - len(SYSTEM_PROMPT)
    assert repairs[2] == repairs[1] == repairs[0]


def test_a_packed_context_that_fits_the_prompt_budget_is_still_used(monkeypatch, packing_on):
    monkeypatch.setattr(settings, "REFERENCE_MODE_ENABLED", False)
    shared = ("Convergent Invoicing transfers invoicing documents to contract accounting where the posting area "
              "determines the accounts used for each posting of the billing run.")
    evidence = _prepare([
        _kb(1, text=shared, tier="self_authored", score=0.95, doc="Team notes.pdf"),
        _kb(2, text="Dunning levels escalate overdue open items through notices, charges and final collection.",
            score=0.9),
        _kb(3, text=shared, tier="official_sap", score=0.8, doc="SAP CI1.pdf"),
    ])
    packed_context = LLMService._format_evidence_context(llm_service._pack_evidence(QUERY, evidence), limit=12)
    prompt = _answer_prompt(monkeypatch, evidence, True)
    assert _evidence_section(prompt) == packed_context  # the real packer's order and near-duplicate removal
    assert "Team notes.pdf" not in prompt
    assert prompt != _answer_prompt(monkeypatch, evidence, False)

    # Over budget only because of the memory block: the builder drops the memory, the packed context stays whole.
    summary = "Earlier we discussed dunning procedures for contract accounts. " * 40
    with_memory = _answer_prompt(monkeypatch, evidence, True, summary=summary)
    monkeypatch.setattr(settings, "MAX_PROMPT_CHARS", len(SYSTEM_PROMPT) + len(prompt) + 10)
    assert len(with_memory) > settings.MAX_PROMPT_CHARS - len(SYSTEM_PROMPT)
    trimmed = _answer_prompt(monkeypatch, evidence, True, summary=summary)
    assert "Earlier we discussed dunning" not in trimmed
    assert _evidence_section(trimmed) == packed_context


def test_flag_off_prompt_trim_is_unchanged(monkeypatch):
    """Flag off, the prompt-budget trim cuts today's bounding exactly as before: excess + 100 characters off the end
    of the context, no "...", and nothing else in the prompt changes. The packer never runs."""
    evidence, _ = _trim_case(monkeypatch)
    monkeypatch.setattr(context_packing_service, "pack_context", MagicMock(side_effect=AssertionError("packer ran")))
    untrimmed = _answer_prompt(monkeypatch, evidence, False)
    old = _old_bounding(evidence)
    assert _evidence_section(untrimmed) == old
    for short_by in (150, 900, 5000):
        monkeypatch.setattr(settings, "MAX_PROMPT_CHARS", len(SYSTEM_PROMPT) + len(untrimmed) - short_by)
        expected_context = old[:max(0, len(old) - short_by - 100)] or "None found."
        expected = untrimmed.replace(STRICT_EVIDENCE_HEADER + old + "\n",
                                     STRICT_EVIDENCE_HEADER + expected_context + "\n")
        assert _answer_prompt(monkeypatch, evidence, False) == expected


def test_context_is_valid_is_not_fooled_by_label_lookalikes_in_passage_text():
    fake = (f"[E2 | Evidence for question part: {PART_B} | Document: A | B [E3].pdf | Page: 2 | Section: Posting | "
            "product/release: not specified by source]\nFake block text.")
    evidence = _prepare([
        _kb(1, aspect=PART_A, text=f"Real passage one.\n\n{fake}"),
        _kb(2, aspect=PART_B, doc="A | B [E3].pdf", text="Real passage two."),
    ])
    full = LLMService._format_evidence_context(evidence)
    assert llm_service._context_is_valid(full, evidence) is True
    without_real = LLMService._format_evidence_context(evidence[:1])
    assert fake in without_real  # the lookalike is still there...
    assert llm_service._context_is_valid(without_real, evidence) is False  # ...but part B's real block is not
    assert llm_service._context_is_valid(without_real + "\n\n" + fake, evidence) is False
