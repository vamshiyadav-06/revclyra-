# RevClyra: Codebase Cleanup and Production-Readiness Report

**Date:** 2026-12-10 (three passes, same day; the third added Knowledge Intelligence, §15). **Branch:** `feature/embedding-production-hardening` (uncommitted; nothing committed, pushed or deployed).
**Scope:** whole repository: integration, cleanup, dependencies, deployment configuration, SAP BRIM scope and answer quality.
**This report does not replace** the whole-product gates in [PRODUCTION_VERIFICATION_2026-12-04.md](PRODUCTION_VERIFICATION_2026-12-04.md) or the embedding verdict in [PRODUCTION_READINESS_FINAL_REPORT.md](PRODUCTION_READINESS_FINAL_REPORT.md). Both remain open (§13).

**Recovery checkpoint:** `D:\revclyra-checkpoints\2026-12-10-pre-overhaul` holds HEAD, status, a reverse-applicable patch of all uncommitted changes and copies of untracked files. Every removed file was first copied to `D:\revclyra-archive\2026-12-10`.

## 1. Verdict

**NO-GO for production; ready for a staging deployment on target infrastructure.**

- **First pass:** fixed nine verified defects (four found by driving the live app), removed 19 obsolete files plus 6 dead functions and constants, and declared three dependencies that were only present by accident.
- **Second pass:** built and ran the production images as an isolated stack (`revclyra-gate1210`) on this host and drove it end to end over HTTPS: ingestion, answers, Stop, provider failures, load at 1–50 users, graceful shutdown, crash recovery, and backup plus restore. This found and fixed six more defects (§6, #10–15), including two that would have hurt production: **the backend had a direct route to the internet past the egress proxy**, and **at 50 users, queued requests exhausted the database pool**.
- **Third pass:** added approval-based Knowledge Intelligence (§15): source registry with separate permissions, monitored discovery, deterministic change analysis, admin popup and email approval, staged ingestion through the existing queue, quality gates, atomic publication, versions and rollback. It is off by default; its live connectors await credentials and source authorization. The live check found and fixed one gate defect (§15.6).
- **Still open:** every gate that needs the real production environment or a human approval (§14): target infrastructure and TLS, real-provider load, off-host backups, alert delivery, the container-vulnerability and credential decisions, and SAP SME sign-off. None of these can be closed locally.

## 2. Architecture

The architecture was kept; no layers, frameworks or services were added. One duplicate answer pipeline was removed.

```mermaid
flowchart LR
  B[Browser: React 19 / Vite SPA] -->|HTTPS, Caddy| API[FastAPI, 1 process<br/>16 routers]
  API --> PG[(PostgreSQL + pgvector<br/>25 models, 25 migrations)]
  API --> R[(Redis: rate limits, lockouts)]
  W[Ingestion worker] --> PG
  API --> LLM[Groq / Gemini / OpenRouter<br/>ordered fallback]
  API --> T[Tavily: approved SAP web sources]
  KB[/knowledge_base volume/] --> W
```

| Area | Before | After |
|---|---|---|
| Answer generation | `rag_service` / `llm_service`, plus an unused parallel `grounded_generator_service` with its own prompt file and settings | `rag_service` / `llm_service` only |
| Sprint t-code safety | Web verification only when `INTELLIGENT_ROUTER_ENABLED=True` (default False) | Sprint always verifies t-codes/identifiers while `ROUTER_WEB_FOR_TCODES=True` |
| Production image | Shipped developer benchmark/evaluation scripts | Allowlist also excludes those scripts |
| Dependency declaration | `cryptography`, `psutil`, `lxml` imported directly but undeclared | Declared; unused `requests` and `python-dotenv` declarations dropped |
| Network isolation (second pass) | Caddy–backend network had a default gateway: the backend could reach the internet directly | That network is `internal`; Caddy alone joins a new routed `edge` network for its published ports and ACME |
| Frontend loading (second pass) | One 509 kB entry chunk with every page | Route-level lazy loading: 78 kB entry, 43 chunks |

### Request workflow (chat)

```mermaid
flowchart TD
  Q[User message] --> ID{Identity / product question?}
  ID -->|yes| P[identity_service: public profile answer]
  ID -->|no| IA[Intent analysis: scope brim / brim_integration / other_sap / unrelated]
  IA -->|out of scope| X[Refusal]
  IA --> M{Mode}
  M -->|Scholar| RET[Hybrid retrieval: dense pgvector + BM25 + exact SAP identifiers, RRF, ACL filter]
  RET --> PACK[Context selection and packing] --> GEN[LLM generation with E# citations]
  GEN --> GUARD[Answer guard: identifier/t-code/component checks, invalid-citation and citation-note removal]
  GUARD --> CR{Weak evidence?} -->|yes| WEB[Corrective retrieval / approved web fallback]
  M -->|Sprint| SR{T-code or SAP identifier?}
  SR -->|no| DIR[Direct LLM answer]
  SR -->|yes| SW[SAP web evidence, then verify or withhold]
  GUARD --> OUT[public_answer: strips markers and private paths for non-admins]
  DIR --> OUT
  SW --> OUT
  P --> OUT
```

## 3. Size before and after

Same counting method before and after (files present in the working tree, tracked plus new untracked).

| Measure | Before | After | Change |
|---|---|---|---|
| Repository files | 855 | 841 | -14 |
| `backend/app` files / Python lines | 205 / 48,882 | 203 / 48,432 | -2 / -450 |
| `frontend/src` files / non-test TS(X) lines | 234 / 20,989 | 231 / 20,815 | -3 / -174 |
| `docs` files | 70 | 63 | -7 |
| Backend test lines | 38,312 | 38,558 | +246 (new regression tests) |

## 4. Removed files and code (all archived first)

| Removed | Reason / evidence |
|---|---|
| `requirements-current-backup.txt` | Stale UTF-16 freeze, superseded by the hash-pinned lock |
| `output/pdf/document-chunking-failure-report-2026-11-28.pdf` | Generated report |
| `docker-setup/README.md` | One-line pointer to SETUP.md |
| `AUDIT_CLEANUP_REPORT.md`, `AUDIT_FIX_LOG.md`, `CHANGELOG_AUDIT.md` | Historical fix logs; links updated |
| 7 dated `docs/*_2026-12-01..04` reports | Superseded; links updated. `PRODUCTION_VERIFICATION_2026-12-04.md` kept (open gates) |
| `frontend/.../AssistantGuideModal.tsx` | Unmounted since 51068e5; only a test rendered it |
| `frontend/src/services/chatDrafts.ts` + test | Never wired into the chat screen (owner chose delete) |
| `backend/app/services/grounded_generator_service.py` (418 lines), its 3 tests, `GROUNDED_GENERATOR_MODEL`, `GROUNDED_TEMPERATURE`, `app/prompts/grounded_answer.txt`, `PROMPT_PATH_GROUNDED_ANSWER`, `backend/scripts/run_real_samples.py` | Second generation pipeline never called by the app (also AUDIT_REPORT QA-04). The context-packing tests in the same file stay |
| `identifier_indexer.classify_identifier_type`, `KNOWN_FM_PREFIXES`, `perf.make_doc_ref`, `document_discovery._session_values`, `embedding_runtime.describe_artifact`, `messages.visible_content`, 6 orphaned imports | Zero references (static search plus dynamic/route/decorator check) |

Deliberately kept: `AUDIT_REPORT.md` (ACCEPTED_RISKS depends on it), `HUMAN_ACTIONS.md` (config references it), operator scripts (backfill, dense index, user/admin recovery, GitHub/web ingestion and rollback), unused parameters on public signatures, and every migration, KB document and table.

## 5. Dependencies

| Change | Reason |
|---|---|
| + `cryptography>=42.0.0` | MFA secret encryption (`security/mfa.py`) arrived only via google-auth |
| + `psutil>=5.9.0` | Parser process limits (`parser_isolation.py`, unconditional import) arrived only via PyMuPDF |
| + `lxml>=5.0.0` | DOCX/HTML XML parsing (`document_extractor.py`); same direct-import policy as audit INF-06 |
| - `requests` (declaration only) | Never imported; remains in the lock as a transitive dependency |

| - `python-dotenv` (declaration only, second pass) | Never imported (config deliberately reads no dotenv file); still installed through pydantic-settings and uvicorn |

**Lock verification (second pass):** `pip-compile 7.5.2 --generate-hashes --extra-index-url https://download.pytorch.org/whl/cpu`, run in the backend's own Linux base image (`python:3.12.16-slim-trixie`) with the existing lock as the pin source, produced the **same 122 versions and identical hash sets**. The `# via` annotations, including the four hand-edited ones, match the tool's output exactly (0 set-level differences). The only differences are formatting and `setuptools`, which pip-compile omits without `--allow-unsafe` (the uv-generated lock pins it). The lock was therefore kept, with only the `python-dotenv` provenance comment updated. In the image, `cryptography 50.0.2`, `psutil 7.2.2` and `lxml 6.1.3` import correctly.

The lock (`backend/requirements.lock`) has no version or hash changes in either pass; only `# via` provenance comments changed. Frontend: no unused packages (the 6 not imported are the type checker, `@types`, oxlint and the postcss peer). No major-version upgrades.

## 6. Fixed defects

| # | Defect | How found | Fix | Proof |
|---|---|---|---|---|
| 1 | Guard let an answer place SD tables VBRK/VBRP inside CI | Live answer | Registry entries for VBRK/VBRP/VBAK/VBAP plus critical `component_conflict` status, removed in both guard modes | 15 tests; guard regression set 78 cases, 0/42 false accepts, 0/36 false rejects |
| 2 | Rule fallback refused "What is stored in VBRK?" (scope false positive) | Scope tests | Same registry entries | 4 parametrized scope tests; live: answered as SD, not CI |
| 3 | "Who are you and what can RevClyra do?" repeated the introduction | Live answer | Capability slot accepts the product name and contextual "it"; no remainder re-query | 6 tests; live: one introduction plus capabilities |
| 4 | Model-written `[no citation needed ...]` reached users | Live answer | Removed in `remove_invalid_markers` (final answer, all users) | 5 tests |
| 5 | **Sprint stated an invented transaction** (`/BIC/CI_INVOICE_CREATE`) | Live answer | Sprint applies the t-code/identifier web check when the router flag is off; unverifiable codes are withheld | 4 tests; live: withheld, sources linked |
| 6 | Stop pressed before the stream id arrived left generation running and charging | Code inspection | `ChatPage` uses the existing `createStreamStopper` | Wiring test |
| 7 | Local `.env` leaked into 5 backend tests | Baseline run | `conftest` pins the documented dense profile | Isolation test |
| 8 | Evaluation recorded the hash of an unused prompt as `prompt_version` | Dead-code trace | Hashes the live answer prompts | 1 test |
| 9 | Model declared an index the migration never created | `alembic check` | Model aligned with the migrated schema (no DDL) | 183 tests; drift gone |
| 10 | **Backend could reach the internet directly**, bypassing the allowlisting egress proxy (the Caddy–backend network had a gateway) | Gate stack: `urlopen('https://pypi.org')` from the backend succeeded | `internal` network made internal; new `edge` network for Caddy only | New compose test; live: direct request fails (no DNS), proxy still blocks non-allowlisted hosts and passes the LLM provider |
| 11 | Fake-provider (E2E) overlay answered nothing with a production-shaped env (`no_models_allowed`: production blocks `:free` models, the overlay kept the free defaults) | Gate stack: every answer "unavailable" | Overlay names `LLM_OPENROUTER_MODELS: stub/model` | New test runs the real model filter; live: answers from the KB |
| 12 | **At 50 users the database pool was exhausted**: queued answer requests kept the connection their sign-in check opened for up to 15 s; new chats and saves failed | Load test, 50 users: 27/100 failed, `QueuePool limit ... reached` | `answer_capacity` releases the request connection before waiting for a slot | New test (connection held while queued: 1 → 0); live rerun: 96/100 OK, the 4 failures are the designed 503 "busy", 0 pool errors |
| 13 | Both restore rehearsals (`restore-check.sh`, staging `test-recovery.sh`) always failed: `pg_restore --role=sap_brim_ai` cannot create the `vector` extension | Gate backup/restore drill | Create the extension as the superuser in the scratch database first | New test; live drill: 34 tables, 51 users restored, scratch DB dropped |
| 14 | Knowledge-base admin page: live progress events refreshed the list with the tab and search from when the stream connected (stale closure), overwriting the tab being viewed | Lint `exhaustive-deps` follow-up | `useEffectEvent` reads the current tab and search | Wiring test, fails on the old code |
| 15 | Backend image shipped dev/test dependency pins and its own Dockerfile | Image inspection | Excluded in `.dockerignore` | Test; rebuilt image lists only runtime files |

## 7. Security review

Verified, nothing weakened:
- **Live checks:** strict headers including a deny-all API CSP; 401 on protected routes; forged JWT rejected; no CORS grant to a foreign origin; HSTS set in production by the backend and Caddy.
- **Audits:** `pip-audit 2.10.0 --strict` (CI-equivalent, locked set) and `npm audit`: 0 known vulnerabilities.
- **Security-relevant fixes:**
  - MFA's crypto dependency is now declared.
  - The answer privacy boundary still strips markers and private paths for non-admins.
  - Sprint no longer publishes unverified transaction codes.
- **Not re-reviewed in depth this pass:** the controls already tested by the suite (lockout, rate limits, SSRF proxying, upload validation, prompt-injection handling); their tests pass.
- **Second pass, verified on the production images over HTTPS:**
  - Only the web container publishes ports (bound to 127.0.0.1 on the gate stack).
  - TLS 1.2 and 1.3 accepted, TLS 1.0 and 1.1 refused. HTTP redirects to HTTPS (308).
  - HSTS, CSP `frame-ancestors 'none'`, `X-Frame-Options DENY`, `nosniff`, referrer and permissions policies on the app. The API sets `no-store` and a deny-all CSP.
  - Egress: no direct route to the internet (#10). The proxy blocks non-allowlisted hosts.
  - Regular users get no grounding scores, retrieval scores, source types, chunk ids or model notes in streamed answers or in the message list. Admins still see the diagnostics.
  - Dependency audits re-run: `pip-audit --strict` 0, `npm audit` 0 (production and full).
- **Gate-only credential:** a gate-stack admin password was echoed once into this session's tool output by a layout check. It was rotated through the API and the old one verified rejected; it never applied to any real environment.

## 8. Deployment configuration

- **Compose:** prod, dev and prod+e2e overlay validate. Deployment scripts parse. `validate_env.py` refuses the unfilled template.
- **Backend image design:** allowlist context, hash-pinned install, unprivileged user, healthcheck on `/health/ready`, migrations on start (switchable), graceful shutdown.
- **This pass:** additionally keeps developer scripts out of the image.
- **Second pass, built and run on this host** (`docker-compose.prod.yml` + E2E fake-provider overlay, isolated project, BGE-M3 profile, gate env file outside the repo):
  - **Build:** fresh build 387 s, `pip check` clean. Sizes: backend 6.94 GB (torch CPU about 2.2 GB plus baked models about 2.4 GB), web 106 MB, egress proxy 348 MB, postgres 660 MB, redis 143 MB. Web image is multi-stage (Node build → Caddy). The backend is single-stage by design: wheels only, no compiler. It runs as uid 1000 with no tests, dev tools or dev pins.
  - **Start:** all services healthy in 55–66 s; migrations at head (`0025_user_mfa`); preflight passes.
  - **Graceful shutdown:** `docker compose stop backend` during an 8.6 s answer let it finish, deliver and save before the process exited.
  - **Crash recovery:** SIGKILL of the backend process → restarted by the policy and healthy in 20 s. A Docker engine crash on this host (memory) → all gate services came back healthy within 30 s of the engine restart, with no data loss.
  - **Readiness:** `/health/ready` is internal (container healthcheck). Caddy proxies only `/health`; an external probe of `/health/ready` gets the SPA page, so external monitors must use `/health`.

## 9. Database

- One Alembic head: `0025_user_mfa` at the second pass, now `0026_knowledge_intelligence` (§15.3); the eval DB is at head.
- `alembic check` reports raw-SQL HNSW, full-text, GIN and expression indexes and 2 FKs that the ORM does not declare. They are expected and must never be autogenerated away.
- No data, table, column, vector or migration was changed.

## 10. Performance

No optimization was claimed, and none should be inferred: no code on the hot path was changed for speed. Measured live (local Windows host, eval DB with 9 documents / 746 chunks, BGE-M3, real providers, streamed through the Vite proxy):

| Request | Total | Time to first token |
|---|---|---|
| Scholar, KB conceptual question | 4.8 s | 4.6 s |
| Scholar, t-code question (KB, cited) | 2.3 s | 2.2 s |
| Scholar, "What is stored in VBRK?" | 6.7 s | 6.6 s |
| Sprint, direct question | 3.4 s | 2.0 s |
| Sprint, t-code question (now web-verified) | 4.9 s | 4.9 s (was 2.6 s unverified) |
| Out-of-scope refusal | 0.5 s | 0.5 s |
| Backend readiness after start | 19 s | - |

**Frontend bundle (second pass):** route-level `React.lazy` for every page and the admin area.

| Chunk | Before | After |
|---|---|---|
| Entry (`index-*.js`) | 509.37 kB (131.31 kB gzip) | **78.15 kB (25.17 kB gzip)** |
| JS chunks | 1 entry plus 4 vendor | 43 (pages load on demand; ChatPage 108 kB, admin area 132 kB) |
| Vendor chunks (react, markdown, motion, icons) | 210.6 / 155.4 / 122.1 / 44.7 kB | unchanged |

**Load test (second pass):** isolated gate stack with the production images, the fake provider (no AI charges; it answers in tens of ms, so these figures measure the application, retrieval and database, **not** real LLM latency), 3 ingested documents (45 chunks), BGE-M3. Each user sends 2 streamed Scholar questions on a fresh chat. All on this Windows host's 8 GB Docker VM.

| Users | Requests | OK | Errors | p50 | p95 | p99 | TTFT p95 | Peak backend CPU | Peak DB connections |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 2 | 2 | 0 | 0.08 s | 0.43 s | 0.43 s | 0.43 s | <1% | 6 |
| 5 | 10 | 10 | 0 | 0.71 s | 3.42 s | 3.42 s | 3.42 s | 193% | 10 |
| 10 | 20 | 20 | 0 | 0.88 s | 0.93 s | 0.95 s | 0.91 s | 98% | 14 |
| 25 | 50 | 50 | 0 | 2.16 s | 3.18 s | 3.37 s | 3.13 s | 126% | 31 |
| 50 (before #12) | 100 | 73 | 27 | 14.4 s | 18.8 s | 27.2 s | 18.8 s | 118% | 34 (pool exhausted) |
| 25 (after #12, cold restart) | 50 | 50 | 0 | 4.03 s | 9.41 s | 11.3 s | 9.29 s | 195% | 26 |
| 50 (after #12) | 100 | 96 | 4 (designed 503) | 4.27 s | 5.02 s | 5.15 s | 4.86 s | 119% | 28 |

- **Backend memory:** stayed under 950 MiB of its 3 GiB limit; postgres under 135 MiB.
- **Capacity design:** at 50 users the 4 failures are the bulkhead's intended 503 "busy, retry" (16 running answers plus 32 queued, 15 s wait).
- **Variance:** the 25-user rerun ran on a freshly restarted backend and was slower than the first run.
- **What this supports:** up to 50 concurrent users on this hardware with a near-instant provider. It is not a claim for production with real providers, whose latency and rate limits dominate. That remains a staging gate.

**Provider failure handling (gate stack):** HTTP 500, 429, an empty answer and a hung provider (timed out at about 46 s) each end in a clear "temporarily unavailable" answer. 429 and timeouts put the model on a short cooldown; the next question after the cooldown succeeds. The answer path calls the provider without streaming and verifies before showing, so mid-stream errors and dropped connections never reach users.

**Stop / cancellation (gate stack):** Stop 1.5 s into an answer whose provider call took 6 s saved only the interrupted message; the full answer was **not** saved and generation stopped ("generation cancelled" logged). Limitation: the provider HTTP call already in flight runs to completion (bounded by the request deadline), so its tokens are still spent.

## 11. Test and build results

| Check | Overhaul baseline (first pass) | Second pass (final) |
|---|---|---|
| Backend suite (`not live and not external_corpus`) | 2734 passed, 0 failed, 11 skipped | **2738 passed, 0 failed**, 11 skipped, 8 deselected (234 s); +4 regression tests (#10–13) |
| Frontend vitest (`npm test`) | 71 files / 474 passed | **71 files / 476 passed** (+1 route-splitting, +1 KB live-refresh wiring) |
| TypeScript `tsc -b --noEmit` | 0 errors | 0 errors |
| oxlint | 36 warnings | **0 warnings, 0 errors**; no suppression comments added (checked in the diff) |
| Vite production build | passed, entry 509 kB | passed, **entry 78.15 kB** |
| pip-audit `--strict` (CI-equivalent) / npm audit | 0 / 0 | 0 / 0 (production and full) |
| Linux `pip-compile` of the lock | not run | identical versions and hashes (§5) |
| Compose validation / deploy tests | valid | valid; 76 deploy/compose tests pass |
| Python compile | - | 29 changed files compile; `git diff --check` clean |
| Production images (local gate stack) | not built | built, started, driven over HTTPS (§8, §10) |

**Kinds of evidence:**
- **Isolated:** the backend and frontend suites use fakes and test databases.
- **Local integration (gate stack):** production images on this host with a fake provider and synthetic documents, isolated from all other data.
- **Live local (first pass):** the dev app with real providers and the eval database.
- **Staging and production:** no verification was performed in either.

## 12. Scores (out of 100)

Each score starts at 100 and loses points only for a specific, evidenced shortfall. First-pass score in brackets.

| Area | Score | Deductions |
|---|---|---|
| Code quality | **84** (76) | -10 very large modules (`rag_service` 3,184 lines, `llm_service` 2,717, `messages.py` 1,660, `DocumentManagementPage.tsx` about 1,370): no measured defect points at them, so they were not split; -6 duplicated streaming token loops |
| Architecture | **82** (80) | -10 process-local state (rate admission, caches, model registries) blocks horizontal scaling; -6 overlapping routing layers; -2 single API process by design |
| System integration | **88** (82) | -6 RFP lifecycle covered by tests only, not driven end to end with a real provider; -6 the gate stack used a fake provider |
| Maintainability | **80** (77) | -10 module size; -7 large configuration surface; -3 long, partly historical engineering notes |
| Security | **86** (84) | -6 container vulnerability findings without an accepted decision (2026-12-04); -6 historical credential triage open; -2 in-flight provider call not aborted on Stop |
| RAG reliability | **80** (78) | -8 regex/registry guard and moderate live grounding scores; -6 no SME-labelled accuracy set beyond the 78-case guard set; -6 Sprint withholds real codes when web sources are silent |
| Performance | **80** (72) | -12 no measurement with real providers or on target hardware (the 50-user result uses a fake provider); -8 4.6–6.6 s time to first token for KB answers on the local host |
| Deployment readiness | **66** (55) | -14 2026-12-04 gates open (infrastructure, real load, off-host DR, alerting); -10 resource certification on the real corpus missing; -10 no staging run on target infrastructure |

## 13. Remaining problems and external blockers

1. **Target infrastructure and staging** (owner): host, domain, public TLS (ACME), resource sizing for BGE-M3. Then run this pass's gate procedure there (below).
2. **Real-provider load test** (owner approval: it spends provider quota). Repeat the 1/5/10/25/50 ladder against staging with the real providers and record the provider rate limits.
3. **Off-host backups and alert delivery:** set `BACKUP_UPLOAD_CMD`, install the backup cron, connect `/health` and log alerts to an on-call channel.
4. **Human approvals:** the 2026-12-04 container-vulnerability decision and historical-credential triage; SAP SME sign-off of the VBRK/VBRP/VBAK/VBAP entries (marked PENDING in `sap_entity_service.py`) and of the t-code registry.
5. **Known limits:**
   - Stop does not abort the provider call already in flight; its tokens are spent.
   - Sprint withholds real codes when web sources do not confirm them. The 61-entry t-code registry can verify a code's existence and component but not procedures, so it cannot replace the web check.
   - `/health/ready` is internal only.
6. **Not done (no demonstrated defect):** splitting the largest modules and consolidating the routing layers.
7. **Host blocker (this machine only):** C: is nearly full and the Docker VM shares 15.8 GB RAM. During this pass Docker Desktop crashed once under memory pressure (and recovered). Moving the 18 GB pagefile off C: is the owner's decision.
8. **Local side effects:**
   - Eval DB: a local admin account and test chats.
   - Gate stack `revclyra-gate1210` (stopped, volumes kept): 50 synthetic `load*@revclyra-local.dev` users, 3 synthetic SAP PDFs, test chats, encrypted backups in `D:\revclyra-gate-1210\backups`.

**Gate procedure for staging (Linux CI or a staging host):**
1. Create an env file outside the repo with production values: real `APP_DOMAIN`, exact `ALLOWED_ORIGINS`, `RAG_DENSE_EMBEDDING_PROFILE=bge_m3`.
2. Build and start the stack: `docker compose --env-file <env> -f docker-compose.prod.yml build`, then `up -d --wait`.
3. Check health and migrations: `/health` returns 200 and `alembic_version` is `0026_knowledge_intelligence`.
4. Verify isolation:
   - From the backend container, a direct HTTPS request must fail.
   - The same request through `http://egress-proxy:3128` is allowed only for allowlisted hosts.
5. Run the TLS and header checks with `curl --tlsv1.X --tls-max 1.X` for 1.0 through 1.3. Expect 1.0 and 1.1 refused, 1.2 and 1.3 accepted. Confirm the headers listed in §7.
6. Test shutdown and recovery:
   - Run `docker compose stop backend` during an answer and confirm the answer is saved.
   - Kill the backend process and confirm a healthy restart.
7. Run `scripts/production/backup.sh` and then `restore-check.sh` on the Linux host.
8. Run the load ladder. Use the E2E overlay for capacity, and only with the owner's approval use the real providers for latency and rate limits.

## 14. Release gates and decision

Columns: requirement, implementation status, evidence, remaining blocker, result. **L** = verified locally (gate stack or suites), **S** = staging, **P** = production. No gate has staging or production evidence.

| # | Gate | Status | Evidence | Remaining blocker | Result |
|---|---|---|---|---|---|
| 1 | Images build reproducibly; runtime-only contents | Done | L: fresh build, pip check, image listing (§8) | Rebuild on the target or CI runner | **PASS (L)** |
| 2 | Startup, health, migrations, preflight | Done | L: healthy in 55–66 s, head `0025_user_mfa` | Repeat on staging | **PASS (L)** |
| 3 | Network isolation and egress allowlist | Fixed (#10) | L: direct egress blocked, proxy allowlist enforced; compose test | Repeat on staging | **PASS (L)** |
| 4 | TLS and security headers | Done | L: TLS 1.2/1.3 only, HSTS/CSP/frame/nosniff, 308 redirect (Caddy internal CA) | Public certificate and renewal on the real domain | **PENDING (S/P)** |
| 5 | Graceful shutdown and restart policy | Done | L: in-flight answer saved on stop; SIGKILL → healthy in 20 s; engine crash → healthy in 30 s | Repeat on staging | **PASS (L)** |
| 6 | Dependency lock and audits | Done | L: Linux pip-compile identical; pip-audit 0; npm audit 0 | None | **PASS** |
| 7 | Container image vulnerabilities | Open since 2026-12-04 | Scanner findings recorded then (OS packages without fixes) | Owner decision: accept, or rebuild on fixed bases | **PENDING (human)** |
| 8 | Historical credential triage | Open since 2026-12-04 | - | Owner review and rotation | **PENDING (human)** |
| 9 | Answer grounding, guard, privacy of internal metadata | Done | L: 2738 backend tests; regular-user streams carry no scores, source types or notes | SME accuracy set | **PASS (L)** |
| 10 | Provider fallback, timeouts, cancellation | Done (limit noted) | L: 500/429/empty/hang handled; Stop prevents saving and further generation | In-flight call not aborted (accepted limit) | **PASS (L)** |
| 11 | Capacity at 1–50 users | Fixed (#12) | L: 0 errors to 25 users, 96/100 at 50 (designed 503s), fake provider | Real-provider latency and rate limits on staging | **PENDING (S)** |
| 12 | Backup and restore | Fixed (#13) | L: encrypted backup + signed manifest; restore rehearsal 34 tables / 51 users | Off-host copy (`BACKUP_UPLOAD_CMD`), cron, owner RPO/RTO | **PENDING (S/P)** |
| 13 | Deployment rollback | Runbook and script exist | `docs/runbooks/PRODUCTION_ROLLBACK.md`, `scripts/production/deploy.sh` | Not exercised (needs two tagged releases on staging) | **PENDING (S)** |
| 14 | Logging, monitoring, alerting | Partial | L: trace-id text logs with redaction; json-file rotation 10 MB × 5; healthchecks | No error-monitoring or alert delivery service connected (infrastructure) | **PENDING (S/P)** |
| 15 | Resource limits | Done | L: CPU, memory and PID limits on every service; peak backend 950 MiB of 3 GiB | Size for the real corpus | **PENDING (S)** |
| 16 | Environment isolation | Done | Separate compose projects and volumes for dev, eval, gate and staging; gate env outside the repo; E2E overlay blanks real keys | Production starts on its own fresh `pgdata` volume (DEPLOYMENT.md, first start); never point it at the eval or gate databases | **PASS (L)** |
| 17 | Frontend build, lint, tests | Done | L: 476 tests, 0 lint warnings, entry 78 kB | None | **PASS** |
| 18 | SAP BRIM technical accuracy | Partial | L: VBRK/VBRP/VBAK/VBAP match DDIC texts; guard set 78 cases | SAP SME sign-off | **PENDING (human)** |
| 19 | Knowledge updates: approval, validation, publication, rollback | Done (off by default) | L: 69 tests (scenarios A–K, fixtures); live on an eval-DB copy with BGE-M3 and a real LLM: publish → answer cites new fact (kb 0.70 → 0.94) → rollback restores | Enable on staging and repeat §15.9 step 6 | **PASS (L)** |
| 20 | Knowledge updates by email | Implemented; disabled | Fixtures only (scenarios B, G) | Mailbox credentials, trusted authserv-id, SMTP/IMAP egress rule in production | **PENDING (credentials, infrastructure)** |
| 21 | Authorized SAP sources | Registry only; all disabled | Fixtures only | Owner records each agreement and permissions | **PENDING (human)** |

**Decision: NO-GO for production.** Every locally verifiable gate passes. The gates still open need the target environment (TLS on the real domain, real-provider load, off-host backups, alerting, rollback rehearsal) or owner and SME approvals that cannot be completed or marked done locally. **GO for a staging deployment** on target infrastructure using the gate procedure in §13.

## 15. Knowledge Intelligence: approval-based SAP knowledge updates (third pass)

**Verdict.** Implemented inside the existing app and verified with fixtures (every scenario A–K) and, for scenarios A, E, I and J, live: real BGE-M3, a real LLM, and an isolated copy of the eval database. **Not live-verified:** email (no mailbox credentials) and any SAP source, because none is authorized. Both stay disabled. The feature is off by default (`KI_ENABLED=False`). It does not change the production verdict in §1/§14.

### 15.1 What it does

```
 authorized source ──► monitor tick (DB lease, one replica) ──► register_item
 (admin upload, or       • due sources only, conditional GET     • extract (parser isolation) → fingerprint
  official https doc,    • backoff 30 min × 2ⁿ ≤ 24 h            • unchanged → nothing; same content → DUPLICATE
  or official sender     • missed schedules run once             • deterministic analysis: BRIM relevance, modules,
  email)                                                           identifiers, release, conflicts → classification
                                                                 • NEW / UPDATED / CORRECTION / DEPRECATION /
                                                                   SUPERSEDED / CONFLICTING → PENDING_APPROVAL
                                                                   (DUPLICATE / IRRELEVANT are recorded, not proposed)
        ┌──────────────── admin bell + popup, approval email (expiring, per-revision token) ◄──┘
        ▼
 approve (dashboard or authenticated email reply) ── one approval.decide(): row lock + exact fingerprint
        ▼
 PROCESSING: recheck authorization and permissions, re-fetch and compare the revision (changed → SUPERSEDED and
             a fresh proposal), integrity check → existing upload + ingestion queue → document kb_state='staged'
             (parent-child chunks, BGE-M3 vectors for the new chunks only; nothing is searchable yet)
        ▼
 VALIDATING: mandatory: authorization, integrity, relevance, chunks, vector profile and dimensions, access groups,
             conflicts, identifiers, retrieval relevance (rank-based), regression (gold hit rate, top-1 displacement)
        ├── pass → publish atomically: kb_state='active', retire the same-release predecessor, new knowledge
        │          version → every process rebuilds its index (no restart) → notify admins and users (sanitized)
        ├── conflict or unverified identifiers → QUARANTINED (SAP expert confirmation, or reject)
        └── fail → FAILED (retry reuses the same approval and the same staged vectors)
 rollback (admin, confirmed) → kb_state='rolled_back', predecessor restored, recorded as a new version
```

States: DISCOVERED, PENDING_APPROVAL, APPROVED, REJECTED, ON_HOLD, PROCESSING, VALIDATING, PUBLISHED, FAILED, QUARANTINED, EXPIRED, SUPERSEDED, ROLLED_BACK. Every transition is validated against a table, written together with an event row in the same transaction, and audited after commit.

### 15.2 Reused, not duplicated

- **Ingestion:** `register_uploaded_file` and the persistent ingestion queue: chunking, parent-child chunks, the classifier, BGE-M3 sidecar vectors and checkpoints.
- **Parsing:** `extract_document` (parser isolation).
- **Analysis:** BRIM classifier, `extract_identifiers`, the `sap_entity_service` registry, `detect_sap_release`.
- **Outbound HTTP:** `safe_http("sap")`, with the SSRF policy and the SAP domain allowlist.
- **Platform:** `audit_log`, admin auth, `answer_bulkhead`, the retrieval cache and `dense_backends`.
- **Admin UI:** existing admin and org components.
- **Retrieval behaviour:** release-aware retrieval was already there (`Document.sap_release`, release-conflict penalties, distinct releases kept apart). Publication now keeps different releases side by side and retires only a revision of the same release.
- **No new dependencies:** email uses the standard library (`smtplib`, `imaplib`).

### 15.3 Files

- **New backend:**
  - Models: `models/knowledge_update.py`.
  - Migration: `migrations/versions/0026_knowledge_intelligence.py`.
  - Services: `services/knowledge_intel/{states,analysis,sources,pipeline,approval,email_replies,email_transport,notify,monitor}.py`.
  - API: `api/knowledge_intel.py`, `api/notifications.py`.
  - Tests: `tests/test_knowledge_intelligence.py`.
- **New frontend:** `pages/admin/AdminKnowledgePage.tsx` (+ test), `components/admin/knowledge/{KnowledgeUpdatePopup.tsx,knowledgeText.ts,knowledge.css}`.
- **Modified:**
  - Backend: `config.py` (36 `KI_*` settings), `models/document.py` (`kb_state`), `models/__init__.py`, `main.py` (routers and monitor lifecycle), `retrieval_service.py` (unpublished documents excluded; the corpus signature includes the knowledge version), `dense_backends.py` (`kb_state='active'` filter).
  - Frontend: `services/api.ts`, `AdminNotifications.tsx` (saved notifications and popup), `adminNav.ts`, `adminRoutes.tsx` (+ nav test).
  - Config: `.env.example`.
  - Tests: three scripted-mock retrieval tests, updated for the two extra queries.

**Migration 0026** is additive. It adds `documents.kb_state` (existing rows become `active`) and 10 tables. Upgrade, downgrade and upgrade were run on a scratch database, and `alembic check` reports no drift for the new objects. The pre-existing drift (indexes and FKs defined only in older migrations) is unchanged.

### 15.4 API

- **Admin only:** `/api/admin/knowledge-intel/`
  - Status: `status`.
  - Sources: `sources` (GET, POST), `sources/{id}` (PATCH), `sources/{id}/sync`, `sync`, `sources/{id}/upload`.
  - Monitoring: `pause`, `resume`.
  - Updates: `updates`, `updates/{id|ref}`, `updates/{id}/decision` (approve, reject, hold, resume, expert_confirm, retry; the request must carry the exact 64-character fingerprint).
  - Versions: `versions`, `versions/{id}/rollback` (requires `confirm`).
  - Email: `email/test` (sends only to the caller's own configured address), `email/history`.
- **Any signed-in user:** `/api/notifications` (list, read, dismiss, snooze, read-all). Update ids and actions are returned only to administrators.

### 15.5 Security model

- **Sources:**
  - Six separate permissions: discover, collect, store, embed, redistribute and train. Training is always refused.
  - Enabling a source requires authorized discovery. Polling requires collect.
  - URLs must be https on approved SAP domains. Revoking a source disables it, and an approved update from it fails at processing.
  - Without redistribute, published documents are visible to admins only.
  - The 14 catalogue entries start disabled and unauthorized, with no location. No SAP API or feed URL was invented: the only live connector is a conditional GET of administrator-entered https documents. The `official_api` and `licensed_feed` mechanisms can be recorded, but they have no connector and cannot be enabled.
- **Email reply approval:** a reply is accepted only if every check passes:
  1. It replies to our own approval Message-ID (stored hashed).
  2. It is not an auto-reply.
  3. The sender equals the token's recipient and is a configured recipient and an active Super Admin.
  4. The first Authentication-Results header from `KI_EMAIL_TRUSTED_AUTHSERV_ID` shows DMARC or aligned DKIM pass.
  5. The subject names exactly that one update.
  6. The newly written text (quotes, forwards and signatures removed) is exactly one known command.
  7. The token is unused, unexpired and bound to the same fingerprint.
  8. The Message-ID has not been seen before.

  If any check fails, nothing changes; the reply is logged with its reason and the admin page decides. Opening a link never approves anything. Email text is never executed or interpreted beyond the seven commands.
- **Concurrency:** dashboard and email approvals use the same locked `decide()`. A second approval returns `changed=false`, and a single ingestion task exists. The monitor lease ensures one processing replica.
- **Untrusted content:** external text only feeds the deterministic analysis. No LLM call is made in this pipeline, so no model can approve, classify a conflict away or skip validation.

### 15.6 Measurements (live, eval-DB copy, CPU, BGE-M3)

| Step | Result |
|---|---|
| Question before publication (answer exists only in the new note) | Not answered from KB; kb_score 0.70; 2.6 s |
| Upload → PENDING_APPROVAL with admin notification (actionable) | Classification NEW, relevance 0.60, modules CI and CC |
| Second approval of the same update | `changed=false`, no second job |
| Approve → ingested, validated (1-chunk note) | 6.2 s; **blocked by the gate** (below) |
| Retry after the gate fix → PUBLISHED | Processing 55 ms (staged vectors reused), validation 2.4 s; the first 75 s were the killed process's monitor lease expiring (§15.8) |
| Same question after publication, no restart | **Answered with the new fact, cited [E1]**; kb_score 0.94, grounding 0.94; 4.6 s |
| Rollback → same question | Fact no longer retrieved; kb_score 0.70 again; versions 1 (publish) and 2 (rollback) |
| Vector check | 1 chunk, profile `bge_m3`, `BAAI/bge-m3`, 1024 dimensions |

**Defect found live and fixed:** the retrieval-relevance gate used an absolute cosine floor of 0.45 that I had chosen while tests used stub vectors. On BGE-M3 it blocked a relevant update, even though the new passage ranked above the 10th active passage for both probes. Unrelated BRIM questions also scored 0.46–0.64 against the same note, so the floor measured nothing. The probe also used the document's first line, a disclaimer.
- Fix: relevance is now rank-based (top `KI_PROBE_TOP_K`), and the floor (0.30) only rejects degenerate content. The probe uses the longest opening sentence.
- Tests: four new regression tests (red, then green).
- The regression check now reports `hit_rate_measured=false` when the baseline set's gold passages are absent. That is the case on this eval corpus, so there it rests on displacement only (0.0).

### 15.7 Tests

- **Backend:** full suite **2807 passed, 0 failed**, 11 skipped, 8 deselected (baseline 2738 + 69 new; the three scripted-mock retrieval tests were extended, none weakened). One earlier full run had a single failure: leftover test data, not product code. The fixture and test C were tightened and the next full run passed. Knowledge Intelligence: 69 tests covering:
  - scenarios A–K;
  - leases, backoff and missed schedules, pause;
  - registry validation and seeding;
  - redistribution and revocation;
  - expiry and reminders;
  - outbox retry, digest mode and notifications;
  - API access;
  - command parsing and Authentication-Results parsing;
  - the relevance gate.

  They use real Postgres, real ingestion through the queue, stub embeddings and a fake mail transport.
- **Frontend:** 72 files, 486 tests; tsc 0; lint 0 warnings; build passed (entry chunk 79.9 kB; the admin page is in the lazy admin chunk).

### 15.8 Status by category

| Category | Items |
|---|---|
| Implemented | All of §15.1–15.5, admin page, bell and popup, `.env.example` |
| Verified with fixtures | Scenarios A–K, including B (email OK CONTINUE end to end), C (concurrent approvals → one run), D (conflict quarantine; expert path), E (restart recovery), F, G (spoofed, unauthenticated, ambiguous, replayed, expired, wrong-update replies), H (release side by side), K (revision changed after approval) |
| Verified live (local, isolated DB) | A, J, I; E partly: after a hard kill the new process waited out the 120 s lease and finished the job once, with no duplicate ingestion. C partly: a sequential double approval. 2026-12-11: the email-approval workflow as the real Super Admin approver, with a separate sender (§15.11) |
| Awaiting credentials | Email: mailbox, app password, recipients, trusted authserv-id |
| Awaiting source authorization | Every SAP source (registry entries are disabled until an owner records the agreement and permissions) |
| Awaiting production infrastructure | Always-on backend; **an egress path for SMTP/IMAP** (the hardened stack only allows HTTPS through Squid); staging rehearsal |
| Awaiting human approval | Enabling the feature, authorizing sources, SME review of the quarantine queue |

### 15.9 Activation (exact steps)

1. Apply the migration: start the backend; it runs `alembic upgrade head` in production. Check `/health/ready`.
2. Set `KI_ENABLED=True` and restart. Admin → Knowledge Intelligence shows the monitor running and 14 catalogue sources, all "Not configured".
3. **Administrator uploads (no external access needed):** add or edit a source with mechanism "Administrator upload". Set authorization to Authorized, tick discover, collect, store and embed (and redistribute if regular users may see it), and enable it. Then use Upload on its row.
4. **Official https documents:** only with an agreement that permits automated collection. Enter the https URLs on approved SAP domains (they must also be in `docker/egress-proxy/allowed_domains.txt`), grant discover and collect, set the interval (1–168 h) and enable. Sync now runs a check immediately.
5. **Email (optional):**
   - Create a dedicated **sender** mailbox with SMTP and IMAP and an app password. OAuth-only IMAP, such as Microsoft 365, is not supported. It must not be an approver's mailbox: a reply from a mailbox to itself carries no Authentication-Results and is refused (the admin page warns when `KI_EMAIL_FROM` is also an approver).
   - Set `KI_EMAIL_PROVIDER=smtp_imap`, `KI_EMAIL_FROM`, `KI_EMAIL_ADMIN_RECIPIENTS` (each address must belong to an active Super Admin), the `KI_EMAIL_SMTP_*` and `KI_EMAIL_IMAP_*` settings, `KI_EMAIL_USERNAME` and `KI_EMAIL_PASSWORD` (secret manager), and `KI_PUBLIC_APP_URL`.
   - Set `KI_EMAIL_TRUSTED_AUTHSERV_ID` to the authserv-id your mailbox writes in Authentication-Results (open a received message's headers).
   - **Production network:** give the backend a route to the mail host's SMTP and IMAP ports. Today it has none, by design (§6 #10). Use a dedicated egress rule limited to that host and those two ports; this is the infrastructure owner's decision.
   - Use "Send test email" on the admin page, then reply STATUS to an approval email and check Email activity.
6. **End-to-end check:** upload a short document on an authorized upload source, approve it, wait for Published, and ask a question that only that document answers. Then roll it back from Knowledge versions if it was a test.

### 15.10 Limitations and final results

- **Uptime:** monitoring runs only while the backend runs. On a laptop that is off, nothing is checked, and the status page says so; it never claims current knowledge.
- **Restart delay:** a hard-killed backend delays processing until its lease (`KI_LEASE_SECONDS`, 120 s) expires. A clean stop releases it.
- **Email providers:** no Gmail API or Microsoft Graph provider (they need OAuth app registration). The provider interface allows adding one.
- **Analysis:** summaries and conflict detection are deterministic and registry-based. They catch misplaced or mistyped registry identifiers and unverified t-codes and tables, but not free-text contradictions. Those go through expert review only when identifiers are involved.
- **Regression set:** the regression question set is not in the production image, so that check reports "not run" there. On the eval corpus its gold passages are absent, so it rests on displacement.
- **Regular users:** they get sanitized "knowledge updated" notifications through the API, but the chat UI has no bell, to keep the approved UI unchanged.

### 15.11 Super Admin approver and workflow test (2026-12-11)

- **Account:** `vamshiyadav1905@gmail.com` was created as a Super Admin (`is_admin`, role `admin`) in the local **eval DB only** (`revclyra_emb_eval_test`). The one-off script refused any other database and any existing address. The initial password is random and was discarded, so the account cannot sign in until its owner runs `backend/scripts/set_admin_password.py` at a hidden prompt. The creation is audited (`admin_account_created`). The existing Super Admin row is byte-identical (id, password hash, token version, role). No other DB has the account.
- **Code:** the status endpoint and admin page now flag two setups whose email replies would always be refused: `email.sender_is_recipient` (sender mailbox is also an approver) and `email.recipients_without_admin` (an approver address without an active admin account). `.env.example` documents the separate sender mailbox. Tests: backend `test_status_flags_email_setups_whose_replies_would_be_refused`; frontend `AdminKnowledgePage.test.tsx` (reply-refusal warnings).
- **Workflow test**, 26 of 26 checks passed:
  - **Setup:** a throwaway copy of the eval DB (`revclyra_emb_sa_e2e_1211`, kept as evidence), real BGE-M3 and a real LLM. The sender was a separate address (`knowledge-bot@revclyra-e2e.invalid`), with SMTP and IMAP pointed at a closed local port so no email could leave the machine. Uploads came from a test-only source; no SAP source was authorized.
  - **Sign-in, discovery and notification:** the new Super Admin signed in, uploaded, and got the bell notification with approval controls. One approval email was queued to the Gmail approver, carrying the commands and no document content; delivery failed safely (`SMTP_UNAVAILABLE`) and was rescheduled.
  - **Refused replies, update still pending after each:** a self-sent reply with no Authentication-Results, spoofed authserv, DMARC fail, the other admin's address, an ambiguous reply, and a reply with no update reference.
  - **Approval:** a Gmail-style authenticated `OK CONTINUE` approved it, recorded against the new account (channel email). Replay was ignored, and a later dashboard approval reported `changed=false`.
  - **Publication and rollback:** published automatically 21.3 s after approval, with all 10 mandatory checks passing. The answer went from kb 0.70 (no fact) to 0.94 grounded `[E1]`, with no restart. Completion, rollback and reply emails were queued to the approver. The new admin's dashboard rollback restored kb 0.70 (fact gone).
- **Not verified live:** real Gmail delivery and IMAP reading (no app password), and whether Gmail's Authentication-Results on a Gmail-to-Gmail reply satisfy the check (expected: `dmarc=pass` from `mx.google.com`). Replies entered through `monitor.poll_inbox`, the same code path IMAP mail takes, from a stand-in mailbox.
- **Results:** backend full suite 2808 passed, 0 failed; frontend 72 files, 487 passed; tsc 0; lint 0; build passed.
