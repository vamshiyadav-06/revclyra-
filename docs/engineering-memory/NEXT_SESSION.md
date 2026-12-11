# Next session handover

## Super Admin approver + workflow test (2026-12-11) - DONE, UNCOMMITTED

- **Account:** `vamshiyadav1905@gmail.com` is now a Super Admin in the **eval DB only** (id `5b6557ed-…`). Its password is random and unset; the owner must run `.\.venv\Scripts\python.exe backend\scripts\set_admin_password.py vamshiyadav1905@gmail.com` (hidden prompt, at least 12 characters). The existing `admin@revclyra-local.dev` row is unchanged (digest comparison).
- **Code:** status flags `email.sender_is_recipient` and `email.recipients_without_admin`, with an admin-page warning; `.env.example` sender-mailbox note. One new test each in backend and frontend.
- **Workflow test** on the throwaway copy `revclyra_emb_sa_e2e_1211` (kept): **26/26 checks passed**, as the new account with a separate sender address and no real mail server. Report §15.11 has the details.
- **Verification:** backend 2808 passed, 0 failed; frontend 487 passed; tsc 0; lint 0; build OK.
- **Current eval `.env`:** `KI_EMAIL_FROM` equals the approver address. The admin page now shows "Refused: KI_EMAIL_FROM is also an approver address". Email approval needs a separate sender mailbox plus its app password, then `KI_EMAIL_PROVIDER=smtp_imap`.
- **Found, not changed:** `admin@revclyra-local.dev` set the eval source `sap-brim` to admin_upload + authorized through the admin page (audit 2026-12-10 11:48–11:49 and 2026-12-11 05:16 UTC). It is still **disabled**; left as the owner set it.
- **Side effects:** the test run wrote `knowledge_base/documents/knowledge-updates/BRIM-UPD-0001/` (moved to the scratchpad; `.gitkeep` intact). The dev backend was restarted on the eval DB.
- **Unverified:** live Gmail SMTP/IMAP; Gmail-to-Gmail Authentication-Results content.

## Knowledge Intelligence (2026-12-10, third pass) - DONE, UNCOMMITTED

**Outcome.** Approval-based SAP knowledge updates were added inside the existing app. Report: `docs/CODEBASE_OVERHAUL_REPORT_2026-12-10.md` **§15**, with gates 19–21 in §14. The production decision is unchanged: **NO-GO for production, GO for staging**. Code map: `IMPLEMENTATION_MAP.md`, top entry. The feature is **off by default** (`KI_ENABLED=False`); email is `disabled`; all 14 catalogue sources are disabled and unauthorized.

**Verification.**
- Backend full suite (`-m "not live and not external_corpus"`): **2807 passed, 0 failed**, 11 skipped, 8 deselected (206 s); baseline 2738 + 69 new.
- One earlier full run had 1 failure: test F found a Knowledge Intelligence document left in the test DB by a previous run. The cause was not provable because teardown deleted the evidence. Fixed in the tests: test C asserts its threads finished and both start calls returned, and the fixture removes leftover KI documents before as well as after each test. The next full run passed.
- Knowledge Intelligence tests: 69 (scenarios A–K plus unit tests; fixtures with stub embeddings and a fake mail transport).
- Frontend: 72 files, 486 passed; tsc 0; lint 0; build passed (entry 79.9 kB).
- Migration 0026: upgrade, downgrade and upgrade passed on a scratch DB (dropped afterwards); `alembic check` shows no drift for the new objects (the pre-existing drift is unchanged).
- ruff F/E9 clean on the new files.
- **Live** (scenarios A, J, I; E partly): BGE-M3 and a real LLM on the isolated DB copy `revclyra_emb_ki_live_test`, kept as evidence. It holds the synthetic "Lumen Harbor" fixture note as BRIM-UPD-0001, now ROLLED_BACK. Before: no answer (kb 0.70). After publication, with no restart: answer cites the new fact (kb 0.94, grounding 0.94). After rollback: gone again. Driver scripts were in the session scratchpad (`kilive/`); they are not needed to reproduce, see report §15.9 step 6.
- **Not live:** email (no credentials), SAP sources (none authorized).

**Defects found and fixed this pass.**
- The relevance gate's absolute 0.45 cosine floor was uncalibrated for BGE-M3 and blocked a relevant update. It is now rank-based (top `KI_PROBE_TOP_K`), with a 0.30 degenerate-content floor. The probe uses the longest opening sentence, and the regression detail reports `hit_rate_measured`.
- Merging `kb_state` into the access-groups query broke 26 stand-in-session tests, so it is a separate guarded query (`_hidden_document_ids`).

**Side effects.**
- Dev backend restart migrated the **eval DB to 0026** (`AUTO_MIGRATE`, additive; 9 docs active, 746 chunks intact).
- Dev servers are running again: backend on 8000 (eval DB) and Vite on 5173.

**Open (needs owner or infrastructure).**
1. Decide whether to enable the feature (staging first; report §15.9).
2. Mailbox credentials and `KI_EMAIL_TRUSTED_AUTHSERV_ID`. In production, an egress rule for SMTP/IMAP: the hardened stack has none, since Squid allows HTTPS only.
3. Record agreements and permissions for any SAP source before enabling it.
4. Rollback runbook: code older than 0026 ignores `kb_state` (see `docs/runbooks/PRODUCTION_ROLLBACK.md` step 3).
5. Unverified assumptions:
   - SMTP STARTTLS/SSL and IMAP have not run against a real provider.
   - Gmail and Outlook Authentication-Results formats are parsed per RFC 8601 and the test fixtures, not observed live.
   - Long-running behaviour (days of hourly ticks, many sources) is untested; the hard-kill lease takeover (about 75 s here, 120 s lease) was observed once.
6. Nothing is committed.

## Production-readiness second pass (2026-12-10) - DONE, UNCOMMITTED

**Outcome.** The same report was updated (`docs/CODEBASE_OVERHAUL_REPORT_2026-12-10.md` §1, §5–§14). Decision: **NO-GO for production, GO for staging.** Backend **2738 passed, 0 failed**, 11 skipped, 8 deselected (234 s). Frontend 71 files / **476 passed**; tsc 0; **lint 0 warnings** (from 36; no suppressions); build passed; **entry chunk 78.15 kB** (from 509.37). pip-audit 0, npm audit 0. A Linux pip-compile of the lock gave identical versions and hashes (via sets equal). `git diff --check` clean.

**Defects fixed (each with a regression test, verified red then green):**
- Backend had direct internet egress (compose `internal` network now internal; new `edge` network for Caddy).
- The E2E overlay answered nothing under production env (`LLM_OPENROUTER_MODELS: stub/model`).
- DB pool exhaustion at 50 users (`answer_capacity` releases the request connection before queueing).
- Restore rehearsals failed on the pgvector extension.
- The KB admin page's SSE refresh used a stale tab and search.
- Dev pins and the Dockerfile were in the image.
- Also: `python-dotenv` declaration dropped (unused); VBRK/VBRP/VBAK/VBAP marked SME approval PENDING after DDIC check.

**Gate stack.** Compose project `revclyra-gate1210`, **stopped with volumes kept**.
- Location: env and drill files are in `D:\revclyra-gate-1210\`, outside the repo. The admin password was rotated after it was accidentally echoed once; the current one is in `gate-admin.txt`.
- Contents: 50 synthetic load users, 3 synthetic SAP PDFs, test chats, encrypted backups.
- Settings: `gate.env` raises only the login/auth rate limits for the load test.
- Compose command: `docker compose --env-file D:/revclyra-gate-1210/gate.env -f docker-compose.prod.yml -f docker-compose.e2e.yml -f D:/revclyra-gate-1210/compose.gate.yml ...`. Never run `down -v`.

**Open for next session.**
1. Staging on target infrastructure: run the gate procedure in report §13.
2. Real-provider load test (needs owner approval for provider spend).
3. Off-host backup upload and cron; alert delivery.
4. Rollback rehearsal with two tagged releases.
5. Owner decisions: container vulnerabilities, credential triage. SAP SME sign-off of the registry entries.
6. Nothing is committed.

**Host notes.**
- Docker Desktop crashed once under memory pressure. It is installed at `C:\Users\yuvar\AppData\Local\Programs\DockerDesktop`, not Program Files. The gate stack recovered by itself.
- The test Postgres container `revclyra-emb-hardening-pg` has no restart policy: start it before running the backend suite.
- To reclaim WSL memory between heavy steps: `docker run --rm --privileged alpine sh -c 'sync; echo 3 > /proc/sys/vm/drop_caches'`.
- The production backup scripts need a Linux host. On Windows, run them in `docker:28-cli` with the socket mounted (see `D:\revclyra-gate-1210\drill.sh`).
- `npm test` excludes `e2e/**`. Bare `npx vitest run` also collects the Playwright specs and reports 2 false file failures.

**Unverified assumptions.**
- The load numbers use a near-instant fake provider.
- The TLS check used Caddy's internal CA.
- The rollback path was not exercised.
- The 25-user rerun after the fix was slower than the first run (cold restart). It was not repeated.

## Codebase overhaul request (2026-12-10) - DONE, UNCOMMITTED (owner chose phased work with a pause before deletions)

**Outcome.** Consolidated report: `docs/CODEBASE_OVERHAUL_REPORT_2026-12-10.md`. Final backend suite: **2734 passed, 0 failed**, 11 skipped, 8 deselected. Frontend: 71 files / 474 tests; tsc clean; lint 36 warnings / 0 errors; build passed. Audits 0/0; compose valid; one Alembic head. Verdict: still NO-GO for production.

**Open for next session.**
1. Docker image build and staging start; not possible here because of C: free space.
2. A Linux `pip-compile` to confirm the hand-edited `# via` lock comments.
3. The 2026-12-04 gates and the 2026-12-09 embedding blockers.
4. Decide on the recommendations in report §13: route code splitting, splitting large modules, consolidating routing layers, the 36 lint warnings.
5. The SME review of the VBRK/VBRP/VBAK/VBAP registry entries is still pending.
6. Nothing is committed: review `git status` / `git diff` and commit when the owner asks.

**Local runtime state.** The backend runs without `--reload` from a background shell with `HF_HOME=D:\revclyra-hf-cache` and `HF_HUB_OFFLINE=1`; Vite runs on 5173. Both stop when the Claude session ends. `.env` points at the eval DB (`revclyra_emb_eval_test`, BGE-M3); the eval DB now also holds the local admin and the test chats.

**Checkpoint.** `D:\revclyra-checkpoints\2026-12-10-pre-overhaul`: HEAD, status, `tracked-changes.patch` (verified with `git apply --check -R`) and copies of the 4 untracked files. `.env` was deliberately not copied.

**Environment.** The HF cache was moved to `D:\revclyra-hf-cache` (owner-approved) and User `HF_HOME` is set; C: now has 5.1 GB free. Shells started before the change need `HF_HOME` exported. Lint tools (ruff 0.17.6, vulture 2.16, pip-audit 2.10.0) were used from a temporary `scratch/lint-venv`, deleted at the end of the session; they are not project dependencies. The rest of `scratch/` (git-ignored) is 2026-12-09 evidence and was left in place.

**Baseline (Phase 1).**
- Backend full suite (`scratch/test-env.sh` + `--basetemp` under the scratchpad): 2711 passed, 5 failed, 11 skipped, 8 deselected, 213 s. All 5 failures pass with `RAG_DENSE_EMBEDDING_PROFILE=minilm TOP_K=50`: they are leaks of local `.env` values into tests (`conftest` does not pin these), not code defects. The code-default baseline is therefore 2716 passed.
- Frontend: 72 files / 480 tests passed; tsc 0 errors; oxlint 36 warnings / 0 errors; vite build passed (main chunk 508.81 kB warning).
- Counts: 855 tracked files; backend/app 205 files (48,882 py lines); frontend/src 234 files (20,989 non-test ts/tsx lines); docs 70 files.
- Ruff F/E9: 3 unused imports.

**Batch 1 implemented (owner approved all four deletion groups and deleting chatDrafts).**
- Archived to `D:\revclyra-archive\2026-12-10`, then removed: 13 docs/artifact files, `AssistantGuideModal.tsx`, `chatDrafts.ts` and its test. Links were fixed in README, DEPLOYMENT, DOCUMENT_DISCOVERY and PRODUCTION_VERIFICATION, and an archive note was added to IMPLEMENTATION_MAP.
- Removed the 4 dead backend functions, `KNOWN_FM_PREFIXES` and 5 orphaned imports (ruff F/E9 clean).
- `conftest` pins `RAG_DENSE_EMBEDDING_PROFILE=minilm`; new `test_conftest_settings_isolation.py`, verified red then green.
- `ChatPage` now uses `createStreamStopper`: one per send, with `setStreamId` in `onStreamId`, `beginSend` before start, `requestStop` in Stop, and `onError` ignored after Stop. A wiring test in `chatLoadingWiring.test.ts` was verified red then green.
- Frontend: 71 files / 474 passed (-6 chatDrafts, -1 modal, +1 wiring); lint 36 warnings; build passed (509.37 kB).

- Full backend suite after batch 1: **2717 passed, 0 failed**, 11 skipped, 8 deselected (287 s). Baseline 2711 + the 5 env-leak failures now passing + 1 isolation test.

**Batch 2: scope item 9 and answer quality (live findings, 2026-12-10).**
- The earlier `source_type=refusal` label on the identity question did not reproduce; identity turns return `product_profile` / `product_grounded`.
- **Identity bug fixed:** "Who are you and what can RevClyra do?" repeated the introduction twice. Root cause: the `F.CAPABILITIES` slot in `product_intelligence._SLOTS` matched only "what can **you** do". The clause naming the product fell into `IdentityDecision.remainder`, which `rag_service.py:1527` re-queries, and that pass answered it with the introduction again. The slot now accepts `what (can|do|does) (you|revclyra|it) do` and `how can (you|revclyra) help`. "it" only reaches the slot once `fields_for`'s gate has found a self-reference or product context; SAP subjects ("What is SAP CI and what can it do?") stay out of identity. 6 tests added in `test_product_identity.py`, red then green; 165 identity-related tests passed. Live after restart: one introduction plus capabilities (`product_grounded`); the CI question went to the knowledge base.
- **Leaked model note fixed:** a live CI answer ended with `[no citation needed — reference material does not describe CI]`; the model narrates prompt rule 5 (`llm_service.py:318`). `evidence_markers.remove_invalid_markers`, which runs for every user on the final answer (`rag_service` 931/975, `answer_guard`), now drops `[no citation(s) needed/required/available ...]` and `[citation(s) not needed/required/available ...]` notes; other bracketed text is kept. 5 tests in `test_claim_grounding_v2.py`, red then green; 150 marker/guard/grounding tests passed. Not verified live (the model emits it only sometimes). Admin streaming shows raw tokens until the final answer arrives.

**Batch 3: dependencies, schema drift, image contents, second deletions (owner approved "Unused generator" and "Dead helper").**
- Audits (CI-equivalent): `pip-audit 2.10.0 --strict` on the locked backend set reported no known vulnerabilities; `npm audit --omit=dev` and full `npm audit` found 0.
- **Undeclared direct imports fixed:** `cryptography` (MFA, `security/mfa.py`; only arrived via google-auth), `psutil` (`parser_isolation.py`; via pymupdf) and `lxml` (`document_extractor.py`; via python-docx) are now in `requirements.txt`. `requests` (never imported) was removed from it but stays in the lock as a transitive dependency. The lock is Linux pip-compile output; only its 4 `# via` comments were edited, with versions and hashes untouched. A clean pip-compile on Linux should give the same result: **unverified**. `test_deployment_config` + `test_dependency_audit`: 55 passed.
- Frontend deps: none unused (the 6 unimported ones are tooling or types).
- Compose: prod, dev and prod+e2e overlay `config --quiet` valid (the e2e file is an overlay on prod only; `.env.e2e` is built from `STAGING_DEPLOYMENT.md:49`. The `.env.e2e.example` mentioned in an older note never existed). Deployment scripts parse; the unfilled template is refused by `validate_env.py`.
- Migrations: single head `0025_user_mfa`; eval DB at head. `alembic check` lists raw-SQL HNSW/FTS/GIN/expression indexes and 2 FKs that the models do not declare; expected, and never autogenerate them away. Fixed the one model-ahead drift: `EmbeddingBackfillRun.embedding_key` declared `index=True` that migration 0019 never created (run-log table, 2 rows); the model now matches, with no DDL. 183 backfill/embedding tests passed.
- `.dockerignore`: developer benchmarks, `calibrate_retrieval_threshold.py` and `export_onnx_embedding.py` (needs `onnx`, not installed) are kept out of the image; operator scripts stay. The Docker image build was **not** run (C: free space).
- Removed (archived to `D:\revclyra-archive\2026-12-10`): `grounded_generator_service.py` (418 lines, never called by the app; AUDIT_REPORT QA-04), its 3 unit tests (the packing tests stay), `GROUNDED_GENERATOR_MODEL` / `GROUNDED_TEMPERATURE`, `scripts/run_real_samples.py` (its only driver), its prompt `app/prompts/grounded_answer.txt` with `PROMPT_PATH_GROUNDED_ANSWER`, and the zero-caller `messages.visible_content`.
- **Evaluation metadata fix:** `run_evaluation._evaluation_metadata` recorded `prompt_version` as the hash of `grounded_answer.txt`, a prompt no live answer used. It now hashes the live `SYSTEM_PROMPT` + `REFERENCE_SYSTEM_PROMPT` + `EVIDENCE_AWARE_ANSWER_INSTRUCTIONS` (key name kept). The new test was red, then green.
- Looked at and deliberately left: vulture's 100%-confidence hits are unused parameters on public signatures; the other low-confidence hits are decorator-registered routes, validators and parser overrides. The cross-encoder fails safe when its model is absent. The main JS chunk is 509 kB (131 kB gzip): route-level splitting would need the admin routes restructured, and `AdminLayout.test` renders those pages synchronously, so it is left as a recommendation.

**Batch 4: Sprint transaction-code verification (owner chose "Verify in Sprint only").**
- Live: Sprint answered "Which transaction starts an invoicing run in SAP CI?" with an invented `/BIC/CI_INVOICE_CREATE`. Root cause: `IntelligentQueryRouter.route` returned "disabled" (no web) whenever `INTELLIGENT_ROUTER_ENABLED=False`, the default in config, `.env.example` and the local `.env`. So Sprint's existing web-evidence check (`_sprint_web_bundle` / `_verify_sprint_web_answer`) never ran, and Sprint has no knowledge base or guard. The reference guard was not an option without evidence: it removes real codes too (FKKINV_MA, FKKINV_S, FKKINV_MON, FKKBIX_M).
- Fix: with the router off, `mode="sprint"` still applies the t-code/identifier rule when `ROUTER_WEB_FOR_TCODES=True` (the default). The freshness rule and Scholar keep the operator flag. `.env.example` documents this. 4 tests in `test_intelligent_query_router.py` (2 red then green, 2 guards); 418 router/Sprint/chat-mode tests passed.
- Live after restart: the same Sprint question returns `sprint_insufficient` (withheld, sources linked) in 4.9 s; "difference between CC and CI" stays direct (`sprint`, 3.4 s). Scholar answers the t-code question from the KB (FKKINV_M / FKKINV_MA with citations) in 2.3 s. Sampled Sprint questions: only those with a t-code or an extracted identifier use web.
- Trade-off: when web sources do not confirm a real code, Sprint withholds it, and an operator without a Tavily key gets "couldn't verify" for Sprint t-code questions (fail closed, existing behaviour when the router is on).

**Live end-to-end (Vite proxy, admin, streamed, eval DB, real providers), after batches 1-3:** Scholar KB answer 4.8 s total (TTFT 4.6 s), no leaked note; "What is stored in VBRK?" described as SD, not BRIM/CI (6.7 s); "configure MRP in SAP PP" refused in 0.5 s; "Who are you and what can RevClyra do?" one introduction plus capabilities (`product_grounded`, 1.9 s). Readiness 19 s after start; security headers, 401s, forged token and foreign-origin CORS checked live.

**Inventory findings (Phase 2), now implemented in batch 1 above.**
- Dead backend functions with zero references: `identifier_indexer.classify_identifier_type`, `ingestion/perf.make_doc_ref`, `document_discovery._session_values`, `embedding_runtime.describe_artifact`.
- Frontend `AssistantGuideModal.tsx`: unmounted since 51068e5, only rendered by a test.
- **Integration bug:** `ChatPage.handleStopGeneration` cancels server-side only if `streamIdRef` is already set. Stop before the stream id arrives leaves the server generating, saving and charging. `pages/streamStop.ts` implements the fix but was never wired in.
- `services/chatDrafts.ts` (per-chat draft persistence) was never wired in.
- File candidates: `requirements-current-backup.txt`, `output/pdf/...2026-11-28.pdf`, `docker-setup/README.md` (pointer only), root `AUDIT_CLEANUP_REPORT.md` / `AUDIT_FIX_LOG.md` / `CHANGELOG_AUDIT.md`, dated docs reports 2026-12-01..04. Keep `AUDIT_REPORT.md` (ACCEPTED_RISKS depends on it) and `HUMAN_ACTIONS.md` (`config.py` references it).

## VBRK/VBRP component-conflict guard fix (2026-12-10) - UNCOMMITTED

Owner asked to fix the reported VBRK/VBRP answer in the guard.

**Root cause.**
- All-letter names count as identifiers only when they are registered. VBRK and VBRP were not registered, so the guard never saw them.
- The reference-mode `transaction_guard` removes only transaction/operation failures. A table wrongly attributed to CI would not have been removed even if extracted.

**Fix.**
- `sap_entity_service`: added VBRK, VBRP, VBAK and VBAP as SD tables with `module_aliases`.
- `sap_identifier_validator`: new `_registry_component_conflict` with status `component_conflict`, which is critical. It is registry-based and needs no evidence, like `object_type_conflict`. It fires when the sentence has BRIM/CI context, does not name the owning module (SD / Sales and Distribution), and has no negation or contrast.
- `transaction_guard`: also removes `component_conflict`.
- `answer_guard`: a user note for the new status.
- Regression dataset: +1 evidence record and +6 cases (`component_conflict` / `component_correct`); the runner docstring is updated.

**Known conservative limit.** Any negation or contrast word in the sentence suppresses the conflict. Only the first of `VBRK/VBRP` is extracted, because `/` is excluded before all-letter tokens; the sentence is still removed.

**Verified.**
- New `test_component_registry_guard.py`: 15 passed (both modes, the exact reported sentence, 6 keep cases).
- The 17 guard/grounding/identifier test files: 382 passed.
- `run_guard_regression_eval`: 78 cases, false acceptance 0/42, false rejection 0/36.
- `py_compile` and `git diff --check` clean.

**Not verified.**
- Ruff: not installed in `.venv`.
- Full backend suite: the run hit a pytest basetemp `PermissionError` at `D:\pip-temp\pytest-of-yuvar` after 265 passed. Re-run with `--basetemp` in a writable directory.
- Live: after the fix the same question answered successfully, but that LLM run did not generate VBRK, so the live case is not proven. It is proven deterministically.
- SME review of the four SD entries is pending.

**Environment incident (blocker for heavy work).**
- C: had **0.1 GB free**; commit memory was nearly exhausted.
- An in-process repro segfaulted; the `--reload` backend hung and returned 500/502.
- `TaskStop` on a `--reload` uvicorn leaves the venv launcher and reloader orphaned, holding port 8000. Kill them by PID (they were mine, created 11:03).
- The backend now runs **without** `--reload` (background task). The HF cache (4.5 GB) is on C: at `%USERPROFILE%\.cache\huggingface`.

## Local run of the app (2026-12-10) - no code changes

Owner asked to run the project. The checkout has **no root `.env`**, so `scripts/dev/start-backend.ps1` cannot be used as is. Started Docker Desktop and only container `revclyra-emb-hardening-pg` (127.0.0.1:15460). Ran the backend against `revclyra_emb_dev_test` (0 KB chunks), with process-only env from a session scratch launcher: development mode, generated JWT/admin secrets, HF offline. Ran the frontend with `npm run dev` on 127.0.0.1:5173. Verified `/health` healthy, super-admin `admin-login` via the Vite `/api` proxy, `/api/auth/me` and `/api/chats`.

No LLM provider keys are set, so answers cannot be generated. The empty KB means no retrieval.

**Switched to the eval KB (owner request).** The backend now runs against `revclyra_emb_eval_test`: 9 documents, 746 chunks, BGE-M3 sidecar coverage 1.0. It uses `RAG_DENSE_EMBEDDING_PROFILE=bge_m3` and the default `memory` backend. `/health/ready` reported database, schema, embedding_models and retrieval_index all true. The admin `rag-inspect/similarity-search` for a convergent-invoicing query returned 3 chunks, top rerank 0.87, internal confidence 0.84. Startup seeded super-admin `admin@revclyra-local.dev` into the eval DB, which previously had 0 users. Chats created in the app will also be written to this eval DB.

**Local `.env` created (owner request).** It is generated from `.env.example`: same keys and order, plus `POSTGRES_HOST_PORT=5434`.
- Secrets were generated: JWT, admin API key, Postgres and app DB passwords, Redis password, Fernet MFA key. The super-admin is `admin@revclyra-local.dev`.
- Local overrides: development mode, localhost origins, no egress proxy, `COMPOSE_FILE` commented out (plain `docker compose` uses the dev file), parser isolation and sandbox False (Windows), `RAG_DENSE_EMBEDDING_PROFILE=bge_m3`.
- `DATABASE_URL` points at the eval DB; the compose-DB URL is a commented alternative.
- All 13 LLM/Tavily key slots are empty; the owner adds keys.
- The backend now starts from `.env` alone (plain uvicorn from the repo root). Readiness was all true and admin login worked.
- Do not use `scripts/dev/start-backend.ps1` for this setup: it overrides `DATABASE_URL` to `sap_brim_dev`.
- Uvicorn `--reload` does not watch `.env`; restart the backend after adding keys.
- The owner then filled all 13 key slots (values not inspected) and the backend was restarted.
  - `/api/rag/query` "How does convergent invoicing work in SAP BRIM?" answered in 4.7 s: `source_type=knowledge_base`, grounding 0.51, kb_score 0.87.
  - Accuracy observation: the answer called the CI staging tables "VBRK/VBRP-like" (SD billing tables). Fixed by the component-conflict guard above.

Side effect: two super-admin rows were seeded in `revclyra_emb_dev_test`. `admin@revclyra.local` is unusable because login rejects reserved `.local` domains. `admin@revclyra-local.dev` is the working one. The `revclyra-embstage-*` containers stayed stopped. Nothing was committed.

## Embedding/retrieval production remediation (2026-12-09) - UNCOMMITTED, branch `feature/embedding-production-hardening`

Owner task: implement and verify every finding of `docs/EMBEDDING_ARCHITECTURE_PRODUCTION_AUDIT.md`. Start from `docs/PRODUCTION_READINESS_FINAL_REPORT.md`; the finding-by-finding status is in `docs/EMBEDDING_PRODUCTION_REMEDIATION_REPORT.md`. **No commit, push, merge or deploy has been done**; it needs explicit owner approval. All unrelated work is preserved.

**Isolation.**
- Only container `revclyra-emb-hardening-pg` (pgvector/pgvector:0.8.7-pg16, 127.0.0.1:15460) was used, with databases `revclyra_emb_test`, `_dev_test`, `_eval_test` (746-chunk stand-in corpus, BGE-M3 sidecar complete, HNSW index), `_pgvbench_test` (50k synthetic rows; unload with `benchmark_dense_backends unload` or drop) and `_ci_migrations_test`.
- Env: `scratch/test-env.sh`.
- The sibling project's database (port 5434) was never touched.
- ONNX artefacts are in `D:/revclyra-onnx/`; the export venv is `scratch/export-venv`; the pip-audit venv is `scratch/audit-venv`.

**Verified (project `.venv`, Python 3.12.10):**
- Full backend `-m "not live and not external_corpus"`: **2685 passed, 11 skipped, 8 deselected, 295.6 s**. Baseline HEAD: 2597 passed.
- Frontend `npm test`: **72 files / 480 passed**; tsc 0 errors.
- `pip-audit 2.10.0 --strict`, 123 locked releases: no known vulnerabilities. `npm audit`: 0.
- Migration from empty to `0025_user_mfa`: no errors.
- `git diff --check`: clean.

**Measured results:**
- ONNX FP32 parity for both profiles (min cosine 0.9999998, top-10 overlap 1.0), so `onnx_fp32` is accepted, opt-in.
- Scheduler: BGE-M3 13–14 QPS at 16–32 concurrent, versus about 5 before.
- pgvector exact/HNSW reproduce the memory metrics exactly. At 50k chunks: HNSW recall@10 1.0, recall@200 0.985; API RSS −790 MB.
- Eval: BGE-M3 production-order hit@1 0.861.
- Thresholds unchanged (calibrated 0.60 rejects 100 % of out-of-domain cases).
- Guard: wrong-purpose removal 22/24 → 24/24 with 0 new false removals.

**Not verified:**
- Docker image build/start (new bake step, `/health/ready` health check).
- Memory certification on the production corpus.
- Production DB read-only SQL and the KB audit.
- SME review of the T-code table and the 44 labels.
- BGE-M3-evidence guard eval after the change (the before/after used MiniLM evidence via `--evidence-cache`).
- Load and recovery drills.
- Image or secret scans.

**Session incidents:**
- C: filled to 0 bytes (pagefile 14.2 GB) under the BGE-M3 runs plus the 50k Postgres load. This caused one transient tokenizer failure, one segfault and a Docker Desktop crash.
- Docker Desktop was restarted and only the isolated container was started. **The unrelated container `sweet_hertz` was running before the crash and was not restarted**; the owner should decide.
- The system Python 3.14 differs from `.venv`: it lacks `httpx2` and has torch 2.14. Use `.venv` for tests.

**Next steps:**
1. Owner review and approval to commit.
2. Staging Docker build and start using the `PRODUCTION_EMBEDDING_DEPLOYMENT.md` §6 checklist.
3. Production read-only checks: audit §6 SQL and `audit_kb_identifiers`.
4. SME review; correct the COMM_PRODUCT row in `00_Master_All_SAP_TCodes.pdf`.
5. Re-run the BGE-M3 guard eval on a KB copy.
6. Decide `RAG_DENSE_BACKEND` and runtime per measured host capacity.

No implementation blocker remains; the open items are environment and owner decisions.

## filelock dependency-security CI failure fixed (2026-12-07)

Owner reported the 2026-12-07 CI job failed on filelock 4.2.8 (CVE-2026-144334/-144338/-144381/-144388) and requested a dependency/lock fix. Continued in the clean published `fix/super-admin-lockout-exemption` worktree; remote fetch confirmed e0a1a01. The production lock explicitly retained the vulnerable release via torch/Hugging Face; strict CI scans the lock rather than locally installed packages. Verified upstream 4.3.0 fixes the reported range. Added `filelock>=4.3.0` to runtime source requirements. Fully regenerated all 123 Linux/Python3.12 CPU pins with uv0.11.8, keeping all existing releases as constraints except filelock==4.3.0. Removed scratch-only constraint annotations/canonicalized the input path. Only filelock's release changed; soupsieve4.0.0 -> equivalent4.0, four existing packages gained missing distribution hashes and regenerated provenance comments. Deployment guide records this refresh; added the source/lock/audit security-floor regression. No workflow/audit ignores, owner environment, database, models or vectors changed.

Reproduction: exact CI pip-audit2.10.0 `--disable-pip --no-deps --strict --progress-spinner off` against the converter's baseline123 releases exited1 with30 filelock advisories (including all four reported); against regenerated123 releases exited0, no known vulnerabilities. Actual wheel downloaded/installed using `--require-hashes --no-deps --only-binary` (download) into isolated scratch storage; cross-process exclusion/release, real torch import and Hugging Face WeakFileLock integration passed on patched4.3.0. Focused `test_dependency_audit.py` + `test_deployment_config.py`: **55 passed,26.96s**, synthetic loopback-port1 *_test settings; no deployment DB/Redis/provider access. Ruff F/E9 passed. Full app suite/Linux image install and remote CI rerun are not yet verified; Docker daemon was unavailable and was not started. No implementation blocker. Intended publication: same owner-authorized branch on remote backup only, no merge/deploy; verify remote outcome after push.

## Branch publication requested (2026-12-07)

Owner authorized committing/pushing this session's super admin lockout changes to `https://github.com/vamshiyadav-06/revclyra-`. Prepared `fix/super-admin-lockout-exemption` in isolated worktree `scratch/publish-super-admin-lockout` from destination main `2358605`, preserving its newer deployment kit and the original checkout's work. Seven application/test files are byte-identical to the verified originals; only the four new engineering-memory entries were transferred, preserving destination history. Verification evidence is below; no code changes since those tests, no new implementation blocker, and deployed-account behavior remains unverified. Publication must use remote `backup`, never origin/target/main, without force or deployment.

## Super admin password-lockout exemption implemented (2026-12-07)

Owner explicitly requested removing failed-password account locks only for super admins. This supersedes the preceding recovery guidance for current code: stored `User.is_admin=True` accounts skip persistent/shared lock checks and failure counting on all three login routes. Existing lock/key state is cleared by the next successful sign-in, so no manual recovery/migration is needed after deploying this code. Ordinary users and organisation owners/admins/members still lock and require the existing one-time key. Request/IP limits, correct passwords, active-account checks, enabled MFA and failure audits remain enforced. Admin lockouts excludes legacy super admin rows and rejects key issuance to super admins; admin login no longer renders or submits an unlock key. Preserved earlier handover edits and all unrelated work.

Verification completed: full focused backend `test_audit_auth.py`, `test_admin_lock_recovery.py`, `test_redis_rate_limits.py`: **61 passed, 60.11s** using synthetic configuration/loopback port 1 (no deployment DB/Redis/provider connections); fake auth tests now bypass startup/migrations and spy audit writes. Initial narrower lockout run: 24 passed. Frontend admin/login/auth regressions: **37 passed, 5 files, 1.59s**. TypeScript/Vite production build passed (existing >500kB bundle warning); frontend lint exit 0 with existing warnings; Ruff F/E9 and final diff checks passed, relevant code/test/docs diffs reviewed. No live account/configuration/database changes, service startup/restart, commit/push or deployment. Backend restart/rebuild and frontend deployment remain necessary to activate the change in a running installation; live browser/deployed-account verification was not performed. No implementation blocker.

## Super admin lockout recovery guidance (2026-12-07)

Reviewed existing auth lockout implementation, admin lockouts UI, recovery/password scripts and recovery regressions for the owner's recovery question. Known-account lockout is persistent (default five failed passwords), not automatically released by the 900-second rate-limit window. Another signed-in super admin can issue a one-time key at `/admin/lockouts`; if none can sign in, `python backend/scripts/unlock_admin.py <admin-email>` in the configured backend environment clears lock state and revokes sessions, with email re-entry confirmation. Without shared Redis, restart the running backend after recovery to clear its process-local counter. Password reset is separate (`set_admin_password.py`); MFA remains required when enabled. No account/database/configuration changes or recovery commands executed, no application tests run for this guidance-only review. Actual account lock status and deployment environment remain unverified; no blocker to providing the existing recovery instructions.

## Single-server deployment kit, branch deploy-ready (2026-12-05) - UNCOMMITTED

Owner decision: all findings in root `AUDIT_REPORT.md` (independent audit of 973347e) are ACCEPTED for the first deployment and listed in `ACCEPTED_RISKS.md`; no finding was fixed. Work is on branch `deploy-ready`, not committed (owner will say when). Target: one Ubuntu 24.04 server.

Added: `.env.production.example` (short required-only template; names must exist in `.env.example`; `.gitignore` exempts it), bundled `egress-proxy` Squid service (`docker/egress-proxy/`, same digest-pinned Debian 13 base as backend, CONNECT:443 to allowlisted hosts only, private destinations denied, internal `egress_clients` network shared only with backend; `OUTBOUND_HTTP_PROXY_URL=http://egress-proxy:3128` now default in both templates), `scripts/preflight.sh` (read-only host check), `scripts/backup.sh` (minimal pg_dump + .env copy, unencrypted, local), `scripts/deploy.sh` (pull/validate/tag/build/proxy/preflight/backup/alembic/start/smoke), `scripts/smoke_test.sh`, `DEPLOYMENT_PLAN.md`, `RUNBOOK.md`, `ACCEPTED_RISKS.md`, tests `backend/tests/test_deploy_ready.py`. Changed: `docker-compose.prod.yml` (proxy service, backend network + depends_on), `scripts/production/deploy.sh` (starts egress-proxy), two existing tests updated for the new service/network/command, `.gitattributes` (LF for proxy config).

Verified on Windows authoring host only (no Docker, no Python 3.12): bash -n + shellcheck clean; validate_env rejects untouched template, accepts filled scratch copy; Fernet/secret recipes produce valid values; compose network/dependency/volume references consistent (YAML check, not `docker compose config`). Deployment tests with locked light deps on Python 3.13, `--noconftest`: 114 passed, 1 failed = `test_public_root_route_hides_service_name_version_and_docs_path_in_production` (imports full app; `anyio` absent in the scratch environment, unrelated to the change, NOT a pass). Full suite NOT run.

Local production-stack test (2026-12-05, owner-approved, Docker Desktop/WSL2, Engine 29.8.2, Compose v5.6.0): separate project `COMPOSE_PROJECT_NAME=sap_brim_localtest`, `COMPOSE_ENV_FILES=.env.localtest`, `APP_ENV_FILE=.env.localtest` (git-ignored, production mode, fresh secrets, `APP_DOMAIN=revclyra.internal`, Caddy internal CA; owner's dev `.env` untouched), volumes `sap_brim_localtest_*`. Results: all 5 images built; PG/Redis/egress-proxy healthy; preflight --expect-production --check-db --check-parser PASSED; backup.sh OK (checksums, pg_restore --list); alembic upgrade head on empty DB -> `0025_user_mfa`; backend/worker/web healthy; smoke_test.sh PASSED (with `SMOKE_RESOLVE_IP=127.0.0.1 SMOKE_CA_FILE=<Caddy root CA>`); proxy: app client help.sap.com 200, example.org refused by app policy; direct via proxy example.org / 169.254.169.254 / plain http -> 403. Fixes found by this test: Squid `pinger_enable off` (no raw sockets), HTTP HEAD health probe excluded from access log, Compose major >=2 accepted by preflight.sh (v5), backup.sh copies `${APP_ENV_FILE:-.env}`, smoke_test.sh `SMOKE_CA_FILE` (+ `--ssl-no-revoke` only for Windows Schannel curl). Local stack may still be running; stop only with `docker compose -f docker-compose.prod.yml stop` under the same three variables (keeps volumes); never `down -v`. Git Bash lacks flock: backup test used a scratch-only no-op shim.

UNVERIFIED (first server run required): Ubuntu 24.04 host, scripts/preflight.sh on a real server, firewall, Let's Encrypt with a real domain, deploy.sh end to end (release_id refuses the uncommitted tree; its steps were run individually), the RUNBOOK restore procedure, smoke sign-in check. Existing scripts are stored 100644 (not executable); docs use `bash <script>`; when committing, consider `git add --chmod=+x scripts/*.sh`. Pending owner values: domain, server IP, repo URL/branch, LLM key(s), admin e-mail, optional Tavily key, backup host.

## Parser isolation CI fix (2026-12-04)

Reported CI six parser failures reproduced exactly with unchanged code by relocating the Linux Python3.12.16 executable/stdlib to /opt/hostedtoolcache/Python/3.12.16/x64: 6failed/1passed/2skipped,10.58s. Root cause: Landlock allowed /usr and /lib but excluded the managed interpreter's runtime libraries. Fixed only `backend/app/services/linux_parser_sandbox.py`: derive/deduplicate/canonicalize stdlib/platstdlib/purelib/platlib from sysconfig and allow read-only before restriction. No arbitrary sys.path/PYTHONPATH, prefix/home/repository-wide permission, sandbox bypass, resource increase, dependency/model/vector/production-data change.

New `backend/tests/test_linux_parser_sandbox.py` checks exact trusted library selection and actual managed-library import while denying sibling secrets, runtime writes and sockets (private work writes allowed). Native Linux temp storage is required for the policy probe; first Windows evidence-bind probe was a test-environment failure, corrected and not counted as a pass. Focused CI-layout+realcachedOCR: **10passed/1Windows-onlyskip,23.16s**. Full locked Linux CI-layout suite: **2552 passed, 10 skipped, 8 deselected, 11 warnings in 194.67s (0:03:14)**, exit0; only synthetic *_test DBs/providers disabled. Ruff F/E9, syntax, diff checks and configured-secret matching0 pass. Remote GitHub job not rerun; no commit/push/deploy. Report `docs/PARSER_ISOLATION_CI_FIX_2026-12-04.md`; logs/XML ignored scratch/parser-* and production-linux-evidence/parser-*. Earlier production image/report IDs predate this fix and require an approved rebuild; previous production NO-GO gates remain.

Docker Desktop was initially stopped and auto-review rejected startup due possible owner-container auto-restart. User explicitly approved startup; per-user executable launched hidden. Only the existing synthetic fresh-init PostgreSQL container was explicitly started, then stopped after testing; final Docker inventory had no running containers. Owner `sap_assistant_postgres` received no start/stop/SQL/volume action. All volumes/images retained; Docker Desktop remains running. Earlier credits blocker is historical, not a blocker for this fix. Continue with source review and remote CI rerun, not repeat the completed local reproduction. No new external blocker for the code correction.

## Production verification follow-up completed locally; NO-GO (2026-12-04)

Current report: `docs/PRODUCTION_VERIFICATION_2026-12-04.md`; historical review and HF reports are linked there. Preserve all preceding uncommitted work. No commit/push/production deployment, production SQL/migration, owner-volume changes, vector deletion or existing-document re-embedding. D: holds Docker/build/cache/temp/evidence; original `sap_assistant_postgres` was left running.

Implemented: independently verified immutable Action pins and digest-pinned image bases; bounded detached SSE spool; encrypted opt-in TOTP/recovery with UI, additive migration 0025 and atomic concurrent login/enrollment/session invalidation; required Linux parser children with scrubbed environment, rlimits, Landlock/seccomp and bounded OCR threads; worker DB-heartbeat health, PID limits/private DB network; authenticated backup manifests/path-substitution protection; corrected recovery revision comparison; non-root hardened PostgreSQL/Redis; generated-file ownership/readable protected model cache; Caddy 2.11.9 and same-lock Python 3.12.16/Debian 13. Application release/rollback preserves stateful services (`--no-recreate` startup; only backend/ingest-worker/web replacement).

Final full Linux backend: **2,550 passed / 9 skipped / 8 deselected / 11 warnings, 237.41s**, exit 0, `scratch/production-linux-evidence/results-production-final.xml`. Two new *_test databases on the fresh hardened PostgreSQL image; bounded 2GiB/2CPU/256PID sanitized test layer, real baked OCR enabled, no owner secrets/documents. Later immutable-frontend-pin/release/guard focused Linux run **85 passed, 10.81s** (`results-final-pins.xml`); includes one new pin test after full suite. Frontend exact Node22.23.4 Linux: **473 passed/71files,16.11s**, lint36warnings/0errors, TypeScript/Vite builds pass (506.27kB bundle warning). Current HTTPS MFA browser **1 passed/8.5s**. Backend123 advisory releases:0findings/0skip; npm all dependencies0findings. Ruff F/E9 and diff checks pass. Final image inventory verifies all214 application/migration Python files match workspace and scan/archive config identities match.

Real offline Linux BGE: init1/HTTP0, still1/0 after4concurrent encodes; unchanged pin1024/normalization. Same-environment original/fixed HTTP11->0, vectors and dense/hybrid rankings exactly equal; cross-Windows/Linux float32 maxdelta2.682209e-7/cosine1.0/rankingssame. Optional missing Normalize config is not a dependency failure. Last completed actual HTTP RAG9/concurrency4: init1,60vector fingerprint380390f5d13b1f4311c5b08f7c103993, cold7.216s/eightwarm1.709s/p951479.184ms; providers deliberately disabled, safe unavailable, no generated-answer quality claim.

Synthetic HTTPS identity load8users/64requests:64x200,38.169rps,p95281.940ms (not provider/RAG capacity). Actual60page/60chunk/60BGEsidecar ingestion112.918s, checkpoint26/restart/resume,24concurrent identitySSEp95142.098ms; sampled API449.4MiB/worker1058.82MiB/PG52.6MiB/maxDBconnections9. Model cold peaks require separate sizing; tested API/worker5GiB2CPU, Compose3GiB defaults not certified. Spool Pythonpeak10,733,368->91,351bytes;4MiBcap/overflowcleanup/producercompletion verified (synthetic overhead.0767->.1175s).

Faults: isolated PG/Redis503/recovery, actual app exit42 autorestart counter+1/9.14s, workerheartbeatrestart pass. Temporary crash wrapper removed and endpoint404 verified. Synthetic encrypted DR: vector1024/checkpoint/source/generated hashes restored,1.611sbackup/.592srestore (not production RPO/RTO). Application-only rollback34.559s/recovery28.653s healthy+HTTPSsmoke; PostgreSQL/Redis container IDs, messages and60vector fingerprint unchanged. Target/in-flight generation/production rollback remain unverified.

Final local offline Trivy: backend0critical/48rawhigh (47OSno listedfix + stale base setuptools70.3 metadata; actual84.2.1); web0critical/2high (go-jose/v3 no v3fix; x/net/html0.60 fixed0.62); PostgreSQL3critical/91high (from4/123, no listed remaining C/H fixes); Redis0findings (from7high). Do not suppress or equate scanner severity with reachability. Gitleaks396redacted candidate matches/9commits need owner triage/revocation, not all confirmed credentials. One isolated CI credential appeared in a prior failure traceback: rotated only that disposable role, verified connection, sanitized2local failure artifacts; `scratch/postmerge-db.json` and test env updated, no production credential change.

NO-GO gates: runtime vulnerability remediation/acceptance; historical secret triage; approved Linux host/domain/resources/Landlock/volume UID; real public TLS/firewall/egress; privileged MFA/key recovery policy; sustained real mixed streaming/RAG/RFP/ingestion load; authorized corpus/SME citation/T-code accuracy and real provider fallback; complete live RFP generation/export; consistent full-size off-host restore with agreed RPO/RTO; target/in-flight crash/rollback; alert delivery. Keep one API process. Redis does not distribute admission/cancellation/caches/files. Runbooks: `docs/runbooks/PRODUCTION_DEPLOYMENT_CHECKLIST.md`, `PRODUCTION_ROLLBACK.md`, `DISASTER_RECOVERY.md`.

Approval blockers: Docker Scout metadata-upload risk was rejected; safe local offline Trivy completed instead, no image upload. Later optional post-rollback RAG rerun was NOT executed because automatic approval review failed: workspace out of credits (review failure, not unsafe-action determination). Do not bypass; workspace owner must restore review credits. Verification-project cleanup is likewise not completed. Last healthy synthetic projects `revclyra-production-verify-20261204` (five services) and `revclyra-production-fresh-init-20261204` (PG/Redis) may still run; after review is restored stop ONLY these via explicit project/env/override `compose stop`, retaining volumes/images. Commands in report. Never stop owner `sap_assistant_postgres`; retain separate `revclyra-postmerge-ci-ea81908d`. No post-rollback RAG pass or container shutdown is claimed. Next steps are blocker resolution and target acceptance, not repeating completed local suites.

## Architecture and production-readiness review (2026-12-04)

* Preserved all preceding uncommitted embedding work. No commit/push/deploy, production SQL/data/volume commands, secret edits or model/vector changes. Repository-wide review covers auth/tenancy, outbound clients, concurrency/streaming, uploads/ingestion, retrieval, frontend, dependencies, Compose, CI and release/backup procedures. Final report: `docs/PRODUCTION_READINESS_REVIEW_2026-12-04.md`.
* Reproduced/fixed: queued requests could exceed the per-user bulkhead limit (recheck under reservation lock); approved cross-origin redirects could forward credentials and replay private JSON bodies (strip non-resource GET/HEAD headers; refuse cross-origin bodies/unsafe methods); production runtime could bypass rate-limit/Redis/proxy configuration requirements (startup validation); upload hashing/scanning/disk/SQL registration and audit calls blocked the async loop (await thread-pool completion); legacy Gemini key gate proceeded after timeout with another active SDK key (raise dedicated busy signal, skip tier safely without cooling valid keys); preflight counted an OpenRouter alias as Groq/Gemini configuration (provider-specific alias).
* New deployment protections: reviewed clean source, unique per-build image tags so rebuilding the same commit cannot overwrite a rollback tag, and host flock serialization. Release utility does not commit anything. CI gains a strict backend advisory job; derived advisory-only input maps official torch +cpu to upstream release without changing install locks, fails on unsupported/unpinned entries.
* Final backend **2,500 passed / 9 skipped / 8 deselected / 11 warnings**, **170.22 s**, exit 0 plus completed `scratch/architecture-final-full.xml`. Earlier full run 2,499 passed before last DB-driver test. Focused main group **211 passed / 1 host-symlink skip**, 34.05 s; final provider/preflight **36 passed**, 12.04 s. Initial defect checks failed on original code (capacity/redirect7; startup controls5; upload1; provider4; preflightdriver1). Corrected bare postgresql URL then passed actual isolated SELECT1 preflight; separate old/fixed Gemini gate replay confirmed credential overlap removed. No failed/interrupted attempt counted as a pass.
* Frontend **467 passed**, 70 files, 16.62 s; npm.cmd build and lint exit 0 with existing 501.57 kB bundle/lint warnings. Backend production advisory scan: **123 packages, zero known advisories, zero skipped** (`scratch/backend-advisories.json`); frontend production npm audit zero known advisories. pip-audit installed only in ignored scratch tooling, not app packages. Initial direct lock audit failed on torch +cpu; complete scan uses explicit upstream mapping. Ruff F/E9, compileall, pip check, diff checks and relevant diff review pass; exact configured-secret check on pending diff/new files found zero hits (not a history/unknown-secret certificate). Compose quiet validation and synthetic env checks pass; dirty release is refused. No Docker image build/actual rollout/backup restore/load test was performed.
* Automatic approval review could not execute the official GitHub Actions reference query due to a usage limit (not a safety determination). Do not bypass it; immutable action pins remain unverified/unchanged. Existing mutable actions/base-image tags, no image scan/secret-history certification, MFA absence, local stream cancellation/shared files, single-host database availability, corpus-scale RAM/linear dense search, backup restore and live provider/quality/load evidence remain documented risks. System-drive free space was ~0.75 GB during verification; do not delete owner files/cache.
* No unfinished code/test blocker. Preserve `scratch/postmerge-db.json` credentials (never print); all backend tests used that existing separate loopback15439 *_test database with CI defaults/providers disabled. Local Python3.12.10/Node24.21.0 and installed backend versions differ from exact locked Linux/Python3.12/Node22 image; target CI/image verification remains a gate. Production readiness is conditional on target-host staging/TLS/egress/backup/resource/quality gates, not an unconditional certification. No commit/push without owner approval; release helper intentionally refuses the current dirty tree.

## Embedding cache/model lifecycle fix (2026-12-04)

* Initial tree was clean. Uncommitted cache-first ST snapshot loader, controlled missing-file downloads and process-local per-identity/profile load/encode locks are implemented in `embedding_model_loader.py` and wired through `embedding_service.py`/Docker preloading. No dummy Normalize config, log suppression, package change, migration, production SQL/vector changes, existing-document re-embedding, commit or push. BGE-M3 pin, 1024 dimensions, 8192-token limit, whitespace/query-prefix behavior and normalization remain unchanged. Baseline MiniLM and sidecar compatibility rules remain intact.
* Root cause: ST 6.3.0 probes the optional config for legacy Normalize; absence returns {} and preserves its defaults. Existing singleton service already reused models for ordinary sequential requests, but construction was unlocked and alternating profiles evicted encoders. Measured with delayed fake encoders: eight simultaneous cold calls constructed **8 before / 1 after**; A/B/A constructed **3 before / 2 after**. New registry retains used profiles; use separate comparison processes when RAM is limited.
* Installed `.venv`: ST 6.3.0, Transformers 5.24.0, hub 2.4.0, torch 2.15.0+cpu; FlagEmbedding/FastEmbed absent. Lock remains ST 6.2.0 / Transformers 5.22.1 / hub 2.4.0. Both original/fixed real model loads now pass without dependency changes. Earlier memory, sandbox, disk-full and generic AutoProcessor probe failures were interrupted/nonpasses; user freed space. No persistent tokenizer/package failure reproduced after resources/network were restored. The library swallowed the transient underlying exception.
* Focused regression: **151 passed / 3 skipped / 1 warning**, 25.76 s (`scratch/hf404-regression.xml`); two skips are heavy opt-ins and one host symlink privilege. Final expanded fake API scenario separately passed. Real cached API/queued-ingestion variants: **2 passed**, 20.25 s (`scratch/hf404-real.xml`). Actual lifespan/health, six direct JSON/SSE answers, four persisted Scholar JSON/SSE turns, four concurrent distinct users, and actual baseline/BGE staging/promotion passed with HTTP transports blocked. Per scenario BGE initialized once and MiniLM once; registry is explicitly reset between test scenarios. No rate/admission rule weakened. Use `RUN_CACHED_EMBEDDING_TESTS=1` for heavy variants only on an isolated *_test DB.
* Corrected actual HTTP transport probe (`httpx` plus Hub's `httpx2`): **11 requests before / 0 after**, including one actual Normalize HEAD 404 before. Sequential real BGE init count **1 before / 1 after**, still 1 after four concurrent encodes. Constructor **3.599 -> 2.537 s**; loading plus eight texts **4.236 -> 3.229 s**. Warm four-query median **243.234 -> 244.662 ms** (essentially unchanged). Same-batch 8 document/4 query vectors have **max absolute delta 0**; dense full rankings and hybrid replay rankings/scores are identical. Small synthetic local sample, not a production benchmark/accuracy certification.
* Final standard backend: **2,467 passed / 9 skipped / 8 deselected / 11 warnings**, **182.21 s**, exit 0 and completed `scratch/hf404-full.xml`; CI selection excludes live/external_corpus. Six skips are pre-existing, two real-model variants ran separately, one is host symlink privilege. Ruff backend F/E9, changed-Python compilation, pip check and diff checks passed; source/test diffs reviewed. Production Linux/image build, fresh multi-GB remote download and live corpus/provider quality remain untested. Controlled missing-artifact repair is covered with synthetic snapshots.
* Docker Desktop was stopped after the disk incident; launched it for testing. Its existing auto-restart policy also resumed `sap_assistant_postgres`; task explicitly started only `revclyra-postmerge-ci-ea81908d`, and all test SQL stayed on the separate loopback 15439 *_test DB. No owner-container stop, production query/write, volume deletion or explicit owner-app restart. No cache/files deleted to free disk.
* Final report: `docs/HF_EMBEDDING_LIFECYCLE_2026-12-04.md`; raw probes, original-service copy, vectors, race/hybrid JSON and logs are ignored `scratch/hf404-*` / `scratch/embedding-*`. No remaining implementation/verification blocker. Owner-controlled restart/rebuild is needed for deployment; this session did not explicitly restart the owner app. Owner approval is required before any commit or push.

## Post-merge regression remediation (2026-12-03)

* Current branch is `feature/revclyra-identity-improvements`, HEAD `17a40ba`, parents `98f858d` and `7832213`. Both ancestry checks pass; local `target/main` is `7832213`; backup `backup/revclyra-implementations-2026-12-03` remains at `98f858d`. Initial tree was clean. Phase 1/2 work is now committed in the local parent/merge; older handover statements that it was uncommitted describe the earlier session. New remediation is uncommitted; no push, main change, deployment or owner-app restart.
* Reproduced the owner's exact **61 failed, 2,366 passed, 6 skipped**, 11 warnings. All 61 nodes and parent attribution are in `docs/POST_MERGE_REMEDIATION_2026-12-03.md`. Categories: 24 local rate/scope setting mismatches; 23 baseline-vector fixtures inheriting BGE; one private-corpus-dependent packing assumption; two test-role permission prerequisites; seven live prerequisites; three cases of an invalid ingestion ORM attribute; one missing authorized corpus prerequisite. Unchanged merged source passed **2,418 / 7 skipped / 8 deselected** under documented CI defaults on an empty test DB.
* Fixed `ingestion/incremental.py`: use actual `ChunkEmbedding.embedding_key`, with model/revision/version/dimensions/preprocessing compatibility. Incoming/base used invalid `.profile`; local parent used invalid `.embedding_profile`. Nine new real-SQL BGE tests cover provenance/missing rows, revision changes without rewriting vectors, dense retrieval, cache/group isolation and self-authored exclusion. No production vectors, profile config, ingestion corpus or schema changed.
* Additional regression found organisation login returned 423 for an invalid unlock key on a known locked account versus 401 for unknown accounts. It now matches individual/admin generic 401 while preserving lock/recovery/audit controls. Three-flow full-response comparison reproduced **one failing organisation case / two passing paths** before correction and passes after. No incoming security hardening was reverted.
* Tests pin CI security/scope/DEBUG defaults before app imports and use local counters so reset cannot clear deployment Redis. Specific baseline-vector tests explicitly select the profile their stubs represent; production sidecar SQL/access filters are intact. Real packing/UUID integration uses synthetic authorized PostgreSQL evidence without lowering the threshold. Marked live tests require `-m live --run-live`, with scoped credentials and explicit unmet-prerequisite skips; ordinary tests remain key-free. Live citation fixture is administrator-only.
* Final standard backend, separate test container: **2,431 passed, 6 skipped, 8 deselected**, 11 warnings, 172.84 s (`scratch/postmerge-standalone-final.xml`). All 53 original failing deterministic nodes pass. Final focused identity/product/key-guard/auth/proxy/scope/real-BGE group: **279 passed**, 46.28 s. Security group: **124 passed**; real profile/packing/access group: **34 passed**. Four trusted/untrusted proxy cases pass. Frontend clean npm ci completed; **467 tests passed**, TypeScript/build pass with existing 501.57 kB warning; lint has existing warnings. Ruff F/E9, compileall, pip check, npm production audit (zero vulnerabilities), Compose config, shell parsing, template rejection and diff checks passed.
* Actual loopback HTTP passed sign-in, cookie CSRF 403/204, SSRF/extraction 400/429, equal known/unknown 401/401/423/423, random bearer/spoofed forwarding login limit, auth budget, org activation/request limits, all six identity transports and ordinary-user inventory denial. Real Groq/Gemini product completions passed. OpenRouter has usable key slots but zero eligible models under current free-tier policy and remains unverified; Tavily is unconfigured. Seven selected legacy live RAG tests explicitly skipped; selected external-corpus check still fails because `BRIM_AC240_EN_Col16.pdf` and `SAP BRIM Press Book 2nd Edition - Expertsoft.pdf` are unavailable. No live RAG/corpus accuracy claim.
* Real provider RFP discovery/identity interruption/continuation/review/approval passed on separate test DB, with answers/version and approved snapshot/digest unchanged (`scratch/postmerge-rfp.json`). No full live corpus-grounded RFP export, target browser/load or production index verification. Google legacy SDK migration is a separate documented maintenance task; no dependency upgrade or warning suppression.
* Existing loopback test DB read showed 3,757 chunks and zero sidecars; this does not establish production coverage. Its application role lacked CREATE permission. Initially provisioned two new empty test DBs with a non-superuser owner, without altering production grants. Later the shared `sap_assistant_postgres` container received a normal fast shutdown (exit 0, not OOM); this work issued no shutdown and left it stopped. A separate `revclyra-postmerge-ci-*` test container on loopback **15439** now contains the isolated databases; exact local connection/resource metadata is ignored `scratch/postmerge-db.json` (contains credentials; never print or commit). No container/database volume was deleted. Two earlier supplemental broad Windows runs ended in native access violations with ingestion/pytest threads and no completed JUnit; do not count them as passes. The later standalone standard run completed. Linux CI confirmation of host instability remains pending.
* Final live opt-in/ordinary-key isolation check after preserving the existing OpenRouter `LLM_API_KEY` alias: **15 passed, 2 prerequisite skips**, 10.04 s. README/SETUP now use the same deterministic marker selection as CI and document `--run-live`. Read the detailed report for exact selective `git add`, commit and push commands; none were executed. Preserve the merge and backup. Owner `.env`, rate/scope choices, production vectors and port-8000 app are unchanged. Keep live/external prerequisites separate and obtain the real authorized corpus before quality certification.

## RevClyra Phase 2 contextual product intelligence (2026-12-03)

* Enhances the preserved, uncommitted Phase 1 work. `PublicField` defines 29 requested information slots; `services/product_intelligence.py` owns extraction, latest-subject context, selected public facts and one validated existing-provider completion. Specific name/developer/website/introduction answers stay local. Complex public questions use natural generation with relevant profile fallback. No separate model/provider stack, database migration, frontend layout change, ingestion or embedding configuration change.
* The original seven questions passed actual authenticated live HTTP replay. Names are concise; overview no longer reaches SAP scope; combined developer/date answers preserve unknown dates. Optional ownership/dates/version/credits remain unset rather than inferred. Document/RFP capability descriptions follow existing availability. Mixed technical clauses retain original technical/scope handling. Product history uses trusted source categories for public source explanations; earlier assistant prose never becomes approved facts.
* Context is read before embedding decisions; both `product_profile` and `product_grounded` skip embeddings and immediate summaries. Accepted generated work and consumed rejected drafts/classification remain metered. Public SSE still waits for the final text/privacy check; status events continue. Existing tenant/admin/public filtering and request admission controls remain.
* Before-edit baseline: **2,327 passed, 2 failed, 7 skipped, 8 deselected**. Latest broad backend: **2,383 passed, the same 2 failed, 7 skipped, 8 deselected**, 249.74 s (`scratch/identity-phase2-final2.xml`). Failures remain the available-corpus 0.671/0.676 packing threshold and test-role CREATE SCHEMA permission. Neither assertions nor permissions were weakened. This broad run started before the last sequential-mode draft guard; the final focused identity/API run verifies that final change: **233 passed**, 14.68 s (`scratch/identity-phase2-final-focused.xml`). Frontend: **466 passed**; production build passed with existing bundle warning; lint completed with existing warnings. Ruff F/E9, compileall, production npm audit (zero vulnerabilities), and diff checks passed.
* Real isolated outage HTTP: **400 requests, 94 distinct questions, ten sequences across all six transports (60 cases)**, no harness errors. Actual live-provider HTTP: **35 requests**, **18 accepted contextual product generations**, Groq, across Sprint/Scholar/direct RAG JSON/SSE; plus nine original/mixed/unfamiliar replay requests with five more generated original-question answers. Gemini actual-provider constrained methodology call passed. OpenRouter returned no usable reply and remains unverified. An unfamiliar live question exposed conflicting required JSON keys in the analyzer; both identity fields are now in its required schema, with a regression. The owner's default fast model hit Groq 429 cooldowns; an isolated existing-model-option override verified real semantic classification plus grounded generation of the unfamiliar question. No saved config changed. An observed sequential Sprint/Scholar draft claim was also rejected by a new guard/regression, and the final real reply correctly described alternative modes. Default-classifier availability remains unverified.
* Real RFP discovery progressed through two customer answer batches, identity/capability interruption, requirements review and approval. Questionnaire/answers/requirements/version and approved snapshot/digest remained unchanged by product turns. Mandatory-deliverables validation correctly rejected an initial incomplete harness batch; corrected complete run passed. No corpus-grounded RFP generation/export or browser/load verification. Direct Sprint technical referents stayed CI/FI-CA, but generated technical identifiers were not SAP-validated and must not be advertised as accuracy evidence.
* Local samples: public outage profile median 39.46 ms, zero model tokens; 18 live contextual replies median 1,241.41 ms and 1,514.5 accounted tokens. Classifier median about 0.258 ms/question versus saved Phase 1 0.068 ms. Global policy 3,526 characters versus Phase 1 4,018. No matched live-provider baseline or load claim. Telugu/Hindi/mixed cases passed; all-language linguistic review remains pending.
* Detailed architecture, exact references, before/after answers, tests, limitations, restart/deploy/rollback instructions are in `docs/REVCLYRA_IDENTITY_IMPLEMENTATION.md`. Local evidence is ignored `scratch/identity-phase2*`; byte copies of Phase 1 touched files are in `scratch/identity-phase2-baseline-files/`. Do not reset to Git HEAD to roll back only Phase 2: HEAD predates Phase 1. Preserve the separate user edit in `backend/app/ingestion/incremental.py`. No commit/push/deployment, owner port-8000 restart, `.env` edit, production data/corpus change or re-embedding.

## RevClyra identity and company knowledge (2026-12-03)

* Implemented shared immutable public product/company profiles, seven identity intents, offline summaries for all 24 supported languages, early provider-free identity routing and mixed identity/technical routing. The existing semantic analyzer handles unfamiliar pure identity paraphrases. Optional document/RFP capability descriptions follow existing flags. Pure profile turns are stored without embeddings or immediate summary calls and have no model charge; existing authentication, ownership, rate limits and wallet admission rules remain in force.
* All text-provider task boundaries, grounded generation, rewriting and optional vision calls consume the global identity policy. Old competing prompt personas, company copy, fallback notices and generated file author metadata were corrected. No independent Clyptus foundation-model training, fine-tuning, SAP endorsement or unverified company claims are advertised.
* Public output filtering covers JSON/SSE/history, follow-ups, public/organisation shares and RFP reference labels. Original admin provenance is preserved. Non-admin answer text now waits for the final privacy check so fragmented filenames cannot escape; interrupted public drafts are withheld. Status/usage continue while generating. This changes time-to-first-answer-text for Sprint and other previously incremental public paths.
* Completed broad backend run on the isolated test database: **2,325 passed, 2 failed, 7 skipped, 8 deselected**. The two failures match the recorded corpus score threshold (0.671 < 0.676) and CREATE SCHEMA privilege limitations. After final privacy, language and custom-prompt-budget refinements, **213 focused tests passed**, plus **31 context-packing tests passed**. Frontend: **466 passed**; production build passed with the existing bundle warning. Production npm audit found zero vulnerabilities; Ruff F/E9, compilation and diff checks passed.
* Real HTTP verification passed on a separate loopback `:8013` process with synthetic accounts on the `_test` database: real sign-in, six JSON/SSE answer combinations, Telugu identity, stored history, no embeddings/provider tracking, unchanged token wallet and active RFP questionnaire state, anonymous rejection and ordinary-user inventory denial. Provider calls were disabled to verify outage behavior. The synthetic users were cleaned up and the server stopped. Final endpoint samples were 35–68 ms, not a load benchmark.
* A real Groq call passed a fake-system-message identity challenge in 1.38 s. Gemini/OpenRouter fallback consistency is automated with fake providers; no successful live fallback claim. The initial network-restricted multi-provider probe failed/stalled and was interrupted. No live corpus-grounded mixed-answer or complete RFP-generation/export check, linguistic review, browser visual check or production load test was performed.
* Read `docs/REVCLYRA_IDENTITY_IMPLEMENTATION.md` for architecture, file list, examples, verification details and deployment instructions. No database migration, re-ingestion, re-embedding, `.env` change, commit, push or deployment. The owner's `:8000` application was not restarted. Preserve the pre-existing user change in `backend/app/ingestion/incremental.py`.

## Posting handoff chat title regression (2026-12-02)
## Corrected cookie-backed logout CSRF regression (2026-12-03)

* Restored the required `X-Refresh-Request: 1` proof for every logout request carrying a refresh cookie, including requests that also carry an Authorization bearer token. This keeps the refresh-token session active when the header is missing or has value `0`.
* Updated the audit and pending-password logout fixtures to send the required header when their shared `TestClient` carries the refresh cookie. The logout route continues to audit successful logout and permits it while a password change is pending.

## CI run 47066121795 / PR #13 targeted fixes (2026-12-03)

* Preserved the production SSRF policy. The public-address URL regression now explicitly allowlists `example.com` within the test, and the redirect fake implements the `httpx.Client.close()` method used by the safe client; both URL tests pass.
* Logout now requires the CSRF header for cookie-only logout. A bearer-authenticated logout is not rejected merely because a shared client carries a stale refresh cookie, so logout remains available during a pending password change and successful bearer logout reaches the audit write.
* The exact four-node rerun reached **2 passed, 1 failed, 1 error**: the two URL tests passed; the audit and pending-password tests could not set up because PostgreSQL at `127.0.0.1:5434` was unavailable. Their post-fix assertions remain unverified locally. No database, Docker volume, credentials or production configuration was changed.

## Backend CI citation privacy fix (2026-12-02)

* Added a title rule for “How does … post to …?” prompts. Both streaming entry points now persist the expected compact title for the Convergent Invoicing example. The existing endpoint assertions were retained, and title coverage includes the plain and “please explain” forms.
* All 44 focused tests in `test_answer_endpoint_consistency.py`, `test_chat_titles.py`, and `test_chat_modes.py` passed on the isolated test database. The rerun used process-local rate limiting to match CI. The full CI suite was not rerun.

## Chat sidebar action menu (2026-12-02)

* On fine-pointer devices, the pin and three-dot controls appear only for the hovered row, keyboard focus, or an open menu. Selected rows no longer show controls at rest. Touch devices keep the controls visible.
* Hover follow-up verification: all 457 frontend tests and the production build passed. Chrome with mocked APIs checked the selected and neighboring rows, hover exit, keyboard focus, and opening the menu by touch.
* Workspace chat rows now show a pin control and a three-dot menu. The menu offers Rename and Delete, plus Unpin when the chat is pinned. It reuses per-account pin state, inline rename, and delete confirmation. A pinned chat shown in two sections opens the rename editor only on the row used to invoke it.
* The menu is positioned outside the scrolling list so it stays usable near the drawer edge. It follows its row during scrolling, closes when the row scrolls out of view, and supports keyboard navigation and Escape.
* All 457 frontend tests and the production build passed. Chrome with mocked APIs verified keyboard access, pin and unpin, inline rename, outside dismissal, delete cancellation and confirmation, and menu placement in the mobile dark drawer. No live chat data was changed.

## Greeting and shorthand chat titles (2026-12-02)

* Changed only the newly added chat title module and its regression tests. A stand-alone greeting saves as `Greeting`. Short forms such as `diff btw sap ci and fi-ca`, `what is u r name`, `i want a rfp` and `list me all tcodes` receive topic titles. Unrecognized prompts receive a general category instead of being copied verbatim. Previously saved titles were not backfilled.
* All 25 focused backend tests passed. The HTTP integration test created a synthetic account and chat on the isolated PostgreSQL test database, sent `Hi` through the normal Sprint message endpoint with the answer generator stubbed, and checked that the chat list returned `Greeting`.
* The local backend at `:8000` responded to health checks. Its code revision and reload mode were not confirmed, and the process was not restarted. No live account or stored chat was modified.

## First-question topic titles (2026-12-02)

* Workspace and project chats start with the default title. The server saves a short topic from the first accepted question for Sprint, Scholar and RFP discovery. Local rules condense common definitions, procedures, comparisons and process questions. Titles are capped at 64 characters. No provider call or schema change is needed.
* The title write checks that the chat still has the default title and no prior user message. Existing conversations and custom titles are preserved. The sidebar refreshes upon the saved-message stream event or successful RFP discovery start.
* Verified 34 focused backend tests, all 455 frontend tests, production build and `git diff --check`. Chrome with mocked APIs verified the placeholder becomes a topic title in the sidebar after the prompt is saved and the title survives reload. The conditional write regression uses SQLite. No live provider or development database writes were used for application verification.

## Local Super Admin password reset (2026-12-02)

* Reset the existing Super Admin selected by the repository-root local configuration after checking that it targets a loopback development database. Updated the ignored local configuration and the account password hash, cleared the account lockout, and revoked its existing sessions. No credentials were recorded in engineering memory or command output.
* Verified the saved password against the committed database hash and confirmed the account remained an unlocked Super Admin. The HTTP sign-in flow was outside this check.

## Resizable chat sidebar (2026-12-02)

* The desktop workspace sidebar now has a 10 px hover/focus target on its right edge. Pointer dragging resizes the Chats/Projects column from 220 to 420 px, disables layout transitions while actively dragging, and shows the Clyptus orange guide line. The existing collapse animation and mobile drawer are unchanged; the resize handle is hidden at 900 px and below.
* The separator is keyboard accessible: Left/Right adjust by 16 px, Home/End select the limits, and ARIA exposes the current/minimum/maximum width. Each signed-in profile keeps its own `sidebar_width` in the existing namespaced browser storage; invalid or unavailable storage safely falls back to 260 px.
* Desktop collapse no longer hides the mobile drawer when crossing the breakpoint. Cancelled pointer drags restore the starting width.
* Full frontend suite: **455 passed**. Production build and `git diff --check` passed. Headless Chrome with mocked APIs verified the hover guide and cursor, live drag and alignment, maximum width, saved width after reload, keyboard limits, desktop collapse, mobile drawer, and return to desktop. The local reproduction script is `scratch/sidebar-browser.mjs`.

## CI remediation implemented; clean-environment verification blocked (2026-12-01)

* Branch `feature/rfp-improvements` started clean at `4a01c94`; target main still `cf65251` per read-only remote verification. No commit/push/merge/deploy. See `docs/CI_REMEDIATION_2026-12-01.md` for full failure matrix, exact hashes, file list and review commands.
* Applied temporary APP_ENV_FILE CI wiring, React Router 7.18.5 compatible security patch, deterministic detached/trace tests (five parameter repetitions each), fixture-scoped real pgvector ordering/cosine assertions, LF identifier serialization/hash checks, explicit external-corpus marker/authorized command, and four RFP Ruff cleanups. Auth-only ingestion test now mocks real ingestion to avoid scanning the private local corpus.
* Verified: frontend 452 tests (both workflow and documented test invocations), clean npm reinstall, production audit zero vulnerabilities, TypeScript, production build, lint (existing warnings). Ruff 0.15.22 F/E9, Python compileall and pip check pass. Dev/prod Compose config pass including a scratch directory without root .env; scripts parse and unfilled-template validator rejects as expected. Original five repaired backend nodes passed together before expanded regressions.
* Local broad-run constraints: DEBUG environment invalid without process override; local rate limits disabled; host pytest temp/cache directories inaccessible. CI-like process settings and workspace scratch paths resolve those configuration/fixture failures. Earlier broad runs stalled past 91% because auth test invoked real ingestion. Expanded run before final corrections: **2120 passed, 7 failed, 4 skipped, 8 deselected**. One newly added checksum import error and four Bash-selection failures were subsequently fixed/verified. One existing migration test lacks CREATE SCHEMA permission; one existing corpus test retrieved below its fixed threshold. See final report for full-run status.
* Final focused suite after checksum-import/Bash-resolution corrections: **236 passed, 2 skipped, 1 deselected** in 43.95s, including ten concurrency parameter cases. Bash test executes `shutil.which`'s resolved path because bare subprocess names selected the System32 WSL shim despite Git Bash first on PATH. **Final full run: 2125 passed, 2 failed, 4 skipped, 8 deselected** in 167.27s. Remaining failures: corpus-score assumption and CREATE SCHEMA privilege; all originally reported failure nodes pass. No clean Linux/Actions claim.
* Fresh database creation refused (application role lacks CREATEDB); no running Docker containers found. Tests use only the existing `_test` database. Fresh migration database unavailable, Linux and actual GitHub Actions unverified. Original private curated corpus is unavailable and must not be reported verified. No production vectors, providers, credentials, `.env` or database volumes changed.
* Ignored local harness `scratch/ci_remediation_run.py` sets CI-like process configuration and accepts pytest args. Final verification uses workspace basetemp/cache. Review final report for completed results before publishing; do not treat the original owner's 2,111/5 CI count as a new local result.
* Attempt to start a new independent Docker pgvector container `revclyra-ci-remediation-pg` on localhost 15432 stalled without output; port stayed closed and start was interrupted. Inspect that name before retrying: creation was not confirmed while Docker was unresponsive. No existing containers/volumes were deleted. Fresh database and private corpus verification remain blocked by the local environment.

## RFP quality remediation blocked by host disk exhaustion (2026-12-01)

* The requested end-to-end RFP root-cause investigation was started by reading the supplied brief, repository instructions, current RFP handover, project context, implementation map, plan, and discovery documentation. No application code was changed.
* Further source inspection, edits, and verification could not run because Windows returned `There is not enough space on the disk (os error 112)` while creating the command helper log. A separate Node-based read attempt also terminated unexpectedly under the same host condition.
* Resume only after freeing sufficient host disk space. Then inspect the complete discovery, generation, verification, rendering, API, schema/model, frontend, and focused test paths before editing. Preserve all existing uncommitted work and do not expose `.env` values.
* Unverified code-level concerns suggested by current documentation, not yet confirmed against implementation: every section may not receive the full approved global context; section-specific requirements may replace rather than supplement that context; unsupported technical evidence may trigger whole-section generic replacement; and present coverage checks may be primarily identifier/presence based. Do not treat these as established root causes until source and runtime evidence confirm them.

## Adaptive SAP BRIM RFP Builder follow-up (2026-12-01)

* Corrected the exact-request discovery failure: user-authored quoted facts are captured as confirmed values; reanalysis filters known confirmed facts before schema validation; requirement aliases prevent repeat questions; generic landscape templates are rejected; option aliases collapse to one visible choice. The frontend preserves progress when the same question batch refreshes. Answer batches have durable IDs and idempotency receipts, and optional items can be deferred instead of blocking review.
* On the isolated PostgreSQL database `sap_brim_dev_test`, live provider analysis of the global subscription/streaming request persisted 43 structured requirements and reached editable `requirements_review` with no unresolved mandatory requirements. Retrying the same answer payload returned the original answer message ID. Approval created the immutable snapshot. The live planner returned a schema-validated five-section plan with one technical section after deterministic normalization. These are real provider checks using the existing fallback path.
* **Current verification:** focused backend discovery/generation suites: **35 passed**. Frontend suite: **443 passed**. Production build passed with the existing large-bundle warning. Python compilation and final diff checks are recorded in the session report.
* **Generation remains blocked in the test environment:** the approved session called Scholar retrieval, but the isolated PostgreSQL database contains no evidence passages. A retry could not load BAAI/bge-m3 processor from the local cache while offline. No grounded RFP or DOCX was produced; the session is `generation_failed`, with the approved snapshot retained for retry. Do not claim live document/export completion. Preserve existing embedding and retrieval configuration; no production corpus was copied.
* The user explicitly requested Phases 6?7 and authorized the isolated live test. The local `:8000` backend remains stopped. `.env` and production data were not changed. Preserve unrelated pre-existing working-tree changes. Do not commit, push, merge, deploy, or restart `:8000` without the owner's instruction.

## Adaptive SAP BRIM RFP Builder (2026-12-01)

* Phases 6–7 add section-wise RFP generation and verification in `backend/app/services/rfp_generation_service.py`, wired through the owned/versioned API in `backend/app/api/document_discovery.py`. Approval stores canonical JSON plus SHA-256 in new reversible Alembic revision `0023_rfp_generation_state`; generation always reads this snapshot. LLM-planned sections must include four mandatory narrative sections and dedicated, distinct technical queries. Each technical section calls existing `rag_service.process_query` sequentially with its focused query and only the applicable approved requirements, preserving existing Scholar retrieval/access-group/grounding/citation behavior. This path does not modify ingestion or embeddings.
* Section progress streams into the existing chat. Final output includes verified requirement bullets, SAP evidence citations, a traceability matrix, quality findings, unresolved assumptions/ambiguities, and the existing authenticated DOCX export link. Quality checks cover section/requirement coverage, citation IDs, grounding, duplicate requirements, unsupported claims, contradictions, consistency, readability, and deterministic document structure/formatting. One corrective round is bounded to three affected sections. One-section regeneration reruns full-document verification and export. The questionnaire styling and existing discovery behavior are preserved; the feature remains off unless `DOCUMENT_DISCOVERY_ENABLED=true`.
* **Mocked verification:** backend generation/discovery/document/export suites passed **72 tests** (offline provider keys); frontend passed **441 tests**, and `npm.cmd run build` passed. The isolated empty PostgreSQL database `sap_brim_dev_test` reached revision `0023_rfp_generation_state`; regression tests plus a direct snapshot/generation-state round trip passed. Full mocked workflow cases cover telco, utilities and subscription, and approval snapshot immutability plus bounded corrective targets are covered. The build reports the existing greater-than-500-kB bundle warning. Pytest needed process-local `DEBUG=false`, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, and a workspace-local `--basetemp` because host `D:\pip-temp\pytest-of-yuvar` is inaccessible.
* **Live provider verification:** synthetic telecommunications, utilities, and subscription snapshots each returned schema-validated section plans with dedicated technical retrieval queries. The configured fallback handled a Groq 429. One utilities attempt hit a Windows console encoding error; retrying with UTF-8 output returned a valid seven-section plan with three technical sections. Live checks covered planning only; retrieval/generation/export were tested with mocked Scholar and export dependencies. The isolated PostgreSQL database contains no cloned knowledge base, so live evidence grounding is still unverified.
* `DOCUMENT_DISCOVERY.md` documents endpoints, snapshot integrity, architecture, rollout and these test limits. The local `:8000` backend remains stopped. Preserve existing unrelated working-tree changes. Do not commit, push, merge, deploy, or restart the local backend without the owner's instruction.

## BGE-M3 embedding throughput: benchmark and plan, awaiting owner review (2026-11-28)

* **Cause of slow ingestion:** with `RAG_DENSE_EMBEDDING_PROFILE=bge_m3`, every chunk is also embedded by BGE-M3 on CPU (PyTorch, 4 threads), all at once inside `_promote`.
  - That pass is about 1.1–1.5 s per chunk, versus 47 ms for MiniLM.
  - Extraction plus chunking of 1,014 pages took about 3 s.
  - A full re-embed of the 31,849-chunk knowledge base is about 10–13 hours.
* **Measured on this host (256 real chunks, ms/chunk):**

  | Variant | ms/chunk |
  |---|---|
  | PyTorch, 4 threads (production) | 1,136–1,461 |
  | PyTorch, 8 threads | 857 |
  | ONNX FP32, 8 threads | 664 |
  | ONNX dynamic INT8, 8 threads | 330 |
  | BGE-small | 85 |

  Batch size does not matter; threads do.
* **Fidelity and proxy results:**
  - ONNX FP32 equals PyTorch (cosine 1.0000).
  - Dynamic INT8 changes 17% of top-10 results (top-1 same 71%), so it does not meet "no accuracy compromise".
  - BGE-small is worse on both non-circular proxies (identifier hit@10 and module p@5; CIs below 0), so a model change is not recommended.
  - No SME-labelled set exists for the current corpus; the `sap_brim_quality_v2` evidence documents are not in `knowledge_base/documents`.
* **Spec, evidence and plan:**
  - Spec and evidence: `docs/superpowers/specs/2026-11-28-embedding-throughput-benchmark.md` (scripts and raw results in the `-artifacts/` folder).
  - Plan: `docs/superpowers/plans/2026-11-28-bge-m3-embedding-throughput.md`.
  - Lossless path: about 2×. 3–5× only via an INT8 profile that passes the Task 0 fidelity gate, with owner approval.
* **Unverified or blocked:**
  - The interleaved timing repeat, the concurrency test and the partial-INT8 variants are incomplete. The owner's :8000 backend started at 23:39 with BGE-M3 loaded; it busied the CPU and left too little memory to quantize. Plan Task 0 needs a quiet machine.
  - Benchmark models and vectors live only in the session scratchpad on D:.
* **No changes** to application code, the database, `.env`, the active profile or any vectors. Documentation only, no commit.
* **Related:** the chunking-failure investigation below (seven 512–1,052-page PDFs failing at page 1 with `PROCESSING_ERROR`) touches the same `_stage_chunks` and segment path that Plan Task 3 changes. Resolve or reproduce it before or alongside Task 3.

## Document chunking failure investigation (2026-11-28)

* At 00:13 IST the development database held 103 completed PDFs and nine failed PDFs. The nine had zero searchable chunks. Earlier jobs recorded a page-limit failure for all nine. In the 27 November 18:56 IST run, the two Convergent Charging error code manuals (3,130 and 3,242 pages) still exceeded the 2,000-page cap. The other seven PDFs (512 to 1,052 pages) exhausted three attempts with `PROCESSING_ERROR`, next page 1 and zero saved chunks.
* Read-only verification reproduced both page-limit rejections. For the other seven originals, replaying pages 1 to 25 with the current extractor, chunker and offline embedding model produced 573 chunks with finite vectors. The staging code assembled each row in memory. The original worker traceback was unavailable, and the replay did not exercise the database write. The failing operation for those seven remains unconfirmed. A retry of one affected guide with worker exception capture would distinguish the remaining causes.
* The per-document report is `output/pdf/document-chunking-failure-report-2026-11-28.pdf`. Verified the extracted page counts and replay totals and inspected the rendered single-page PDF. Diagnostics used read-only database transactions. No ingestion jobs were started or modified.

## CI security-branch fixes (2026-12-02)

On `feature/security-integration-2026-12-02`, fixed the missing `Settings.APP_DOMAIN`, removed Redis host-port publication from production Compose, reordered SSRF validation so DNS private-address rejection precedes domain allowlisting, and standardized SAP ingestion rejection to HTTPS-only destinations. Added focused regressions for APP_DOMAIN/Redis Compose exposure/private-IP ordering and updated the stale non-HTTPS expectation. Frontend `npm run lint` and `npm run build` pass; Python compilation and Compose config validation pass with dummy values. Full backend pytest remains unverified locally: the repository `.env` has an invalid `DEBUG=release` value unless overridden, and pytest hangs while the database-backed fixture waits for PostgreSQL in this environment. The exact GitHub Actions PostgreSQL service was not available locally. `PROJECT_CONTEXT.md` and `IMPLEMENTATION_MAP.md` were not present at the repository root.

## Audit-cleanup continuation (2026-11-27)

The audit-cleanup working tree is `D:\\New folder\\SAP_BRIM_Ai-cleanup` on `cleanup/audit-implementation`, based on `abc5cdc`; it is intentionally dirty and includes owner/Claude changes. Do not reset, clean, or modify the main working tree. The supplied PDF was parsed into a 115-finding tracker: 97 implementation recommendations and 18 investigations, plus 20 retain decisions. Current evidence records **80/97 implementation recommendations (82.47%) verified** and **86/115 findings (74.78%) verified**. The remaining work is deliberately bounded: API-05/08/11/13, AI-01/03/16/21/22/24/37, FE-06/16/21/24, and INF-01/02/03/04/07/10/15/16/21/22/23/25/26; several require owner or deployment evidence.

Latest verified changes include a shared message-entrypoint, provider client factory, greeting and SAP technical pattern vocabularies, unified web-search adapter tests, exact SSE token reconstruction, anonymised failed-login audit targets, and separate runtime/test dependency locks. Focused backend verification since these changes: 35 + 58 + 41 + 113 passing tests. A prior full offline backend run was 2,061 passed, 4 skipped, 7 deselected; a final rerun was stopped at collection by a host `MemoryError` while Alembic loaded, not by an application assertion. Frontend verification in a disposable checkout: 404 tests passed, build passed, and light/dark browser smoke passed for chat, Super Admin, and organisation admin. Docker production images built successfully. An isolated runtime-compose stack was started, but image/health follow-up was blocked because the approval service rejected the elevated Docker command for exhausted workspace credits; do not claim runtime deployment verification.

> **Schema work warning (repeated from KNOWN_ISSUES, 2026-11-01):** the owner's dev backend (:8000, `sap_brim_dev`) runs from this working tree with `AUTO_MIGRATE` on by default.
> - Any new migration or backend edit goes live on the owner's data at that server's next start or auto-reload.
> - Before schema work, ask the owner to stop that backend, or to set `AUTO_MIGRATE=false`.
> - This happened with BRIM migration 0020 on 2026-11-24.

## Full-row Organisation Admin sidebar disclosure (2026-11-27)

* Admin Dashboard and Knowledge & AI labels and icons now invoke the existing chevron handlers. The label padding covers the former gap, and the chevron button spans the height of the row. Both buttons announce the same expansion state. The label retains its icon selection behavior, and the two click targets each toggle once.
* Knowledge Hub and All topics already handled disclosure across their full rows. They retain their existing navigation and filtering handlers.
* Verified all 406 frontend tests, production build, targeted lint and `git diff --check`. Chrome with mocked API responses checked row clicks, keyboard controls, chevron direction, hover and selection, topic filtering and Activity navigation in desktop light and dark, 375px mobile dark and 680px landscape light. No outstanding blockers.

## Chat title rollback and Super Admin navigation (2026-11-27)

* User workspace now uses the shared Super Admin navigation row above the existing sidebar divider. The Super Admin profile and its Settings & Theme link stay below the divider. The standalone Settings row and header workspace link are removed. System configuration, the sign-in toggle and notifications keep their existing positions and routes.
* At the owner's request, restored first-question chat titles and the existing manual rename path in the shared workspace and projects. Removed the title-specific provider adapter, browser polling code and unused integration patch. Migration `0022_chat_titles` remained isolated and was never applied to the development database. The server-stop request from the prior session is withdrawn.
* Verified 406 frontend tests, the production build, 33 focused backend tests and `git diff --check`. Chrome with mocked APIs checked first-question titles in the workspace and a project and rechecked the Super Admin sidebar in desktop light, mobile dark and mobile landscape. Live database and provider flows were outside this rollback verification. No outstanding blockers.

## Shared chatbot sidebar shortcuts (2026-11-27)

* The shared chatbot sidebar omits the standalone Settings and SAP + BRIM Guide rows for every account. The existing Admin Dashboard links for organisation owners, organisation admins and Super Admins, and Knowledge Hub link for organisation members, sit directly above the profile. The Settings route, profile menu and Guide component are preserved. Both admin consoles retain their existing code.
* All 406 frontend tests and the production build passed. Chrome with intercepted API responses verified the existing divider, spacing and alignment for individual, organisation member, owner, organisation admin and Super Admin accounts across desktop light and mobile dark. It also verified in-session navigation through both Dashboard destinations and Knowledge Hub, and Settings access from the individual profile menu. Live API responses were outside the browser run. No outstanding blockers.

## Organisation Admin shortcut in the chatbot footer (2026-11-26)

* Moved the existing owner/admin shortcut below the chatbot sidebar divider. The order is SAP + BRIM Guide, Admin Dashboard, Settings and account profile. The same row class, icon and `/app/organisation/admin` destination carry over. The in-repo Super Admin sidebar served as the positioning reference.
* Verified 402 frontend tests, the production build and `git diff --check`. Chrome confirmed the divider and row order, unique shortcut, hover styling, and same-session console navigation for a desktop owner and mobile admin using intercepted API responses.

## Workspace link above the profile divider (2026-11-26)

* Moved the same User workspace link immediately before the existing profile footer. The footer keeps its divider and pinned profile, and the link stays outside the scrolling navigation. No styling or routing code changed.
* Verified 402 frontend tests, the production build and `git diff --check`. Chrome verified the link, divider and profile order and scroll anchoring, hover styling and same-session navigation in desktop light and mobile dark using intercepted API responses.

## Organisation console workspace link placement (2026-11-26)

* User workspace sits directly above the existing account profile in the non-scrolling sidebar footer. The single link uses the shared admin navigation row styles and keeps its `/app` destination.
* Verified 402 frontend tests, the production build and `git diff --check`. Chrome verified the unique link, footer placement while scrolling, default and hover colours, and chatbot navigation in the same session without another document or auth profile request. Browser checks used desktop light and mobile dark with intercepted API responses.

## Organisation console parent and submenu selection (2026-11-26)

* Parent label buttons control icon-only selection. Separate, keyboard-operable chevrons use the existing Admin Dashboard and Knowledge & AI expansion state. The rows reuse the existing Super Admin sidebar classes and colour tokens.
* Existing route selection highlights Members, Activity, Settings or Knowledge Hub. Selecting All topics or an individual topic hands the highlight from the Hub link to that filter without changing filtering. Opening a menu adds no submenu selection. Scoped submenu hover temporarily uses the shared grey fill and restores the selected fill on pointer leave.
* Verified 402 frontend tests, the production build, targeted lint and `git diff --check`. Chrome checked independent parent selection and chevrons, single submenu highlight, palette and hover restoration, topic filtering and switching back to Activity in desktop light, desktop dark and the mobile drawer. Browser checks used intercepted API responses. The in-repo Super Admin stylesheet served as the visual reference.

## Knowledge Hub and All topics hover precedence (2026-11-26)

* Scoped the shared hover fill to Knowledge Hub and All topics so it takes precedence even on selected rows. Hover entry uses the grey fill immediately and unselected rows return immediately to their neutral colour and icon. The existing route and filter selectors still determine selection independently of expansion.
* Verified 401 frontend tests, the production build and `git diff --check`. Chrome covered both themes, including selected hover using the grey fill with no background transition, mouse-leave restoration, neutral styling while All topics remains expanded under an individual filter, and unchanged individual-topic styling. Browser checks used intercepted API responses.

## Distinct Knowledge & AI hover and selection (2026-11-26)

* Removed the Knowledge & AI alias that made hover and selection use the same fill. The section now inherits the theme's shared `--adm-sidebar-hover` and `--adm-sidebar-active` values. The heading uses pointer focus when expanded, the Hub uses its current route, and topic rows use their current filter. Expansion alone adds no selection.
* Verified 400 frontend tests, the production build and `git diff --check`. Chrome matched both hover and selected colours to Admin Dashboard in light and dark mode. It verified that expanding the topic list leaves inactive topics neutral and that changing filters restores the previous row. Browser checks used intercepted API responses.

## Knowledge & AI topic row styling (2026-11-26)

* Knowledge Hub and topic rows use the shared admin hover styles. The current Hub route and the current topic filter use the neutral hover grey for selection and the shared orange icon. The selected fill is scoped to Knowledge & AI and the count badges stay grey. This is a CSS-only application change.
* Verified 400 frontend tests, the production build and `git diff --check`. Chrome checked hover, selection and deselection for the heading, Hub, All topics and all eight topics in both themes. It also checked topic filtering and returning to the Members section using intercepted API responses.

## Knowledge & AI hover and selection (2026-11-26)

* The heading adopts the existing Admin Dashboard row classes for typography, sizing, transitions and hover. The expanded heading's pointer focus reuses the disclosure selection rules with the neutral hover fill, so it keeps the highlight as the pointer leaves and clears it on collapse or focus moving elsewhere. Existing event handlers and topic styles were retained.
* Verified 400 frontend tests, the production build and `git diff --check`. Chrome verified matching row metrics and hover, persistent pointer focus, collapse, deselection and neutral topic rows with intercepted API responses. Other browsers were outside the verification run.

## Knowledge & AI highlight rollback (2026-11-26)

* At the owner's request, restored the version immediately before the click-based selection highlight. The heading keeps the matching Admin Dashboard text and muted Brain Circuit icon with a transparent background. Existing navigation and topic styling were retained.
* Verified all 400 frontend tests, the production build and `git diff --check`. The generated CSS and JavaScript hash names match the pre-highlight build. Browser verification was not rerun for the rollback.

## Knowledge & AI heading text (2026-11-26)

* The heading uses the Admin Dashboard row's `--adm-sidebar-text` colour token, size, weight, line height and letter spacing, with the uppercase display and existing alignment retained. The scoped rule affects the heading text. The icon uses the shared muted icon colour.
* Verified 400 frontend tests, the production build and `git diff --check`. Chrome in both themes confirmed the computed text styles match Admin Dashboard and checked icon alignment, transparent backgrounds, and keyboard and pointer expansion with intercepted API responses.

## Knowledge & AI heading icon (2026-11-26)

* Added a decorative 16 px Brain Circuit icon with a 2 px stroke to the Knowledge & AI heading. The heading uses the shared muted icon and heading colours. Its text fills the gap between the left icon and right chevron within the existing padding.
* Verified all 399 frontend tests, the production build and `git diff --check`. Chrome in both themes matched the heading's typography, padding and height to Organisation Management and matched icon colour, dimensions, stroke and horizontal alignment to Admin Dashboard. The heading stayed transparent and toggled with keyboard and pointer. Browser checks used intercepted API responses.

## Knowledge & AI sidebar colours (2026-11-26)

* Scoped the styling to Knowledge & AI in `org-console.css`. Navigation rows stay transparent, icons and chevrons use the shared admin greys, and count badges use a neutral grey fill and text. Selected text and keyboard focus cues remain.
* Verified 398 frontend tests, the production build and `git diff --check`. Chrome checked computed light and dark colours for Knowledge Hub, All topics and all eight individual topics, including hover, selected and expanded states. It also checked that the Admin Dashboard retained its hover styling and that topic filtering worked against intercepted API responses. Live API responses were outside the browser run.

## Knowledge Hub navigation alignment (2026-11-26)

* The dashboard starts with Knowledge & AI collapsed. It opens to Knowledge Hub, which opens the existing Hub route and shows All topics. Direct Hub entries reveal the parent rows and keep individual topics collapsed. Collapsing either parent on the Hub hides its descendants while preserving the current results, active topic and search. The console reuses the admin group, row, icon, chevron and indentation styles.
* Verified 397 frontend Vitest tests, the production build, targeted lint and `git diff --check`. Chrome with intercepted API responses passed the three-level disclosure sequence, keyboard and compact navigation, desktop row metric and chevron alignment checks, active counts, filtering with search, and mobile scrolling. Desktop light and mobile dark screenshots were inspected. Live API responses were outside the browser run.

## Organisation Admin Knowledge Hub sidebar topics (2026-11-26)

* The Knowledge Hub route places `KnowledgeTopics` under the existing Knowledge Hub link in the console's scrollable sidebar. All topics starts collapsed, selects the unfiltered category and toggles the topic list. The existing page state supplies API category labels, order, counts and selection via a sidebar portal. The content uses the full console column. Regular organisation members continue to see the inline topic controls.
* Verified 396 frontend Vitest tests, the production build, targeted lint and `git diff --check`. Chrome with intercepted API responses passed desktop light and mobile dark checks for all eight topics in API order, zero and nonzero counts, active highlighting, keyboard expansion, filtering together with search, short-viewport scrolling, compact navigation and the regular-member view. Live API responses were outside the browser run.

## Organisation Admin Console layout (2026-11-26)

* The console reuses the implemented Super Admin shell as the visual reference. The Admin Dashboard disclosure links to Members (`/app/organisation/admin`), Activity (`/app/organisation/admin/activity`) and Settings (`/app/organisation/admin/settings`). Knowledge Hub keeps `/app/organisation`, including links from chat sharing and existing organisation sign-in redirects.
* `AppLayout` mounts the console on these routes for organisation owners and admins using the existing role predicate. It renders the existing chat layout for regular members. The top-bar User workspace and the chatbot's upper Admin Dashboard link switch views inside the shared session. The console account menu uses the existing workspace profile and theme destinations and organisation sign-out destination.
* Verified all 394 frontend Vitest tests (63 files), the production build and `git diff --check`. Targeted lint reports five pre-existing warnings in `AppLayout.tsx` and no errors.
* Chrome against the production bundle with intercepted API responses passed desktop light and mobile dark navigation, disclosure and drawer keyboard controls, active states, browser history, protected member redirects, and the session-preserving workspace round trip. It exercised member creation, role changes, deactivation, reactivation and password reset, Activity, settings saves, and Knowledge Hub search, topic filtering, likes and the answer drawer. Saved chats and project conversations opened correctly, and the Chat and Projects expansion preferences survived the console round trip. Live backend and data isolation workflows were outside the browser run.

## Ingestion queue for unlimited folder uploads (2026-11-26) - uncommitted, on `fix/restore-env-example`

* **Owner request.** Upload any number of folders and documents. "Process all" runs a managed, balanced, resumable, fault-tolerant queue that survives restarts, the chatbot stays available, and there is a Pause / Resume button. The owner asked for a production-grade architecture and left the design to Claude. Design: DECISIONS 2026-11-26; files: CHANGELOG 2026-11-26.
* **Schema:** migration `0021_ingestion_queue` (additive: 4 tables plus `documents.source_path`).
  * Applied only to the throwaway `sap_brim_ci2_test`.
  * The owner's :8000 backend was **not running** this session. It will apply 0021 to `sap_brim_dev` on its next start (`AUTO_MIGRATE` defaults to True). Tell the owner before they start it, or have them set `AUTO_MIGRATE=false` first.
* **Goes live:**
  * The backend in dev runs the worker inside the API (`INGESTION_WORKER_MODE=embedded`, the default). Production compose runs the new `ingest-worker` service; deploy it with `docker compose up -d --build`.
  * The frontend needs a Vite reload or a rebuild.
* **Verified:** see the changelog. Full backend suite: 1997 passed, 29 failed, 3 skipped, 7 deselected on `sap_brim_ci2_test` (final code, after the review fixes). None of the 29 is caused by this change. 28 fail identically with the original `retrieval_service.py` swapped back in: `test_identifier_lookup` 15, `test_rag_hot_path_loops` 3, `test_audit_auth` 3, `test_org_activation` 2, `test_rag_thin_evidence_policy` 2, and one each in `test_rag_pipeline_v2` (test_11), `test_grounded_contract_and_packing` and `test_sap_brim_quality_v2_dataset`. The 29th is `test_audit_migrations`, the known local permission problem. Most come from the dev `.env` (bge_m3 profile, rate limits) and the test DB contents.
* **Code review:** an independent review found 7 defects (orphaned running tasks, job/enqueue races, writes without a lease check, and others); all are fixed with regression tests (changelog).
* **Unverified / blockers:** no browser check (folder picker, drag and drop of folders, the new panel); containers not built or run; no load test; index rebuild CPU on a large corpus unmeasured; the resource-guard thresholds are untuned defaults (KNOWN_ISSUES INGEST-001).
* **Test environment:** `sap_brim_dev_test` does not exist. Tests ran with `TEST_DATABASE_URL` pointing at `sap_brim_ci2_test`, built from `.env` by a scratch wrapper that prints no credentials. One leftover queued job created there by the old concurrency test was cancelled. There, `ingestion_staged_chunks.embedding` was altered to `vector(384)` and the UNIQUE (task_id, chunk_index) constraint was added by hand, because both were added to migration 0021 after it had been applied.
* **Next steps:**
  * check the admin page in a browser with a real nested folder (Chrome and Edge);
  * build the production images and run `ingest-worker` on staging;
  * measure index-refresh cost and tune `INGESTION_INDEX_REFRESH_SECONDS` / `INGESTION_MAX_CONCURRENCY`;
  * consider moving `ingest.py` (CLI) onto the queue.

## Follow-up suggestions removed (2026-11-25) - uncommitted, on `fix/restore-env-example`

* Chat UI box removed; backend `FOLLOWUP_QUESTION_COUNT` defaults to 0 (no generation, no LLM call); the in-answer "targeted follow-up questions" prompt lines are removed. See the changelog.
* Goes live on the :8000 backend's next start or reload. The frontend needs the Vite dev server to reload, or a rebuild for production.
* Not checked in a browser.

## Question scope: every SAP BRIM connection checked before declining (2026-11-25) - uncommitted, on `fix/restore-env-example`

* **Owner request.** Answer every question connected to SAP BRIM, check every way a question could be BRIM, answer BRIM follow-ups in the chat, and reject only what has no connection.
  * Owner's choice: standalone MM/SD/FI/ABAP questions are **answered from the BRIM angle**.
  * See DECISIONS 2026-11-25 and the changelog.
* **Files changed:**
  * `intent_analyzer.py` (prompt and `parse_analysis`), `llm_service.py` (`BRIM_SCOPE_RULE`, also added to Sprint);
  * `brim_scope.py` (`NO_BRIM_LINK_SAP_TERMS`, `BRIM_LINKED_SAP_TERMS`), `sap_classifier.py`;
  * 3 test files; `.env.example` comment.
* `.env`: `BRIM_ONLY_SCOPE` changed from False to True. With False, every SAP question was accepted and the answer prompts had no BRIM rule.
* **Verified:**
  * Scope-related test files: 157 passed. The 2 failures there need a database and failed the same way without it.
  * Live intent model: 21/22, then 17/17 and 2/2 on edge cases.
* **Full backend suite.** Run against throwaway `sap_brim_ci2_test` via `TEST_DATABASE_URL`, because `sap_brim_dev_test` does not exist: 1873 passed, 85 failed, 22 errors, 3 skipped.
  * Rerun of the 107 failing tests with this change stashed and `BRIM_ONLY_SCOPE=False`: 106 fail the same way.
  * The 107th, `test_conversation_memory::test_10_no_fabrication...`, passes alone but fails in a full-file run. The cause is an earlier test poisoning the shared session ("expected 384 dimensions, not 1024" on `messages.embedding`). It is order-dependent and does not touch any changed module.
  * The pre-existing failures are environment/data issues, not this change: `sap_brim_ci2_test` is in a different state than in this morning's 1949-pass CI reproduction (embedding dimension, knowledge-classification, identifier lookup, and similar).
* **Not verified.** The answers themselves were not checked in the browser or with the full answer pipeline; only the scope decision was checked live.
* **Goes live** on the :8000 backend's next start or reload. No migration.
* Test-run leftover `knowledge_base/documents/deletion_test_doc.txt` was removed.
* Unresolved: the suite hangs in `test_capacity_and_resilience.py::test_a_hung_dependency...` when the `_test` database does not exist. `pytest-timeout` is not installed.

## Chat failed-answer box removed; `.env.example` restored for CI (2026-11-25) - branch `fix/restore-env-example` (pushed to `target`; PR to `main`)

* Branch `fix/restore-env-example` was created from `target/main` (`c8efa17`, which includes merged PR #1). The owner approved the commit, push and PR.
* CI backend failures: about 10 tests assumed a live-database clone and dev `.env` settings. They are fixed in the tests only (see the changelog). Local CI reproduction on an empty database: 1949 passed, 4 skipped, plus 1 local-only failure (`test_audit_migrations`, a permission problem on the owner's `sap_brim_ai_empty_test`; CI skips it).
* Throwaway databases created for this work: `sap_brim_ci_test`, `sap_brim_ci_empty_test`, `sap_brim_ci2_test`. Worktree: `D:/New folder/ci-wt`. Not removed yet.
* `.env.example` is restored. It fixes CI's `compose` job; the commented-out `RAG_DENSE_EMBEDDING_PROFILE=minilm` is now uncommented.
* Chat: the "Generation interrupted. / Retry" box under failed or stopped answers is removed. The owner asked for this because the answer already says it could not answer.
* Verified: tsc clean; vitest 372/372 (2 new); `vite build` passes; `test_single_env_file.py` 6/6; CI compose steps run locally (compose config OK, `validate_env.py` refuses the unfilled template, scripts parse).
* **Not verified in a browser.** This is a pure removal, covered by the render test.
* Same branch: `vite.config.ts` now scans only `index.html` for dependencies and stops watching `.venv`, `venv` and `dist`. The cold dev-server first load went from 166 s to 1.6 s (see the changelog). Pending owner decision: delete the stray `frontend/.venv` (PyTorch, unused).
* The 61 knowledge_base PDF deletions in the working tree are intentional and stay out of commits.

## Super Admin › System configuration shows the real settings; Settings sized like the chat app (2026-11-25) — PR to `target/main`

**Where the work is.**
- Branch: `feature/admin-settings-system-config`, created from `target/main` (SAP-BRIM/BRIM_Deployment-).
- The owner deploys from that remote. `target/main` is an orphan commit whose tree equals local `58cecd4`.
- A pull request to `main` was requested by the owner.
- Rollback: revert the commit.

**Settings (owner request, 2026-11-25):**
- `/admin/settings` now uses the chat page's 16px base size and 760px column: `.adm-content>.settings-page`. The admin shell's 13px base had shrunk the dropdowns and the 1200px rule widened the page. In the browser, every measured element now equals `/app/settings`.
- `LanguageCard` now shows **Question language first, Answer language below**. This applies in both the chat and admin Settings; there is a vitest for the order.

**Repository state.** The owner committed the redesign, BRIM and admin Settings work on 2026-11-25:
- `ff06325` "Updated SAP BRIM AI codebase";
- `58cecd4` "Remove temporary browser files and update gitignore".

So the only uncommitted code is this fix. The older `redesign.patch` and `brim-knowledge-folders.patch` are relative to `2946a21`.

**What was wrong on `/admin/system`:**

| Row or text | What it showed | What the code actually uses |
|---|---|---|
| Embedding model | `EMBEDDING_MODEL` (MiniLM) | Retrieval embeds queries with `RAG_DENSE_EMBEDDING_PROFILE` (`.env`: `bge_small_en_v1_5` → `BAAI/bge-small-en-v1.5`, 384). |
| Answer model | `LLM_MODEL (LLM_PROVIDER)` | Answers walk a chain: `LLMService._provider_order` → per-provider models → `LLM_LAST_RESORT_MODELS` in a final pass. |
| Grounding threshold | `GROUNDING_THRESHOLD` (0.65) | Nothing reads it. The gate is `ANSWER_GROUNDING_THRESHOLD` (0.80), which the sandbox already reported. |
| Access-control text | `/rag-inspect/*` accepts the admin API key | It doesn't. |

**The fix:**
- `GET /api/rag-inspect/system-config` gains:
  - `retrieval_embedding {profile, model, dimensions}`; for `minilm`, `EMBEDDING_MODEL`/`EMBEDDING_DIM`; for an unknown profile, null model and dimensions;
  - `answer_model_chain [{provider, model, last_resort}]`, computed with `llm_service`'s own `_provider_order` / `_has_api_key` / `_get_models` and the model pools, so it cannot drift from `generate_answer`.
- `grounding_threshold` now reports `ANSWER_GROUNDING_THRESHOLD`. All existing fields stay.
- The page shows: retrieval model and dimensions; the base model, labelled "Stored chunk vectors, chat memory and the relevance gate"; the ordered answer list with "last resort" tags; and the "Answer grounding threshold".
- The access text now names:
  - the routes that accept the key: `/documents/*`, `/knowledge/brim/*`, `/admin/documents/ingest`;
  - the routes that need a signed-in admin: `/rag-inspect/*` and the other `/admin/*` routes;
  - the `/messages/stream` sanitisation.
- `GroundedGeneratorService` (`GROUNDED_GENERATOR_MODEL`) is instantiated but never called, so it is not listed.
- Files:
  - `backend/app/api/rag_inspect.py`, `backend/tests/test_system_config.py` (6 tests);
  - `frontend/src/services/api.ts` (`SystemConfig`, `AnswerModelStep`);
  - `AdminSystemPage.tsx` (new optional `initial` prop for tests), `AdminSystemPage.test.tsx` (7 tests);
  - `admin-shell.css` (`.adm-dl-hint`, `.adm-model-chain*`, nowrap endpoint paths).

**Verification (2026-11-25):**
- pytest: `test_system_config` 6/6 (each failed first); with `test_admin_portal_security` and `test_role_boundaries`, 67/67.
- vitest: 369/369. `tsc` clean, `vite build` passed, oxlint clean, `git diff --check` clean.
- Browser, throwaway stack: `scratchpad/e2e/system-config.mjs` 24/24. Every row equals the API, the old rows are gone, light, dark and 390 px with no horizontal scroll, 0 console errors.

**Owner's dev backend:** the `rag_inspect.py` change goes live on :8000's next start or reload. There is no migration.

**Knowledge-base PDFs.** The owner deleted them on purpose (confirmed 2026-11-25).
- `knowledge_base/documents/` is no longer tracked in git (2026-11-26, owner decision): only `.gitkeep` is committed and `.gitignore` ignores everything else in it. The 61 PDFs remain in the git history.
- The deletions were left out of the PR commit. Whether to remove them from the repository is the owner's call.

## BRIM knowledge folders, Phase 1 (2026-11-24) — committed by the owner in `ff06325` (2026-11-25)

Super Admin › Knowledge & AI › **BRIM** (`/admin/brim`, `/admin/brim/<id>`): eight folders, automatic filing from chunk text, manual moves, and Preliminary Topic Coverage.

- Full report: `docs/superpowers/specs/2026-11-24-brim-knowledge-folders/REPORT.md`.
- Spec: `docs/superpowers/specs/2026-11-24-brim-knowledge-folders-design.md` (§10 holds the owner's binding conditions).
- Plan: `docs/superpowers/plans/2026-11-24-brim-knowledge-folders.md`. Execution ledger with all rulings: `.superpowers/sdd/2026-11-24-brim-knowledge-folders/progress.md`.

**State.**
- **Code:** nothing committed; the owner forbids commits.
- **Migration** `0020_document_categories` (3 new tables) is applied to the throwaway `sap_brim_redesign_test`. It is **also on `sap_brim_dev`**: the owner's own :8000 backend runs from this working tree with `AUTO_MIGRATE` defaulting to True. The owner chose to keep it. That database holds one manual move by an admin (CC → FI-CA).
- **The owner stopped their :8000 backend** while this work finished. It still needs restarting.

**Verified.**
- BRIM backend tests: 102 passed (after the final-review fix).
- Full backend suite: 1861 passed / 64 failed / 19 errors. Baseline was 1758 / 66 / 19. A no-BRIM copy showed the 2 changed outcomes come from test-DB pollution by `test_security::test_admin_ingestion_allowed_with_admin_key`.
- Frontend: vitest 358 passed; `tsc` clean; build passes; oxlint clean on the changed files.
- Browser: 66/66, light and dark, at 1440 / 1024 / 390.
- Real-library read-only report: 18 PASS, 1 REVIEW. CI1–CI4 are Cloud Integration by content and go to Unclassified.

**Before the next change in this repo:** a new migration or backend edit goes live on the owner's :8000 server at its next start or auto-reload. Warn the owner first.

**Open items.**
- KNOWN_ISSUES BRIM-001 (worker is per process), BRIM-002 (one authoritative chunk is enough for "Matching"), BRIM-003 (small UI follow-ups).
- Phase 2: `docs/superpowers/specs/2026-11-24-brim-knowledge-folders/PHASE2_PLAN.md`.
- The throwaway DB now holds real ingested chunks from the test above, which changes two retrieval tests' outcomes there.
- Rollback: §12 of the report.

## Super Admin UI/UX redesign (2026-11-24)

**Follow-up the same day.** The owner found the first look "AI generated", with buttons too big, and asked for it to match the chat workspace.

`admin-shell.css` was rewritten in the chat workspace's visual language. The values were copied from `index.css` `.app-sidebar`, `.chatgpt-chat-item` and `.app-topbar`:

- light sidebar `#f9f9f9` / dark `#171717`;
- 13px rows, selected row `#e2e8f0`;
- small uppercase category labels;
- a 55px top bar with a "Console" tag;
- flat pages with hairline dividers;
- statistics as a single strip with a status dot;
- 32px buttons (28px in tables).

Component changes:

- `AdminTile` and `AdminCardHeader` no longer take an `icon`.
- The sidebar collapse button moved to the logo row; the compact rail is 64px.
- The sign-in switch's visible label is now "New user sign-in"; its aria-label is unchanged.

Behaviour is unchanged. Re-verified: `tsc` clean, vitest 318 passed, build passed, oxlint 9 pre-existing warnings, browser 63/63.

**Second follow-up:** at the owner's request, the account menu (`AdminProfileMenu`) moved from the top bar to the bottom of the sidebar (`.adm-sidebar-footer`), like the chat workspace's profile row.

- It shows the avatar, name and email, and opens upward.
- Compact rail: avatar only, with a tooltip; the menu opens beside the rail.
- Mobile drawer: at the bottom of the drawer.
- The menu no longer repeats the identity block.

Re-verified: `tsc` clean; vitest 319 passed; build passed; `git diff --check` clean; browser 69/69 (6 new placement and on-screen checks). Rollback patch refreshed; reverse-apply check OK.

**Third follow-up (in progress):** the account menu now has the same options as the chat profile menu:

- Your Profile (`/app/profile`);
- Settings & Theme (`/app/settings`);
- a divider;
- Sign out (unchanged).

The inline Light / Dark / System options were removed; the theme is chosen on the Settings page, as in chat. A "Settings" row (`/app/settings`) sits above the account card in the sidebar footer, like the chat sidebar.

Verified: `tsc` clean; vitest 320 passed.

**Fourth follow-up (2026-11-25, owner request): Settings and Profile stay inside the admin portal.**

- `/admin/settings` and `/admin/profile` render the shared `SettingsPage` and `ProfilePage` inside the admin shell (`adminRoutes.tsx`). The owner chose the same sections as the chat page.
- The sidebar Settings row (now a `NavLink`, highlighted on its page) and the account menu use `ADMIN_ACCOUNT_LINKS` (`adminNav.ts`).
- `adminPageTitle` names the browser tab ("Settings · Super Admin").
- `SettingsPage` has an optional `signOutPath`; the admin route passes `/admin/login`. The chat page is unchanged.
- In `admin-shell.css`, `.adm-content>.workspace-page{padding-top:0}`.
- Pre-existing, not changed: the shared Settings page's account avatar has no base style (a bare initial), the same as in the chat app.

**Verified (this closes the third follow-up's open items):**

- vitest 362 passed, `tsc` clean, build passes, oxlint clean on the changed files.
- Browser (`e2e/admin-redesign.mjs`): 83/83, including:
  - the account menu items and both pages inside the portal;
  - the Settings row as the only highlighted link;
  - titles; Dark chosen on Settings;
  - Settings in light and dark at 390 and 1440;
  - Sign out from Settings → `/admin/login`.
- `redesign.patch` was rebuilt as a layer below the BRIM patch (35 files, now including `SettingsPage.tsx`), by `.superpowers/sdd/2026-11-24-brim-knowledge-folders/build_redesign_patch.py`.
  - **Rollback order: the BRIM patch first, then `redesign.patch`.**
  - Simulated on a copy outside the repo, both reversals apply and every frontend file is byte-identical to HEAD.

Owner-approved plan: `docs/superpowers/specs/2026-11-24-super-admin-ui-redesign-design.md`. Frontend only, nothing committed. Report, screenshots and rollback patch are in `docs/superpowers/specs/2026-11-24-super-admin-ui-redesign/`.

**What changed**
- The `/admin` page is now a layout route. `pages/admin/AdminLayout.tsx` holds the sidebar, header and `<Outlet/>`, and stays inside `AdminProtectedRoute` (auth unchanged).
- Each section has its own URL, built from `pages/admin/adminRoutes.tsx`:
  - `/admin`: Dashboard (new, real counts)
  - `/admin/organisations`
  - `/admin/users`
  - `/admin/lockouts`: `AuthenticationControls`, moved out of the System tab
  - `/admin/documents`
  - `/admin/sources`
  - `/admin/sandbox`
  - `/admin/system`
- Unknown `/admin/*` paths redirect to `/admin`. `/app/documents` now redirects to `/admin/documents`.
- `pages/admin/AdminDashboard.tsx` and its test are removed. Its Sources, Sandbox and System sections moved verbatim into `AdminSourcesPage`, `AdminSandboxPage` and `AdminSystemPage`, with the same state and API calls.
- Navigation has one source of truth, `components/admin/shell/adminNav.ts`.
  - `ADMIN_PAGE_ELEMENTS` is typed by `AdminPageId`, so a sidebar entry without a page fails `tsc`.
  - Categories: User & Access Management, Knowledge & AI, Platform Management. Reports & Analytics is omitted because no such feature exists.
- Sidebar behaviour:
  - Categories are independently collapsible (persisted in `localStorage` `clyptus-admin-nav-collapsed`).
  - The category of the current page auto-expands.
  - Exactly one `aria-current` item is highlighted.
  - Compact icon mode with tooltips (`clyptus-admin-sidebar-compact`).
  - Below 1024 px it becomes an off-canvas drawer: hidden from the keyboard while closed, closed by Escape or navigation.
- Header keeps the sign-in switch (`NewUserSignInToggle`: same API, now `role="switch"`), the User Chat Workspace link, notifications, and a profile menu with Appearance and Sign out (same `logout()` + `/admin/login`).
  - Notifications show only real counts: organisations in `requested` plus locked accounts.
  - Account panels fire `notifyAdminDataChanged()` after a change, so the bell and dashboard reload.
- `OrganisationsAdminPanel`:
  - One unfiltered GET `/admin/organisations`, filtered on the client. The server filter is plain equality, so the rows are identical.
  - The status filter lives in `?status=` (dashboard and notification links use it).
  - 5 status tiles; suspended badge is violet.
  - Every action handler is unchanged.
- `DocumentManagementPage`: one heading instead of two (the dashboard banner is gone), brand tiles, charcoal-on-orange Process all button. Its title is now "Documents & ingestion".
- Styling lives in `components/admin/shell/admin-shell.css`.
  - Everything is scoped to `.adm-shell` and built on the `index.css` tokens.
  - Class selectors work around UI-001.
  - Dark tokens mirror `.dark .org-console`.
  - Charcoal text on orange buttons (approved WCAG decision).
  - `organisation.css` and the organisation portal are untouched.
- `hooks/useAppearance.ts` uses the same `clyptus-appearance` key and `theme-change` event as SettingsPage and AppLayout.
- The Login lockouts page reads the lockout timestamps as UTC (`shell/adminTime.ts`); see KNOWN_ISSUES ADMIN-001.

**Intended behaviour changes (disclosed to the owner):**
- `/admin` opens the Dashboard instead of Organisations.
- Pages survive a reload.
- Retrieval sandbox results clear when you navigate away.

**Verification**
- Baseline before any change: `tsc -b --noEmit` clean, `vitest run src` 52 files / 299 passed, `vite build` passed.
- After the change:
  - `tsc` clean.
  - `vitest run src` 55 files / 318 passed. `AdminDashboard.test.tsx` (6 tests) was replaced by `AdminLayout.test.tsx`; also added `adminNav.test.ts`, `adminStats.test.ts`, `adminTime.test.ts`.
  - `vite build` passed; `git diff --check` clean.
  - oxlint on the changed files: 0 errors and 9 warnings, all present in the HEAD versions of the same code (HEAD had 10).
- Browser (Edge via puppeteer-core): **61/61 checks** against a real backend on :8010 and the throwaway database `sap_brim_redesign_test` (migrated to 0019). Test data was created through the real API: 7 organisations covering all statuses, 3 users, 1 account locked by 6 wrong passwords. The run covered:
  - real figures on tiles, dashboard and bell;
  - one highlight per page and the category behaviour;
  - the `?status=` link from notifications;
  - Details, Suspend-cancel, Suspend and Reactivate against the server;
  - the sign-in switch round trip;
  - issuing a one-time key;
  - the sandbox run and live system config;
  - redirects;
  - compact mode and tooltip;
  - dark mode on every page;
  - tablet (1024) and mobile (390) in both themes;
  - no horizontal page scroll;
  - sign-out;
  - zero console errors.
- The browser scripts live in the session scratchpad only.
- The throwaway test backend ran with `RATE_LIMIT_ENABLED=False`, so the automated logins were not throttled. The DB-backed lockout stayed active.

**Left in place / not verified**
- Database `sap_brim_redesign_test` (owner `sap_brim_dev`) was left on the Docker Postgres. Drop it when no longer needed: `docker exec sap_assistant_postgres psql -U postgres -c "DROP DATABASE sap_brim_redesign_test"`. The owner's `sap_brim_dev` and other databases were not touched.
- Not checked with a populated, processed corpus: the test DB had 64 unprocessed documents and 0 chunks. Safari and Firefox were not checked. Screen-reader output was not checked beyond the ARIA attributes asserted in tests.
- Rollback: `git apply -R docs/superpowers/specs/2026-11-24-super-admin-ui-redesign/redesign.patch` (dry-run checked).

## RAG stage architecture: rollout fixes before merge (2026-11-16)

The owner chose to keep everything uncommitted and fix the rollout issues on branch `security-remediation-20261109-hardening` before any merge or PR. Nothing committed. This section supersedes the statements below that call `THIN_EVIDENCE_POLICY_ENABLED` default-on, and the "conftest guard not added" notes.

**Changed**
- `THIN_EVIDENCE_POLICY_ENABLED` now defaults to **False** (`backend/app/config.py`; `test_rag_stage_trace.py::test_flag_defaults`; dated amendment in the design spec; `DEPLOYMENT.md` flag table and known limits; `KNOWN_ISSUES` RAG-STAGE-006). Reason: its reach is unmeasured. With it off, thin evidence keeps today's Reference-mode behavior and the abstain never happens. The other four stage flags stay default-on, `CROSS_ENCODER_RERANK_ENABLED` stays off. To enable it: set `THIN_EVIDENCE_POLICY_ENABLED=True` (it also needs `EVIDENCE_QUALITY_ENABLED`) after measuring, on a live corpus, how many questions turn thin and what the extra metered repair call costs.
- Test guard against live provider calls (`backend/tests/conftest.py`): `GROQ/GEMINI/OPENROUTER_API_KEY` and their three fallback keys each, `LLM_API_KEY` and `WEB_SEARCH_API_KEY` are blanked on `settings` and removed from `os.environ` before any service is imported. New `backend/tests/test_no_live_provider_keys.py` (14 parametrised key checks + one LLM-service/fallback-key check); it failed first (15 failures, because the local `.env` holds real keys) and passes now. `KNOWN_ISSUES` RAG-STAGE-007 is fixed. Side effect: the two tests that used to fail only with the local `.env` (`test_llm_web_fallback_chain::test_rejected_api_key_is_not_retried_for_the_remaining_models`, `test_provider_search_fallbacks::test_web_search_returns_no_results_when_tavily_is_unavailable`) now pass.
- Docs: the single-part-question caveat (post-retry confidence is recomputed from corrective passages scored against the follow-up query; it can only make the evidence count as sufficient, it cannot switch off the web search) is now in `DEPLOYMENT.md` as well as below.

**Verification (project `.venv`, `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1`, `-m "not live"`, provider keys blanked by the new guard)**
- 7 rag-stage files + `test_no_live_provider_keys`, `test_bp_block_regression`, `test_adaptive_rag_pipeline`, `test_reference_mode`, `test_scholar_latency`, `test_rag_hot_path_loops`, `test_audit_rag_pipeline`, `test_rag_generation_unavailable`, `test_rag_stream_authorization`: **226 passed**.
- `test_llm_web_fallback_chain`, `test_provider_search_fallbacks`, `test_provider_key_fallback`, `test_intent_analysis`, `test_sprint_scope`, `test_languages`: **105 passed, 2 failed** (`test_languages.py::test_the_user_picks_an_answer_language_in_settings`, `::test_question_language_defaults_to_the_answer_language_and_can_differ`: PostgreSQL connection refused, BLOCKED).
- `test_chat_modes`, `test_token_savings`, `test_tavily_image_retrieval`: **23 passed, 1 failed** (`test_token_savings.py::test_conversation_size_covers_every_earlier_message`: PostgreSQL, BLOCKED).
- `test_deployment_config`, `test_query_router`: **52 passed, 9 errors** (the nine `test_query_router` DB-fixture tests, BLOCKED).
- `test_capacity_and_resilience`: **19 passed, 2 failed** (`test_health_stays_fast_while_every_worker_thread_is_busy_with_long_requests`, `test_an_exhausted_connection_pool_answers_503_busy_not_500`: PostgreSQL refused, BLOCKED); `test_a_running_stream_does_not_pin_a_database_connection` never finished without the database (hung until the timeout; deselected, BLOCKED, not passed).
- A first larger batch was cut off by my own timeout and was replaced by the split runs above; nothing from it is counted. Not run: `test_rag_pipeline_v2`, `test_grounded_contract_and_packing`, `test_document_generation`, the full backend suite.

**Still open (not changed, by decision; needs a live corpus or the owner)**
- No relevance floor for "usable evidence" (KNOWN_ISSUES RAG-STAGE-005): the abstain only fires when no document is visible and web finds nothing.
- Rescoring corrective passages against the original question (single-part leniency above).
- The lightweight path for simple questions only applies when `SIMPLE_SAP_FAST_PATH_ENABLED` is on (default False).
- `backend/evaluation/answer_quality_evaluator.py` (about line 180) does not count the `insufficient_evidence` abstain as a refusal; left because of the owner's uncommitted edits there.
- Still unverified: any live provider, Docker image, database or cross-tenant run, real corpus, latency or answer quality, and the real cross-encoder model.

## RAG stage architecture: final fix wave after the whole-branch review (2026-11-15)

Source: `.superpowers/sdd/2026-11-14-rag-stage-architecture/final-fix-brief.md` (report `final-fix-report.md` in the same folder). Nothing committed. Everything in the section below still applies, with these changes:

**Fixed (each with a failing test first, then green)**
- (I1) `rag_service._extra_hop` and `_corrective_retrieval` no longer overwrite a question part's `score` with the score of their follow-up query ("<identifier> <part>" earns identifier bonuses in `hybrid_search`/`rerank_kb`). They still add passages and raise per-part `evidence_count`; `document_match_score` (the weakest part) and the multi-part confidence cap keep their first-round values, so a weak part still triggers the approved web search and the thin decision after a hop or a corrective round. Tests: `test_rag_adaptive_router.py::test_hop_never_raises_a_weak_part_score_or_switches_off_the_web_fallback`, `test_rag_corrective_retrieval.py::test_corrective_round_never_raises_a_part_score_or_switches_off_the_web_fallback`.
- (I3) `corrective_queries(..., first_round=)` never returns a follow-up equal to a first-round query (the question or a part's text), compared after `RetrievalService.preprocess_query` (plus case and line breaks). A zero-passage part alone therefore produces no follow-up; follow-ups for missing identifiers/modules ("<id> <question>") stay. The round now fires only for an identifier or module named in the question but absent from the passages (narrow net). The test helper that faked retrieval by call count (`_first_empty_then_rows`) now answers by query (`_rows_for_follow_ups_only`).
- (I5) `is_thin(..., has_memory=)`: a request with `historical_memory` (MIXED memory question) is never thin or abstained.
- (M2) The `[RAG] stage_trace` log line now carries `query_hash=` (`privacy_fingerprint` of the resolved question, the same key as the `answer_validation` line), still no query text.
- (M5) `cross_encoder.reorder`: a score count different from the candidate count is an inference failure (`None`, old order kept, one warning).
- (I6) Pinning tests, no behavior change: comparator winner keeps a request from being thin; the thin web-retry path makes exactly two repair calls; a document request that abstains creates no file.

**Plain facts for the owner (not changed, by decision)**
- (I2) The abstain only fires when no document is visible to the user, the corpus or chunk cache is empty, and web search finds nothing, because `hybrid_search` has no relevance floor. For a question the knowledge base does not cover but a populated corpus, the default outcome is a strict answer built from the off-topic passages plus one repair call plus the "could not be confirmed" notice, and it is metered. A relevance floor for "usable evidence" was deliberately NOT added (needs measurement on a live corpus; owner decision). KNOWN_ISSUES RAG-STAGE-005.
- (I4) With `THIN_EVIDENCE_POLICY_ENABLED` on (the default per the approved spec), every weak-evidence question in a deployment without a working web-search key flips from Reference mode to strict mode with one extra metered repair call. The blast radius is unmeasured. **Recommendation: set `THIN_EVIDENCE_POLICY_ENABLED=False` until measured on a live corpus.** KNOWN_ISSUES RAG-STAGE-006.
- (Disclosure) During the final review a flags-forced-on run of a legacy test made one live Groq call, because `test_reference_mode::test_pipeline_publishes_the_experts_answer_without_notice_or_web_retry` never stubs `repair_answer` under the strict path. Recommended: a conftest guard that blanks provider keys so no test can reach a live provider (not added). KNOWN_ISSUES RAG-STAGE-007. In this fix wave the new tests' RED/GREEN runs were made with all provider keys blanked in the environment as an extra guard; the regression batches below ran with the normal command (stage flags pinned off by `conftest.py`).
- With the cross-encoder enabled it runs on every `rerank_kb` call (each question part, hop, corrective round, scope retrieval, probe): up to about 15 calls of 20 pairs for a multi-part question; latency unmeasured (`DEPLOYMENT.md`).

**Verification (project `.venv`, `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1`, `-m "not live"`)**
- The 7 rag-stage files + `test_bp_block_regression`, `test_adaptive_rag_pipeline`, `test_reference_mode`, `test_scholar_latency`, `test_rag_hot_path_loops` (12 files): **193 passed**.
- `test_audit_rag_pipeline`, `test_rag_generation_unavailable`, `test_rag_stream_authorization`, `test_token_savings`, `test_chat_modes`, `test_intent_analysis`: **73 passed, 1 failed**: `test_token_savings.py::test_conversation_size_covers_every_earlier_message`, PostgreSQL connection refused (BLOCKED, not passed).
- `test_llm_web_fallback_chain`, `test_provider_search_fallbacks`: **26 passed, 2 failed**, the two known environment-dependent tests (`test_rejected_api_key_is_not_retried_for_the_remaining_models`, `test_web_search_returns_no_results_when_tavily_is_unavailable`); with the provider keys blanked in the environment the two files give 28 passed. Both use mock clients (no live call).
- Not run: `test_query_router` (DB fixture), `test_rag_pipeline_v2`, `test_grounded_contract_and_packing`, `test_document_generation`, the full backend suite. `ruff` is not installed in the venv; `py_compile` of the changed modules passed.

**Not verified / assumptions**
- Same limits as below: no database, live provider, Docker image or real corpus; no latency or quality claim.
- For a single-part question, the post-retry confidence is still recomputed from the merged passages, whose `rerank_score` values come from the follow-up query (identifier bonuses), so it can rise and make the assessment sufficient (Reference mode instead of strict) when the web search finds nothing; the web search itself still fires whenever the first-round document match was below `DOCUMENT_MATCH_THRESHOLD`. Not in this fix wave's scope; flagged to the owner.
- Consequence of I1: a corrective round can no longer clear the web trigger when the first-round document match was below `DOCUMENT_MATCH_THRESHOLD` (it can only clear the confidence part). Intended by the review; unmeasured.

## RAG stage architecture: trace, evidence quality, adaptive router, corrective retrieval, thin-evidence policy, optional cross-encoder (2026-11-14)

Spec: `docs/superpowers/specs/2026-11-14-rag-stage-architecture-design.md`; plan: `docs/superpowers/plans/2026-11-14-rag-stage-architecture.md`. Nothing was committed (owner's rule). All of it is uncommitted in the working tree next to the owner's earlier uncommitted work (`config.py`, the three `backend/evaluation/` modules, this file and the changelog).

**What was built and where** (new package `backend/app/services/rag_stages/`, wired into `rag_service._answer_pipeline`):
- `trace.py` `StageTrace`: per-stage timing (`retrieval`, `hop`, `evidence_quality`, `corrective`, `generation`, `verification`), an optional-stage time budget, notes (`outcome`, `evidence_sufficient`, `thin_evidence`, ...). Stored only in admin diagnostics and `validation_audit["stage_trace"]`, plus one log line without query text.
- `evidence_quality.py` `assess_evidence`: scoped near-duplicate removal, release-conflict penalty (x0.85, never drops a passage), missing aspects/identifiers/modules, a `sufficient` verdict. Preserves the reranker's order unless a release conflict was found.
- `adaptive_router.py`: lightweight / hybrid / multi-hop mode choice, a bounded extra hop (`RAG_MAX_EXTRA_HOPS`, `RAG_MAX_HOP_QUERIES`), and the evidence probe for simple questions. `QueryRoutingDecision.retrieval_mode` added in `query_router.py`.
- `corrective_retrieval.py`: deterministic follow-up queries (no LLM), `merge_passages`, `run_corrective_round`; `rag_service._corrective_retrieval` re-runs confidence and the assessment afterwards.
- `mode.py` + `thin_evidence.py`: a per-request strict-grounding override (`effective_reference_mode()` replaces direct reads of `REFERENCE_MODE_ENABLED` in `_finalize_answer` and `llm_service`), `is_thin`, the abstain reply, `INSUFFICIENT_SOURCE_TYPE = "insufficient_evidence"`, `FREE_SOURCE_TYPES`. `rag_service._abstain_payload` returns the abstain without any model call.
- `cross_encoder.py`: optional reorder in `reranking_service.rerank_kb` of the top `CROSS_ENCODER_CANDIDATES` with `CROSS_ENCODER_MODEL`; `top_kb_score` and `has_sufficient` keep their pre-reorder values; any failure returns `None` and the old order stays.
- `backend/tests/conftest.py`: the five default-on flags are pinned off for every test (session-scoped autouse plus function-scoped autouse), opt-in fixture `rag_stages_on`.
- Evaluation scorers: `citation_evaluator.py` and `followup_evaluator.py` now treat `insufficient_evidence` like a refusal (`test_evaluation_abstain_scorers.py`, 4 tests, RED then GREEN).
- New tests: `test_rag_stage_trace`, `test_rag_evidence_quality`, `test_rag_adaptive_router`, `test_rag_corrective_retrieval`, `test_rag_thin_evidence_policy`, `test_rag_cross_encoder`, `test_evaluation_abstain_scorers`.

**Flags and rollback** (`config.py`, env vars of the same name; the table with defaults and the tuning settings is in `DEPLOYMENT.md`, "RAG stage flags"): `RAG_STAGE_TRACE_ENABLED`, `EVIDENCE_QUALITY_ENABLED`, `ADAPTIVE_RAG_ROUTER_ENABLED`, `CORRECTIVE_RETRIEVAL_ENABLED`, `THIN_EVIDENCE_POLICY_ENABLED` default True; `CROSS_ENCODER_RERANK_ENABLED` defaults False. Setting a flag to False restores the previous behaviour of that stage; all five default-on flags False restores the pre-change pipeline. Corrective retrieval and the thin-evidence policy also need `EVIDENCE_QUALITY_ENABLED` (they use its assessment).

**Not verified (do not claim otherwise)**
- No live provider call; no Docker build or image run; no database run (PostgreSQL was down), so no cross-tenant database run and none of the DB-dependent tests listed below. Group propagation through the router and the corrective round is only tested with fakes.
- No answer-quality claim and no latency claim: offline timing was not run ("not run: database unavailable", no reachable corpus). The real cost of the stages, and whether the thin-evidence policy or the corrective round improve answers, are unmeasured.
- The real cross-encoder was never loaded or run (tests use fakes). Its inference is synchronous on the request thread and its latency is unmeasured.
- The staged flow was not exercised end to end against a real corpus.

**Owner-facing decisions and limits**
- (a) The lightweight retrieval for simple questions only takes effect when `SIMPLE_SAP_FAST_PATH_ENABLED` is on (default False in `config.py`). By default simple questions still take the full pipeline (decided: shrinking their retrieval would lower quality for no specified reason). The probe runs only on the fast-path branch.
- (b) Simple SAP questions (and `MIXED_QUERY` whose technical part is simple) are exempt from thin-evidence handling (`exempt_from_thin_policy`), so they never get strict mode or abstain; the spec says they must be no worse off than today. Consequence: a simple definitional question with thin KB evidence is never abstained.
- (c) The deterministic corrective round is a narrow net. It fires only for a multi-aspect question with a zero-passage aspect, or when an identifier/module named in the question is absent from the passages. Weak confidence alone, or a single-aspect empty retrieval, produces no follow-up. The optional LLM-based rewrite was deferred (KNOWN_ISSUES RAG-STAGE-002). **Corrected by the final fix wave (2026-11-15):** a zero-passage aspect alone no longer produces a follow-up (its only follow-up was its own text, the first-round query again); the round fires only for an identifier or module named in the question but absent from the passages. Still a narrow net.
- (d) Billing: abstain is free (`source_type` `insufficient_evidence`, added to `FREE_SOURCE_TYPES` and used in `messages.py`, like a refusal). An evidence-limited answer (thin evidence, strict grounding, published with a notice) is metered normally.
- (e) Evaluation scorers: `citation_evaluator.py` and `followup_evaluator.py` are fixed. NOT fixed, needs the owner: `backend/evaluation/answer_quality_evaluator.py` (about line 180, `evaluate_correct_refusal`) decides a refusal from `verification_status in ("abstention", "refusal")` or answer-text markers. The abstain payload has `verification_status="insufficient"`, so abstains are not counted as correct refusals unless the reply text happens to match a marker. Left alone because of your uncommitted edits there.
- (f) Test-pin gap found and fixed: `test_bp_block_regression.py` builds its answer in module-scoped fixtures, which run before the function-scoped autouse pin, so the new flags ran at their default True there. The controller's bisect over per-task snapshots (clean extract, no `.env`) showed tests 7 and 8 failing from Task 2 on (12 passed before). Cause: with `EVIDENCE_QUALITY_ENABLED` on, the evidence reorder changed the order the canned answer's `[E#]` citations rely on. Fix: `assess_evidence` preserves the reranker's order, and a session-scoped pin was added to `conftest.py`. Bisect-confirmed: 12 passed with the stage flags on.
- (g) Deferred Minor findings:
  - Task 1: test name/budget assert; redundant `new_trace` args; one shared `stage_trace` dict in diagnostics and `validation_audit`; early-return and web-retry paths are untraced; `test_flag_defaults` is environment-sensitive.
  - Task 2: release regex captures only the first release in a list and some 4-digit non-year numbers; the release penalty creates `rerank_score` when only `score` exists; private `_is_near_duplicate` use and O(n^2) token recompute; `release_conflicts` stores "" for a passage without `chunk_id`; `float(confidence_data["confidence"])` raises on None; two weak tests; with any release conflict the whole list re-sorts by score.
  - Task 3: the lightweight pass re-runs `rerank_kb`/`compute_internal_confidence` after the probe (only retrieval is cached); the `stream_query` probe blocks before the first status event; hop `known` uses the first word of queried entries and identifiers are chosen alphabetically; the stream fast path has a single test.
  - Task 4: `_rank_score` and the merge logic exist in 3 copies; aspect-tag whitespace mismatch; identifier/module follow-ups tagged with the full question do not raise aspect counts; `token_meter` counts higher-scored replacements.
  - Task 5: MIXED memory (`historical_memory`) questions can abstain with an empty KB although memory routes should be untouched (fixed in the final fix wave: never thin or abstained); the web retry under strict can make two repair calls (one per `_finalize_answer`; now pinned by a test at exactly two); `usable_passages` duplicates `evidence_markers.is_citable` and `_abstain_payload` is a near-copy of `_direct_payload`; frontend `orgShare` `NOT_SHAREABLE` lacks `insufficient_evidence`; abstain `external_search_used` is False even when web ran; no pipeline test for comparator-winner-not-thin.
  - Task 6: `zip(head, scores)` silently drops chunks if `predict` returns fewer scores (should raise and fall back; fixed in the final fix wave: a score-count mismatch returns `None`, old order kept, one warning); `_load_failed` is sticky per process and untested; `_warned` is unlocked; a dead monkeypatch line in a test.
  - Cross-cutting: the hop/corrective time budget is checked per query, so one slow query can overrun by its own duration; the budget is a soft limit.
- (h) Final verification (project `.venv`, `HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1`, `-m "not live"`):
  - Six new files + `test_rag_hot_path_loops`, `test_scholar_latency`, `test_adaptive_rag_pipeline`, `test_reference_mode` (10 files): **167 passed**.
  - `test_bp_block_regression`, `test_token_savings`, `test_chat_modes`, `test_intent_analysis`, `test_rag_generation_unavailable`, `test_rag_stream_authorization`: **75 passed, 1 failed**. The failure is `test_token_savings.py::test_conversation_size_covers_every_earlier_message`, a database connection error (BLOCKED, not passed).
  - `test_provider_search_fallbacks`, `test_llm_web_fallback_chain`, `test_query_router`, `test_audit_rag_pipeline`: **55 passed, 2 failed, 9 errors**. The 9 errors are `test_query_router.py` tests on the PostgreSQL fixture (BLOCKED): `test_path_a_greetings_bypass_retrieval`, `test_path_a_emotional_bypass_retrieval`, `test_path_b_simple_sap_bypass_retrieval`, `test_path_b_fica_definition`, `test_mixed_query_with_simple_sap`, `test_path_c_complex_rag_pipeline`, `test_conversation_memory_first_message`, `test_streaming_path_a_greeting`, `test_streaming_path_b_simple_sap`. The 2 failures are environment-dependent and not caused by this work: `test_llm_web_fallback_chain.py::test_rejected_api_key_is_not_retried_for_the_remaining_models` (call_count 4 vs 1 with the local `.env`; the file passes 19/19 on a scratch copy without `.env`, on clean HEAD and on this code) and `test_provider_search_fallbacks.py::test_web_search_returns_no_results_when_tavily_is_unavailable` (passes only when `WEB_SEARCH_API_KEY` is empty; the local `.env` has one).
  - Evaluator suites after the scorer change (`test_evaluation_abstain_scorers`, `test_answer_quality_evaluator`, `test_retrieval_evaluator`, `test_run_evaluation_reporting`, `test_quality_eval`): **42 passed**.
  - Earlier per-task runs (not repeated here) also showed DB-blocked tests: `test_grounded_contract_and_packing.py::test_integration_real_retriever_and_chunk_uuids` and `test_rag_pipeline_v2.py` tests 5, 6, 11, 12 (connection refused on 127.0.0.1:5434). `test_document_generation` fails on packages missing from the venv (xlsxwriter, python-pptx, bs4) and was not run. The full backend suite was not re-run.
- (i) Nothing was committed.

**Next steps**
1. Start PostgreSQL and run the DB-blocked tests above plus the group-restricted (cross-tenant) retrieval path, then the full backend suite.
2. Owner: bake `cross-encoder/ms-marco-MiniLM-L-6-v2` into the backend image and measure its latency before enabling `CROSS_ENCODER_RERANK_ENABLED` (see `DEPLOYMENT.md`).
3. Run the offline timing script (flags off vs on, 40 questions: retrieval/rerank p50/p95, how many questions run a corrective round or turn thin) on the reachable corpus; only then make any latency or quality statement.
4. Decide on `answer_quality_evaluator.py` (e), the LLM rewrite for corrective retrieval (c), and the MIXED-memory abstain edge (g).

## SAP BRIM RAG V2 audit and evaluation fixes (2026-11-13)

- Audited on branch `security-remediation-20261109-hardening`, starting commit `b233598113ea5b3ec2707a020f5aa5a3db0e0832`. Root `AGENTS.md` and `docs/engineering-memory/NEXT_SESSION.md` were read; `PROJECT_CONTEXT.md` and `IMPLEMENTATION_MAP.md` are absent. Existing untracked audit/security reports were preserved.
- Current architecture already has the expected ingestion workflow, access-group/provenance filtering before hybrid retrieval ranking, dense + BM25 + exact SAP-ID channels with RRF, reranking, evidence selection, grounding/citation checks, fallback, and a shared `_answer_pipeline` for Scholar stream/non-stream. Do not duplicate or rewrite these services. No auth, tenant filtering, billing, or deployment code changed.
- Architecture gap analysis: ingestion is hash-idempotent and stores page/section chunks with embedding model/version provenance (`backend/app/ingestion/ingest.py`), but end-to-end table/OCR fidelity and corpus release coverage are unmeasured; indexed document version currently defaults to `1.0`. Intent analysis protects technical terms and resolves follow-ups, while simple conceptual SAP routes can still bypass retrieval and return `direct_llm`/unverified answers. The dedicated `context_packing_service` exists but is not called by Scholar's active `_answer_pipeline`; the active path bounds/formats evidence in generation. Grounding/repair and approved web fallback exist, but the final path can publish a claim-guarded, explicitly unverified answer rather than always abstaining. Structured confidence and request diagnostics exist; stage-level latency histograms and a reviewed quality benchmark do not. Group-aware filtering is applied before candidate ranking, and streaming API authorization tests exist, but no cross-tenant database run was possible here.
- Fixed evaluation integrity: `retrieval_evaluator.py` no longer treats system-retriever chunk IDs as gold. Recall@5/10, MRR, and nDCG@10 require `review_status` `sme_validated` or `independently_reviewed` plus document/page labels; keyword overlap is reported only as a proxy. `run_evaluation.py --dataset <reviewed.jsonl>` can load a separately reviewed dataset. Legacy dev/heldout labels and current v2 labels cannot establish those retrieval metrics. The runner records UTC timestamp, git SHA, dataset and prompt hashes, safe model/runtime settings, and the `EVALUATION_CORPUS_VERSION` setting (falls back to `NOT_RECORDED`). A dev evaluation no longer overwrites the baseline unless `save_as_baseline=True`.
- Fixed score denominators: no claims/identifiers/refusal cases now means `None`/not scored rather than invented or perfect rates. Claim scoring uses the actual validation audit claim counts when available, excludes limitation/clarification statuses, and counts causal, citation, and qualification failures as unsupported. Identifier precision requires exact evidence excerpt support; empty denominators are not scored. Key-fact coverage is explicitly a significant-token-overlap proxy, not semantic correctness. When an external judge is unavailable, it returns no correctness score instead of substituting a heuristic while calling it an LLM judge.
- Tests: offline selection across retrieval/answer evaluators, quality-eval, curated-dataset, and reporting suites: **39 passed**. `py_compile` passed for the changed config/evaluation modules. No live benchmark was run (it requires DB/provider access); no valid independent/SME-reviewed relevance labels are present, so current RAG quality metrics remain `NOT ESTABLISHED`. Corpus version remains unrecorded until `EVALUATION_CORPUS_VERSION` is configured. Previous local PostgreSQL integration check was unavailable. First collection attempt without offline flags had a blocked Hugging Face HEAD request and was stopped; final tests ran with Hugging Face/Transformers offline.
- Unverified: full live Scholar quality, independent answer-judge metrics, corpus inventory/release coverage, end-to-end performance on the deployed database, and external-search behavior. Do not claim historical `evaluation_results.json` metrics improved: baseline/current artifacts are identical and historical retrieval IDs are circular.

## Production-readiness fixes from the deployment audit (2026-11-11, latest)

- Code/config (all with tests): `docker-compose.prod.yml` backend now gets `ENVIRONMENT=${ENVIRONMENT:-production}` and `REGISTRATION_ENABLED=${REGISTRATION_ENABLED:-False}` so a `.env` without them cannot start a development-mode site; the `web` (Caddy) container has `no-new-privileges`, `cap_drop: ALL`, `cap_add: NET_BIND_SERVICE`. `preflight.py` has `--expect-production` (production mode, rate limits on, `REDIS_URL` set; warns on open sign-up / staging gate). `ratelimit.py`: a Redis failure after startup now degrades to per-process limits (Redis skipped for 10 s after a failure, logged once a minute, back automatically); `/health` still returns 503 while Redis is down. `config.py` keeps only SHA-256 hashes of the three published secrets (`PUBLISHED_SECRET_HASHES`, `is_published_secret`); the plaintext password literal is gone from source and tests (it stays in old Git history until the rewrite in `HUMAN_ACTIONS.md`).
- New `scripts/production/`: `validate_env.py` (placeholders incl. the Postgres superuser password, `ENVIRONMENT`, origin/domain match, reused or short secrets, `DATABASE_URL` vs `SAP_BRIM_DB_PASSWORD`, LLM key), `deploy.sh` (validate, build, start db+redis, preflight with DB, verified backup, up, health wait, records `.deploy/production-image-tag`), `backup.sh` (dump verified with `pg_restore --list`, documents archive, optional `BACKUP_UPLOAD_CMD`, prune), `install-backup-cron.sh`, `restore-check.sh` (scratch database only). `.github/workflows/ci.yml`: backend tests on a pgvector service, frontend tsc/vitest/build/`npm audit`, compose config and script checks. `DEPLOYMENT.md` and the go-live checklist describe all of it; the stale init-script comment is fixed.
- Deleted `.env.bak` and `backend/.env.bak` after confirming every value in them was identical to `.env` (the rest were settings of removed SearXNG/Siftdog services).
- Tests: `test_production_scripts.py` (28, new), additions to `test_redis_rate_limits.py`, `test_preflight_and_accounts.py`, `test_deployment_config.py`, `test_security.py`; those suites and `test_single_env_file.py` pass. Compose file validated with `docker compose config`.
- Found while running the full suite: the app imports `bs4` (`document_extractor.html_to_text`: reading links and HTML files) but `beautifulsoup4` was in neither `requirements.txt` nor the hashed lock, so the Docker image could not read web pages. Added `beautifulsoup4>=4.12.0`, and `beautifulsoup4==4.15.0` + `soupsieve==3.0.4` (3 weeks old; 4.1 was 1 day old) to `requirements.lock` by hand; both hashes were checked by a `--require-hashes` install of the real wheels. Regenerate the lock with your normal tool when convenient.
- Full backend suite (project `.venv`, `-m "not live"`): 1170 passed, 12 failed, 2 skipped. 3 failures were the missing `bs4` (pass now: `test_any_file_and_links` 94 passed with the deployment and script suites). The other 9 are this machine only: `.venv` lacks `python-pptx` and `XlsxWriter` (`test_document_generation`, both are in requirements) and `test_web_search_returns_no_results_when_tavily_is_unavailable` passes only when `WEB_SEARCH_API_KEY` is empty (the local `.env` has one). Not re-run after installing those two packages.
- NOT done (needs the owner or a real server): rotating the Groq/Gemini/OpenRouter/Tavily keys, JWT secret and admin passwords; the Git history rewrite; moving the project out of OneDrive (the live `.env` still syncs to the cloud); the 61 tracked PDFs decision; image digest pinning. NOT verified: the shell scripts have only been syntax-checked (no Docker stack was started, disk is ~4 GB free), the Caddy `cap_drop` change has not been run against a real certificate issuance, and `ci.yml` has not run on GitHub.

## Chat box stays editable while an answer is generated (2026-11-11)

- `ChatInput.tsx`: the textarea, the + button and the mic were `disabled={isLoading}`, so the box froze during streaming. They stay usable now so the next question can be typed (ChatGPT-style). Sending is still blocked: the button is Stop while loading and `handleSubmit` returns early on `isLoading`, so Enter mid-answer keeps the text and sends nothing. Typed text is kept after the answer ends.
- Test: `ChatInput.test.tsx` (3, new; the editable-box case fails without the fix). `vitest run src` 294 passed, `tsc --noEmit` clean. Not checked in a browser, and Enter-then-send-after-finish was not exercised (static render only).

## Single env template: `.env.example` is now the production template (2026-11-11)

- Owner asked for one template holding only what production needs. `.env.example` now has the former `.env.production.example` content (`cp .env.example .env`, `COMPOSE_FILE=docker-compose.prod.yml`). Deleted `.env.production.example`, `.env.staging.example`, `.env.e2e.example` (and `git rm --cached`); `.gitignore` allow-list reduced to `!.env.example`. `frontend/.env.example` is unchanged.
- Consequences: local development no longer has a template. `SETUP.md` 4.1/4.4 now tell developers to create `.env` from the 4.4 example (development values); `docker-compose.yml` still needs `POSTGRES_HOST_PORT` etc. that only that example lists. Staging has no template of its own: `scripts/staging/init-env.sh` now fills secrets in `.env.example`, and `ACCESS_MODE=basic_auth`, `STAGING_BASIC_AUTH_*`, `WEB_BIND`, `COMPOSE_PROJECT_NAME`, `PROXY_SUBNET`/`WEB_IP` must be set by hand (not yet written into `docs/STAGING_DEPLOYMENT.md` beyond the pointer). The E2E `.env.e2e` values are inlined in that doc.
- Tests: `test_deployment_config.py` (dev-template and staging-template tests removed; the two staging preflight tests now use `.env.example`) and `test_single_env_file.py` (now checks against `docker-compose.prod.yml`): 37 passed. Full backend suite not re-run. No Docker or staging deploy was run, so `init-env.sh` against the new template is unverified.
- Not touched: the untracked `SECURITY_*` reports and older changelog entries still name the deleted files (historical). `.env.bak` and `backend/.env.bak` (ignored, may hold old secrets) were left alone.

## Low (Sprint) mode: closing the gaps where non-SAP questions were answered (2026-11-10)

- Found by reading the code (no live reproduction): (1) `user_memory.matches_query` let ANY question through when the user had a saved memory and the question contained I/my/me/we/our/us, or shared a word like "the"/"how" with the memory — now stop-words are ignored and only a recall phrasing ("who am I", "do you remember…", "what did I save") or a real shared topic word qualifies; (2) the rule-based fallback (`_sprint_allowed`, used when the analyzer is unavailable, with attachments, and for recall) let ANY message inherit the SAP topic from the last 3 questions — now only a short message that leans on the chat (`_looks_like_follow_up`: pronouns, "more", "and…", ≤ 12 words) does; (3) the analyzer prompt now says `about_sap` is about the SUBJECT of the current message, a new subject mid-conversation is not SAP, other vendors/general programming/finance are not SAP, and "when unsure, false"; (4) `SPRINT_SYSTEM_PROMPT` now tells the model to decline any other subject even in an SAP conversation (backstop only: if the model still answers, that answer is metered like any other).
- Tests: `backend/tests/test_sprint_scope.py` (6, new). Related suites (sprint/intent/memory/chat modes/languages/token savings/company, 183 tests) pass. Not verified live: whether the analyzer model now classifies borderline questions correctly. Still open: `sap_classifier.SAP_KEYWORDS` contains ordinary English words ("plant", "bit", "routing", "ale", "cap", "rap") so the fallback classifier can pass a non-SAP question containing one of them; left alone because Scholar and many tests depend on it. With attachments the analyzer is skipped and the attachment text decides.

## Document list toolbar: "Delete selected" alignment (2026-11-10)

- `DocumentManagementPage.tsx`: the Delete selected button was a third child of the `justify-between` toolbar, so it floated between the tabs and the search box (and stretched full width on mobile). It now shares one right-hand group with the search box (`flex-col sm:flex-row`, `shrink-0`, forced white text). `tsc` clean, `vitest run src` passes; layout not checked in a browser.

## Super admin Refresh buttons show a spinning icon (2026-11-10)

- The Refresh buttons worked but gave no sign: Individual users / Organisations / Authentication controls reloaded silently (the list already had data so no loading state), and the Sources / Documents buttons reloaded so fast the existing spin was invisible. New `components/ui/useRefreshSpinner.ts` (`start()` on click, `stop()` when the reload ends, minimum 700 ms visible, button disabled meanwhile) is wired into all five: `IndividualUsersAdminPanel`, `OrganisationsAdminPanel`, `AuthenticationControls`, `AdminDashboard` (Sources tab), `DocumentManagementPage`.
- `tsc --noEmit` clean, `vitest run src` 291 passed. The hook's timing has no automated test (no DOM test library in the repo) and nothing was checked in a browser. Sources tab still only logs a console error when its reload fails (no on-screen message).

## Document inspect modal: unreadable Close button (2026-11-10)

- Cause: `index.css` has an unlayered `button{color:inherit}`, which beats Tailwind v4 layered utilities, so `text-white` on a button is ignored (the Close button was near-black with dark inherited text). Fixed that one button with `!text-white dark:!text-slate-900` in `DocumentManagementPage.tsx` (same workaround already used at the Upload button). Build checked: both important rules are emitted in the CSS.
- Not fixed globally on purpose: removing the reset would turn every `text-white` button white, including ones that currently render dark text on orange (brand `--on-orange`). Other Tailwind-coloured buttons may have the same latent problem — check any button reported as unreadable.
- Not verified in a browser; no automated test (CSS cascade is not covered by static-markup tests).

## Every password field has its own show/hide eye (2026-11-10)

- New `frontend/src/components/ui/PasswordReveal.tsx` (`usePasswordReveal`, `RevealButton`). Eyes added where they were missing: organisation activation confirmation, organisation change-password (current/new/confirm — the forced temporary-password screen a new org member sees), individual sign-up (`RegisterPage`), super-admin sign-in, and the super-admin "create individual user" form. Login, org login and the org add-member/reset modals already had one.
- Tests: `PasswordReveal.test.tsx` (new) plus a stale `tokenSavings.test.tsx` expectation (1,000 → 100) fixed. `tsc --noEmit` clean; `vitest run src` 50 files / 291 passed. `e2e/tests/staging-access.spec.ts` is a Playwright spec that plain `vitest run` picks up and fails on — pre-existing, run only `vitest run src`. Not checked in a real browser.

## Top-bar avatar removed; profile menu closes on outside click (2026-11-10)

- `AppLayout.tsx`: the initial-letter `top-avatar` in the non-chat top bar is gone (the sidebar profile card keeps its avatar). The sidebar profile dropdown now closes on a mousedown/touchstart outside it or on Escape (`profileMenuRef` + effect), besides the existing toggle on the profile button.
- Verified: `tsc --noEmit` clean, `vitest run src/layouts` 28 passed (new static test: no `top-avatar`). The outside-click/Escape behaviour has no automated test (no jsdom/testing-library in the repo) — unverified in a browser.

## Answer language follows the message, not only Settings (2026-11-10)

- Problem: "explain me about the sap in telugu" with the Settings language on English got an English-only reply. Now each message picks its answer language (`languages.resolve_answer_language`): (1) a language explicitly asked for in the message (new analyzer field `requested_language`, e.g. "Telugu"), (2) the non-Latin script the message is written in (`detect_script_language`: Telugu, Tamil, Kannada, Malayalam, Bengali, Gujarati, Punjabi, Hindi/Marathi, Arabic/Urdu, Japanese, Chinese, Korean, Russian; shared scripts follow Settings), (3) the Settings language. Latin-script languages (Spanish, French...) cannot be detected from the script, so they only work through an explicit request or Settings.
- Sprint: `messages.handle_sprint_streaming_response` resolves it after the intent analysis and feeds it to `languages.scoped` (direct-answer language directive). Scholar: `rag_service.stream_query` emits an internal `answer_language` event (only when a language was requested; the handler consumes it and never forwards it) and the handler translates the finished answer as before.
- Unsupported language (e.g. Swahili): fixed reply (`languages.unsupported_notice`) telling the user to go to Settings and pick a supported language, `source_type="refusal"` so it is free and shows no savings popup (Scholar via `_decline_message`, Sprint via `language_notice`). Scholar translation failure: the English answer plus `translation_failed_note` (try again / set the language in Settings). Sprint direct answers rely on the model following the directive; a failure there is not detectable.
- `question_to_english` now also translates non-ASCII questions when the Settings question language is English (an English-setting user writing Telugu used to reach retrieval untranslated). The non-stream Scholar/Sprint paths still have no language support (as before).
- Tests: 10 new in `test_languages.py` (plus one updated expectation). Not verified with a live model: Telugu quality, whether the model sets `requested_language` reliably, translation of tables/long answers.

## SAP-only scope: non-SAP questions are declined (2026-11-10)

- New `SAP_ONLY_SCOPE` (default True, `config.py`). When the LLM intent analysis says a question is not about SAP (`about_sap` false, not small talk, not a clarification, not the Clyptus company question), Scholar (`rag_service._route_with_intent` -> `QueryRoute.OUT_OF_DOMAIN`, refused in `_answer_pipeline`) and Sprint (`messages._sprint_route` -> `"refusal"`) return `NON_SAP_REFUSAL_RESPONSE` ("I can only assist with SAP and SAP-related topics...") with `source_type="refusal"`; no model call, no retrieval, and a document request about another topic creates no file. Greetings, thanks, SAP questions and follow-ups are unchanged. `SAP_ONLY_SCOPE=False` restores the open-scope general answers (earlier request: no keyword rejection).
- Decision rests on the model's `about_sap` judgement, not keywords; if the analyzer is down the old rule-based classifier (SAP keywords) decides as before. A wrong `about_sap=false` on a real SAP question would wrongly decline it; not measured against live model output.
- A declined question (`source_type == "refusal"`) is free and silent about tokens: the stream `done` event has no `token_usage` / `token_balance` (so no savings popup and no per-answer badge), `_charge_tokens` is not called, and the stored message has `tokens_used`/`tokens_baseline` NULL (excluded from the account totals). Applies to Sprint and Scholar streaming handlers in `messages.py`; this also covers the old keyword refusals. Only Sprint has a test (`test_token_savings.py::test_a_declined_question_costs_no_tokens_and_shows_no_savings`); the Scholar handler change is the same pattern but not covered by its own test. Clarifying questions and memory answers are unchanged.
- Sentimental conversation stays answered: "how was your day" was being declined because the analyzer treated it as a non-SAP question. `intent_analyzer._SYSTEM` now defines `small_talk` as social/sentimental conversation (greetings, thanks, check-ins about the assistant, compliments, venting), still true when it also asks about an unrelated subject, false when it has a real SAP question or only another-subject task. Both casual system prompts (`EMOTIONAL_CASUAL_SYSTEM_PROMPT`, shared by `SPRINT_CASUAL_SYSTEM_PROMPT`) answer the feeling in one sentence and, for a mixed message, add one sentence that only SAP and SAP BRIM are supported, without working on the other subject. Rule-based fallback (`query_router.CASUAL_GREETING_PATTERNS`) also recognises "how was/is your day", "how have you been", "what's up". Existing casual patterns for jokes/poems/songs are unchanged and still answered. Wording is model-dependent and not checked against a live model.
- Tests: 7 new in `test_intent_analysis.py`, plus 4 for small talk; 10 open-scope tests take the new `open_scope` fixture (conftest). Not translated: the refusal text is English only.

## Free token allowance lowered from 1,000 to 100 (2026-11-10)

- `TOKEN_ALLOWANCE` default is now 100 (`backend/app/config.py`; still overridable by env). It drives new accounts (`User.token_balance_milli` default), the 3-day refill (`token_wallet.refill_if_due`) and the model `server_default` (100000). Frontend `TOKEN_ALLOWANCE` in `TokenBalance.tsx` is 100 and must be kept equal to the backend value (it only formats "x of 100 tokens left").
- Migration `0017_token_allowance_100`: sets the column default to 100000 and caps existing balances above 100 tokens to 100 (never raises one). Data change, one way: the downgrade only restores the old column default, it does not restore lowered balances. Back up before applying (it runs on startup when `AUTO_MIGRATE` is on). Docs naming the head revision updated (SETUP, STAGING_CHECKLIST, README table).
- Per-answer cost (0-1 token) is unchanged, so 100 tokens is roughly 100 hard answers, more for easy ones. Admins and organisation members are still not metered.
- Verified: `test_token_wallet.py`, `test_deployment_config.py`, `test_audit_auth.py` (73 passed); `TokenBalance.test.tsx` (4 passed). Not verified: migration 0017 against a real Postgres with existing users; full suite not re-run.

## Document generation: the assistant creates files and gives a download link (2026-11-10)

Owner asked that when a user asks for a document the content goes into a real file with a link (like ChatGPT), in the free formats (Word, PDF, Excel, ...). Formats: docx, pdf, xlsx, pptx, csv, txt, md, html. `services/document_generator.py`: Markdown (markdown-it-py) is parsed once into blocks and rendered by python-docx (real headings/tables/hyperlinks, only http/mailto links), PyMuPDF `Story` for PDF (A4, CSS, page numbers; reportlab is NOT in the lock so it is not used), python-pptx (16:9, title slide, one slide per `##`, long lists split "(cont.)", tables as table shapes), XlsxWriter (one sheet per table, numbers typed, `strings_to_formulas` off so text can never become a formula), CSV (BOM, `=+-@` prefixed with `'`), txt/md/html. `[E#]` markers are stripped. Detection: the LLM intent analysis now returns `output_formats` (prompt in `intent_analyzer.py`); without a model `detect_formats` (verb + format word, questions like "what is a PDF" excluded). Flow: the model is told (guidance for Scholar's retrieval pipeline, suffix on the question for Sprint and for the general path) to write ONLY the document content in Markdown; the file is built after the answer is final (after verification/link filtering) and the chat message becomes "I've created **Title** ... [file.pdf](/generated-files/<id>) ... Includes: sections"; the content is not streamed to the chat. If the file cannot be built the content itself is shown with a note. Document requests skip the simple/mixed fast paths. Storage: `GENERATED_FILES_DIR` (default system temp `clyptus_generated_files`; set a volume to keep files across restarts), `GENERATED_FILE_TTL_DAYS` 14, purge on write, 20 MB cap; `<id>.bin` + `<id>.json` (owner, filename, media type). `GET /api/files/{id}` (`api/generated_files.py`): login required, owner only (not even admins; expired/unknown/other = 404), attachment + nosniff. Frontend: `GeneratedFileLink.tsx` renders `/generated-files/<id>` links in `AnswerMarkdown` as a download card that fetches with the login (`apiDownloadGeneratedFile`). Switch: `DOCUMENT_GENERATION_ENABLED`. Dependencies added to `requirements.txt` and, with hashes of the wheels only (not sdists), to `requirements.lock`: python-pptx 1.0.2, XlsxWriter 3.3.1, and markdown-it-py now direct. RECOMMENDED: regenerate the lock with the normal procedure (DEPLOYMENT.md "Dependencies") and rebuild the image, because the lock was edited by hand here.

Verification: `test_document_generation.py` 40 passed (every format read back with the upload extractors; PDF page visually checked as an image; pptx/xlsx/docx structure; formula safety; ownership/expiry/purge; endpoint; Scholar general + RAG + streaming + rule fallback; Sprint non-stream + stream); frontend 285 passed (+3), `tsc -p tsconfig.app.json` clean, build passed. Full backend run (without `test_ai_reliability.py`): 1085 passed, 5 failed, 2 skipped: the 4 known live-provider tests (tavily fallback, `test_rag_knowledge_base_retrieval`, `test_rag_pipeline_v2::test_1/test_4`) plus `test_capacity_and_resilience::test_a_detached_answer_keeps_its_slot...`, which is timing-sensitive under full-suite load and passed alone (twice) and with its module (58 passed). NOT done/unverified: PowerPoint/Word/Excel files were not opened in the real Office apps (only parsed back and, for PDF, viewed; python-pptx output uses the default template resized to 16:9 with repositioned placeholders); no live model run, so the quality of model-written documents and how well it follows the "content only" instruction is unknown; no browser test of the download card; the Docker image was not rebuilt; files in the default temp dir vanish on container recreation (the link then shows "no longer available"); no page-size/length control for PDF beyond defaults; shared/public views show the link as plain text.

## One upload option, any file type, folders and links (2026-11-10, latest)

Owner asked for a single attach option instead of many, folders, PowerPoint (and any file type) support, and reading user-provided links. Backend: `document_extractor.extract_document` now reads PPTX (slides + speaker notes), XLSX/XLSM, ODT/ODP/ODS, HTML, RTF, ZIP (each readable member, 30 max, nested zips skipped), more images (gif/tif) and ANY text-like file (known code/config list or sniffed: no NUL bytes) by parsing the OOXML/ODF XML directly with lxml (no new dependency; python-pptx/openpyxl are NOT installed); archives are size-checked first (60 MB unpacked, 5000 members), XML parsed without entities. Old binary `.doc/.ppt/.xls` and real binaries are refused with a reason. `/chats/extract-document` no longer has an extension allow-list. New `services/url_reader.py` + `POST /chats/extract-url`: public http/https only, no credentials, ports 80/443/8080/8443, host must resolve ONLY to global addresses, re-checked on each of max 5 manual redirects, connection pinned to the checked IP (Host header + `sni_hostname`), 10 MB / 15 s caps; HTML becomes title + readable text, other content types go through the same extractors; result is an attachment of type `url` with "Source URL/Title" header. Schema: up to 20 attachments per message (`MAX_ATTACHMENTS`, was 5) and 1.5M chars in total; Sprint shares its attachment prompt budget between files. Frontend `ChatInput.tsx`: the + menu is now "Upload files or folders" (Choose files / Choose folder; any type) and "Add a link"; drag-and-drop also walks dropped folders; folder files skip hidden/build folders/binaries/over 10 MB and are capped at 20 with a notice; links typed in the question are read on send (a failed link blocks once with a message, the next send goes ahead without it); helpers in `attachmentIntake.ts`.

Verification: backend `test_any_file_and_links.py` (23 tests: real in-memory PPTX/XLSX/ODT/ZIP, SSRF cases incl. redirect to an internal host, endpoints) + `test_document_upload_extraction.py` (cap test updated 5 -> `MAX_ATTACHMENTS`) passed; chat/sprint/intent/reference modules passed (64). Frontend: `tsc -p tsconfig.app.json` clean, vitest 282 passed (+7 in `attachmentIntake.test.ts`; `e2e/tests/staging-access.spec.ts` is a Playwright file vitest cannot run, pre-existing), `npm run build` passed. NOTE: the earlier `npx tsc --noEmit -p .` check in this session was a no-op (solution-style tsconfig); the app build above is the real check. Whole backend suite NOT re-run after this change. NOT done / unverified: no browser test of the new menu, folder picker or folder drag-and-drop; no real network fetch of a live URL (all fetch tests use fakes, so the IP-pinned HTTPS path with `sni_hostname` is untested against a real server); pages that need JavaScript or a login return a "no readable text" error; scanned PDFs inside ZIPs and legacy Office files are not read; no rate limit on `/chats/extract-url` beyond authentication; the intent analyzer is skipped when attachments are present (old routing applies).

## Reference mode for Scholar (RAG) answers (2026-11-10, later)

Owner decision: retrieved knowledge-base content is only a reference, not the truth; the LLM generates the answer itself, corrects wrong references and fills gaps from its own knowledge. Implemented as `REFERENCE_MODE_ENABLED` (default True; False restores the old strict evidence-only pipeline). `llm_service`: `REFERENCE_SYSTEM_PROMPT`, `REFERENCE_ANSWER_INSTRUCTIONS`, `REFERENCE_TASK_BLOCK`, `answer_system_prompt()` (used by `generate_answer` and `stream_answer`); the evidence block is headed "REFERENCE MATERIAL (... may be incomplete, outdated or wrong)" and an empty retrieval says to answer from SAP expertise. Prompt rules: use/verify/correct references; cite [E#] only for statements a passage really makes; never invent t-codes/tables/paths (describe the function and tell the user to confirm the exact name instead); mark inference; release-aware. `rag_service`: in reference mode `_finalize_answer` still runs claim verification (admin-only score/status) but never repairs or strips, only removes markers that point to no passage; the grounding-failure web retry and `_publish_unverified` (notice + stripped claims) are skipped. Web search that is triggered by weak retrieval BEFORE generation is unchanged. Strict-mode tests are pinned with `_STRICT_GROUNDING_MODULES` in `conftest.py` (plus a module fixture in `test_bp_block_regression.py`); `tests/test_reference_mode.py` covers the default (10 passed). Re-ran the 7 pinned modules + reference + intent tests: all passed except the already-failing live-provider `test_web_search_returns_no_results_when_tavily_is_unavailable`. NOT re-run: the whole suite after this change (3 other live-provider tests, `test_rag_and_citations::test_rag_knowledge_base_retrieval`, `test_rag_pipeline_v2::test_1/test_4`, were failing before it and were not re-checked).

Risks / unverified: the model can now state wrong SAP specifics with confidence (nothing deletes them); the grounding score/status is only a diagnostic and the admin badge may show "unverified" for good corrected answers; no live-model quality check or evaluation-set comparison was done (`test_quality_eval.py` / SAP BRIM dataset tests are offline); answer length/tokens may rise because the model now fills gaps itself.

## LLM intent analysis for Scholar and Sprint (2026-11-10)

Owner asked that the first LLM call classify every question by meaning (SAP BRIM / follow-up / general / clarification), auto-correct spelling without touching SAP terms, and that nothing is refused for lacking keywords, in both RAG (Scholar) and LLM (Sprint) chats.

Done: `services/intent_analyzer.py` (one short Groq JSON call via `llm_service.analyze_question_intent`, model/timeout `INTENT_ANALYZER_MODEL`/`INTENT_ANALYZER_TIMEOUT`, switch `INTENT_ANALYZER_ENABLED`). Result: category, `corrected_question`, `standalone_question`, `about_sap`, `small_talk`, optional clarifying question. Safeguards in `parse_analysis`: a correction that drops/changes a technical token (caps/digit codes such as ME21N, FI-CA, DFKKOP), is empty, or is far longer than the input is discarded and the user's wording is kept. Scholar: `RAGService._route_with_intent` replaces the first `query_router.route` call in `process_query`/`stream_query`; new routes `GENERAL` (answered by `llm_service.generate/stream_general_reply`, source `direct_llm`, no retrieval, no refusal) and `CLARIFICATION` (asks the user, source `conversational`); SAP questions go to the existing pipeline, which now skips `query_rewriter` and the `sap_classifier` refusal when an analysis exists (simple definitions/mixed queries keep the router's fast path). Sprint: `_sprint_analysis` + `_sprint_route(..., analysis=)` give clarification / company / conversational / sprint / general; the corrected question is what the model answers. Not analysed (old logic): attachments, memory lookups/recall, Clyptus company questions (fixed profile answer). If the model is off/unavailable/returns bad JSON the old keyword routing and refusal still apply (offline fallback, so off-topic questions ARE still refused in that case). Tests: `tests/test_intent_analysis.py` (26 passed); `conftest.py` makes the analyzer return None by default so other tests stay offline.

Verification: full backend run (excluding `test_ai_reliability.py`, which cannot be collected here: `httpx2` is not installed in this Python) -> 1003 passed, 4 failed, 2 skipped. The 4 failures hit live providers (Groq 429/404 in the log; one unmocked search client returned a MagicMock): `test_provider_search_fallbacks::test_web_search_returns_no_results_when_tavily_is_unavailable`, `test_rag_and_citations::test_rag_knowledge_base_retrieval`, `test_rag_pipeline_v2::test_1_strong_internal_evidence`, `::test_4_both_sources_insufficient`. UNVERIFIED whether they also fail without this change (no baseline run; analyzer is off in them). NOT done: live test of the analyzer against a real Groq key, frontend changes, prompt tuning on real conversations, latency measurement (adds one ~short Groq call per question; the rewriter's second call is skipped for analysed follow-ups). Also this session: admin completion-dialog "Done" button restyled (orange, readable) and project chats hidden from the sidebar recent-chats list (frontend only, no tests added).

## Fallback API keys and capacity/failure isolation (2026-11-09, final)

Owner asked for (1) up to three fallback keys per provider (Groq, Gemini, OpenRouter) that work as soon as they are added to `.env`, and (2) multi-user capacity, exception handling and failure isolation. Verification: backend **1015 passed, 0 failed, 2 skipped, 7 deselected** (was 972; +19 key tests, +22 capacity tests, +2 compose tests); frontend **275 passed**, build passed; `git diff --check` clean; secret scan clean. All offline: fake SDK clients, in-process ASGI, `_test` database. NOT done: a real server load test, live provider keys, image build, browser.

Fallback keys: names `GROQ|GEMINI|OPENROUTER_API_KEY_FALLBACK_1..3` (empty) are in `.env.example`, `.env.production.example`, `.env.staging.example` and were appended EMPTY to the real `.env` at the owner's request (no existing value read or changed; a key takes effect after a backend restart). `services/provider_keys.py` + `llm_service` (`_rotate_keys`, `_stream_with_keys`; the six provider functions are now `*_with_key` behind thin wrappers that keep `@token_meter.meter_reply`). Each key is its own cooldown slot (`groq`, `groq#1`...). A key that is rejected (401/403), has no credit (402) or hit quota (429) hands over to the next key of that provider, then the next provider; empty replies/deadlines do not spend other keys; a stream never changes key after text was sent; Gemini calls with different keys are serialised by `gemini_key_gate` because `genai.configure` is process-global. Not covered: `generate_with_primary_model` (only an offline script calls it); the query rewriter uses the first available Groq key but does not rotate.

Capacity (`services/capacity.py`): measured with a probe that an endpoint leaving a read transaction open pins one pooled connection for the whole stream; `@answer_capacity` (5 answer endpoints) releases it before streaming (1 -> 0 in a test), bounds running answers (default 16, queue 32 for 15 s, 3 per user; 503/429 + Retry-After), holds the slot until the answer ends (detached producer thread releases it; GC reclaims a leaked slot). `/health` is async on its own executor with a 3 s timeout (a test shows it answers in under 1 s while 60 requests saturate the 40-thread pool, and the old style stalls). `DATABASE_POOL_TIMEOUT` 10 s with a 503 handler, `THREADPOOL_SIZE` 64, graceful drain `SHUTDOWN_DRAIN_SECONDS` 25 (< compose `stop_grace_period` 30 s, now tested), request id on unexpected 500s, `WEB_SEARCH_TIMEOUT_SECONDS` 15 (Tavily default was 60 s). Frontend shows clear text for 503/429. Defaults are conservative guesses, NOT measured capacity: limits are per process (one worker), and provider quotas will bind first.

Known remaining risks: the retrieval index rebuild (about 10 s on 31k chunks) holds a lock, so queries wait during a rebuild (making it stale-while-revalidate was rejected because document access changes must apply immediately); one worker means CPU-bound work shares one GIL; Stop is still per process (STREAM-001); no per-endpoint circuit breaker beyond the LLM cooldowns; the real dev backend on port 8000 runs the OLD code until it is restarted (it reloads on file change, but was not restarted or tested by me). Mistakes caught: a duplicate `stop_grace_period` I introduced (PyYAML accepts duplicate keys, Docker does not; now a test rejects them); my first streaming test was invalid because httpx buffers ASGI responses.

## Owner-approval follow-up: credentials, audit-log incident, commit plan, staging and live-provider plans (2026-11-09, last)

Read-only except new docs and one new script. **No credential rotated, no database row deleted, nothing committed or pushed.** Docs added (untracked): `docs/STAGING_CHECKLIST.md`, `docs/LIVE_PROVIDER_TEST_PLAN.md`; `SECRET_ROTATION_CHECKLIST.md` updated; `scripts/security/check_rotation.py` (owner-run; prints only SAME/CHANGED; tested on a synthetic repo only, never run on the real `.env`).

Credentials: five secrets in `685bb31:.env.example` (Groq, Gemini, OpenRouter, 64-char `JWT_SECRET`, 64-char `ADMIN_API_KEY`) plus a real 12-char DB password in its `DATABASE_URL` (not flagged by Gitleaks) and the admin e-mail. Present only in `685bb31` (added) and `6f63257` (removed) on 5 `origin` branches (plus the `origin/HEAD` alias) and local `main` and `feature/live-token-savings`; not on any `target` ref in this clone; in no working-tree file outside `.env*`. Whether the live `.env` still holds them is UNKNOWN (never read on purpose). Gitleaks is not installed; the scan was an in-process blob scan with a positive control. `.pre-commit-config.yaml` runs only Ruff (no secret scanner).

Audit-log incident (real local DB `sap_brim_ai`, 127.0.0.1:5434, read-only session): exactly 63 rows carry `user_agent=testclient` and `ip=testclient` (36 register/success, 9 register/denied, 9 user_groups_change, 9 document_access_change, 16:51-16:58 UTC = 9 runs x 7 events). No other row has that marker; every other `register` row has a browser user-agent. Two unrelated `llm_egress/success` rows at 17:31:45 UTC come from a real chat at 23:01 IST on the user's live `uvicorn` (started 21:30 IST) and must NOT be deleted: the earlier time-window SQL would have kept them only because of its action filter. Use the marker predicate (`user_agent='testclient' AND ip='testclient'`), expect 63. Awaiting owner approval; nothing deleted.

My own mistake, disclosed: `docker compose config` loads `env_file: ${APP_ENV_FILE:-.env}`, so validating compose with only `--env-file` read the real `.env` (two non-secret values printed). Always set `APP_ENV_FILE` to a sentinel file. Redone with sentinels: production template (closed registration, AUTO_MIGRATE False, only `web` published) and staging template (project `sap_brim_staging`, web on 127.0.0.1, `basic_auth`) both resolve correctly.

Findings: (1) OpenRouter tier is silently empty with the shipped templates (`LLM_ALLOW_FREE_TIER=False`, default models all `:free`); preflight only checks the key exists. (2) `deploy.sh` pre-check list omits `REDIS_PASSWORD` (Compose still fails fast). (3) `test-recovery.sh` proves only an Alembic version, and its dump stays in the container. (4) The root `SECURITY_*`/audit reports describe weaknesses; the `target` remote is public, so do not push them there; `AUDIT_REPORT.md` stays untracked.

Commit plan (not executed; migration 0016, `models/security_setting.py`, `services/security_controls.py`, the `User` columns, `models/__init__.py`, `api/auth.py`, `api/admin.py` and `schemas/auth.py` import each other and must be ONE commit): C1 backend auth/security incl. migration + `config.py`, `main.py`, `ratelimit.py`, `organisations.py`, `unlock_admin.py`, `sap_web_doc_ingest.py` + their tests (`test_audit_auth/events/access`, `test_admin_lock_recovery`, `test_redis_rate_limits`, `test_role_boundaries`); C2 deployment (`.env*.example`, `.gitignore`, compose, `frontend/Dockerfile`, `requirements.txt/.lock`, `init-env.sh`, `test_deployment_config.py`); C3 document processing (`document_processing_service.py`, `api/documents.py`, concurrency test); C4 RAG (`rag_service`, `retrieval_service`, `answer_style_router`, `evidence_selection_service`, `llm_service`, 3 tests, dataset + its test); C5 frontend auth controls (`AuthenticationControls`, `NewUserSignInToggle`, `AdminDashboard`, login pages, `AuthContext`, `api.ts`); C6 frontend UI/mode/copy; C7 docs. `AdminDashboard.tsx` mixes alignment polish with the new toggle, so it stays in C5. Scanned the whole change set: 0 secret findings (positive control passed), no PDFs, env files, dumps or generated files.

## Production-readiness audit pass: tests, lock file, migrations, role boundaries (2026-11-09, later)

Backend `pytest backend/tests -m "not live"` against `sap_brim_ai_test` with sentinel keys, providers/web disabled: **972 passed, 0 failed, 2 skipped (no SQLite backup present), 7 deselected (live)**, 191 s. Before fixes it was 908 passed / 5 failed. Frontend: Vitest **273 passed (47 files)**, `npm run build` passed, lint warnings only, `npm audit` 0 vulnerabilities. `pip-audit` on `requirements.lock`: no known vulnerabilities (`torch 2.15.0+cpu` is not on PyPI and could not be audited).

Fixed: (1) `backend/requirements.lock` lacked `limits`, `redis`, `deprecated`, `wrapt`; the image installs the lock with `--no-deps`, so a production image would have had no `limits` and (with `REDIS_URL` set) the backend would refuse to start. Entries added with all PyPI hashes; verified by a hash-checked `pip download` for Linux/py3.12. The image itself was NOT built. (2) `scripts/staging/init-env.sh` did not generate `REDIS_PASSWORD`, which `docker-compose.prod.yml` requires; now generated (hex) and listed in `DEPLOYMENT.md`; tests added. (3) Stale tests updated: compose now has a `redis` service (not published), Redis fake mirrors the constructor-time check, audit-events test no longer treats the reason code `invalid_unlock_key_or_password` as a leak, `test_audit_access` fixture purges orphaned `audit_*` documents from aborted runs. (4) New `backend/tests/test_role_boundaries.py` (57 tests): every Super Admin, document-manager, org-member and org-admin route rejects lower roles; positive controls included. Org owners are not Super Admins.

Migrations (scratch DB `sap_brim_ai_empty_test`, restored to empty afterwards): clean upgrade to 0016 (23 tables), 0016 downgrade/re-upgrade keeps user rows, second upgrade is a no-op, models vs migrations show only 9 migration-only indexes/FKs and no missing columns. `0001_baseline` refuses to downgrade by design; 0016..0002 downgrade stepwise. 0016 downgrade drops the registration switch and lockout state. README/SETUP/PROJECT_CONTEXT/IMPLEMENTATION_MAP corrected (range 0001-0016, reranker is multi-signal, not cross-encoder).

Measured offline on the full test corpus (31,241 chunks), 40 distinct SAP BRIM questions, no LLM/network: cold index build 10.3 s (startup warm-up runs in a background thread); query embedding p50/p95 7.6/9.0 ms; warm hybrid retrieval 30.8/44.9 ms; rerank 0.2/0.3 ms; repeat query 0.1/0.2 ms. Retrieval is not the bottleneck; no concurrency was added. End-to-end, generation and grounding latency were NOT measured (no live providers).

Validated: `docker-compose.prod.yml` config (4 services, only `web` publishes 80/443), Caddyfile valid with both access snippets. NOT done: backend/web image builds (C: had 7.5 GB free, 95% used), HTTPS issuance, load/recovery tests, browser E2E, live provider/Tavily fallback, answer-quality checks on SAP topics, Gitleaks/Trivy (not installed).

INCIDENT, owner decision needed: diagnostic wrapper scripts imported the app before `conftest.py`, so ~9 runs of `test_audit_access.py` wrote to the REAL `sap_brim_ai` database. Fixtures deleted their own rows (0 audit documents, 0 test users left, no migration applied; alembic_version unchanged). **63 append-only `audit_events` rows remain** (36 register/success, 9 register/denied, 9 user_groups_change, 9 document_access_change, created 2026-11-09 16:50-17:00 UTC). Not deleted; cleanup SQL is in the session report. Always run tests as `python -m pytest` (conftest first).

Unchanged and still open: rotate the 5 credentials from commit `685bb31` (unconfirmed); decide on the 61 tracked SAP PDFs/public repo; `pytest` is in the runtime requirements and lock (move to a dev file and regenerate the lock, not done); registration needs 8 characters but password change needs 12; `requirements.txt` uses open `>=` ranges (the lock pins them). Nothing committed or pushed. Preserve all uncommitted work.

## Document processing deadlock and SSE thread-safety fix (2026-11-09)

Confirmed a real self-deadlock: `start_processing()` held a non-reentrant `threading.Lock` and called `get_progress_status()`, which attempted to acquire it again on the already-running branch. It now copies the progress snapshot while holding the existing lock. If thread startup fails, the processing flags are reset. SSE subscriber calls that take the lock are offloaded with `asyncio.to_thread`; subscribers retain their owning event loop, worker broadcasts use `loop.call_soon_threadsafe`, and a bounded queue coalesces obsolete progress snapshots. This avoids direct cross-thread writes to `asyncio.Queue` and prevents slow clients from accumulating every update.

Verification: `backend/tests/test_document_processing_concurrency.py` plus `test_generic_document_errors.py`: **7 passed**; `py_compile` and `git diff --check` passed. No production DB, repeated production uploads, or live `/health`/auth load test was performed. The requested Compose image build could not resolve required `APP_DOMAIN`; direct Docker build/daemon checks did not return (Docker daemon unavailable from this environment), so no image was rebuilt. Verify under staging load before redeploy. BullMQ was not introduced: the application currently has a FastAPI/Python backend, static React frontend, no Node worker or BullMQ dependency, and no task-management service; document processing is Python code and auth/user CRUD needs synchronous transaction semantics. A BullMQ adoption would require a separately scoped Node/Redis worker bridge and a defined asynchronous user-management workload. Existing optional Redis usage is for shared rate limits only.

## Targeted SAP BRIM RAG quality follow-up (2026-11-09)

Traced “How does Convergent Invoicing post billing and invoice documents to FI-CA?” offline. Rewriter made no change without history; SAP route was `COMPLEX_SAP`, one aspect. Answer-style classification incorrectly selected balanced conceptual/no steps, and the normal RRF top-10 + rerank/selection top-4 cut relevant pages before prompt construction. The four selected passages used ~5,163 evidence chars within the budget, so prompt character truncation was not the observed loss. The active pipeline does not call `ContextPackingService.pack_context`; generation bounds evidence in `llm_service`.

Targeted changes: handoff questions are classified as detailed integration explanations with steps; retrieve up to 50, rerank/retain up to 8, and use a 12-passage/12,000-character integration evidence budget. Other questions retain existing windows. Source references show page coverage from 1/4 to an expected 3/4 in the widened reranked set (pp.256, 257, 267; p.299 remains missing); this is not a live answer-quality claim. Added 12 source/page-referenced dataset cases in `backend/evaluation/datasets/sap_brim_quality_v2.jsonl`; SME review is still needed. Unavailable/unsafe table names and relationships remain explicit evaluation gaps because supporting references are in excluded self-authored notes, not consulted approved sources.

Focused offline verification: **72 passed** (hot path, answer style, dataset integrity, grounded contract/packing, LLM web fallback); `test_rag_quality_phase1.py` passed (**14 passed**) and `test_adaptive_rag_pipeline.py` passed (**10 passed**). `test_ai_reliability.py` did not collect because the environment lacks `httpx2`. No live model answer, live provider failover, web search, database persistence timing, production DB, full backend suite or Docker build was used. Offline 30-run local subset stage timings and limitations are in `RAG_QUALITY_AUDIT_REPORT.md`; do not present them as production or end-to-end metrics. Continue with SME review, post-change real-corpus replay using approved sanitized data, and approved fake/staging provider evaluation before claiming answer-quality or p95 end-to-end improvement. Preserve unrelated dirty work and do not read `.env`.

## SAP BRIM RAG quality/performance audit (2026-11-09)

Reviewed the RAG path from canonical PDF/TXT/Markdown ingestion and structure-aware chunks through dense/BM25/technical-ID retrieval, RRF, reranking, context packing, provider generation, claim verification/repair, approved SAP web fallback, API serialization and admin/public payload handling. No `.env` values, private chat content, live provider, production database, or Docker volume was read or used. Existing provider order remains Groq, Gemini, OpenRouter; DeepSeek is not implemented in the current provider config/service, and no new egress provider was added in this audit.

Optimization: dense candidate retrieval previously performed a full `argsort` over every corpus chunk for each aspect query; BM25 fully sorted all matches. Replaced these with NumPy partial selection and bounded heap selection while keeping channel candidate counts, access-group filtering, RRF, final scores, and deduplication. Added deterministic tie ordering for selected dense candidates. The focused `test_rag_hot_path_loops.py` + `test_scholar_latency.py` run passed: **23 passed**. No corpus-scale benchmark was run.

Confirmed remaining scaling/latency risks for future targeted work: broad scenario questions may trigger up to 11 sequential retrieval/rerank calls; explicit long-term memory recall loads all eligible messages and scores them in Python; Scholar persists user and assistant embeddings synchronously; provider fallback and repair can add sequential network round trips. These paths have recall, consistency, or reliability tradeoffs, so measure individually on a staging corpus and fake/live-approved provider setup before changing behavior. Validate retrieval quality with a labeled SAP BRIM set (recall@k/MRR/nDCG), answer support with claim-level grounding/unsupported-claim rates, and latency with p50/p95 by phase. Existing coverage is focused unit/regression coverage, not a broad SAP BRIM evaluation dataset. See `RAG_QUALITY_AUDIT_REPORT.md`.

## RAG and conversation-context latency follow-up (2026-11-09)

Code review found two avoidable per-request costs: `_get_cache()` ran exact `DocumentChunk.count()` under the retrieval cache lock on every cache hit, and RAG loaded `Chat.summary` even for short chats where no rolling summary can exist. Retrieval now validates the chunk count at most once per 30 seconds; API corpus mutations still invalidate immediately and schedule warm-up, while external DB edits are observed within the validation interval. RAG loads summaries only for history/mixed memory requests or when the 20-message context is full; exact first/last lookups skip it. Verification: `test_scholar_latency.py` **17 passed**; `test_ai_reliability.py` **41 passed**; Python compile and `git diff --check` passed. No live latency benchmark, provider call, database write, or Docker action was performed, so impact is based on reducing repeated work in the hot path and needs runtime measurement after deployment.

## Security hardening pass on branch security-remediation-20261109-hardening (2026-11-09)

Owner asked for full security remediation. Done and tested: Caddy-only trusted proxy via fixed network address (compose, templates), `backend/scripts/unlock_admin.py` server-shell admin recovery with audit event, minimal production `/` response, free-tier LLM models off by default, failed-login logs without email, http/https-only `urlopen`, ignore rules. Scanners run: Gitleaks 8.30.1, Bandit 1.9.4, pip-audit 2.10.1, Semgrep 1.184.0, npm audit. Gitleaks found 5 real-looking credentials in commit 685bb31 (on the origin remote, not on target): owner must rotate them (SECRET_ROTATION_CHECKLIST.md). Tests: deployment config 31 passed, LLM/deploy 49 passed, auth+recovery 36 passed, compose config valid. NOT done / NOT tested: Docker image build, Trivy, live proxy and forged-header check, Redis, backup/restore, browser CSP, two-account isolation (test hung because Postgres/Docker is down), upload sandbox, Argon2id, cookie-based access tokens, row-level security. Nothing pushed; history not rewritten; 61 tracked SAP PDFs kept (licensing needs owner decision). Docs: SECURITY_*.md (appended), SECRET_ROTATION_CHECKLIST.md, SECURITY_TOOLS_SETUP.md.

## Super admin dashboard alignment polish (2026-11-09)

Owner asked for a more polished, official-looking super admin dashboard with consistent button alignment. Header rebuilt as two aligned rows: brand left and actions right (sign-up toggle, User Chat Workspace, Sign Out all `h-9`), then section groups with the open group's options in a segmented control on the same line (no more stacked indented row, so content no longer jumps). Tab buttons are data-driven (`accountTabs`/`knowledgeTabs`) with shared class helpers and focus rings. `NewUserSignInToggle` error is now overlaid, so it cannot change header height. Sources/Sandbox buttons and inputs unified to 36-40px; cyan stat text has a light-mode contrast fix; dismiss button has an aria-label. Individual users panel: inputs now use `org-input`, Refresh/Create order matches Organisations, Create is primary; `organisation.css` panel head is centre-aligned and search height 40px. No behaviour, API or backend changes.

Verification: `tsc --noEmit` clean; Vitest for pages/admin, components/admin, components/organisation, pages/organisation **45 passed**; `npm run build` passed. Not verified: visual check in a real browser at mobile/desktop widths and dark mode; do this before release.

## Make registration control visible and sign users in after signup (2026-11-09)

Follow-up: owner could not find the registration switch because it was inside the Admin System tab. Added a persistent top-navigation button labeled “Enable new user sign-in” / “Disable new user sign-in” that loads and updates the server-backed registration setting. Removed the duplicate switch from the System security panel. On successful individual account creation, the login page now immediately signs the new account in and opens `/app`; with sign-ups disabled, the public page keeps registration hidden and backend enforcement remains authoritative. Verification: frontend build passed; focused AdminDashboard, LoginPage, and AuthContext Vitest **16 passed**; `git diff --check` passed. No backend or production schema changes in this follow-up.

## Admin controlled sign-up and persistent login lockout (2026-11-09)

Implemented a PostgreSQL-backed registration switch and persistent failed-password lockout. Admin System tab now toggles new individual sign-ups and lists locked accounts. At the configured limit (default 5), login requires an administrator-issued one-time unlock key; the dashboard reveals it once, the server stores only its SHA-256 hash, and it expires after 15 minutes by default. Individual, admin, and organisation login flows accept the key and require the correct password. Migration `0016_auth_security_controls.py` adds the required columns/table. Do not expose or log plaintext keys. Before deploying, apply migration 0016 and verify the admin recovery workflow against a disposable/test database.

Verification: frontend `npm.cmd run build` passed; focused Vitest (AuthContext, LoginPage, AdminDashboard, OrgLoginPage) **22 passed**. Backend `test_audit_auth.py`: **31 passed**; production template lockout settings assertion: **1 passed**. The first auth run exposed a missing `with_for_update()` method in the fake session; it was added and the full focused auth file then passed. Backend `py_compile` and final `git diff --check` passed. Initial pytest invocation also exposed shell `DEBUG=release`, corrected with safe test environment values. Preserve all existing user changes, including the prior RAG/High mode change and untracked audit/security reports. No production DB or Docker volumes were touched.

## Chat mode default and toggle (2026-11-09)

Owner asked to exchange the default RAG and High/direct LLM choices. New chats and chat resets select `scholar` (RAG Pipeline). The visible toggle is labeled High and switches to `sprint` (direct configured LLM); switching back selects Scholar. Explanatory copy identifies the two behaviors. Existing backend mode identifiers, route implementations, and per-turn API behavior are unchanged. After the High label follow-up, `frontend/src/components/chat/WelcomeScreen.test.tsx`: **6 passed**; `npm run build`: **passed**. Preserve the earlier pending security audit changes and untracked `AUDIT_REPORT.md`.

## Security audit follow-up (2026-11-09)

Reviewed the provided complete-audit request against the current repository and prior audit/readiness records. Added root `SECURITY_AUDIT_REPORT.md`, `SECURITY_REMEDIATION.md`, `SECURITY_TEST_RESULTS.md`, and `SECURITY_DEPLOYMENT_CHECKLIST.md`. Current review found registration defaults had drifted open in backend settings, production `.env` example, and the production Compose frontend build argument. Changed each default to closed; also made direct frontend Docker builds default closed. Updated focused regression assertions. No `.env` contents were read or reported; no production host/database, Docker volume, or live provider was touched.

Verification: `python -m compileall -q backend` passed. Focused pytest covering the production template, frontend Compose build argument, and backend closed-registration default: **3 passed** (92.21 s) after correcting the Compose argument indentation. `git diff --check` passed. `npm audit --omit=dev` could not reach the npm advisory endpoint. Full backend suite, image build, browser E2E, load, and recovery are not verified. Historical credential rotation is unconfirmed; keep as owner action. Preserve pre-existing `frontend/Dockerfile` leading blank line and untracked root `AUDIT_REPORT.md` (user work); do not overwrite either.

## Deployment fixes and verification (2026-11-06, later)

Backend 886 passed / 2 skipped (providers disabled), Vitest 271, builds clean, compose and Caddy validated, migrations 0001-0015 verified on a throwaway database. Uncommitted and unpushed: company-answer feature (`company_info.py`), question language (migration 0015, Settings dropdown), test-fixture fixes, compose `service_healthy`, `DEPLOYMENT.md` additions. Remaining owner/server actions: build the images and start the stack on the Linux server, take a backup first, rotate the keys from `685bb31`, decide `REGISTRATION_ENABLED`, then run one real chat through the proxy. The existing real database was not touched; upgrading it from its current revision is untested.

## Deployment audit, push and clean-up (2026-11-06)

Audit verdict: **not production-ready**; conditionally ready for a private, gated staging run. Owner accepted that the repository stays public and asked for the code to be pushed.

* Pushed to `main` of vamshiyadav-06/SAP_chatbot (fast-forward, no force): `82b3b3a` (refresh tokens, token wallet, user memory/language, AI reliability, staging controls, migrations 0010-0014, `requirements.lock`) and `e2901a8` (clean-up). `AUDIT_REPORT.md` and all `.env*` files were not committed; a staged-diff scan found no keys.
* Clean-up: deleted git-ignored `scratch/`, `.pytest_cache/` and `__pycache__` folders; removed tracked `SESSION_CHANGES_2026-11-03.md` and the 20 historical files in `backend/evaluation/results/` (they no longer exist; earlier notes that cite them refer to deleted output, and the CLI recreates that folder when run). `docker.md` was kept because `DEPLOYMENT.md`, `README.md` and `docker-setup/README.md` link to it. Evaluation scripts and datasets remain.
* Verified this session: Vitest 270 passed (47 files); `npm run build` passed; `npm audit --omit=dev` 0 vulnerabilities; backend compileall passed; migration chain 0009-0014 is linear. Backend tests were NOT re-run (Docker and Postgres were down).

Blockers and owner actions before production:
* Replace every `change-me` value in the server `.env` (database passwords, `JWT_SECRET`, admin password); the backend refuses to start with placeholders.
* Rotate the Groq/Gemini/OpenRouter keys committed in `685bb31` (Clyptus-Soft history), if not done.
* The public repo tracks the 61 knowledge-base PDFs (licensing open, HUMAN_ACTIONS.md section 3).
* DEPLOY-001: images never built. On a Linux server: back up the database, then `docker compose -f docker-compose.prod.yml up -d --build` per `DEPLOYMENT.md`; run `scripts/staging/deploy.sh`, Playwright, `test-load.py`, `test-recovery.sh` and record results.
* No clean full backend result exists. Run `pytest backend/tests -m "not live"` with nonempty sentinel keys (`disabled`), `LLM_ALLOWED_PROVIDERS=disabled`, `WEB_FALLBACK_ENABLED=False` and a healthy `_test` Postgres.
* Leftovers: `.env.bak`, `backend/.env.bak` (owner backups, ignored) and an access-denied empty `.pytest_tmp_20261105_audit/`.

## Staging readiness, auth refresh, and AI reliability (2026-11-05)

Owner requested fixes for deployment blockers, backend failures, closed public registration, protected staging access, AI streaming/fallback/cancellation/timeouts, secure refresh, browser/Docker/load/recovery checks, a fresh staging database, a repeatable Ubuntu process, and actual evidence in `docs/audits/STAGING_DEPLOYMENT_READINESS_AUDIT.md`. Do not alter the live Ubuntu server, push to GitHub, delete data/volumes, or make chargeable AI calls without separate approval.

* Registration now defaults closed in backend and build config. The local `.env` setting was changed without exposing its values. Tester accounts use `backend/scripts/create_user.py`.
* Staging controls: `.env.staging.example`, `scripts/staging/init-env.sh`, `deploy.sh`, optional `with-public-bind.sh`, `test-load.py`, `test-recovery.sh`, and `docs/STAGING_DEPLOYMENT.md`. Staging uses a separate Compose project and fresh volume, loopback bind, Basic auth on every route except `/health`, and backend preflight. E2E uses `.env.e2e.example`, `docker-compose.e2e.yml`, and a local stub provider.
* Refresh behavior: `frontend/src/services/api.ts` rotates via `/auth/refresh` with cookie credentials and deduplicates refresh; transient network/5xx failures preserve stored session state. `AuthContext` restores the cached profile on temporary startup failure.
* AI reliability changes are in `backend/app/services/llm_service.py`, `api/rag.py`, `schemas/message.py`, `services/rag_service.py`, and `services/conversation_memory_service.py`: partial-stream failures are terminal; timeouts share a request deadline; cancellation closes streams; truncation continuation, provider error classification, privacy-safe logs, and size limits have focused tests.
* Evidence so far: AI/deployment focused suite passed 71 tests; refresh-token suite passed 30; broader auth/RAG/query selection passed 110; conversation-memory suite passed 19; frontend Vitest passed 249 tests in 39 files; TypeScript/Vite production build passed; Playwright discovery listed 3 tests. Full `pytest backend/tests -q` did not complete, so no full-suite total is claimed. Fail-fast identified and fixed a backwards-clock test fixture; a later full attempt advanced through conversation-memory, and that module passed in isolation. No actual browser test ran.
* Docker Engine unavailable. Docker build, creation of the physical fresh staging DB, actual browser E2E, staging load test, and dump/restore recovery remain unverified. Do not claim these passed. Bash/WSL was unavailable, so Ubuntu shell scripts were reviewed but not executed. **Backend test isolation caveat:** setting provider keys to empty strings did not override `.env`; `Pydantic Settings` loaded configured values instead. That broad suite stopped at `test_web_search_returns_no_results_when_tavily_is_unavailable` after 500 passed / 2 skipped; aggregate logs cannot determine whether earlier tests reached configured services or whether any request was billable. Never claim that run was charge-free. Later safe non-live run used a verified disabled allowlist and sentinel keys, passed 112 tests / deselected 7, then hit a PostgreSQL fixture setup error because the local test server closed. No DB restart/recovery was attempted. Focused AI reliability tests use fake SDK clients. No live server, Git push, production DB, or volume was touched.
* The readiness audit records evidence and blockers. Follow with full backend suite output, rerun any corrected failures, `git diff --check`, inspect all relevant diffs without printing `.env`, and update the audit plus this handover with final evidence. Preserve existing worktree changes and untracked user artifacts.

## Deployment readiness and push to vamshiyadav-06/SAP_chatbot main (2026-11-04)

The project now deploys with `docker compose up -d --build` on a Linux server using `docker-compose.prod.yml` (postgres + backend + Caddy web front door with automatic HTTPS). Guide: `DEPLOYMENT.md`; server template `.env.production.example`; development template `.env.example` (restructured, same keys); optional `frontend/.env.example`. The frontend now calls the same-origin `/api` (KNOWN_ISSUES FE-001 resolved), and production refuses `change-me` database/admin passwords. Details and verification in `CHANGELOG_ENGINEERING.md` (top entry).

Git: the pending work of the sessions below was committed as `1b43069` (single-parent; the unfinished merge of Clyptus-Soft main was closed with `git merge --quit` so commit `685bb31`, which holds Groq/Gemini/OpenRouter keys in `.env.example`, is not linked into the public repository). Deployment work: `e1ccb1f`. `target/main` (`96f4a3c`) merged with `-s ours` as `2ed880a` (tree identical to `e1ccb1f`): its only content (`f00374f`) is a strict subset of `security-remediation-20261028` (`0f44c57`), already an ancestor. **Pushed** `96f4a3c..2ed880a` to `main` of vamshiyadav-06/SAP_chatbot (fast-forward, no force; push protection did not object); this handover note is a docs-only follow-up commit on top. Not pushed to `origin` (Clyptus-Soft), and the local branch is still `updated_the_token_system` (its `target` copy was not updated). `AUDIT_REPORT.md` stays untracked: **vamshiyadav-06/SAP_chatbot is public** (GitHub API answers unauthenticated), so do not commit it.

Blockers and owner actions:
* DEPLOY-001: the backend and web images were not built here (C: about 4 GB free, Docker Desktop's disk is on C:). Build them on the server and walk through DEPLOYMENT.md once.
* The repository is public and contains the knowledge-base PDFs (licensing still open, HUMAN_ACTIONS.md §3) and the evaluation results; decide whether it should be private.
* Revoke/rotate the provider keys that were committed in `685bb31` (Clyptus-Soft history), if not done yet.
* An unrelated backend is listening on 127.0.0.1:8000 on this machine (started in an earlier session); it was left running.

Development now goes through the Vite `/api` proxy instead of calling port 8000 directly; checked with curl against a smoke backend: API 401 and SSE first event at 1.4 s, ping 12 s later (not buffered). Not verified: image builds, Let's Encrypt issuance, container write access to `knowledge_base`, a full server deployment, and a real browser session through either proxy.

## One-click organisation sharing (2026-11-04)

Organisation users share an answer to the Knowledge Hub with the "Org" button after Regenerate, or from the Share dialog ("Share to Knowledge Hub"); a like is no longer needed (server rule removed). Details in `CHANGELOG_ENGINEERING.md` (top entry) and `docs/ORGANISATION_PORTAL.md` ("One-click share"). Not checked in the running app: clicking Org (spinner, then Shared + hub link), sharing from the dialog while the Org button updates, and the 409 already-shared path. Unstaged, not committed.

## Answer header alignment (2026-11-04)

The "Regeneration #n" badge is now a one-line pill like the other answer-header badges, the "Saved" badge stays level with "Clyptus.AI" when the badges wrap, and the admin Grounding badge is back to badge size. Details in `CHANGELOG_ENGINEERING.md` (top entry). Verified with tests and static screenshots, not in the running app. The admin "Sources (n)" button is still oversized by the global `button{font:inherit}` rule (KNOWN_ISSUES UI-001, owner decision).

## Projects on the server; answers keep generating until Stop (2026-11-04)

Chats started from a project page are saved in that project (new `projects` table, `chats.project_id`, migration `0009_projects`; browser-saved projects are copied to the server on first load). Answers no longer stop when the user switches Sprint/Scholar, opens another chat, starts a new chat, changes page or hides the tab; the backend finishes and saves them even if the browser disconnects, and only Stop cancels. Details in `CHANGELOG_ENGINEERING.md` (top entry); limits in KNOWN_ISSUES STREAM-001 and PROJ-001. Unstaged, not committed.

Before using: restart the backend; with `AUTO_MIGRATE=true` it applies `0007`, `0008` and `0009` to the real database (all additive). Not verified in a browser: leaving a chat mid-answer and coming back ("Still generating" then the answer), Stop on a background answer, the hidden-tab reveal, the project page list, and the one-time project copy with real browser data.

## Organisation menu and admin-set member passwords (2026-11-04)

Organisation members get **Knowledge Hub** in the sidebar and profile menu; owners/admins also get **Admin Dashboard**. Org admins now type each member's starting password (and reset passwords); members still choose their own at first sign-in. API change: `POST /org/admin/members` requires `password`, reset takes `{password}`; neither returns it. Details and verification in `CHANGELOG_ENGINEERING.md` (top entry). Unstaged, not committed. Not verified in a browser (needs the backend running; see DB-002 about `AUTO_MIGRATE` applying `0007`/`0008`).

## RAG quality Phase 0+1 (2026-11-04): code in place, measurement stopped by the owner

* Code (unstaged): `llm_service.py` last-resort model pool (`LLM_LAST_RESORT_MODELS`, default `allam-2-7b,liquid/lfm-2.5-2.6b:free`, used only after every other model failed), Groq truncation continuation / keep complete paragraphs, learned Groq TPM limit from 413 errors, Scholar history capped (6 recent messages verbatim, older as excerpts), question restated before TASK, bounded repair evidence; `config.py` `GROQ_TOKENS_PER_MINUTE` default 8000. Evaluation tool: `backend/evaluation/quality_eval.py`, `quality_judge.py`, `datasets/quality_eval_v1.jsonl` (25 cases + 5 conversations, 36 turns). Spec: `docs/superpowers/specs/2026-11-04-rag-quality-phase0-1-design.md`.
* Tests: `test_rag_quality_phase1.py` 14 passed, `test_quality_eval.py` 21 passed (offline).
* Measurement: the owner stopped both runs. Partial files in `backend/evaluation/results/`: `quality_base2-judged.jsonl` (30/36 judged), `quality_phase1.jsonl` (22/36 generated, not judged). No before/after comparison exists, so no quality improvement is claimed. The CLI never overwrites a label: resume under new labels (`--label phase1b --no-judge`, then `--label phase1b-judged --rejudge phase1b --judge groq`).
* Owner actions: set `.env` `GROQ_TOKENS_PER_MINUTE=8000` (it is 9000; the real free-tier limit measured from Groq headers is 8000). Gemini's daily quota was exhausted during the runs.
* Not started (need approval): follow-up handling (Phase 3), retrieval/evidence (Phase 2), identifier checks (Phase 4); the 44 excluded `self_authored` documents to review with the owner.

## Token savings: stored and shown (2026-11-04)

Built design B: per-answer `tokens_used`/`tokens_baseline` (migration `0008`), `token_usage` in chat history, `GET /api/auth/me/token-savings`, a "saved in this chat" line and a Settings card. Details in `CHANGELOG_ENGINEERING.md`. Unstaged, not committed.

Pending owner review: the answer-cache spec `docs/superpowers/specs/2026-11-04-answer-cache-design.md` (not committed: committing now would also commit the in-progress merge). After approval: writing-plans, then implementation (migration `0009`).

Note: the next backend start with `AUTO_MIGRATE=true` applies both `0007` (merge) and `0008` to the real database; both are additive.

## Sign-in page clean-up (2026-11-04)

Back links removed from `/login` and the organisation sign-in pages, dot background removed, organisation password hint moved under the password field. See `CHANGELOG_ENGINEERING.md`. Unstaged.

## Organisation sign-in fix and redesign (2026-11-04)

Opening `/organisation/login` while signed in as an individual no longer jumps to `/app`; organisation pages' nav points to the organisation sign-in; organisation members log out to the organisation sign-in; the organisation auth pages have their own artwork and copy. Details and verification in `CHANGELOG_ENGINEERING.md` (top entry). Unstaged, nothing committed. Not verified: dark mode, a real phone, and a real organisation sign-in against the backend (needs the backend running; see the DB-002 note about `AUTO_MIGRATE`).

## Landing page tweak (2026-11-04)

Removed the `01` next to "WHAT IS CLYPTUS.AI" on the landing page; see `CHANGELOG_ENGINEERING.md`. Vitest 24 files / 152 passed; not checked in a browser. Unstaged, like the entries below.

## Open individual sign-up (2026-11-04)

Owner decision: normal users create their own account (no code, 8+ character password); after creating it they are sent to the Sign In tab ("Account created. Please sign in.", e-mail kept) and must log in, because `/api/auth/register` no longer returns a session. Organisations keep the Super-Admin activation-code system. Details in `CHANGELOG_ENGINEERING.md` (top entry). All edits are unstaged working-tree changes on top of the still-uncommitted merge (MERGE_HEAD set, staged index untouched). Nothing committed or pushed.

Verification completed (after the no-auto-login follow-up): 10 backend files, 109 passed (the 7 below plus `test_edit_prompt`, `test_share_prompt`, `test_regeneration`, `-m "not live"`); Vitest 23 files / 151 passed; `tsc -b` clean; no new oxlint warnings. Earlier run: 7 auth/registration/organisation test files, 92 passed (`test_audit_access`, `test_audit_auth`, `test_auth_and_isolation`, `test_security`, `test_security_audit_characterization`, `test_org_activation`, `test_org_accounts_and_admin`; provider keys blanked, `sap_brim_ai_test`); Vitest 22 files / 148 passed; `tsc -b` clean; `vite build` passed; oxlint on changed files shows only 2 pre-existing warnings; `git diff --check` clean. Loading the real config (`.env`, `DEBUG=false`) gives `REGISTRATION_ENABLED = True`. Full backend suite not rerun.

Not verified: sign-up and the redirect to Sign In in a real browser (backend and frontend were not running; starting the backend with `AUTO_MIGRATE=true` would also apply the merge's `0007` migration to the real database, see DB-002). Restart the backend if it was started before this change. Open risks for the owner: KNOWN_ISSUES AUTH-001 (no e-mail verification, KB and LLM quota open to every sign-up).

Pending, not started: the regenerate-with-versions design (answer version switcher `< 2/3 >`, "different model" label, and the fix so a regeneration never reuses the model that wrote the previous version) was presented in chat on 2026-11-04 and is awaiting owner approval. Bugs found while designing it: regeneration #1 reuses the same provider/model when `LLM_PROVIDER=local`, or when the original answer came from a fallback provider (`llm_service._provider_order`/`_get_models` rotate by index and ignore which model actually answered).

## Merge of `main` into `updated_the_token_system` + review fixes (2026-11-03)

State: the merge of `origin/main` (`f1abb77`, PR #8: multi-LLM regeneration, user-login logging) is resolved and staged but NOT committed (MERGE_HEAD still set; finish with `git commit`). Nothing pushed. `AUDIT_REPORT.md` stays untracked. Details of every decision and bug are in `CHANGELOG_ENGINEERING.md` (top entry).

What changed beyond conflict resolution: main's regeneration feature crashed every Scholar and non-streaming Sprint answer (`NameError`), had no migration for its three `messages` columns (`UndefinedColumn` on every message query), counted regenerations in a per-process dict that never passed 1 on resend, recorded guessed provider/model names, exposed model names to regular users, collided with the pipeline's `regeneration_count` diagnostic (now `repair_count`) and could order a disallowed/`local` provider. All fixed; new migration `0007_message_llm_tracking`; new `backend/tests/test_regeneration.py`. `docker-compose.yml` project name reverted to `sap_brim` (main's `sap_projects` would attach a different volume on this machine).

Verification completed:
* Backend, `pytest backend/tests -m "not live"` against `sap_brim_ai_test` with the real `.env`: 618 passed, 10 failed, 2 skipped, 7 deselected. The 10 are pre-existing and unrelated (KNOWN_ISSUES TEST-003: 5 read local `.env` overrides; TEST-004: 5 stale expectations); all failed identically before the fixes. With template values as env overrides, the 10 regeneration tests plus 4 of the TEST-003 tests passed (47 passed in that subset). Baseline right after the plain merge: 55 failed, 2 errors.
* `ruff --select F821,F822,F823,F811` over `backend`: clean (was 4x F821 `regeneration_index`).
* Frontend: Vitest 147/147 (22 files), `tsc -b` clean, `oxlint` exit 0 (existing warnings), `vite build` passed.
* `git diff --check` clean.

Not verified: live LLM providers with regeneration (provider rotation against real Groq/Gemini/OpenRouter), a browser check of the Regenerate badge, and the migration on the real `sap_brim_ai` database. With `AUTO_MIGRATE=true` the dev server will apply `0007` on its next start (additive; see DB-002). Note that some non-`live` tests still call real providers through the `.env` keys (e.g. `test_conversation_memory.py::test_15`).

Environment left by this session: Docker Desktop was started and the existing `sap_assistant_postgres` container (project `sap_brim`, volume `sap_brim_pgdata`) was started with `docker start`; both are still running. No volume was created or removed. A second, separate volume `sap_projects_pgdata` exists on this machine from an earlier run under main's project name; it was not touched.

## Live token counter and savings popup (2026-11-03)

Committed on branch `updated_the_token_system` and pushed to the `target` remote (vamshiyadav-06/SAP_chatbot); not pushed to `origin` (Clyptus-Soft). `AUDIT_REPORT.md` stays untracked. The work was built on `origin/main` at `658bfc0` (includes PR #5, the admin light theme). The first push was blocked by GitHub push protection: `origin/main` commit `685bb31` (reverted by `6f63257`) put Groq, Google/Gemini and OpenRouter API keys into `.env.example`, and they remain in that history. The branch was therefore rebased onto `3a84fa5`, whose tree equals `6f63257`. PR #5's two commits and this feature were replayed as linear commits; the code is identical to what was tested. BLOCKER (owner): revoke and rotate those three keys. Removing them from Clyptus-Soft history needs a history rewrite and a force-push, which is the owner's decision. Each streamed answer shows a running token estimate on the right of its header, then the final count and the tokens saved compared with a generic-chatbot baseline, plus a popup (a joke when 0 were saved). Details in `CHANGELOG_ENGINEERING.md`. Fourth follow-up: popup after every answer ("You saved ~N tokens!" or "No tokens saved for this question."), never a 0; Vitest 20 files / 133 passed, build passed. Third follow-up: Sprint now sends the last 6 messages verbatim and older in-window messages as 500-character excerpts (real savings from the 5th question; the popup was hidden because Sprint saved 0 before). Answer disclaimer with a Regenerate link added under the latest answer. Verification: 14 backend files 124 passed, 1 failed (`test_15_graceful_operation_empty_history`, fails on `main` too); Vitest 20 files / 131 passed; build passed. Unverified: Sprint answer quality on follow-ups that reference messages more than 6 back, and the popup and disclaimer in a real browser. Second follow-up: the UI shows only tokens saved ("Saving tokens…" while streaming, "Saved ~N tokens" plus a popup when the saving is above 0, nothing otherwise); usage counts are no longer displayed. Vitest 129 passed, build passed. Follow-up: only prompts that got a reply are counted, and the zero-saving case is shown positively without claiming a saving. A comparison against an unnamed model was declined because its figures would not be measured. Latest verification: `test_token_savings.py` plus 9 related streaming/LLM files 92 passed; Vitest 129 passed; build passed. Earlier verification: `test_token_savings.py` 12 passed (uses `sap_brim_ai_test`); 17 related backend files 160 passed, 4 failed. The 4 failures (`test_conversation_memory.py::test_15_graceful_operation_empty_history`, three `test_query_router.py` greeting/emotional tests expecting `direct_llm`) also fail with these backend changes stashed, so they predate them. Frontend: Vitest 19 files / 129 tests passed; `npm run build` (tsc + vite) passed; oxlint on changed files shows only 3 pre-existing warnings; `git diff --check` clean. Unverified: the counter and popup in a real browser and against live providers (the app was not launched). Assumptions: counts are character-based estimates, not provider-reported usage; LLM calls outside the metered stream (image vision at upload, the unused `grounded_generator_service`) are not counted; the comparator's own web passages are not added to the baseline (keeps it conservative). Token usage is not persisted, so reloaded chats show no counter. `sap_assistant_postgres` was started for the tests and stopped again afterwards.

## Light Mode first-visit default (2026-11-03)

Changed only frontend theme defaults: `frontend/index.html` no longer hardcodes `.dark` and uses white theme-color; `public/theme-init.js` defaults missing/invalid/blocked-storage preferences to light, retaining explicit dark/system preferences; `AppLayout.tsx` defaults accounts without a saved appearance to light; `SettingsPage.tsx` initially selects Light for missing/invalid preferences. Existing account-scoped preference storage and theme controls remain unchanged. No backend or `.env` changes.

Verification completed: 103 frontend tests passed across 18 files, including 14 new startup/theme-settings regression cases. TypeScript/Vite production build passed. First build exposed missing Node test types; added a test-local type reference and reran successfully. Lint exit 0 with existing warnings; `git diff --check` passed. No live browser visual check or deployment performed. No blockers; saved Dark/System choices remain honored. No commit/push.

## Five conflict resolutions after pull / stash restore (2026-11-03)

Resolved only `backend/app/services/llm_service.py`, `backend/tests/test_rag_generation_unavailable.py`, and engineering-memory `CHANGELOG_ENGINEERING.md`, `NEXT_SESSION.md`, `RAG_FAILURE_DIAGNOSIS.md`. Inspected index base/upstream/local blobs for all five and compared both service/test deltas. Preserved upstream provider-wide authentication cooldowns, moderation-only 403 behavior, removed retired default OpenRouter model, tier logging, Scholar approved-web fallback and final all-methods error. Kept local readiness/connection diagnostics, request-scoped provider failures, shorter supported repair acceptance, redacted exception logging and all local regression coverage. Canonical merged auth failure category is `auth_error`, not the obsolete local `authentication_failed`; final sync/SSE Scholar assertions use upstream `ALL_METHODS_UNAVAILABLE_RESPONSE`. Added nested-response-401 and OpenRouter moderation-category/cooldown regressions to the resolved test file.

Merged the documentation histories rather than choosing a side; RAG_FAILURE_DIAGNOSIS explicitly distinguishes the earlier local configuration/fail-closed snapshot from the newer upstream fallback/publication behavior. Historical test/live-probe statements are retained as historical, not rerun or approval for new egress. No other implementation paths were edited. The 33 already-staged non-conflict files and existing untracked work must remain untouched; stage only the five resolved paths in this task. `.env` verified byte-for-byte unchanged through a private local comparison; no values printed. No reset, commit or push.

Completed verification: `py_compile` for both resolved Python files and `compileall -q backend` passed; AST checks found no duplicate functions/classes per scope or duplicate import statements, every upstream/local service method retained, and upstream ModelCooldowns exactly preserved. Offline targeted tests, each file in a separate process: generation-unavailable 16 passed; upstream LLM/web fallback chain 19 passed; Scholar latency/cooldowns 14 passed; LLM egress controls 9 passed; local HTTP/grounding/SSE transport 9 passed (67 total). All provider/search keys explicitly blanked in child-process environment, providers/web disabled except controlled fixtures; root `.env` unchanged. Working and staged whitespace checks passed. Index integrity verified: exactly the five resolved paths newly staged, all 33 previously staged blobs/modes unchanged, and no unmerged index entries. Final `git diff --name-only --diff-filter=U` and `git status` are run again after recording this result. No live provider or real-corpus generation, production deployment, full backend or frontend suite run for this merge. No blockers in the verified paths.

## Document Manager bulk delete (2026-11-03)

Super admin > Knowledge base > Document Manager & Ingestion now has row checkboxes, a select-all box, and "Delete selected (N)" with a confirmation modal. Deletion loops over the existing single-document endpoint (`services/bulkDeleteDocuments.ts`); the backend was not changed. Verification: full Vitest suite passed (15 files, 81 tests, including 3 new `bulkDeleteDocuments` tests); `tsc -b --noEmit` produced no errors; eslint reported no errors on the changed files; `npm run build` succeeded; `git diff --check` passed. Unverified: the checkbox/modal flow in a real browser and real deletion against the database (no DOM test environment; the app was not launched). Select-all covers only the at most 100 documents loaded by the page. Uncommitted.

## Super admin dashboard toggles (2026-11-03)

Accounts and Knowledge base in the super admin header are now toggles that reveal their own sub-options (`AdminDashboard.tsx`). Verification: full Vitest suite passed (14 files, 78 tests); `tsc -b --noEmit` produced no errors; eslint reported no errors on the changed files; `git diff --check` passed. Unverified: toggle click behaviour in a real browser (no DOM test environment; the app was not launched). Uncommitted.

## Local project startup (2026-11-03)

Started the backend with the repository `.venv` and `uvicorn --reload` on 127.0.0.1:8000, and the frontend with `npm run dev` at http://localhost:5173; both were left running in hidden background processes. Logs are the git-ignored `backend-dev.stdout.log`, `backend-dev.stderr.log`, `frontend-dev.stdout.log`, and `frontend-dev.stderr.log` in the repository root. Windows sandbox restrictions required elevated execution for Docker access and the servers' subprocesses. The failed initial backend process tree was terminated.

`docker compose up -d postgres` encountered a container-name conflict. The existing `sap_assistant_postgres` was already running (pgvector:pg16, host port 5435, volume `sap_projects_pgdata`), and the current backend configuration targets 127.0.0.1:5435/sap_brim_ai. Reused that server without changing containers or volumes. The current Compose file names project `sap_brim`, so its ownership mismatch remains unresolved; do not recreate the existing database to resolve it. An inherited `DEBUG=release` prevented Settings construction; set `DEBUG=false` only in the launched backend process environment. No `.env` file was edited; the owner's pre-existing `.env.example` edit was preserved.

Verification completed: PostgreSQL `pg_isready` accepted connections; backend `/health` returned healthy/database connected; frontend `/` and `/src/main.tsx` returned HTTP 200. Backend startup reported the database already at the latest migration. No code changed or regression suite ran. Sign-in, chat generation and provider availability remain unverified.

## RAG failure remediation (2026-10-29)

Removed the evidence-excerpt fallback from LLM generation. When no allowed provider produces text, the API returns a stable unavailable message with null grounding and `verification_status: "unavailable"`; the RAG path skips verification for this state and fails closed on rejected grounding. Provider failures are classified without storing exception text in diagnostics. Regular-user JSON and SSE expose only the unavailable status, while model/provider and failure details remain internal. See `RAG_FAILURE_DIAGNOSIS.md`.

Committed locally as `8b59675` on `audit-fixes`; no push was performed.

## Provider and web fallback follow-up (2026-10-29)

Committed locally as `8641fc3` on `audit-fixes`; no push was performed.

Fixed provider activation defaults: Groq, Gemini, and OpenRouter are now allowed in tier order by default; configured OpenRouter free models are enabled unless `LLM_ALLOW_FREE_TIER=false`; `LLM_PROVIDER=local` uses that allowlisted tier order, while an explicitly empty `LLM_ALLOWED_PROVIDERS` still disables external calls. Corrected RAG web fallback so a low document match triggers web search even when confidence is high and GitHub/multi-source comparison is disabled. Unified search now continues from empty Siftdog/SearXNG results to Tavily. `.env.example` documents the allowlist; the actual `.env` files were not read or changed.

Also added a single web-backed regeneration attempt if the grounding gate rejects an answer even though retrieval scores are strong. Offline focused verification passed 46 backend tests with fake provider/search results, `_env_file=None` applied before app settings construction, and a fake `_test` database URL. Runtime keys, provider quotas, Tavily availability, and network access remain unverified.

Focused verification passed: `test_rag_generation_unavailable.py` plus `test_audit_rag_pipeline.py` (16 passed). It used stubbed providers, offline retrieval, and a fake `_test` database URL; `.env` discovery was disabled before app imports. No real DB or provider was contacted. Runtime `.env` configuration, keys, quotas, and failure rates remain unverified. The current pasted task attachment was truncated mid-sentence, so any instructions after that point were unavailable. Do not stage existing owner edits in `README.md`, `backend/.env.example`, or engineering-memory files.

## Audit remediation continuation (2026-10-29)

Phase 3 continued on branch `audit-fixes`. F-20 is committed as `0da1283`: uploads spool in chunks with per-file and aggregate caps, signature checks, an opt-in extended-format set, a PDF page cap, and chunk-counted request body limits. PDF extraction timeout remains open. F-21 query length is capped at 4,000 characters; daily budgets and message/attachment caps remain open. F-52 hostname checks now use exact/subdomain matching across registry, comparison, confidence, and context-tier paths; commits `80dda9a` and `c67b5e4`. Its focused regression passed. F-53 is committed as `bedece9`: Alembic 0004 adds `documents.source_tier`, defaults unclassified records to `self_authored`, backfills reviewed historical filename tiers, exposes an audited admin classification endpoint, and feeds the tier into retrieval/confidence/context weighting. F-08/F-54 partial safeguards are committed as `704e8fa`: `INCLUDE_SELF_AUTHORED_DOCS=false` excludes project-authored evidence before ranking, misleading generator labels are removed, and owner review is documented in `HUMAN_ACTIONS.md`; existing PDFs and orphaned DB rows remain untouched. F-31 safeguards are committed as `12244f8`: authenticated export and cascade deletion, final-admin protection, plus a 365-day attachment cleanup command that defaults to dry-run.

F-32 is committed as `2fd98a7`: browser profiles, projects, pinned chats, and archived chats are scoped by user ID; logout clears the current user's scoped values and legacy global keys are removed without migration. F-46 is committed as `6e3f0c5` and `88c0879`: upload/delete/processing failures use generic codes in API/SSE and persisted status, with exception details retained in server logs. Verification passed: frontend storage tests (3), full Vitest suite (17), TypeScript check, lint (warnings only), and backend generic error tests (3). No push was performed.

F-07 is partially implemented and committed as `381485e`: hash fallback removed; `EMBEDDING_MODEL` config is honored by both backends; chunks/messages record model/version; dense retrieval excludes incompatible vectors while lexical/identifier retrieval remains; ingestion rebuilds documents whose stored vector provenance differs. Revision 0005 labels pre-existing vectors `legacy-unknown`. Focused embedding/access/migration/retrieval/memory tests passed (42 passed, 5 live deselected). Re-embedding the real corpus was not run; see `HUMAN_ACTIONS.md`. No push was performed.

Earlier commits on this branch: `12244f8` (F-31 partial), `704e8fa` (F-08/F-54 partial), `bedece9` (F-53), `c67b5e4`, `80dda9a` (F-52 partial), `0da1283` (F-20 partial), `1ddf54e` (F-09/F-10/F-21), `0432603` (F-45), `f0a89d6` and `c5625fd` (F-50), `e48a579` (F-05), and `e84d22e` (F-24). No remote was contacted. Owner changes to `README.md`, `backend/.env.example`, and `docs/engineering-memory/*` remain unstaged.

Verification this continuation: F-20 focused security/provider/RAG/upload selection passed 72 tests. F-52/F-53 focused regression, upload-default, and migration selection passed 5 tests; changed F-53 modules compiled with `py_compile`; `git diff --check` passed. Tests that import the retrieval stack need `HF_HUB_OFFLINE=true` on this host to prevent blocked model downloads. Backend `ruff` is unavailable. F-08/F-54 focused tests passed (3 passed); the upload/process/classify/retrieve integration passed (1 passed). F-31 account export/deletion/retention and final-admin protection tests passed (4 passed); database backups remain an owner/deployment action. The earlier full backend baseline stalled at 34% and was interrupted without a final result.

Remaining: most Phase 3 findings and Phases 4 through 6 remain open. F-20 extraction timeout, F-21 daily per-user budgets and message/attachment caps, F-52 upstream web license/gate metadata trust, F-08 identifier-claim evidence enforcement and F-54 orphan-record cleanup; F-31 verified encrypted backups, direct PostgreSQL retrieval, ingestion reliability, dependency/Docker/CI changes, and the human-authored evaluation runner/metrics remain. No corpus re-chunk/re-embed was run. Keep all user work outside the explicit audit commit paths unstaged.

## Audit remediation in progress (branch `audit-fixes`, local only, not pushed)

Phases 1–2 of the fixes for `AUDIT_REPORT.md` (untracked, root) are committed: 15 findings fixed, F-26/F-27/F-33 partial. Read `AUDIT_FIX_LOG.md` (status per finding, before/after test numbers), `HUMAN_ACTIONS.md` (secret rotation, history rewrite, licensing, provider approval, the backup to take **before** first starting this branch against the real DB, SSO/BFF plan) and `CHANGELOG_AUDIT.md` (API/config changes, incl. breaking: registration off by default, new JWT claims, save-partial body). Schema is now Alembic-managed (`backend/alembic.ini`, revisions 0001–0003); startup migrates when `AUTO_MIGRATE=true`. Next: Phase 3 (prompt injection/output filtering F-09/F-10, LLM egress F-05, logging F-24, limits F-20/F-21, F-52/F-53, F-08/F-54, F-31, F-32, F-46). Test command: blank the LLM/search keys, set `DEBUG=false WEB_FALLBACK_ENABLED=false`, run `pytest backend/tests -m "not live"` against `sap_brim_ai_test` (container `sap_assistant_postgres`). After Phase 2: 411 passed, 6 pre-existing failures (listed in the log). A scratch DB `sap_brim_ai_empty_test` exists for the fresh-build migration test.

## Setup documentation update (2026-10-28)

Added `docker-setup/README.md` as a portable new-machine guide. The root README links to it, drops workstation-specific paths, and corrects outdated guest and admin-provisioning instructions. `backend/.env.example` now matches the 15-minute access-token setting and documents development CORS origins. No actual `.env` values were used in documentation. Verification: `docker compose config --quiet` exited successfully (Docker CLI emitted a local config-file access warning); documented relative paths exist; `git diff --check` passed. No application tests were run for this documentation-only change.

## Security remediation handover (2026-10-28)

This session implemented an initial security remediation based on the untracked `backend/tests/test_security_audit_characterization.py`; the referenced `SECURITY_AUDIT_REPORT.md` was not present in the checkout. Existing user work was preserved and the characterization test was replaced with secure behavior regressions.

Changed: public demo login and browser guest/trial fallback removed; registration always creates consultant/non-admin accounts and password minimum raised to 12 characters with a bcrypt 72-byte cap; existing configured admin email is no longer auto-promoted; access JWTs shortened to 15 minutes, require standard claims and token version, and `/auth/logout` revokes all existing tokens for that user; document extraction requires authentication, reads at most 10 MiB plus one byte, and validates a file extension allowlist; synchronous and streaming direct RAG responses strip citations/evidence scores/comparison metadata for regular users; server-side process-local request limits and content-length rejection added; CORS now uses configured origins, production refuses wildcard origins and rejects HTTP; basic browser security headers added; administrator processing SSE uses Authorization header through fetch streaming instead of URL query credentials; share links have owner-controlled revocation and an explicit disclosure; hardcoded SearXNG fallback secret removed.

Verification: 20 focused backend security/auth/RAG/extraction tests passed after updating legacy tests to use authenticated test principals. Frontend `npm.cmd test` passed (10 tests), `npm.cmd run build` passed, `py -3.14 -m compileall -q backend` passed, and `git diff --check` passed. The first backend test invocation was blocked by invalid local `DEBUG=release`; setting process `DEBUG=false` allowed tests to run. `npm.cmd audit --omit=dev` could not reach the npm advisory endpoint; `pip_audit` is not installed. No dependency upgrade/lockfile resolution was completed.

Remaining security work/blockers: no MFA; no refresh-token renewal flow (short access tokens currently require re-login); rate buckets are per process and not shared across replicas, with no password-hash concurrency semaphore; content-length rejection does not protect chunked requests and multipart parsing happens before endpoint byte checks; document parser resource limits/content-signature validation need dedicated hardening; shared links have revocation but no expiry setting; validate logout/revocation against real PostgreSQL and run wider suite. Admin provisioning remains operator-managed by provisioning the account outside public registration; current startup only creates a new account when configured email is absent and does not grant privileges to an existing matching account. Production TLS termination, trusted proxy scheme forwarding, origin values, HSTS, and deployment-level CSP/security headers remain unverified assumptions. Pin/scan dependency tree using reachable scanner and review the supplied audit report if added to workspace.

Current branch: `security-remediation-20261028`. The security remediation commit is local and was not pushed because its branch history includes knowledge-base PDFs and internal reports excluded from the user's push authorization.

## Current application state

Docker Desktop was recovered after WSL logs showed `/dev/sde` formatting failed (`mkfs` exit 1) and `docker_data.vhdx` could not detach. `wsl --shutdown` followed by `docker desktop start` brought Docker Desktop back without deleting containers or volumes. The existing `sap_brim_pgdata` volume remains attached.

`docker compose up -d postgres searxng siftdog` succeeds. PostgreSQL is healthy on `127.0.0.1:5434`; `sap_brim_ai` app role/database works. Backend was launched with `py -3.14 -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload`; `/health` reports healthy, 62 documents, 12,406 chunks. Frontend Vite is running at 127.0.0.1:5173. Swagger `/docs`, frontend `/`, Siftdog `/health`, and SearXNG `/` returned HTTP 200.

Database snapshot via read-only SQL: databases `postgres`, `sap_assistant`, `sap_brim_ai`, and `sap_brim_ai_test`; 62 documents, 12,406 chunks, 2 users, 1 chat, 6 messages; pgvector 0.8.7. No backup was created. Do not claim a backup exists or reset Docker/volumes before making and verifying one.

Compose health-check caveat: `pg_isready -U sap_assistant -d sap_assistant` is only a server readiness probe and does not authenticate. The `sap_assistant` database exists but the `sap_assistant` role is absent in the existing cluster; `sap_brim_ai` role connects and backend `/health` proves the app connection. Consider aligning healthcheck with an authenticated SQL query, but assess whether it will recreate the PG container and back up first.

## Checks and blockers

* `docker compose up -d postgres searxng siftdog` — passed after WSL recovery; all three containers running.
* `docker exec sap_assistant_postgres pg_isready -U sap_assistant -d sap_assistant` — readiness returned true, but see authentication caveat above.
* `Test-NetConnection 127.0.0.1 -Port 5434` — passed.
* Read-only SQL counts and vector extension — passed; see `AUDIT_REPORT.md`.
* Backend `/health`, `/docs`, frontend `/`, Siftdog `/health`, SearXNG `/` — HTTP 200/healthy.
* Backend compilation and frontend build passed in the previous task. The full backend suite previously collected 331 tests but crashed in Python 3.14 Torch/Transformers during admin ingestion before final counts; not rerun after Docker recovery.
* Full regression run on updated RAG pipeline (`backend/tests/test_adaptive_rag_pipeline.py`, `backend/tests/test_solution_design_answers.py`, `backend/tests/test_senior_upgrade_and_reconciliation.py`, `backend/tests/test_answer_style_router.py`, `backend/tests/test_sap_restriction.py`, `backend/tests/test_citation_provenance.py`, `backend/tests/test_security.py`) passed (80 passed in 7.03s).
* No DB backup/restore created yet.

## Current RAG Answer Generation State

Adaptive response generation for complex SAP BRIM scenarios has been implemented:
1. `answer_planner.py`: Added `production_incident` archetype with mandatory 10-section structure.
2. `answer_style_router.py`: `production_incident` routed with max_sections=10, detailed level, procedural steps, and 10-section layout.
3. `evidence_selection_service.py`: Dynamic scaling of internal_top_k up to 16 chunks for multi-aspect incident queries (replaces rigid 4-chunk bottleneck).
4. `rag_service.py`: Incident aspect splitting across CC, CI, FI-CA, safe recovery, and reconciliation. Diagnostic tracking in `process_query` and `stream_query`.
5. `llm_service.py`: Output continuation on length cutoff (`_continue_gemini`, `_continue_openrouter`), token diagnostic tracking, adaptive word targets (100–250 words simple, 400–800 words intermediate, 1,200–2,000 words complex incident target).
6. Tests: `backend/tests/test_adaptive_rag_pipeline.py` (10 tests covering Tests A–F) all passing.

Next three tasks:

1. Create and verify an external logical backup of `sap_brim_ai` and, if required, the full cluster before any reset/recreation.
2. Run end-to-end frontend integration tests with streaming and verifying that long Markdown answers (including all 10 incident sections) render seamlessly in the UI without markdown breakage.
3. Decide whether to repair the Compose healthcheck's nonexistent `sap_assistant` role assumption; back up first if applying the change would recreate PostgreSQL. Keep all existing volumes and unrelated containers.

Read first: `PROJECT_CONTEXT.md`, `IMPLEMENTATION_MAP.md`, `AUDIT_REPORT.md`, then `KNOWN_ISSUES.md` and the affected README/Docker configuration.

## Python version guidance (2026-10-31)

Updated user-facing setup guidance and actionable backend migration/compile examples to standardize on Python 3.12. Historical audit commands and outcomes remain unchanged because they record the Python 3.14 environment used at the time. git diff --check passed; no tests were run for this documentation and command-text update. Runtime verification under Python 3.12 remains unverified. Preserve existing owner edits to engineering-memory files and other modified files.

## Python 3.12 project pin (2026-10-31)

Added repository .python-version set to 3.12; backend requirements identify the supported runtime; README and Docker setup create venvs explicitly with py -3.12 on Windows or python3.12 on macOS/Linux; actionable maintenance/deployment commands now use 3.12. py -3.12 --version was attempted and reported no suitable Python runtime installed/registered. Therefore the project files are pinned, but this workstation runtime/dependency installation has not been migrated or verified. No tests were run. git diff --check passed. Historical audit records remain in their original Python version context.

## Python 3.12 runtime installation follow-up (2026-10-31)

Installed Python 3.12.10 with winget from the verified python.org installer. The legacy Windows py launcher still lists only system Python 3.14, so py -3.12 is unavailable on this machine; the per-user interpreter is at %LOCALAPPDATA%\Programs\Python\Python312\python.exe. Created project .venv with that interpreter and installed ackend/requirements.txt. Verification passed: .venv\Scripts\python.exe --version reports Python 3.12.10; pip check reported no broken requirements; backend compileall passed; git diff --check passed. No tests were run. Keep using the activated .venv for local backend commands. The prior 3.12-pinned setup instructions assume Python launcher registration and should be adjusted if a fresh Windows install also fails to register with py.

## Sprint and Scholar chat modes (2026-10-31)

The current working tree contains Sprint/Scholar chat routing: frontend starts each newly opened chat in Sprint, sends mode with message/edit requests, and displays the selected mode description. Sprint checks SAP scope and calls the configured direct LLM provider fallback without retrieval, embeddings, or RAG; Scholar continues through the existing RAG handlers. Mode selection is UI state, so reopening any chat starts in Sprint. Added a Sprint source badge to satisfy TypeScript.

Verification: `backend/tests/test_chat_modes.py` passed (3 tests) under Python 3.14 with `HF_HUB_OFFLINE=true` and `DEBUG=false`; Python 3.12 `.venv` could not collect because FastAPI is absent there. Frontend tests passed (18); production build passed after the badge type fix; `git diff --check` passed. Runtime provider behavior was not exercised. Existing unrelated working-tree changes were preserved.

## Chat welcome mode descriptions (2026-10-31)

Moved Sprint and Scholar explanations from the fixed composer banner to selectable mode cards on the empty-chat welcome screen. The cards show which mode is active and switch the same chat mode as the composer toggle; the attachment/send area no longer has a mode-description panel.

Verification: frontend tests passed (18 tests); TypeScript and production build passed. `git diff --check` passed. An initial Vite bundle attempt hit a transient memory allocation failure; the immediate retry passed.

## Welcome page visual refinement (2026-10-31)

Refined the empty chat welcome view with compact Sprint/Scholar selectors, a restrained slate and teal palette, smaller icon and prompt cards, and a simple "Suggested questions" label. Removed the pulsing status indicator and unsupported "Verified SAP Intelligence" claim to keep the screen clear and credible.

Verification: frontend tests passed (18); TypeScript and production build passed; `git diff --check` passed.

## Welcome copy update (2026-10-31)

Updated the chat welcome heading to "Welcome to Clyptus AI" and supporting line to "Ask any question," above the mode selectors and SAP prompt suggestions. Frontend production build passed; `git diff --check` passed.

## Composer mode control refinement (2026-10-31)

Reduced the Sprint/Scholar toggle footprint beside the upload control and changed its active state to a restrained teal treatment with clearer compact typography.

Verification: frontend tests passed (18); TypeScript and production build passed; `git diff --check` passed.

## Company logo color reference (2026-10-31)

Saved the visual brand palette in `PROJECT_CONTEXT.md`: logo orange `#FF6600` (sampled from `company-logo.png`), white, and black/charcoal, with slate neutrals. Replaced teal highlights in the chat mode selector and welcome screen with the logo orange. Keep this palette for later UI work.

Verification: frontend tests passed (18); TypeScript and production build passed; `git diff --check` passed.

## SAP 72 welcome typography (2026-10-31)

Added SAP 72 Regular, Semibold, and Bold WOFF2 files from SAP's theming-base-content repository and applied them only within the chat welcome screen. Font files include Apache 2.0 license and source notice; other application typography remains unchanged.

Verification: frontend tests passed (18); TypeScript and production build passed, with all three WOFF2 weights emitted as local assets; `git diff --check` passed.

## Tavily-only web search (2026-10-31)

Removed SearXNG and Siftdog code and configuration: Docker Compose services, provider adapters, extraction/crawl/site-map interfaces, settings and example variables, live/unit integration tests, and their setup/integration documentation. Search and image retrieval now use Tavily only; empty or unavailable Tavily results produce no external evidence. No DuckDuckGo scraping fallback remains. Actual `.env` files were not read or edited. Docker containers were not inspected or stopped because this session cannot access the Docker Engine; old container status is unverified.

Verification passed: Tavily provider, web evidence, Tavily image, provider fallback, RAG generation unavailable, and audit RAG selections (35 tests total); Python 3.14 compileall; docker compose config --quiet; and git diff --check. Tests used HF_HUB_OFFLINE=true, DEBUG=false, a fake _test database URL, and a BaseSettings wrapper setting _env_file=None; no real DB/provider was contacted. The Docker CLI emitted a local config-file access warning, but Compose config validation exited successfully. Tavily API credentials and live service behavior were not exercised.

## Production-quality review and test pass (2026-10-31)

Reviewed the current implementation and tests without opening either `.env` file. The worktree already contained substantial owner changes; preserve them. Removed two unused catch bindings and five unused Markdown node bindings in `frontend/public/theme-init.js`, `frontend/src/components/chat/ChatMessage.tsx`, and `frontend/src/pages/DocumentManagementPage.tsx`. Updated `backend/tests/test_document_management_dashboard.py` to expect the stable `DOCUMENT_PROCESSING_FAILED` response instead of parser internals, consistent with generic document-error handling.

Verification: frontend Vitest 18 passed; production TypeScript/Vite build passed; `npm run lint` completed with 22 React/style warnings remaining; backend `compileall` passed; Compose config validation exited 0 with Docker config-access warnings; `git diff --check` passed. Focused backend dashboard/generic-error tests passed (4). Python 3.12 `.venv` collection is blocked because FastAPI, PyMuPDF, and JWT dependencies are missing. Used global Python 3.14.4 for broader backend checks. `pip check` on that global interpreter reports conflicts from unrelated installed packages; Ruff is not installed.

The non-live backend suite contains 476 collected tests (7 live deselected). The completed `--maxfail=1` broad run, additionally excluding two long real-corpus tests, stopped after 226 passed with one failure: `test_integration_real_retriever_and_chunk_uuids` retrieves a SOM chunk scored 0.5425 for a CI question; packing correctly rejects it below `RETRIEVAL_CALIBRATED_THRESHOLD=0.6761`. This is a real-corpus retrieval-quality issue or a corpus-specific integration expectation and needs investigation; do not lower the grounding threshold just to satisfy the test. Another legacy dashboard expectation was corrected and its focused regression passed. Full backend verification remains incomplete: the real-corpus tests `test_15_graceful_operation_empty_history` and `test_rag_query_with_attached_document` each ran for multiple minutes without completion and were interrupted. Conversation-memory tests excluding the first slow case passed (18); BP block regression passed (12). Provider credentials/live Tavily behavior, production backups, and deployment networking remain unverified.

Next: investigate why the real CI query retrieves SOM evidence and make the integration fixture deterministic while retaining the low-evidence fail-closed behavior. Add offline fixtures or explicit time bounds to real RAG tests so the non-live suite cannot call unbounded model/retrieval paths. Ensure the supported Python 3.12 environment is provisioned from backend requirements before deployment verification. Continue the remaining production actions and blockers recorded in `KNOWN_ISSUES.md` and `HUMAN_ACTIONS.md`.

## RAG hot-path loop cleanup and latency review (2026-10-31)

Reviewed the Scholar RAG pipeline for redundant loops and latency. Removed three output-identical redundant loops in `grounding_service.py`, `retrieval_service.py`, and `rag_service._retrieve_aspect_evidence`; added `backend/tests/test_rag_hot_path_loops.py` (4 passed). An old-vs-new equivalence harness (scratchpad only, not committed) showed identical results. The structural latency causes are recorded as `PERF-001` in `KNOWN_ISSUES.md`. No changes were committed; existing owner edits were preserved.

Unused code noted but not removed (needs owner decision): `reranking_service.compare_and_select` and `rerank` have no callers; `grounded_generator_service.py` and `context_packing_service.py` are used only by tests and `backend/scripts/run_real_samples.py`, not the app; `llm_service.generate_with_primary_model` (with a fixed 2 s sleep) is used only by `backend/evaluation/run_full_dev_baseline.py`; `RAGService.query` falls back to a `MagicMock` session in production code; the streaming memory branches repeat word-by-word token loops instead of `_verified_token_events`.

Unverified: live provider/Tavily latency, real-corpus timings (benchmarks used synthetic chunks on a loaded host), and DB-backed tests (no PostgreSQL listener). Next: instrument per-stage timings on a live request before changing thresholds, timeouts, or model lists.

## Sprint conversation memory (2026-10-31)

Sprint now uses conversation memory while still never loading the embedding model or calling retrieval. `messages._sprint_memory` classifies the memory intent: first/last-question lookups are answered verbatim from the database (`conversation_memory_service.exact_lookup_answer`, excluding the current message); history, mixed, and cross-conversation recall use `search_history(..., use_embeddings=False)` (keyword scoring only); the chat's rolling summary is passed to the Sprint prompt. Recall questions bypass the SAP-only scope refusal, and the Sprint system prompt allows answering from conversation context. Sprint turns now update the rolling summary (sync and streaming). Sprint messages are still stored without embeddings, so Scholar's semantic recall finds them only by keywords. Also fixed: the synchronous Sprint refusal lacked `grounding_score`, which `send_message` reads when persisting. Scholar's `rag_service` still has its own copy of the first/last lookup text; it could reuse `exact_lookup_answer`.

Verification: `test_sprint_conversation_memory.py` (8) plus `test_chat_modes.py` (3) passed. The wider selection passed 93; 2 failures and 22 errors were all PostgreSQL connection errors (no DB listener), including the DB-backed `test_conversation_memory.py` suite, so the new `get_first_user_message` exclusion filter and summary updates for Sprint are not verified against a real database. No frontend change: `conversation_memory` is not in the frontend source-type union, the same as for existing Scholar memory answers. Nothing committed.

## Landing page, colour system and welcome screen (2026-11-01)

Rewrote public copy so it matches the code: landing page, FAQ, Features, How-it-works and two login-page lines. Removed false claims (cross-encoder reranking, "<250ms neural rerank", "100% grounded citations", "zero hallucination", citations on every answer) and the login page's backend stack disclosure. Added a Sprint/Scholar section. Example T-codes that could not be verified were replaced with questions that ask for the transaction instead.

Unified colours on the logo orange `#FF6600`: see the colour-system notes in `PROJECT_CONTEXT.md`. Primary orange buttons now use charcoal text (white on `#FF6600` fails AA); this is a visible change from the previous white text. Rebuilt the chat welcome screen (data in `components/chat/welcomeContent.ts`) and changed the subtitle from "Ask any question" to an SAP-scoped line, because Sprint and Scholar refuse non-SAP questions. The heading "Welcome to Clyptus AI" was kept as the owner chose it, although other pages use "Clyptus.AI" and the footer/meta use "Clyptusap.ai"; brand naming is an owner decision.

Verification: Vitest 23 passed; production build passed; `git diff --check` passed; headless Chrome screenshots reviewed (dark/light landing, welcome screen in both modes). Not verified: real phone widths below about 526px (headless Chrome minimum window width), the authenticated chat page with the composer, and the admin pages after the global colour remap. The remap also touched sidebar and app-shell rules in `index.css`; check them visually in both themes before release. Nothing committed.

## Public nav: Sign in / Sign up (2026-11-01)

The landing nav now shows a plain logo and two actions: Sign in (`/login?mode=login`) and Sign up (`/login?mode=register`, the Create Account tab of `LoginPage`). Blocker for sign-up: the backend keeps public registration off by default (`REGISTRATION_ENABLED=false`, audit F-01), so the form returns "Self-registration is disabled. Ask an administrator for an account." until an owner enables it (optionally with `INVITE_CODE`). Not changed here because it is a security decision. `pages/RegisterPage.tsx` is unused and outdated (6-character password minimum, no route); delete it or route it after an owner decision. Verified with Vitest (27 passed), build, and screenshots; nothing committed.

## Sign-in page split layout (2026-11-01)

The sign-in page now has a brand panel on the left and the form on the right. No official company photo exists in the repo, so the left panel uses the official logo plus a brand SVG (`frontend/src/assets/login-visual.svg`); swap the `loginVisual` import in `LoginPage.tsx` to use a real photo. "Create an organisation" is a disabled placeholder under the form: the owner will specify its behaviour next (expected to need backend support: organisation model, admin/owner role, invites). Remove `disabled` and the "Coming soon" badge when it is wired up, and update `LoginPage.test.tsx`. Nothing committed.

## Sign-in page refresh (2026-11-01)

Sign-in now uses one landing-style canvas, a frozen form column on desktop, and a shield-plus-quotation in place of the session notice; details in `CHANGELOG_ENGINEERING.md`. The quotation makes two claims, both true of the current code: chats are private to the account unless shared, and Scholar verifies answers before display. Revisit it if sharing or verification behaviour changes. The existing `set-state-in-effect` lint warning for the `?mode=` sync in `LoginPage.tsx` remains. `OnboardingPage` still uses the older `login-layout`/`login-safe` styles.

## Organisation Portal (2026-11-01)

Implemented and verified (uncommitted); contract and implementation notes in `docs/ORGANISATION_PORTAL.md`, results in `CHANGELOG_ENGINEERING.md`.

Important: the owner's dev server (`uvicorn ... --reload` on port 8000) reloaded the new backend code and, because `AUTO_MIGRATE` defaults to true, migrated the real `sap_brim_ai` database to `0006_organisations`. The migration is additive; a read-only check after it found 0 organisations, codes or shared answers (no test data leaked) and all 4 users as active individual accounts without forced password changes. Downgrade path exists in the revision but was not run. Consider `AUTO_MIGRATE=false` for the dev server while backend schema work is in progress.

Environment: this host has about 1.5-2 GB free RAM. Under load the Docker VM restarted twice mid-test (Postgres "server closed the connection"), OpenBLAS failed to allocate in a subprocess, Python 3.14 hit access violations when many test files ran in one process, and Vitest workers timed out. Run backend tests one file per process with `OPENBLAS_NUM_THREADS=1`, and Vitest with `--maxWorkers=1`. Every such failure passed on a clean rerun.

Open follow-ups: e-mail delivery for activation codes and member invitations (currently shown once for manual hand-over); ownership transfer; rate limits are per process unless `REDIS_URL` is set; `_guard_login`/`/auth/login` failure audit rows still store full e-mail addresses (pre-existing; org login stores a fingerprint); the Agentic AI chatbot is marketing copy only. Not verified in a real browser session: modal focus trapping and clipboard fallbacks; widths below about 526px.

## Sprint small talk (2026-11-01)

Sprint no longer refuses greetings, thanks, feelings and identity questions. `messages._sprint_route` (shared by sync and streaming Sprint) orders memory answer → SAP answer → small talk → refusal. Small talk only applies when the turn would otherwise be refused, has no attachments, and `query_router` returns EMOTIONAL_CASUAL; the reply comes from the existing casual presets/LLM path with `SPRINT_CASUAL_SYSTEM_PROMPT`, source type `conversational`. Scholar's casual path is unchanged (the new `system_prompt` parameter defaults to its old prompt). Details and test counts in `CHANGELOG_ENGINEERING.md`.

Owner decisions noted, not changed: (1) in a chat that already has SAP questions, "hi"/"thanks"/"who are you?" still go to the Sprint SAP prompt (previous behaviour), because putting small talk first would hijack follow-ups such as "ok, what about dunning?"; (2) the shared router also counts "tell me a joke" and "write a poem" as casual, so Sprint now answers those in one sentence, as Scholar already did; (3) the shared preset for "who are you?" says "Clyptus.AI, your dedicated SAP BRIM Solution Architect and Assistant", while LLM-written identity replies say "Clyptus.AI Sprint".

Unverified: live provider replies to `SPRINT_CASUAL_SYSTEM_PROMPT` (tests stub the provider); DB-backed suites (`test_query_router` fixtures, `test_edit_prompt`, `test_followup_and_greetings::test_conversational_rag_service_flow`, `test_sap_restriction::test_rag_endpoint_refusal`, `test_audit_partial`) errored only because PostgreSQL was not running. Rerun them with the test DB up. Nothing committed.

## Scholar latency fixes (2026-11-01)

Measured a live Scholar request stage by stage (test DB, configured providers) before changing anything; see `KNOWN_ISSUES.md` PERF-001 for numbers. Fixed, behaviour-preserving: the retrieval index (about 10 s for 31k chunks) is built in a background thread at startup and 5 s after `invalidate_cache()` (`RETRIEVAL_CACHE_WARMUP`); the multi-source comparator searches question parts concurrently (max 4); `model_cooldowns` in `llm_service` skips models after a 404/decommissioned (1 h), a 429 (retry-after, else 30 s) or a timeout (60 s), in all provider loops, the style classifier and the query rewriter (now `max_retries=0`, 10 s timeout). Live after: first question after startup 16.8 s to 9.6 s, typical 6.2 s to 5.2 s, 6-part web stage 27.4 s to 8.6 s.

Owner decisions (not changed; `.env` not edited): (1) `MULTI_SOURCE_COMPARE_ENABLED=true` and `REPO_SOURCE_ENABLED=true` in the local `.env` make every Scholar question run Tavily (2.5-4.8 s per part) even when the knowledge base matches at 0.92-0.98, and web evidence won both measured comparisons; the default `false` keeps web search for weak evidence only. (2) `LLM_MODEL=llama-3.3-70b-versatile` returns 404 for this Groq key; set a working model. (3) Groq free-tier per-minute token limits push large prompts (incident/design answers) to Gemini, 25-34 s per call; the grounding repair pass regenerates the whole answer (+25 s when it triggers). (4) `HF_HUB_OFFLINE=1` would save about 5 s of startup once the embedding model is cached.

Verification: `test_scholar_latency.py` 14 passed; full non-live suite per file 564 passed / 12 failed / 2 skipped, all 12 explained in `CHANGELOG_ENGINEERING.md` (none from these changes; the 2 comparator failures reproduce on HEAD's file). Pre-existing test drift to resolve: `test_query_router` expects `direct_llm` for greetings, the code returns `conversational`; `test_repo_retrieval_and_comparison` KB-vs-repo winner tests. I started the `sap_assistant_postgres` container for the measurements and stopped it afterwards. Nothing committed.

## One .env file (2026-11-02)

The project now has a single settings file, the repository-root `.env` (template `.env.example`), read by Docker Compose and by `backend/app/config.py`. The local `backend/.env` was merged into it without printing values and deleted; 17 dead SearXNG/Siftdog/`SEARCH_*` keys were dropped. Backups of both originals are the git-ignored `.env.bak` and `backend/.env.bak`: delete them once the owner has started the backend and Compose successfully. `backend/.env.example` was merged into `.env.example` and deleted (a tracked deletion). Details and verification in `CHANGELOG_ENGINEERING.md`.

Verified: all 133 declared settings fields are unchanged; `docker compose config` output is byte-identical; `test_single_env_file.py` (6) and the startup/database-URL tests (5) passed under Python 3.14. Not verified: an actual backend start or `docker compose up` with the merged file (both are config-equivalent by the checks above). Other checkouts or teammates that still have `backend/.env` must move its keys into the root `.env`; the backend no longer reads it. The backend now also loads the Compose-only keys (`POSTGRES_PASSWORD`, `SAP_BRIM_DB_PASSWORD`, ...) as unused `Settings` extras (`extra="allow"`); nothing serializes settings today, but keep it that way. Nothing committed.

## SETUP.md, README rewrite and push to main (2026-11-02)

Added `SETUP.md` (single setup/deployment/troubleshooting guide) and rewrote `README.md` from the implementation; `docker.md` holds backup/restore; `docker-setup/README.md` points to `SETUP.md`. Fixed `backend/requirements.txt` (alembic, PyJWT, PyMuPDF, google-generativeai, python-docx, email-validator were imported but missing), completed `.env.example`, extended `.gitignore`. Details and verification in `CHANGELOG_ENGINEERING.md`; new issues SETUP-001, FE-001 and API-001 in `KNOWN_ISSUES.md`.

Pushed to `origin/main` (Clyptus-Soft/SAP_BRIM_Ai, private) as a fast-forward after merging `origin/main` into `audit-fixes`; this also published the 54 earlier local `audit-fixes` commits. `AUDIT_REPORT.md` (root, untracked, open security findings) was deliberately not committed. The knowledge-base PDFs were already on the remote (`SE-updated-rag-kb`, identical blobs); their licensing decision (`HUMAN_ACTIONS.md` §3) is still open.

Blockers and environment notes (SETUP.md session): drive C: was full (about 130 MB free) during this session; the fresh-install check ran on D: and its folder `D:\claude-setup-check` (venv, pip cache) was left for the owner to delete because the removal needs human approval. The project `.venv` (Python 3.12) now has the full backend requirements installed. I restarted the `sap_assistant_postgres` container for tests and stopped it again afterwards. Fresh installs need document tiers set before Scholar retrieves anything (SETUP-001). Unverified: `docker compose up` on a brand-new volume, `ingest.py` on a fresh database (not run: it would re-embed the real corpus), and a production deployment.

## Scholar fallback chain and the "couldn't generate a verified response" bug (2026-11-02)

Root cause: not a provider outage. All three LLM tiers work. The claim verifier rejected a generated answer, and the pipeline replaced it with the generic message (audit F-03 fail-closed rule); the web retry was skipped because web search had already run. Fixed in `rag_service.py`:
- a rejected answer has its unconfirmed, contradicted and critical claims removed and is published with a notice, never as `verified`;
- if no LLM tier answers, approved SAP web results become a linked `unverified` answer;
- only if that also fails does the user get `ALL_METHODS_UNAVAILABLE_RESPONSE`.

`llm_service.py` now skips a whole provider for an hour after a rejected key and logs which tier answered. Details: `RAG_FAILURE_DIAGNOSIS.md`, `DECISIONS.md`, `CHANGELOG_ENGINEERING.md`. Nothing committed.

Verified: `test_llm_web_fallback_chain.py` 19 passed; related RAG/LLM files pass except the 7 explained failures in `CHANGELOG_ENGINEERING.md` (none caused by this change); frontend tsc/Vitest 77/build passed. Live runs against `sap_brim_ai_test` covered:
- the reported question;
- the complex components question;
- forced Groq outage (Gemini answered) and forced Groq+Gemini outage (OpenRouter answered);
- forced all-tier outage (live Tavily answer with links);
- forced gate rejection (published `partial` with the note).

Owner actions and open points:
1. Set `LLM_MODEL` in `.env` to a model the Groq key can use (`llama-3.3-70b-versatile` 404s); `gemini-3.8-flash` is over quota (`KNOWN_ISSUES.md` LLM-002).
2. Policy change to confirm: F-03 "unverified drafts are never shown" no longer holds for Scholar. Rejected answers are shown with a note. Landing and How-it-works copy was adjusted; other marketing lines still say "verified answer" broadly (FAQ, AssistantGuideModal, login visual) and may need review.
3. Answer quality, separate from this bug: with `MULTI_SOURCE_COMPARE_ENABLED=true` the comparator often picks thin web passages over richer knowledge-base chunks. The complex components answer was verified but listed components without their functions.
4. Sprint is unchanged: it has no web fallback and still uses `UNAVAILABLE_RESPONSE` when no tier answers.
5. No whole-request generation deadline (LLM-003). Uptime-dependent test bug TEST-002.

Environment: commit memory on this host dropped to about 0.4-1.7 GB free and C: had 0.2-2.7 GB free. The first repro hit `MemoryError`; the `sap_assistant_postgres` container exited (code 0) mid-run and was restarted, and it is left running as it was at session start. Blank keys for tests with bash `env VAR=` (PowerShell `$env:VAR=''` deletes the variable, so the real `.env` keys load).

Login follow-up (2026-11-03): read-only checks found that the account shown in the owner's screenshot does not exist in the connected database. Self-registration is disabled and no invite is configured. No accounts, passwords or registration settings were changed. Account creation or enabling local signup needs the owner's intended next step; successful login remains unverified.

Direct-login account (2026-11-03): at the owner's request, created one new active individual consultant account with a randomly generated password and verified HTTP 200 plus token issuance through /api/auth/login. Credentials were delivered only in chat, not saved to repository files. Existing accounts were not modified; public registration remains disabled. No application code changed; chat generation remains unverified.

Admin login resolved (2026-11-03): active settings had no SUPER_ADMIN_EMAIL/PASSWORD and the intended admin did not exist. Copied only the owner's two supplied admin settings from .env.example into git-ignored root .env without printing values; ran the existing seed_super_admin function and confirmed the new account's admin flag and password. Verified /api/auth/admin-login returned HTTP 200, a token and admin user. Existing users were preserved; no restart was required for the new database account to work. No application code changed or regression suite ran. Credentials were not written to engineering memory.

Sprint unavailable resolved (2026-11-03): active .env had no Groq/Gemini/OpenRouter or web-search keys. The owner's .env.example contained a Groq key; copied only GROQ_API_KEY to the git-ignored active .env without displaying it, then restarted the existing uvicorn backend with DEBUG=false. Current backend logs: backend-provider.stdout.log and backend-provider.stderr.log. Groq model discovery via httpx returned HTTP 200 and the configured primary model was available (urllib alone returned 403). Live stream_sprint_reply for the screenshot's SAP billable-item question completed successfully with 4,601 response characters; no test chat was persisted. Restarted backend /health returned healthy/database connected. No application code changed, no regression suite ran, and git diff --check passed. Scholar retrieval/web fallback and full browser chat remain unverified; other provider and web-search keys remain absent.

Sidebar shortcut removal (2026-11-03): removed only the bottom-left Organisation NavLink from frontend/src/layouts/AppLayout.tsx and its unused imports. Organisation modules, route guards, routes and account-routing helpers are unchanged. Updated AppLayout.test.tsx to cover individual, organisation-member and super-admin sidebars and retained Guide, Settings and Admin Dashboard links. Focused AppLayout/accountRouting/OrgRoutes Vitest run: 14 passed (elevated execution required after sandbox spawn EPERM). TypeScript check pending at time of this note; see subsequent verification note. Existing owner edits to .env.example and earlier memory edits preserved.

Sidebar final verification: npm exec tsc -- -b completed successfully; git diff --check passed and the relevant implementation/test diff was reviewed. No blockers; browser visual inspection was not performed.

Pull completed (2026-11-03): main fast-forwarded from 6226994 to origin/main 9dcae91 (Scholar fallback changes and admin UI toggles/bulk document deletion). Saved tracked local changes using stash before pull; restored all edits and resolved NEXT_SESSION.md conflicts by retaining upstream and local handover notes. All local edits are unstaged; stash@{0}, named Local work preserved before pull 2026-11-03, remains as a backup. Verified local .env.example and AppLayout implementation/tests match their pre-pull saved content. Active git-ignored .env was untouched by Git. Post-pull verification: complete frontend Vitest suite 83 passed (15 files), backend /health healthy/database connected, frontend HTTP 200, HEAD and origin/main have zero divergence, git diff --check passed. No backend regression suite or live Scholar request was run after the pull; no unresolved Git conflicts remain.

Light default theme (2026-11-03): removed the HTML shell's dark class, made theme-color white, and changed theme-init.js, AppLayout and SettingsPage to default to light. Saved explicit Dark/System choices remain supported; the bootstrap now resolves System before React renders and falls back to light if storage is blocked. No organisation/backend modules or theme styling were refactored. Added theme.test.tsx (13 cases covering defaults, saved preferences, system appearance, storage errors, Settings selection and HTML shell). Full frontend suite: 96 passed (16 files); TypeScript tsc -b passed after adding Node type references for the VM-based test. No browser visual inspection performed. Existing browsers with an explicit saved dark preference must choose Light once in Settings; that preference is intentionally preserved.

Light theme completeness follow-up (2026-11-03): the previous default change did not cover fixed-dark admin surfaces. Added light colour utility classes with original dark variants to AdminDashboard, AdminLoginPage, AdminProtectedRoute, AssistantGuideModal, RAGInspectorPanel, ShareModal and GroundingScoreBadge. Verified mechanically that removing the added colour pairs exactly reconstructs each original component: no business logic or module behaviour changed. theme-init.js now switches old saved Dark/System preferences to Light once, guarded by clyptus-light-default-v1=applied; choices made afterward persist normally. Added legacy-preference migration, admin/loading/denied and dialog regressions. Full frontend Vitest suite: 106 passed (17 files); tsc -b passed. Isolated headless Chrome verified 14 light-surface checks (admin sign-in/input, all six dashboard tabs, workspace, settings, profile, landing, login and organisation portal), including migration from a saved Dark preference. Screenshots in git-ignored scratch/light-theme-check; admin login, sandbox and Document Manager images visually inspected. The first browser runs hit backend reload/startup delays; the final full run completed successfully. Production build verification is recorded separately below. User edits and local sidebar removal preserved.

Final light-theme verification: npm run build completed successfully (TypeScript plus Vite production bundle); git diff --check passed and relevant component/test diffs reviewed. No outstanding blockers. Browser checks exercised light mode; dark variants were retained and unit-tested as preferences, but not exhaustively visually checked.

Accounts inner-panel light fix (2026-11-03): the screenshot revealed an additional fixed-dark .org-console palette in components/organisation/organisation.css. Earlier browser checks measured the outer admin page and missed these nested surfaces. Scoped the console palette and all console-specific form/status overrides under .dark; Accounts panels now inherit global light tokens, including table, search, badges and dialogs. Console tab labels/separators use inherited tokens. No component logic changed. Added organisationTheme.test.ts (3 regressions). Focused theme/admin tests: 8 passed; npm run build passed. Isolated browser verified the actual Organisations and Individual users .org-console panels are white, search is white, and populated table header is slate-100; final Individual users screenshot visually inspected at scratch/light-theme-check/admin-individuals.png. Initial browser attempts reused a signed-in profile or checked before table load; final run used a fresh profile and waited for the populated table. git diff --check passed, relevant CSS diff reviewed. No unresolved blocker; no full regression rerun for this CSS-only follow-up.

Profile-specific projects and pins (2026-11-03): the screenshot's SAP BRIM Architecture folder was a hardcoded auto-pinned sample returned for every account, not a shared user-created project. Removed automatic seeding; new accounts start with no projects/pins. getProjects hides only the exact untouched legacy sample (fixed ID/name/description) from stored lists without deleting raw storage; customised copies and real projects are preserved. Existing project and chat-pin storage remains namespaced by authenticated user ID. AppLayout now renders its workspace under an account-ID key so switching accounts remounts routes and discards old in-memory projects/pins/pending chat results. Existing component export, routes and backend are preserved. Expanded userStorage regression coverage: scoped project pin/update/delete, empty new profiles, legacy sample filtering/customisation preservation and per-user chat pins. Full frontend suite: 114 passed (18 files); npm run build passed. Isolated browser test created/pinned browser-local projects under two existing users, pinned an existing chat, switched accounts, verified no cross-account items, restored the owner's pins on returning, and confirmed foreign project URLs unavailable in both directions. No test database records were created/deleted; only isolated browser storage changed (plus normal login timestamp). Harness: git-ignored scratch/check_account_isolation.txt. git diff --check passed and relevant diff reviewed. Existing logout/session-invalid behaviour still clears scoped browser storage; server persistence of projects/pins is outside this change. No blockers.

Sidebar logo size (2026-11-03): changed only the workspace header BrandLogo size prop from its 32px default to existing lg preset (40px); both light/dark logo variants enlarge together. Shared logo module and other pages unchanged. Added a sidebar regression for both image variants and retained collapse control. Verification result recorded below.
Sidebar logo verification: focused AppLayout tests 5 passed; git diff --check passed and size-prop diff reviewed. No browser screenshot check for this small preset-only change; no blockers.

Sidebar logo follow-up (2026-11-03): increased only the workspace BrandLogo prop from lg to existing xl preset (48px on small screens, 56px from md upward). Updated the existing both-theme logo size assertion. Focused AppLayout tests: 5 passed; git diff --check passed and size prop/assertion reviewed. Shared logo module unchanged; no blockers.

Chats dropdown (2026-11-03): added an initially open native details/summary section labelled Chats around date-grouped chat history and its empty state. Chevron, hover and keyboard-focus styles support both themes; pinned items, Projects and existing chat actions remain outside/unchanged. Added sidebar regression covering initial expansion, summary association and Projects outside the dropdown. Focused AppLayout tests: 6 passed; tsc -b passed. Isolated Chrome confirmed mouse collapse hides only history, Projects remains visible, Enter reopens with the same chats. The first keyboard harness omitted the native keypress text; the corrected full Enter event passed. git diff --check passed and relevant JSX/CSS diff reviewed. No blockers; dropdown state is local to the mounted workspace and starts open.

Chats dropdown return-state fix (2026-11-03): changed Chats to default collapsed. AccountWorkspace reads/writes chat_history_expanded under the existing per-user storage namespace; native toggle events update React state and save the choice. Returning from admin or refreshing no longer reopens a collapsed history. Explicitly expanded choices are also restored; storage failures retain functional in-memory toggling. Updated sidebar regressions: 8 passed; tsc -b passed. Isolated Chrome tested initial hidden state, click open/collapse, actual sidebar Admin Dashboard link and return link, preference restoration in both states, and collapsed reload. All passed. git diff --check passed and relevant JSX/state diff reviewed. No modules removed or backend changes; no blockers. Existing logout scoped-storage cleanup still applies.

Projects dropdown (2026-11-03): added an accessible Projects toggle and hidden list, initially collapsed, matching Chats styling. projects_expanded uses existing per-user storage and is independent of chat_history_expanded; choice survives admin navigation and reload. Create-project plus button remains visible outside the hidden list. Existing project actions, pinned section, routes and modules preserved. Added two sidebar regressions for collapsed default/create control placement and per-account independent saved state. Focused AppLayout tests 10 passed; tsc -b passed. Isolated Chrome confirmed mouse/Enter toggle, Chats independence, both saved states after actual admin roundtrip, collapsed reload, and opening/cancelling Create while collapsed. No database edits beyond ordinary login timestamp; the test project was isolated browser storage only. git diff --check passed and relevant JSX/CSS diff reviewed. No blockers.

Session summary requested (2026-11-03): created SESSION_CHANGES_2026-11-03.md at repository root, listing local UI/theme/profile-isolation work, startup/account/provider configuration without credentials, remote updates pulled, files changed and verification scopes. Distinguishes the earlier full 114-test run from the final focused 10 sidebar tests/TypeScript check; final dropdown production build was not rerun. Documentation-only change; no application tests rerun. No blockers.

Branch delivery preparation (2026-11-03): created updated_admin_dashboard from main 9dcae91 at the owner's explicit request to commit/push this session's changes. Final full frontend suite: 120 passed (18 files); npm run build passed (TypeScript plus Vite); git diff --check passed. Application/test/report and this session's engineering-memory edits are intended for the branch commit. Local .env.example edits contain credentials and remain unstaged, unchanged; active .env and scratch/browser artifacts stay ignored. Checked pending source/documentation additions against configured secret values without exposing them. SESSION_CHANGES_2026-11-03.md now reflects final verification and the delivery branch. Push follows commit; record any failure before ending.

Branch published (2026-11-03): implementation commit 8486313 successfully pushed to origin/updated_admin_dashboard; upstream tracking configured. Includes the complete local frontend changes, regression tests, engineering notes and session report. Final full suite 120 passed; production build passed. Credential-bearing owner .env.example edits remain local and unstaged; .env/scratch ignored. The original pre-pull stash remains available. This publication note/report update is a documentation-only follow-up commit. No unresolved blockers.

## CSRF audit (2026-12-02)

Audited refresh-token and logout CSRF handling. Refresh cookies already use HttpOnly, SameSite=Strict and Secure in production; refresh already requires the existing `X-Refresh-Request: 1` custom-header proof, and production CORS is explicit rather than wildcard. The confirmed gap was cookie-backed logout: it could revoke a session without that proof. Added the same header requirement to logout only when a refresh cookie is present; bearer-only logout remains unchanged. Updated the frontend logout request and focused refresh-token regressions. Frontend API tests passed (22/22), lint and build completed with existing warnings. Backend refresh-token tests could not complete after collection entered the database-backed fixture setup; no backend assertion result is claimed. No production database or Docker volume was touched.

## Production infrastructure audit (2026-12-02)

Audited the actual available environment and Clyra production Compose without making system changes. The available host is Windows 10 Home, not the production Linux server. Read-only listening-port output showed unrelated host services including MySQL on 0.0.0.0:3306 and SMB on 0.0.0.0:445; these were not changed because they are outside the Clyra deployment and firewall/service changes require an identified production host and recovery plan. Clyra Compose statically publishes only Caddy 80/443; PostgreSQL, Redis, backend and worker have no host port publication. Backend/worker use non-root `app`, `no-new-privileges`, and dropped capabilities; Caddy retains its non-root configuration with only `NET_BIND_SERVICE`. Docker daemon access and privileged Windows firewall/listener/time queries were unavailable, so live container/network/firewall/permissions verification remains unverified. `docker compose ... config --quiet` completed with only a local Docker config permission warning. No files were changed for this audit beyond this handover note.

## CI/CD security audit (2026-12-02)

Audited `.github/workflows/ci.yml`, `scripts/production/deploy.sh`, and deployment documentation. CI has least-privilege top-level `contents: read`, PR validation, concurrency cancellation, job timeouts, locked backend installs with `pip check`, frontend lint/tests/build and production npm audit, Compose validation, and no deployment job or production secret usage. The deploy script validates production configuration, preflights, backs up before replacement, health-checks, records the image tag and prints a rollback command without deleting volumes. Confirmed gaps remain: no Python `pip-audit`, secret scan, or Docker image scan; action references use mutable major tags; branch-protection rules, required checks, environments and approval reviewers cannot be verified from the checkout. No workflow or repository settings were changed because approved immutable action SHAs and GitHub-admin policy are unavailable; adding unverified scanner actions would create supply-chain risk. Existing working-tree changes were preserved.

## Backend CI failure fixes (2026-12-02)

Fixed the remaining targeted CI causes without changing production SSRF behavior: preflight test settings now include `APP_DOMAIN=staging.example.com`, matching `ALLOWED_ORIGINS`, and an explicit staging proxy requirement/configuration; the SSRF implementation already resolved all DNS answers and rejected private answers before domain allowlisting; the stale redirect test now patches the centralized `safe_http` client and uses HTTPS/public-to-private redirect data. Removed the now-unused direct `httpx` import from `url_reader.py`. Ruff, Python compilation and `git diff --check` passed. PostgreSQL-backed pytest collection stalled because the local test database was unavailable; the full 2,194-test CI result remains unverified. Existing CSRF working-tree changes were preserved.

## Browser security-header audit (2026-12-02)

Audited `frontend/Caddyfile`, `frontend/vite.config.ts`, FastAPI browser-header middleware, cache-control paths and existing header regressions. No code changes were necessary: Caddy supplies frontend CSP/frame protection, nosniff, Referrer-Policy, Permissions-Policy, public-host HSTS and asset/page cache policies; FastAPI supplies the same browser headers for API/health responses, production HSTS, data-only CSP and `no-store`/`no-cache` controls. The build CSP retains same-origin scripts/connectivity plus required fonts/styles and `form-action 'self'`; the Caddy header and build meta policy are complementary. Frontend lint completed with existing warnings, API tests passed (22/22), production build passed and `git diff --check` passed. No production service or data was changed.

## Incident response and DR runbook (2026-12-02)

Added `docs/INCIDENT_RESPONSE_AND_RECOVERY.md` and linked it from `DEPLOYMENT.md`. The runbook consolidates severity/roles, containment and evidence handling, credential rotation, encrypted database/document/generated-file backups, Redis/application recovery, rollback, post-incident closure, and proposed RPO 24 hours / RTO 4 hours targets pending owner approval. It explicitly does not claim production cron, off-server backup, isolated full restore, or end-to-end rollback rehearsal; no production data or recovery command was executed.

## Third-party integration audit (2026-12-03)

Audited provider clients, Tavily/SAP web retrieval, GitHub ingestion, outbound SSRF-safe HTTP and webhook surface. LLM clients already disable SDK retries and use provider/model cooldowns; prompts are redacted and provider allowlists are enforced. SAP/GitHub fetches use the centralized HTTPS-safe client, GitHub ingestion is feature-disabled by default and commit-pinned, and no webhook endpoint is implemented. Added a minimal Tavily circuit breaker after three failures, bounded result counts, generic failure errors, and defensive response/URL/score normalization with focused tests. Ruff, compilation and diff checks pass; full pytest remains dependent on the unavailable PostgreSQL test service.

## Data privacy audit (2026-12-02)

Confirmed existing account/chat/attachment cascades, document chunk and staged-ingestion foreign-key cascades, retrieval-cache invalidation, generated-file owner checks, encrypted backup retention and redacted LLM egress. Fixed two confirmed deletion gaps: owner-generated files are removed before account deletion, and document deletion now fails closed before the database commit if its source file cannot be removed. Added focused regressions and data-retention/backup-boundary guidance to `DEPLOYMENT.md`. Targeted pytest and full database-backed regression remain unverified until the configured PostgreSQL test service is available; no production data or volumes were touched.

## HTTPS/TLS audit (2026-12-02)
