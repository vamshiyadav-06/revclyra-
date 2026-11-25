# Scholar RAG Staged Architecture Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the missing A–H stages (trace, evidence quality, adaptive routing, corrective retrieval, thin-evidence policy, optional cross-encoder) to Scholar's shared `_answer_pipeline`, each behind a flag, without changing behavior when flags are off.

**Architecture:** New package `backend/app/services/rag_stages/` with one small module per stage, called from existing seams in `rag_service.py`. Stage functions take retrieval/rerank callables as parameters so the existing `backend/tests/offline_rag.py` harness (which patches the shared singletons) exercises them end to end.

**Tech Stack:** Python, FastAPI, pytest (run as `python -m pytest` so `conftest.py` loads first), existing `rag_service`, `retrieval_service`, `reranking_service`, `evidence_selection_service`, `context_packing_service`, `grounding_service`.

**Spec:** `docs/superpowers/specs/2026-11-14-rag-stage-architecture-design.md` (read it first; this plan only records decisions the spec leaves open).

## Global Constraints

- Flags (names, defaults) in `backend/app/config.py`: `RAG_STAGE_TRACE_ENABLED` True, `EVIDENCE_QUALITY_ENABLED` True, `ADAPTIVE_RAG_ROUTER_ENABLED` True, `CORRECTIVE_RETRIEVAL_ENABLED` True, `THIN_EVIDENCE_POLICY_ENABLED` True, `CROSS_ENCODER_RERANK_ENABLED` False.
- Caps: 1 corrective round, 1 extra hop, 3 follow-up queries, 1 repair. `RAG_OPTIONAL_STAGE_BUDGET_MS` default 3000 shared by the extra hop and the corrective round.
- Every retrieval the new stages issue passes the caller's `allowed_groups`. Trace holds no query text. Regular-user payloads stay behind `public_payload.public_done_event` (allowlist; do not add fields there).
- With every new flag off, behavior is identical to today. Existing suites must pass unchanged.
- `sufficient` is never stricter than today's signals (spec "Meaning of sufficient"). Reference mode is untouched for sufficient-evidence requests.
- Do not read `.env`. Preserve existing uncommitted work (`config.py`, evaluation modules, `NEXT_SESSION.md` have user edits: only add lines/sections). Per `AGENTS.md` and the session rules, **do not commit**; each task ends with `git diff --check` and a diff review instead. Record tests as passed only when they completed.

## Review Focus

- A user whose groups exclude a document: lightweight probe, extra hop, and corrective retries never surface it (tests in Tasks 3 and 4).
- Zero retrieval results through every new path: no crash, no generate call when thin, abstain (Task 5).
- Questions with attachments are never lightweight, thin, or abstained (Task 5).
- A query packed with identifiers and an exhausted budget: hop capped at 3 queries, stages skipped, trace says so (Tasks 3, 4).
- Stream and non-stream parity: abstain through `stream_query` yields one `done` with the same `source_type`, free of token usage; no trace in the public payload (Tasks 1, 5).

---

### Task 1: Flags, test pins, StageTrace, pipeline timing

**Files:**
- Modify: `backend/app/config.py` (add the settings below next to `REFERENCE_MODE_ENABLED`, line ~201)
- Modify: `backend/tests/conftest.py` (two fixtures)
- Create: `backend/app/services/rag_stages/__init__.py`, `backend/app/services/rag_stages/trace.py`
- Modify: `backend/app/services/rag_service.py` (`_answer_pipeline`)
- Test: `backend/tests/test_rag_stage_trace.py`

**Interfaces:**
- Produces settings: the six flags above plus `RAG_OPTIONAL_STAGE_BUDGET_MS: int = 3000`, `RAG_LIGHTWEIGHT_TOP_K: int = 10`, `RAG_MAX_EXTRA_HOPS: int = 1`, `RAG_MAX_HOP_QUERIES: int = 3`, `RAG_MAX_CORRECTIVE_ROUNDS: int = 1`, `CROSS_ENCODER_MODEL: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"`, `CROSS_ENCODER_CANDIDATES: int = 20` (same `os.getenv(...)` style as neighbors).
- Produces `trace.py`: `class StageTrace` with `__init__(self, trace_id: Optional[str] = None, optional_budget_ms: Optional[float] = None)`, attribute `trace_id: str`, `stage(self, name: str, *, optional: bool = False) -> ContextManager[None]`, `note(self, **fields: Any) -> None`, `optional_budget_left(self) -> bool`, `as_dict(self) -> Dict[str, Any]` returning `{"trace_id", "stages_ms": {name: float}, "optional_ms": float, "notes": {...}}`; `new_trace() -> StageTrace` (budget from `settings.RAG_OPTIONAL_STAGE_BUDGET_MS`; trace id from the request id contextvar in `main.py`/`capacity.py` if one exists, else `uuid.uuid4().hex`).
- Stage names used by later tasks: `retrieval`, `evidence_quality`, `corrective`, `hop`, `generation`, `verification`.
- conftest fixtures: autouse `_rag_stages_off` sets the five default-on flags to False via `monkeypatch.setattr(settings, ...)`; opt-in `rag_stages_on` sets them True.

- [ ] **Step 1: Write failing tests** in `test_rag_stage_trace.py`: `test_stage_trace_records_ms_per_stage` (sleep 10 ms in `stage("retrieval")`, assert `as_dict()["stages_ms"]["retrieval"] > 0`); `test_optional_budget_exhausts` (`StageTrace(optional_budget_ms=1)`, a 20 ms `stage("hop", optional=True)` → `optional_budget_left()` is False, a fresh trace is True); `test_notes_are_json_serialisable` (`json.dumps(trace.as_dict())` works after `note(route="hybrid", hops=0)`); `test_flag_defaults` (`Settings.model_fields[name].default` equals the Global Constraints defaults); `test_pipeline_attaches_trace_when_enabled` (`rag_stages_on`, `offline_rag()`, `rag_service.process_query(db=MagicMock(), query=RAG_QUESTION)`: `result["diagnostics"]["stage_trace"]["stages_ms"]` has `retrieval`, `generation`, `verification` and `result["validation_audit"]["stage_trace"]["trace_id"]` equals the diagnostics one); `test_pipeline_has_no_trace_when_disabled` (default fixture: `"stage_trace" not in result["diagnostics"]`); `test_public_done_event_never_contains_trace` (event with `stage_trace` in `diagnostics` and `validation_audit`; `json.dumps(public_done_event(event))` contains neither `stage_trace` nor the trace id).
- [ ] **Step 2:** Run `python -m pytest backend/tests/test_rag_stage_trace.py -v` → FAIL (module/settings missing).
- [ ] **Step 3:** Implement settings, conftest fixtures, `trace.py`. In `_answer_pipeline` create `trace = new_trace()` at the top and wrap retrieval, generation and `_finalize_answer` in `trace.stage(...)` (no `yield` inside any `with`). When `settings.RAG_STAGE_TRACE_ENABLED`, put `trace.as_dict()` under `diagnostics["stage_trace"]` and `validation_audit["stage_trace"]` in the final return and log one line `[RAG] stage_trace id=<id> stages_ms=<...>` (no query text).
- [ ] **Step 4:** Run the new file plus `backend/tests/test_rag_hot_path_loops.py backend/tests/test_scholar_latency.py backend/tests/test_adaptive_rag_pipeline.py` → PASS.
- [ ] **Step 5:** `git diff --check`; review the diff.

### Task 2: Evidence quality stage (dedupe, release check, coverage, `sufficient`)

**Files:**
- Create: `backend/app/services/rag_stages/evidence_quality.py`
- Modify: `backend/app/services/rag_service.py` (in `_answer_pipeline`, right after `internal_conf = internal_confidence_data["confidence"]` ~line 1555 and before `auto_compare_trigger`)
- Test: `backend/tests/test_rag_evidence_quality.py`

**Interfaces:**
- Consumes: `StageTrace`; `context_packing_service.detect_modules(text) -> List[str]` and its near-duplicate check; `RetrievalService.extract_technical_identifiers(text) -> List[str]`.
- Produces: `@dataclass MissingItem(kind: str, value: str)` (`kind` in `"aspect" | "identifier" | "module"`); `@dataclass EvidenceAssessment(passages: List[dict], sufficient: bool, missing: List[MissingItem], release_conflicts: List[str], duplicates_removed: int)`; constant `RELEASE_CONFLICT_PENALTY = 0.85`; `assess_evidence(query: str, passages: List[dict], aspect_results: List[dict], confidence_data: dict) -> EvidenceAssessment`.

- [ ] **Step 1: Write failing tests:** `test_near_duplicates_removed_keeping_higher_score` (`duplicates_removed == 1`, kept passage has the larger `rerank_score`); `test_release_conflict_downranks_not_drops` (query names "S/4HANA 2023", passage text names "S/4HANA 1909": passage present, `release_conflict` True, `rerank_score` multiplied by `RELEASE_CONFLICT_PENALTY`; a passage naming no release is untouched); `test_sufficient_false_when_confidence_signal_weak` (`should_trigger_tavily=True`); `test_sufficient_false_when_aspect_has_zero_passages`; `test_sufficient_true_otherwise`; `test_identifier_gap_is_advisory` (query has `DFKKOP`, no passage does → `MissingItem("identifier","DFKKOP")` in `missing` while `sufficient` stays True); `test_pipeline_notes_sufficiency` (`rag_stages_on`, `offline_rag()` → `diagnostics["stage_trace"]["notes"]["evidence_sufficient"] is True`, answer unchanged vs flags off).
- [ ] **Step 2:** Run the file → FAIL.
- [ ] **Step 3:** Implement `assess_evidence`. `sufficient` = not `confidence_data["should_trigger_tavily"]` and `confidence_data["confidence"] >= settings.INTERNAL_EVIDENCE_THRESHOLD` and every `aspect_results` row has `evidence_count > 0`. Missing items: aspects with zero passages, query identifiers absent from all passage text, packing-detected modules in the query absent from all passage text. Release tokens: reuse a release extractor from `sap_identifier_validator` if it exposes one, else a small regex in this module. Returned passages sorted by `rerank_score` (fall back to `score`) descending. Wire in: when `EVIDENCE_QUALITY_ENABLED`, replace `top_kb_chunks` with `assessment.passages` and `trace.note(evidence_sufficient=..., missing=len(...), duplicates_removed=..., release_conflicts=...)` inside `trace.stage("evidence_quality")`. Keep `assessment` in a local for Tasks 4 and 5.
- [ ] **Step 4:** Run the new file + Task 1 file + `test_rag_pipeline_v2.py test_grounded_contract_and_packing.py` → PASS.
- [ ] **Step 5:** `git diff --check`; review diff.

### Task 3: Adaptive router (lightweight, hybrid, bounded multi-hop)

**Files:**
- Create: `backend/app/services/rag_stages/adaptive_router.py`
- Modify: `backend/app/services/query_router.py` (add `retrieval_mode: Optional[str] = None` to `QueryRoutingDecision`)
- Modify: `backend/app/services/rag_service.py` (`_retrieve_aspect_evidence` gets `mode: Optional[str] = None, trace: Optional[StageTrace] = None`; SIMPLE_SAP fast paths in `process_query` ~line 1272 and `stream_query` ~line 2260; `_answer_pipeline` passes `mode`/`trace`)
- Test: `backend/tests/test_rag_adaptive_router.py`

**Interfaces:**
- Produces: `class RetrievalMode(str, Enum)` with `LIGHTWEIGHT="lightweight"`, `MULTI_HOP="multi_hop"`, `HYBRID="hybrid"`; `choose_mode(route: QueryRoute, aspects: List[str]) -> RetrievalMode` (SIMPLE_SAP → LIGHTWEIGHT; more than one aspect → MULTI_HOP; everything else, including technical single-aspect questions, → HYBRID; the trace notes `technical=True` when the query has identifiers); `plan_extra_hop(aspect: str, passages: List[dict], queried: Set[str], max_queries: int) -> List[str]` (queries are `f"{identifier} {aspect}"` for identifiers found in passages but not in the aspect or `queried`, at most `max_queries`); `simple_has_evidence(retrieve: Callable, rerank: Callable, assess: Callable, db, query: str, allowed_groups) -> bool` (retrieves with `top_k=settings.RAG_LIGHTWEIGHT_TOP_K`, reranks to 3, true when internal confidence ≥ `INTERNAL_EVIDENCE_THRESHOLD`).
- Lightweight pipeline pass: the pipeline retrieves with the same `top_k` and query as the probe so `hybrid_search`'s query cache serves the second call; no aspect splitting; `rerank_top_k=3`.

- [ ] **Step 1: Write failing tests:** `test_choose_mode_table`; `test_plan_extra_hop_caps_and_dedupes` (5 identifiers in passages, `max_queries=3` → 3 queries each containing an identifier and the aspect; identifiers already in `queried` excluded; no new identifiers → `[]`); `test_extra_hop_passes_allowed_groups` (spy `retrieve` records `allowed_groups`; every call incl. the hop equals `frozenset({"g1"})`); `test_hop_skipped_when_budget_spent` (trace budget 0 → only the per-aspect retrieve calls); `test_hop_queries_never_exceed_cap_with_many_identifiers`; `test_simple_question_with_evidence_retrieves_and_cites` (`rag_stages_on`, `offline_rag()`, query "What is Convergent Invoicing?" via `process_query`: `calls["retrieve"] >= 1`, `calls["generate"] == 1`, `citations` non-empty); `test_simple_question_without_evidence_keeps_direct_answer` (`rows=[]`, patch `llm_service.generate_simple_sap_reply` → `source_type == "direct_llm"`, `calls["generate"] == 0`); `test_simple_question_stays_direct_with_flag_off` (default fixture: `calls["retrieve"] == 0`); `test_stream_query_simple_question_cites` (same as the retrieval test through `stream_query`, final event is `done` with citations).
- [ ] **Step 2:** Run the file → FAIL.
- [ ] **Step 3:** Implement the module and wiring. In both fast-path conditions add `and not (settings.ADAPTIVE_RAG_ROUTER_ENABLED and adaptive_router.simple_has_evidence(...))`; when evidence exists set `routing_decision.retrieval_mode = "lightweight"` and fall through to `_answer_pipeline`. In `_retrieve_aspect_evidence` honor `mode`: LIGHTWEIGHT retrieves once, one aspect, rerank top 3; MULTI_HOP runs today's per-aspect loop then, inside `trace.stage("hop", optional=True)` and only while `optional_budget_left()`, issues `plan_extra_hop` queries per aspect (at most `RAG_MAX_EXTRA_HOPS` rounds, `RAG_MAX_HOP_QUERIES` queries in total), merges by `chunk_id` keeping the higher rerank score. Record `trace.note(route_mode=..., hops=...)`. MIXED_QUERY keeps today's behavior (not in scope).
- [ ] **Step 4:** Run the file + `test_query_router.py test_rag_hot_path_loops.py test_scholar_latency.py test_rag_stream_authorization.py test_adaptive_rag_pipeline.py test_intent_analysis.py` → PASS.
- [ ] **Step 5:** `git diff --check`; review diff.

### Task 4: Corrective retrieval

**Files:**
- Create: `backend/app/services/rag_stages/corrective_retrieval.py`
- Modify: `backend/app/services/rag_service.py` (`_answer_pipeline`, between the Task 2 assessment and `auto_compare_trigger`)
- Test: `backend/tests/test_rag_corrective_retrieval.py`

**Interfaces:**
- Consumes: `EvidenceAssessment`, `MissingItem`, `StageTrace`.
- Produces: `corrective_queries(query: str, missing: List[MissingItem], max_queries: int = 3) -> List[str]` (deterministic: aspect text plus missing identifiers/modules; never equal to `query`; at most `max_queries`); `run_corrective_round(retrieve: Callable, rerank: Callable, db, query: str, assessment: EvidenceAssessment, passages: List[dict], allowed_groups, trace: StageTrace) -> List[dict]` returning passages merged by `chunk_id`, each new one tagged `corrective=True`.
- Pipeline: runs once (`RAG_MAX_CORRECTIVE_ROUNDS`) when `CORRECTIVE_RETRIEVAL_ENABLED`, `not assessment.sufficient`, and `trace.optional_budget_left()`; afterwards recompute `compute_internal_confidence` and `assess_evidence`, and update `aspect_results` evidence counts, so the web-fallback triggers computed next see the post-retry state. The LLM-rewrite sub-flag from the spec is deferred (YAGNI until the deterministic round is measured).

- [ ] **Step 1: Write failing tests:** `test_corrective_queries_deterministic_and_capped`; `test_round_runs_once_and_is_capped` (first `retrieve` returns `[]`; assert corrective retrieve calls ≤ 3, `trace notes corrective_rounds == 1`, no second round); `test_retry_evidence_clears_web_trigger` (retry returns rows, `WEB_FALLBACK_ENABLED` True with `search_sap_authoritative` as a mock → not called); `test_corrective_retries_pass_allowed_groups`; `test_corrective_skipped_when_budget_spent` (note `corrective_skipped == "budget"`); `test_flag_off_makes_no_extra_retrieve_calls`.
- [ ] **Step 2:** Run the file → FAIL.
- [ ] **Step 3:** Implement and wire inside `trace.stage("corrective", optional=True)`.
- [ ] **Step 4:** Run the file + Tasks 1–3 files + `test_rag_pipeline_v2.py test_llm_web_fallback_chain.py` → PASS.
- [ ] **Step 5:** `git diff --check`; review diff.

### Task 5: Thin-evidence policy (strict override, evidence-limited, abstain, billing)

**Files:**
- Create: `backend/app/services/rag_stages/mode.py`, `backend/app/services/rag_stages/thin_evidence.py`
- Modify: `backend/app/services/rag_service.py` (`_finalize_answer` line ~495, the check at ~1725, `_answer_pipeline`, new `_abstain_payload`)
- Modify: `backend/app/services/llm_service.py` (line ~321, the function that returns `REFERENCE_MODE_ENABLED`)
- Modify: `backend/app/api/messages.py` (free-answer checks at ~1231 and ~1451, plus any other `"refusal"` metering condition found by grep)
- Check: frontend handling of unknown `source_type` (grep `refusal` in `frontend/src`)
- Test: `backend/tests/test_rag_thin_evidence_policy.py`

**Interfaces:**
- Produces `mode.py`: `effective_reference_mode() -> bool` (ContextVar override, else `settings.REFERENCE_MODE_ENABLED`); `strict_grounding(active: bool) -> ContextManager[None]` (when `active`, `effective_reference_mode()` is False inside; never wrap a `yield`).
- Produces `thin_evidence.py`: `is_thin(assessment_sufficient: bool, has_attachments: bool, web_has_evidence: bool, comparator_has_winner: bool) -> bool` (false when attachments or web/comparator evidence exist); `usable_passages(passages: List[dict]) -> List[dict]` (drops `retrieval_gap` markers); `INSUFFICIENT_EVIDENCE_RESPONSE: str` (plain "not enough in approved sources" wording, no invented specifics); `INSUFFICIENT_SOURCE_TYPE = "insufficient_evidence"`; `FREE_SOURCE_TYPES = frozenset({"refusal", INSUFFICIENT_SOURCE_TYPE})` used by `messages.py`.
- Pipeline: after selection and before generation, `thin = settings.THIN_EVIDENCE_POLICY_ENABLED and is_thin(...)`. Thin with no `usable_passages` → return `_abstain_payload(...)` before any LLM call (`source_type="insufficient_evidence"`, `verification_status="insufficient"`, empty citations, trace attached when enabled). Thin with passages → wrap `_generate_grounded_answer` and `_finalize_answer` (and the retry generation) in `with strict_grounding(True)`; use a local `strict = thin or not settings.REFERENCE_MODE_ENABLED` at ~1725. Replace the three `REFERENCE_MODE_ENABLED` reads with `effective_reference_mode()` (the ~1725 one with `strict`).

- [ ] **Step 1: Write failing tests** (use `offline_rag`, force thinness with `patch.object(evidence_selection_service, "compute_internal_confidence", return_value={"confidence": 0.2, "should_trigger_tavily": True, "signals": {}, "reason": ""})`; this module is not in `_STRICT_GROUNDING_MODULES`, so Reference mode is on): `test_thin_request_generates_and_finalizes_strictly` (record `effective_reference_mode()` inside the fake generate: False for thin, True for a well-supported run); `test_abstain_when_no_usable_evidence` (`rows=[]`, web off: `source_type == "insufficient_evidence"`, `calls["generate"] == 0`, `citations == []`, answer equals `INSUFFICIENT_EVIDENCE_RESPONSE`); `test_attachments_never_thin_or_abstained` (empty KB, one attachment: generate called, not abstain); `test_web_evidence_fills_gap_so_not_thin` (web mock returns one approved passage → generation runs in Reference mode); `test_evidence_limited_when_strict_gate_fails` (patch `grounding_service.verify_answer` to fail the gate: answer carries the existing unverified notice from `_publish_unverified`, `verification_status != "verified"`, `calls["repair"] == 1`); `test_flag_off_keeps_reference_mode_for_thin_evidence`; `test_stream_query_abstain_parity` (one `done` event, `source_type == "insufficient_evidence"`); `test_scholar_stream_charges_nothing_for_abstain_and_refusal` (adapt `test_token_savings.py::test_a_declined_question_costs_no_tokens_and_shows_no_savings` to the Scholar handler for both free source types: no `token_usage`/`token_balance` in `done`, `_charge_tokens` not called, stored `tokens_used` NULL; an evidence-limited answer still charges).
- [ ] **Step 2:** Run the file → FAIL.
- [ ] **Step 3:** Implement as described. If the frontend switches on `source_type` and mishandles an unknown value, add `insufficient_evidence` there with a test and run `npx tsc -p tsconfig.app.json --noEmit` and `npx vitest run src` in `frontend/`.
- [ ] **Step 4:** Run the file + Tasks 1–4 files + `test_reference_mode.py test_token_savings.py test_llm_web_fallback_chain.py test_audit_rag_pipeline.py test_rag_generation_unavailable.py test_chat_modes.py` → PASS.
- [ ] **Step 5:** `git diff --check`; review diff.

### Task 6: Optional cross-encoder reorder

**Files:**
- Create: `backend/app/services/rag_stages/cross_encoder.py`
- Modify: `backend/app/services/reranking_service.py` (`rerank_kb`, end)
- Test: `backend/tests/test_rag_cross_encoder.py`

**Interfaces:**
- Produces: `_load()` (lazy singleton `sentence_transformers.CrossEncoder(settings.CROSS_ENCODER_MODEL)`, local files only); `reorder(query: str, ranked: List[dict]) -> Optional[List[dict]]` (scores the first `CROSS_ENCODER_CANDIDATES` with `model.predict([(query, chunk_text), ...])`, returns them reordered by that score with `cross_encoder_score` added; `rerank_score` values and the returned `top_kb_score` stay unchanged so thresholds keep their meaning; returns `None` on any load/inference failure, logged once).
- `rerank_kb` calls `reorder` only when `CROSS_ENCODER_RERANK_ENABLED` and keeps its current order on `None`.

- [ ] **Step 1: Write failing tests** (fake model via monkeypatching `_load`): `test_flag_off_order_unchanged`; `test_reorders_by_cross_encoder_score_keeping_rerank_scores`; `test_only_top_candidates_scored` (30 candidates, `predict` receives 20 pairs); `test_load_failure_falls_back_without_exception`.
- [ ] **Step 2:** Run the file → FAIL.
- [ ] **Step 3:** Implement. Baking the model into the backend image (`HF_HUB_OFFLINE=1`) is a documented owner action in `DEPLOYMENT.md`; do not edit the Dockerfile (cannot be built here). Flag stays off.
- [ ] **Step 4:** Run the file + `test_rag_hot_path_loops.py test_rag_pipeline_v2.py test_adaptive_rag_pipeline.py` → PASS.
- [ ] **Step 5:** `git diff --check`; review diff.

### Task 7: Documentation, offline measurement, final verification

**Files:**
- Modify: `docs/engineering-memory/NEXT_SESSION.md` (new top section; keep existing edits), `IMPLEMENTATION_MAP.md` (a row per new stage + dated note), `CHANGELOG_ENGINEERING.md`, `KNOWN_ISSUES.md` (if present: LLM-rewrite deferred, MIXED simple route unchanged, cross-encoder needs image bake), `DEPLOYMENT.md` (flag table, cross-encoder bake step)

- [ ] **Step 1:** Run every suite named in Tasks 1–6 plus the six new files with `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1`, using the project `.venv` and `python -m pytest ... -m "not live"`. If a conftest fixture needs the Postgres test database and it is down, record that as a blocker; do not mark those tests passed.
- [ ] **Step 2:** If the test corpus is reachable, run an ad-hoc scratchpad script (not committed) measuring warm retrieval/rerank p50/p95 before and after for 40 questions with flags off vs on, plus how many questions run corrective retrieval or turn thin; record numbers and limits. If the corpus is unreachable, record "not run".
- [ ] **Step 3:** Update the memory files: what changed, tests actually passed with counts, what was not verified (no live provider, Docker, cross-tenant database run, answer-quality claim), the abstain billing call, and next steps.
- [ ] **Step 4:** `git diff --check`; `git status --short` shows only intended files plus the pre-existing dirty files; review the full diff.
