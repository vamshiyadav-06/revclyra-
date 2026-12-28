"""Document-specific retrieval evaluation (knowledge_intel/retrieval_eval). Offline: a fake backend stands in for
PostgreSQL and the embedding model, with a word-overlap "dense" similarity, so rankings are predictable.
The path through validation and publication against the test database is covered in test_knowledge_intelligence.py."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.app.config import settings
from backend.app.services.knowledge_intel.retrieval_eval import config as eval_config
from backend.app.services.knowledge_intel.retrieval_eval import metrics, runner
from backend.app.services.knowledge_intel.retrieval_eval.metrics import MetricContext, RankedPassage
from backend.app.services.knowledge_intel.retrieval_eval.profile import ChunkView, extract_profile
from backend.app.services.knowledge_intel.retrieval_eval.questions import DOCUMENT, EvalQuestion, generate
from backend.app.services.knowledge_intel.retrieval_eval.retriever import Retriever, _competition_ranks
from backend.app.services.knowledge_intel.retrieval_eval.text import content_tokens

STAGED = [
    ChunkView("s1", "Transaction FKKINV_MA starts a mass invoicing run for contract accounts in Convergent "
                    "Invoicing. The invoicing run reads billable items and creates invoicing documents.",
              "Mass invoicing"),
    ChunkView("s2", "Table DFKKINVDOC stores the header of each invoicing document created by Convergent "
                    "Invoicing. The billing run groups billable items before the invoicing run.", "Invoicing documents"),
    ChunkView("s3", "BAPI_CTRACDOCUMENT_CREATE posts a contract accounting document from an external system. "
                    "Billable item classes define the fields of billable items.", "Interfaces"),
]
ACTIVE = {
    "a1": "Convergent Charging rates consumption items and sends charged items to Convergent Invoicing.",
    "a2": "Subscription Order Management creates provider contracts for business partners.",
    "a3": "Dunning in FI-CA reminds business partners of overdue open items.",
    "a4": "Revenue Accounting and Reporting creates performance obligations from provider contracts.",
}


def _words(text):
    return set(content_tokens(text))


class FakeBackend:
    """Dense similarity = word overlap (Jaccard) between question and passage; `boost` overrides it per chunk."""

    def __init__(self, active=None, staged=(), boost=None):
        self.active = dict(ACTIVE if active is None else active)
        self.staged = {c.id: c.text for c in staged}
        self.boost = boost or {}
        self.asked = []

    def embed(self, texts):
        self.asked += list(texts)
        return list(texts)  # the "vector" is the question itself

    def _sim(self, question, cid, text):
        if cid in self.boost:
            return self.boost[cid]
        q, t = _words(question), _words(text)
        return len(q & t) / len(q | t) if q | t else 0.0

    def nearest(self, vector, limit):
        ranked = sorted(((cid, self._sim(vector, cid, t)) for cid, t in self.active.items()), key=lambda x: -x[1])
        return ranked[:limit]

    def similarities(self, vector, chunk_ids):
        texts = {**self.active, **self.staged}
        return {cid: self._sim(vector, cid, texts[cid]) for cid in chunk_ids if cid in texts}

    def passages(self, chunk_ids):
        return {cid: ("doc-" + cid, self.active[cid], "Doc " + cid) for cid in chunk_ids if cid in self.active}

    def lexical(self, term, limit):
        return [cid for cid, t in sorted(self.active.items()) if term.lower() in t.lower()][:limit]


def _cfg(**overrides):
    base = dict(max_questions=8, top_k=4, citation_k=2, candidate_pool=10, lexical_candidates=5,
                relevant_grade=0.5, metrics=tuple(metrics.METRICS), max_metric_drop=0.02, min_composite_gain=0.0,
                max_degraded_share=0.25, question_drop_tolerance=0.05, min_new_content_hit_rate=0.5,
                control_questions=0, stored_results=3)
    base.update(overrides)
    return eval_config.EvalConfig(**base)


def _update(evaluation=None):
    return SimpleNamespace(document_id="staged-doc", title="Convergent Invoicing mass invoicing",
                           analysis={"category": "ci", "modules": ["CI"]}, evaluation=evaluation or {})


# ---- profile ------------------------------------------------------------------------------------------------------

def test_profile_extracts_modules_objects_identifiers_headings_and_concepts():
    profile = extract_profile(STAGED, title="Mass invoicing note", analysis={"category": "ci", "modules": ["CI"]})
    assert profile.modules[0] == "CI" and profile.topics[0] == "CI: Convergent Invoicing"
    assert profile.tcodes == ["FKKINV_MA"]
    assert profile.tables == ["DFKKINVDOC"]
    assert profile.apis == ["BAPI_CTRACDOCUMENT_CREATE"]
    assert {"billable item", "invoicing run", "invoicing document"} <= set(profile.business_objects)
    assert profile.headings == ["Mass invoicing", "Invoicing documents", "Interfaces"]


def test_profile_ignores_page_furniture_and_module_names():
    chunks = [ChunkView("c1", "Subscription Order Management sends orders. Subscription Order Management again.",
                        "Table of Contents"), ChunkView("c2", "Text.", "Convergent Invoicing"),
              ChunkView("c3", "More text.", "Was this page helpful?"), ChunkView("c4", "x", "Page 3")]
    profile = extract_profile(chunks, title="t")
    assert profile.headings == []
    assert "subscription" not in profile.business_objects  # only inside the module name
    assert profile.modules == ["SOM"]


def test_profile_round_trips_through_json():
    profile = extract_profile(STAGED, title="t")
    assert type(profile).from_json(profile.to_json()) == profile


# ---- questions ----------------------------------------------------------------------------------------------------

def test_questions_are_specific_to_the_document_and_take_turns_by_kind():
    profile = extract_profile(STAGED, title="t", analysis={"category": "ci", "modules": ["CI"]})
    questions = generate(profile, STAGED, title="t", limit=6)
    assert [q.kind for q in questions] == ["tcode", "table", "api", "business_object", "heading", "business_object"]
    first = questions[0]
    assert first.text == "What is transaction FKKINV_MA used for in Convergent Invoicing?"
    assert first.expected_terms[0] == "FKKINV_MA" and first.source_chunk_id == "s1"
    assert "FKKINV_MA" in first.reference and first.origin == DOCUMENT
    texts = {c.id: c.text for c in STAGED}
    for q in questions:  # every question is answerable from the passage it was built from
        assert metrics.grade(q.expected_terms, texts[q.source_chunk_id]) >= 0.5, q
    assert len({q.id for q in questions}) == len(questions)


def test_question_generation_is_deterministic_and_respects_the_limit():
    profile = extract_profile(STAGED, title="t")
    first = [q.to_json() for q in generate(profile, STAGED, title="t", limit=3)]
    assert len(first) == 3
    assert all([q.to_json() for q in generate(profile, STAGED, title="t", limit=3)] == first for _ in range(3))


def test_a_document_without_extractable_terms_falls_back_to_its_title():
    chunks = [ChunkView("c1", "Zebra gadgets are handled by the zebra gadget team daily.")]
    questions = generate(extract_profile(chunks, title=""), chunks, title="Zebra gadget handling", limit=5)
    assert len(questions) >= 1
    assert any(q.kind in ("title", "concept") for q in questions)


def test_no_questions_without_passages():
    assert generate(extract_profile([], title=""), [], title="", limit=5) == []


def test_question_round_trips_and_tolerates_unknown_fields():
    q = EvalQuestion(id="d-x", kind="tcode", origin=DOCUMENT, text="q?", expected_terms=["A"])
    assert EvalQuestion.from_json({**q.to_json(), "future_field": 1}) == q


# ---- metrics ------------------------------------------------------------------------------------------------------

def _p(cid, grade, text="", new=False):
    return RankedPassage(chunk_id=cid, document_id=None, text=text, is_new=new, grade=grade)


def test_metrics_on_a_known_ranking():
    q = EvalQuestion(id="q", kind="tcode", origin=DOCUMENT, text="?", expected_terms=["A"],
                     reference="FKKINV_MA starts a mass invoicing run.")
    ranked = [_p("x", 0.0, "unrelated text"), _p("y", 1.0, "FKKINV_MA starts a mass invoicing run."), _p("z", 0.5)]
    ctx = MetricContext(top_k=3, citation_k=2, relevant_grade=0.5, ideal_grades=[1.0, 0.5, 0.0])
    values = metrics.score(q, ranked, ctx, list(metrics.METRICS))
    assert values["mrr"] == 0.5
    assert values["precision"] == 0.5
    assert values["recall"] == 1.0
    assert values["citation_quality"] == 0.5
    assert values["grounding"] == 1.0 and values["answer_quality"] == 1.0
    ideal = 1.0 + 0.5 / 1.58496
    assert values["ndcg"] == pytest.approx((1.0 / 1.58496 + 0.5 / 2.0) / ideal, abs=1e-3)


def test_metrics_are_undefined_rather_than_zero_when_nothing_is_relevant():
    q = EvalQuestion(id="q", kind="tcode", origin=DOCUMENT, text="?", expected_terms=["A"], reference="")
    ctx = MetricContext(top_k=3, citation_k=2, relevant_grade=0.5, ideal_grades=[0.0])
    values = metrics.score(q, [_p("x", 0.0)], ctx, ["ndcg", "mrr", "recall", "grounding", "precision"])
    assert values == {"ndcg": None, "mrr": None, "recall": None, "grounding": None, "precision": 0.0}


def test_composite_uses_weights_and_skips_undefined_values():
    assert metrics.composite({"a": 1.0, "b": 0.0, "c": None}, lambda n: {"a": 3.0}.get(n, 1.0)) == 0.75
    assert metrics.composite({"a": None}, lambda n: 1.0) is None


def test_new_metrics_can_be_registered_and_selected(monkeypatch):
    monkeypatch.setitem(metrics.METRICS, "new_share", metrics.Metric(
        "new_share", "Share of new passages", "custom", lambda q, ranked, ctx: sum(p.is_new for p in ranked) / 4))
    monkeypatch.setattr(settings, "KI_EVAL_METRICS", "new_share, ndcg, not_a_metric")
    cfg = eval_config.load()
    assert cfg.metrics == ("new_share", "ndcg")
    check, report = runner.evaluate(None, _update(), STAGED, cfg=_cfg(metrics=cfg.metrics),
                                    backend=FakeBackend(staged=STAGED))
    assert set(report["summary"]["document"]["metrics"]) == {"new_share", "ndcg"}
    assert report["metric_definitions"][0]["label"] == "Share of new passages"


def test_config_parses_weights_and_per_metric_drops(monkeypatch):
    monkeypatch.setattr(settings, "KI_EVAL_METRICS", "")
    monkeypatch.setattr(settings, "KI_EVAL_METRIC_WEIGHTS", "ndcg:2, grounding:0.5, broken, x:y")
    monkeypatch.setattr(settings, "KI_EVAL_METRIC_MAX_DROPS", "recall:0")
    monkeypatch.setattr(settings, "KI_EVAL_MAX_METRIC_DROP", 0.03)
    cfg = eval_config.load()
    assert cfg.metrics == tuple(metrics.METRICS)
    assert cfg.weight("ndcg") == 2.0 and cfg.weight("grounding") == 0.5 and cfg.weight("mrr") == 1.0
    assert cfg.max_drop("recall") == 0.0 and cfg.max_drop("ndcg") == 0.03
    assert cfg.to_json()["metrics"] == list(metrics.METRICS)


# ---- retriever ----------------------------------------------------------------------------------------------------

def test_ties_share_a_rank_and_missing_scores_rank_last():
    assert _competition_ranks({"a": 0.9, "b": 0.9, "c": 0.5, "d": None}) == {"a": 1, "b": 1, "c": 3, "d": 4}


def test_baseline_never_contains_staged_passages_and_candidate_can():
    q = EvalQuestion(id="q", kind="tcode", origin=DOCUMENT, text="What is transaction FKKINV_MA used for?",
                     expected_terms=["FKKINV_MA"], anchor="FKKINV_MA")
    backend = FakeBackend(staged=STAGED)
    pair = Retriever(backend, STAGED, _cfg(), staged_document_id="staged-doc").rank([q])[0]
    assert not any(p.is_new for p in pair.baseline)
    assert pair.candidate[0].chunk_id == "s1" and pair.candidate[0].is_new
    assert pair.candidate[0].document_id == "staged-doc"
    assert backend.asked == [q.text]  # one embedding call for all questions


def test_exact_term_matches_join_the_published_candidates():
    active = {f"n{i}": f"noise passage {i} about something else entirely" for i in range(30)}
    active["hit"] = "Use FKKINV_MA with care."
    backend = FakeBackend(active=active, boost={"hit": 0.0})
    q = EvalQuestion(id="q", kind="tcode", origin=DOCUMENT, text="What is FKKINV_MA?", expected_terms=["FKKINV_MA"],
                     anchor="FKKINV_MA")
    pair = Retriever(backend, [], _cfg(candidate_pool=4, top_k=4)).rank([q])[0]
    assert "hit" in [p.chunk_id for p in pair.baseline]


# ---- evaluation and decision --------------------------------------------------------------------------------------

def test_a_relevant_document_improves_retrieval_and_passes():
    check, report = runner.evaluate(None, _update(), STAGED, cfg=_cfg(), backend=FakeBackend(staged=STAGED))
    assert check["name"] == "retrieval_evaluation" and check["mandatory"] is True and check["passed"] is True
    summary = report["summary"]
    assert summary["verdict"] == "improved" and summary["new_content_hit_rate"] == 1.0
    assert summary["document"]["composite"]["after"] > summary["document"]["composite"]["before"]
    assert report["failures"] == [] and report["passed"] is True and report["status"] == "evaluated"
    # Everything needed to inspect it later is stored.
    assert report["profile"]["tcodes"] == ["FKKINV_MA"] and len(report["questions"]) == len(report["results"])
    row = report["results"][0]
    assert set(row) >= {"question_id", "baseline", "candidate", "delta", "degraded", "new_content_rank"}
    assert len(row["candidate"]["top"]) <= 3 and row["candidate"]["top"][0]["snippet"]
    assert report["config"]["top_k"] == 4 and report["metric_definitions"]
    assert check["detail"]["metrics"].keys() == set(metrics.METRICS)


def test_a_document_that_pushes_out_relevant_answers_fails():
    """Stored questions about published knowledge; the staged passages rank first but do not answer them."""
    questions = [EvalQuestion(id=f"d-{i}", kind="business_object", origin=DOCUMENT, text=text,
                              expected_terms=terms, reference=ACTIVE[cid], anchor=terms[0]).to_json()
                 for i, (cid, text, terms) in enumerate([
                     ("a2", "How are provider contracts created for business partners?",
                      ["provider contracts", "business partners"]),
                     ("a3", "How does dunning remind business partners of open items?", ["dunning", "open items"]),
                     ("a4", "Which performance obligations come from provider contracts?",
                      ["performance obligations", "provider contracts"])])]
    stored = {"retrieval_evaluation": {"document_id": "staged-doc", "questions": questions, "max_questions": 8,
                                       "profile": {}, "prepared_at": "earlier"}}
    noise = [ChunkView(f"s{i}", f"Unrelated staged boilerplate number {i}.") for i in range(4)]
    backend = FakeBackend(staged=noise, boost={c.id: 0.99 for c in noise})
    check, report = runner.evaluate(None, _update(stored), noise, cfg=_cfg(), backend=backend)
    assert check["passed"] is False and report["summary"]["verdict"] == "regressed"
    codes = {f["code"] for f in report["failures"]}
    assert {"METRIC_REGRESSED", "COMPOSITE_BELOW_MINIMUM", "TOO_MANY_DEGRADED_QUESTIONS"} <= codes
    regressed = {f["metric"] for f in report["failures"] if f["code"] == "METRIC_REGRESSED"}
    assert "citation_quality" in regressed
    assert all(f["message"] for f in report["failures"])
    assert report["prepared_at"] == "earlier"  # stored questions are reused, not regenerated


def test_a_document_that_is_never_retrieved_fails_the_hit_rate_rule():
    backend = FakeBackend(staged=STAGED, boost={c.id: -1.0 for c in STAGED})
    cfg = _cfg(top_k=2, citation_k=1, min_new_content_hit_rate=1.0)
    active = {f"a{i}": f"FKKINV_MA DFKKINVDOC BAPI_CTRACDOCUMENT_CREATE billable item {i} mass invoicing run"
              for i in range(6)}
    backend.active = active
    check, report = runner.evaluate(None, _update(), STAGED, cfg=cfg, backend=backend)
    assert "NEW_CONTENT_NOT_RETRIEVED" in {f["code"] for f in report["failures"]} and check["passed"] is False


def test_maintained_quality_passes_by_default_but_not_when_an_improvement_is_required():
    staged = [ChunkView("s1", "Zebra.")]  # neither helps nor displaces a relevant answer
    stored_q = EvalQuestion(id="d-1", kind="business_object", origin=DOCUMENT,
                            text="How does Convergent Charging rate consumption items?",
                            expected_terms=["consumption items"], reference=ACTIVE["a1"], anchor="consumption items")
    update = _update({"retrieval_evaluation": {"document_id": "staged-doc", "questions": [stored_q.to_json()],
                                               "max_questions": 8, "profile": {}}})
    backend = FakeBackend(staged=staged, boost={"s1": 0.0})
    check, report = runner.evaluate(None, update, staged, cfg=_cfg(min_new_content_hit_rate=0.0), backend=backend)
    assert report["summary"]["verdict"] == "maintained" and check["passed"] is True
    check, report = runner.evaluate(None, update, staged, cfg=_cfg(min_new_content_hit_rate=0.0,
                                                                   min_composite_gain=0.05), backend=backend)
    assert check["passed"] is False and [f["code"] for f in report["failures"]] == ["COMPOSITE_BELOW_MINIMUM"]


def test_no_questions_fails_with_a_reason():
    chunks = [ChunkView("c1", "")]
    check, report = runner.evaluate(None, SimpleNamespace(document_id="d", title="", analysis={}, evaluation={}),
                                    chunks, cfg=_cfg(), backend=FakeBackend())
    assert check["passed"] is False and [f["code"] for f in report["failures"]] == ["NO_QUESTIONS"]
    assert report["summary"]["verdict"] == "not_measured"


def test_control_questions_are_scored_and_guarded(monkeypatch):
    control = EvalQuestion(id="c-1", kind="control", origin="control", text="How does dunning work in FI-CA?",
                           expected_terms=["dunning"], reference=ACTIVE["a3"], anchor="dunning")
    monkeypatch.setattr(runner, "control_questions", lambda limit: [control])
    noise = [ChunkView(f"s{i}", f"FKKINV_MA staged passage {i}.") for i in range(4)]
    backend = FakeBackend(staged=noise, boost={c.id: 0.99 for c in noise})
    check, report = runner.evaluate(None, _update(), noise, cfg=_cfg(control_questions=1, top_k=2, citation_k=1),
                                    backend=backend)
    assert report["control_questions"][0]["id"] == "c-1"
    assert report["summary"]["control"]["questions"] == 1
    assert any(f["code"] == "METRIC_REGRESSED" and f["origin"] == "control" for f in report["failures"])
    assert check["detail"]["control_questions"] == 1


def test_prepare_stores_profile_and_questions_and_reuses_them():
    update = _update()
    first = runner.prepare(None, update, STAGED)
    assert update.evaluation["retrieval_evaluation"] is first and first["status"] == "prepared"
    assert first["questions"] and first["profile"]["tcodes"] == ["FKKINV_MA"]
    again = runner.prepare(None, update, [])  # same document: the stored questions are kept
    assert again["prepared_at"] == first["prepared_at"] and again["questions"] == first["questions"]
    update.document_id = "re-ingested"
    assert runner.prepare(None, update, [])["questions"] == []  # another document: built again


def test_new_rules_can_be_added(monkeypatch):
    monkeypatch.setattr(runner, "RULES", runner.RULES + [
        lambda summary, cfg: [{"code": "CUSTOM", "message": "custom rule"}]])
    check, report = runner.evaluate(None, _update(), STAGED, cfg=_cfg(), backend=FakeBackend(staged=STAGED))
    assert check["passed"] is False and report["failures"][-1]["code"] == "CUSTOM"
