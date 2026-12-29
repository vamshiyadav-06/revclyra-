## 2026-12-29 - Deployment behind a host Nginx (branch `fix/revclyra-nginx-deployment`)
- **Why:** the production server's own Nginx owns ports 80/443 and the certificate; the stack always published both and always ran its own HTTPS.
- **What:** `docker-compose.nginx.yml` (selected by `COMPOSE_FILE` in `.env`) publishes only `${WEB_BIND}:${HTTP_PORT}` (`validate_env.py` requires 127.0.0.1) and sets `CADDY_SCHEME=http`. `frontend/caddy/scheme/` holds what differs in Caddy. The scripts read the same `COMPOSE_FILE`; a rollback uses the overlay its release was deployed with. Standalone stays the default.
- **Trust:** Nginx reaches Caddy from the gateway of the `edge` network, so that network has a fixed address; Caddy and the backend trust only it.

## 2026-12-29 - Deployment lifecycle, backup and rollback (branch `feature/revclyra-production-deployment`)
- **One deployment procedure:** `scripts/deploy.sh`. `scripts/production/deploy.sh` now only calls it with `--no-pull --backup encrypted`; before, it had its own steps, no smoke test, and skipped the backup whenever the backend was down (also after a crash).
- **Defects fixed:** `scripts/production/backup.sh` was not executable (deployment and cron job failed); a release was recorded before the smoke test; `pg_restore --list` accepted a cut-off dump, so both backup scripts now read the whole dump; `git pull` could replace the script while Bash was reading it; retention could delete backups that recovery still needed.
- **New:** `scripts/rollback.sh`, `scripts/production/common.sh`, `scripts/production/release_state.py` (records in `.deploy/releases/`), `--commit <sha>`, exit statuses 0/1/20/21/22/64/75 (RUNBOOK.md, section 9), `docs/runbooks/JENKINS_DEPLOYMENT_CONTRACT.md`.
- **Backup names are unique:** they had one-second precision, so a second backup in the same second failed (found by CI on PR #5, whose runner is faster than the local machine). They now carry milliseconds and the process id.
- **GitHub ingestion switched off:** resuming or retrying a job now answers 409 like starting one; before, such a job stayed "running" without a crawler.
- **Verified:** full backend suite in the production image plus test dependencies: 4257 passed, 0 failed, 17 skipped, 2 xfailed. Rehearsal in a disposable nested Docker daemon with the real images, Caddy TLS, Squid and a stub AI provider: 13 scenarios (first deployment, update, same commit again, failed preflight, backup, build, health and smoke test, rollback, refusal after a migration, restore, concurrency, SIGTERM and SIGKILL), each with the expected exit status and release record. Backup and restore with writers stopped: 62 tables, 953 synthetic rows and the schema identical; RUNBOOK section 7 was run verbatim. With GitHub ingestion off: upload, worker processing and chat work.

## 2026-12-28 - Production image builds and Docker CI validation (branch `feature/revclyra-production-deployment`)
- **Image build:** `embedding_model_loader` imported `EmbeddingUnavailable` from `embedding_scheduler`, which pulls in the application, before that code is in the image. The class now lives in the loader (standard library only at import) and the scheduler imports it. The Dockerfile is unchanged.
- **Worker health check:** it accepted only a heartbeat from PID 1, but `tini` is PID 1 in the image, so every production worker was reported unhealthy. It now also accepts direct children of PID 1.
- **CI:** job `images` builds everything `docker-compose.prod.yml` builds (Bake), then runs `scripts/check_images.sh`. No push, no secrets; only `main` writes the layer cache.
- **Verified:** full backend suite inside the production image plus test dependencies: 4213 passed, 1 failed (the timing-sensitive test in KNOWN_ISSUES), 18 skipped, 2 xfailed. All five images built without cache; disposable stack: HTTPS, sign-in, upload, and the worker parsed and embedded a document; worker and backend health checks healthy; clean stops (exit 0).

## 2026-12-28 - Provider connectivity through the outbound proxy (branch `feature/revclyra-production-deployment`)
- **Cause:** since the backend's networks became internal (2026-12-10), the provider SDKs had no route or DNS, and `url_policy` refused every web fetch because its local lookup failed.
- **Fix:** `provider_clients` sends Groq, OpenRouter, vision, Gemini (gRPC) and Tavily through `OUTBOUND_HTTP_PROXY_URL` and refuses when it is required but missing; `url_policy` leaves unresolvable names to the proxy; Squid refuses the same address ranges as the app and unapproved names before any lookup; `preflight --check-providers` runs in all three deploy scripts; health checks report `provider_outage` separately from `unreachable`.
- **Tests:** full backend suite in Linux containers with the locked dependencies: 4203 passed, 18 skipped, 2 xfailed, 8 failed. Seven failures were parser-sandbox tests that cannot run on a Windows-mounted folder (they pass with the code copied into the container); the eighth, `test_ingestion_and_chat_reuse_the_same_pinned_profile_encoder[False]` (cold model load), fails the same way on `ae2a8fd`. Isolated Docker networks with the real Squid image and fake providers: `ae2a8fd` reached no provider; this version reached all, streaming included.

## 2026-12-26 - Phase 4: SAP BRIM answer-quality evaluation (uncommitted; figures provisional)
- **What:** 119-row evaluation dataset with gold passages (v3, draft), an evaluation runner with an independent claim judge, retrieval/claim/fact/T-code/behaviour metrics, the expert-review spreadsheet round trip, Operations card and Prometheus gauges for the latest run, a weekly-run procedure, and T-code guard measurements on real passages. Details: IMPLEMENTATION_MAP.md "SAP BRIM answer-quality evaluation, Phase 4".
- **Files (Phase 4):** `backend/evaluation/{brim_dataset.py, brim_eval.py, claim_judge.py, datasets/sap_brim_eval_v3.jsonl, golden/schema_v3.json, review/*, run_transaction_guard_eval.py, datasets/transaction_guard_regression_v1.jsonl}`, `backend/app/observability/evaluation_results.py`, `backend/app/services/sap_identifier_validator.py`, frontend `pages/admin/OperationsCard.tsx` (+ test, `testOperations.ts`) and `services/api.ts`, `DEPLOYMENT.md`, tests `test_brim_*`, `test_grounding_cited_passage_support.py`, `test_guard_regression_dataset.py`.
- **Baseline `p4-baseline` (pre-merge code, accepted, provisional):** unsupported statements 45.0 % of 1244 (cited 3.4 %, uncited 61.5 %); citation correctness 96.6 %; recall@5 52.9 %, @10 66.4 %, MRR 0.598; gold page reached the model 73 %; required facts 52.3 %; 4 forbidden claims; T-codes 19/23 kept, 2 false rejections, 5 trap/invented-identifier answers that did not correct the premise; unsupported-question pass 64 %; live checker agreement 57.5 %; latency p50 3.95 s, p95 10.38 s.
- **Merged code:** `p4-baseline-merged` is not a clean measurement (11 keyword-only searches); `p4-after-claim-check` stopped at 104/119 (Gemini daily quota): over its judged part, unsupported 38.0 % of 552, citation correctness 93.9 %, recall@10 66.0 %, facts 42.1 %, T-codes 11/23 kept, 1 false rejection. Not comparable run to run (provider mix, partial).
- **Task 7 decision (claim checker scores only the cited passages):** paired re-score of the same 71 answers / 551 statements with the old and new checker: agreement 59.5 % vs 59.5 %, false supported 38.0 % vs 38.0 %; 20 supported->partially_supported, 1 side flip (on a not-checkable statement). No improvement, so reverted; its two tests are `xfail(strict=True)` with the measured reason. Kept: runner warm-up refusal and per-record passages.
- **Guard (Task 8):** real passages: all 96 wrong statements removed; 5 of 45 correct statements with the code present removed (3 FARR_RAI_MON with only a contrast mention, correctly; 2 FPVA "create" where the passages say "run", left as is to avoid loosening the guard). Fixed a false acceptance ("Use transaction FPVA to execute dunning activities" was kept on FPVA's own entry). Regression set 46/37, 0 errors.
- **Final review (fresh reviewer) fixes:** (1) the Task 8 validator change had lowered two object-word thresholds when "activity" was in the object; the original rule is restored and "activity" (not after "mass") is now only an extra word that must be present, so the validator can only reject more than before Phase 4; (2) an answer is never judged by the provider that wrote it (Gemini-written answers go to a Groq judge, else unscored and counted as self-judged; 17 of 119 baseline answers were Gemini-written and Gemini-judged, so the baseline's claim figures carry that bias); (3) runs with more than 10 % unscored questions are not compared, and the Operations card shows "Questions judged X of Y"; (4) keyword-only searches are recorded per question, such runs are not compared, and the card and headline warn. Seven minor findings deferred (KNOWN_ISSUES).
- **Tests after the fixes (2026-12-26):** full backend suite 4137 passed, 25 skipped, 2 xfailed, 0 failed; ruff clean; `git diff --check` clean; frontend `tsc -b` OK, lint 0, build OK, `npm test` 764 passed, 1 failed (the same `pdfRendering.test.ts` 5 s timeout under ingestion load; passes alone).
- **Tests before the review fixes (2026-12-26):** full backend suite 4130 passed, 25 skipped, 2 xfailed, 0 failed (503 s); ruff F,E9 clean; `git diff --check` clean; frontend `tsc -b` OK, lint 0 findings, build OK; frontend `npm test`: 762 passed, 1 failed (`pdfRendering.test.ts` "opens a multi-page preview": 5 s timeout while an ingestion worker was embedding; passes alone, 14/14 with `OrgConsoleLayout.test.tsx`, which also timed out once). Operations live check on the staging backend: evaluation section shown to the admin, 403 for a regular user, `/metrics` 401 without the token and lists 9 `revclyra_eval_*` gauges.


- Resolved all 12 requested conflicts by retaining compatible upstream and local behavior: request deadlines with existing RFP modification routing; detached-stream deadline/resource-context propagation; LLM monitoring/circuit and continuation redaction; both monitoring and Operations admin panels; theme-token questionnaire styling with attachment evidence; provider/resource APIs plus Operations API; and the patched Pillow pin plus Prometheus client.
- Added no-op Alembic merge revision `0033_merge_main_staged` joining upstream `0032_merge_main_and_optimizer` with local `0030_ingestion_staged_embeddings`. The local revision is exactly 32 characters (the Alembic version column limit); the merge revision is shorter. No schema migration was run against production or staging.
- Engineering notes preserve both branch histories. Client PDFs and local documentation outputs remain unstaged.
- Verification: Python `compileall backend` and app/evaluation imports passed; `uv pip check` passed for 129 installed packages; Alembic `heads`/`history` reports one head; frontend TypeScript + production build passed; Vitest passed (86 files, 763 tests). Backend tests are blocked during fixture setup because the disposable `revclyra_emb_test` database has both `0030_ingestion_staged_embeddings` and `0033_merge_main_staged` rows in `alembic_version`. No cleanup or stamp was run after identifying this state.
- Not run: live Phase 4 evaluation against staging. No commit or push.

## 2026-12-22 - Committed merge conflict markers resolved (uncommitted)

- Resolved the 47 conflict hunks committed in merge `47c585d` (22 files) keeping both branches' features; see NEXT_SESSION for the per-file resolution.
- Added no-op Alembic merge revision `0031_merge_wallet_optimizer` joining `0028_message_tokens_charged` and `0030_token_optimizer` (two heads broke startup), with a single-head regression test.

## 2026-12-17 - Provider and per-key quota limits (uncommitted)

- Root cause of "not set" for Groq/Gemini/OpenRouter on the quota dashboard: no limits configured anywhere (`LLM_PROVIDER_LIMITS` absent from `.env`, no `llm_resource_settings` row), and the code could not tell "not configured" from "no limit" (both 0 -> frontend "not set"). No per-key limits existed; per-key use and remaining quota were not reported.
- Policy: three states per field (int > 0 = limited, `"unlimited"` (or 0) = explicitly no limit, absent = not configured), `key_limits` (env `LLM_KEY_LIMITS` + admin overrides) per key slot, field-level merge of admin over environment with `limit_sources`. Enforcement: `call_acquire`/`call_release` Lua scripts (and Python twins) take optional per-key counters/live set (`r:s:{slot}:...`) checked after the provider's; refusal reasons `key_*`; router tries the provider's next key after a key-limit refusal (`resource_manager.slot_refused`). Admin API: provider `limit_details`, `concurrency_remaining`; key `limits`/`usage`/`remaining`; settings `admin_overrides`, `limit_sources`, `key_slots`. Frontend: "Not configured" / "Unlimited" / value with source, per-key quota table, editable key limits (empty = inherit environment).

## 2026-12-17 - Token optimization engine (uncommitted)

- Centralized optimizer before the LLM router (Scholar, Sprint, general): rule-based complexity classes with token budgets (SIMPLE/MEDIUM/COMPLEX), adaptive allocation, context-window cap with output reserve, latest-N history with duplicate removal, relevance-selected summary lines (stored rolling summary reused, no extra LLM call), recalled-memory selection, RAG top-k with relevance threshold, aspect coverage, near-duplicate removal and validated extractive compression, system prompt exact-duplicate removal; modes on/shadow/off with rollout percent; any error or no gain sends the original prompt.
- Provider-aware token counting (tiktoken exact/approximate + calibration, labelled heuristic fallback); estimated vs actual kept apart; streamed answers now record provider-reported usage; provider cached tokens recorded.
- Persistent analytics (`token_optimization_events`, `llm_usage_events.optimization_id/cached_tokens`), admin API and "Token Optimizer" admin page (overall, components, provider/model/key, users, latest requests, settings).

## 2026-12-15 - Local Docker full stack overlay (uncommitted)

## 2026-12-17 - Multi-user LLM resource management (uncommitted)

- Shared, atomic capacity management for LLM calls (Redis Lua; in-process fallback): per-user daily/monthly token budgets and concurrency, global concurrency, provider concurrency with per-user fair share, per-quota-group requests/tokens per minute and tokens per day, lease expiry for crashed workers.
- Fair wait queue when every provider is only temporarily out of capacity; no fabricated answers; exhaustion reasons recorded.
- Persistent usage history (`llm_usage_events`, idempotent batch inserts) and resource events; restart-safe user counters (reseeded from history).
- Shared cooldowns, exponential backoff with jitter, per-request provider skip after provider-wide transient failures.
- `LLM_ROUTING_STRATEGY=scored` (configurable weights) and admin provider/model priorities and provider enable/disable.
- Admin page "LLM resources & quotas" (providers, keys by ordinal, quota windows, routing, users, controls, per-user limits); user queue API.
- Finalization: Redis required for the limits in production (`LLM_RESOURCE_REQUIRE_REDIS`, auto): no per-process fallback, new answers refused with 503 while Redis is down, readiness reports it, automatic recovery; user attribution in RAG and document-discovery streams (`scope_bound`); durable Redis queue (leases, exactly-once claim, recovery of a stopped worker's waiting answers with immediate reservation release, worker registry); fix: queue entries orphaned by an expiry purge could block the head of the queue; chat queue status (position, estimated wait, cancel/dismiss, auto-refresh).

## 2026-12-16 - LLM usage metrics completeness (uncommitted)

- Continuations, fast Groq classifiers, query rewriter and image vision calls now record success/failure, latency and provider tokens in `llm_metrics` (previously missing).
- Streamed fallback answers in `_stream_configured` are attributed to the answering model (were "unknown").
- `/api/admin/llm/providers/metrics` returns `counting_since`; the LLM providers panel states since when usage is counted and that in-memory counts reset on restart/reload.

## 2026-12-16 - GitHub knowledge ingestion (uncommitted)

- Admin page "GitHub Knowledge Ingestion" with repository list/upload/validate, crawl limits, START/PAUSE/RESUME/STOP/RETRY FAILED, live progress counters, discovered links, history, logs and ingested resources.
- Recursive crawler: repositories -> branches -> files -> links in Markdown/HTML/PDF/DOCX -> linked branches/repositories and approved external pages; visited registry per job; depth, URL, file-size, branch and linked-repository limits; robots.txt; SSRF-guarded outbound HTTP; rate-limit aware; persistent queue with leases and retries.
- Migrations 0027 (github_repositories, github_crawl_settings, github_ingestion_jobs, discovered_links, github_documents, ingestion_relationships, github_ingestion_logs) and 0028 (`citations.source_url`, admin-only).
- `SafeHttpError` now carries `status_code` and rate-limit headers (message unchanged).

## 2026-12-16 - LLM provider monitoring, circuit breaker and smart routing (uncommitted)

- Circuit breaker per provider (CLOSED/OPEN/HALF_OPEN, single probe via `SET NX` lease, client errors ignored, one 404 model does not open the provider); state shared through Redis when `REDIS_URL` is set.
- Usage and estimated cost per provider/model (provider-reported tokens when present, otherwise estimated and flagged; unpriced = unknown, never $0); daily/monthly budgets keep only zero-cost models eligible.
- `LLM_ROUTING_STRATEGY` (`priority` default, `adaptive` demotes unhealthy models/providers, never promotes for speed); `LLM_REQUIRE_FREE_MODELS`.
- Background unbilled health checks; admin API `/api/admin/llm/providers/health|metrics`, `/circuit-breakers`, audited resets; System page "LLM providers" panel.
- Preflight warns about an invalid strategy, invalid pricing JSON, a budget without pricing, and free-only with no zero-cost model.

## 2026-12-16 - Provider fallback verification + preflight eligible-model warning (uncommitted)

- Live verification of Groq -> Gemini -> OpenRouter fallback (see NEXT_SESSION). No routing change.
- `preflight.check_settings` warns when an allowed provider has a key but no eligible model (only `:free` models with `LLM_ALLOW_FREE_TIER=False`).


- `docker-compose.local.yml`: laptop overlay on the production stack (own project/images/subnet, development env, HTTP on 127.0.0.1:8080, postgres on 127.0.0.1:5435, egress through Squid, minilm by default).
- `docker/local/Caddyfile`: plain-HTTP variant of `frontend/Caddyfile` with identical routes.
- `SETUP.md` Â§14.1 runbook; `backend/tests/test_local_docker_stack.py`.
## 2026-12-23 - Merge feature/ki-rfp-improvements into main (local, uncommitted)

- Replayed `ee65a5c` onto `main` against its true base `8379337` (main already held rebased copies of the earlier feature commits).
- Removed a duplicate `def status()` that Git's auto-merge produced in `rag_stages/cross_encoder.py`.
- Added no-op Alembic merge revision `0029_merge_discovery_and_tokens` joining the knowledge-discovery and token-wallet heads; test `test_migration_graph_has_a_single_head`.
- Excluded the accidental `messages_diff.txt` dump. Details and verification in `NEXT_SESSION.md`.

## 2026-12-25 - Production readiness Phase 3: monitoring and observability (uncommitted)

- **What it adds (owner-approved option (c)):** Prometheus metrics at `GET /metrics` (token-protected) and an **Operations** card at the top of the admin System page, fed by `GET /api/admin/operations`; JSON logs with request and trace ids (`LOG_FORMAT=json`); an `X-Request-ID` header on every response; Prometheus alert rules that mirror the card's checks. Design `docs/superpowers/specs/2026-12-25-phase3-observability-design.md`, plan `docs/superpowers/plans/2026-12-25-phase3-observability.md`.
- **What an administrator can see:** questions in progress, waiting and answered (15 min, 60 min, since start, by outcome); retrieval time p50/p95; per provider: calls, failures, failure share, p95 time, last error type, cooling down; ingestion tasks by status, the oldest waiting task, live workers, chunks per minute; degraded (keyword-only), unanswered and failed shares; process CPU and memory, memory against the limit; the last 10 server errors with request ids; the active alerts.
- **Checks (same names, thresholds and minimum volumes on the card and in `docker/monitoring/alerts.yml`):** every provider call failing (critical); one provider failing more than 50% of at least 5 calls; degraded answers over 10% of at least 5; unanswered questions over 10% of at least 5 (critical); questions that failed with an error over 10% of at least 5 (critical); HTTP 5xx over 5% of at least 20 requests; retrieval p95 over 2 s; ingestion stuck (waiting tasks in a running job, no live worker); oldest waiting task over 30 minutes; memory over 85%; 3 or more question-embedding timeouts. Prometheus also has `RevClyraBackendDown`.
- **Privacy:** metric labels come only from fixed sets or configured names (provider, model, stage, route template, outcome, error type), route templates never paths; JSON lines pass the existing privacy filter first.
- **Fixed from the live check:** (1) health probes and metric scrapes (`/health`, `/health/ready`, `/metrics`) are no longer counted as HTTP requests (`request_context.py`, `UNMEASURED_ROUTES`): readiness answers 503 while the models load, which counted 9 of 20 requests as server errors after a start and fired the 5xx alert; (2) the chat log line names the user by the first 8 characters of the id, like the chat id, instead of the full id (`api/messages.py::_log_prompt`). Both were reproduced by tests first (`test_probe_and_scrape_requests_are_not_counted`, `test_question_log_lines_name_the_user_by_a_short_prefix`).
- **Fixed from the final review (fresh reviewer: 0 Critical, 2 Important, 13 Minor; each fix reproduced by a test first):** (1) memory is the container's working set, usage minus the reclaimable file cache (`memory.stat` `inactive_file`, cgroup v1 `total_inactive_file`; never below 0; raw usage when `memory.stat` cannot be read), so the 85% check no longer creeps up in a long-running container (`collectors.py::container_memory`); (2) a streamed answer that fails (the path the web app uses for every question) now counts as an `error` outcome and appears under Recent errors with its route template and request id (`api/messages.py`, both stream exception branches; `request_context.current_route()`), with a new snapshot section `failed` and a new critical check `RevClyraFailedAnswersHigh` (over 10% of at least 5 questions in 15 minutes) on the card and in `alerts.yml`, which now has 12 rules; (3) the sign-in line (`api/auth.py`) and the rate-limit warning (`main.py::_logged_identity`) name a signed-in user by an 8-character prefix instead of the full id; `audit_log.record` still keeps who signed in. Deferred minor findings: KNOWN_ISSUES OBS-001.
- **Files:** new `backend/app/observability/` (`recent.py`, `metrics.py`, `request_context.py`, `collectors.py`, `operations.py`), `backend/app/api/metrics.py`, `docker/monitoring/alerts.yml` and `prometheus.yml`, `frontend/src/pages/admin/OperationsCard.tsx` and `testOperations.ts`; changed `main.py`, `config.py`, `logging_config.py`, `api/admin.py`, `api/auth.py` (sign-in log line), `api/messages.py`, `api/rag.py`, `services/llm_service.py`, `rag_service.py`, `retrieval_service.py`, `embedding_scheduler.py`, `scripts/production/validate_env.py`, `.env.example`, `backend/requirements.txt` and `requirements.lock` (`prometheus-client==0.27.0`, hash-pinned), `docker-compose.prod.yml` (`LOG_FORMAT: "json"` for the backend and the ingestion worker), `DEPLOYMENT.md` ("Operations page, Prometheus and logs", go-live line), `frontend/src/services/api.ts`, `AdminTile.tsx` (`emptyText`), `AdminSystemPage.tsx`.
- **Configuration:** `METRICS_TOKEN` (empty turns `/metrics` off; otherwise at least 32 characters and not reused, or the backend and `validate_env.py` refuse it), `LOG_FORMAT=text|json` (default `text`, output unchanged).
- **Tests:** 128 new backend tests (`test_observability_metrics.py` 38, `_requests.py` 22, `_hooks.py` 14, `_endpoint.py` 24, `_operations.py` 20, `_alert_rules.py` 7; `test_logging_privacy.py` +3), each group seen failing first; frontend `OperationsCard.test.tsx` 15 and 1 in `AdminSystemPage.test.tsx`. Full backend suite on the final code (after the review fixes): 3,262 passed, 18 skipped; the one known failure, `test_curated_quality_evidence_files_are_available` (two private PDFs absent from `knowledge_base/documents`), was deselected in that gate run and, run alone, fails for that reason only. Before the review fixes: 3,252 passed; before the two live-check fixes: 3,248 passed, the same failure, 18 skipped. Frontend: 569 passed (80 files); `tsc -b`, `vite build` and ruff F/E9 pass; oxlint 0 findings; `git diff --check` clean.
- **Live check (staging copy `revclyra_emb_staging_1225`, never the live database; port 8010; `LOG_FORMAT=json`; a throwaway `METRICS_TOKEN` in the process environment only; real BGE-M3 and Groq):** `/metrics` 401 without or with a wrong token (`WWW-Authenticate: Bearer`), 200 with it (36 families). Three Scholar questions as the staging user: 200 in 2.8-4.3 s; `revclyra_questions_total` 0 -> 3 (2 verified, 1 unverified), retrieval-stage histogram 0 -> 3. `/api/admin/operations`: 200 for the admin, 403 for the user; questions 3, retrieval p50 214 ms / p95 338 ms, groq 13 calls with 7 `rate_limited` failures (answers came from fallback models), OpenRouter paused, ingestion available with 0 live workers and 14 queued tasks of the paused job, memory ratio 0.94 (host memory: no container limit on Windows); alerts `RevClyraLLMProviderFailing` and `RevClyraMemoryHigh`, both real conditions. JSON log: 85 JSON lines, 52 with `request_id` and `trace_id`, 64 carrying the three response ids. The question texts were in none of the scrape, the snapshot or the log; the user id was in neither after fix (2) (before it, in the 3 chat lines).
- **Streaming live check after the review fixes (same staging copy, port 8010, `LOG_FORMAT=json`):** one Scholar and one Sprint question through `/api/chats/{chat_id}/messages/stream`, the endpoint the web app uses: both 200 (3.5 s and 2.4 s), events `stream`, `user_message`, `usage`, `status`, `token`, `done`; `revclyra_questions_total` counted `chat_stream`/`scholar`/`partial` and `chat_stream`/`sprint`/`unverified` (0 -> 1 each); unhandled errors stayed 0; the snapshot's `failed` section read 0 (share 0.0); the only alert was `RevClyraMemoryHigh` (host memory 0.97, no container limit); 39 of the 46 log lines were JSON and 18 carried the streams' request ids (9 also a trace id); no question text or user id in the scrape, the snapshot or the log.
- **Browser check (Vite proxying to that backend, staging admin):** the card renders first, above System configuration, with the real figures; Refresh fetched again and moved "Updated"; the automatic refresh came 30 s after mount (28 s after the manual one); a refresh answered 500 kept all six tiles under "Could not refresh: Simulated failure"; at 420 px the tiles form two columns. Development mode fetched twice on mount (React StrictMode).
- **Not executed:** `promtool check rules` (no promtool or Prometheus image here); a Prometheus server, Alertmanager or any alert delivery; a failing stream on a running backend (the failure path is tested with stubs only); the new code in the Docker/Linux image (the cgroup memory path is unit-tested only); production `METRICS_TOKEN`. Open items: KNOWN_ISSUES OBS-001.

## 2026-12-25 - Repeated questions notice a re-processed document (fix, owner-approved)

- **Bug (found in the staging validation below):** `RetrievalService.hybrid_search` and `batch_hybrid_search` (the chat aspect searches) answered a repeated identical query from `_query_result_cache` before `_get_cache()`, which is where chunks changed by another process are noticed. With the external worker, repeated questions kept citing a re-processed document's deleted chunks until some new question arrived.
- **Fix:** `retrieval_service.py::_revalidate_index` runs the throttled `_get_cache()` check before the result-cache lookup in both functions. No database query inside `CACHE_VALIDATION_INTERVAL_SECONDS` (30 s); nothing is built while no index is installed; when the corpus changed it schedules the same background refresh a new question would, and the refresh clears the result cache.
- **Tests (`backend/tests/test_ingestion_queue.py`):** `test_a_repeated_question_gets_the_new_chunks_after_the_worker_replaced_a_document` and `test_repeated_aspect_searches_get_the_new_chunks_after_the_worker_replaced_a_document` failed before the fix (they returned the deleted chunk `c0`) and pass with it; checked again by disabling the fix in a backed-up copy (both failed, file restored byte-identical). Guard `test_a_repeated_question_inside_the_validation_interval_does_not_query_the_database` (passes before and after). Retrieval/cache files: 156 passed, 1 skipped. Full backend suite: 3,134 passed, 1 failed (the known missing private PDFs, `test_curated_quality_evidence_files_are_available`), 18 skipped. Ruff F/E9 and `git diff --check` clean.
- **Live check (staging copy, external worker, real index):** a question was cached, STG-B (93 chunks) was re-processed by a separate worker (promoted 06:02:24 UTC, all 93 vectors reused), and only that same question was repeated every 5 s. It returned the new chunk ids at 06:02:47 (23 s, no other question sent); the 5 old ids no longer exist in the database; 93 chunks, 93 vectors, 0 duplicates. Before the fix the same scenario stayed stale for 60+ s and needed a new question.

## 2026-12-25 - Phase 2 staging validation (no application code changed)

- **Setup:** staging database `revclyra_emb_staging_1225`, created as a `TEMPLATE` copy of the live `revclyra_emb_eval_test` (81 MB, left in place), documents copied to the session scratchpad. Backends and workers ran through a launcher that asserts the live database name and swaps only the database name; knowledge monitor and web fallback off. Excerpts registered like a disk scan: STG-A (60 pages, 164 chunks), STG-B (40 pages, 93 chunks), STG-C (40 pages, 124 chunks). Staging-only admin/user accounts; their tokens were deleted afterwards.
- **Step 1, migration and startup (live):** the live database was already at `0030` (applied on 12-24 by the test incident in KNOWN_ISSUES). Backend on the live database, external worker mode: `/health/ready` ready in 108 s with database, schema, embedding models and retrieval index all true; log "Database schema is at the latest migration". Live snapshot (row counts and md5 fingerprints of documents, chunk ids, vectors, tasks, users) identical before and after.
- **Steps 2-4, checkpoints, heartbeats and takeover (A, defaults: lease 600 s, stopped-worker 120 s):** worker killed after 2 of 3 BGE-M3 batches (128 vectors saved in `ingestion_staged_embeddings`, heartbeat every ~10 s, last at the kill). A second worker took the task over 133 s after the kill ("taken over from a stopped worker", attempt 2), logged "128 saved earlier, 0 reused, 36 to make" (`INGESTION_PERF` generated 36, reused 128) and finished 95 s later: 164 chunks, 164 BGE-M3 vectors (1024 dims), 0 duplicate (chunk, key) pairs table-wide, 0 staged rows left. Without Phase 2 (calculated, not measured): lease expiry ~600 s, then all 164 vectors again (~210 s).
- **Lease expiry (B, stopped-worker check off, lease 90 s):** killed with 64 vectors saved; the second worker did not take over early and took over 5 s after the lease ran out; "64 saved earlier, 0 reused, 29 to make"; done 137 s after the kill; 93/93, 0 duplicates.
- **Step 6, searchable during recovery (C):** completed 175-page "Check management" document (563 chunks) re-queued with force and the worker killed right after page reading (563 staged chunks). During the interruption the targeted searches returned the same chunk ids and the chunk fingerprint was unchanged (document status "processing" but searchable). A second worker took over (~124 s) and reused all 563 vectors from the live version ("0 saved earlier, 563 reused, 0 to make"; generated 0, promotion 3.6 s total). Final 563/563/563, 0 orphan vectors. Finding: repeated identical questions kept returning the old (deleted) chunk ids until a new query triggered the index refresh; fixed the same day (entry above).
- **Step 5, keyword-only fallback:** (a) model unresponsive (`EMBEDDING_QUERY_TIMEOUT_SECONDS=0.001`): readiness still "ready"; 4 of 5 real chat answers carried the notice in the response and in the saved message, the regular user never received `retrieval_mode`, admin counter `EmbeddingTimeout: 10`; the 5th question was never searched (Groq rate-limited the intent check and the rule-based router called it out of domain), so no notice was correct. (b) model files missing (empty `HF_HOME`, offline): `/health` 200, `/health/ready` not ready (`embedding_models: false`); 3 of 3 JSON answers and 2 of 2 streamed answers (the endpoint the web app uses) carried the notice in the stream and the saved message, no `retrieval_mode` in the stream; counter `RuntimeError: 9`.
- **Step 8, latency (staging backend, real Groq answers, laptop with 16 GB):**

  | Condition | Search only (12 queries, no LLM) | Chat (JSON, real LLM) | Retrieval in chat |
  |---|---|---|---|
  | Idle | p50 502 ms, p95 566 ms | n=5 p50 3,985 ms, max 8,710 ms | 252-502 ms |
  | BGE-M3 ingestion in the same process (embedded) | p50 1,811 ms, p95 2,129 ms | n=5 p50 4,175 ms, max 5,588 ms | 659-1,528 ms |
  | Model unresponsive (keyword only) | not run | n=5 p50 4,681 ms, max 5,895 ms | 541-580 ms (0.5 s pause + one retry) |
  | Model files missing (keyword only) | not run | n=3 p50 3,546 ms; stream first event 231-252 ms | 22-58 ms |

  Chat under an **external** BGE-M3 worker was not measured: free RAM was 0.4-0.9 GB and commit headroom 1.3 GB with the staging backend, the owner's own backend and the IDE running, so a second ~2 GB model process was not started.
- **Ingestion performance:** page reading 60 pages ~18 s, 40 pages ~11-15 s, 175 pages ~5 s (MiniLM vectors from the cache). BGE-M3 82 s per 64-chunk batch warm in an external worker (0.78 chunks/s), 0.70 chunks/s including the model load; embedded with a chat burst 96 s for the first 64, 60 s for the next 60 (124 in 158 s, `embedding_lock_wait_s` 7). Peak RSS 1.8-2.0 GB (external worker), 2.25 GB (embedded API process).
- **Step 7, job `cb32f95f` (read-only):** tasks `b88f5598` (Debt collection, 194 pages, 640 staged, "0 of 640") and `f01d3659` (FKKINVDOC, 191 pages, 470 staged, "320 of 470") belonged to worker `Vamshi:29416:82713a` (embedded), last heartbeat 12-24 12:45:56 UTC, leases expired 12:53/12:55; attempts 1 of 3, page reading finished, 0 saved vectors (pre-0030). On the staging copy the first reaper returned both to the queue with their staged chunks and attempts kept, documents back to pending, job still paused. Resuming will make 1,110 BGE-M3 vectors (~19-24 min at 0.78-1.0 chunks/s, calculated).
- **Live database changes during the session, not made by this validation:** through the owner's backend on port 8000 (the only process connected to the live database) the job was resumed at 05:39:15 UTC (the reaper returned the two tasks: queued, "Paused after page 194/191", attempts 1, staged chunks kept, documents pending) and paused again at 05:40:35 UTC; no worker was running, so nothing was processed. 13 chats with 62 messages were deleted. Users, documents, chunks and vectors are unchanged.
- **Not executed:** graceful worker stop (the worker handles only SIGINT/SIGTERM; not reproducible on Windows); resuming the live job (not allowed); external-worker chat latency (memory, above); Docker/Linux runs of Phase 2.

## 2026-12-25 - Client documentation PDFs generated

- Created `client_documentation/RevClyra_Complete_Project_Documentation.pdf` (24 pages), `RevClyra_Technical_Architecture.pdf` (8 pages), and `RevClyra_Client_Presentation_Guide.pdf` (7 pages) from the inspected working-tree source and engineering notes.
- Covers implemented/partial/unverified capabilities, architecture, RAG, PostgreSQL/pgvector schema, ingestion and worker recovery, security boundaries, deployment, recorded performance/test evidence, limitations, roadmap, demo script, 30 client Q&A and glossary. Vector diagrams include high-level system, RAG, ingestion, chat request, worker, simplified entity relationships and production Compose topology.
- Validation: all PDFs opened and text-extracted with PyMuPDF; page counts, non-empty page content, missing glyphs, text bounds and all seven architecture diagram labels checked; cover, contents, representative tables/diagrams and final pages rendered and visually inspected. PDF generation script is `scripts/documentation/build_client_docs.py`. No application tests run and no application source, DB or migration changed.
- Evidence caveat: the snapshot includes uncommitted Phase 2 behavior. Latest recorded backend run remains 3,131 passed, one known missing-private-PDF failure, 18 skipped; not rerun here. The latest handover states Phase 2 live BGE/outage behavior and eval DB migration 0030 were not verified.

## 2026-12-24 - Production readiness Phase 2: ingestion reliability (uncommitted)

Approved by the owner after the Phase 0/1 database validation. Phases 3-5 were not started.

**Saved BGE-M3 vectors (`ingestion/executor.py`, migration `0030_ingestion_staged_embeddings`)**
- New table `ingestion_staged_embeddings` (model `IngestionStagedEmbedding`): one row per staged chunk and profile, with the same profile columns and CHECKs as `chunk_embeddings`; `ON DELETE CASCADE` from `ingestion_staged_chunks` and `ingestion_tasks`, so discard, cancel, final failure and the size-change restart remove them with the staged chunks. Additive and idempotent; no existing table changes.
- `_promote` no longer holds the candidate-profile vectors in memory until the final transaction. `_build_staged_profile_vectors` saves every batch (`EMBED_BATCH_SIZE`, 64) with `_commit` as it is made, so a pause, a crash, a lost lease or a retry keeps the finished batches; the resumed task embeds only the missing chunks.
- Vectors of unchanged text are copied from the document's current version (same profile key, model, revision, version, dimensions and preprocessing, same chunk text) instead of being made again; reprocessing an unchanged file makes no BGE-M3 vectors at all.
- Saved vectors of another profile or revision are deleted, never stored. The final transaction copies the saved vectors to `chunk_embeddings` with `INSERT ... SELECT` and refuses to promote unless every chunk has one (`Search vector verification failed`). `build_active_profile_rows` must return one row per chunk of its batch (checked).
- `INGESTION_PERF` gains `profile_embeddings_reused` (saved earlier or copied).
- Before: the FKKINVDOC task of job `cb32f95f` reached "Creating search vectors 320 of 470" and lost all 320 when its worker stopped. Those vectors were never saved, so that document still restarts its BGE-M3 step from 0 once; later interruptions keep their progress.

**Stopped workers (`ingestion/task_queue.py`, `config.py`)**
- New `INGESTION_DEAD_WORKER_SECONDS` (default 120, minimum 30, 0 turns it off). A running task whose worker has a heartbeat row older than that is taken over without waiting for the 600 s lease (workers beat every 10 s from their own thread). A task with no heartbeat row (inline runs) still waits for the lease. The takeover counts as an attempt, as a lease expiry did, so `WORKER_LOST` still ends a document that kills its worker every time; a worker that was only slow loses the task at its next write (`lock_owned`).
- `_reap_orphans` (paused or cancelled jobs) uses the same rule and now gives a paused task's document back its status before the run (it stayed "processing"; a reprocessed document reads "Indexed (re-processing paused)").
- `pause_job`, `resume_job` and `cancel_job` reap immediately, so a dead worker's task no longer shows "running" until some worker claims.

**Keyword-only chat when the embedding model fails (`api/messages.py`, `api/rag.py`, new `services/retrieval_notice.py`)**
- Every chat entry point (chat SSE and JSON, `/api/rag/query`, `/api/rag/query/stream`) now searches inside `lexical_fallback_on_embedding_error`; streams use the new per-step wrapper `retrieval_service.with_lexical_fallback` (a value set once is lost between StreamingResponse steps). Before, only RFP generation did, and a chat question failed outright while the model was down.
- `label_degraded_result` marks an answer whose evidence came from keyword search: the note "_Semantic search was unavailable for this answer, so its sources were found by keyword search only and related passages may be missing. Ask again later for a full search._" is appended (saved with the message, translated with the answer), `verified` becomes `partial`, and admins get `retrieval_mode` (mode, counts, failure types; not in the public allowlist; added to `RAGQueryResponse`). Fixed texts (`UNAVAILABLE_RESPONSE`, `ALL_METHODS_UNAVAILABLE_RESPONSE`), refusals and errors get no note.
- Keyword-only search results are not cached (already true on both search paths; covered by `test_audit_access`). The admin "Lexical-only fallbacks" counter now counts chat fallbacks too.

**Tests**
- `test_ingestion_queue.py`: saved batch survives a failed batch and the retry embeds only the rest; unchanged text reuses vectors (and an added page embeds only its chunk); another profile revision is never reused (saved or live); cancelling removes saved vectors; pause test now checks the resume embeds only the missing chunks; the three stubbed builders return real-shaped rows (an empty list is no longer a valid result). Stopped workers: takeover before the lease ends, no takeover without a heartbeat row, rule off at 0, pause returns a dead worker's reprocess and keeps the document searchable, reaper restores a new document's status, resume and cancel settle dead tasks at once.
- New `test_degraded_retrieval_label.py` (12): all four chat entry points with a failing model, unchanged answers with a working model, label rules, public payload, and the scope across stream steps run in different contexts.
- Checked to fail without the change: disabling saved/reused vectors failed 3 tests; dropping the revision check failed the revision test; the stopped-worker tests failed before the fix (6); disabling the label failed 8 and disabling the stream scope 3.
- Results: full backend suite against `revclyra_emb_test` on the final code: **3,131 passed, 1 failed, 18 skipped** (the one failure is the known missing-PDF `test_curated_quality_evidence_files_are_available`; after Phase 1: 3,109 passed). An earlier full run also failed `test_postgres_migration::test_embedding_columns_are_pgvector_384`, which lists every embedding column; it now includes `ingestion_staged_embeddings` (unsized, like `chunk_embeddings`). Ruff F/E9 and `git diff --check` clean. Frontend not run (no frontend change).

## 2026-12-24 - Production readiness Phase 0 and Phase 1 (uncommitted)

Implements Phase 0 (environment) and Phase 1 (critical security and reliability) of the 2026-12-24 architecture audit. Phases 2-5 were not started; they wait for the owner's approval.

**Phase 0 - environment**
- Production refuses a static admin key. `config.security_settings_errors` (when `ENVIRONMENT=production`) and `scripts/production/validate_env.py` reject any non-empty `ADMIN_API_KEY`: `X-Admin-Key` acts as an admin without a user, a session or MFA. Nothing in compose, scripts or the frontend sends it in production. `scripts/staging/init-env.sh` no longer generates one; staging runs `docker-compose.prod.yml` with `ENVIRONMENT=production`. Development and staging settings objects still accept a strong key.
- Laptop `.env`: `INGESTION_WORKER_MODE=external` and `INGESTION_MAX_CONCURRENCY=1` were appended (no other line changed, values not printed). The API no longer runs ingestion; run it with `.venv\Scripts\python.exe -m backend.app.ingestion.worker`.
- Measured on the i5-11320H (4 cores, 16 GB, 4.5 GB free), 90 s runs, synthetic chunks of about 2,300 characters, 16 per bulk batch:
  - chat query embedding alone: p50 284 ms, p95 373 ms (2 threads); 168/173 ms (4 threads).
  - same process with BGE-M3 ingestion running, old settings (slice 4): p50 7,738 ms, p95 8,352 ms; ingestion 0.50 chunks/s.
  - same process, new profile slice 1: p50 2,153 ms, p95 2,250 ms; ingestion 0.35 chunks/s.
  - external worker (separate process, 2 threads, slice 1) beside the API: p50 242 ms, p95 307 ms; worker 0.37 chunks/s.
  - each process holds about 1.9 GB RSS with BGE-M3 loaded.
- LLM providers: OpenRouter has no usable model here (only `:free` models are configured and `LLM_ALLOW_FREE_TIER=False`); Groq `gpt-oss-120b` returned 429 during the live check. Only Groq and Gemini can answer.
- The Windows host has no parser sandbox (`PARSER_PROCESS_ISOLATION=False`); the backend binds 127.0.0.1. Keep untrusted users off it.

**Phase 1 - fixes**
1. Gemini prompt privacy: the length continuation sent the raw prompt, so a truncated Gemini answer leaked what the first request had redacted. It now gets `safe_prompt`, and every continuation (Groq, Gemini, OpenRouter) goes through `LLMService._prepare_continuation`, which redacts again and writes an `llm_egress` audit row with `continuation: true`. Gemini continuation errors log the exception type only.
2. Chat request deadline: `llm_service.request_deadline_scope()` opens `LLM_REQUEST_DEADLINE_SECONDS` (120 s, already documented as the whole-request budget) unless one is active. It wraps the JSON chat endpoint and, through `detached(..., deadline_seconds=...)`, both chat SSE streams (the producer thread runs every step in one context; a probe showed a deadline set inside a Starlette stream generator is lost after the first step). Sprint/general streams no longer open a fresh budget inside a request. Continuation timeouts use `_request_timeout(45)`. Once the deadline has passed, `_rotate_keys` returns no answer and `_stream_with_keys` raises `LLMStreamInterrupted("deadline")` instead of letting `RequestDeadlineExceeded` escape. The answer slot is released by the existing `detached` finally.
3. `POST /api/admin/documents/ingest` now queues through `document_processing_service.start_processing` and answers 202 with `status`, `message`, `job_id`, `queued`; it no longer runs `ingest.run_ingestion` inside the request.
4. Edited files: the disk scan used to set a changed completed document to `pending` with the new hash, so the queue recorded `previous_status="pending"` and a failed re-process deleted the good chunks. Now the scan changes only the stage; `select_target_documents` detects the change, keeps the old hash for a completed document, and `_promote` records the processed hash in the promote transaction. A failed replacement keeps the old chunks and the old hash, so the edit is found again next run. The executor's resume path no longer overwrites the hash early, and the metadata cache key uses the processed hash.
5. `/api/rag/query` gave regular users `source_type`, `grounding_score`, `verification_status` and `external_search_used`. They now get the public done-event contract (neutral legacy keys; `verification_status` only when unavailable). Admins unchanged. Also fixed `_build_citations`: an encoding slip had turned `replace("\ufffd", "-")` into `replace(" ", "-")`, hyphenating every space in repository and web snippets.
6. `EMBEDDING_PROFILE_BULK_SLICE` (default 1) for BGE-M3 profile schedulers; MiniLM keeps `EMBEDDING_BULK_SLICE`. The base index no longer loads the 384-d MiniLM vectors unless MiniLM is the dense profile on the memory backend; switching back to MiniLM forces a rebuild with vectors (`_cache_holds_vectors`).
7. `_get_profile_cache`: an out-of-date profile matrix keeps serving and `schedule_index_refresh()` rebuilds it in the background; a cold build runs once under `_profile_build_lock` (`_build_profile_cache`); a matrix built for another dense backend is never served.

Tests added: `test_chat_request_deadline.py` (6), `test_llm_egress_controls.py` (+4), `test_security.py` (+2 incl. production admin key), `test_deploy_ready.py` (+2), `test_embedding_production_hardening.py` (+2), `test_ingestion_queue.py` (+7: edited files x2 [DB], base vectors x2, profile matrix x3), `test_answer_endpoint_consistency.py` (+1 [DB]); updated `test_sap_restriction.py`, the admin-key ingest test and `test_embedding_profiles.py` (profile matrix now rebuilt in the background). Full backend suite with the database: 3,109 passed, 1 failed (known missing PDFs), 18 skipped.

## 2026-12-24 - Ingestion: live progress and timing for the search-vector step (uncommitted)

- Live check of a 16-PDF upload (about 2,400 pages) on this laptop (i5-11320H, 4 cores): each document read and split its pages in about 1-4 minutes, then spent about 15 minutes in `_promote` building BGE-M3 search vectors (about 1 chunk/s at the embedded worker's 2 PyTorch threads, shared by both slots through `EMBED_LOCK`; matches the 0.77 docs/s in `docs/EMBEDDING_RUNTIME_BENCHMARKS.md`). Not a fault, but during that step the stage kept reading "Processed pages N of N", and `INGESTION_PERF` left the step out because `_promote` ran after `bind_tracker` exited (its `embedding_s` of 45 s was only the staging pass; `total_s` 1,139 s).
- `executor._promote`: commits `task.stage`/`document.stage` = "Creating search vectors X of N" before every batch of `EMBED_BATCH_SIZE` (64). `_run_task` now runs `_promote` inside `bind_tracker(tracker)`.
- `perf.IngestionPerfTracker`: new `profile_embedding_s`, `profile_embedding_lock_wait_s`, `profile_embeddings_generated` and `profile_embeddings_per_sec`; the BGE-M3 step records there, so `embedding_s`/`embeddings_per_sec` keep meaning the staging pass. `db_insert_commit_s` now includes the final store.
- Tests: `test_ingestion_queue.py` `test_search_vector_step_reports_live_progress`, `test_search_vector_step_is_counted_in_the_timing_record` (failed first, then passed). Ingestion/embedding files 186 passed, 4 skipped; ruff F,E9 clean; `git diff --check` clean. Full backend suite: 3,082 passed, 18 skipped, 1 failed: `test_curated_quality_evidence_files_are_available`, because `BRIM_AC240_EN_Col16.pdf` and `SAP BRIM Press Book 2nd Edition - Expertsoft.pdf` are no longer in `knowledge_base/documents` or the `documents` table (removed before 2026-12-24; no deletion in that day's logs; not restored).
- Pause/cancel/shutdown during the search-vector step: `_promote` calls `_checkpoint(ctx)` before every batch after the first, so they take effect within one batch (64 chunks, about a minute on this laptop) instead of after the whole step. The staged chunks stay; a resumed task skips page reading and rebuilds only the search vectors, which are held in memory until the single write transaction, so nothing is half-stored. Test `test_pause_takes_effect_between_search_vector_batches` (failed first: the task ran on to "completed"). Ingestion/embedding files 187 passed, 4 skipped.
- Seen live after the user resumed the job: the panel showed "Creating search vectors 192 of 470". The pause change loads at the next backend restart (not restarted while two documents were running).

## 2026-12-23 - Zero tokens no longer shown as "0k" (uncommitted)

- `tokenSavings.compactTokens(0)` returns "0" (was "0k", which users read as "ok"); the answer badge (`TokenMeterBadge`) says "0 tokens used" when an answer cost nothing (general or simple questions), other counts unchanged ("1.2k consumed"); the live counter (`TokenConsumedCounter`) starts at "0"; an empty wallet reads "0 of 1M tokens left".
- Tests: `tokenSavings.test.tsx` (formatter, badge with and without wallet, live counter start) and the loader test in `answerHeader.test.tsx`. Frontend 553 passed; tsc, oxlint, build clean. Checked by component rendering only, not in a browser.

## 2026-12-23 - Recent chats open by default after sign-in (uncommitted)

- `AppLayout.tsx`: the sidebar Chats section is open unless the signed-in user collapsed it (`chat_history_expanded` = `'false'`); unavailable storage also means open. Sign-out already clears all per-user storage (`AuthProvider.clearSession` -> `clearUserStorage`), so every sign-in starts with Chats open and a collapse is remembered only until sign-out. Previously Chats started collapsed until opened.
- `AppLayout.test.tsx`: default open, per-profile collapse, storage blocked, sign-out clearing, and the Projects/Chats independence test now uses an explicit Chats choice. Frontend 552 passed; tsc, oxlint, build clean. Browser check: open after sign-in, collapsed after collapse + reload, key removed at sign-out, open after signing in again.

## 2026-12-23 - Question buttons appear on hover (uncommitted)

- `ChatMessage.tsx`: the copy / share / edit buttons under a user question are `opacity-0` until the question row (`group/prompt`) is hovered or one of them has keyboard focus (`focus-within`), like ChatGPT; touch screens (`@media (hover:none)`) always show them. The space stays reserved, so nothing shifts. Answer action buttons are unchanged (always visible).
- `answerHeader.test.tsx` covers the classes and that answers are unaffected. Frontend 550 passed; tsc, oxlint, build clean. Browser check: opacity 0 with the mouse away, 1 on hover, 1 on keyboard focus, 1 on a touch device; answer buttons 1.

## 2026-12-23 - No separator lines between chat messages (uncommitted)

- `ChatMessage.tsx`: the message row lost `border-b border-divider`, so no line separates a question, its answer and the next question (like ChatGPT); spacing (`py-6`) unchanged. `answerHeader.test.tsx` now asserts the row has no border class for user and assistant messages. Frontend 549 passed; tsc, oxlint, build clean. Browser check (two question/answer pairs, light and dark): every message row has a 0 px bottom border.

## 2026-12-23 - Chat box as a single-line ChatGPT-style bar (uncommitted)

- `ChatInput.tsx`: the form is a `rounded-[28px]` pill; one `composer-row` (`flex items-end`) holds +, the textarea (`flex-1`, `py-1.5 leading-5`, 32 px tall for one line, max 48 = 192 px) and the right group (Listening status, High, voice, send). The toolbar no longer floats under the text (`absolute bottom-2.5` and the textarea's `pb-12` are gone). Long questions grow the bar upward and the buttons stay on the last line. Attachment chips stay above the row inside the bar; the + menu still opens above +.
- Tests: `ChatInput.test.tsx` checks the single row order (+, textarea, High, Send) and the pill radius. Frontend 79 files / 548 passed; tsc, oxlint, build, `git diff --check` clean.
- Browser check: bar 54 px tall on one line, 126 px with a four-line question; centred for the first question (centre 457 px vs 473 px at 1440x900), bottom after it with focus kept; dark; 390 px; + menu.

## 2026-12-23 - High beside the mic (ChatGPT Think style); chat box in the vertical middle (uncommitted)

- `ModeToggle.tsx`: borderless `h-8 rounded-full` pill, Zap icon before "High", `text-secondary` with `hover:bg-hover` when off, `bg-accent-soft text-accent-text` when on; the label is sized on a span because the global `button{font:inherit}` rule overrides font-size classes on buttons. The unused `size="md"` variant is gone. `ChatInput.tsx`: High moved from beside + to the right group (High, voice, send); +, voice and send are round (`rounded-full`), + and voice borderless with a hover fill.
- `chatLayout.ts`: while the chat is empty (md and up) the messages area above the chat box and a new spacer below it (`<div aria-hidden className={layout.spacer}>` after `ChatInput` in `ChatPage.tsx`) grow equally, so the chat box itself sits in the vertical middle with the welcome directly above it (`md:items-end`); the messages area is `md:min-h-fit` so a short window never squeezes the welcome. `.chat-welcome` no longer sets `margin-block:auto`. Phones and non-empty chats unchanged.
- Tests: `chatLayout.test.ts` (spacer, phone, non-empty, wiring), `ChatInput.test.tsx` (button order + High Voice Send, round borderless icons), `WelcomeScreen.test.tsx` (pill look, icon before label). Frontend 79 files / 546 passed; tsc, oxlint, build, `git diff --check` clean.
- Browser check: 1440x900 chat box centre 457 px vs column centre 473 px (the scope line under it accounts for the gap), light and dark; 1280x600 keeps the whole welcome visible (box slightly below the middle); 390 px box at the bottom; after the first question the box moves to the bottom and keeps focus; toolbar off/hover/on captured.

## 2026-12-23 - Chat box centred for the first question (uncommitted)

- New `frontend/src/pages/chatLayout.ts` returns the chat column classes. While a chat is empty (no messages, nothing streaming), screens from `md` up centre the welcome and the chat box together (ChatGPT-style); phones keep the chat box at the bottom. After the first question the column returns to messages-then-bottom chat box. `ChatPage.tsx` only swaps classes: `ChatInput` stays at the same place in the tree, so it is not remounted and keeps focus when the first question is sent.
- Tests: `pages/chatLayout.test.ts` (empty vs non-empty classes, phone behaviour, one unconditional `<ChatInput>` in ChatPage). Frontend 79 files / 543 passed; tsc, oxlint, build, `git diff --check` clean.
- Browser check (headless Chromium, API faked including a new chat): empty chat centred at 1440x900 (light, dark) and 1280x600; 390 px keeps the box at the bottom; welcome and chat box share the same horizontal centre; after sending the first question the box moves to the bottom with the same width and the text box keeps focus.

## 2026-12-23 - Simpler empty chat and composer copy (uncommitted)

- `WelcomeScreen.tsx` now shows only the logo, "Welcome to RevClyra", the one-line "Ask about SAP and SAP BRIM: ..." and the mistakes/non-production safety note, centred (`.chat-welcome` `margin-block:auto`; it was pinned to the bottom). Removed at the user's request: the "SAP BRIM knowledge assistant" eyebrow, the welcome-screen High toggle and mode description (the toggle stays in the composer), the four suggestion cards and the attachment hint. `welcomeContent.ts` (MODES, SUGGESTIONS) had no other users and is deleted; `WelcomeScreen` takes no props.
- `ChatInput.tsx`: placeholder "Ask RevClyra" (the attachment placeholder and "Listening..." are unchanged); the hint under the composer is now "SAP BRIM answers only Â· Convergent Invoicing, Charging, SOM and FI-CA". The user asked for "100% BRIM answers"; that wording was not used because PROJECT_CONTEXT forbids "100%" claims. "Answers only" matches the default `brim_scope_active()` (non-BRIM questions are declined) and would be wrong if `BRIM_ONLY_SCOPE` is switched off.
- Tests: `WelcomeScreen.test.tsx` rewritten (kept content, removed parts, composer High icon); `ChatInput.test.tsx` covers the placeholder, the scope line and no "100%". Frontend 78 files / 539 passed; tsc, oxlint, build, `git diff --check` clean. Checked in headless Chromium: empty chat light, dark and 390 px; composer with messages.

## 2026-12-23 - New RevClyra logo (uncommitted)

- `frontend/src/assets/signature-rc.svg` and `signature-rc-loader.svg` (same file names, so the sidebar, chat answer avatar, thinking animation, landing, login, admin and the browser-tab icon all switch) now draw the logo supplied in chat: orange R and C `#E64A00` (the measured artwork colour, one of the three brand swatches) with the navy `#282A7A` accent wedge. Paths were traced from the supplied brand sheet (OpenCV, 8x upscale, smoothed masks, polygon fit; ~1.6 kB), not redrawn by hand; the loader keeps the three pulsing groups (`.c` C arcs, `.r` R, `.m` wedge).
- The "RevClyra" wordmark uses the logo navy through one new token, `--color-wordmark` (`#282A7A` light; `#F4EEE8` dark, where navy would be unreadable). Contrast >= 4.5:1 on background, surface and surface-alt in both themes (tested).
- Tests: `answerHeader.test.tsx` pins the logo fills and forbids the earlier teal artwork colours; `theme.test.tsx` pins the wordmark token and contrast. Frontend 78 files / 541 passed; tsc, oxlint, build, `git diff --check` clean. Checked in headless Chromium: sidebar light/dark, chat avatar, landing, login.
- Known: in dark mode the navy wedge is low-contrast on the dark background (the logo is one `<img>` and cannot follow the `.dark` class); the brand sheet's orange tip on the wordmark's "y" is not reproduced (the wordmark is live text).

## 2026-12-23 - Official colour tokens applied across the frontend (uncommitted)

- **Tokens:** `frontend/src/index.css` `:root` now holds the official RevClyra palette exactly (`--color-primary` #E8630A ... `--color-overlay`, `--font-sans/heading/mono`, `--radius-card`, `--shadow-soft:none`) plus one derived `--shadow-floating`. Every older short variable (`--paper`, `--surface`, `--ink`, `--muted`, `--line`, `--orange*`, `--primary`, `--scrim`, `--sources-*` ...) is now an alias of an official token; the teal/mint palette and the SAP 72 / Manrope / DM Sans fonts are gone (Inter loads from Google Fonts; Satoshi is first in the stack but not loaded). `.dark` overrides only `--color-*` values (warm dark palette derived here: background #1F1B18, surface #28231F, text #F4EEE8 ...).
- **Body:** exactly the requested rule; the `<body>` Tailwind classes (`bg-[#ffffff] ... dark:bg-[#000000]`) are removed from `index.html`, theme-color is #FAF7F2. `tailwind.config.js` no longer defines `fontFamily`.
- **Tailwind:** `@theme inline` exposes the new tokens as utilities (`bg-surface-alt`, `text-success`, `bg-error-soft`, `bg-overlay`, `border-border-strong` ...); the shadow scale maps xs-md to no shadow and lg-2xl to `--shadow-floating`.
- **Components:** raw Tailwind palette classes (emerald/rose/amber/blue/violet/slate/white/black, all `dark:` colour pairs) replaced with semantic utilities in 21 components; `DocumentQuestionnaire` lost its 61 teal/coral hex values; `admin-shell.css`, `organisation.css`, `settings-page.css`, `profile-page.css` lost ~110 hex/rgba values and 28 dark-only colour overrides. Remaining raw colours: the PDF page stays white (`PdfViewer`: document, not chrome), CSS mask alpha `#000`, transparent `0 0 #0000` shadows.
- **Behaviour-visible tweaks:** failed/expired document preview icon uses the error colour; "file type has no preview" is now a neutral `role=status` notice. Project modal and onboarding submit buttons use the primary (orange) style; `.button-dark` is the secondary style (surface-alt + border). Answer code blocks no longer draw a box inside a box (`.answer-code`). Heading letter-spacing loosened for Inter.
- **Tests:** `theme.test.tsx` asserts the exact official tokens, aliases free of literals, `.dark` overriding only `--color-*`, the body rule, WCAG contrast pairs in both themes, the shared button rules and the project form's primary submit; `DocumentPreviewPanel.test.tsx` covers the error/neutral icons. Frontend 78 files / **539 passed**; `tsc -b` 0; oxlint 0; build OK; `git diff --check` clean.
- **Visual check** (headless Chromium, API faked; scripts only in the session scratchpad): chat (top, answer, composer focus/disabled), preview panel ready/failed/retry hover, profile menu, project modal + hover, RFP questionnaire (`?previewRfpDiscovery=1`), documents page, settings, landing, login, 390 px mobile, light and dark. Computed colours of visible elements are all palette values. No backend, API or schema change.

## 2026-12-23 - CI dependency security and lint fixed

- **Lint (`ruff check backend --select F,E9`, ruff 0.15.22):** removed three unused imports (`rag_service.remove_invalid_markers`, `clean_client_answer` in `test_client_answer_quality.py`, `claim_policy` module in `test_rag_claim_policy_pipeline.py`).
- **Dependency security (pip-audit 2.10.0 `--strict` on `requirements.lock`):** three advisories. `pypdf` 6.21.4 -> 7.4.2 (GHSA-vxwm-8m4v-3m2w, fixed 7.2.0) and `transformers` 5.22.1 -> 5.25.1 (GHSA-p9cj-vqc4-6qf6, fixed 5.25.0; adds `kernels` 0.19.3 and `tomlkit` 0.15.3). Lock re-resolved with uv 0.11.8 for Linux/Python 3.12/CPU torch with every other pin as a constraint: the other 121 packages keep identical versions and hash sets; only the changed entries and three `# via` lines were written. `requirements.txt` gains floors `pypdf>=7.2.0`, `transformers>=5.25.0`.
- **Pillow 13.0.0 / CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9, published 2026-12-22):** no fixed release exists (13.0.0 is the latest). Only reachable through `ImageMath`, which neither the app nor any installed package calls. CI ignores this one ID (`--ignore-vuln`), recorded in `ACCEPTED_RISKS.md`; `test_dependency_audit.py` fails if CI ignores an advisory that is not recorded there. Remove the ignore when Pillow ships a fix.
- **Verified:** CI audit command "No known vulnerabilities found, 1 ignored"; ruff clean; the four changed packages download for manylinux x86_64/cp312 with `--require-hashes`; local `.venv` updated with uv (pip check clean); BGE-M3 loads and encodes with transformers 5.25.1; pypdf 7.4.2 reads PDFs; frontend `npm audit --omit=dev` 0 vulnerabilities.

## 2026-12-23 - Merged SAP-BRIM main into the preview branch

- Merged `brim/main` (1268bae) into `feature/knowledge-intelligence-preview`. 13 conflicted files: 8 where main held an older copy of this branch's work (kept ours), 4 engineering-memory files (kept our new top sections; no heading lost or duplicated), `AppLayout.tsx` (took main's mobile drawer scroll lock).
- Auto-merged from main: super admins lock out after failed passwords again (`api/auth.py`, `api/admin.py`, `test_audit_auth.py`), replacing the PR #2 exemption; `test_dependency_audit.py` variable rename.
- Tests on the merged tree: backend 3077 passed, 0 failed, 11 skipped; frontend 534 passed; lint, tsc, build clean.

## 2026-12-23 - The 7 failing answer-wording tests: two code regressions fixed, four tests updated

Each failure was traced against the 2026-12-18 answer-publication design (`REVCLYRA_CLIENT_ANSWER_QUALITY.md`).
- **Regression 1 (`rag_service._finalize_answer`, Reference mode):** the 12-18 guard passed claim verification's `contradicted_claims` to `apply_guard` in Reference mode, so an expert's correction of a wrong reference (which contradicts that reference by definition) was deleted. Contradiction verdicts now stay diagnostic in Reference mode; exact-identifier, transaction and publication failures are still enforced. Tests: `test_reference_mode_does_not_repair_or_strip_a_corrected_answer` (now feeds the correction as contradicted), new `test_reference_mode_still_removes_an_unsupported_exact_identifier`.
- **Regression 2 (`_finalize_answer` and `_publish_unverified`):** the scope's clarifying question was used only when the guard emptied the answer, so an ambiguous Business Partner block question got one unrelated sentence and no question. New `_ask_scope_question` appends the scope's single question whenever the guard removed claims and the restriction type is ambiguous (12-18 policy: one specific question; no footer or checklist). Tests: `test_bp_block_regression.py` 6 and 7.
- **Deliberate 12-18 changes, tests updated:** the no-source caveat is `thin_evidence.UNSUPPORTED_ANSWER_NOTICE` (scope tests now assert the constant, which also makes three "not labelled" tests meaningful again); the Reference system prompt was rewritten (test asserts its correction and own-expertise rules); strict mode publishes a failed answer as unverified without a footer (test renamed). Stale "published with a notice" comment, log and admin summary corrected.
- **Tests:** full backend `-m "not live and not external_corpus"` 3091 passed, 0 failed, 11 skipped.

## 2026-12-23 - Document previews validated in the Linux Docker image; two container fixes

- **Validation:** built `sap-brim-backend:preview-1223` (7.50 GB vs 6.94 GB for `gate-1210`, apt layer +404 MB) and ran it as uid 1000 with `cap_drop ALL`, `no-new-privileges`, pids 256, 3 GB, 2 CPUs. LibreOffice found without `LIBREOFFICE_PATH`; Calibri resolves to Carlito; a 9-page RFP renders with only Carlito, repeated table headers, 25.4 mm margins, heading colours and lists, and breaks pages identically to Windows/Calibri. 9 pages in about 0.5 s, 879 pages in 4-8 s. Full app container against the test DB: real login, restore, worker conversion, inline preview, downloads, 404 for another user, restart recovery, crash (`docker kill`) takeover after the lease, real retries and attempt limit. Details in `NEXT_SESSION.md`.
- **Fix 1 (blocker):** uvicorn as PID 1 never reaped LibreOffice's orphaned `gpgconf`/`gpg`/`gpgsm`/`soffice.bin`: about five zombies per conversion against `pids_limit` 256. The image now installs `tini` and uses it as `ENTRYPOINT` (`-e 143` keeps a graceful stop at exit 0). Measured 56 zombies -> 0 after 11 conversions. Test: `test_deployment_config.py::test_backend_image_runs_under_an_init_that_reaps_orphaned_processes`.
- **Fix 2:** a killed conversion's temp folder survived container restarts. `document_preview.sweep_stale_work_dirs()` removes `revclyra-preview-*` folders older than timeout + 60 s; the worker runs it at startup and before each attempt. Tests: three in `test_document_preview.py`.
- **Tests:** preview 27 passed; deployment 113 passed; full backend 3083 passed, 7 pre-existing wording failures; frontend 534 passed.

## 2026-12-23 - Landing page: missing space before "Direct LLM"

- The hero text rendered "switch toDirect LLM": JSX drops a line break between text and a following tag. `LandingPage.tsx` now uses `{' '}` there. `LandingPage.test.tsx` checks the sentence and that no word on the page runs straight into bold text (both fail without the fix). Landing tests 4/4, `tsc -b` and oxlint clean; confirmed in the running app.

## 2026-12-22 - Document preview workspace beside the chat

- **Goal:** a ChatGPT-style right-hand panel showing a PDF preview of documents the assistant creates (RFP Word exports and requested files), without leaving the conversation.
- **Backend:** new table `generated_documents` (migration `0029_generated_documents`) records each generated file once (id = the existing 32-hex file id) with user, chat and message, plus preview state. `services/generated_documents.py` registers the `/generated-files/<id>` links of a saved assistant answer (three save sites in `api/messages.py` and the RFP export in `rfp_generation_service.run_generation`; best effort, never fails an answer, only files whose stored owner is the user). Listing a chat also registers links in older answers (restoration).
- **Conversion:** `services/document_preview.py` runs LibreOffice headless (`soffice --convert-to pdf`) per document in a throwaway temp directory with its own profile, a timeout that kills the process tree, `%PDF` validation and a page count (PyMuPDF). The PDF is a derivative `<id>.preview.pdf` in `GENERATED_FILES_DIR`, so the TTL purge and account deletion (`delete_owner_files`) remove it; the DOCX is never changed. PDF originals are their own preview.
- **Worker:** `services/document_preview_worker.py` (pattern of the knowledge classification worker): daemon thread, conditional-UPDATE claim with a lease, retries with backoff up to `DOCUMENT_PREVIEW_MAX_ATTEMPTS`, permanent failures (no converter, missing source) not retried, `recover()` at startup re-queues pending/abandoned rows. Started/stopped in `main.py` lifespan. `DOCUMENT_PREVIEW_WORKER_ENABLED=False` in tests (conftest).
- **API** (all 404 for unknown/other users' ids, admins included; no paths): `GET /api/chats/{chat_id}/documents`, `GET /api/generated-documents/{id}`, `GET /api/generated-documents/{id}/preview` (inline; `?download=1` attachment), `POST /api/generated-documents/{id}/preview/retry`. Original download unchanged: `GET /api/files/{id}`.
- **Frontend:** `components/documents/` (`ChatDocumentsStore` restore/poll/auto-open, `useChatDocuments`, `DocumentWorkspace` resizable split / small-screen overlay, `DocumentPreviewPanel`, `PdfViewer` with page navigation and zoom, lazy PDF.js **legacy build** because the modern build needs `Uint8Array.prototype.toHex`). `GeneratedFileLink` gains "Preview" + status inside the chat (context), unchanged elsewhere. `ChatPage` only wraps its existing column. CSP adds explicit `worker-src 'self'`.
- **Deployment:** `backend/Dockerfile` installs `libreoffice-writer-nogui` and Carlito/Liberation/DejaVu fonts (not built here). New settings in `config.py` / `.env.example`.

## 2026-12-18 - Client-facing answer publication and quality evaluation

- Reused semantic analysis for validated request spans, answer layout and intent-focused corrective queries. Kept formatting-only instructions outside the list of substantive asks.
- Consolidated client response guidance across Scholar and Sprint. Shared publication checks cover direct contradictions, explicit arithmetic, incorrect citation markers, unsupported exact SAP artifacts and mismatched Cloud deployment evidence.
- Moved technical validation decisions into diagnostics. Scholar, Sprint and RFP section evidence publish useful supported content with concise scenario-specific limitations. Regular-user output also filters historical guard footers.
- Added an SAP-source-anchored 12-turn dataset, extended evaluation metrics and documented live observations, regression results and production-readiness limits in `REVCLYRA_CLIENT_ANSWER_QUALITY.md`.

## 2026-12-18 - SAP BRIM business intent and FI-CA posting answers

- The existing semantic analyzer emits an allowlisted business deliverable alongside its scope, correction and standalone question. Scholar focuses single-part hybrid searches on that deliverable and retains the user's question for generation, claim validation and requested-part coverage.
- FI-CA journal requests prioritize posting and clearing evidence. A posting evidence gap can use one access-scoped alternative search under the existing optional-stage deadline, followed by the existing approved SAP web fallback. Posting examples show debit and credit account roles, assumptions and configuration dependencies.
- Scholar checks numeric Debit/Credit rows with decimal arithmetic and checks explicit question parts against supported claims. A gap shares the existing repair pass and provider limits. Unbalanced rows and unsupported optional SAP references are withheld, and supported portions of the answer remain available. Sprint retains direct generation with explicit guidance for posting questions.
- Regression coverage includes SOM, CC, CI, FI-CA, CM, RAR and integration, the Scholar JSON/SSE paths, bounded recovery, unsupported references, citation mapping and arithmetic. See the current handover for before-and-after provider measurements and verification limits.

## 2026-12-16 - General and simple questions are free; one-line savings pop-up

- **Rule** (`query_router.is_free_decision`): small talk, general questions, clarifying replies, questions about the product or company, and SAP questions routed `SIMPLE_SAP` (also with an emotional remark) cost 0. Requests for a file, questions with attachments, web-checked Sprint answers and SAP follow-ups the rule-based router cannot place are charged as before.
- **How:** each pipeline marks the request's meter (`token_meter.mark_free`) right after routing, before it sends anything, so the charge, badge and live counter all stay at 0 in the JSON, Scholar stream, Sprint stream and `/api/rag` endpoints. `messages._answer_token_usage` still records the real use in `tokens_used`. Small talk and product answers are also free by source type.
- **Changed expectations:** model-written product answers (`product_grounded`) were charged and are now free; `test_token_savings.py` uses a complex question for its charged Sprint case.
- **Pop-up** (`TokenSavedToast.tsx`): one line as wide as its text, green shield tick, directly above the message box; the comparison with other chatbots moved to the hover text. `savingsMessage` returns `{text, detail}`.
- **Leaving:** after 6 s the pop-up is wiped away left to right while 120 specks drift off (about 1.3 s; `toastDissolve.ts`, `toast-wipe` / `toast-dust` in `index.css`). CSS only. The close button and reduced-motion users get a plain close.

## 2026-12-16 - Correct T-code removed from a multi-part answer

Report: "Which transaction code is used to monitor RAIs and check their processing status and errors in SAP RAR?" answered without `FARR_RAI_MON` ("could not be confirmed ... removed"), although Volume 06/07 document it. Two causes:
- **Multi-hop evidence displacement** (`rag_service._extra_hop`): follow-up queries ("<identifier> <part>") earn identifier bonuses in both retrieval and rerank, so their passages (1.0, 0.93, 0.92 ...) pushed the documenting passage (0.8116) out of the 8 evidence slots. Hop passages are now capped at the lowest first-round passage score: they only fill free places and never rescore a first-round passage. Reranking against the original part alone was measured and was not enough (the retrieval score is inflated too).
- **Guard wording** (`sap_identifier_validator`): a bare label line ("Transaction code: X") was removed when the evidence spells it "T-code"; "the standard monitor for <object>" was read as object "standard"; "their" counted as a required object word.
- `test_hop_merge_keeps_higher_rerank_score` asserted the first defect and was replaced.

Follow-up, same day (`sap_identifier_validator`):
- **Tables presented as transactions.** Only a label directly before the code was checked, and only for registry tables (6 of the 59 tables in the knowledge base). Now also "Transaction code: X", "The T-code ... is X", code lists, markdown between label and code, and "Run/Execute X"; for an object outside the registry the passages decide (called a table, never a transaction). A labelled code absent from the evidence is typed as a transaction, so it is removed too.
- **Launch steps.** "Execute X in the SAP RAR system" was removed because it shares no words with the evidence. A sentence that only says to open a documented transaction is kept; any purpose, effect, unavailable release or undocumented code still goes through the old checks.

Second follow-up, same day: **made-up codes in plain sentences** (reference mode).
- Live Qwen wrote "**FARR_RFI_MON** is the standard for ..." (a misspelling). `guard_transaction_claims` only acted on codes labelled or used as transactions, so it was published.
- `transaction_guard._is_made_up` removes a sentence whose SAP-style code is in none of: the passages, the registry, the question, the whole knowledge base. New status `unknown_identifier` with its own note in `answer_guard._USER_MESSAGES`.
- `retrieval_service.knows_identifier` answers the last part from the in-memory chunk cache (substring, about 0.7 ms; None while the index is not loaded, which turns the rule off).
- Not checked: hedged sentences, headings, table header rows, code blocks, Z/Y codes described as custom, table-field codes of known tables.
- Measured on the eval index: 0 of 3,561 real codes called made-up; 269 of 272 one-letter misspellings caught (the other three matched text that exists in the knowledge base); 16 statements in stored answers would now be removed, none with a code recognised as real.

Third follow-up, same day: **correct sentences removed by the purpose check** (`sap_identifier_validator._check_identifier`, reference and strict mode).
- Cause: a noun or a previous step before the code was read as the claimed operation ("The RAI monitor is defined as X for tracking ...", "For reconciliation issues, use X to compare ...", "After the billing run, execute X to ...").
- When a purpose is stated directly after the code (`_stated_purpose`), topic nouns and previous steps before it are ignored (`_mask_opening_topic`) and that purpose is checked. Without a stated purpose the old strict reading stays.
- The purpose verb must now appear in the evidence together with at least half of its object words (`_names_purpose`); before, only the verb was compared. "check" counts as a display verb. "monitor and handle X" takes the object of the second verb. Launch steps may say "add-on".
- Measured on the 79 documented T-code purposes, five opening styles: correct sentences removed 188 -> 5 of 395 (the five are ungrammatical generated sentences), wrong purposes kept 426 -> 91 of 1,185. Plain "Use X to ..." / "X is used to ...": correct removed 0 before and after; wrong kept 65 -> 64 and 161 -> 161 of 237.

Fourth follow-up, same day: **wrong purposes in simple sentences** ("X is used to ...", "Use X to ...", "X lets you ...", "X posts ...").
- Cause: the purpose was checked strictly only for codes in the small entity registry. For other codes the failure was reported as type `identifier`, which the reference-mode guard ignores; all-letter codes outside the registry (`SARA`, `DRFOUT`) were not extracted at all.
- A code is now treated as a transaction for its stated purpose when the passages call it one (`_evidence_names_a_transaction`, `_documented_letter_codes`). Other statements about such a code are checked as before. The third person directly after the code counts as a stated purpose when an object follows (`_DIRECT_PURPOSE`).
- Synonyms (`_SAME_PURPOSE`, `_SAME_OPERATION`) keep reworded correct purposes; "perform/execute/run" never count as the object; the product name "Convergent Invoicing" is no longer a required object word.
- Measured on a fresh random sample of 948 wrong purposes, old -> new kept: "Use X to" 253 -> 7, "is used to" 651 -> 6, "allows you to" 653 -> 8, "X <verb>s" 699 -> 149. Right object with a wrong action (259): 71 -> 22, 205 -> 29, 205 -> 29, 205 -> 32. Correct purposes in the documents' wording removed: 0 of 79 in all four forms. Reworded correct purposes removed (169, synonyms chosen by us): 27 -> 3, 3 -> 3, 4 -> 3, direct form 2 -> 7.

## 2026-12-15 - Token wallet: 1,000,000 tokens per three days, charged at actual LLM consumption

- Allowance 100 -> 1,000,000 tokens (`TOKEN_ALLOWANCE`, bounded 1..10^12), refill unchanged (every `TOKEN_REFILL_DAYS`=3 days, lazy, atomic).
- Migration `0027_token_allowance_1m`: `users.token_balance_milli` INTEGER -> BIGINT, default 1,000,000,000 (thousandths), every existing wallet below the allowance raised to it once; refill dates and other columns untouched. Downgrade caps at 100 tokens and restores INTEGER. Verified upgrade/downgrade/upgrade on a scratch DB (dropped).
- Cost per answer = tokens actually consumed (was 0.01-1.00 "token" scaled from a chars/4 estimate). `token_meter` now applies provider-reported usage (Groq `usage` / final-chunk `x_groq.usage`, Gemini `usage_metadata`, OpenRouter final-chunk `usage`) per call, replacing that call's chars/4 estimate; the estimate only remains for a call whose provider reports nothing. Recorded at every staged call site in `llm_service` (plain, stream, continuation, fast classifiers) and `query_rewriter`. No extra request parameters or API calls.
- Live `usage` SSE figure uses `TokenMeter.live_tokens`: a still-streaming reply is estimated with a chars/token ratio learned from reported streams (EMA, bounds 2-8), so the end-of-answer correction shrinks (live Qwen: -24% then -13%, converging). Billing never uses the learned ratio.
- Frontend: `TokenConsumedCounter` under the unchanged loader ("Generating response..." + "Token consumed: N"), fed by the existing `onUsage` callback through the `liveTokens` store; the number is animated by `createTokenGlide` writing the text node directly (no React renders per usage event). Header badge now "You used N tokens - X of <allowance> left"; the streaming "Counting tokens..." placeholder was removed (superseded by the counter). `/auth/me` returns `token_allowance`; the UI falls back to 1,000,000.
- Policy kept: interrupted/failed streams (no verified `done`) are not charged; declined questions and memory answers cost 0.
- Second follow-up (owner decision): charged/shown figure is random 200..2,000 per answer (`token_wallet.random_cost`), stored in `messages.tokens_charged` (migration 0028); real usage still in `tokens_used`. Badge uses logo mint/orange.
- Follow-up: per-answer charge cap `TOKEN_MAX_CHARGE_PER_ANSWER` (2,000) in `token_wallet.cost_tokens`, also applied to live `usage` events; compact k/M display (`compactTokens`); âš¡ badge on light red/orange; smaller saved-tokens pop-up.

## 2026-12-09 - Embedding and retrieval production remediation (uncommitted)

Implemented the findings of `docs/EMBEDDING_ARCHITECTURE_PRODUCTION_AUDIT.md`:
- canonical model identity with alias matching (H-3);
- explicit `pytorch`/`onnx_fp32` runtimes with FastEmbed removed (H-4);
- MiniLM pinned to `1110a243â€¦` and SHA-256 manifests with integrity modes (M-1, M-3);
- bounded `InferenceScheduler` with micro-batching, overload and timeouts (H-1);
- startup preload and `/health/ready` (M-4);
- `ep=` dropped from the processing signature, with sidecar backfill as the default (M-2);
- RFP lexical-fallback retry and degraded flag (M-7);
- coverage and runtime diagnostics on the admin page (M-8, L-3);
- lazy relevance-gate anchors (M-6);
- profile-cache revalidation by sidecar signature (N-1).

New:
- ONNX FP32 export and benchmark tooling. Parity was measured for both profiles (min cosine 0.9999998, top-10 overlap 1.0), so `onnx_fp32` is accepted, opt-in.
- `RAG_DENSE_BACKEND` memory / pgvector_exact / pgvector_hnsw, with access filters in SQL plus the in-memory mask; `manage_dense_index.py`; postgres `shm_size`.
- Per-profile thresholds `RAG_PROFILE_THRESHOLDS` (no values changed).
- SAP BRIM identifier eval set and runners.
- Registry corrections (FKKINV_REV_S is a tcode; COMM_PRODUCT is a table; FKKINV_MA, FPR1 and COMMPR01 added).
- Guard: `object_type_conflict` and the purpose-verb check.
- Read-only `audit_kb_identifiers.py`.

Ten docs were written or completed under `docs/` (see `PRODUCTION_READINESS_FINAL_REPORT.md`). No migration, no re-embedding, no vector deletion. Verification is recorded in NEXT_SESSION.

## 2026-12-07 - Fix filelock dependency-security CI failure

Reproduced the strict audit failure against filelock 4.2.8 (30 advisories including the four reported CVEs). Enforced filelock>=4.3.0, regenerated the full constrained Linux/Python 3.12 CPU lock and added a security-floor regression. All 123 updated production pins audit clean with CI's pip-audit 2.10.0; 55 dependency/deployment tests, real hash-checked wheel installation and locking/consumer smoke pass. Kept every other release and the audit policy; updated regeneration guidance. Full Linux image/backend suite and deployed runtime remain outside this verification.

## 2026-12-07 - Super admin password-lockout exemption

At the owner's request, restricted failed-password account locks to non-super-admin accounts. Stored `is_admin` controls the exemption across login routes and legacy locks; user and organisation-role lockouts retain one-time recovery. Removed super admin unlock-key UI, excluded super admins from lockouts/key issuance, and added focused API/UI regressions including password/MFA/activity/throttling checks. No migration or live account changes. Verification is recorded in NEXT_SESSION.

## 2026-12-04 - Architecture and production-readiness hardening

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

* Correct queued per-user answer admission, cross-origin outbound credentials/body replay, production startup rate/Redis/proxy controls, async upload registration/audit blocking, and legacy Gemini key-context timeout overlap. Fix preflight provider alias and SQLAlchemy 2.1 psycopg2 selection. Preserve auth/tenancy/privacy, vectors, provider fallback and existing features.
* Add strict complete backend advisory CI (official torch CPU release mapping only), clean/unique per-build release tags and host deployment serialization. No packages, production SQL/schema/data, commits, pushes or deployments changed.
* Final backend **2,500 passed / 9 skipped / 8 deselected**, 170.22 s; main focused211, final provider/preflight36 and actual isolated read-only DB preflight passed; frontend467/build/lint pass. Backend123/frontend production audits zero known advisories; static/diff checks pass. Target-host staging/load/TLS/restore, exact locked Linux image verification, multi-process state, parser/backup security, MFA, immutable action/image refs/scans and scale budgets remain qualified risks. See detailed readiness report.

## 2026-12-04 - Cache-first embedding model loading and process-local reuse

* Load validated local SentenceTransformer snapshots without optional Hub lookups; download only when required artifacts are absent and remote operation is enabled. Keep BGE-M3 revision, dimensions, normalization and existing vectors intact; no dummy Normalize configuration or logger suppression.
* Share baseline/profile encoders across service instances with per-identity initialization/encoding locks and post-fork reset. Retain used profiles instead of evicting on switches; Docker preloading uses the same loader.
* Final standard backend: **2,467 passed / 9 skipped / 8 deselected**, 182.21 s; focused 151 passed; two real offline startup/repeated/concurrent answer and queued-ingestion scenarios passed. Actual HTTP 11 -> 0, vector max delta 0, dense/hybrid rankings identical; cold load lower in the local sample, warm inference unchanged. See detailed report/handover for scope and remaining Linux/image/cold-download limits. No production SQL, package changes, commit or push.

## 2026-11-27 - Organisation Admin full-row disclosure

* Extend the Admin Dashboard and Knowledge & AI disclosure area to the label, icon and row padding. Reuse the chevron handlers and maintain the existing selection styling. Knowledge Hub and All topics already use their full rows for disclosure.

## 2026-11-27 - Chat title rollback and Super Admin sidebar navigation

* Move User workspace from the Super Admin header to the sidebar above the profile divider and remove the standalone Settings row. Preserve the Settings route, profile menu, System configuration, sign-in toggle and notifications.
* Restore first-question chat naming and manual rename behavior. Remove the draft AI summarisation code from the application and withdraw the pending integration patch. The development database was untouched by the title migration.

## 2026-11-27 - Shared chatbot sidebar shortcuts

* Remove the standalone Settings and SAP + BRIM Guide rows from the shared chatbot sidebar. Both Admin Dashboard links and the organisation member's Knowledge Hub link remain above the profile. Settings & Theme stays available from the profile menu.

## 2026-11-26 - Organisation Admin shortcut in the chatbot footer

* Move the existing organisation console link below SAP + BRIM Guide and above Settings in the chatbot sidebar footer. The existing link styling, destination and role checks carry over.

## 2026-11-26 - Workspace link above the profile divider

* Place the existing User workspace row immediately before the fixed profile footer so its divider separates the link and account.

## 2026-11-26 - Organisation console workspace link placement

* Move User workspace from the console header to the fixed sidebar footer directly above the account profile. It uses the shared navigation row styles and retains the existing `/app` destination.

## 2026-11-26 - Organisation console parent and submenu selection

* Parent labels select the orange icon, and their chevrons independently toggle expansion. Submenu rows use the shared admin hover and selected fills. Knowledge Hub yields its selected fill to the explicitly chosen topic filter.

## 2026-11-26 - Knowledge Hub and All topics hover precedence

* Apply the shared grey hover fill to Knowledge Hub and All topics even while selected. Their existing selected fill returns when the pointer leaves, and deselected rows return to neutral immediately.

## 2026-11-26 - Distinct Knowledge & AI hover and selection

* Let Knowledge & AI inherit the Admin Dashboard's distinct hover and selected fills, with the existing orange icon treatment. Expanded menus keep their existing selection rules.

## 2026-11-26 - Knowledge & AI topic row styling

* Use the shared admin hover styles on Knowledge Hub, All topics and individual topics. The existing current page and category states use the same neutral grey fill and orange icons.

## 2026-11-26 - Knowledge & AI hover and selection

* Reuse the Admin Dashboard row styles for Knowledge & AI. Hover and expanded click focus use the neutral sidebar fill and orange Brain Circuit icon.

## 2026-11-26 - Knowledge & AI highlight rollback

* Restore the transparent heading and muted icon when Knowledge & AI expands, preserving the earlier heading typography and navigation.

## 2026-11-26 - Knowledge & AI heading text

* Match the heading text colour, size, weight and line height to the Admin Dashboard row while keeping the uppercase label and grey Brain Circuit icon.

## 2026-11-26 - Knowledge & AI heading icon

* Add a muted Brain Circuit icon to the console heading using the Admin Dashboard icon dimensions and the existing heading typography and spacing.

## 2026-11-26 - Knowledge & AI sidebar colours

* Use shared admin grey tokens for Knowledge & AI icons, chevrons and topic counts. Keep navigation backgrounds transparent across interaction states.

## 2026-11-26 - Knowledge Hub navigation alignment

* Knowledge & AI uses the existing admin group chevron. Knowledge Hub opens the existing route and shows All topics. The Hub row can hide or reveal its topics while the current results stay visible. Nested rows use the Admin Dashboard navigation metrics and preserve topic counts and selections.

## 2026-11-26 - Knowledge Hub sidebar topics

* The Organisation Admin Console nests the existing topic controls beneath Knowledge Hub. All topics clears the category selection and expands or collapses the list. Counts and topic labels come from the existing page state. The sidebar scrolls independently of the results.

## 2026-11-26 - Organisation Admin Console layout

* Owners and admins use a dedicated console sidebar and header styled with the existing Super Admin shell. Admin Dashboard expands to Members, Activity and Settings. Knowledge Hub has its own entry.
* The User workspace link opens `/app`. The chatbot's upper Admin Dashboard link returns to `/app/organisation/admin`. Both run under the same authentication provider. The console footer keeps access to workspace profile, theme settings and organisation sign-out.
* The existing organisation panels and their API handling carry over. Regular members keep their existing Knowledge Hub layout and shortcuts. Super Admin retains its layout and account menu destinations.

## 2026-11-26 - Scalable, fault-tolerant document ingestion queue (Super Admin)

* Owner request: upload any number of folders and documents (nested folders too). "Process all documents" runs a managed queue with workload balancing, page segmentation of large documents, controlled concurrency, retries, live per-document progress, checkpoint resume, duplicate detection, fault isolation and restart survival. The chatbot must stay available, and a Pause / Resume (continue where stopped) button was requested. Design and reasons: DECISIONS 2026-11-26.
* Backend (new `backend/app/ingestion/`):
  * `task_queue.py`: jobs and tasks in PostgreSQL, `SKIP LOCKED` claiming with leases, retries with backoff, pause / resume / cancel, progress snapshot.
  * `executor.py`: PDF page segments with a checkpoint per segment, staged chunks, atomic promotion with count verification.
  * `worker.py`: slots, a heavy-task slot, resource guard, heartbeats, graceful stop, `drain_job_inline`, and the external entry point `python -m backend.app.ingestion.worker`.
  * `paths.py` (safe folder paths, `source_path` resolution) and `resources.py` (memory / CPU / chat-load probes).
* Models and migration: `models/ingestion.py`, `Document.source_path`, migration `0021_ingestion_queue` (additive). Applied only to the throwaway `sap_brim_ci2_test`.
* `document_processing_service.py`:
  * enqueue / pause / resume / cancel;
  * progress from the database (a 1 s cached snapshot; one poller thread feeds the SSE stream);
  * nested-folder disk scan with duplicate skipping and repair of old rows;
  * folder-aware registration with content-duplicate detection and atomic file writes;
  * the listing uses grouped counts and shows each document's folder and queue state;
  * `_execute_pipeline` runs the queue inline.
* API (`api/documents.py`):
  * `relative_paths` on `/upload`, a per-request file cap (`UPLOAD_MAX_FILES_PER_REQUEST`, 413 `UPLOAD_TOO_MANY_FILES`) and a `duplicates` list;
  * `GET /upload-config`; `POST /processing/pause|resume|cancel` (audited, generic 500 code);
  * `/process-all` returns `job_id` and `queued`, with a generic 500 code.
* Retrieval (`retrieval_service.py`): the index is built outside the cache lock (single-flight); the signature is (count, max `insertion_order`); a stale index keeps serving while a background rebuild runs (`schedule_index_refresh`); `invalidate_cache()` still drops the index immediately and blocks installing older builds.
* `document_extractor.py`: `pdf_page_count`, `extract_pdf_pages` (page range read straight from the file).
* App: the embedded worker starts in the lifespan when `INGESTION_WORKER_MODE=embedded` (resuming queued work) and stops on shutdown, returning running tasks to the queue with their checkpoint.
* Deployment: new `ingest-worker` service in `docker-compose.prod.yml` (same image, `INGESTION_WORKER_MODE=external` for both containers, no ports, internal network only, limits `INGEST_WORKER_CPUS` / `INGEST_WORKER_MEMORY`); `.env.example` and `DEPLOYMENT.md` "Document ingestion queue".
* Frontend:
  * `services/uploadBatches.ts`: folder walk for drop and picker, filtering, batching, sequential upload with one retry, and a stop between batches;
  * a "Select a folder" button and drop of folders, progress across batches, a summary of the selection, and an upload result notice (registered / duplicates / set aside / failed);
  * `components/admin/IngestionProgressPanel.tsx`: Pause / Resume / Cancel (two-click), "Add new uploads", per-document progress bars, pages, retries, ETA, and notes for no worker or throttling;
  * the header button becomes "Resume processing" while paused;
  * table rows show the folder and the queue stage / attempt / progress;
  * the summary dialog opens only after a run this page watched.
* Tests:
  * new `test_ingestion_queue.py` (34) and `test_ingestion_queue_migration.py` (4);
  * `test_document_processing_concurrency.py`: the start/lock test was rewritten for the queue;
  * `test_generic_document_errors.py`: the worker test was replaced by process-all and queue-control generic-error tests;
  * `test_postgres_migration.py` (staged vector column) and `test_deployment_config.py` (worker service);
  * `conftest.py` sets `INGESTION_WORKER_MODE=off`;
  * frontend: `uploadBatches.test.ts` (7) and `IngestionProgressPanel.test.tsx` (6).
* Independent code review (a subagent read the code, ran nothing); every finding is fixed and has a regression test:
  * a dead worker's task in a cancelled or paused job is now reaped when the next task is claimed (before, it blocked its document forever);
  * the job row is locked in enqueue / pause / resume / cancel / completion, and cancel locks only the tasks that are still waiting (before, tasks could be added to a job that had just completed);
  * every executor write runs `lock_owned` (owner check plus lease extension in the same transaction), a background `_LeaseKeeper` renews the lease during long steps, `record_failure` checks the owner, and `ingestion_staged_chunks` has UNIQUE (task_id, chunk_index) (before, a worker that had lost its lease could overwrite the worker that took over);
  * the job completes when its last task fails as `WORKER_LOST`;
  * uploading the same file again for a failed document restores its missing file;
  * a disk scan racing an upload no longer causes a 500 or deletes the uploaded file;
  * worker shutdown returns held tasks to the queue without using an attempt (`release_owned_tasks`);
  * retrieval: query results and profile matrices computed from an index that was replaced or invalidated meanwhile are not cached (`_index_version`); a background install keeps the profile matrices and the refresh rebuilds them, so the next chat query does not;
  * pausing or resuming a job with no open tasks completes it.
* Verified:
  * document / ingestion / BRIM-hook / upload / deployment / migration files on `sap_brim_ci2_test`: all passed, except `test_audit_migrations` (a known local permission problem on `sap_brim_ai_empty_test`).
  * Full backend suite: 1997 passed, 29 failed, 3 skipped, 7 deselected on `sap_brim_ci2_test` (final code, after the review fixes). None of the 29 is caused by this change. 28 fail identically with the original `retrieval_service.py` swapped back in: `test_identifier_lookup` 15, `test_rag_hot_path_loops` 3, `test_audit_auth` 3, `test_org_activation` 2, `test_rag_thin_evidence_policy` 2, and one each in `test_rag_pipeline_v2` (test_11), `test_grounded_contract_and_packing` and `test_sap_brim_quality_v2_dataset`. The 29th is `test_audit_migrations`, the known local permission problem. Most come from the dev `.env` (bge_m3 profile, rate limits) and the test DB contents.
  * In-process end-to-end run (real lifespan, embedded worker, real MiniLM + bge_m3 models, throwaway DB, temporary folder): folder upload kept `Kit/Billing`, `Kit/SOM`, `Kit`; the duplicate was skipped; pause held 3 queued documents; resume finished them (a 12-page PDF in 3-page segments); summary 3/3, 14 chunks, verification Successful; new content was retrievable (rerun after the review fixes: same result); profile vectors are written on promotion (direct check: 2 chunks, 2 `bge_m3` rows).
  * Frontend: `npm test` 62 files / 385 tests; `tsc -p tsconfig.app.json` clean; `npm run build` passed.
  * `git diff --check` clean.
* Not done: browser check, container build or run, load test. See KNOWN_ISSUES INGEST-001.

## 2026-11-25 - "Recommended follow-up questions" removed from answers

* Owner request: remove the follow-up suggestions shown under RAG answers.
* Chat UI:
  * the box in `ChatMessage.tsx` is removed, along with its `onSelectFollowUp` prop (ChatPage) and the unused icons. It is hidden for old stored answers too.
  * The landing, How-it-works and FAQ copy no longer promises suggestions.
* Backend:
  * `FOLLOWUP_QUESTION_COUNT` now defaults to 0. `FollowupService.enabled` is false then, so every method returns `[]` and no LLM call is made.
  * Setting a count turns generation back on; the UI would still not show it.
  * The API field `follow_up_questions` stays, now always empty.
* Answer prompts:
  * the deep-answer plan (`answer_planner`) and the troubleshooting archetype (`answer_style_router`) no longer ask the model to write follow-up questions into the answer.
  * The single "gentle follow-up question" rule for small talk is unchanged.
* Tests:
  * new `test_followups_disabled.py` (3);
  * `rag_flag_off_golden.json` recaptured with `UPDATE_RAG_GOLDEN=1`; the diff only empties `follow_up_questions` in 9 scenarios;
  * `test_9` pins the count to 3; the conversational-flow test expects `[]`;
  * the vitest asserts the box never renders.
* Verified:
  * backend follow-up-related files: 200 passed; the 6 failures in `test_rag_pipeline_v2` were already failing before this change;
  * prompt/planner tests: 37 passed;
  * `tsc` clean; vitest 372/372 (the e2e Playwright spec is not a vitest file);
  * oxlint: no new warnings in the changed files;
  * `git diff --check` clean.
* Not checked in a browser.

## 2026-11-25 - Question scope: every SAP BRIM connection is checked before a question is declined

* Owner request: answer every question related to SAP BRIM; check every way it could be BRIM; answer BRIM follow-ups in the chat; reject only what has no connection. Standalone MM/SD/FI/ABAP: answered from the BRIM angle (owner's choice).
* `intent_analyzer._SYSTEM`:
  * four scope checks: BRIM itself, continuation, connected SAP area, BRIM profession;
  * ambiguous wording takes the BRIM reading;
  * `other_sap` now means no BRIM link (HR payroll, PP, QM, PM, EWM).
  * `parse_analysis`: scope `brim` or `brim_integration` makes `about_sap` true.
* `llm_service.BRIM_SCOPE_RULE`:
  * answer connected SAP areas from the BRIM angle;
  * also added to the Sprint prompt.
* `brim_scope`: new `NO_BRIM_LINK_SAP_TERMS` and `BRIM_LINKED_SAP_TERMS`; `is_outside_brim` uses them.
* `sap_classifier`: BRIM subject matter without the word SAP is accepted.
* `.env` `BRIM_ONLY_SCOPE=True`; the scope comment is updated in `.env` and `.env.example`.
* Live check, intent model through the configured provider. Some calls were rate-limited and retried.
  * Baseline: 13/22 as wanted. MM, SD, GL and ABAP were declined, and rate limits blocked 6 more.
  * After: 21/22, plus 17/17 and 2/2 in later edge-case runs. The 22nd was a rate-limit failure; the fallback accepts it.
  * Rejected as intended: HR payroll, PP, EWM, jokes, weather, Python, Java, Salesforce, Stripe, Netflix, a laptop question, and "capital of France" inside a BRIM chat.
* Tests: `test_brim_scope.py`, `test_sap_restriction.py` and `test_sprint_scope.py` were updated for the new rule, with new cases for:
  * a connected area filed under `general`;
  * fallback acceptance of connected areas;
  * declines for unlinked areas;
  * BRIM terms without SAP;
  * the Sprint prompt.

## 2026-11-25 - CI: backend tests no longer assume a live-database clone or a developer .env

* CI on `main` failed 28 tests. About 18 of them read `.env.example`, which was missing; the rest assumed the conftest's "clone of the live database" and dev settings. Fixed in the tests only; no app code changed:
  * `test_non_admin_cannot_use_admin_login` creates its own non-admin user and deletes it afterwards.
  * `test_embedding_columns_are_pgvector_384` expects `chunk_embeddings.embedding` to be an unsized `vector` (migration 0019, by design).
  * `test_new_chunks_continue_insertion_order` handles `MAX(...) IS NULL` on an empty database.
  * The API ingest test sets its own `ADMIN_API_KEY`.
  * The nearest-neighbour and concurrency tests use `temp_document`.
  * The reference-mode provider test allows only its stubbed `groq`.
  * The sprint web-stream test enables `WEB_FALLBACK_ENABLED`; the search stays stubbed.
  * The real-retriever test skips when there are no chunks, and checks tiers against `TIER_RANK_PREFERENCE` (it missed `sap_partner_or_book`).
* Reproduced CI locally: clean worktree without `.env`, CI env vars, a new empty pgvector database (`sap_brim_ci2_test`), Python 3.12 `.venv`. Result: 1949 passed, 4 skipped. The 1 failure is `test_audit_migrations`, local only: the existing `sap_brim_ai_empty_test` is not writable by `sap_brim_dev`. CI has no such database and skips it. With `AUDIT_EMPTY_TEST_DATABASE` pointing at a database the user owns, it passes (full run: 1950 passed).
* One loaded local run had order or timing failures in `test_projects.py` (9) and `test_production_scripts.py` (2). None of them recurred in two more full runs or in isolation. Watch for flakiness.

## 2026-11-25 - Frontend dev server: first load 166 s -> 1.6 s

* Cause: `frontend/.venv`, a Python 3.12 virtualenv with PyTorch created inside `frontend/` on 2026-11-23. Git ignores it, but Vite does not. The dependency scanner globbed every `*.html` under `frontend/`, walked the whole venv and took `torch/utils/model_dump/skeleton.html` as an entry. The file watcher walked it too.
* `vite.config.ts`: `optimizeDeps.entries: ['index.html']` and `server.watch.ignored` for `.venv`, `venv` and `dist`. The production build is unchanged.
* Measured with headless Edge on a fresh dependency cache (`vite --force`), time until the login form appears: first visit 165,957 ms before, 1,590 ms after. Reloads are about 0.4-1.2 s either way.
* `frontend/.venv` was left in place (not deleted without owner approval). Nothing in the repo uses it.

## 2026-11-25 - Chat: no "Generation interrupted. / Retry" box under failed answers; CI template restored

* `ChatMessage` no longer draws the amber "Generation interrupted." box with a Retry button under `error` and `interrupted` answers. The answer text already says it could not answer, so the box repeated it. Removed with it: the `onRetry` prop and the `lastUserPromptRef` it read in `ChatPage`. The "Generation Paused" badge and Regenerate stay. New vitest `failedAnswer.test.tsx`.
* `.env.example` is restored at the repository root. Commit `ff06325` deleted it, which broke CI's `compose` job (`sed: can't read .env.example`). `RAG_DENSE_EMBEDDING_PROFILE=minilm` is now uncommented, because `docker-compose.prod.yml` reads it (`test_template_covers_every_compose_variable` failed without it). It is the same default as Compose and `config.py`. The file holds placeholders only.
* `chatRetry.ts` (`retryRequestFor`) was already unused by the UI and is left as is.

## 2026-11-25 - Settings: admin page sized like the chat app; question language above answer language

* `/admin/settings` uses the chat Settings page's 16px base size and 760px column (`.adm-content>.settings-page`). Measured in the browser, it now equals `/app/settings`.
* `LanguageCard` (chat and admin Settings): Question language comes first, Answer language below it. There is a new vitest for the order.

## 2026-11-25 - Super Admin: System configuration shows the settings the system actually uses

* `GET /api/rag-inspect/system-config` adds the following; existing fields are unchanged:
  * `retrieval_embedding`: the `RAG_DENSE_EMBEDDING_PROFILE` model and dimensions;
  * `answer_model_chain`: the order in which `generate_answer` tries providers and models, last-resort models last.
* `grounding_threshold` now reports `ANSWER_GROUNDING_THRESHOLD`, the real gate. `GROUNDING_THRESHOLD` is read by nothing.
* The page shows:
  * the retrieval model (`BAAI/bge-small-en-v1.5`, 384);
  * the base model, with what it is still used for;
  * the ordered answer models.
* The access-control text is corrected: the admin API key works on `/documents/*`, `/knowledge/brim/*` and `/admin/documents/ingest`, not on `/rag-inspect/*`. Stream sanitisation is now named too.
* Verification:
  * pytest: 6 new tests, 67/67 with the admin security suites;
  * vitest: 369 passed (7 new); `tsc` clean, build passes;
  * browser: 24/24 (rows equal the API; light, dark, 390 px).
* Rollback: revert the commit.

## 2026-11-25 - Super Admin: Settings and Profile open inside the admin portal (frontend only)

* The sidebar Settings row and the account menu now open `/admin/settings` and `/admin/profile`. These render the shared Settings and Profile pages inside the admin shell, instead of leaving for `/app/settings` and `/app/profile`.
* Sign out on the admin Settings page returns to `/admin/login`, via the new optional `SettingsPage.signOutPath`. The chat app is unchanged.
* Verification: vitest 362, `tsc` clean, build passes; browser 83/83 (light and dark, 390 and 1440).
* `redesign.patch` was rebuilt as a layer below the BRIM patch. Rollback order: BRIM first, then redesign; verified byte-exact against HEAD.

## 2026-11-24 - BRIM knowledge folders, Phase 1 (uncommitted)

* **New admin area:** Super Admin â€º Knowledge & AI â€º BRIM, with eight folders (SOM, CC, CI, FI-CA, CM, RAR, Cross-Module Integration, Unclassified). Each shows documents, pages, chunks, stored data and **Preliminary Topic Coverage** (keyword evidence, not verified knowledge), in four levels.
* **Classifier:** deterministic, from chunk text. It reuses `corpus/module_tagger.MODULE_RULES` read-only.
  * Only BRIM-specific strong matches count.
  * The filename only breaks exact ties.
  * Mixed documents go to Cross-Module.
  * Versions: `CLASSIFIER_VERSION` 4, `TAXONOMY_VERSION` 3.
* **Filing pipeline:**
  * `document_processing_service.queue_brim_classification` only enqueues, after the success and failure commits.
  * An in-process worker classifies each document in its own transaction, with a per-document advisory lock and 3 attempts.
  * Content-identity staleness: file hash, status, chunk count and insertion-order range, plus versions.
  * GET endpoints never classify.
* **Migration `0020_document_categories`:** `document_categories`, `document_module_mappings`, `document_topic_evidence`, all cascading on document delete. No existing table is altered.
* **API:** `/api/knowledge/brim` (Super Admin only): GET folders, GET folder, PATCH document folder (audited), POST reclassify (202/409, audited).
* **No change to retrieval, embeddings, chunking, ranking, generation, T-code verification, citations, billing, prompts or auth.**
* **Verification:**
  * 102 new backend tests.
  * Full suite compared with the baseline: no BRIM regression (see the report Â§9).
  * vitest 358, `tsc` clean, build passes.
  * Browser 66/66.
  * Five independent review checkpoints; every Critical and High finding fixed.
* **Incident:** the owner's own backend, running from this tree with `AUTO_MIGRATE` on, applied 0020 to `sap_brim_dev`. The owner kept it.
* **Report and rollback:** `docs/superpowers/specs/2026-11-24-brim-knowledge-folders/`.

## 2026-11-24 - Super Admin UI/UX redesign (frontend only)

* Follow-up: restyled to match the chat workspace (light sidebar, text rows, 55px top bar, flat pages, a plain stats strip, 32/28px buttons) after the owner's review. No behaviour change. Browser: 63/63.
* Follow-up 2: the account menu (avatar, name, email; Appearance and Sign out) moved from the top bar to the bottom of the sidebar, like the chat workspace. It opens upward; compact mode shows only the avatar and opens beside the rail; it sits at the bottom of the mobile drawer. Same logout and redirect. vitest 319 passed (a new test checks it renders in the sidebar, not the header); browser 69/69.

* Super Admin moved to a layout route (`pages/admin/AdminLayout.tsx`) with a fixed sidebar and one URL per section.
  * Sidebar: categories collapse independently, the active category auto-expands, exactly one page is highlighted, compact icon mode, mobile drawer.
  * Header: sign-in switch, User Chat Workspace, notifications from real counts, profile menu with Appearance and Sign out.
  * `AdminDashboard.tsx` removed; its sections moved verbatim into their own pages. Navigation config: `components/admin/shell/adminNav.ts`.
* New Dashboard (`/admin`) showing live counts from existing endpoints only: organisations, individual users, documents and chunks, locked accounts. Each tile has its own loading and error state.
* Organisations page:
  * 5 status tiles; the `?status=` filter lives in the URL.
  * One unfiltered list request, filtered on the client (same rows as the server's equality filter).
  * Action logic unchanged.
* Login lockouts got their own page with UTC-correct timestamps. Documents page has one heading instead of two.
* Styling is scoped to `.adm-shell` (`admin-shell.css`). Charcoal on orange (WCAG AA), brand palette, light and dark mode. `organisation.css` is untouched.
* No backend, API, auth, schema, RAG or billing change.
* Verification:
  * `tsc` clean; `vitest run src` 318 passed (baseline 299; the dashboard markup test was replaced); `vite build` passed.
  * oxlint: no new warnings.
  * Browser: 61/61 checks against a real backend and a throwaway database, in light and dark mode, at desktop, tablet and mobile widths.

## 2026-11-16 - RAG stage architecture: rollout fixes before merge

* `THIN_EVIDENCE_POLICY_ENABLED` now defaults to False (`config.py`); its reach is unmeasured, so thin evidence keeps today's Reference-mode behavior until the owner enables it after measuring on a live corpus. The `test_flag_defaults` expectation, the design spec (dated amendment), `DEPLOYMENT.md`, `KNOWN_ISSUES.md` (RAG-STAGE-006) and `IMPLEMENTATION_MAP.md` were updated to match.
* `backend/tests/conftest.py` blanks every provider and web-search key (settings and process environment) before any service is imported, so no test can reach a live provider; new `backend/tests/test_no_live_provider_keys.py` (failed before the guard, passes now). `KNOWN_ISSUES.md` RAG-STAGE-007 fixed. The two tests that used to fail only with the local `.env` now pass.
* `DEPLOYMENT.md`: added the single-part-question corrective-confidence caveat.
* Verification (offline, `-m "not live"`): 226 passed (rag-stage and pipeline suites), 105 passed + 2 failed (DB), 23 passed + 1 failed (DB), 52 passed + 9 errors (DB), capacity suite 19 passed + 2 failed (DB) with one DB-dependent test hanging and deselected. All failures, errors and the hang need PostgreSQL, which was down (blocked, not passed). Not changed: relevance floor, corrective-passage rescoring, lightweight-path default, `answer_quality_evaluator.py`. Nothing committed. Details: `NEXT_SESSION.md`.

## 2026-11-14 - RAG stage architecture (trace, evidence quality, adaptive router, corrective retrieval, thin-evidence policy, optional cross-encoder)

* New `backend/app/services/rag_stages/` package wired into `rag_service._answer_pipeline`, behind `RAG_STAGE_TRACE_ENABLED`, `EVIDENCE_QUALITY_ENABLED`, `ADAPTIVE_RAG_ROUTER_ENABLED`, `CORRECTIVE_RETRIEVAL_ENABLED`, `THIN_EVIDENCE_POLICY_ENABLED` (default on) and `CROSS_ENCODER_RERANK_ENABLED` (default off); a flag off restores that stage's previous behavior. Tuning settings and the cross-encoder image-bake step are in `DEPLOYMENT.md`.
* Behavior changes: thin evidence now forces strict grounding for that request, and with no usable passage after the corrective retry and web fallback the reply is a plain abstain (`source_type` `insufficient_evidence`, free like a refusal; `FREE_SOURCE_TYPES` in `thin_evidence.py` is used by `api/messages.py`). Simple SAP questions are exempt. `llm_service`/`rag_service` read `effective_reference_mode()` instead of `settings.REFERENCE_MODE_ENABLED`. `QueryRoutingDecision` has a new optional `retrieval_mode`.
* `backend/tests/conftest.py` pins the five default-on flags off for every test (session- and function-scoped), opt-in fixture `rag_stages_on`. Added after a bisect showed module-scoped fixtures in `test_bp_block_regression.py` ran with the flags on (and evidence reorder broke citation order; `assess_evidence` now preserves the reranker order).
* `citation_evaluator.py` and `followup_evaluator.py` treat `insufficient_evidence` like a refusal (`test_evaluation_abstain_scorers.py`, 4 tests). `answer_quality_evaluator.py` (about line 180) has the same gap and was not touched (owner's uncommitted edits).
* New tests: `test_rag_stage_trace`, `test_rag_evidence_quality`, `test_rag_adaptive_router`, `test_rag_corrective_retrieval`, `test_rag_thin_evidence_policy`, `test_rag_cross_encoder`, `test_evaluation_abstain_scorers`.
* Verification (offline, `-m "not live"`): 167 passed (new files + hot-path/scholar-latency/adaptive-pipeline/reference-mode); 75 passed, 1 failed (database connection, blocked) for bp-block/token-savings/chat-modes/intent/generation-unavailable/stream-authorization; 55 passed, 2 failed (environment-dependent: local `.env` key settings), 9 errors (`test_query_router` PostgreSQL fixture, blocked); evaluator suites 42 passed. PostgreSQL was down, so no database, cross-tenant, live-provider, Docker or real-corpus run; offline timing not run; real cross-encoder never loaded; no quality or latency claim. Nothing committed. Details and deferred minor findings: `NEXT_SESSION.md`.

## 2026-11-13 - SAP BRIM RAG evaluation integrity

* The RAG audit confirmed the core architecture already exists: access-filtered dense/BM25/identifier retrieval with RRF, reranking, evidence selection, claim/citation verification, fallbacks, and shared Scholar stream/non-stream pipeline. No duplicate services or auth/tenant behavior were introduced.
* `retrieval_evaluator.py` now scores Recall@5/10, MRR, and nDCG@10 only with independently reviewed document/page labels; retriever-generated chunk IDs are ignored. Keyword matching is named a proxy. `run_evaluation.py --dataset <reviewed.jsonl>` accepts custom reviewed datasets, marks unsupported metrics `NOT ESTABLISHED`, records safe run provenance (timestamp, commit, dataset/prompt hashes and whitelisted settings), and only writes a baseline when explicitly requested.
* `answer_quality_evaluator.py` no longer derives fake claim rates from a scalar grounding score, uses Scholar's audited claim counts when available, excludes non-material statuses, requires exact evidence excerpts for identifier precision, and excludes empty denominators from refusal/identifier scores. Missing external judge output is no longer replaced with a heuristic score labeled as an LLM judge. Key-fact token overlap remains explicitly a proxy.
* Verification: focused offline evaluation and dataset selection **38 passed**; Python compilation passed. No live provider/database benchmark was run. Independent SME relevance labels and corpus version are still missing, so quality metrics remain `NOT ESTABLISHED`. See `NEXT_SESSION.md` for the full handoff and blockers.

## 2026-11-11 - Production readiness (deployment audit)

* Forced production defaults in the prod compose file, hardened Caddy container, `preflight --expect-production`, Redis-outage degradation in the rate limiter, hashed published-secret denylist, `scripts/production/` (validate, deploy, backup, cron, restore rehearsal), CI workflow, deployment docs. Details and open owner actions: NEXT_SESSION.md.

## 2026-11-11 - One env template

* `.env.example` is now the production template; `.env.production.example`, `.env.staging.example`, `.env.e2e.example` removed. Docs, staging scripts, `.gitignore` and `test_deployment_config.py` / `test_single_env_file.py` updated (37 passed). Local development uses the example in SETUP.md 4.4.

## 2026-11-06 - Deployment fixes: stale test fakes, compose health ordering, rollback and key-rotation docs

* The 10 failing backend tests were stale fixtures, not application defects: the sign-up fakes did not supply the database default `preferred_language` (a real commit + refresh does), and the login fake session lacked `execute`, which the token-wallet top-up calls on sign-in and `/me`. Fixed in `test_audit_access.py`, `test_audit_auth.py` and `test_security_audit_characterization.py`; no test was skipped or deleted and no production code changed for this.
* `docker-compose.prod.yml`: `web` now waits for the backend to be `service_healthy` (was a plain start-order dependency); asserted in `test_deployment_config.py`.
* `DEPLOYMENT.md`: `REGISTRATION_ENABLED` row, a Roll back section, and the Groq/Gemini/OpenRouter keys committed in `685bb31` named for rotation (no values; history not rewritten).
* Verified: `pytest backend/tests -m "not live"` with providers disabled 886 passed, 2 skipped, 7 deselected; Vitest 271 passed (47 files); `tsc -b` and `vite build` clean; `npm audit --omit=dev` 0 vulnerabilities; `docker compose config` valid; both Dockerfiles pass `docker build --check`; Caddyfile validated with `caddy validate` (open and basic_auth); all 15 migrations applied to a fresh disposable database, `downgrade -1` and re-upgrade worked, and the temp database was dropped.
* Not verified: Docker image builds and the running stack (C: has about 1.6 GB free; the backend image installs PyTorch), HTTPS issuance, chat streaming through Caddy, any live Groq/Gemini/OpenRouter call, upgrading an existing populated database, and a browser session.

## 2026-11-06 - Question language setting

* Settings > Language now has a **Question language** dropdown beside Answer language, with a first option "Same as answer language" (the old behaviour, and the default). New nullable column `users.question_language` (migration `0015_question_language`, additive), `PATCH /api/auth/me/question-language` (`{language: code|null}`, 422 for unknown codes), `question_language` on the user response, and `languages.question_language_of()`. `api/messages.py` (Sprint stream and Scholar stream) translates the question to English from the question language instead of the answer language, so a user who reads English answers but types Telugu is no longer refused as off-topic.
* Tests: `test_languages.py` + `test_company_info.py` 30 passed; Vitest 47 files / 271 passed; `tsc -b` and `vite build` passed. Not run: the migration on a real database (the next backend start with `AUTO_MIGRATE=true` applies it; additive) and a browser check of the two dropdowns. Translation quality depends on the live model and was not exercised.

## 2026-11-06 - Questions about Clyptus are answered, not refused

* The SAP-only classifier refused "What is Clyptus?" in Sprint and Scholar. New `backend/app/services/company_info.py` detects questions about Clyptus / Clyptus.AI or "who built you" and returns a fixed profile taken from the landing page's About text (no model call, so nothing is invented). Hooked into `_sprint_route`/`_sprint_result`/the Sprint stream in `api/messages.py` and the scope gate in `rag_service._answer_pipeline`; stored `source_type` is `conversational`. Turns with attachments are unaffected; unrelated off-topic questions are still refused.
* Owner action: the profile text lives in `COMPANY_ANSWER`; edit it there (and the landing page) if the company description changes.
* Tests: new `backend/tests/test_company_info.py` 22 passed; `test_chat_modes`, `test_sap_restriction`, `test_query_router` 34 passed (providers disabled, no live calls). Not checked in a browser or against the live LLM; the HTTP streaming path was exercised only through the shared route helper, not an end-to-end request.

## 2026-11-05 - Staging controls, secure refresh, AI stream reliability, regression coverage

* Closed public individual registration by default in backend configuration and the frontend build; the API remains authoritative. Staging uses Basic auth on every route except `/health`, a loopback web bind, separate Compose project/volumes, and a staging preflight.
* Added `.env.staging.example`, safe secret initialization, isolated staging deploy/public-bind/load/recovery scripts, `docs/STAGING_DEPLOYMENT.md`, a local fake-provider E2E Compose overlay, and Playwright browser specs. Deployment and recovery scripts do not delete volumes or DBs.
* Frontend refreshes once through the rotating HttpOnly cookie endpoint after an authenticated 401, deduplicates concurrent refreshes, and preserves cached login state across temporary network/5xx startup failures.
* LLM paths now share request deadlines and SDK timeout caps; stream errors after partial output stop without provider-switch concatenation; truncation continuation stays on the originating model; cancelled SDK streams are closed; provider error logs omit response bodies; messages, history, attachment text, and provider prompts observe configured limits.
* Evidence: focused backend AI/deployment suite 71 passed; refresh-token suite 30 passed; broader auth/RAG/query selection 110 passed; conversation-memory suite 19 passed; provider fallback module with explicit disabled sentinel 9 passed; frontend 39 files / 249 passed; `tsc -b && vite build` passed; Playwright listed 3 tests. A first broad run had invalid provider isolation because empty environment values did not override `.env` (whether any request was billable is unknown). A later safe non-live backend run passed 112 tests / deselected 7, then stopped on a local PostgreSQL fixture setup error. No full backend count is claimed. Docker Engine was unavailable, so Docker image build, fresh Compose DB creation, browser run, load, and recovery remain unverified. No live server, push, or data deletion occurred.

## 2026-11-04 - Deployment readiness: production Docker stack, env templates, same-origin API

* Owner request: "make the project deployment ready, make the instructions clear, write correct .env example files, then push to main" (vamshiyadav-06/SAP_chatbot).
* Blocker fixed (KNOWN_ISSUES FE-001, audit F-11): the SPA called the hard-coded `http://localhost:8000/api`. New `frontend/src/services/apiBase.ts`: `VITE_API_BASE_URL` at build time, default same-origin `/api`; `api.ts` and `RAGInspectorPanel.tsx` use it; `apiGetChats`/`apiGetDocuments` build query strings with the existing `withQuery` instead of `new URL()` (which throws on a relative base; page 0 / status "all" still omitted). `vite.config.ts`: dev/preview proxy target `VITE_DEV_API_PROXY_TARGET` (default `http://localhost:8000`); the build CSP `connect-src` no longer lists `localhost:8000` (only `'self'` plus an absolute API origin if configured). "Cannot reach the server" message no longer names localhost.
* New production stack: `docker-compose.prod.yml` (project `sap_brim_prod`; `postgres` and `backend` unpublished; `web` on 80/443; json-file log rotation), `backend/Dockerfile` (python:3.12-slim, CPU-only torch, embedding + RapidOCR models baked in so the non-root user never writes to site-packages, `HF_HUB_OFFLINE=1`, `APP_UID` build arg, healthcheck on `/health`, CMD = `alembic upgrade head` then one uvicorn worker), root `.dockerignore` (allowlist: only `backend/`, no `.env`, tests, evaluation or snapshots), `frontend/Dockerfile` (node:22-slim build, caddy:2-alpine), `frontend/Caddyfile` (automatic HTTPS for `APP_DOMAIN`, `/api/*` with `flush_interval -1`, `/health`, SPA fallback, CSP `frame-ancestors 'none'`, `microphone=(self)` for voice input, HSTS except on localhost, immutable `/assets`), `frontend/.dockerignore`. Compose sets `AUTO_MIGRATE=False` and `TRUSTED_PROXIES=172.16.0.0/12,10.0.0.0/8,192.168.0.0/16` (uvicorn 0.54 accepts CIDR).
* Env templates: `.env.example` restructured for local development (required values listed first; keys and values unchanged); new `.env.production.example` (server: `COMPOSE_FILE`, `APP_DOMAIN`, `ALLOWED_ORIGINS`, `APP_UID`, ports, `DATABASE_URL` host `postgres`, `ENVIRONMENT=production`); new `frontend/.env.example` (`VITE_API_BASE_URL`, `VITE_DEV_API_PROXY_TARGET`). `.gitignore` allows `.env.production.example`.
* Startup guard (`config.security_settings_errors`): with `ENVIRONMENT=production` the backend refuses a `change-me`/`change_me`/`changeme` password in `DATABASE_URL` or `SUPER_ADMIN_PASSWORD` (the template DB password would otherwise silently become the real one on first volume init). Development is unchanged.
* Docs: new `DEPLOYMENT.md` (server requirements, Docker install, `.env`, start, knowledge base by backup restore or ingestion + tiers, smoke test, updates, backups with cron, secret rotation, capacity, troubleshooting, other hosting options, go-live checklist). README (Docker support, Deployment, structure, known limitations, org member passwords), SETUP.md (Â§1, Â§4 table, Â§8, Â§10 proxy, Â§11 sign-up is open and `INVITE_CODE` is gone, Â§14, Â§15 points to DEPLOYMENT.md, troubleshooting), `docker-setup/README.md`.
* Restore commands rehearsed on a scratch database `sap_brim_ai_deploycheck` (schema-only dump of `sap_brim_ai_test`, database created like the init script with `vector` installed by the superuser): `pg_restore --no-owner --role=sap_brim_ai --no-comments --exit-on-error` exit 0, 20 tables owned by `sap_brim_ai`; scratch database dropped afterwards. `pg_dump -U sap_brim_ai` works without the superuser (the local volume's superuser is `postgres`, not the template's `sap_assistant`). pgvector 0.8.7 is not a trusted extension, hence the superuser restore with `--role`.
* Smoke test (no image build): real `frontend/Caddyfile` + built `dist` in `caddy:2-alpine` (v2.11.7), `backend` alias via a socat container to a host backend in `ENVIRONMENT=production` on the `_test` database: `/` 200 with the security headers and no HSTS on localhost; `/organisation/login` served `index.html`; `/assets/*` immutable; `/api/auth/me` 401 through Caddy vs 400 "HTTPS is required" direct (forwarded HTTPS trusted); HTTP 308 to HTTPS; SSE `processing-stream` first event at 0.45 s, ping at 12.4 s. Containers, network and pulled images removed; smoke backend stopped. An unrelated backend already listens on 127.0.0.1:8000 (owner's dev server, left running); the first smoke attempt hit it with unauthenticated GETs only. Vite dev proxy (`VITE_DEV_API_PROXY_TARGET` to a development-mode smoke backend): `/api/auth/me` 401, SSE first event 1.4 s, ping 12 s later (streams, not buffered).
* Tests: new `backend/tests/test_deployment_config.py` (22: templates, compose structure, Dockerfile/Caddyfile/.dockerignore, placeholder guard) and `frontend/src/services/apiBase.test.ts` (8); `projectApi.test.ts` now expects the relative URL. Backend: deployment + env-file + audit-auth + security + scholar-latency + auth-isolation 81 passed. Frontend: Vitest 34 files / 212 passed; `npm run build` passed; oxlint on changed files: 1 pre-existing warning. `docker compose -f docker-compose.prod.yml config --quiet` and `docker compose config --quiet` exit 0; `caddy validate` valid for `localhost` and a public domain; `caddy fmt` no changes.
* Not verified (KNOWN_ISSUES DEPLOY-001): building the two images (C: had about 4 GB free; Docker Desktop's disk is on C:), Let's Encrypt issuance, `knowledge_base` write permission for the container user, a full `docker compose up` on a server.
* Before this change, the pending feature work was committed as `1b43069` (single-parent: the in-progress merge of Clyptus-Soft main was finished with `git merge --quit` so commit `685bb31`, which holds provider keys in `.env.example`, is not linked into the public repository). Full offline backend suite on that commit: 684 passed, 12 failed, 2 skipped, 7 deselected; the 12 are TEST-003/TEST-004 plus 2 Tavily image tests that fail only with `WEB_FALLBACK_ENABLED=false` (pass without it) and `test_rag_query_with_attached_document` (needs an LLM key; added to TEST-003).

## 2026-11-04 - One-click organisation sharing ("Org" button, Share dialog); no like needed

* Owner request, design approved in chat ("yes"): organisation users no longer like an answer before sharing it to the Knowledge Hub; sharing is in the Share dialog and in a one-click "Org" button next to Regenerate. Choices made in the approved design: a disliked answer can be shared; no confirmation step (the sharer or an org admin can remove it from the hub).
* Backend: `POST /api/org/knowledge` no longer requires `feedback == "up"` (the 400 "Like this answer before sharing it." is gone); still own assistant answers only (400), 409 if already shared, and sharing still counts as the sharer's like in the hub. The chat rating is not changed by sharing.
* Frontend: `orgShareState` drops the `feedback` input (shareable = organisation user + stored assistant answer that is not error/interrupted/refusal/security_policy). `ChatMessage`: "Org" button (building icon + "Org") after Regenerate in the answer action row, on every shareable answer (also older ones without Regenerate); spinner while sharing; then a green "Shared" mark plus a "View in Knowledge Hub" link under the row; errors under the row. The old like-gated "Share to organisation" button under the answer is removed. `SharePromptModal` takes `organisation={shared, sharing, error, onShare}` and shows a "Share with your organisation" section with "Share to Knowledge Hub" (same handler and state). Knowledge Hub empty state and the portal benefit text no longer mention liking. Docs: `docs/ORGANISATION_PORTAL.md` rule row ("One-click share"), API row and chat paragraph.
* Found while checking screenshots: `index.css` `a{color:inherit;text-decoration:none}` (unlayered) also overrides Tailwind on links (added to KNOWN_ISSUES UI-001); the hub links put their styling on an inner span.
* Tests (RED first): `test_org_knowledge.py` (unliked and disliked answers share with 201 and keep their rating; someone else's answer, the user's own question and an unknown id give 400); `orgShare.test.tsx` rewritten (11: state without a like, Org button after Regenerate and on older answers, none for individual users, Shared + hub link with span styling, old button gone, Share dialog section shown/shared/error/absent); `KnowledgeHubView.test.tsx` empty-state steps. Results: backend `test_org*.py` 78 passed; Vitest 33 files / 204 passed; `tsc -b` clean; `vite build` passed; no new oxlint warnings; `git diff --check` clean. Checked with static headless-Chromium screenshots (light/dark), not in the running app.

## 2026-11-04 - Answer header alignment ("Regeneration #n" badge)

* Owner request: "Regeneration #1 set the button alignment correctly".
* Found with headless-Chromium screenshots of `ChatMessage` (built CSS, 390/600/900px, light/dark, admin and regular user):
  * the header row used `items-center`, so when its badges wrapped (narrow window, or the admin badges) the "Saved ~n tokens" badge sat between the two lines instead of level with "Clyptus.AI";
  * the "Regeneration #n" badge was the only square (`rounded`) badge with tighter padding, and could wrap;
  * the admin Grounding badge (a `<button>`) rendered at 16px because `index.css` `button{font:inherit}` beats Tailwind's `text-xs` (KNOWN_ISSUES UI-001), which pushed the admin badges onto two lines.
* Fix (`components/chat/ChatMessage.tsx`, `components/chat/GroundingScoreBadge.tsx`): header row `items-start` with 24px first line (name `leading-6`, saved badge in an `h-6` box); regeneration badge is a one-line pill like the other badges (`rounded-full px-2.5 gap-1.5 whitespace-nowrap shrink-0`, icon `aria-hidden`); Grounding badge's text size moved to its label span. Side effect: the name row is now 24px tall for every message (was 16px without badges), so the header no longer grows when a badge appears.
* Tests: `components/chat/answerHeader.test.tsx` (4; three failed before the fix, the grounding one re-checked against the old file). Vitest 33 files / 199 passed; `tsc -b` clean; `vite build` passed; no new oxlint warnings (`ChatMessage.tsx:168` refs warning predates this); `git diff --check` clean. Checked in screenshots only, not in the running app.

## 2026-11-04 - Chats saved in projects (server-side projects); answers keep generating until Stop

* Owner request, design approved in chat ("yes": server-side projects).
* Task 1 root cause: projects lived only in the browser (`projectService` + localStorage) with no link to any chat; the project page's "New chat"/"Start Chat" opened an ordinary chat at `/app`, so nothing was ever grouped despite the page saying so.
  * Backend: migration `0009_projects` (additive, idempotent): `projects` (user-owned, ON DELETE CASCADE) and `chats.project_id` (FK ON DELETE SET NULL, index; FK in the migration only, like `users.organization_id`). `api/projects.py`: `GET/POST /api/projects`, `PATCH/DELETE /api/projects/{id}` (another account's id: 404; delete keeps the chats). `POST /api/chats` accepts `project_id` (own project only, else 404); `GET /api/chats?project_id=`; `ChatResponse`/`ChatListItem` return `project_id`.
  * Frontend: `projectService` now uses the API and copies browser-saved projects to the server once (oldest first, each removed locally once stored; invalid ones dropped; the untouched old sample skipped); `PROJECTS_CHANGED` event keeps the sidebar and project page in step. Project page lists its chats (`ProjectChatList`) and "New chat" opens `/app?project=<id>`; ChatPage creates the first chat in that project and shows "New chat in project X" (an id that is not the user's project falls back to an ordinary chat). Project chats stay in the normal chat list.
* Task 2 root causes (from the code): the Sprint/Scholar switch called `handleStopGeneration`; changing chats (including New chat) aborted the request; the backend's SSE generator stopped when the client disconnected, so nothing was saved; leaving the page showed no pending answer on return; in a hidden tab the 20 ms reveal ticker was throttled to as little as one tick per minute.
  * Backend: `services/detached_stream.py` runs each answer generator in its own thread (context variables carried over) and feeds the response through a queue, so the answer finishes and is saved after a disconnect. Both stream handlers issue the stream id up front and wrap their generator; `save-partial` (sent by Stop) calls `stream_cancellations.cancel`, and the runner closes the generator before its next event. Limits: KNOWN_ISSUES STREAM-001.
  * Frontend: mode switch no longer stops an answer; ChatPage detaches the on-screen stream on chat change or unmount instead of aborting (callbacks only update the page while their stream is still active, and a chat created after the user left no longer pulls them back); `answersInProgress` tracks running answers per chat (text, stream id, abort) so a reopened chat shows "Still generating this answerâ€¦", reloads when it arrives, shows a background failure once, and Stop there saves the partial answer; `revealStep` shows everything at once while `document.hidden`.
* Tests (RED first): backend `test_projects.py` (10) and `test_detached_answers.py` (5; the disconnect test failed against the old wiring: the Sprint answer was not saved); frontend `answersInProgress.test.ts`, `reveal.test.ts`, `projectService.test.ts`, `ProjectChatList.test.tsx`, `projectApi.test.ts`; `userStorage.test.ts` lost its five localStorage-project cases (moved: account scoping and the customised sample are in `projectService.test.ts`, server isolation in `test_projects.py`); `AppLayout.test.tsx` mock updated.
* Verification: full backend `pytest backend/tests -m "not live"`: 683 passed, 11 failed, 2 skipped, 7 deselected; all 11 are listed in KNOWN_ISSUES (TEST-002, TEST-003, TEST-004, Tavily environment, `test_15` live call; `test_streaming_path_a_greeting` re-run: `'conversational' == 'direct_llm'`, TEST-004). Vitest 32 files / 195 passed; `tsc -b` clean; `vite build` passed; oxlint: no new warnings (ChatPage's two earlier warnings are gone; the remaining ones in AppLayout, ProjectPage and ProjectModal predate this change); `git diff --check` clean. Not covered by an automated test: ChatPage's wiring of the store (no DOM test environment). Not checked in a browser.

## 2026-11-04 - Organisation: admin-set member passwords, Knowledge Hub and Admin Dashboard in the menu

* Owner request, design approved in chat (both recommendations: the member still chooses their own password at first sign-in; one label, "Knowledge Hub").
* Root cause of "members cannot get to the hub": commit `10b0b2b` (2026-11-03) removed the sidebar Organisation link for every account, so an organisation member who opened a chat had no way back to `/app/organisation`.
* Sidebar (bottom section, next to Guide/Settings) and profile menu: organisation accounts get **Knowledge Hub** (`/app/organisation`, `end` match); owners and admins also get **Admin Dashboard** (`/app/organisation/admin`). Individuals and the Super Admin are unchanged (no organisation shortcut). The top bar titles for those pages now read "Knowledge Hub" / "Admin Dashboard".
* Member credentials: `POST /api/org/admin/members` now requires `password` (new `MemberPasswordIn`: 12-72 characters, at most 72 UTF-8 bytes) and returns only `{member}`; `POST /api/org/admin/members/{id}/reset-password` takes `{password}` and returns the member. `must_change_password` stays true for both, sessions are still revoked on reset, and the password is never returned, logged or audited. Rate limit, owner-only admin grants, duplicate-e-mail 409 and cross-organisation 404 unchanged. The activation-code flow for organisation owners is unchanged.
* UI: Add member and Reset password dialogs take the password (shared `MemberPasswordField` with a show/hide toggle; `validateMemberPassword`); the one-time "copy this temporary password" popup is gone from the members panel (`OneTimeSecret` is still used for activation codes). Contract updated in `docs/ORGANISATION_PORTAL.md`.
* Tests (RED first): `backend/tests/test_org_accounts_and_admin.py` (admin-chosen password, never echoed or logged, 4 invalid-password cases, reset with a chosen password, rejected reset changes nothing); `frontend/src/layouts/AppLayout.test.tsx` (per-role sidebar links); new `frontend/src/components/organisation/OrgMembersPanel.test.tsx`.
* Verification: backend `test_org_*` (4 files) + `test_audit_access`, `test_audit_auth`, `test_auth_and_isolation`, `test_security`: 128 passed, 1 failed (`test_f06_memory_backend_caps_keys_and_expires_buckets`, KNOWN_ISSUES TEST-002, host uptime; fails alone too). Vitest 27 files / 180 passed; `tsc -b` clean; `vite build` passed; oxlint on changed files shows only pre-existing `AppLayout.tsx` warnings (lines 83-144); `git diff --check` clean. Not checked in a browser.

## 2026-11-04 - Token savings stored per answer, shown per chat and per account ("B")

* Owner-approved design B. Alembic `0008_message_token_usage` (additive, idempotent, after the merge's `0007`) adds `messages.tokens_used` and `tokens_baseline`. Both streaming handlers compute `meter.summary(...)` before persisting (same figures as before; moved up) and store them with the answer, including the interrupted-answer upgrade path. Non-streamed and older answers stay NULL; nothing is estimated after the fact.
* `MessageResponse.token_usage` (`{used, baseline, saved}`, `saved = max(0, baseline - used)`, `schemas.message.stored_token_usage`) is returned by `GET /chats/{id}/messages`, so the answer badge survives a reload. New `GET /api/auth/me/token-savings` -> `TokenSavingsSummary {answers, used, baseline, saved}` over the caller's own chats (SQL `greatest(baseline - used, 0)` per answer, so an answer that saved nothing counts 0).
* UI: `ChatSavingsLine` ("~N tokens saved in this chat", above the conversation, hidden at 0) and `TokenSavingsCard` in Settings ("~N tokens saved Â· Across M answers Â· P% fewer tokens than other AI chatbots would use"; loading/error states). Helpers `chatSavings`, `accountSavingsText` in `components/chat/tokenSavings.ts`; `apiGetTokenSavings`.
* Tests (RED first): `backend/tests/test_token_savings_storage.py` (6: Sprint and Scholar store, history field, account total isolation and zero, migration) and `frontend/src/components/chat/tokenSavingsTotals.test.tsx` (9). Backend regression over 10 message/stream/auth files: 98 passed. Vitest 26 files / 173 passed; `tsc -b`; `vite build`; oxlint shows only pre-existing warnings. Not checked in a browser (needs a signed-in session against the backend).
* Answer cache ("C") is specified, not built: `docs/superpowers/specs/2026-11-04-answer-cache-design.md`, awaiting owner review. Scholar history trimming ("A") was offered and not chosen.

## 2026-11-04 - Sign-in pages: no back links, no dot texture, password hint above the button

* Owner request. Removed "Back to home" from `/login` and "Back to Organisation Portal" from the organisation sign-in pages (the logo links home). `OrgAuthLayout.backTo` is now optional with no default; only the change-password page passes it, and only when the change is voluntary ("Back to workspace"), since that page has no other way back.
* Removed the grey dot-grid background (`.auth-split-org` background rules); the shared `.auth-split` glow remains.
* Organisation sign-in: "First sign-in? Use the temporary password ..." moved from below the button to the password field's helper text (`.auth-hint`, `aria-describedby="org-login-password-hint"`), so "Sign in to workspace" closes the form; `.org-auth-hint` CSS removed.
* Tests (RED first, 4 failing): `LoginPage.test.tsx`, `OrgLoginPage.test.tsx`, `organisationTheme.test.ts` (no dot texture). Vitest 25 files / 164 passed; `tsc -b`; `vite build`; oxlint (one pre-existing `LoginPage` warning). Headless-Edge screenshots of `/organisation/login` and `/login` at 1440x900 reviewed. Dark mode not checked.

## 2026-11-04 - Organisation sign-in: own design; no more bounce to the individual side

* Root cause of "organisation login redirects to the user login": `OrgLoginPage` sent every signed-in user to `postSignInPath(user)`, so an individual who was signed in (e.g. after testing sign-up) landed on `/app` the moment `/organisation/login` opened, before any credentials. New `accountRouting.orgSignInDecision`: only organisation accounts are forwarded; a signed-in individual stays on the form with a "You're signed in as ... with an individual account" notice, and signing in switches the session (the previous individual token is overwritten locally and expires on its own within 15 minutes; it is not revoked).
* Contributing: `PublicNav` "Sign in"/"Sign up" always went to `/login`. On `/organisation*` it now shows Sign in -> `/organisation/login` and Request access -> `/organisation#request` (no Sign up; organisations get codes). `OrganisationPortalPage` scrolls to the URL fragment (router links do not), honouring reduced motion. Settings "Log out" went to `/login` for organisation members; `signOutPathFor(user)` now drives Settings, `AppLayout` and `OrgChangePasswordPage`.
* Redesign (owner-approved): `OrgAuthLayout` no longer reuses the individual `LoginVisual` (BRIM flow). New `components/organisation/OrgVisual.tsx` (members -> shared Knowledge Hub, topic chips, a shared answer with likes; theme-aware through the `--lv-*` tokens), dot-grid `auth-split-org` background, quote plus three proof points (`.auth-points`, hidden below 760px viewport height). `OrgLoginPage`: building badge + "ORGANISATION SIGN-IN", "Sign in to workspace", first-sign-in hint about the temporary password, and two full-width exit rows (activation code, personal sign-in). Activate and change-password pages inherit the layout with their own quotes.
* Tests (RED first, 8 failing): `accountRouting.test.ts` (`orgSignInDecision`, `signOutPathFor`), `PublicNav.test.tsx` (organisation context), new `OrgLoginPage.test.tsx`. Vitest 25 files / 160 passed; `tsc -b`; `vite build`; oxlint clean on the changed folders. Headless-Edge screenshots of `/organisation/login` (1440x900, 1366x768), `/organisation/activate` and the portal nav were reviewed; the art's grid patch, a broken avatar stack and cramped two-column exit cards were fixed after the first screenshot. Not verified: dark mode (first visits default to light and the screenshot tool cannot set the stored preference), true phone width (headless Edge clamps the window to about 500px; `/login` clips identically), and the real sign-in round trip against the backend.

## 2026-11-04 - Landing page: no section number on "What is Clyptus.AI"

* Removed the `01` (`.section-index`) beside the "WHAT IS CLYPTUS.AI" label (`LandingPage.tsx`, owner request). It was the only section number on the landing page; the numbered pipeline steps (01-06) and pillars (01-04) are lists and stay. The `.section-index` CSS is still used by `FeaturesPage`. New `LandingPage.test.tsx` (failed first). Vitest 24 files / 152 passed, `tsc -b`, `vite build`, oxlint clean. Not checked in a browser.

## 2026-11-04 - Individuals sign up directly; codes only for organisations

* Owner decision (F-01): the "Self-registration is disabled. Ask an administrator for an account." error is gone. `REGISTRATION_ENABLED` now defaults to `true` (kept as an emergency switch; when `false` the message is "Sign-up is temporarily unavailable."). The local `.env` does not set it, so the default applies.
* Removed the individual `INVITE_CODE` gate everywhere: setting, startup validation, `UserRegister.invite_code`, the optional "Invite code" field on the Create Account tab, `apiRegister`/`AuthContext.register` parameter, its CSS and README/`.env.example` rows. An `invite_code` sent by an old client is ignored (pydantic default). A leftover `INVITE_CODE` in an `.env` is ignored (`extra="allow"`).
* Individual password minimum 12 -> 8 (`UserRegister`, `LoginPage` `PASSWORD_MIN`). Unchanged at 12: organisation activation/owner and member passwords (`schemas/organisation.py`, `orgFormat.ts`), `ChangePasswordRequest` (only the organisation forced-change page uses it; individuals have no change-password UI), `SUPER_ADMIN_PASSWORD`.
* Organisation flow unchanged: Super-Admin activation codes, organisation accounts rejected at `/api/auth/login`.
* Tests: `test_audit_access.py` registration section rewritten (open by default, no code, leftover `INVITE_CODE` ignored, emergency switch, 7 vs 8 characters, sign-up never creates an organisation/admin account); `LoginPage.test.tsx` (8-72 hint, no invite field). RED observed first (3 backend, 2 frontend failures for the expected reasons).
* Follow-up (owner decision, same day): sign-up no longer signs the user in. `POST /api/auth/register` returns `UserResponse` (201) with no `access_token`; the session starts only at `/api/auth/login` (its IP rate limit, lockout and audit). `AuthContext.register` stores nothing; `LoginPage` clears the password and goes to `/login?mode=login&created=1`, which shows "Account created. Please sign in." (`.auth-notice`, `role="status"`) with the e-mail kept; switching tabs drops `created`. API contract change: any client that used the sign-up token must now call login. All existing backend tests already registered and then logged in, so none needed changes. New tests: `test_audit_access.py` (no token in the response), `test_auth_and_isolation.py::test_sign_up_creates_the_account_but_only_login_starts_a_session` (real `sap_brim_ai_test`; deletes its user), `AuthContext.test.tsx` (no token or profile stored; failures propagate), `LoginPage.test.tsx` (note on the Sign In tab). RED observed first (2 backend, 2 frontend).
* `frontend/src/pages/RegisterPage.tsx` is still dead code (no route, 6-character hint); deleting it was blocked by the session's permission policy, owner can delete it.

## 2026-11-03 - Merge `main` (multi-LLM regeneration, user-login logging) into `updated_the_token_system`; review fixes

* Resolved the in-progress merge of `origin/main` (`f1abb77`) into this branch: 10 conflicted files, all additive (token meter on this side, regeneration/logging on main) except three. `main` itself had committed unresolved conflict markers in `frontend/public/theme-init.js`, `frontend/src/pages/SettingsPage.tsx` and the engineering-memory docs (its merge `9415a68`), so main's frontend did not compile.
* Theme: kept the shared light-theme commit's `theme-init.js` (one-time light migration, global `clyptus-appearance` key that `AppLayout` and `theme.test.tsx` use). Main's `04681ee` had a per-account key that only works with the account-scoped storage reverted on main (`6f63257`); a per-account key read only by Settings would lose the chosen theme on reload. Adapted main's `theme-init.test.ts` and `SettingsPage.test.tsx` to the kept design.
* Answer note: kept this branch's tested disclaimer with the inline Regenerate link; dropped main's duplicate "Note: Regenerate the answer if response is not good." line.
* Bugs fixed in main's regeneration feature:
  * `NameError: regeneration_index` in `_call_groq`, `_call_gemini`, `_call_openrouter` and `stream_answer` (ruff F821): every Scholar answer and every non-streaming Sprint answer failed. The calls now take the argument and `generate_answer`/`generate_completion`/`stream_answer` pass it.
  * No migration for the new `messages.llm_provider`, `llm_model`, `regeneration_count` columns: with Alembic-only schema changes every `Message` query failed with `UndefinedColumn`. Added idempotent `0007_message_llm_tracking`.
  * Regeneration count kept in an unbounded per-process dict; on resend it was keyed by the new prompt's row id, so it never passed 1. Now the replaced answer's stored `regeneration_count` + 1 (survives restarts, same in every worker).
  * Provider/model recorded from a contextvar set inside streaming generators, which Starlette runs step by step in fresh contexts; the fallback then stored a guessed `groq`/`openai/gpt-oss-120b` (also for refusals and memory answers that call no LLM). Now `llm_service.generation_context`/`with_generation_context` bind the regeneration index and a per-request record around every step (as `token_meter.metered` does); the pipeline's own `provider_used`/`model_used` win; unknown stays NULL. `set_current_llm_info` records nothing outside a bound record.
  * `_provider_order` on regeneration appended the preferred provider even when it was `local`, empty or outside `LLM_ALLOWED_PROVIDERS`.
  * `public_done_event` sent `llm_provider`/`llm_model` to regular users, and `regeneration_count` collided with the pipeline's admin-only repair diagnostic (renamed `repair_count`). History reads and the sync response now hide provider/model from non-admins; the badge count stays public.
  * `_invoke_rag_stream`/`_invoke_rag_process` always passed `regeneration_index`, breaking any `stream_query` double without it; it is now filtered by signature like `chat_id`.
  * Logs used `current_user.email` (redacted to `[REDACTED_EMAIL]` by the privacy filter anyway); now the user id. The fabricated "-> New: gemini (...)" target is gone; `_provider_order` logs the real order.
* `docker-compose.yml`: reverted main's `name: sap_projects` to `sap_brim`. The project name decides the volume: `sap_projects` would attach `sap_projects_pgdata` (or collide on the fixed container name) instead of the documented `sap_brim_pgdata`. Machines on the other volume set `COMPOSE_PROJECT_NAME=sap_projects`.
* Tests: new `backend/tests/test_regeneration.py` (10); updated test doubles for the provider-call contract (`test_llm_web_fallback_chain.py`, `test_sprint_small_talk.py`, `test_token_savings.py`), `test_audit_markers.py` allowlist keys, `test_org_activation.py` head revision.

## 2026-11-03 - Chat: live token counter and "tokens saved" popup (branch `updated_the_token_system`)

* New `backend/app/services/token_meter.py`: a per-question `TokenMeter` (estimate: 4 characters per token) that is active only while `metered()` steps an answer stream. It records every external LLM prompt at `llm_service._prepare_external_prompts` and the Gemini/OpenRouter continuations, every reply through `@token_meter.meter_reply` on the provider leaf calls (`_call_groq/_gemini/_openrouter`, `_stream_*`, `classify_answer_style`, `generate_with_primary_model`), the LLM query rewrite (`query_rewriter.py`), and the retrieved passages (`rag_service._answer_pipeline` after `_retrieve_aspect_evidence`, legacy web results).
* Baseline ("other AI chatbots"): one call with the largest system prompt Clyptus sent, the whole conversation unsummarised (`messages._conversation_chars`, SQL sum over all earlier messages), the question, every retrieved passage, and the same answer. `saved = max(0, baseline - used)`. Memory answers and refusals use 0 LLM tokens.
* `api/messages.py`: Scholar and Sprint streams emit `{"type": "usage", "tokens": N}` whenever the running total changes, and the done event carries `token_usage: {used, baseline, saved}`. `public_done_event` passes `token_usage` to regular users as three integers only.
* Frontend: `onUsage` in `streamSSE`; `TokenMeterBadge` on the right of the answer header (counts up with `useCountUp`, ðŸ˜Š/ðŸ˜…, saved amount); `TokenSavedToast` popup when the answer finishes revealing (funny message when nothing was saved); `token_usage` on `Message` for answers streamed in this session only (not stored in the database).
* Follow-up the same day: prompts are staged and counted only when the provider replies (`stage_prompt`, `commit_staged`, `record_reply`), so failed attempts such as 429s, rejected keys and timeouts, and retries on the next model, no longer inflate `used`. With no saving, the badge shows just "ðŸ˜Š ~N tokens" and the popup says "Answered in just ~N tokens!"; the "0 saved" label and the joke were removed at the owner's request. The owner also asked for an always-positive comparison against an unnamed model shown by its last two characters; this was not implemented because those figures would not be measured (see `DECISIONS.md`). Tests: `test_token_savings.py` now 14.
* Second follow-up (owner request): the UI shows only tokens saved, never tokens used. While streaming, the badge reads "ðŸ˜Š Saving tokensâ€¦" with no number; on completion it shows "ðŸ˜Š Saved ~N tokens" counting up from 0. The popup says "You saved ~N tokens! That's P% fewer than other AI chatbots would use for this question." Nothing is shown when the saving is 0. `ChatPage` no longer tracks the running count; the backend still sends `usage` events and `token_usage.used`, and `streamSSE` still parses them, but nothing displays them.
* Third follow-up: the popup did not appear because Sprint saved 0 tokens until a chat passed 20 messages. A throwaway probe confirmed this (real prompt builder, fake Groq client): 0, 4 and 20 earlier messages gave 0 saved. Fix (owner chose real savings): `llm_service._build_sprint_prompt` sends only the latest `SPRINT_VERBATIM_MESSAGES` (6) messages word for word, as plain `User:`/`Assistant:` text instead of a Python list repr. Older messages in the 20-message window are sent as `conversation_memory_service.summary_entry` excerpts (the rolling-summary rule, now shared), merged with the stored summary. Probe after the fix: 20 earlier messages 2,523 used vs 3,520 baseline (997 saved); 60 messages 6,929 saved. Savings start at the 5th question; follow-ups about details from more than 6 messages back rely on 500-character excerpts. Scholar and the stored rolling summary are unchanged.
* Fourth follow-up: the popup now appears after every answer that carries `token_usage`. With a saving it reads "You saved ~N tokens!" ("~1 token" singular; the percentage is at least 1%). Without a saving it reads "No tokens saved for this question." and never shows a 0. The header badge still appears only for a saving and counts up from 1, not 0. No minimum or invented saving is displayed.
* Disclaimer layout pass: an info icon aligned to the first text line (`flex items-start`), `text-xs leading-5`; Regenerate is an inline link-style button that stays on the text baseline and does not break (`whitespace-nowrap`), with a focus-visible ring and a disabled state. Its colour is on an inner span because of UI-001 in `KNOWN_ISSUES.md`. The answer action row gets `-ml-1.5` so the icons line up with the text. Both Regenerate buttons share `handleRegenerate`. Checked in headless-Edge screenshots of the real component with the built CSS, desktop and a 375px frame.
* Answer disclaimer (`ChatMessage.tsx`): under the latest answer (the one with Regenerate), "Clyptus.AI can make mistakes. If you think this answer is not correct, click Regenerate to get a new answer."; "Regenerate" is a button; hidden while streaming. Test `answerDisclaimer.test.tsx` (2).
* Tests: new `backend/tests/test_token_savings.py` (12), `frontend/src/components/chat/tokenSavings.test.tsx` (8), one new `api.test.ts` case.

## 2026-11-03 - Light Mode by default

* Set first-visit HTML, startup script, signed-in workspace and Settings appearance defaults to light. Preserve explicit saved Light/Dark/System preferences and account scoping.
* Added startup-script and Settings render regressions: full frontend suite 103 passed; production build passed; lint exit 0 with existing warnings; whitespace checks passed. Browser visual verification/deployment not performed. Backend and `.env` untouched.

## 2026-11-03 - Resolve five pull / stash conflicts

* Combined upstream auth cooldown/moderation handling and tier logging with local readiness, connection/per-provider failure diagnostics, redacted logs and shorter supported repairs in `llm_service.py`. Retained OpenRouter's supported defaults and fallback behavior; no duplicate methods/imports.
* Reconciled `test_rag_generation_unavailable.py` imports and all regressions; use canonical upstream `auth_error` and Scholar final all-methods response. Added nested HTTP 401 and moderation-only OpenRouter 403 regressions. Preserved both documentation histories and labelled historical versus current fallback behavior in RAG_FAILURE_DIAGNOSIS.
* Completed verification: Python compile/AST checks, whitespace checks and 67 targeted offline tests passed (generation 16, fallback chain 19, latency 14, egress 9, HTTP/SSE 9). `.env` verified unchanged; no external provider or production tests. Only the five named conflict paths are added by this task; pre-existing staged/untracked user work preserved. No commit/push. See NEXT_SESSION.md for final integrity checks.

## 2026-11-03 - Document Manager: select and delete multiple documents (uncommitted)

* `frontend/src/pages/DocumentManagementPage.tsx`: new checkbox column with a header "select all listed documents" box (indeterminate when partly selected) and a "Delete selected (N)" button in the table controls bar, plus its own confirmation modal listing the filenames and total chunk count. The button is disabled while batch processing runs. Selection is limited to the rows currently listed: ticks for rows that leave the list (tab change, search, refresh, deletion) are dropped, so hidden documents are never deleted. Documents that fail to delete stay selected. The existing single-document delete, its modal, and the table's other columns are unchanged (empty/loading `colSpan` is now 8).
* New `frontend/src/services/bulkDeleteDocuments.ts` deletes the selection one at a time through the existing `DELETE /api/documents/{id}` (`apiDeleteDocument`), so every deletion keeps its own `document_delete` audit row and a failure does not stop the rest. No backend change; there is no bulk endpoint.
* Limitation: the page loads at most 100 documents (`page_size: 100`), so "select all" covers only the documents listed in the current tab/search.

## 2026-11-03 - Super admin dashboard: Accounts / Knowledge base toggles (uncommitted)

* `frontend/src/pages/admin/AdminDashboard.tsx`: the inline "Accounts" and "Knowledge base" labels are now two toggle buttons (`aria-expanded`/`aria-controls`). Each toggle shows or hides its own sub-option row (Accounts: Organisations, Individual users; Knowledge base: Document Manager & Ingestion, Internal Sources & Repository, Retrieval & Chunk Sandbox, System & Security Policy). Only one group is open at a time; clicking the open toggle collapses it. Opening a group does not change the active tab: the current panel stays until a sub-option is chosen. Accounts is open by default. The sub-option buttons, `activeTab` values, and panels are unchanged.
* `AdminDashboard.test.tsx` was updated for the grouped markup (toggle order/expanded state, only Accounts sub-options rendered initially). The tests are static markup only; click behaviour is not covered because the frontend has no DOM test environment.

## 2026-11-02 - Scholar: grounding-rejected answers published with a notice; LLM tier 1 â†’ 2 â†’ 3 â†’ web search fallback (uncommitted)

* Root cause of "I couldn't generate a verified response right now" for "What are the types in SAP BRIM?": not a provider outage. The `llm_egress` audit rows show Groq generated the draft, and the repair call was rate-limited (429) and fell through to gpt-oss-120b. The claim verifier then rejected the answer, and `_answer_pipeline` replaced it with `UNAVAILABLE_RESPONSE`. The web retry was skipped because web search had already run (the local `.env` enables the comparator). Details in `RAG_FAILURE_DIAGNOSIS.md`; decision in `DECISIONS.md`.
* `rag_service.py`:
  - a still-rejected answer goes through `_publish_unverified`: `apply_guard` removes contradicted, critical and unconfirmed-identifier sentences, the answer is re-verified, then published as `partial`/`unverified` (never `verified`) with `UNVERIFIED_ANSWER_NOTE` and up to 3 web links;
  - the web retry now also adopts an equally ranked candidate;
  - when generation is unavailable, `_final_web_search` reuses this request's web passages (selected, legacy web results, comparator eligible candidates) or runs one Tavily search, and `_web_fallback_result` returns a linked answer (`source_type` `web`, `verification_status` `unverified`). Its excerpts come from the Tavily snippet and page prose, with navigation, link lists, TOC leaders and questions removed; pages are ranked by query-term overlap, and pages matching fewer than 2 terms are dropped;
  - otherwise the result is `ALL_METHODS_UNAVAILABLE_RESPONSE`;
  - `_unavailable_result` takes an `answer`.
* `llm_service.py`:
  - `ModelCooldowns` skips the whole provider for 1 h after a rejected key (401 or invalid-key/permission wording; not a bare 403);
  - new `auth_error` failure category;
  - `generate_answer` logs the tier, provider and model that answered and each failed tier.
  - `apodex/apodex-1.1-mini:free` (retired by OpenRouter) was removed from the code and `config.py` defaults.
* Docs: README pipeline steps 12-13 and the cooldown/logging notes, SETUP troubleshooting rows, Landing/How-it-works copy (no longer promises fail-closed / "answer withheld").
* Tests:
  - new `test_llm_web_fallback_chain.py` (19); its red run failed on the missing constants;
  - `test_rag_generation_unavailable.py` updated to the new final message plus an `auth_error` case.
  - Python 3.12 `.venv`, one file per process, provider/search keys blanked with `env VAR=` (PowerShell `$env:VAR=''` deletes the variable, so the real `.env` keys load), `sap_brim_ai_test`. Results across 29 RAG/LLM-related files: all pass except 7 failures, none caused by this change:
    - `test_query_router` (3) and `test_tight_budget_asks_gpt_oss_for_low_reasoning_effort` (local `GROQ_TOKENS_PER_MINUTE=9000`): already documented;
    - `test_15_graceful_operation_empty_history` and `test_rag_query_with_attached_document`: need a real LLM; with blank keys they now end in the all-methods message instead of the old one;
    - `test_f06_memory_backend_caps_keys_and_expires_buckets`: uptime-dependent test bug, `KNOWN_ISSUES.md` TEST-002.
  - The PostgreSQL container stopped (exit 0) during the first run and was restarted; DB-backed files were rerun.
  - Frontend: `tsc -b` clean, Vitest 77/77, `npm run build` passed. `py_compile` and `git diff --check` passed.
* Live verification (scratchpad harness against `sap_brim_ai_test` with the configured providers and Tavily, secrets redacted):
  - "What are the types in SAP BRIM?" â†’ `verified` 0.83, Groq tier 1 after skipping the 404 `LLM_MODEL`;
  - the complex components question â†’ `verified` 0.89;
  - Groq forced down â†’ Gemini tier 2 answered, `verified`;
  - Groq and Gemini forced down â†’ OpenRouter tier 3 answered, `verified`;
  - all tiers forced down â†’ live Tavily linked answer, 3 help.sap.com sources, `unverified`;
  - verifier forced to reject â†’ the real answer published as `partial` with the note and 2 links. This reproduced the original 429-on-repair sequence.
  - Not exercised live: Tavily itself failing (offline tests only).

## 2026-11-02 - SETUP.md, README rewrite, dependency fixes, push to main

* Docs: new root `SETUP.md` (prerequisites, `.env` values to change with a placeholder example, Compose, venv, Alembic, startup, knowledge-base ingestion and source tiers, frontend, sign-in/org onboarding, tests, Docker reference, server deployment, troubleshooting). `README.md` rewritten from the implementation (three explorer reports, spot-checked against code): removed false claims (cross-encoder reranking, "no migration framework", SearXNG ports, pasted session notes, share page "never the answer"). `docker.md` now holds the backup/restore procedure that used to be README section G; image name corrected to `pgvector/pgvector:pg16`. `docker-setup/README.md` points to `SETUP.md`. All relative links/anchors checked.
* `backend/requirements.txt`: added `alembic`, `PyJWT`, `PyMuPDF`, `google-generativeai`, `python-docx` and `pydantic[email]` (email-validator); all are imported by the app but were missing, so a clean install could not start the backend (AUDIT_REPORT F-28). `python-jose` left in place (unused).
* `.env.example`: corrected the `LLM_PROVIDER` comment (no `openai`/`local` providers; `local` = no preferred provider), added `AUTO_MIGRATE`, `REGISTRATION_ENABLED`, `INVITE_CODE`, `DEFAULT_ACCESS_GROUP`, `RATE_LIMIT_ENABLED`, `REDIS_URL`, `TRUSTED_PROXIES`, `INCLUDE_SELF_AUTHORED_DOCS` (all at code defaults) and an `EMBEDDING_MODEL` warning. `.gitignore`: dumps, logs, tool caches, editor/OS files.
* `database.py`: example port in the missing-`DATABASE_URL` message corrected to 5434.
* New known issues: SETUP-001 (fresh installs retrieve nothing until tiers are set), FE-001 (hard-coded API URL), API-001 (smaller inconsistencies).
* Verification of SETUP.md: a brand-new Python 3.12 venv installed only from `backend/requirements.txt` (on D:, C: was full) passed `pip check`, imported the app (76 OpenAPI operations) and ran `alembic heads`; the SETUP Â§4.4 example `.env` with generated secrets passes `security_settings_errors` and `docker compose config`; `.env.example` unedited fails only on `JWT_SECRET`; `alembic current` on the dev DB = `0006_organisations (head)`; uvicorn started as documented (port 8765, `_test` DB) served `/health` `{"status":"healthy","database":{"status":"connected"}}`, `/docs`, 76 operations, 401 without a token; Vite dev server served the app (HTTP 200); all doc links/anchors resolve.
* Tests (Python 3.12 `.venv`, one file per process, provider/search keys blanked, `WEB_FALLBACK_ENABLED=false`, `sap_brim_ai_test`): 64 files, 570 passed, 12 failed, 2 skipped, 7 live deselected. The 12 match the previously documented set: 2 need a real LLM; 2 Tavily image tests need web fallback on; 3 assert defaults the local `.env` overrides (all 5 pass with template defaults); 3 `test_query_router` expect `direct_llm` while committed `rag_service` returns `conversational`; 2 comparator tests fail identically on HEAD (checked in a HEAD worktree). Frontend: Vitest 77/77, `npm run build` passed, lint warnings only.

## 2026-11-02 - One .env file

* Why there were two: Docker Compose reads `.env` next to `docker-compose.yml` (repository root) for `${POSTGRES_*}`/`${SAP_BRIM_DB_PASSWORD}` substitution, while `config.py` preferred `backend/.env` (then `backend/app/.env`, then root). Both files had to carry the same app password and port.
* Changed: `Settings.model_config.env_file` is now only `ROOT_DIR / ".env"`. The local `backend/.env` was merged into the root `.env` by a scratchpad script that never printed values (36 live keys, values byte-identical); 17 dead SearXNG/Siftdog/`SEARCH_*` keys were dropped. Originals kept as git-ignored `.env.bak` and `backend/.env.bak`. `backend/.env.example` merged verbatim into root `.env.example` (Compose section + Backend section) and deleted; the stray literal `\n` line at the end of the old root template removed. Messages in `database.py`, `main.py`, `alembic.ini`, `migrate_sqlite_to_pgvector.py`, `docker-compose.yml` and README/`docker.md`/`docker-setup/README.md` now name the root `.env`.
* Verification: all 133 declared `Settings` fields equal when loaded from `backend/.env.bak` and from the new `.env` (compared by name, values not printed); `docker compose config` output hash identical before and after; `docker compose config --quiet` exit 0. New `test_single_env_file.py` 6 passed; `test_missing_database_url_is_rejected`, `test_published_or_weak_secrets_are_reported`, `test_f40_startup_rejects_non_hmac_jwt_algorithm` 5 passed (Python 3.14; the 3.12 `.venv` lacks FastAPI/Alembic). `py_compile` and `git diff --check` passed.

## 2026-11-01 - Scholar latency: measured and fixed (uncommitted)

* Measured with live providers against `sap_brim_ai_test` (stage timers in a scratchpad harness, no prompts or secrets printed); numbers in `KNOWN_ISSUES.md` PERF-001.
* Changed: `retrieval_service.warm_cache`/`schedule_warm_up` build the chunk index in a daemon thread; the app lifespan schedules it at startup and `invalidate_cache()` reschedules it 5 s after the last invalidation (`RETRIEVAL_CACHE_WARMUP`, default true, off in `conftest.py`). `MultiSourceComparator._search_web_parts` runs per-part web searches concurrently (at most 4), keeps part order, and a failed part yields no results instead of dropping the parts after it. `llm_service.ModelCooldowns` (`model_cooldowns`) is consulted by every Groq/Gemini/OpenRouter loop (sync and streaming), the answer-style classifier and the query rewriter; request-specific errors (400 context, 413, 5xx) are not remembered. The query rewriter's Groq client uses `max_retries=0` and a 10 s timeout. `conftest.py` clears cooldowns around each test.
* Verification: `test_scholar_latency.py` 14 passed (9 failed before implementation, for the expected reasons). Full non-live suite, one file per process against the test DB with provider keys blanked: 63 files, 564 passed, 12 failed, 2 skipped. All 12 checked: 2 need a real LLM (fail closed with `unavailable`), 3 `test_query_router` tests expect `direct_llm` where committed `rag_service` returns `conversational`, 2 comparator tests fail identically on HEAD's `multi_source_compare.py`, 2 assert flag defaults that the local `.env` enables, 1 assumes a tighter `GROQ_TOKENS_PER_MINUTE`, and 2 Tavily image tests pass (4/4) without the harness's `WEB_FALLBACK_ENABLED=false`. Live after: first question after startup 16.8 s to 9.6 s, typical question 6.2 s to 5.2 s, 6-part web stage 27.4 s to 8.6 s.

## 2026-11-01 - Sprint small talk (uncommitted)

* Changed: Sprint answers greetings, thanks, feelings and identity questions ("hi", "who are you?", "what is your name?", "I had a bad day") instead of returning the SAP-only refusal. New `messages._sprint_route` decides each Sprint turn for both the sync and streaming paths: memory answer â†’ SAP answer (including SAP follow-ups via history) â†’ small talk â†’ refusal. Small talk is only considered when the turn would otherwise be refused, there are no attachments, and `query_router` (the same router as Scholar's casual path) returns EMOTIONAL_CASUAL. Replies reuse the existing presets and `generate/stream_emotional_casual_reply`, now with an optional `system_prompt` (default unchanged, so Scholar is unaffected); Sprint passes the new `SPRINT_CASUAL_SYSTEM_PROMPT` (casual rules + Clyptus.AI Sprint identity, no other-model claims, SAP-only scope). Stored with source type `conversational`, which the frontend already renders. No retrieval, embeddings or frontend changes.
* Verification: `test_sprint_small_talk.py` 11 passed (6 failed before the change for the expected reason: refusal returned); with `test_chat_modes.py` and `test_sprint_conversation_memory.py`, 22 passed. Related files, one per process, offline with a fake `_test` DB URL and blank provider keys: `test_audit_rag_pipeline` 10, `test_bp_block_regression` 12, `test_query_router` 19 passed / 9 errors, `test_followup_and_greetings` 6 passed / 1 failed, `test_sap_restriction` 2 passed / 1 failed, `test_audit_partial` 2 passed / 3 errors, `test_edit_prompt` 2 failed. Every failure and error was a PostgreSQL connection refusal (no DB listener on 5434). `py_compile` and `git diff --check` passed.

## 2026-11-01 - Organisation Portal (uncommitted)

* Added: multi-tenant organisations per `docs/ORGANISATION_PORTAL.md`. Backend: Alembic `0006_organisations` (organizations, org_activation_codes, org_shared_answers, org_answer_likes, org_answer_comments; users gain account_type, organization_id, org_role, is_active, must_change_password, last_login_at), Super-Admin-issued single-use activation codes (80-bit `secrets`, SHA-256 stored, 72 h TTL, row-locked activation, rate-limited, generic errors, audited), organisation sign-in separate from individual sign-in, server-enforced forced password change, inactive/suspended accounts rejected at token validation, org member/admin/Super Admin endpoints, deterministic SAP BRIM topic categoriser. Frontend: `/organisation` portal (benefits, how it works, hub preview, "Coming soon: Secure Agentic AI Chatbot", request form), `/organisation/login`, `/organisation/activate`, `/organisation/change-password`, `/app/organisation` Knowledge Hub, `/app/organisation/admin` dashboard, "Share to organisation" in chat, sidebar Organisation item, Super Admin "Organisations" and "Individual users" tabs.
* Integration fixes after review: owner self-deletion blocked (409); troubleshooting categoriser broadened ("no ... was created", "wasn't ... posted", "missing", "what should I check"); Markdown stripped from hub card previews; hub header icon alignment; Super Admin tab bar wraps; decorative security note uses brand orange.
* Verification: backend organisation tests 65 passed (categoriser 35 after additions, activation 13, knowledge 6, accounts/admin 18); existing auth/security/privacy/access/audit/chat/migration suites 78 passed, run one file per process. Frontend Vitest 77 passed (`--maxWorkers=1`), build passed, no new lint warnings. End-to-end over HTTP against a scratch backend bound to `sap_brim_ai_test`: 40/40 checks (request â†’ approval â†’ activation â†’ member â†’ forced password change â†’ like â†’ share â†’ likes/comments â†’ cross-org isolation â†’ suspend/reactivate). Signed-in screens screenshotted in both themes. E2E data removed from the test database.

## 2026-11-01 - Sign-in page: one canvas, frozen form, security quote (uncommitted)

* Changed: the sign-in page is one continuous canvas in the landing palette (theme tokens and orange glow across both columns; no separate dark panel). On desktop the page is locked to the viewport and the form column scrolls internally only when the window is very short. The illustration is now an inline, theme-aware SVG component (`components/auth/LoginVisual.tsx`; the static `assets/login-visual.svg` was removed). The old "Signed, short-lived sessions" note was replaced by a shield icon and a quotation on the left. Form upgrades: linked labels, `autocomplete` hints (username/current-password vs email/new-password), show/hide password toggle, tab semantics on the Sign In / Create Account switch, `role="alert"` errors, per-mode headings and page title, and the backend password rule (12-72 characters) enforced and shown when creating an account.
* Verification: Vitest 33 passed (5 in `LoginPage.test.tsx`); build passed; screenshots of sign-in in dark and light, Create Account at 1440x800 (fits without page scroll), and a narrow width.

## 2026-11-01 - Split sign-in page and Create organisation placeholder (uncommitted)

* Changed: `LoginPage` is a two-column layout (`auth-*` classes in `index.css`): a charcoal brand panel on the left (white logo, `assets/login-visual.svg` illustration of SOM â†’ CC â†’ CI â†’ FI-CA feeding a verified answer, short tagline) and the existing sign-in/create-account form on the right. Below 900px only the form shows, with the logo above it. The submit button is now the brand orange button (the dark button was nearly invisible in dark mode). A disabled "Create an organisation" button with a "Coming soon" badge sits below the form; its behaviour is not implemented yet. `OnboardingPage` still uses the old `login-layout` classes and is unchanged.
* Verification: Vitest 32 passed (4 new in `LoginPage.test.tsx`: panel order, organisation option placement and disabled state, tab per `mode`); build passed; screenshots in light/dark, both tabs, and a narrow width.

## 2026-11-01 - Bold nav labels and shining logo (uncommitted)

* Changed: public nav links, Sign in and Sign up are bold (nav links 12px to 13px). `BrandLogo` gained a `shine` prop, used in `PublicNav`: an orange drop-shadow glow plus a glint that sweeps across the logo every 5 seconds, masked by the logo image so no box appears. Both logo files share one alpha shape, so one mask serves light and dark themes. The global reduced-motion rule leaves only the static glow.
* Verification: Vitest 28 passed (shine test added to `PublicNav.test.tsx`); build and lint clean; headless captures with the glint frozen mid-sweep (both themes) and sampled live (sweep visible at 1.7s, at rest otherwise). Temporary probe pages and scratch dev servers were removed.

## 2026-11-01 - Public nav: plain logo, Sign in / Sign up (uncommitted)

* Changed: the public nav shows the logo without the boxed, glowing "button" treatment (the `highlighted` BrandLogo variant and its `.brand-highlighted` CSS were removed; nothing else used them). "Try now" is replaced by "Sign up", linking to `/login?mode=register` (Create Account tab); "Sign in" links to `/login?mode=login`, desktop and mobile.
* Verification: Vitest 27 passed (4 new in `PublicNav.test.tsx`); build and oxlint clean for the nav files; headless screenshots of the nav (dark/light) and of `/login?mode=register` opening the Create Account tab.

## 2026-11-01 - Landing copy accuracy, brand colour system, welcome screen (uncommitted)

* Changed: landing, FAQ, Features, How-it-works and login copy now matches the implementation (Sprint vs Scholar, dense + BM25 + identifier retrieval with reciprocal rank fusion, multi-signal reranking, claim-level verification, fail-closed, approved SAP web fallback, admin-only citations); removed the cross-encoder, "<250ms rerank", "100% grounded", "zero hallucination" and per-answer-citation claims, plus backend stack names on the login page. Added a Sprint/Scholar section; quotes in the boundary examples now use the real refusal and unavailable messages. Unified the palette: one `#FF6600` ramp for Tailwind `orange`/`brand`/`sap`, CSS tokens for light and dark, warm/olive greys and terracotta accents remapped to slate and the brand ramp (159 colours, 340 replacements; error reds and status colours kept), charcoal text on primary orange buttons for AA contrast, and landing labels raised from 6-10px to 10-14px. Rebuilt the chat welcome screen: SAP-scoped subtitle (replacing "Ask any question"), mode cards explaining speed and verification trade-offs, per-mode suggested prompts, attachment hint and an AI-accuracy notice; removed dead legacy welcome CSS whose unlayered rules overrode Tailwind (8px text).
* Verification: Vitest 23 passed (5 new in `WelcomeScreen.test.tsx`); TypeScript and production build passed; oxlint warnings only in existing `DocumentManagementPage.tsx`; `git diff --check` passed. Headless Chrome screenshots of the landing page (dark and light) and the welcome screen (dark/light, Sprint/Scholar, about 526px minimum layout width) checked visually, using temporary harness files that were deleted afterwards.

## 2026-10-31 - Sprint conversation memory (uncommitted)

* Changed: Sprint answers first/last-question lookups from the database, recalls earlier messages (this chat or other chats) by keyword search without embeddings, sends the rolling summary to the LLM, and updates that summary after each turn. Memory questions bypass the SAP-only refusal. `search_history` gained `use_embeddings`; `get_first_user_message` gained `exclude_message_id`; new `exact_lookup_answer`. Fixed missing `grounding_score` on the synchronous Sprint refusal.
* Verification: `test_sprint_conversation_memory.py` 8 passed, `test_chat_modes.py` 3 passed; wider selection 93 passed, with failures/errors only from missing PostgreSQL. DB-backed memory tests not run.

## 2026-10-31 - RAG hot-path loop cleanup (uncommitted)

* Changed: `grounding_service.verify_answer` lowercases each passage once and scores every passage once per claim (the best-passage pick and supporting-source list previously ran two separate scoring loops); term regexes are compiled once via `_term_pattern`. `retrieval_service` caches lowercased chunk text (`text_lower`) at index build so BM25/coverage scoring no longer lowercases a chunk per query term. `rag_service._retrieve_aspect_evidence` uses an id set instead of a quadratic identity scan when guaranteeing per-aspect passages.
* Verification: old-vs-new equivalence harness produced identical outputs (120 grounding cases, 60 hybrid-search cases on a fake session). Alternating timing on a loaded host: hybrid search median 1,183 -> 907 ms/query at 12,400 synthetic chunks; verify_answer median 3,010 -> 2,270 ms for 90 claims x 16 passages. New `backend/tests/test_rag_hot_path_loops.py`: 4 passed. RAG/grounding/router selection: 91 passed; 2 failures and 13 errors are pre-existing (Groq token-budget expectation vs `GROQ_TOKENS_PER_MINUTE=20000`, and DB-dependent fixtures with no PostgreSQL); the restriction-endpoint failure was reproduced on the original code. `git diff --check` passed.

## 2026-10-29 - Upload bounds and source authority tiers (commits 0da1283, 80dda9a, c67b5e4, bedece9, 704e8fa, 12244f8)

* Changed: added chunked admin upload spooling and request-body limits, format signature checks, opt-in extended formats, and PDF page caps (F-20); parsed hostname boundary matching (F-52); persisted `documents.source_tier` with a conservative default, historical mapping backfill, audited admin classification, and retrieval/confidence propagation (F-53); excluded self-authored sources before ranking by default and removed misleading generator labels (F-08/F-54); added account export/deletion and dry-run attachment retention (F-31).
* Verification: upload/security/RAG selection: 72 passed; focused hostname/source-tier/migration/upload selection: 5 passed; changed modules compiled; `git diff --check` passed. Tests importing retrieval required Hugging Face offline mode.
* Verification: F-31 account privacy suite, including final-admin protection: 4 passed.
* Verification: self-authored exclusion, F-01 access groups, and generator-label tests: 3 passed; upload/process/classify/retrieve integration: 1 passed.
* Remaining: extraction timeout and F-21 daily/message/attachment budgets; F-52 still trusts upstream web license/gate fields; existing PDFs were not regenerated and orphan records were not purged; encrypted backup setup remains an owner/deployment task. See `NEXT_SESSION.md`.

# Engineering changelog

## 2026-10-28 â€” Portable Docker and local development setup guide

* Changed: added `docker-setup/README.md`; updated root `README.md` and `backend/.env.example` with current setup, authentication, environment, and CORS details; removed machine-specific paths.
* Reason: help new contributors start Docker dependencies and run the FastAPI/React app without relying on this workstation's paths or credentials.
* Verification: documentation references, Compose configuration, and whitespace checks recorded in the current handover.

## 2026-10-28 â€” Initial security audit remediation

* Changed: auth/demo paths, roles/provisioning, token expiry and revocation, extraction auth/size/type checks, direct RAG output filtering, in-process rate/body limits, admin processing SSE, share revocation, CORS/security headers, SearXNG secret configuration, and related frontend flows/tests.
* Reason: address high/critical behaviors identified in the audit characterization tests. `SECURITY_AUDIT_REPORT.md` was not available in this checkout.
* Verification: focused regression suites: 20 passed; frontend tests: 10 passed; Python compilation and frontend TypeScript/Vite build passed; `git diff --check` passed. npm advisory scan failed due to unreachable registry endpoint; Python audit scanner unavailable. Full backend suite and Postgres behavior not verified.
* Remaining: see SEC-001 in `KNOWN_ISSUES.md` and `NEXT_SESSION.md`.

## 2026-10-27 â€” Initial audit, route correctness, and handover memory

* Changed: `backend/app/services/query_router.py`, `backend/app/api/rag.py`, `backend/tests/test_query_router.py`; added `docs/engineering-memory/` and `AGENTS.md`.
* Reason: prevent retrieval bypass for SAP component comparisons; align streaming RAG chat authorization; establish persistent handover documentation.
* Verification: backend compilation passed; frontend build passed; direct route smoke checks passed; 41 focused tests collected; 16 parameterized router cases plus 1 stream ownership regression passed. Full focused pytest final result was not captured and is not claimed as passing.
* Migration/config impact: none from this audit change. The pre-existing message-embedding/chat-summary schema change still needs live DB migration verification.
* Remaining concern: memory summary completeness and full integration verification.

## 2026-10-27 â€” Watermarked conversation summary and isolated regression

* Changed: `conversation_memory_service.py`, `models/chat.py`, `database.py`; expanded memory/follow-up tests and added `test_memory_schema_migration.py`.
* Reason: process messages as they leave the 20-message window in stable order, avoid duplicate updates, and commit the summary with its progress watermark.
* Verification: focused isolated-PostgreSQL run â€” 54 passed, 2 deselected. The full non-live run crashed in Python 3.14 Torch/Transformers during corpus ingestion. After storage recovered, backend compilation and frontend build passed, as did a pure follow-up test (1 passed, 6 deselected).
* Migration/config impact: two nullable columns (`summary_through_created_at`, `summary_through_message_id`) added using existing additive runtime migration convention. Scratch-schema test verified idempotency and preserved existing data.
* Remaining concerns: summary is lossy and capped at 4,000 characters; migration system remains non-versioned; full suite and Docker test-container cleanup are blocked by the daemon metadata error.

## 2026-10-27 â€” Docker/PostgreSQL port alignment and Windows startup docs

* Changed: `docker-compose.yml`, `.env.example`, `backend/.env.example`, `README.md`, and `docker.md`.
* Reason: Compose defaults/examples were inconsistent at 5435 while the stopped PostgreSQL container was configured for host port 5434; setup documentation also named the wrong volume and offered stale SQLite fallback/restore instructions.
* Configuration: aligned defaults to `127.0.0.1:5434` -> `5432`; verified the data volume name `sap_brim_pgdata`; documented that app config expects role/database `sap_brim_ai`, but the actual database catalog could not be queried.
* Verification: `docker compose config --quiet` passed; rendered config resolved port 5434 and alternate fresh-project volume `sap_brim_fresh_pgdata`. `py -3.14 -m compileall -q backend` passed. `npm run build` passed (TypeScript + Vite 8.3.3).
* Blocker at that point: Docker reported a read-only internal container `hosts` path, missing `runc`, and containerd image blob I/O error. It was subsequently recovered; see the following entry.

## 2026-10-27 â€” Recover Docker Desktop WSL data disk and verify application

* Recovery: Docker Desktop logs showed WSL data-disk format failure (`mkfs` exit 1) and failure to detach `docker_data.vhdx`. Ran `wsl --shutdown` then `docker desktop start`; existing containers and `sap_brim_pgdata` resumed. No container or volume was deleted.
* Verification: `docker compose up -d postgres searxng siftdog` succeeded; PostgreSQL healthy and published on 5434; read-only SQL confirmed 62 documents and 12,406 chunks plus pgvector 0.8.7. Backend `/health` returned healthy. Frontend, Swagger, Siftdog health, and SearXNG returned HTTP 200.
* Remaining: no backup created; full regression suite not rerun. Existing `pg_isready` healthcheck uses `sap_assistant`, a role absent in this cluster, and does not verify authentication. App role `sap_brim_ai` works.

## 2026-10-27 â€” Adaptive RAG Answer Generation, Output Budget & Root-Cause Pipeline Fixes

* Changed:
  - `backend/app/services/answer_planner.py`: Added dedicated `production_incident` archetype with mandatory 10-section structure (Executive Summary, Problem Analysis, Evidence and Findings, Root-Cause Analysis, Step-by-Step Investigation, Corrective and Recovery Actions, Duplicate Prevention and Financial Integrity, Validation and Reconciliation, Risks and Limitations, Final Recommendations) while preserving solution-design and upgrade reconciliation archetypes.
  - `backend/app/services/answer_style_router.py`: Added `production_incident` to `AnswerType` and `DOMAIN_STRUCTURED_ARCHETYPES`. Configured up to 10 sections, detailed depth, procedural steps, and 10-section layout template. Updated `render_style_instructions` to enforce adaptive length (100â€“250 words simple, 400â€“800 words intermediate, 1,200â€“2,000 words complex incident target).
  - `backend/app/services/evidence_selection_service.py`: Fixed chunk starvation bug in `select_strongest_evidence` where evidence was rigidly sliced to `settings.RERANK_TOP_K` (4 chunks). Implemented dynamic budget scaling (`internal_top_k` up to 16 chunks) when queries contain multiple aspects.
  - `backend/app/services/rag_service.py`: Enhanced multi-aspect query generation in `scenario_aspects` to detect complex multi-component incidents (CC, CI, FI-CA, duplicate financial records, safe recovery, reconciliation matrix) and split queries into independent aspect searches. Added structured `diagnostics` logging and metadata to `process_query` and `stream_query`.
  - `backend/app/services/llm_service.py`: Updated `EVIDENCE_AWARE_ANSWER_INSTRUCTIONS` with explicit adaptive word targets. Increased evidence context budget to `(20, 24000)` for `production_incident`. Added finish reason detection (`finish_reason == "length"`), seamless continuation logic (`_continue_gemini`, `_continue_openrouter`), and token diagnostics tracking attributes.
  - `backend/tests/test_adaptive_rag_pipeline.py`: Added 10 automated regression tests covering Tests Aâ€“F (complex production incident, simple question brevity, insufficient evidence boundaries, multi-turn context retention, finish reason continuation and diagnostic tracking, existing behavior preservation).
* Verification:
  - `py -3.14 -m pytest backend/tests/test_adaptive_rag_pipeline.py -v`: 10 passed.
  - Full regression run: `backend/tests/test_adaptive_rag_pipeline.py`, `backend/tests/test_solution_design_answers.py`, `backend/tests/test_senior_upgrade_and_reconciliation.py`, `backend/tests/test_answer_style_router.py`, `backend/tests/test_sap_restriction.py`, `backend/tests/test_citation_provenance.py`, `backend/tests/test_security.py`: 80 passed in 7.03s.
  - `git diff --check`: 0 errors.

## 2026-10-28 â€” Branch Creation and Knowledge Base Ingestion to Remote

* Branch created: `SE-updated-rag-kb`
* Changed: `.gitignore` updated to track all knowledge base documents under `knowledge_base/documents/`.
* Code pushed: All adaptive RAG pipeline additions, conversation memory services, streaming authorization fixes, and test suites.
* Knowledge base pushed: All 61 PDF documents (~489 MB total) pushed in sequential size-managed batches directly to `origin/SE-updated-rag-kb` without hitting HTTP request timeouts or requiring LFS bandwidth quotas.
* Verification: `git status` clean; remote branch `origin/SE-updated-rag-kb` fully synchronized.


## 2026-11-03 - Sidebar Organisation shortcut

Removed the Organisation link from the bottom-left workspace sidebar only. Organisation routes and modules remain intact. Updated rendered-sidebar regression coverage for individual users, organisation members and super admins; focused sidebar/routing tests passed (14).
TypeScript build check (tsc -b) and git diff --check also passed.

## 2026-11-03 - Light default theme

Light is now the default in the HTML shell, pre-render bootstrap, workspace and Appearance settings. Existing saved Dark/System choices remain available and respected. Added 13 theme regression checks; full frontend suite passed (96 tests, 16 files), TypeScript tsc -b passed.

## 2026-11-03 - Complete admin and dialog light styling

Converted fixed-dark admin screens, access states, guide, inspector, sharing dialog and grounding tooltip to light base colours with their original dark variants. Business logic remains unchanged. Existing browsers switch to Light once; subsequent explicit theme choices persist. Regression suite: 106 passed; tsc -b passed; isolated Chrome confirmed 14 light surfaces across admin tabs, workspace and public pages.
Production npm run build and git diff --check also passed.

## 2026-11-03 - Accounts inner panels inherit Light

Scoped the previously forced-dark .org-console palette and form/status overrides to .dark. Organisations and Individual users now inherit the light theme. Added 3 theme regressions; focused suite 8 passed and production build passed. Browser verified both inner panels, search input and populated table header; visually inspected Individual users.

## 2026-11-03 - Profile-specific projects and pins

Removed the auto-pinned SAP BRIM Architecture sample generated for every profile and hid untouched saved copies while preserving custom projects. Account-keyed workspace remounts discard previous-user UI state; project/pin storage remains user-scoped. Expanded isolation regressions; 114 frontend tests and production build passed. Two-account browser check confirmed projects/pins isolation and foreign project URL rejection.

## 2026-11-03 - Slightly larger sidebar logo

Workspace sidebar uses the existing lg BrandLogo preset (40px instead of 32px). No shared component or behaviour changes.
Sidebar logo follow-up: increased to existing xl preset (48px, 56px on desktop); focused sidebar tests 5 passed.

## 2026-11-03 - Collapsible Chats list

Added a Chats dropdown above the date-grouped sidebar history, initially expanded, with native mouse/keyboard support and themed chevron/focus styling. Existing chat actions, pinned section and Projects are preserved. Sidebar tests 6 passed, TypeScript passed, browser collapse/Enter reopening check passed.

## 2026-11-03 - Remember collapsed Chats

Chats now defaults collapsed and remembers each account's expanded/collapsed choice across admin navigation and refresh. Sidebar tests 8 passed; TypeScript passed; browser admin roundtrip/reload checks passed.

## 2026-11-03 - Projects dropdown

Projects now collapses independently of Chats and remembers its choice per profile across admin navigation and refresh. Create-project remains accessible while collapsed. Sidebar tests 10 passed, TypeScript passed and browser mouse/keyboard/navigation/create-control checks passed.

## 2026-11-13 - RAG evaluation integrity audit

Audited the existing SAP BRIM retrieval/answer path and corrected evaluation scoring so retriever-generated chunk IDs are not treated as gold labels. Retrieval Recall@5/10, MRR and nDCG@10 now require independently reviewed document/page labels; lexical coverage is named as a proxy, and missing claim/judge/refusal/identifier denominators remain unscored. Added custom reviewed JSONL support, reproducibility metadata, and explicit baseline overwrite opt-in. Added `EVALUATION_CORPUS_VERSION` configuration after verifying the metadata field was otherwise not configurable. Regression coverage: offline focused evaluation suites 39 passed; `py_compile` passed; `git diff --check` passed. No live database benchmark, paid provider call, or deployment was run. Valid current RAG quality metrics remain not established pending an SME-reviewed dataset and corpus release identifier.
# 2026-11-27 â€” Audit cleanup verification wave

Consolidated both message-send entrypoints, SDK client construction, greeting patterns, and SAP identifier vocabularies; moved the evaluator-only primary-model retry out of the live LLM service; removed mock-only web-search behavior; unified memory SSE token events; minimized failed-login audit PII; and split test dependencies from runtime requirements. Focused offline regressions passed: 35, 58, 41, and 113 tests respectively. A historical full offline backend run (before the final refactors) passed 2,061 tests. The current full rerun stopped at Alembic import with a host `MemoryError`, not an application assertion. Docker production image builds and disposable frontend verification passed; runtime Docker health verification remains unconfirmed. No schema changes or production deployment were performed.
