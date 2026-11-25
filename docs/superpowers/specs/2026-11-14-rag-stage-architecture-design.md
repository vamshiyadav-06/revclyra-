# Scholar RAG: staged architecture (A–H) integration, design

Date: 2026-11-14. Status: draft for owner approval. Branch: `security-remediation-20261109-hardening`.

## Intent and why

The owner supplied an 8-stage RAG architecture diagram (A ingestion, B query understanding, C retrieval, D evidence quality, E corrective retrieval, F answer generation, G claim verification, H response, plus a production quality layer) and asked for it to be implemented in the existing Scholar (RAG) pipeline "with seamless integration, improved performance, and compatibility with current functionality".

Most of the diagram already exists in `backend/app/services/rag_service.py` (`_route_with_intent`, `_retrieve_aspect_evidence`, `_answer_pipeline`, `_finalize_answer`) and its collaborators. This work adds the missing stages and wires them in. It does not rebuild what exists.

Owner decisions made in conversation:
- **Thin-evidence behavior (option A):** strict verify/repair/abstain (stages G and H) apply only when evidence is thin. Well-supported answers keep today's Reference mode (the model may correct references and fill gaps).
- **Build approach (option 1):** new small stage services, each behind its own flag, called at the existing seams of `_answer_pipeline`. No rewrite of the pipeline.

## Stage-to-code map (current state, then the change)

| Stage | Today | Change |
|---|---|---|
| A Ingestion | `ingestion/ingest.py`, `document_processing_service.py`: hash-idempotent, structure-aware chunks, embedding provenance | none (see non-goals) |
| B Understanding | auth/group filter, `conversation_memory_service`, `intent_analyzer`, `query_router`. Simple questions bypass retrieval; everything else takes one hybrid path | new **adaptive router** (below) |
| C Retrieval | `retrieval_service` (dense + BM25 + exact SAP-ID, RRF), `reranking_service.rerank_kb` (multi-signal, not a cross-encoder), aspect splitting in `_retrieve_aspect_evidence` | lightweight and bounded multi-hop modes; optional cross-encoder |
| D Evidence quality | `evidence_selection_service`, `compute_internal_confidence`, `_ensure_aspect_coverage`; `context_packing_service` exists but is not called | new **evidence_quality** step: dedupe, source/release validation, coverage assessment, "sufficient?" decision |
| E Corrective retrieval | absent; approved web search runs when confidence is weak | new **corrective_retrieval**, ahead of the web fallback |
| F Generation | `_generate_grounded_answer`, `answer_style_router`, `llm_service` evidence bounding | use packing's coverage output (advisory); no change to prompts |
| G Verification | `grounding_service.verify_answer`, `_finalize_answer` (repair once, guard, re-verify). Skipped in Reference mode | **thin-evidence policy**: strict finalize for thin-evidence requests |
| H Response | stream/non-stream, `_publish_unverified`, `_unavailable_result` | evidence-limited response / abstain outcome |
| Quality layer | evaluation harness, request diagnostics, audit tests | **stage_trace** (timings + trace id), tenant-isolation tests for new paths |

## Goals

1. Add the missing stages as separate, individually flagged, unit-testable services.
2. Every new retrieval path (lightweight, multi-hop, corrective retry) applies the caller's `access_groups` before ranking, exactly like today's path.
3. Keep latency bounded and, for simple questions, lower. Report only what is measured offline.
4. With all new flags off, behavior is identical to today (existing suites pass unchanged).
5. Make each answer's stage path observable to admins: route, mode, rounds, per-stage ms, outcome.

## Non-goals

- Ingestion changes (table/OCR fidelity, document release versioning: the indexed version defaults to `1.0`). Stage D's release check works only on release information present in passage text and metadata.
- Rewriting `_answer_pipeline` into a stage chain; changes to auth, billing, deployment, or streaming transport.
- An admin dashboard or metrics endpoint. Stage timings go to structured logs and the admin-only diagnostics.
- Claiming quality gains. No reviewed relevance labels exist; quality metrics stay "not established" until the evaluation dataset is SME-reviewed.

## Anti-goals (a failure even if tests pass)

- Any stage exposes retrieval metadata, trace ids, scores, or unauthorized-document hints to regular users (`public_payload.py` stays the gate).
- A corrective or multi-hop query reaches documents the user's groups may not read.
- Sufficient-evidence questions get worse: more abstains or visibly slower answers than today.
- Unbounded loops: more than one corrective round, one extra hop, or one repair.

## Constraints

- FastAPI/React architecture, repo rules in `AGENTS.md`: focused regression tests per change, `git diff --check`, engineering-memory updates (`NEXT_SESSION.md`, `IMPLEMENTATION_MAP.md`, `CHANGELOG_ENGINEERING.md`), tests recorded as passed only if they completed.
- The worktree has uncommitted user work (evaluation modules, `config.py`, `NEXT_SESSION.md`, security reports). Preserve it. Add settings to `config.py` without touching the user's pending edits.
- No `.env` reads. No live providers or database were available in earlier sessions; tests run offline with stubs, and existing `conftest.py` fixtures keep the analyzer and providers offline.
- Streaming and non-streaming entry points share `_answer_pipeline`; changes there must keep both working, including detached streams and regeneration.

## Approaches considered

1. **Stage services at existing seams (chosen).** Incremental, flaggable, no behavior change when off; cost is a few more call sites in `rag_service.py`.
2. Rewrite `_answer_pipeline` as an A–H chain: rejected (risk to streaming, regeneration, documents, languages; violates the no-unrelated-refactor rule; no live tests).
3. Hide everything inside `retrieval_service`: rejected (cannot reach verify/abstain/response or expose stage metrics).

## Design

New package `backend/app/services/rag_stages/` (one module per stage; builder may choose names):

**adaptive_router**: classifies after intent analysis into `simple`, `complex`, `technical`, default `technical/hybrid`:
- *simple* (today's SIMPLE_SAP definitions and overviews): lightweight retrieval (small top-k, no aspect splitting, no rerank widening) so the answer carries citations. This replaces the retrieval-free "direct_llm, unverified" fast path when the flag is on. `SIMPLE_SAP_FAST_PATH_ENABLED` keeps its meaning for the off state.
- *complex* (multi-part, scenario and solution-design questions per `split_question_aspects`): today's per-aspect retrieval plus at most one extra hop, built from identifiers or entities found in first-round passages, at most 3 follow-up queries.
- *technical* (t-codes, tables, IDs, config paths, troubleshooting, single aspect) and everything else: today's hybrid path with the exact-ID channel.
The lightweight retrieval applies the same `access_groups` as the main path. If it finds nothing above threshold, the question falls back to today's retrieval-free direct answer (unverified), never to strict thin-evidence handling, so simple questions are no worse off than today. Answers that cite retrieved documents are billed and shown like any other retrieval answer. The decision is recorded in the trace. Memory, clarification, company, small-talk, out-of-domain and document-request routes are untouched.

**evidence_quality** (after reranking, before selection): (a) dedupe near-duplicate passages (reuse `context_packing_service` dedupe); (b) source/release validation: flag, and down-rank rather than silently drop, passages whose explicit SAP release or product version conflicts with one the question names (reuse identifier/release logic in `sap_identifier_validator` and `grounding_service`); (c) coverage assessment: per question aspect, identifier, and detected module (from packing's `detect_modules`), is there a supporting passage; (d) output `sufficient` plus the list of missing items. Replaces the ad-hoc checks that feed `should_trigger_tavily`; the existing thresholds (`INTERNAL_EVIDENCE_THRESHOLD`, `DOCUMENT_MATCH_THRESHOLD`) stay the inputs, so thresholds are not retuned.

**corrective_retrieval** (only when `sufficient` is false): one round. Build targeted queries from the missing items (deterministic first: aspect text plus missing identifiers/modules; optional LLM rewrite behind its own sub-flag to avoid an extra model call by default), retrieve with the same `allowed_groups`, merge, re-run evidence_quality. If still insufficient, the existing approved-web-search path decides on the post-retry state. Evidence-reliable check after web results reuses current external-source validation.

**Meaning of "sufficient" (my call, keeps the anti-goal safe by construction):** `sufficient` is false only when today's signals already say evidence is weak (internal confidence below `INTERNAL_EVIDENCE_THRESHOLD`, `should_trigger_tavily`, or a question aspect with zero passages). Identifier, module, and release coverage gaps are advisory: they go to the trace, and they supply the missing-item list when corrective retrieval runs anyway, but they never flip `sufficient` by themselves. So the new decision is never stricter than today's. The builder reports, on the offline dev dataset, how many questions run corrective retrieval, and the owner can tighten it later.

**thin-evidence policy** (G/H under option A): "thin" is decided **before generation**, after stage E and after the existing pre-generation web fallback, and means evidence_quality is still not sufficient at that point. If web evidence filled the gap, the request is not thin. Scholar already never streams a draft before verification (F-03), so deciding before generation adds no new buffering and no extra generation call; the only regeneration is the existing strict-mode grounding retry, which is reached through the per-request strict flag instead of the global `REFERENCE_MODE_ENABLED` (line 495 and the check near line 1725). The late web path after all LLM tiers fail is unchanged. For a thin request only, finalize in strict mode (repair once, deterministic guard, re-verify; implemented by passing a per-request `strict` override to `_finalize_answer` instead of reading the global `REFERENCE_MODE_ENABLED`). Outcomes: verified answer; **evidence-limited response** (supported parts plus a plain statement of what could not be confirmed; today's `_publish_unverified` is the base); or **abstain** when no usable evidence exists after retrieval, retry and web (a clear "not enough in approved sources" message, no invented specifics). Sufficient-evidence requests keep Reference mode untouched.

**stage_trace**: a small context object created per request (trace id = the existing request id when the path has one, otherwise a fresh random id), records per-stage elapsed ms, route/mode, hop and retry counts, evidence counts and outcome. It holds no query text. Written to the existing `diagnostics`/`validation_audit` (admin-only, stripped by the API layer, same retention as those today) and a structured log line keyed by the query hash the RAG logs already use (no new hashing scheme).

**Time budget (my call):** the optional retrieval stages (extra hop plus corrective round together) share `RAG_OPTIONAL_STAGE_BUDGET_MS`, default 3000; once spent, remaining optional stages are skipped and the trace records it. They are local retrieval and normally take tens of ms. Generation and web search keep their existing timeouts.

**Billing and outcomes (my call):** no change to billing rules. An evidence-limited answer is generated content and is metered like any normal answer. An abstain is free with no savings popup, like a declined question; if needed, its `source_type` is added to the existing free-answer check and nothing else in metering changes.

**Rollout and rollback (my call):** the global flags are the rollback; there is no per-tenant or per-user override and no "answer anyway from model knowledge" option for a thin request. An abstain happens only when no usable evidence exists after retrieval, retry and web; when some evidence exists the user gets an evidence-limited answer.

**Context packing**: `context_packing_service` is used only for dedupe and module-coverage output (advisory). Its token-budget truncation does not replace `llm_service`'s evidence bounding, so generation inputs do not change silently. (My call; revisit after measurement.)

**Optional cross-encoder** (last phase, off by default): `CROSS_ENCODER_RERANK_ENABLED`; scores the top rerank candidates with a small cross-encoder, falling back to the current `rerank_kb` on load or inference failure. Needs the model baked into the backend image with `HF_HUB_OFFLINE=1`; cannot be verified here (disk, no image build).

## Flags and defaults (my calls, owner may flip)

**Amendment 2026-11-16 (owner asked for the rollout issues to be fixed before merge): `THIN_EVIDENCE_POLICY_ENABLED` now defaults to Off**, because its reach is unmeasured (see DEPLOYMENT.md "Known limits"); the text below is the original approved wording.

On: `RAG_STAGE_TRACE_ENABLED`, `EVIDENCE_QUALITY_ENABLED`, `ADAPTIVE_RAG_ROUTER_ENABLED`, `CORRECTIVE_RETRIEVAL_ENABLED`, `THIN_EVIDENCE_POLICY_ENABLED`. Off: `CROSS_ENCODER_RERANK_ENABLED`, LLM-based corrective rewrite. Caps: 1 corrective round, 1 extra hop, 3 follow-up queries, 1 repair. Existing tests are pinned with a conftest fixture (like the intent-analyzer and strict-grounding pins) so legacy suites run with the new flags off; new tests enable them.

## Delivery order (each phase shippable on its own, with tests and memory updates)

1. stage_trace + evidence_quality + packing coverage (no behavior change beyond diagnostics and the sufficient decision).
2. adaptive router: lightweight and technical paths, bounded multi-hop.
3. corrective retrieval.
4. thin-evidence policy (strict override, evidence-limited, abstain).
5. cross-encoder (optional, flagged).

## Verification plan

- Unit tests per stage; pipeline tests with stubbed retrieval/LLM covering each route, thin vs sufficient evidence, caps (no second round/hop/repair), streaming and non-streaming parity, regeneration, document requests, flags-off equivalence.
- Security: tests that lightweight, hop, and corrective retrievals pass `allowed_groups` (a document outside the groups never appears in evidence, citations or traces); regular-user payloads contain no trace/diagnostic fields.
- Existing suites that cover this area must still pass (`test_adaptive_rag_pipeline`, `test_rag_pipeline_v2`, `test_reference_mode`, `test_scholar_latency`, `test_rag_hot_path_loops`, `test_rag_stream_authorization`, grounded contract/packing, intent and router suites).
- Offline before/after timing of retrieval-side stages on the test corpus (same method as the 2026-11-09 audit), with limits stated. No end-to-end latency or answer-quality claim without a live or staging run.

## Risks and open assumptions

- Under A, a question the knowledge base and approved web cannot support now gets an evidence-limited answer or abstain instead of a Reference-mode answer from model knowledge. This is intended but is a visible behavior change.
- Simple questions now retrieve (cost: a retrieval pass of tens of ms warm per earlier measurement; benefit: citations). Not measured against the live corpus.
- Release validation depends on release text in passages; the indexed document version is a constant, so it will miss version conflicts not stated in the text.
- Token metering (abstain free, evidence-limited metered) is my call, see Design; it may need a one-line addition to the free-answer check.
- Live behavior, Docker image, and cross-tenant database checks remain unverifiable in this environment.

## Left to the builder

Module names and file layout; exact heuristics for "sufficient", release conflict, and missing-item extraction (within the flags and caps above); wording of evidence-limited and abstain messages; trace field names; how conftest pins are structured; frontend needs (none expected, since new outcomes reuse existing `source_type` and verification fields; builder confirms which `source_type` values the frontend and admin views handle).
