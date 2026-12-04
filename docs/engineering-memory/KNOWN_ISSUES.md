# Known issues

## Deployment cleanup and production environment branch (2026-12-04)

Owner explicitly authorized removing unnecessary testing files and committing/pushing to a NEW branch in https://github.com/vamshiyadav-06/revclyra-. Created `chore/production-cleanup-env-2026-12-04` from973347e; destination main matched that base. Do not push other remotes/main or deploy. Details: `docs/PRODUCTION_CLEANUP_2026-12-04.md`; production guide `docs/runbooks/PRODUCTION_ENVIRONMENT.md`; canonical `.env.example`.

Removed readable scratch outputs/tooling/fixtures/image exports and ordinary caches plus tracked diagnostic PDF/environment freeze. Retained all CI regression/E2E sources and hashed locks; frontend production build context now excludes test sources. Actual `.env`, documents, model caches, Docker images/volumes retained; no production SQL or container startup. 73 old scratch pytest/cache directories remain Windows-ACL protected; normal/scoped permission-reset/ownership attempts failed. Administrator cleanup approval requested; manual scoped commands are in the cleanup report. Do not claim complete local scratch removal. Removed raw reports/fixture credentials are no longer available at prior scratch paths; recreate isolated test resources before future DB-backed runs.

Production template preserves actual legacy MiniLM384 + pinned BGE-M3 dense1024 profile, makes runtime downloadsFalse/debugFalse explicit, documents required proxy/MFA and Compose-provided Redis, uses tested5GiB caps requiring target sizing, optional web fallbackFalse until configured. Required real credentials/domain remain private blanks/placeholders. Existing production NO-GO gates remain. Regression80passed13.26s + single-env6passed16.14s; synthetic validator/runtime/preflight and Compose quiet validation passed without DB/provider calls; locked Linux Node22 TypeScript/Vite production build and absent-test/private-env context inspection passed. Initial offline build interrupted/cache miss, not a pass. Ruff/diff checks pass; configured-secret matches0. User authorization covers this branch commit/push only; verify final remote ref after pushing. Previous no-push notes are historical and overridden for this requested branch.

## Testing-container cleanup requested by owner (2026-12-04)

User explicitly requested deletion of testing containers. Removed 27 identified stopped parser/regression/embedding/production-verification containers, including the temporary synthetic application stacks, the post-merge CI database container and the one-off `focused_brattain` image-inventory container. Used exact inspected IDs with `docker rm` only: no force, volume/image deletion, prune or database SQL. Verified the complete before/after volume and image ID sets are unchanged. Test evidence in scratch remains.

Preserved `sap_assistant_postgres` and older `sapbrim_embed_iso`; the latter's ownership/purpose was not established from this review's evidence, so it was not treated as a disposable verification container. Both remain stopped; final inventory has no running containers. Cleanup manifest/result: ignored `scratch/test-container-removal-manifest.json` and `scratch/test-container-removal-result.json`. Existing scratch database URLs/container names now refer to removed test containers: recreate explicitly isolated test containers and attach the appropriate preserved test volumes before reuse; never redirect test runners to the owner database. Earlier reports describing retained test containers are historical. All owner/model/database files, Docker volumes and images were retained. No commit/push/deploy.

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

## Current architecture review (2026-12-04)

Use `docs/PRODUCTION_READINESS_REVIEW_2026-12-04.md` and the latest `NEXT_SESSION.md` as the current evidence. The historical entries below span several revisions and must be checked against today's implementation/tests. The new review fixes queued per-user admission, redirect credential/body boundaries, upload event-loop blocking, production control validation, Gemini credential timeout isolation, preflight alias/driver selection and release provenance/serialization; it preserves the prior embedding fix.

Remaining production gates: exact locked Linux image/CI verification; real proxy/TLS/firewall/resource/load evidence; off-host authenticated/consistent backup and restore rehearsal; historical secret rotation; approved corpus/provider quality. Multi-process cancellation/admission/file storage and corpus-scale RAM/search remain design limits; keep the configured single API worker. MFA, native-parser isolation, unbounded detached-stream event queues, image/action immutability and image/secret-history scanning are unresolved risks, not claims of production certification. See the report for priorities and ownership.

## INGEST-001 - Ingestion queue: what is not verified yet (2026-11-26)

- Not checked in a browser: the folder picker (`webkitdirectory`), drag and drop of folders (`webkitGetAsEntry`) and the new panel were tested with unit tests and static rendering only.
- The `ingest-worker` container was not built or started. The cgroup memory probe has only run on Windows (it uses the Windows probe there).
- Every background index refresh rebuilds the whole in-memory index in the API process (about 32k chunks on the test DB). During a long run that is one rebuild per `INGESTION_INDEX_REFRESH_SECONDS` at most. Queries are not blocked, but the CPU cost on a large corpus is unmeasured.
- `INGESTION_YIELD_TO_CHAT` and the resource thresholds are defaults, not tuned values.
- `backend/app/ingestion/ingest.py` (the CLI / `/admin/documents/ingest` path) does not use the queue and still writes `documents` rows without `source_path`. The disk scan repairs such rows when their file sits in a subfolder.
- A changed file uploaded under an existing name becomes a second document with a suffixed name, as before. There is no "replace this document" flow.

## BRIM-001 - BRIM classification worker is per process

* Severity: P3. Added 2026-11-24 (BRIM knowledge folders, checkpoint 2 review L3b).
* The queue, the "Reclassify all" running flag and the `queued` count live in one process (`knowledge_classification_worker.py`). With several uvicorn workers:
  * a second Reclassify all on another worker is not refused;
  * the counts shown are partial.
* Per-document advisory locks still prevent concurrent writes to the same document, so data stays consistent.
* Fix (Phase 2): a database-backed queue (`FOR UPDATE SKIP LOCKED`) or Redis.
* Status: open.
## BRIM-002 - "Matching evidence" needs only one authoritative chunk

* Severity: P3 (wording strength). Added 2026-11-24 (checkpoint 3 review L1).
* As specified in §10.7, a topic is "Matching evidence" with at least `min_chunks` matching chunks, of which at least one is from an official or partner tier. Some topics qualify on 1 authoritative chunk out of hundreds.
* The UI labels the metric as keyword evidence, not verified knowledge.
* Planned in Phase 2: require `min_evidence` authoritative chunks.
* Status: open (owner decision).

## BRIM-003 - Small BRIM UI follow-ups

* Severity: P4. Added 2026-11-24 (checkpoint 4 review L4c, L6a).
* The Documents page's SSE stream sends its first (idle) frame on mount, which triggers one extra, cheap reload of the admin summaries.
* BRIM folder pages keep the browser title "BRIM · Super Admin".
* Status: open.

## ADMIN-001 - Login-lockout timestamps are sent without a UTC offset

* Severity: P3 (display only)
* Added 2026-11-24 during the Super Admin redesign.
* Cause: `backend/app/api/admin.py` `list_login_lockouts` serialises `locked_at` and `key_expires_at` with plain `.isoformat()` on naive UTC values ("2026-11-24T08:00:00"). The organisation endpoints use `services/organisations.iso()`, which adds "+00:00".
* Effect: browsers read an offset-less string as local time, which shifts it by the viewer's UTC offset (5 h 30 in IST).
* Workaround in place: the Login lockouts page reads these fields through `frontend/src/components/admin/shell/adminTime.ts` `asUtcTimestamp` (unit-tested and browser-checked: shows 13:30 IST for 08:00 UTC).
* Proper fix (not done, API serialisation is out of scope for a UI change): use `iso()` in `list_login_lockouts`. The frontend helper keeps working either way.
* Status: open, worked around in the UI.

## DEPLOY-001 - Production images not yet built end to end

* Severity: P2 (first server deployment)
* Added 2026-11-04 with `docker-compose.prod.yml`, `backend/Dockerfile`, `frontend/Dockerfile`, `frontend/Caddyfile`.
* Verified on the dev machine: `docker compose -f docker-compose.prod.yml config`, `caddy validate` (v2.11.7) for both a public domain and `localhost`, and a live smoke test of the real Caddyfile + built React app in front of a production-mode backend (`_test` database): SPA fallback, security headers, `/api` and `/health` proxying, forwarded HTTPS trusted (401 instead of 400), HTTP->HTTPS redirect, SSE first event at 0.45 s and ping at 12.4 s.
* Not verified: `docker build` of `backend/Dockerfile` (C: had about 4 GB free and Docker Desktop's disk lives on C:; the image is about 2 GB) and of `frontend/Dockerfile`, the container user writing to the bind-mounted `knowledge_base`, a real Let's Encrypt certificate, and a full `docker compose up` on a server.
* Next: build both images on the server (or a machine with 10+ GB free) and walk through DEPLOYMENT.md once; record the result here.
* Status: open.

## STREAM-001 - Stop reaches only the backend process that runs the answer

* Severity: P3
* Since 2026-11-04 an answer keeps generating after the browser disconnects (`services/detached_stream.py`); Stop cancels it via `save-partial`, which marks the stream id in an in-memory registry. With several backend processes, a Stop handled by another process does not reach the generating thread: the answer finishes and the existing interrupted-answer upgrade replaces the stopped text with the full answer. Also, a Stop that arrives after the answer was already saved adds the stopped text as a second assistant message. The dev setup runs one process.
* Proposed fix if the backend is scaled out: keep cancellations in Redis (`REDIS_URL`) or the database.
* Status: open (accepted for single-process deployments).

## PROJ-001 - Browser-saved projects could be copied twice from two tabs

* Severity: P4
* The one-time copy of projects saved in the browser by older builds (`projectService.importLocalProjects`) is de-duplicated within a tab but not across tabs: opening two tabs at the same moment on the first load after the upgrade can create a project twice. Delete the duplicate on the project page.
* Status: open (rare, one-off).

## AUTH-001 - Open sign-up has no e-mail verification

* Severity: P2 (owner decision; follow-up to opening individual sign-up on 2026-11-04)
* Anyone can register any address, including a colleague's work e-mail. If that address later belongs to an organisation member or owner, the org admin gets "An account with this e-mail address already exists" (`backend/app/api/organisations.py`, member creation) and activation for that e-mail cannot complete.
* Every self-registered account joins `DEFAULT_ACCESS_GROUP` (`all`), so it can query the whole knowledge base and spends provider quota. The only abuse limit is the per-IP `/api/auth/` rate limit; per-user daily budgets (audit F-21) are not built.
* Fix options: e-mail verification (needs an e-mail sender), or let a Super Admin convert/claim an individual account into an organisation; F-21 budgets.
* Status: open (owner).

## UI-001 — Tailwind colour and text-size utilities have no effect on `<button>` elements

* Severity: P3 (visual; app-wide)
* Observed 2026-11-03 in headless-Edge screenshots of `ChatMessage`: `frontend/src/index.css` line 17 has `button{color:inherit}` outside any CSS layer. In Tailwind v4, un-layered CSS beats every utility class, so `text-*` and `hover:text-*` on a `<button>` are ignored and the button takes its parent's colour. Example: the answer action icons (`promptActionClass`, meant to be `text-slate-400`) render in the body ink colour.
* The same applies to line 16, `button,input,textarea{font:inherit}`: `text-xs`, `font-semibold` etc. on a `<button>` are ignored and the button takes its parent's font size (usually 16px). Seen 2026-11-04: the admin Grounding badge in the answer header was oversized and pushed the header badges onto two lines (fixed locally); the admin "Sources (n)" button below an answer is still larger than its `text-xs` class intends.
* Line 18, `a{color:inherit;text-decoration:none}`, does the same to links: `text-*` and `underline` on an `<a>`/`<Link>` are ignored.
* Workaround used: the disclaimer's Regenerate link puts its colour on an inner `<span>`; the Grounding badge puts its text size on its label `<span>`; the chat "Org" button and the "View in Knowledge Hub" links put size, colour and underline on inner spans.
* Fix: move both rules into `@layer base { ... }` (Tailwind's preflight already sets them there). This changes the colour and size of every button whose `text-*`/`font-*` classes were being ignored, so review the main pages visually before shipping it.
* Status: open (owner decision).

## LLM-002 — Local provider configuration names unusable models

* Severity: P2 (owner action; `.env` not edited)
* Observed 2026-11-02 with a one-word live probe per configured model:
  - `LLM_MODEL=llama-3.3-70b-versatile` returns 404 `model_not_found` for this Groq key, so the first Groq call after every 1-hour cooldown is wasted;
  - `gemini-3.8-flash` returns 429 quota exceeded;
  - `apodex/apodex-1.1-mini:free` is no longer served by OpenRouter (now removed from the code defaults).
  - Every other configured model answered: Groq qwen/qwen3.8-27b, gpt-oss-120b, gpt-oss-20b and allam-2-7b; gemini-2.5-flash; OpenRouter liquid and nemotron.
* Fix: set `LLM_MODEL` to a model the key can use (for example `openai/gpt-oss-120b`, as in `.env.example`), and drop `apodex/...` from `LLM_OPENROUTER_MODELS` if the local `.env` sets it.
* Status: open (owner).

## TEST-002 — Rate-limit expiry test depends on host uptime

* Severity: P3 (test bug, not a product bug)
* Affected: `backend/tests/test_audit_auth.py::test_f06_memory_backend_caps_keys_and_expires_buckets`
* Observed 2026-11-02: it fails whenever the host has been up for more than about 2.8 hours. The test patches `time.monotonic` to return `10_000.0` to simulate "later", but on Windows `monotonic()` is system uptime (11,435 s at the time), so 10,000 lies in the past.
* Proposed fix: patch to `time.monotonic() + 10_000`. Not changed (unrelated to the fallback work).
* Status: open.

## TEST-003 — Some tests assume `.env.example` defaults

* Severity: P3 (test isolation, not a product bug)
* Affected: `test_repo_retrieval_and_comparison.py::test_feature_flags_default_to_false`, `test_source_registry_and_web_sources.py::test_web_sources_feature_flag_defaults_to_false`, `test_solution_design_answers.py::test_tight_budget_asks_gpt_oss_for_low_reasoning_effort`, `test_provider_search_fallbacks.py::test_web_search_returns_no_results_when_tavily_is_unavailable`, and `test_conversation_memory.py::test_15_graceful_operation_empty_history` (calls live providers and gets `web` with multi-source on). Also `test_document_attachment_flow.py::test_rag_query_with_attached_document`: it needs a working LLM key and returns `unavailable` (`missing_api_key`) when provider keys are blanked for an offline run (2026-11-04).
* Observed 2026-11-03: they read the real `.env`, which on this machine enables `REPO_SOURCE_ENABLED`, `MULTI_SOURCE_COMPARE_ENABLED`, `SAP_WEB_SOURCES_ENABLED`, sets `GROQ_TOKENS_PER_MINUTE=9000` and a `WEB_SEARCH_API_KEY`. With the template values as OS environment overrides (`REPO_SOURCE_ENABLED=false MULTI_SOURCE_COMPARE_ENABLED=false SAP_WEB_SOURCES_ENABLED=false GROQ_TOKENS_PER_MINUTE=8000 WEB_SEARCH_API_KEY=`) the first four pass.
* Proposed fix: have these tests patch the settings they depend on, as most of the suite does.
* Status: open.

## TEST-004 — Stale expectations in router and comparator tests (pre-existing)

* Severity: P3
* `test_query_router.py::test_path_a_greetings_bypass_retrieval`, `test_path_a_emotional_bypass_retrieval`, `test_streaming_path_a_greeting` expect `source_type == "direct_llm"` for greetings; `rag_service` returns `"conversational"` on that path (the line predates the 2026-11-03 merge). Decide which value is the contract (the UI `SourceTypeBadge` reads it) and align the other.
* `test_repo_retrieval_and_comparison.py::test_comparator_kb_wins_when_strongest` and `test_comparator_authority_weighting_ranks_official_over_repo` get `github_repo` as the winner with every input mocked. `backend/app/retrieval/` was not touched by either side of the merge.
* All five failed identically before and after the 2026-11-03 merge fixes. Not changed.
* Status: open.

## LLM-003 — No whole-request deadline across the LLM tiers

* Severity: P3
* Observed: each model call times out after 45 s and timeouts put the model on a 60 s cooldown, but a request whose every model times out can wait up to 9 x 45 s before the web-search fallback runs.
* Proposed fix: a per-request generation deadline that skips the remaining tiers and goes straight to web search.
* Status: open.

## DOC-001 — Compose stack is for local dependencies

* Severity: Informational
* Observed: Docker Compose runs PostgreSQL/pgvector; optional SAP web search is through Tavily. FastAPI and React/Vite are run on the host for development.
* Guidance: use `SETUP.md` for a fresh checkout (`docker-setup/README.md` now points there). It is not a production deployment manifest.
* Status: documented.

## SEC-001 — Security audit remediation incomplete

* Severity: P1
* Observed: initial fixes cover public demo login, privilege assignment, token expiry/revocation, direct RAG metadata, bounded uploads with signature and PDF page checks, process-local rate limits, admin SSE token URLs, explicit CORS, response headers, and share revocation.
* Remaining: MFA and renewal tokens, distributed/per-user rate limiting and hash concurrency bounds, streamed evidence-marker stripping, parser extraction timeouts and decompression limits, shared-link expiry, encrypted/tested backups, complete dependency scan/upgrades, and full isolated-database suite. Production TLS/proxy/header configuration must be verified at deployment.
* Verification details: `NEXT_SESSION.md`.
* Status: partial; follow-up required.

## DB-001 ? Migration behavior needs deployment verification

* Severity: P2
* Affected files: `backend/alembic.ini`, `backend/migrations/versions/`
* Observed: Alembic revisions 0001 through 0004 manage application schema changes; startup applies pending migrations only when `AUTO_MIGRATE=true`.
* Remaining: verify rollout and restore procedures against a production-like backup before enabling automatic migration in production.
* Status: migration framework implemented; deployment verification open.

## MEM-001 — Rolling summary is bounded and lossy

* Severity: P2
* Affected files: `backend/app/services/conversation_memory_service.py`, `backend/app/models/chat.py`, `backend/app/database.py`
* Observed: ordered old-message excerpts are processed once, but each excerpt caps at 500 characters and the aggregate summary caps at 4,000 characters, retaining only its tail.
* Root cause: deliberate bounded extractive summary; it is not a transcript.
* Proposed fix: evaluate usefulness before changing limits; full messages remain available through history retrieval.
* Status: partial by design.
* Regression tests: `test_16_summary_covers_messages_that_leave_recent_window_and_is_idempotent`, `test_19_concurrent_summary_updates_do_not_duplicate_excerpts`, and `test_17_summary_failure_does_not_advance_watermark`.

## QA-001 — Focused pytest result not captured

* Severity: P2
* Affected files: test execution environment.
* Observed: the runner returned partial dots and detached before pytest emitted its final summary.
* Expected: a completed report with exit status, passed/failed/skipped counts.
* Root cause: unconfirmed; likely execution-wrapper timeout/streaming behavior.
* Status: resolved for this session: focused isolated suite completed with 54 passed and 2 deselected.

## QA-002 — Full suite blocked by local runtime/storage failure

* Severity: P2
* Affected files: test environment; `backend/tests/test_security.py` triggers ingestion.
* Reproduction: `py -3.14 -m pytest -q backend/tests -m "not live" --tb=short` against isolated PostgreSQL.
* Observed: Python 3.14 access violation in Torch/Transformers during batch embedding inside ingestion. Docker then reported a read-only containerd metadata store and C: had no free bytes.
* Expected: completed suite summary and recoverable test container.
* Root cause: Python extension crash observed; Docker metadata cause is unknown.
* Proposed fix: restore Docker Desktop storage, then rerun ingestion on a supported stable Python/Torch runtime.
* Status: environment blocked; pytest counts unavailable.

## DOCKER-001 — Docker Desktop WSL data-disk startup failure

* Severity: P1 for local startup; recovered on 2026-10-27.
* Affected configuration: Docker Desktop/containerd and existing `sap_assistant_postgres` container.
* Initial evidence: read-only internal container `hosts` path, missing `runc`, containerd image blob I/O error, host port 5434 refused. A normal container start and Docker Desktop restart did not recover it.
* Root cause evidence from Docker Desktop logs: `wsl-bootstrap` failed formatting `/dev/sde` (`mkfs` exit 1), then WSL could not detach `docker_data.vhdx` (`Operation not permitted`). The deeper reason for the VHD formatting/detach failure remains unknown.
* Recovery: ran `wsl --shutdown` after saving work; then `docker desktop start`. Existing containers and volume resumed. No factory reset, volume deletion, or container removal occurred.
* Historical verification (2026-10-27): PostgreSQL was healthy on 5434; app database role connected; backend `/health` was healthy with 62 documents and 12,406 chunks. On 2026-10-31, port 5434 had no listener and this session could not access Docker Engine. No backup artifact has been created.
* Separate health-check limitation: Compose's `pg_isready -U sap_assistant -d sap_assistant` reports server readiness but does not authenticate. The existing cluster has database `sap_assistant` but no role `sap_assistant`; app role `sap_brim_ai` works. Backend `/health` is the verified app-level connection check.
* Status: recovered; monitor Docker Desktop startup. Back up the logical cluster before any future reset/recreation.
## PERF-001 - Scholar (RAG) answers are slow by design of the serial pipeline

* Severity: High (user-facing latency)
* Observed in code (not profiled against live providers): every stage runs serially in one request thread. Main costs, largest first:
  * LLM provider cascade: `generate_answer` and `generate_completion` try every configured model of Groq, then Gemini, then OpenRouter, each with a 45 s timeout and no whole-request deadline or circuit breaker. A Groq `finish_reason=length` discards the output and regenerates on the next model.
  * Up to 4-6 LLM calls per answer: optional answer-style classifier (Groq, 4 s timeout, rule miss only), generation, repair after a failed grounding gate, and a full web-backed regeneration plus repair when the gate still fails.
  * Web fallback fires when `document_match_score < DOCUMENT_MATCH_THRESHOLD` (0.80). Calibrated rerank scores for real chunks are typically ~0.5-0.75 (see the 0.5425 CI-query observation), so Tavily likely runs on most Scholar queries; it can make two sequential calls (help.sap.com, then all approved domains) with raw page content.
  * Retrieval is repeated per aspect: up to 11 scenario aspects plus up to 5 restriction-scope expansions, each with COUNT(*), query embedding, a full 12,406 x 384 matrix product and a Python BM25 loop.
  * Grounding verification runs up to three times per candidate (initial, after repair, after guard) and again on the web retry.
  * Streaming buffers the whole verified answer before the first token (F-03), so time-to-first-token equals total pipeline time.
  * Cold start: the embedding model and the full chunk table with vectors load on the first query, and again whenever the chunk count changes.
* Guidance: measure stage timings first (diagnostics already record `elapsed_time_ms`); likely wins are a whole-request deadline, fewer models per provider with shorter timeouts, a calibrated `DOCUMENT_MATCH_THRESHOLD`, parallel aspect retrieval or batched aspect embeddings, and warming the embedding model/cache at startup.
* Status: open. Redundant scoring loops in grounding/retrieval were removed on 2026-10-31 (output-identical); the structural causes above remain.
* Measured 2026-11-01 (live providers, `sap_brim_ai_test` with 31,247 chunks, owner `.env`): index build 9.6-10.0 s inside the first request (about 4 s row load, 6 s Python indexing); Tavily 2.5-4.8 s per search; Groq generation 2-3 s; `LLM_MODEL=llama-3.3-70b-versatile` returns 404 on every call. With `MULTI_SOURCE_COMPARE_ENABLED=true` (owner `.env`; default false) the comparator web-searches every Scholar question, even at document match 0.92-0.98, and web evidence won both comparisons. A 6-part incident question took 69 s: Groq free-tier per-minute token limits rejected the 5.4k-token prompt (429/413), so Gemini wrote it in 34 s, then the grounding repair regenerated it on Gemini in 25 s.
* Fixed 2026-11-01: index warm-up off the request path at startup and 5 s after invalidation (`RETRIEVAL_CACHE_WARMUP`); comparator searches question parts concurrently (6 parts: 27.4 s sequential sum, 8.6 s wall); `ModelCooldowns` skips models after 404/decommissioned (1 h), 429 (retry-after, else 30 s) or timeout (60 s); query rewriter has no hidden SDK retries and a 10 s timeout. Measured after: first question after startup 16.8 s to 9.6 s, a typical question 6.2 s to 5.2 s.
* Still open (owner decisions): comparator web search on every question while compare mode is on; the 404 `LLM_MODEL`; Groq TPM tier for large prompts; the repair pass regenerating the full answer; answers buffered until verification (F-03); about 5 s of Hugging Face Hub checks at startup (`HF_HUB_OFFLINE=1` once the model is cached).

# RAG generation availability

The RAG pipeline no longer converts retrieved passages into fallback answer text. If no allowed model produces a candidate, clients receive a generic unavailable answer and `verification_status: "unavailable"`; rejected grounding triggers one web-backed retry when enabled, then fails closed if still unsupported. Default provider order is Groq, Gemini, OpenRouter; explicitly empty allowlists disable external calls. Runtime provider credentials and quotas remain unverified because secrets and `.env` contents were intentionally not inspected. There is no provider circuit breaker or whole-request deadline.

## ENV-002 - Low-memory host destabilises long test runs

* Severity: Medium (verification reliability)
* Observed 2026-11-01: with about 1.5 GB free RAM, the Docker VM restarted during `test_audit_access.py`, OpenBLAS could not allocate in the `test_f42` subprocess, combined pytest runs crashed with Windows access violations, and Vitest fork workers timed out. All affected tests passed when rerun in isolation.
* Workaround: one pytest file per process with `OPENBLAS_NUM_THREADS=1`; `npx vitest run --maxWorkers=1`; stop scratch servers before test runs.
* Status: open (host capacity).

## DB-002 - Dev server auto-migrates the real database on reload

* Severity: Medium
* Observed 2026-11-01: `uvicorn --reload` with the default `AUTO_MIGRATE=true` applied `0006_organisations` to the real `sap_brim_ai` database as soon as new backend files appeared. Additive, verified harmless this time.
* Guidance: set `AUTO_MIGRATE=false` for the dev server during schema work and migrate deliberately after a backup.
* Status: open.

## SETUP-001 - Fresh installs retrieve nothing until document tiers are set

* Severity: P2
* Affected files: `backend/app/models/document.py`, `backend/app/ingestion/ingest.py`, `backend/app/services/document_processing_service.py`, `backend/migrations/versions/0004_document_source_tier.py`
* Observed: new `Document` rows default to `source_tier="self_authored"` and `retrieval_service.hybrid_search` skips that tier unless `INCLUDE_SELF_AUTHORED_DOCS=True`. Migration 0004 back-fills the reviewed `DOCUMENT_TIER_MAPPING` only for rows that already exist, and neither ingestion path applies the mapping, so on a fresh database every ingested document is excluded from Scholar retrieval. The admin UI has no tier control (`PATCH /api/documents/{id}/tier` only).
* Workaround: documented in `SETUP.md` §9.3 (`INCLUDE_SELF_AUTHORED_DOCS=True` for development, or set tiers via the API).
* Fix needs an owner decision: apply `DOCUMENT_TIER_MAPPING` at ingestion time and/or add a tier control to the Document Manager.
* Status: open.

## FE-001 - Frontend API address is hard-coded

* Severity: P2 (blocked any non-localhost deployment)
* Resolved 2026-11-04: `frontend/src/services/apiBase.ts` resolves `VITE_API_BASE_URL` at build time and defaults to the same-origin `/api`; the Vite dev/preview server proxies `/api` to `http://localhost:8000` (`VITE_DEV_API_PROXY_TARGET` overrides) and the production Caddy container proxies it to the backend. `RAGInspectorPanel.tsx` uses the same base. The two `new URL(...)` calls (chats, documents) now build query strings without an absolute base. The build CSP `connect-src` is `'self'` unless an absolute `VITE_API_BASE_URL` is set. Regression: `src/services/apiBase.test.ts`.
* Status: resolved.

## API-001 - Smaller inconsistencies found during the 2026-11-02 documentation review

* `.markdown` is accepted by admin upload (`SUPPORTED_EXTENSIONS`) but `document_extractor.extract_document` has no branch for it, so processing such a file would fail.
* `POST /api/rag/query` still returns `source_type`, `grounding_score`, `verification_status` and `external_search_used` to non-admins, unlike the chat message endpoints.
* `POST /api/chats/extract-document` docstring says 25 MB; the code limit is 10 MB.
* Swagger "Authorize" uses `tokenUrl=/api/auth/login`, which expects JSON, so the OAuth2 password form probably does not work (unverified); paste a token instead.
* Several settings have no runtime effect (`GROUNDED_*`, `CONTEXT_*`, `DEDUPE_SIMILARITY_THRESHOLD`, `ENABLE_SENTENCE_COMPRESSION`, `SHADOW_MODE_ENABLED`, `USE_CORPUS_METADATA_V2`, `RATE_LIMIT_MAX_RETRIES`, `RATE_LIMIT_BASE_BACKOFF_SEC`, `TIER_WEIGHT_OFFICIAL_DEV_DOCS`, `TIER_WEIGHT_OFFICIAL_HELP_DOCS`, `TIER_WEIGHT_SAP_COMMUNITY`).
* Status: open; not changed in the documentation pass.

## RAG-STAGE-001 - Staged RAG changes are unmeasured and unverified against a database

* Severity: P2 (before enabling in production)
* Added 2026-11-14. The trace, evidence-quality, adaptive-router, corrective-retrieval and thin-evidence stages are covered by offline fake-based tests only. Not verified: any run against PostgreSQL (including group-restricted / cross-tenant retrieval), a live provider, a Docker image, a real corpus, or answer quality and latency (the offline timing run was skipped: database unavailable).
* Behavior differences to know about: lightweight retrieval for simple questions only applies when `SIMPLE_SAP_FAST_PATH_ENABLED` is on (default off); simple SAP questions are exempt from the thin-evidence policy (never strict/abstain); MIXED_QUERY routing is unchanged; MIXED memory (`historical_memory`) questions can abstain with an empty KB (fixed in the final fix wave, 2026-11-15: a request with conversation memory is never thin or abstained); a web retry under strict grounding can make two repair calls (now pinned by a test: exactly two, one per finalize pass); the optional-stage time budget is checked per query, so one slow query can overrun by its own duration.
* Next: start PostgreSQL, run the DB-blocked tests listed in `NEXT_SESSION.md`, then time 40 questions flags off vs on. Roll back by setting the flags to false (`DEPLOYMENT.md`).
* Status: open.

## RAG-STAGE-002 - Corrective retrieval is deterministic only (LLM rewrite deferred)

* Severity: P3
* Added 2026-11-14. The corrective round only fires for a multi-aspect question with a zero-passage aspect, or an identifier/module named in the question that is absent from the passages. Weak confidence alone, or a single-aspect empty retrieval, produces no follow-up query. The optional LLM-based query rewrite named in the plan was not built.
* Corrected 2026-11-15 (final fix wave): the zero-passage-aspect follow-up was the part's own text, i.e. the first-round query again (`hybrid_search` normalises whitespace, so even its cache key matched), and could never add evidence. A follow-up now never repeats a first-round query (the question or a part's text), so a zero-passage aspect alone produces no follow-up; the round fires only for an identifier or module named in the question but absent from the passages. Still a narrow net. Also fixed: the hop and the corrective round used to overwrite a part's score with the score of their follow-up query (inflated by identifier bonuses), which could switch off the web fallback and the thin decision for multi-part questions; they now add passages and evidence counts but never raise part scores or `document_match_score`.
* Status: open (deferred by decision).

## RAG-STAGE-003 - Cross-encoder rerank needs the model baked into the image

* Severity: P3 (flag is off by default)
* Added 2026-11-14. `CROSS_ENCODER_RERANK_ENABLED` loads `cross-encoder/ms-marco-MiniLM-L-6-v2` with `local_files_only=True`; with the model absent the load fails, the old order is used and one warning is logged. A failed load is sticky for the process, so a restart is needed after the model is added. Inference is synchronous on the request thread; latency is unmeasured, and the real model has never been loaded here. If `predict` returns fewer scores than candidates, chunks are silently dropped (should raise and fall back). Fixed 2026-11-15 (final fix wave): a score-count mismatch is now an inference failure (`None`, old order kept, one warning). When enabled the reorder runs on every `rerank_kb` call (each question part, hop, corrective round, scope retrieval, probe): up to about 15 calls of 20 pairs for a multi-part question; latency unmeasured.
* Next: bake the model into the backend image (`DEPLOYMENT.md`), measure latency, then decide on enabling.
* Status: open.

## RAG-STAGE-004 - `answer_quality_evaluator.py` does not count the abstain as a correct refusal

* Severity: P4
* Added 2026-11-14. `evaluate_correct_refusal` (about line 180) decides a refusal from `verification_status in ("abstention", "refusal")` or answer-text markers; the new abstain has `source_type` `insufficient_evidence` and `verification_status` `insufficient`. `citation_evaluator.py` and `followup_evaluator.py` were fixed; this file has uncommitted owner edits and was left alone.
* Status: open (needs the owner).

## RAG-STAGE-005 - The abstain is effectively unreachable with a populated corpus (no relevance floor)

* Severity: P2 (behavior to know before relying on the abstain)
* Added 2026-11-15 (final review I2). The abstain only fires when no document is visible to the user, the corpus or chunk cache is empty, and web search finds nothing, because `hybrid_search` has no relevance floor: it always returns the nearest passages, however off-topic. For a question the knowledge base does not cover but a populated corpus, the default outcome is a strict answer built from the off-topic passages plus one repair call plus the "could not be confirmed" notice, and it is metered.
* A relevance floor for "usable evidence" was deliberately NOT added: it changes what is abstained and needs measurement on a live corpus (unreachable here). Owner decision.
* Status: open (needs the owner and a live corpus).

## RAG-STAGE-006 - Default-on thin-evidence policy: blast radius unmeasured

* Severity: P2 (before production)
* Added 2026-11-15 (final review I4). With `THIN_EVIDENCE_POLICY_ENABLED` on (the default per the approved spec), every weak-evidence question in a deployment without a working web-search key flips from Reference mode to strict mode with one extra metered repair call. How many questions that affects is unmeasured.
* Recommendation: set `THIN_EVIDENCE_POLICY_ENABLED=False` until it has been measured on a live corpus. The default was first kept True because the owner-approved spec fixed the defaults.
* Update 2026-11-16: the owner asked for the rollout issues to be fixed before merge, so the default is now **False** (`config.py`, `test_rag_stage_trace.py::test_flag_defaults`; the spec carries a dated amendment). With it off, thin evidence keeps today's Reference-mode behavior and the abstain never happens. Enabling it still needs a measurement on a live corpus (how many questions turn thin, what the extra repair call costs).
* Status: mitigated by the off default; turning it on remains an owner decision after measurement.

## RAG-STAGE-007 - A legacy test can reach a live provider when the stage flags are forced on

* Severity: P3 (test hygiene)
* Added 2026-11-15 (final review disclosure). During the final review a flags-forced-on run of a legacy test made one live Groq call (about 3k tokens, local `.env` key), because `test_reference_mode::test_pipeline_publishes_the_experts_answer_without_notice_or_web_retry` never stubs `repair_answer` under the strict path. Normal runs pin the stage flags off (`conftest.py`), so that test does not take the strict path there.
* Recommendation: a conftest guard that blanks provider keys so no test can reach a live provider.
* Fixed 2026-11-16: `backend/tests/conftest.py` blanks `GROQ/GEMINI/OPENROUTER_API_KEY` (and the three fallback keys of each), `LLM_API_KEY` and `WEB_SEARCH_API_KEY` on `settings` and removes them from `os.environ` before any service is imported (the LLM service reads its keys when it is created). `test_no_live_provider_keys.py` (14 parametrised key checks + the LLM service/fallback-key check) pins it; it failed before the guard because the local `.env` holds real keys.
* Status: fixed.
# AUDIT-20261127 — Runtime verification is incomplete

* Severity: P2
* Production Docker images built successfully during the audit cleanup, but the isolated runtime-stack image/health and internal-network verification could not finish: the approval service rejected the required elevated Docker command for exhausted workspace credits. Treat INF-02, INF-10 and INF-21 as implemented but unverified. The temporary isolated stack should be stopped by an operator once Docker authority is available.
* Status: open.
