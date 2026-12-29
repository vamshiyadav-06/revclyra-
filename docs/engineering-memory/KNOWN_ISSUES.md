# Known issues

## Found during the deployment lifecycle work (2026-12-29)

- **The public smoke test needs a route from the server to its own public address.** Without one, deploy with `SMOKE_RESOLVE_IP=127.0.0.1`, or a healthy release is rolled back.
- **A deployment killed with SIGKILL while a migration runs** can leave the migration container working for a moment. The next deployment waits for its database lock; read the reported schema again before restoring anything.
- **`scripts/staging/deploy.sh` is unchanged** (no lock, tag per commit, records after `/health` only). Do not use it for production or Jenkins.
- **The database dump and the document archives are taken one after the other**, not as one snapshot. Files written in between can be missing from one of them.

## Found during the provider connectivity work (2026-12-28)

- **The backend image did not build** - RESOLVED 2026-12-28 (see CHANGELOG, "Production image builds"). The CI job `images` now builds every production image.
- **GitHub ingestion cannot run in the production stack** (confirmed 2026-12-28 with the real images): the crawler runs in `ingest-worker`, which is only on the internal `database` network and cannot resolve or reach `egress-proxy`. A started job ends with failed links ("The approved destination could not be reached"). Uploads, chat and the Knowledge monitor (backend) are not affected. Untrusted files are parsed in a child process that seccomp denies every socket, so parsing isolation does not depend on the container's network. Options, owner decision: (1) set `GITHUB_INGESTION_ENABLED=false` until needed; (2) a separate crawler container on `database` + `egress_clients` that never parses; (3) add `egress_clients` to `ingest-worker`. `test_deployment_config.py` pins today's network.
- **Timing-sensitive test** (`test_ingestion_and_chat_reuse_the_same_pinned_profile_encoder`) - RESOLVED 2026-12-29: the case with the fake encoder no longer imports torch. The 2 s limit and all assertions are unchanged.
- **Slow Gemini fallback:** when Gemini cannot be reached, the SDK's own retry may repeat a generation call for up to 600 s before the next provider is tried. Existing behaviour, unchanged; the health check and preflight disable it.

## Phase 4 answer quality: open items (2026-12-26)

- **Expert review pending:** all 119 rows of `sap_brim_eval_v3.jsonl` are `draft`; every figure is provisional until an SAP BRIM expert returns `backend/evaluation/results/review/sap_brim_eval_v3_review_round1.xlsx` (import with `backend/evaluation/review/import_review.py`).
- **No clean merged-code baseline yet:** `p4-baseline-merged` had 11 keyword-only searches (the test suite ran alongside it), and `p4-after-claim-check` stopped at 104/119 when the Gemini daily quota ran out (`GenerateRequestsPerDayPerProjectPerModel`; v3-080 onward unscored, answers fell back to web sources). The accepted baseline is the clean pre-merge `p4-baseline`. One full run needs about 25-30 minutes and roughly 250 Gemini judge and answer calls.
- **Provider mix changes the numbers:** Groq daily limits push answers to Gemini (17 of 119 in `p4-baseline`, 53 in `p4-baseline-merged`), so run-to-run differences are not only code changes.
- **Claim checker:** agrees with the judge on about 59 % of checkable statements and calls about 38 % "supported" that the judge rejects. Scoring only cited passages (Task 7) changed nothing on 551 statements and was reverted; 15 of 16 judge-checkable statements it downgraded to `partially_supported` were ones the judge rejected, so how `partially_supported` is treated is the next thing to measure (a grading/publication change, needs owner approval).
- **Self-judged baseline:** 17 of 119 `p4-baseline` answers were written and judged by Gemini; the runner now prevents this (other-provider judge, else unscored), so the next clean run's claim figures are not directly comparable with `p4-baseline`.
- **Deferred minor findings from the final review:** the spreadsheet reader does not decode Excel `_xHHHH_` escapes (`_x000D_` after pasting CRLF text); `check_sources` does not apply the default access-group filter; the import report does not list dataset rows missing from the sheet, lists an ID with decided and undecided duplicates as both, and a deleted Notes column wipes drafting notes; `latest_summary` compares `generated_at` as strings; a cited passage beyond the 8 shown to the judge is listed without text; `compare` does not check judge provider/model, retrieval profile or reference mode.
- **Reference-mode removal decision** still with the owner; **pending documents** and the production corpus may differ from the stand-in corpus the runs use; the **weekly run** is documented (DEPLOYMENT.md) but not scheduled on a server.

## Integration verification blocker: duplicate test-database Alembic rows (2026-12-25) - RESOLVED 2026-12-25
- Resolved: the schema of `revclyra_emb_test` was checked to contain both branches (`citations.source_url`, `knowledge_sources.last_scan`, `llm_usage_events.cached_tokens`/`optimization_id`, the `ingestion_staged_*` tables), then only the stale `0030_ingestion_staged_embeddings` row was deleted from that disposable test database's `alembic_version`. The full backend suite runs again (2026-12-26: 4130 passed, 25 skipped, 2 xfailed). The staging copy `revclyra_emb_staging_1225` was migrated to `0033_merge_main_staged`. The live database was not touched.

- Offline Alembic graph is consistent and has one head, `0033_merge_main_staged`; all revision IDs fit the existing 32-character version column.
- The disposable `revclyra_emb_test` database currently reports both `0030_ingestion_staged_embeddings` and `0033_merge_main_staged` in `alembic_version`. The latter descends from the former, so the guarded pytest fixture rejects the overlapping current revisions before tests execute.
- No reset, purge, stamp, or manual metadata edit was performed. Database-backed backend test results are blocked until the test database is safely reconciled. Production and `revclyra_emb_staging_1225` were not accessed by these checks.

## Pillow CVE-2026-137940: fixed by a vendored patched build; audit still lists it (2026-12-22)

- GHSA-rr9w-vmjp-9cg9 (medium): ImageMath `I`-mode divide/modulo of INT32_MIN by -1 crashes the process (SIGFPE); affects pillow <= 13.0.0. Upstream fix f1d7ae1 (PR #10641) merged, not released; PyPI latest is still 13.0.0.
- Fixed in the deployed code: the lock pins `pillow==13.0.0+revclyra.1` from `backend/vendor/wheels/` (official wheel, only `PIL._imagingmath` rebuilt from the official sdist + the verbatim upstream patch; reproducible recipe and verification in `backend/vendor/pillow/README.md`). Advisory PoC: crash before, correct values after.
- **CI `dependency-security` still fails on it:** `audit_requirements.py` maps the build to upstream `13.0.0` on purpose (a version-based scanner cannot see a backport; mapping the local label through would also hide future `last_affected: 13.0.0` advisories). Making the job pass needs an owner decision: an advisory-ID-scoped backport record (e.g. `--ignore-vuln GHSA-rr9w-vmjp-9cg9` only while the lock pins exactly this build hash) plus an `ACCEPTED_RISKS.md` entry. Not implemented.
- When Pillow releases a fix: pin it from PyPI and remove `backend/vendor/`, both `--find-links` options (Dockerfile, CI backend job) and the `pillow` entry in `LOCAL_BUILDS` (README "Remove this when").
- The local Windows `.venv` still has the official Windows Pillow 13.0.0 (the patched build is Linux x86_64 / cp312 only); RevClyra does not call `ImageMath`.

## Provider quota limits (2026-12-17)

- No provider limits are configured in `.env` or the dev DB: the dashboard correctly shows "Not configured" until an administrator enters values known from the provider plans (none is assumed).
- Provider rpm/tpm/daily apply per quota group (by default all keys of a provider share one group); key limits are separate per key. Remaining provider-side quota is never read from the providers.
- Requests per minute are not refunded when a call fails (same as the provider counters); tokens are.
- Older admin overrides stored with 0 for empty fields now read as "Unlimited" (enforcement unchanged: no limit).

## GitHub knowledge ingestion (2026-12-16)

- SAP documentation sites (help/developers/community/pages.community/learning.sap.com) disallow generic crawlers in robots.txt; their links are recorded as skipped `robots_txt`. Ingesting them needs SAP permission or another source (owner decision); do not bypass robots.txt.
- Unauthenticated GitHub API: 60 requests/hour; large crawls wait (`api_blocked_until`). Set `GITHUB_TOKEN`.
- Embedding on CPU is the bottleneck (~1-25 chunks/s observed); the KB queue drains well after the crawl completes.
- `progress_percent` counts cancelled links as finished, so a stopped job shows ~100%.
- Non-repository github.com pages (docs.github.com, api.github.com links in content) are reported as `domain_not_approved`.
- No scheduled sync yet (manual START only).

## LLM resource management (2026-12-17)

- Without `REDIS_URL` (the host dev backend) every resource limit, reservation and the queue are per backend process. With `LLM_RESOURCE_REQUIRE_REDIS` in effect (auto = ENVIRONMENT=production, or true) there is no per-process fallback: while Redis is unreachable new answers get 503, `/health/ready` reports `shared_state: false`, and answers already running end with the normal "unavailable" reply (they do not wait for Redis to return). The monitoring store (circuit breakers, usage counters, health) still falls back per process for 10 s per error.
- A Redis restart without persistence (the prod compose runs `--save "" --appendonly no`) erases live reservations and leases of answers in flight: for up to one lease period the provider/user concurrency can be exceeded by the calls that were running at that moment. Day/month counters are reseeded from PostgreSQL. Not observed exceeding limits in the restart load test, but not prevented by design.
- Durable queue: a stopped worker's waiting answers are released and shown to the user as "interrupted" (send again); they are not re-executed on another worker (their stream and context lived in the stopped worker). Detection takes up to WORKER_ALIVE_SECONDS (30 s) + LEASE_SECONDS (15 s).
- Remaining provider quota is shown only for limits configured here; provider-side quotas are not read from providers.
- The chat queue panel polls GET /api/llm/queue every 2 s only while an answer runs (one check 1.5 s after it ends); it was rendered in unit tests, not clicked through in a browser.
## LLM provider monitoring (2026-12-16)

- Live health check: `GROQ_API_KEY_FALLBACK_3` and `GEMINI_API_KEY_FALLBACK_1` are rejected by their providers; OpenRouter no longer offers `liquid/lfm-2.5-2.6b:free` (still configured). Replace/remove in `.env` (owner).
- "adaptive" routing windows (success rate, latency) are per process; counters, circuit state and spend are shared only with `REDIS_URL`.
- Without `REDIS_URL` the dashboard usage counters live in the backend process: `uvicorn --reload` (any code edit) or a restart clears them; the panel shows "Usage counted since ...". Streamed answers report estimated tokens (flagged); empty streams and client disconnects are not counted as failures.
- Without `LLM_MODEL_PRICING` every cost is "unknown" and budgets never trigger (preflight warns).
- The PERF-001 note below ("no circuit breaker") is superseded: a provider circuit breaker exists since 2026-12-16; the per-request cascade still tries every eligible model while the circuit is closed.

## LLM provider fallback (2026-12-16)

- **OpenRouter unreachable as a fallback with the then-current `.env`:** only `:free` models configured and `LLM_ALLOW_FREE_TIER=False`. Preflight now warns. Resolved by the owner setting `LLM_ALLOW_FREE_TIER=True` (2026-12-16).
- `GenerationResult.providers_attempted` can list a provider twice (second, last-resort pool pass), e.g. `['groq','gemini','groq']`; diagnostics only.
- Connection errors (provider down, refused) set no cooldown, so each request retries every model of that provider before falling over; timeouts cool down 60 s. Since the circuit breaker, this stops after 5 consecutive provider failures (provider skipped for `LLM_CIRCUIT_COOLDOWN_SECONDS`).
- First Gemini call in a process paid ~7 s before streaming (SDK import/configure); later calls faster. Not investigated further.
- Gemini failures are logged with the provider's raw error text (no key observed in it).

## Local environment (2026-12-15)

- `OrgConsoleLayout.test.tsx` `beforeAll` (pre-imports lazy routes) can exceed vitest's 10 s hook timeout on a loaded Windows/OneDrive machine; passes with `--hookTimeout=60000`.
- Host backend embedding warm-up took ~22 min once (cause not investigated).

## Embedding/retrieval remediation open items (2026-12-09)

- **Verified 2026-12-15 (minilm only):** the Docker image build/start with the bake step and the `/health/ready` health check (`docker-compose.local.yml`). BGE-M3 baking is still not verified.
- **Previously not verified:** the Docker image build/start with the new bake step (`bake_embedding_models.py`) and the `/health/ready` health check. Build host C: was full; Docker Desktop crashed under memory pressure during the session.

## OBS-001 - Monitoring: what Phase 3 does not cover yet (2026-12-25)

- **One process:** the Prometheus metrics, the per-minute window behind the Operations card and the last 10 server errors live in the API process's memory. Production runs `uvicorn --workers 1` (`backend/Dockerfile`); with more workers each would report only its own share (Prometheus multiprocess mode would be needed). A restart sets every counter to zero: Prometheus `increase()` handles the reset, and the card starts empty.
- **The ingestion worker exports nothing itself:** it has no metrics port. The API reads the queue, the live workers and the indexing rate from the database (cached 15 s, 2 s statement timeout); when it cannot, `/metrics` omits those gauges and the card says ingestion is unavailable, never zero.
- **Length continuations are not counted as calls:** a successful continuation adds nothing; a failed Groq continuation adds a failure (it passes through the model cooldown); failed Gemini and OpenRouter continuations add nothing. A provider's failure share can therefore differ slightly from the share of answers that failed.
- **CPU percentages cover only the time since the previous read:** `/metrics` scrapes and the Operations card share one psutil measurement, so the first read after a start shows 0 and two reads close together measure only the gap between them (seen live: 0% right after a scrape, 7% otherwise). The process figure is a share of one core, as in `docker stats`, so it can pass 100% (seen live: 104%).
- **Memory without a container limit is the whole machine's:** on a host without a cgroup limit (this laptop) the 85% check compares host memory and fires on a busy developer machine (seen live at 92-97%). In a container with a limit the limit is used and the used figure is the working set, usage minus the reclaimable file cache (unit-tested with cgroup v1 and v2 files; not yet run in Docker).
- **Model loading prints progress bars, not JSON:** with `LOG_FORMAT=json` every log record is JSON, but the embedding models' "Loading weights" progress bars go to stderr as plain text (4 lines per start, seen live). Log collectors keep them as plain lines.
- **No alert delivery:** `docker/monitoring/alerts.yml` holds the rules, but Prometheus is not deployed and no Alertmanager or notification channel is configured. Until then, warnings appear only on the Operations card, and only while someone has it open.
- **Rules not checked by Prometheus's own parser:** `promtool check rules` was not run (no promtool and no Prometheus image on this machine). Tests check the names, thresholds, severities, `for:` values and that every metric a rule uses is exported; the PromQL was reviewed by hand.
- **Prometheus and the card can disagree near a threshold:** `increase()` extrapolates and `histogram_quantile` interpolates between buckets, while the card counts recorded events in whole minutes (the current minute counts as one). A counter series created by its first event (a new provider, model and error combination) counts in Prometheus only from its second event. The 2-second bucket boundary makes the retrieval-time rule exact ("more than 5% of retrievals over 2 s").
- **Navigation label:** the Operations card sits at the top of the admin page that the navigation still calls "System configuration".
- **Identifiers still in some log lines (all predate Phase 3; left for the owner):** the rate-limit warning keeps the client address for anonymous callers (the only handle for blocking an abusive caller); the 500 handler's line carries the URL path (chat or document ids) and the exception text after the privacy filter; two stream log lines in `api/messages.py` carry full chat ids. Resource ids are not user identifiers, but they reach shipped logs.
- **Deferred from the final Phase 3 review (minor; not fixed):**
  - a. `RevClyraAllLLMProvidersFailing` is critical on a single failed call with no success in 15 minutes; a minimum volume (about 3) or two failing providers would stop quiet-hour false alarms.
  - b. `RevClyraIngestionBacklogOld` fires during large uploads that progress normally (every task gets `enqueued_at` when the job is created); also requiring "no task finished recently" would separate a big job from a stalled one.
  - c. Provider failures not counted: OpenRouter streams that break, hit the deadline or end incomplete (`LLMStreamInterrupted` is re-raised before `record_failure`), Gemini non-streamed empty or discarded replies, non-streamed deadline breaks.
  - d. The Sprint stream's success record hardcodes mode `sprint`, so a Scholar chat's identity replies and memory commands count under sprint (the new failure record uses the real mode).
  - e. CPU: the first process reading after a start shows 0% instead of no data; `system_cpu_percent` (JSON only) is per thread in psutil 7.2.2, so it covers an arbitrary interval.
  - f. Prometheus misses the first event of each lazily created counter series after a restart, so its alerts need one more event than the card; pre-creating the label sets the rules read would close the gap.
  - g. A paused job's queued tasks count as waiting in the Ingestion tile and in the stuck alert's count and message.
  - h. The card shows ingestion tasks, not jobs ("in N jobs" would answer "how many ingestion jobs are pending" literally); answer outcomes and the unavailable, failed, 5xx and unhandled counts are only in the JSON and in Prometheus.
  - i. Without a container limit, `memory_used_bytes` is the cgroup's working set while `memory_used_ratio` is the host's percentage.
  - j. The ingestion read can wait for a pool connection (10 s pool timeout plus 5 s connect) before its 2 s statement timeout, so under a slow database a scrape can pass Prometheus's 10 s `scrape_timeout` and raise a misleading `RevClyraBackendDown`.
  - l. Test gaps: no end-to-end test of the request id through the real detached producer thread (the streaming live check covered it once); `JsonLogFormatter` on the uvicorn handlers is untested.
  - m. Nits: compose hardcodes `LOG_FORMAT: "json"` (`${LOG_FORMAT:-json}` would let operators switch); the ingestion worker receives `METRICS_TOKEN` through `env_file` (blank it like `MFA_ENCRYPTION_KEY`); the comment at `rag_stages/trace.py:77` still says there is no request-id context variable; the JSON formatter drops `stack_info`.

## Embedding/retrieval remediation open items (2026-12-09)

- **Not verified:** the Docker image build/start with the new bake step (`bake_embedding_models.py`) and the `/health/ready` health check. Build host C: was full; Docker Desktop crashed under memory pressure during the session.
- **Transaction guard false removals (re-measured 2026-12-26, replaces the 2026-12-09 "about 40 %"):** on real retrieved passages (12 purpose cases, 8 passages each) 5 of 45 correct statements whose code is in the passages are removed (11 %), and all 96 wrong statements are removed. Of the 5, three are FARR_RAI_MON, whose only mention is a contrast line in another code's entry ("Not the RAR inbound monitor FARR_RAI_MON"): its purpose is not in the evidence, so removal is correct. Two are FPVA "create a dunning proposal": the passages naming FPVA call it "Dunning Proposal Run" (the guard keeps "run/execute/start the dunning proposal run"); "create" is only in a passage that does not name FPVA, and accepting that two-passage inference would loosen the guard for every code, so it was not changed. In the Phase 4 evaluation (v3, 23 T-code answers) the guard removed FPVA (v3-042, both runs) and FP06 (v3-041, pre-merge run only) with the code in the passages; the removed sentences are not recorded and could not be reproduced (provider quota), so the cause is open. On v3-042's own passages "Use transaction FPVA to create a dunning proposal" is kept. Fixed 2026-12-26: "Use transaction FPVA to execute dunning activities" was accepted (half of the object words, "dunning", was enough); a process noun that names the object ("dunning activities") must now be in the evidence, and "activity" is generic only in "mass activity". Regression cases added: `cs_fpva_disambig`, `wp_fpva_disambig_activities`, `wp_fpva_disambig_reverse`, `wp_fp08_disambig_reset`, `wp_fp08_disambig_clear` (46 must-remove / 37 must-keep, 0 errors).
- **Trap and invented-identifier answers:** in the Phase 4 runs 3-5 answers per run did not correct a false premise (a table asked about as a transaction, an invented report) although the guard removed nothing wrong; this is answer behaviour, not the guard, and is measured by the evaluation's behaviour pass rate.
- **Unverified registry entries:** `FKKINV_M` and `FKKBIX_M` were not checked against SAP catalogues; FKKINV_MA is the verified mass-run code.
- **KB content:** `00_Master_All_SAP_TCodes.pdf` p.37 lists the table COMM_PRODUCT as a T-code. The guard now blocks such claims, but the source PDF needs correction by the KB owner.
- **Labels not SME-reviewed:** the 44-case eval set is agent-verified only, and the corpus is a 746-chunk stand-in, not the production KB.
- **pgvector_hnsw latency:** at 50k chunks it costs about 2Ã— `memory` end to end (two SQL round trips; the planner picks exact plans under group filters); `memory` stays the default.
- **Memory limits:** API/worker limits are not certified on the production corpus (H-2 partial).
- **Model file format:** BGE-M3 still loads `pytorch_model.bin` (hash-verified pickle); a safetensors switch was not evaluated.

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
- `backend/app/ingestion/ingest.py` (the CLI path) does not use the queue and still writes `documents` rows without `source_path`. The disk scan repairs such rows when their file sits in a subfolder. Since 2026-12-24 `/admin/documents/ingest` queues instead of calling it.
- A changed file uploaded under an existing name becomes a second document with a suffixed name, as before. There is no "replace this document" flow. (Owner decision pending, 2026-12-24 audit: an upload is never allowed to overwrite a file today. A file edited on disk is handled as a replacement since 2026-12-24.)
- A timed-out chat answer shows the generic "couldn't generate a verified response" text. A dedicated timeout message needs the many exact-text checks of `UNAVAILABLE_RESPONSE` changed first (2026-12-24).
- Keyword-only chat answers (embedding model down) are labelled, but the note is plain answer text: a client that hides or rewrites the answer would hide it too. Only the embedding of the search query falls back; if the embedding model is down, conversation-memory vectors for new messages are skipped (as before) and admin knowledge-update probes still fail (2026-12-24).
- Saved BGE-M3 vectors begin with migration 0030. A task interrupted before it (job `cb32f95f`, FKKINVDOC at 320 of 470) redoes its vectors once. Staged vectors of a paused job stay in the database until the job is resumed and finished or cancelled (about 4 KB per chunk for BGE-M3) (2026-12-24).
- **Stale answers for repeated questions after a document changes (found 2026-12-25 staging; FIXED the same day):** `hybrid_search` and `batch_hybrid_search` answered a repeated identical query from `_query_result_cache` before the corpus check, so repeated questions kept citing a re-processed document's deleted chunks (60+ s observed, until any new question). They now call `_revalidate_index` first. Still by design: after a change, cached and new questions alike get the old index for up to `CACHE_VALIDATION_INTERVAL_SECONDS` (30 s) plus the background rebuild (23 s measured on staging). A change to profile vectors alone (BGE-M3 backfill without new chunks) is still noticed only by the profile check of an uncached question.
- When the intent LLM is rate-limited, the rule-based router can reject a real SAP question that names no SAP term ("How is the clearing control configured?" -> `OUT_OF_DOMAIN` after a Groq 429, 2026-12-25). Pre-existing; Groq rate limits were hit after 5 quick questions.
- `/health/ready` checks that the embedding models are loaded, not that they answer in time: with the model unresponsive every chat used keyword-only search while readiness said "ready" (missing model files do report not ready). Only the admin counter `degraded_lexical_only_searches` shows it (2026-12-25).
- External worker mode: a resumed job shows as running but nothing is processed until a worker process (`python -m backend.app.ingestion.worker`) is running; observed live on 2026-12-25 (resumed for 80 s, no worker).
- Laptop memory: each BGE-M3 process holds about 1.8-2.3 GB. With the staging API, the owner's own backend and the IDE, free RAM fell to 0.4 GB and commit headroom to 1.3 GB, so chat latency under an external worker was not measured (2026-12-25).
- **Test-database trap:** the live database is named `revclyra_emb_eval_test`; `backend/tests/conftest.py` falls back to `.env` when `TEST_DATABASE_URL` is unset and accepts any name ending in `_test`. On 2026-12-24 two test runs reached the live database this way (migration 0030 applied early; the fixtures' users and chats were created and removed, no rows remain). Fix: rename the live database or make conftest refuse the `.env` database.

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
* As specified in Â§10.7, a topic is "Matching evidence" with at least `min_chunks` matching chunks, of which at least one is from an official or partner tier. Some topics qualify on 1 authoritative chunk out of hundreds.
* The UI labels the metric as keyword evidence, not verified knowledge.
* Planned in Phase 2: require `min_evidence` authoritative chunks.
* Status: open (owner decision).

## BRIM-003 - Small BRIM UI follow-ups

* Severity: P4. Added 2026-11-24 (checkpoint 4 review L4c, L6a).
* The Documents page's SSE stream sends its first (idle) frame on mount, which triggers one extra, cheap reload of the admin summaries.
* BRIM folder pages keep the browser title "BRIM Â· Super Admin".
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

## UI-001 â€” Tailwind colour and text-size utilities have no effect on `<button>` elements

* Severity: P3 (visual; app-wide)
* Observed 2026-11-03 in headless-Edge screenshots of `ChatMessage`: `frontend/src/index.css` line 17 has `button{color:inherit}` outside any CSS layer. In Tailwind v4, un-layered CSS beats every utility class, so `text-*` and `hover:text-*` on a `<button>` are ignored and the button takes its parent's colour. Example: the answer action icons (`promptActionClass`, meant to be `text-slate-400`) render in the body ink colour.
* The same applies to line 16, `button,input,textarea{font:inherit}`: `text-xs`, `font-semibold` etc. on a `<button>` are ignored and the button takes its parent's font size (usually 16px). Seen 2026-11-04: the admin Grounding badge in the answer header was oversized and pushed the header badges onto two lines (fixed locally); the admin "Sources (n)" button below an answer is still larger than its `text-xs` class intends.
* Line 18, `a{color:inherit;text-decoration:none}`, does the same to links: `text-*` and `underline` on an `<a>`/`<Link>` are ignored.
* Workaround used: the disclaimer's Regenerate link puts its colour on an inner `<span>`; the Grounding badge puts its text size on its label `<span>`; the chat "Org" button and the "View in Knowledge Hub" links put size, colour and underline on inner spans.
* Fix: move both rules into `@layer base { ... }` (Tailwind's preflight already sets them there). This changes the colour and size of every button whose `text-*`/`font-*` classes were being ignored, so review the main pages visually before shipping it.
* Status: open (owner decision).

## LLM-002 â€” Local provider configuration names unusable models

* Severity: P2 (owner action; `.env` not edited)
* Observed 2026-11-02 with a one-word live probe per configured model:
  - `LLM_MODEL=llama-3.3-70b-versatile` returns 404 `model_not_found` for this Groq key, so the first Groq call after every 1-hour cooldown is wasted;
  - `gemini-3.8-flash` returns 429 quota exceeded;
  - `apodex/apodex-1.1-mini:free` is no longer served by OpenRouter (now removed from the code defaults).
  - Every other configured model answered: Groq qwen/qwen3.8-27b, gpt-oss-120b, gpt-oss-20b and allam-2-7b; gemini-2.5-flash; OpenRouter liquid and nemotron.
* Fix: set `LLM_MODEL` to a model the key can use (for example `openai/gpt-oss-120b`, as in `.env.example`), and drop `apodex/...` from `LLM_OPENROUTER_MODELS` if the local `.env` sets it.
* Status: open (owner).

## TEST-002 â€” Rate-limit expiry test depends on host uptime

* Severity: P3 (test bug, not a product bug)
* Affected: `backend/tests/test_audit_auth.py::test_f06_memory_backend_caps_keys_and_expires_buckets`
* Observed 2026-11-02: it fails whenever the host has been up for more than about 2.8 hours. The test patches `time.monotonic` to return `10_000.0` to simulate "later", but on Windows `monotonic()` is system uptime (11,435 s at the time), so 10,000 lies in the past.
* Proposed fix: patch to `time.monotonic() + 10_000`. Not changed (unrelated to the fallback work).
* Status: open.

## TEST-003 â€” Some tests assume `.env.example` defaults

* Severity: P3 (test isolation, not a product bug)
* Affected: `test_repo_retrieval_and_comparison.py::test_feature_flags_default_to_false`, `test_source_registry_and_web_sources.py::test_web_sources_feature_flag_defaults_to_false`, `test_solution_design_answers.py::test_tight_budget_asks_gpt_oss_for_low_reasoning_effort`, `test_provider_search_fallbacks.py::test_web_search_returns_no_results_when_tavily_is_unavailable`, and `test_conversation_memory.py::test_15_graceful_operation_empty_history` (calls live providers and gets `web` with multi-source on). Also `test_document_attachment_flow.py::test_rag_query_with_attached_document`: it needs a working LLM key and returns `unavailable` (`missing_api_key`) when provider keys are blanked for an offline run (2026-11-04).
* Observed 2026-11-03: they read the real `.env`, which on this machine enables `REPO_SOURCE_ENABLED`, `MULTI_SOURCE_COMPARE_ENABLED`, `SAP_WEB_SOURCES_ENABLED`, sets `GROQ_TOKENS_PER_MINUTE=9000` and a `WEB_SEARCH_API_KEY`. With the template values as OS environment overrides (`REPO_SOURCE_ENABLED=false MULTI_SOURCE_COMPARE_ENABLED=false SAP_WEB_SOURCES_ENABLED=false GROQ_TOKENS_PER_MINUTE=8000 WEB_SEARCH_API_KEY=`) the first four pass.
* Proposed fix: have these tests patch the settings they depend on, as most of the suite does.
* Status: open.

## TEST-004 â€” Stale expectations in router and comparator tests (pre-existing)

* Severity: P3
* `test_query_router.py::test_path_a_greetings_bypass_retrieval`, `test_path_a_emotional_bypass_retrieval`, `test_streaming_path_a_greeting` expect `source_type == "direct_llm"` for greetings; `rag_service` returns `"conversational"` on that path (the line predates the 2026-11-03 merge). Decide which value is the contract (the UI `SourceTypeBadge` reads it) and align the other.
* `test_repo_retrieval_and_comparison.py::test_comparator_kb_wins_when_strongest` and `test_comparator_authority_weighting_ranks_official_over_repo` get `github_repo` as the winner with every input mocked. `backend/app/retrieval/` was not touched by either side of the merge.
* All five failed identically before and after the 2026-11-03 merge fixes. Not changed.
* Status: open.

## LLM-003 â€” No whole-request deadline across the LLM tiers

* Severity: P3
* Observed: each model call times out after 45 s and timeouts put the model on a 60 s cooldown, but a request whose every model times out can wait up to 9 x 45 s before the web-search fallback runs.
* Proposed fix: a per-request generation deadline that skips the remaining tiers and goes straight to web search.
* Status: open.

## DOC-001 â€” Compose stack is for local dependencies

* Severity: Informational
* Observed: Docker Compose runs PostgreSQL/pgvector; optional SAP web search is through Tavily. FastAPI and React/Vite are run on the host for development.
* Guidance: use `SETUP.md` for a fresh checkout (`docker-setup/README.md` now points there). It is not a production deployment manifest.
* Status: documented.

## SEC-001 â€” Security audit remediation incomplete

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

## MEM-001 â€” Rolling summary is bounded and lossy

* Severity: P2
* Affected files: `backend/app/services/conversation_memory_service.py`, `backend/app/models/chat.py`, `backend/app/database.py`
* Observed: ordered old-message excerpts are processed once, but each excerpt caps at 500 characters and the aggregate summary caps at 4,000 characters, retaining only its tail.
* Root cause: deliberate bounded extractive summary; it is not a transcript.
* Proposed fix: evaluate usefulness before changing limits; full messages remain available through history retrieval.
* Status: partial by design.
* Regression tests: `test_16_summary_covers_messages_that_leave_recent_window_and_is_idempotent`, `test_19_concurrent_summary_updates_do_not_duplicate_excerpts`, and `test_17_summary_failure_does_not_advance_watermark`.

## QA-001 â€” Focused pytest result not captured

* Severity: P2
* Affected files: test execution environment.
* Observed: the runner returned partial dots and detached before pytest emitted its final summary.
* Expected: a completed report with exit status, passed/failed/skipped counts.
* Root cause: unconfirmed; likely execution-wrapper timeout/streaming behavior.
* Status: resolved for this session: focused isolated suite completed with 54 passed and 2 deselected.

## QA-002 â€” Full suite blocked by local runtime/storage failure

* Severity: P2
* Affected files: test environment; `backend/tests/test_security.py` triggers ingestion.
* Reproduction: `py -3.14 -m pytest -q backend/tests -m "not live" --tb=short` against isolated PostgreSQL.
* Observed: Python 3.14 access violation in Torch/Transformers during batch embedding inside ingestion. Docker then reported a read-only containerd metadata store and C: had no free bytes.
* Expected: completed suite summary and recoverable test container.
* Root cause: Python extension crash observed; Docker metadata cause is unknown.
* Proposed fix: restore Docker Desktop storage, then rerun ingestion on a supported stable Python/Torch runtime.
* Status: environment blocked; pytest counts unavailable.

## DOCKER-001 â€” Docker Desktop WSL data-disk startup failure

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
* Workaround: documented in `SETUP.md` Â§9.3 (`INCLUDE_SELF_AUTHORED_DOCS=True` for development, or set tiers via the API).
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
# AUDIT-20261127 â€” Runtime verification is incomplete

* Severity: P2
* Production Docker images built successfully during the audit cleanup, but the isolated runtime-stack image/health and internal-network verification could not finish: the approval service rejected the required elevated Docker command for exhausted workspace credits. Treat INF-02, INF-10 and INF-21 as implemented but unverified. The temporary isolated stack should be stopped by an operator once Docker authority is available.
* Status: open.

## Token optimizer (2026-12-17)

- Savings come from conversation history, the stored summary, recalled memory and large/duplicated retrieval sets. A single-turn question with a few short knowledge-base passages saves nothing ("no_gain"): most of that prompt is the fixed system prompt + answer instructions (~2,900 tokens), which are never cut, and the builder already caps KB passages at 1,200 characters.
- Fixed instructions exceed the profile's system + overhead allocation on every Scholar request (system prompt alone ~1,650 tokens vs 300-500). By default (strict_total=false) the excess is reported as `mandatory_overflow` and added to the request total; with strict_total=true it reduces the optional context instead.
- Token figures stored per request are estimates (method recorded); actual usage exists only for calls whose provider reported it (Gemini streams and OpenRouter streams report usage on the last chunk when the provider sends it; otherwise the call row stays `tokens_estimated=true`).
- The optimizer is CPU work under the GIL: 35-80 ms per Scholar request in the benchmark (p50, one thread; 35 ms on an idle machine, 80 ms under load); 16 concurrent requests in one worker queue behind each other (p50 0.5-0.9 s optimizer time). Scale with workers.
- Relevance scoring is lexical (suffix-folded words + SAP anchors). A passage that dense retrieval matched without shared words is kept only among retrieval's own top `rag_min_chunks` results.
- Admin settings changes reach other workers within 10 s (config reload interval).
- Summary selection is extractive (lines of the stored rolling summary + older turns); no abstractive LLM summary is generated (by design: no extra LLM call per message).
