# Architecture and production readiness review

Follow-up: [production image/runtime verification](PRODUCTION_VERIFICATION_2026-12-04.md)
supersedes the outstanding verification status below. This original review is retained
as historical evidence; its earlier test counts and unverified items describe that stage.

Review date: 4 December 2026. Scope: the SAP BRIM FastAPI/React application, ingestion/RAG/document workflows, persistence, frontend client, dependency locks, CI, production Compose, deployment and recovery scripts. Changes are local and uncommitted. The preceding embedding-cache fix is preserved; see its [separate evidence report](HF_EMBEDDING_LIFECYCLE_2026-12-04.md).

## Readiness decision

**Suitable for a controlled staging deployment after review; not yet certified for an unrestricted production launch or horizontal scaling.** Confirmed code defects were corrected with regressions. The final standard backend suite completed with **2,500 passed, 9 skipped and 8 deselected**. The frontend suite, production build, focused backend checks and dependency scans passed. Target Linux images, real TLS/egress, backup recovery, representative concurrent load and authorized corpus/provider quality still require staging evidence.

This review does not claim that every source line or every possible attack was exhaustively proven safe. It combines repository-wide searches, targeted implementation/test inspection, executable regressions, whole-suite testing and dependency/deployment checks. No production database connection, migration, vector deletion, existing-document re-embedding, secret modification, commit, push or deployment was performed in this review. Tests use the existing separate loopback PostgreSQL instance on port 15439 and database names ending `_test`; provider keys are disabled by the existing test isolation.

## Architecture assessed

```mermaid
flowchart LR
    B[React browser client] -->|HTTPS and SSE| W[Caddy]
    W --> A[FastAPI: one process]
    A --> P[(PostgreSQL and pgvector)]
    A --> R[(Redis: shared request limits)]
    A --> M[Process-local encoders and retrieval index]
    A --> F[Document and generated-file storage]
    I[External ingestion worker] --> P
    I --> F
    I --> IM[Worker-local encoders]
    A --> L[Approved text providers]
    A --> E[Safe HTTP / approved egress proxy]
    E --> S[SAP and repository evidence]
```

The main design is a modular monolith with an external ingestion worker, not a distributed RAG service. PostgreSQL stores accounts, chats, messages, ACL metadata, document/sidecar embeddings and a leased ingestion queue. Retrieval currently loads vectors and lexical metadata into each API process, then performs NumPy dense scoring and lexical/identifier fusion. The vector database indexes are not the main dense-search execution path. React uses bearer access tokens and a rotating HttpOnly refresh cookie. The intended production topology deliberately runs one API worker; Redis shares rate counters, but several other controls/state remain process-local.

| Area | Inspected implementations and existing safeguards | Assessment |
| --- | --- | --- |
| Authentication/session lifecycle | `security/auth.py`, auth/organisation APIs, refresh-token tests; signed algorithm-pinned JWTs with issuer/audience/expiry/token-version checks, persistent account locks, rotating hashed refresh tokens, HttpOnly/Secure/SameSite cookies and CSRF header | Substantial controls retained. No MFA; localStorage access tokens still depend on XSS prevention. |
| Authorization and privacy | Chat ownership, administrator dependencies, organisation access, retrieval access groups, shared answers, generated-file owner checks, public answer filtering and account deletion | Existing boundaries retained and exercised by the backend suite. No new user-visible retrieval metadata. Sharing/lifecycle policies and privileged account controls still need deployment review. |
| Outbound HTTP | Central HTTPS/domain/DNS/IP/redirect policy, bounded responses and proxy requirement; provider client/fallback paths | Fixed redirect credential/body disclosure. Approved proxy must actually exist; startup configuration cannot prove its network enforcement. |
| Capacity and streaming | Answer/upload bulkheads, detached SSE, request deadlines, dedicated health executor and DB pool sizing | Fixed queued-owner race and upload loop blocking. SSE cancellation/queues and admission remain process-local; do not enable replicas as a capacity shortcut. |
| Model/retrieval lifecycle | Full pinned embedding profiles, sidecar provenance, query/result/index caches and external ingestion checkpointing | Earlier model cache/reuse fix preserved. Dense search/index memory still grows with corpus size; no retrieval algorithm/vector contract changed here. |
| Ingestion and extraction | Bounded spooling/signature checks, optional fail-closed malware scanning, PostgreSQL leases/checkpoints, isolated worker, safe paths | Retained. Native parsers/OCR are not a hardened sandbox; timeout/zip/page limits do not guarantee isolation from a malicious native parser failure. |
| Frontend/browser delivery | React client, refresh/error handling, Markdown rendering/link policies, account-scoped storage, CSP and Caddy headers, Vite production build | 467 tests pass. Existing bundle and lint warnings remain; no UI redesign or auth-storage migration was made. |
| Persistence/recovery | SQLAlchemy pools/hidden bind parameters, Alembic startup coordination, named volumes, encrypted backup and scratch-restore scripts | Fixed preflight driver mismatch. Actual off-host backup, consistent restore and database failover are not established by source review. |
| CI/supply chain | Hashed installation locks, pip check, frontend audit, isolated test services, permissions/timeouts | Added complete backend release-advisory gate. Immutable action refs, image scans/digests, secret-history attestation and repository protection rules remain open. |

## Confirmed findings and implemented changes

Severity reflects realistic exposure and deployment impact; it is not a CVSS score or evidence that exploitation occurred.

### 1. Cross-origin redirect could disclose credentials or private JSON — high

`SafeHttpClient.stream()` previously copied the original headers and body for every redirect. Destination allowlisting prevents arbitrary internal hosts, but two allowed origins are separate credential/privacy boundaries. A redirect could send Authorization, cookies or a provider JSON body to another allowed origin.

The client now preserves credentials only on the same HTTPS origin. For cross-origin GET/HEAD, it retains a small allowlist of ordinary resource-negotiation headers and strips the rest case-insensitively. Cross-origin requests with bodies or unsafe methods are refused rather than replayed. DNS/allowlist revalidation, HTTPS downgrade rejection, size bounds and existing same-origin behavior remain.

Tests cover mixed-case Authorization, Cookie and API-key headers, safe GET negotiation, same-origin credentials and all five supported redirect status codes for JSON bodies. Six new credential/body regressions failed before the fix and pass afterward. No live credential was used.

### 2. Per-user answer limit was checked before waiting, not before reservation — high availability risk

Several requests from one user could enter a full global queue while the user's active count was zero. When slots became available, the waiters used the stale pre-wait count and could exceed the owner's concurrent-answer limit.

The bulkhead now rechecks the owner count under the same condition lock immediately before reserving capacity. Excess requests return the existing 429 response; other users and global queue bounds retain their behavior. A deterministic two-waiter regression reproduced two successful same-user reservations before the fix; afterward exactly one succeeds and one is rejected, with zero leaked tickets.

### 3. Gemini key gate changed global credentials after timeout — high reliability/billing isolation risk

The legacy Google SDK uses process-global credential configuration. `_GeminiKeyGate` intentionally proceeded when waiting for another key timed out, so it could change the credential context while a previous call still used it. This risks incorrect key/account attribution and provider errors. These are deployment/provider keys, not an assertion of cross-tenant user-owned keys.

The gate now raises a dedicated busy exception without altering its active key/count. Call and stream wrappers handle it as temporary local contention, skip that provider turn and allow the existing provider chain to continue. The wait is bounded by the remaining request timeout; valid credentials are not put on a provider-failure cooldown. Same-key parallelism remains supported. Timeout, no-call-on-busy, recovery, ordinary rotation and streaming are tested. No external Gemini request was needed.

### 4. Production safety controls depended on using the deployment preflight — high misconfiguration risk

Running production directly could omit Redis or disable rate limiting despite a preflight requirement, and `SSRF_REQUIRE_PROXY=True` could be paired with an empty/invalid proxy URL. Startup did not reject these combinations.

`security_settings_errors()` now rejects disabled production rate limits, missing/invalid Redis schemes/hosts/ports, and missing/malformed HTTP(S) proxy configuration when the proxy requirement is enabled. Diagnostics identify settings, never secret URL values. Existing configured-Redis initialization/outage fail-closed behavior was already present and was preserved; it was not a new defect.

Deployment/staging fixtures now supply these dependencies explicitly. Development defaults remain available for local use. Proxy and Redis reachability still require network checks; URL validation alone is not a health check.

### 5. Async upload handler performed blocking registration on the event loop — high availability risk under uploads

Upload spooling was async, but registration performed hashing, optional ClamAV socket work, filesystem operations and synchronous SQL directly in the async route. Audit writes also ran there. A slow operation could stall unrelated requests on the same event loop.

Registration and its audit calls now use Starlette's awaited thread-pool helper. Operations remain sequential within each upload request: the spool/session are not shared concurrently, and the spool stays open until registration completes. Upload limits, per-operator capacity, validation and generic user errors remain intact. Rate checking/capacity acquisition in this route also use the same awaited helper.

A coordinated event-loop regression failed before the change: a simulated one-second registration wait prevented an independent coroutine from releasing it. It passes after the change. This proves scheduling responsiveness, not a measured production upload throughput increase. Disk-backed spooling/closing and native extraction still warrant production resource testing.

### 6. Preflight could certify the wrong provider and select an uninstalled DB driver — deployment blockers

Preflight accepted the generic `LLM_API_KEY` as a usable Groq or Gemini key even though the application uses that legacy alias only for OpenRouter. It now follows the application's provider-specific behavior.

The production template uses a bare `postgresql://` URL. SQLAlchemy 2.1 selects psycopg 3 for that URL, while the project ships psycopg2. The main application already normalizes the driver; the preflight connector did not. It now uses `postgresql+psycopg2` for bare PostgreSQL URLs, preserving explicitly selected drivers, bounded connection timeout, hidden parameters and engine disposal. A regression reproduced the mismatched URL selection before the fix. Final provider/preflight checks passed **36 tests**, and an actual read-only `SELECT 1` through the corrected bare-URL path passed on the separate test database.

### 7. Release builds could overwrite rollback tags or race another deploy — medium/high operational risk

The old tag was only `prod-<commit>`. Rebuilding the same commit, possibly with different base-image contents or dirty source, overwrote that tag and weakened provenance/rollback. Concurrent deployment scripts also shared release state without serialization.

`scripts/production/release_id.py` now requires clean tracked/untracked source and a verified commit, and produces a commit/time/random-suffixed tag. It never commits changes. The deploy script takes a nonblocking host `flock` across build, backup and replacement and restricts `.deploy` permissions. Unique-tag, dirty-source and lock-order regressions pass. The real current dirty tree was correctly refused by the helper; no production build or replacement was invoked. An existing running image is not deleted.

This is a guard for the script, not protection against an operator bypassing it with raw Docker commands. Database schema rollback still requires a compatible migration/restore plan; an old image tag does not revert a database.

### 8. Backend dependencies had no repeatable advisory gate — medium supply-chain risk

CI now runs an isolated pinned `pip-audit` tool against every production locked release without installing the application or resolving new versions. The official CPU torch build's `+cpu` suffix has no corresponding PyPI release advisory entry; a small tested converter maps only that known suffix to its upstream release. It fails on unsupported local builds, unpinned requirements, duplicate/unknown entries or an empty lock, rather than silently skipping packages. The derived file is labelled advisory-only and is never an installation input. Installation hashes/model/package versions were not changed.

The complete scan checked **123 backend packages, zero skipped, zero known advisories**. Frontend `npm audit --omit=dev` reported zero known advisories. This is point-in-time advisory coverage, not a code audit, image scan or warranty. The initial direct lock scan correctly failed on the CPU torch release; that failed attempt is not counted as a clean scan.

## Modified files

New changes from this architecture review are distinct from the already uncommitted embedding changes:

| Files | Purpose |
| --- | --- |
| `backend/app/security/safe_http.py`, `backend/tests/test_ssrf_protection.py` | Redirect credential/body boundary and regressions |
| `backend/app/services/capacity.py`, `backend/tests/test_capacity_and_resilience.py` | Queued owner reservation race and regression |
| `backend/app/services/provider_keys.py`, `backend/app/services/llm_service.py`, `backend/tests/test_provider_key_fallback.py` | Fail-closed Gemini credential contention; provider alias regressions |
| `backend/app/config.py`, `backend/tests/test_security.py`, `backend/tests/test_deployment_config.py` | Enforce production safety settings and explicit valid fixtures |
| `backend/app/api/documents.py`, `backend/tests/test_upload_limits.py` | Move upload registration/audit work off event loop and verify scheduling |
| `backend/app/preflight.py`, `backend/tests/test_preflight_and_accounts.py` | Correct provider alias and shipped PostgreSQL driver |
| `scripts/production/deploy.sh`, new `scripts/production/release_id.py`, `backend/tests/test_production_scripts.py` | Deployment serialization, clean-source provenance and non-overwriting tags |
| `.github/workflows/ci.yml`, new `scripts/security/audit_requirements.py`, new `backend/tests/test_dependency_audit.py` | Complete backend advisory gate and strict input validation |
| `DEPLOYMENT.md`, this report, engineering-memory files including `KNOWN_ISSUES.md` | Operating changes, evidence and unresolved readiness gates |

No frontend application code or schema was changed. No dependency lock was upgraded or weakened. Prior embedding loader/config/tests/Docker preloading/documentation edits remain as recorded in the embedding report.

## Verification evidence

| Verification | Result and scope |
| --- | --- |
| New defect reproduction | Capacity/redirect: 7 failures; production controls: 5; upload responsiveness: 1; Gemini/provider alias: 4; DB preflight driver: 1. Intentional failing checks precede corrections. |
| Main focused backend group | **211 passed, 1 skipped**, 34.05 s; capacity, SSRF, auth/security, preflight, Redis, deployment scripts, dependency conversion, uploads and ingestion. Skip: host symlink privilege in existing embedding regression. |
| Provider/preflight group | **35 passed**, 13.01 s; after Gemini/alias corrections, before final DB-driver addition. |
| Standard backend suite | Final: **2,500 passed, 9 skipped, 8 deselected, 11 warnings**, **170.22 s**, exit 0 and completed `scratch/architecture-final-full.xml`. Includes the final preflight driver correction/regression. CI marker selection excludes live and external-corpus checks. Skips: six existing prerequisites, two heavy cached-model opt-ins previously run separately, and one unavailable Windows symlink privilege. |
| Final preflight/provider verification | **36 passed**, 12.04 s; actual isolated read-only DB preflight also passed. A separate original-versus-fixed Gemini gate replay confirmed different credentials overlapped before the change and do not overlap afterward. An earlier full run also completed with 2,499 passes before the final added DB-driver regression. |
| Frontend | **467 passed**, 70 files, 16.62 s; `npm.cmd run build` and lint exit 0. Existing bundle size 501.57 kB and lint warnings remain. |
| Backend production dependencies | **123 audited / 0 skipped / 0 known advisories**; official torch upstream-release mapping documented above. |
| Frontend production dependencies | **0 known advisories** from npm registry audit; dev dependency advisory coverage is not claimed. |
| Static checks | Ruff F/E9 across backend and new production/security utilities, compilation, `pip check` and `git diff --check` passed; relevant application/test/CI/deploy diffs reviewed. |
| Deployment checks | Compose `config --quiet` exit 0 with only local Docker-config permission warnings; untouched template refused, synthetic completed values accepted; dirty current source refused by release helper. Deployment shell parsing covered by tests. |
| Previous real embedding evidence | Two offline real-model API/ingestion scenarios passed earlier this session; original/fixed vectors/rankings identical, HF HTTP 11 -> 0. Not rerun for unrelated changes and not claimed as production corpus certification. |

Evidence files are local ignored `scratch/architecture-*.log/.xml/.json`, `scratch/backend-advisories.json` and `scratch/frontend-advisories.json`. The isolated dependency-audit tool is under ignored `scratch/security-audit-tools`; application packages were not modified. A shell invocation selecting a nonexistent test file and early PowerShell `npm.ps1` policy errors are not test passes; corrected invocations used existing tests and `npm.cmd`.

Local verification used Windows, Python 3.12.10 and Node 24.21.0; CI/production specify Linux, Python 3.12 and Node 22. The installed backend also differs from the production lock in several patch/minor releases (for example SQLAlchemy 2.1.9 versus 2.1.8, sentence-transformers 6.3.0 versus 6.2.0, Transformers 5.24.0 versus 5.22.1). The advisory scan used the production lock; the executed tests used the installed environment. An exact locked Linux image/CI run remains necessary. A local exact-match check found **zero configured-secret matches in the pending diff and new text files**; it does not certify Git history or detect every possible unknown secret.

## Remaining risks and required decisions

| Priority | Risk / limit | Required next evidence or design |
| --- | --- | --- |
| Release gate | No target Linux image build/HTTPS rollout, outbound-proxy reachability test, firewall verification or rollback rehearsal in this review | Build the reviewed release in staging, verify host ports/cookie/CSP/proxy behavior and health through Caddy, then rehearse rollback with migration compatibility. |
| Release gate | Production backup existence, off-host copy, retention, key separation and full restore are unverified | Restore database plus matching documents/generated files in isolation; check consistency during concurrent writes and measure RPO/RTO. Current AES-CBC backup format does not provide cryptographic authenticity; plan authenticated backup manifests or an authenticated encryption format with compatibility handling. |
| Release gate | Historical published credentials are recorded in repository safety checks; rotation/account/provider ownership cannot be inferred from local files | Owner confirms rotation/revocation and protected secret storage. Never publish or reuse old values. A zero-advisory scan does not certify secret history. |
| High scale limit | Stop/cancellation IDs, answer admission, summaries/caches and generated/local document files are not fully distributed | Keep one API process as configured. Before replicas: distributed cancellation/admission where required, shared durable file/object storage, consistent ACL/index invalidation and tenant-isolation tests across processes. Redis rate limits alone are insufficient. |
| High capacity limit | Full-corpus dense matrices and lexical metadata live in RAM and dense scoring is linear in corpus size | Measure realistic corpus/tenant concurrency; establish p95/p99/throughput and RAM budgets. Consider ACL-filtered SQL/pgvector search or a dedicated retrieval service only after exact-ranking/access/recall evaluation. No automatic reindex or backend swap was attempted. |
| High capacity limit | Each API/ingestion process holds its own BGE-M3, baseline model and matrices; multiple used profiles remain resident | Measure simultaneous ingestion/chat peak RSS. One million 1024-float32 vectors alone need ~4.096 GB before metadata/legacy matrices/model weights. The deployment guide now distinguishes baseline 4 GB sizing from a BGE deployment; 12–16 GB is only an initial host estimate. Default 3 GB container limits are not certified for BGE plus a large corpus. |
| High availability | Single-host PostgreSQL, source-file storage and Redis are failure domains; DB health is not HA | Select managed/replicated DB/storage if availability requirements demand it, and validate failover/restore. The ingestion worker healthcheck only proves PID 1 exists, not progress. Add heartbeat-age/queue-stall monitoring before relying on it operationally. |
| Security | Privileged users lack MFA; access token is browser-localStorage accessible; registration has no verified-email flow | Keep public registration closed unless intentionally approved; adopt an identity provider/MFA and revisit in-memory access-token delivery with cross-tab/login regression coverage. Existing CSP/escaping reduce but cannot eliminate XSS risk. |
| Security | In-process native document/OCR parsers and optional malware scanner are not a complete sandbox | Enable/operate scanning when policy requires it; assess parser process/container isolation with OS time/memory bounds and malicious fixtures. Do not describe file signatures or archive bounds as malware proof. |
| Reliability | Detached SSE uses a per-stream unbounded queue; sustained slow readers and unusually many tiny events can grow memory | Establish queued-event/byte budgets and a disconnect/backpressure policy that preserves the existing requirement to finish/save answers after navigation. Do not simply block producers forever after a reader disappears. |
| Supply chain | Actions use mutable major tags; images use version tags without digests; image scan and secret-history attestation absent | Pin official verified action commits and production image digests with an update policy; add image/secret scans. The official reference-query escalation was not executed because automatic approval review hit a usage limit; no unverified SHA was inserted. |
| Quality/cost | Live provider availability/quotas, egress privacy approval, licensed corpus coverage, grounded RFP export and factual quality are not established by stubs | Validate approved providers and licensed corpus with independently reviewed evidence cases; keep fallback/grounding labels honest and measure cost/latency. Reserve/admit wallet spend if future hard prepaid quotas require exact in-flight accounting. |
| Maintainability | Large RAG/chat/LLM modules and stale historical audit notes complicate reasoning | Current tests provide a safety base. Decompose one boundary at a time around existing stage/context contracts; do not combine a wholesale refactor with security delivery. Use the latest handover/report rather than treating every old KNOWN_ISSUES entry as current. |
| Performance/operations | Main JS bundle is 501.57 kB; frontend has existing hook/lint warnings; provider requests are not a production load test | Profile route loading and split large admin/RFP routes if measured browser budgets require it. Establish dashboards/alerts for latency, errors, rate/capacity rejections, DB pool waits, worker heartbeat/queue age, model RSS, disk/WAL and provider quotas. |

The local system drive fell below 1 GB free during this review. No owner files/cache were deleted. A full image rebuild on this host would be imprudent until adequate workspace/system/container-disk headroom is available; this is not evidence about the unidentified production server.

## Deployment sequence and acceptance gates

1. Owner reviews the diff and decides which pending changes to approve. This review makes no commit or push. The deploy script will correctly refuse the current dirty tree until an approved release commit exists.
2. Build the exact locked Linux images from that reviewed commit, with the unchanged pinned BGE-M3 profile if selected. Confirm local-cache/offline behavior, image security scan, non-root writable volume ownership, and sufficient peak model/matrix RAM.
3. Use an isolated staging Compose project/database/files. Provide distinct private credentials, Redis, approved outbound proxy, provider permissions, TLS/DNS and closed registration. Run preflight plus API/browser authentication, CSRF, tenant/ACL, streaming disconnect/Stop and ingestion checks through the real proxy.
4. Run representative simultaneous users, long answers, uploads and ingestion. Record p50/p95/p99 latency, throughput, 429/503 behavior, DB connection pressure, memory and recovery from provider/Redis/DB outages. Preserve owner/tenant boundaries and validate cancellation across the intended process topology.
5. Restore a verified off-host backup into a separate environment, including document/generated files; record restore time and approved RPO/RTO. Verify schema/image rollback assumptions before production replacement.
6. Confirm approved corpus/provider quality, licensing, privacy/retention and operational ownership, then authorize production deployment. Start with the measured single-API topology. Gate any horizontal scaling on the distributed-state work above.

No production-ready certificate is implied by green unit tests. The delivered changes strengthen concrete boundaries while preserving the existing FastAPI/React behavior and vector contracts. Remaining readiness depends on the listed target-environment and operational evidence.
