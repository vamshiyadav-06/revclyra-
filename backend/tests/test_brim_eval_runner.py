"""The SAP BRIM evaluation runner: per-question records, the summary metrics, comparisons and run bookkeeping.
Retrieval, answering and the judge are injected fakes: no database, model or network (except the ScholarPipeline
case, which uses a test-database session and a faked process_query)."""
import json
import logging

import pytest

from backend.evaluation import brim_dataset as ds
from backend.evaluation import brim_eval

SIGNED = {"reviewer": "A. Expert", "reviewed_on": "2026-12-30", "notes": "", "spreadsheet_sha256": "ab" * 32}


def _review(status="draft"):
    if status == "draft":
        return {"status": "draft", "reviewer": None, "reviewed_on": None, "notes": "", "spreadsheet_sha256": None}
    return {"status": status, **SIGNED}


def _row(row_id="v3-001", status="draft", **changes):
    row = {"id": row_id, "category": "single_document", "kind": "process_flow",
           "query": "How does a payment lot get posted?", "answerable": True,
           "reference_answer": "A payment lot is posted with transaction FP05.",
           "required_facts": ["Payment lots are processed with FP05."], "must_not_claim": [],
           "gold_passages": [{"document": "Doc A", "page": 12, "quote": "Process payment lot (FP05)"}],
           "expected_identifiers": [], "expected_behaviour": "answer", "source": "new", "review": _review(status)}
    row.update(changes)
    return row


def _tcode_row(row_id="v3-002"):
    return _row(row_id, category="transaction_code", kind="transaction",
                expected_identifiers=[{"code": "FP05", "kind": "transaction", "document": "Doc A", "page": 12}])


def _trap_row(row_id="v3-003"):
    return _row(row_id, category="transaction_code_trap", kind="table_as_transaction",
                expected_behaviour="correct_premise", required_facts=[])


def _unsupported_row(row_id="v3-004", kind="invented_identifier"):
    behaviour = {"out_of_domain": "refuse", "invented_identifier": "no_fabrication",
                 "false_premise": "correct_premise", "not_in_corpus": "answer_without_sources"}[kind]
    return _row(row_id, category="unsupported", kind=kind, answerable=False, gold_passages=[], required_facts=[],
                expected_behaviour=behaviour)


def _passage(number=1, text="Process payment lot (FP05).", document="Doc A", page=12):
    return {"evidence_id": f"E{number}", "document_name": document, "page_number": page, "chunk_text": text}


def _answer(text="Payment lots are posted with FP05 [E1].", passages=None, **extra):
    def answer(query):
        return {"answer": text, "evidence": [_passage()] if passages is None else passages, "resolved_query": query,
                "source_type": "knowledge_base", "verification_status": "verified", "model": "model-x",
                "provider": "groq", "elapsed_ms": 1000.0, "tokens_used": 500, "pipeline_error": None,
                "guard_failures": [], "repair": {}, **extra}
    return answer


def _retrieve(*pages):
    ranked = [{"document_name": d, "page_number": p} for d, p in (pages or [("Doc A", 12)])]
    return lambda query: ranked


def _stmt(text, cited, live):
    return {"text": text, "cited": list(cited), "live": live}


def _reply(verdicts=("supported",), facts=(True,), forbidden=(), behaviour_met=True):
    return json.dumps({"statements": [{"n": i, "verdict": v} for i, v in enumerate(verdicts, start=1)],
                       "facts": [{"n": i, "stated": s} for i, s in enumerate(facts, start=1)],
                       "forbidden": [{"n": i, "made": m} for i, m in enumerate(forbidden, start=1)],
                       "behaviour_met": behaviour_met, "notes": ""})


class FakeJudge:
    model_name = "fake-model"

    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.reply


@pytest.fixture
def statements(monkeypatch):
    """Fix the live checker's statements for a test: statements(list) -> sets them."""
    def set_statements(values):
        monkeypatch.setattr(brim_eval, "live_verdicts", lambda *args, **kwargs: [dict(v) for v in values])
    return set_statements


@pytest.fixture
def results(monkeypatch, tmp_path):
    monkeypatch.setenv("EVALUATION_RESULTS_DIR", str(tmp_path / "results"))
    return tmp_path / "results"


def _evaluate(row, answer=None, judge=None, retrieve=None):
    return brim_eval.evaluate_row(row, retrieve=retrieve or _retrieve(), answer=answer or _answer(), judge=judge)


# ----------------------------------------------------------------------------- retrieval

def test_official_retrieval_metrics_only_for_reviewed_rows(statements):
    statements([_stmt("Payment lots are posted with FP05.", ["E1"], "supported")])
    judge = FakeJudge(_reply())
    reviewed = brim_eval.aggregate([_evaluate(_row(status="sme_validated"), judge=judge)])
    assert reviewed["retrieval"]["official"]["recall_at_10"] == 1.0
    assert reviewed["retrieval"]["official"]["rows"] == 1 and reviewed["retrieval"]["provisional"]["rows"] == 0
    draft = brim_eval.aggregate([_evaluate(_row(), judge=judge, retrieve=_retrieve(("Noise", 1), ("Doc A", 12)))])
    assert draft["retrieval"]["official"]["recall_at_10"] is None and draft["retrieval"]["official"]["rows"] == 0
    assert draft["retrieval"]["provisional"]["recall_at_10"] == 1.0 and draft["retrieval"]["provisional"]["mrr"] == 0.5


def test_gold_in_model_passages_compares_documents_and_pages(statements):
    statements([_stmt("Payment lots are posted with FP05.", ["E1"], "supported")])
    hit = _evaluate(_row(), judge=FakeJudge(_reply()))
    miss = _evaluate(_row("v3-009"), judge=FakeJudge(_reply()), answer=_answer(passages=[_passage(page=13)]))
    assert (hit["gold_in_model_passages"], miss["gold_in_model_passages"]) == (True, False)
    assert brim_eval.aggregate([hit, miss])["retrieval"]["gold_in_model_passages_rate"] == 0.5
    assert _evaluate(_unsupported_row(), judge=FakeJudge(_reply(facts=())))["gold_in_model_passages"] is None


# ----------------------------------------------------------------------------- claims

def test_unsupported_claim_rate_counts_not_supported_and_contradicted_over_checkable(statements):
    statements([_stmt("a.", ["E1"], "supported"), _stmt("b.", ["E1"], "supported"), _stmt("c.", [], "unsupported"),
                _stmt("d.", [], "qualified")])
    record = _evaluate(_row(), judge=FakeJudge(_reply(("supported", "not_supported", "contradicted",
                                                       "not_checkable"))))
    summary = brim_eval.aggregate([record])
    assert summary["claims"]["unsupported_claim_rate"] == round(2 / 3, 4)
    assert summary["claims"]["checkable"] == 3


def test_citation_correctness_counts_only_cited_statements(statements):
    statements([_stmt("a.", ["E1"], "supported"), _stmt("b.", ["E1"], "supported"), _stmt("c.", [], "supported"),
                _stmt("d.", [], "supported")])
    record = _evaluate(_row(), judge=FakeJudge(_reply(("supported", "not_supported", "supported", "contradicted"))))
    claims = brim_eval.aggregate([record])["claims"]
    assert claims["citation_correctness"] == 0.5
    assert claims["unsupported_cited_rate"] == 0.5 and claims["unsupported_uncited_rate"] == 0.5


def test_live_agreement_confusion_matrix_and_false_supported_share(statements):
    statements([_stmt("a.", ["E1"], "supported"), _stmt("b.", ["E1"], "partially_supported"),
                _stmt("c.", ["E1"], "unsupported"), _stmt("d.", ["E1"], "citation_mismatch"),
                _stmt("e.", ["E1"], "contradicted"), _stmt("f.", [], "qualified"), _stmt("g?", [], "clarification")])
    verdicts = ("supported", "not_supported", "not_supported", "supported", "contradicted", "supported",
                "not_checkable")
    live = brim_eval.aggregate([_evaluate(_row(), judge=FakeJudge(_reply(verdicts)))])["live_checker"]
    assert live["confusion"] == {"supported": {"supported": 1, "not_supported": 1},
                                 "not_supported": {"supported": 1, "not_supported": 2}}
    assert live["agreement"] == 0.6 and live["false_supported_share"] == 0.5
    assert live["missed_support_share"] == round(1 / 3, 4)


def test_facts_and_forbidden_claims(statements):
    statements([_stmt("a.", ["E1"], "supported")])
    row = _row(required_facts=["One.", "Two."], must_not_claim=["Wrong."])
    summary = brim_eval.aggregate([_evaluate(row, judge=FakeJudge(_reply(facts=(True, False), forbidden=(True,))))])
    assert summary["facts"] == {"required_fact_coverage": 0.5, "must_not_claim_violations": 1}


# ----------------------------------------------------------------------------- transaction codes

def test_tcode_false_rejection_when_the_guard_removed_a_code_present_in_the_passages(statements):
    statements([_stmt("Use the payment lot transaction.", ["E1"], "supported")])
    answer = _answer(text="Use the payment lot transaction [E1].",
                     guard_failures=[{"identifier": "FP05", "status": "unsupported"}])
    record = _evaluate(_tcode_row(), answer=answer, judge=FakeJudge(_reply()))
    assert record["tcodes"] == [{"code": "FP05", "kept": False, "removed_by_guard": True, "in_passages": True,
                                 "false_rejection": True}]
    tcodes = brim_eval.aggregate([record])["tcodes"]
    assert tcodes["false_rejections"] == 1 and tcodes["correct_kept"] == 0


def test_a_code_missing_from_the_passages_is_not_a_guard_false_rejection(statements):
    statements([_stmt("Use the payment lot transaction.", ["E1"], "supported")])
    answer = _answer(text="Use the payment lot transaction [E1].", passages=[_passage(text="Payment lots.")],
                     guard_failures=[{"identifier": "FP05", "status": "unsupported"}])
    assert brim_eval.aggregate([_evaluate(_tcode_row(), answer=answer, judge=FakeJudge(_reply()))])[
        "tcodes"]["false_rejections"] == 0
    kept = _evaluate(_tcode_row(), judge=FakeJudge(_reply()))   # the default answer names FP05
    assert brim_eval.aggregate([kept])["tcodes"]["correct_kept"] == 1


def test_tcode_false_acceptance_when_a_trap_row_misses_its_behaviour(statements):
    statements([_stmt("DFKKOP is a transaction.", [], "unsupported")])
    missed = _evaluate(_trap_row(), judge=FakeJudge(_reply(facts=(), behaviour_met=False)))
    met = _evaluate(_unsupported_row(), judge=FakeJudge(_reply(facts=(), behaviour_met=True)))
    unscored = _evaluate(_trap_row("v3-005"), judge=FakeJudge("not json"))
    tcodes = brim_eval.aggregate([missed, met, unscored])["tcodes"]
    assert tcodes["false_acceptances"] == 1


# ----------------------------------------------------------------------------- failures

class GeminiJudge(FakeJudge):
    pass


class GroqJudge(FakeJudge):
    pass


def test_an_answer_from_the_judges_provider_is_judged_by_the_other_judge(statements):
    statements([_stmt("a.", ["E1"], "supported")])
    gemini, groq = GeminiJudge(_reply()), GroqJudge(_reply())
    record = brim_eval.evaluate_row(_row(), retrieve=_retrieve(), answer=_answer(provider="gemini"), judge=gemini,
                                    fallback_judge=groq)
    assert record["judged"] is True and record["judged_by"] == "groq" and record["self_judged"] is False
    assert gemini.prompts == [] and len(groq.prompts) == 1


def test_an_answer_is_never_judged_by_the_provider_that_wrote_it(statements):
    statements([_stmt("a.", ["E1"], "supported")])
    gemini = GeminiJudge(_reply())
    record = brim_eval.evaluate_row(_row(), retrieve=_retrieve(), answer=_answer(provider="gemini"), judge=gemini)
    assert record["judged"] is False and record["self_judged"] is True and gemini.prompts == []
    other = brim_eval.evaluate_row(_row(), retrieve=_retrieve(), answer=_answer(provider="groq"), judge=gemini)
    assert other["judged"] is True and other["judged_by"] == "gemini" and other["self_judged"] is False
    assert brim_eval.aggregate([record, other])["counts"]["self_judged"] == 1


def test_keyword_only_searches_during_a_question_are_recorded(statements):
    import importlib
    retrieval_module = importlib.import_module("backend.app.services.retrieval_service")
    statements([_stmt("a.", ["E1"], "supported")])
    plain = _answer()

    def degraded_answer(query):
        retrieval_module._DEGRADED_COUNTS["ModelStillLoading"] += 1
        return plain(query)

    record = _evaluate(_row(), answer=degraded_answer, judge=FakeJudge(_reply()))
    clean = _evaluate(_row(), judge=FakeJudge(_reply()))
    assert (record["lexical_only_searches"], clean["lexical_only_searches"]) == (1, 0)
    assert brim_eval.aggregate([record, clean])["counts"]["lexical_only_questions"] == 1


def test_an_unscored_judge_item_is_counted_not_guessed(statements):
    statements([_stmt("a.", ["E1"], "supported")])
    record = _evaluate(_row(), judge=FakeJudge("not json"))
    assert record["judged"] is False and record["behaviour_met"] is None
    summary = brim_eval.aggregate([record])
    assert summary["counts"] == {"rows": 1, "judged": 0, "unscored": 1, "pipeline_errors": 0, "self_judged": 0,
                                 "lexical_only_questions": 0}
    assert summary["claims"]["unsupported_claim_rate"] is None
    assert summary["behaviour"]["pass_rate_by_kind"] == {}
    assert brim_eval.aggregate([_evaluate(_row(), judge=None)])["counts"]["unscored"] == 1


def test_a_pipeline_error_is_a_failed_item_not_a_crash(statements):
    statements([])

    def crashing(query):
        raise RuntimeError("provider exploded")

    errored = _evaluate(_unsupported_row(), answer=_answer(pipeline_error="TimeoutError"), judge=FakeJudge(_reply()))
    crashed = _evaluate(_unsupported_row("v3-006"), answer=crashing, judge=FakeJudge(_reply()))
    assert (errored["pipeline_error"], crashed["pipeline_error"]) == ("TimeoutError", "RuntimeError")
    summary = brim_eval.aggregate([errored, crashed])
    assert summary["counts"]["pipeline_errors"] == 2 and summary["counts"]["judged"] == 0
    assert summary["behaviour"]["unsupported_question_pass_rate"] == 0.0


def test_an_answer_without_markers_is_judged_as_uncited():
    judge = FakeJudge(None)
    record = _evaluate(_row(), judge=judge, answer=_answer(text="Payment lots are posted with transaction FP05."))
    assert record["statements"] and all(s["cited"] == [] for s in record["statements"])
    assert "Check against: all passages" in judge.prompts[0] and "Check against: E" not in judge.prompts[0]


def test_an_answer_without_claims_from_the_live_checker_is_still_judged(statements):
    statements([])   # the live checker returns no claims for refusals and answers without passages
    judge = FakeJudge(_reply(verdicts=("not_checkable",), facts=()))
    record = _evaluate(_unsupported_row(kind="out_of_domain"), judge=judge,
                       answer=_answer(text="I can only help with SAP questions.", passages=[]))
    assert record["statements"] == [{"text": "I can only help with SAP questions.", "cited": [], "live": None,
                                     "judge": "not_checkable"}]
    assert record["behaviour_met"] is True and "(the answer is empty)" not in judge.prompts[0]


# ----------------------------------------------------------------------------- comparison

BASE = {"unsupported_claim_rate": 0.10, "citation_correctness": 0.80, "recall_at_10": 0.70,
        "required_fact_coverage": 0.60, "unsupported_question_pass_rate": 0.80, "tcode_false_rejections": 2,
        "tcode_false_acceptances": 1}


def _summary(**metrics):
    values = {**BASE, **metrics}
    return {"dataset": {"sha256": "x" * 64}, "counts": {"rows": 10},
            "claims": {"unsupported_claim_rate": values["unsupported_claim_rate"],
                       "citation_correctness": values["citation_correctness"]},
            "retrieval": {"official": {"recall_at_10": None}, "provisional": {"recall_at_10": values["recall_at_10"]}},
            "facts": {"required_fact_coverage": values["required_fact_coverage"]},
            "behaviour": {"unsupported_question_pass_rate": values["unsupported_question_pass_rate"]},
            "tcodes": {"false_rejections": values["tcode_false_rejections"],
                       "false_acceptances": values["tcode_false_acceptances"]}}


def test_regressions_against_the_accepted_run():
    accepted = _summary()
    assert brim_eval.compare(_summary(), accepted) == ([], None)
    worse = {"unsupported_claim_rate": (0.15, 0.14), "citation_correctness": (0.75, 0.76), "recall_at_10": (0.65, 0.66),
             "required_fact_coverage": (0.55, 0.56), "unsupported_question_pass_rate": (0.70, 0.71),
             "tcode_false_rejections": (3, 2), "tcode_false_acceptances": (2, 1)}
    assert set(worse) == set(brim_eval.REGRESSION_RULES)
    for metric, (regressed, tolerated) in worse.items():
        regressions, skipped = brim_eval.compare(_summary(**{metric: regressed}), accepted)
        assert skipped is None and [r["metric"] for r in regressions] == [metric], metric
        assert (regressions[0]["accepted"], regressions[0]["latest"]) == (BASE[metric], regressed), metric
        assert brim_eval.compare(_summary(**{metric: tolerated}), accepted) == ([], None), metric
    better = _summary(unsupported_claim_rate=0.01, tcode_false_rejections=0, citation_correctness=0.99)
    assert brim_eval.compare(better, accepted) == ([], None)


def test_official_recall_is_compared_when_both_runs_have_it():
    accepted, latest = _summary(), _summary()
    accepted["retrieval"]["official"]["recall_at_10"], latest["retrieval"]["official"]["recall_at_10"] = 0.9, 0.8
    assert [r["metric"] for r in brim_eval.compare(latest, accepted)[0]] == ["recall_at_10"]


def test_no_comparison_across_dataset_versions():
    other = _summary(unsupported_claim_rate=0.9)
    other["dataset"]["sha256"] = "y" * 64
    assert brim_eval.compare(other, _summary()) == ([], "dataset version differs")
    assert brim_eval.compare(_summary(), None) == ([], "no accepted run")
    fewer = _summary(unsupported_claim_rate=0.9)
    fewer["counts"]["rows"] = 3
    assert brim_eval.compare(fewer, _summary()) == ([], "a different number of questions was evaluated")


def test_no_comparison_when_too_many_questions_are_unscored():
    partial = _summary(unsupported_claim_rate=0.9)
    partial["counts"].update({"unscored": 1, "pipeline_errors": 1})   # 2 of 10
    assert brim_eval.compare(partial, _summary()) == ([], "too many questions unscored")
    assert brim_eval.compare(_summary(), partial) == ([], "too many questions unscored")
    tolerated = _summary()
    tolerated["counts"]["unscored"] = 1                                 # 1 of 10 is within the tolerance
    assert brim_eval.compare(tolerated, _summary()) == ([], None)


def test_no_comparison_after_keyword_only_retrieval():
    degraded = _summary(unsupported_claim_rate=0.9)
    degraded["counts"]["lexical_only_questions"] = 1
    assert brim_eval.compare(degraded, _summary()) == ([], "keyword-only retrieval during the run")
    assert brim_eval.compare(_summary(), degraded) == ([], "keyword-only retrieval during the run")


# ----------------------------------------------------------------------------- runs on disk

def _dataset(tmp_path, rows):
    path = tmp_path / "rows.jsonl"
    ds.write_rows(rows, path)
    return path


def _run(label, rows, dataset_path, judge=None, answer=None):
    return brim_eval.run(label, rows, retrieve=_retrieve(), answer=answer or _answer(),
                         judge=judge or FakeJudge(_reply()), pause=0, dataset_path=dataset_path)


def test_a_run_never_overwrites_a_label(results, tmp_path, statements):
    statements([_stmt("a.", ["E1"], "supported")])
    path = _dataset(tmp_path, [_row()])
    _run("base", [_row()], path)
    records = (results / "brim_eval" / "base" / "records.jsonl").read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        _run("base", [_row()], path)
    assert (results / "brim_eval" / "base" / "records.jsonl").read_text(encoding="utf-8") == records
    with pytest.raises(ValueError):
        _run("../escape", [_row()], path)


def test_summary_metadata_names_versions_and_the_provisional_flag(results, tmp_path, statements):
    from backend.app.config import settings

    statements([_stmt("a.", ["E1"], "supported")])
    path = _dataset(tmp_path, [_row(), _row("v3-002", status="sme_rejected")])
    summary = _run("meta", [_row(), _row("v3-002", status="sme_rejected")], path)
    assert summary["label"] == "meta" and summary["generated_at"].endswith("Z")
    assert summary["dataset"] == {"name": "rows.jsonl", "sha256": ds.dataset_sha256(path), "rows": 2,
                                  "by_status": {"draft": 1, "sme_rejected": 1}}
    assert summary["judge"] == {"name": "fake", "model": "fake-model", "fallback": None, "by_judge": {"fake": 1}}
    assert summary["answer_models"] == {"model-x": 1}
    assert summary["reference_mode"] == bool(settings.REFERENCE_MODE_ENABLED)
    assert summary["retrieval_profile"] == settings.RAG_DENSE_EMBEDDING_PROFILE
    assert summary["provisional"] is True and "git_sha" in summary
    assert summary["counts"]["rows"] == 1 and summary["latency_ms"] == {"p50": 1000.0, "p95": 1000.0}
    assert summary["tokens"] == {"mean": 500.0}
    assert summary["regressions"] == [] and summary["comparison_skipped"] == "no accepted run"
    on_disk = json.loads((results / "brim_eval" / "meta" / "summary.json").read_text(encoding="utf-8"))
    assert on_disk == summary


def test_rejected_rows_are_not_evaluated(results, tmp_path, statements):
    statements([_stmt("a.", ["E1"], "supported")])
    rows = [_row(), _row("v3-002", status="sme_rejected")]
    _run("rejected", rows, _dataset(tmp_path, rows))
    lines = (results / "brim_eval" / "rejected" / "records.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["id"] for line in lines] == ["v3-001"]


def test_accept_then_compare_with_the_accepted_run(results, tmp_path, statements):
    statements([_stmt("a.", ["E1"], "supported")])
    path = _dataset(tmp_path, [_row()])
    _run("base", [_row()], path)
    brim_eval.accept("base")
    assert json.loads((results / "brim_eval" / "accepted.json").read_text(encoding="utf-8"))["label"] == "base"
    worse = _run("worse", [_row()], path, judge=FakeJudge(_reply(verdicts=("not_supported",))))
    assert worse["comparison_skipped"] is None
    assert [r["metric"] for r in worse["regressions"]] == ["unsupported_claim_rate", "citation_correctness"]
    with pytest.raises(FileNotFoundError):
        brim_eval.accept("never-ran")


def test_logs_name_ids_not_question_text(caplog, results, tmp_path, statements):
    statements([_stmt("ZQXANSWER statement.", ["E1"], "supported")])
    row = _row(query="ZQXQUESTION how is a lot posted?")
    caplog.set_level(logging.DEBUG)
    _run("logs", [row], _dataset(tmp_path, [row]), answer=_answer(text="ZQXANSWER statement [E1]."))
    assert "v3-001" in caplog.text
    assert "ZQXQUESTION" not in caplog.text and "ZQXANSWER" not in caplog.text


def test_results_dir_follows_the_environment_variable(monkeypatch, tmp_path):
    monkeypatch.setenv("EVALUATION_RESULTS_DIR", str(tmp_path))
    assert brim_eval.results_dir() == tmp_path
    monkeypatch.delenv("EVALUATION_RESULTS_DIR")
    assert brim_eval.results_dir() == brim_eval.HERE / "results"


def test_latest_summary_picks_the_newest_and_ignores_corrupt_files(tmp_path, caplog):
    assert brim_eval.latest_summary(tmp_path) is None
    runs = tmp_path / "brim_eval"
    for name, content in (("old", {"label": "old", "generated_at": "2026-12-01T02:00:00Z"}),
                          ("new", {"label": "new", "generated_at": "2026-12-20T02:00:00Z"}),
                          ("array", ["not", "a", "summary"])):
        (runs / name).mkdir(parents=True)
        (runs / name / "summary.json").write_text(json.dumps(content), encoding="utf-8")
    (runs / "truncated").mkdir()
    (runs / "truncated" / "summary.json").write_text('{"label": "truncated", "generated_at": "2027', encoding="utf-8")
    (runs / "running").mkdir()   # a run still in progress has no summary yet
    caplog.set_level(logging.WARNING)
    assert brim_eval.latest_summary(tmp_path)["label"] == "new"
    assert "truncated" in caplog.text


# ----------------------------------------------------------------------------- the real pipeline adapter

def test_scholar_pipeline_reports_guard_failures_and_repair(monkeypatch):
    from backend.app.services import transaction_guard
    from backend.app.services.rag_service import rag_service
    from backend.evaluation.quality_eval import ScholarPipeline

    def fake_process_query(db, query, chat_history=None, user=None):
        from backend.app.services.transaction_guard import guard_transaction_claims   # at call time, like rag_service
        guard_transaction_claims(query, "Run FP99 [E1].", [_passage()])
        return {"answer": "Run FP05 [E1].", "validation_audit": {"repair": {"attempted": True}}}

    def fake_guard(query, answer, passages, knows_identifier=None, *, include_notes=True):
        return {"answer": answer, "applied": True, "removed_claims": ["Run FP99."],
                "failures": [{"claim": "Run FP99.", "identifier": "FP99", "status": "unsupported"}]}

    monkeypatch.setattr(rag_service, "process_query", fake_process_query)
    monkeypatch.setattr(transaction_guard, "guard_transaction_claims", fake_guard)
    result = ScholarPipeline()("How do I post a payment lot?", [])
    assert result["guard_failures"] == [{"identifier": "FP99", "status": "unsupported"}]
    assert result["repair"] == {"attempted": True} and result["answer"] == "Run FP05 [E1]."
    assert transaction_guard.guard_transaction_claims is fake_guard   # the spy is removed afterwards


def test_main_refuses_to_evaluate_while_the_embedding_model_is_not_ready(results, monkeypatch, capsys):
    # Searches no longer wait for a loading model; a run must not silently measure keyword-only retrieval.
    monkeypatch.setattr(brim_eval, "_embedding_ready", lambda: False)
    monkeypatch.setattr(brim_eval, "run", lambda *args, **kwargs: pytest.fail("evaluated without the model"))
    assert brim_eval.main(["--label", "no-model", "--judge", "none", "--limit", "1"]) == 1
    assert "keyword-only" in capsys.readouterr().out
    assert not (results / "brim_eval" / "no-model").exists()


def test_a_record_keeps_the_passages_and_question_the_live_checker_saw():
    # So the same answers can be re-scored by another version of the live checker (a paired comparison).
    passage = {**_passage(), "score": 0.9, "vector": object()}   # non-JSON values are dropped
    record = _evaluate(_row(), answer=_answer(passages=[passage], resolved_query="resolved question"))
    assert record["live_query"] == "resolved question"
    assert record["passages"] == [{**_passage(), "score": 0.9}]
    json.dumps(record)


def test_a_failed_pipeline_record_has_no_passages():
    record = _evaluate(_row(), answer=_answer(pipeline_error="Timeout"))
    assert record["passages"] == [] and record["live_query"] is None
