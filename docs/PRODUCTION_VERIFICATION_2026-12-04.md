# RevClyra production verification

Review date: 4 December 2026 (Asia/Calcutta). This continues
the preceding architecture review (`PRODUCTION_READINESS_REVIEW_2026-12-04.md`)
and the embedding lifecycle investigation (`HF_EMBEDDING_LIFECYCLE_2026-12-04.md`); both were archived on
2026-12-10 and remain in git history. Earlier reports are historical evidence; this report updates their
outstanding gates.

Subsequent CI correction: the managed-Python parser isolation fix (`PARSER_ISOLATION_CI_FIX_2026-12-04.md`, archived)
documents the six reproduced failures and their resolution. The image IDs and earlier
suite results below describe the prior candidate, before that small source correction;
deployment requires an approved rebuild. The production NO-GO gates remain unchanged.

## Decision: NO-GO for production

Substantial implementation and isolated Linux verification are complete. An unrestricted
production launch and horizontal scaling are **not approved or verified**. Outstanding
container vulnerabilities, historical credential triage, target infrastructure, real
provider/corpus acceptance, sustained mixed load, production-consistent off-host recovery
and alert delivery remain release gates. Passing local tests does not resolve them.

No commit, push, production deployment, production migration, production data access,
vector deletion, existing-document re-embedding or owner database/volume modification
was performed. The original owner PostgreSQL container was left running. New synthetic
databases, documents, accounts, images and containers were isolated from it.

All build/cache/temp/evidence storage used D: where configurable. Docker Desktop's data
was already on D:. This does not remove the Windows host's C: and RAM constraints.
Heavy tests used bounded Linux containers. The public production host/domain/resources
were not supplied; `assistant.production.test` is only a local test hostname.

## Architecture and implemented improvements

The existing FastAPI/React architecture is retained: Caddy terminates HTTPS, one API
process serves authenticated JSON/SSE, PostgreSQL/pgvector stores durable application
state, Redis shares rate counters, and a separate worker consumes the leased ingestion
queue. Model registries, retrieval indexes, answer admission/cancellation and some caches
remain process-local. Documents use shared host/volume storage. Redis does not make
this topology ready for multiple API replicas.

| Area | Implemented change | Verification and limit |
| --- | --- | --- |
| Detached SSE | Replace unbounded event queue with a condition-protected spool: 64 KiB in-memory threshold, configurable 4 MiB total delivery cap. Disconnect/overflow closes delivery storage while generation can finish and persist. | Ordering, slow consumer, disconnect, overflow, completion and ticket cleanup regressions. Synthetic memory measurement below; real provider slow-consumer soak remains required. |
| MFA | Optional RFC 6238 authenticator enrollment for the existing password/JWT architecture; encrypted seeds, expiring pending enrollment, replay protection and ten hashed one-use recovery codes. All individual/admin/organisation login flows accept a factor. Settings UI manages enrollment/removal. | Real DB tests and HTTPS browser enrollment/recovery/sign-in/disable pass. Privileged enrollment is an operational gate; global mandatory enrollment/SSO is not implemented. |
| MFA atomicity | Lock principal then MFA row; consume factor and issue refresh/access sessions in one transaction. Enabling/disabling increments token version and revokes old refresh sessions. Concurrent login cannot issue a valid session that bypasses newly enabled MFA. | Coordinated database concurrency regression, single-commit/token-version assertions, replay and stale-session tests. |
| Parser isolation | Disposable Python children with a scrubbed environment, private working directory, two-child admission bound, wall/CPU/address-space/RSS/output/file limits. Linux Landlock restricts filesystem access; seccomp denies networking, execution, process creation and dangerous cross-process interfaces. | Real text, PDF, DOCX, image preprocessing and cached OCR run under containment. Outside-directory reads and sockets denied. This reduces native-parser risk; it is not proof against every kernel/native-library exploit. |
| Parser startup | Production requires process isolation and the OS sandbox. Preflight exercises an actual child. Linux Landlock ABI >= 3, supported architecture and libseccomp2 are required; unsupported production hosts fail closed. | Configuration, failure and real Linux parser regressions. Windows development retains its previous default; Windows is not certified as the production parser host. |
| OCR | Bound ONNX intra/inter-op threads to one per OCR engine. | Real cached OCR now works within the existing sandbox memory limit; default native thread pools previously exhausted it. |
| Containers | Locked Python packages retained; Python 3.12.16 base moved to digest-pinned Debian 13, available OS fixes applied. Node/Caddy/PostgreSQL/Redis bases pinned to manifest digests. Caddy 2.11.9 and Alpine fixes applied. | Production builds succeed; offline final-image scans below. Package repositories and bootstrap tooling still move, so archive/promote the tested image digest rather than claiming source rebuilds are bit-reproducible. |
| Stateful services | PostgreSQL and Redis run as their built-in non-root users with capabilities dropped and no-new-privileges. Distribution fixes applied; unused vulnerable `gosu` binary removed from the PostgreSQL image. | Fresh-volume initialization and existing synthetic-volume reuse healthy; production volume ownership must be checked before a separately approved infrastructure upgrade. PostgreSQL 16/pgvector 0.8.7 preserved. |
| Networking/health | Private database network separates web from PostgreSQL/worker; Redis stays on internal cache network. API/worker PID limits 256; worker health checks a recent matching host/PID heartbeat in SQL. | Compose validation, actual container health, worker restart, DB/Redis outage checks. Application network still permits outbound traffic; a host/proxy egress boundary is external work. |
| Model cache | Validated local snapshot first; process/profile encoder registry and encode locks; image cache readable but not generally writable. Build resolves required files without instantiating multi-GB encoders. | Real offline exact-lock model probe: one initialization and zero HTTP attempts, including concurrent calls. See compatibility section. |
| Backups | Authenticate the exact three encrypted archives with a salted, domain-separated PBKDF2/HMAC manifest before decrypting; reject wrong keys, modification, mismatched file sets and outside-directory substitutions. Manifest uploaded with archives. | Adversarial regressions and synthetic encrypted PostgreSQL/pgvector/files/checkpoint restoration. Sequential DB/file backup still needs quiescence or coordinated snapshots. |
| Release/rollback | Preserve clean-source/unique-tag/flock controls. Application release starts stateful services with `--no-recreate`; only application services are replaced after preflight/backup. Rollback uses existing images and leaves PostgreSQL/Redis unchanged. | Script syntax/order/scope regressions. Production rollback and infrastructure updates remain separate approved operations. |
| SAP factual guard | Reference answers remove unsupported transaction/operation claims and downgrade verification status. Recognizes transaction tables and procedural code families, including unknown all-letter customer/BRIM codes. | Supported, qualified, invented, table, imperative and golden-answer regressions. This is a bounded guard, not exhaustive SAP correctness certification. |
| CI supply chain | All GitHub Actions pinned to immutable commits, resolved through official tag APIs and independently checked with Git. CI PostgreSQL service also digest-pinned. | Reference evidence retained locally; commit/tag signatures were not certified. No workflow deployment was added. |

The preceding review's SSRF redirect credential/body protections, tenant authorization,
upload validation and event-loop fix, capacity reservation race fix, provider-key gate,
production startup controls and complete advisory gate remain intact. Regression tests
exercise them rather than reimplementing the architecture.

## Embedding root cause, lifecycle and compatibility

`BAAI/bge-m3` remains pinned to `5617a9f61b028005a4858fdac845db406aefb181`.
The absent `2_Normalize/config.json` is an **optional legacy SentenceTransformer
Normalize module lookup**, not missing weights or a required runtime dependency.
The library uses the Normalize defaults when the file is absent. No dummy file,
404 log suppression or model/dependency substitution was introduced.

Lifecycle traced: settings/profile selection -> lazy embedding service -> full identity
(model/revision/profile/preprocessing) registry -> local snapshot validation -> optional
controlled required-file provisioning -> SentenceTransformer constructed from local path
-> encode lock/normalization -> baseline/sidecar persistence and compatibility checks ->
query/index/hybrid retrieval reuse. API and ingestion are separate processes and correctly
own separate registries. Ordinary sequential chat already reused the old service;
unlocked cold construction and profile eviction were the reuse defects.

| Environment | sentence-transformers | transformers | huggingface-hub | FlagEmbedding |
| --- | --- | --- | --- | --- |
| Existing Windows development environment | 6.3.0 | 5.24.0 | 2.4.0 | Not installed/used |
| Exact Linux production lock/image | 6.2.0 | 5.22.1 | 2.4.0 | Not installed/used |

CPU torch remains 2.15.0+cpu. The lock was not changed to match the development
environment. BGE dimensions 1024, normalization, token limit, query/whitespace processing,
profile provenance and vector compatibility are preserved. Baseline MiniLM remains available
where existing ingestion/conversation behavior requires it; no profile activation changed.

| Measurement | Before | After | Scope |
| --- | --- | --- | --- |
| Actual HF HTTP exchanges | 11 | 0 | Same-environment paired cache/model probe, both Hub HTTP transports instrumented |
| Normalize lookup | 1 HEAD returning 404 | 0 | Same probe |
| Sequential actual BGE construction | 1 | 1, still 1 after four concurrent encodes | Sequential requests were already reused |
| Eight simultaneous cold constructions | 8 | 1 | Coordinated fake encoder; shared service and separate service instances |
| A/B/A profile constructions | 3 | 2 | Coordinated profile registry regression |
| Cached constructor | 3.599 s | 2.537 s | Small paired Windows sample |
| Initial load + eight texts | 4.236 s | 3.229 s | Same paired sample |
| Warm four-query median | 243.234 ms | 244.662 ms | Essentially unchanged; no inference-speed improvement claimed |
| Same-batch vectors | Reference | Max absolute difference 0 | Eight synthetic documents/four queries |
| Dense and hybrid rankings/scores | Reference | Identical | Frozen vectors, same retrieval metadata/access groups |
| Linux offline cold load/concurrent encode | Not comparable timing baseline | Init 1; HTTP 0, still 0 after concurrency | `--network none`, exact Linux lock |
| Linux versus Windows vector comparison | Reference | Max absolute difference 2.682209e-7; min cosine 1.0; dense rankings identical | Expected float32/runtime difference; not a loader compatibility change |

Missing **required** files trigger controlled remote provisioning only when allowed.
Offline mode fails closed for a genuinely incomplete cache. Normal validated-cache loads
make no Hub requests even when provisioning is permitted. Runtime images bake both needed
profiles and enable HF offline mode. Fresh provisioning successfully downloaded the model
during image work; its build traffic is not included in the measured runtime 0 requests.
No claim is made that a first multi-GB download has zero network traffic.

## Test and measurement ledger

Completed results only are reported. Interrupted/failed attempts were corrected and are
not counted as passes. Tests use isolated synthetic databases/accounts and no live provider
credentials. Sanitized test layers contain source and hashed test dependencies, not the
owner `.env`, knowledge base or generated files. Production images do not install pytest.

The full exact-lock Linux backend suite completed with **2,550 passed, 9 skipped,
8 deselected, 11 warnings in 237.41 s**, exit 0. It used two newly provisioned
`*_test` databases on the hardened PostgreSQL image, a 2 GiB/two-CPU/256-PID test
container, and the real image-baked OCR regression. A subsequent focused Linux run
covering the final frontend digest pins, release/rollback scope and SAP guard completed
with **85 passed in 10.81 s**. That run includes the one image-pin regression added
after the full suite; the full-suite count is not presented as covering that later test.
No application-source changes followed those runs. Ruff F/E9 and diff checks passed.

| Check | Completed evidence | Practical limit |
| --- | --- | --- |
| Linux frontend | 473 tests / 71 files, 16.11 s; Node 22.23.4, TypeScript/Vite build pass | 36 lint warnings, zero errors; bundle 506.27 kB (130.17 kB gzip) warning remains |
| Current HTTPS MFA browser | One Playwright workflow passed, 8.5 s total | Real synthetic individual account; all three login flows covered in backend regressions; traces/video/screenshots disabled to avoid factor artifacts |
| Dependency audits | Backend 123 locked releases, zero known findings, zero skipped; npm production/development zero findings | Advisory snapshot, not a source/container security certificate |
| HTTPS/security smoke | Trusted local-CA hostname validation, Secure/HttpOnly cookies, CSRF/CORS, tenant denial, user/admin boundaries, MFA/recovery/replay/session revocation | Local issuer; public ACME issuance/renewal and real load balancer are unverified |
| Concurrent JSON/SSE | Eight synthetic users, concurrency eight, 64/64 HTTP 200, 1.677 s, 38.169 requests/s; p50 195.521 ms, p95 281.940 ms, p99 388.536 ms | Identity path, not model/provider capacity |
| Real RAG | Nine JSON/SSE requests, four concurrent; actual pinned BGE and stored synthetic corpus, one model initialization, unchanged fingerprint for 60 sidecars | Providers deliberately disabled; safe `unavailable` fallback, not answer quality |
| Ingestion/restart | Synthetic 60-page PDF -> 60 chunks/60 1024-dim sidecars, 112.918 s; checkpoint observed at 26, worker restart/resume completed | Earlier locked Linux candidate; real native OCR separately passed on final Debian 13 candidate |
| Ingestion with chat | 24 simultaneous identity SSE requests, p95 142.098 ms, zero test errors | No real provider generation/RFP load |
| Isolated faults | PostgreSQL failure detected 3.016 s/recovered 0.610 s; Redis 3.000/1.266 s; graceful restart 9.781 s; application exit 42 restarted automatically in 9.140 s, counter +1 | Idle faults; no claim of in-flight provider/export recovery |
| Synthetic DR | Authenticated/decrypted DB/files restore; one 1024-dim vector, ingestion checkpoint, document/generated-file hashes identical; backup 1.611 s, restore 0.592 s, 3136 encrypted bytes | Small synthetic set on isolated server, not production RPO/RTO or off-host restore |
| Parser | Real text/PDF/DOCX/vision/cached OCR; secret-free child environment, denied outside-file read/network, bounded worker controls | Complex adversarial archives/native exploits and maximum-size corpus still need target testing |
| RFP/quality regressions | Discovery/approval immutability, generation state, authorization, grounding/privacy, export and failure regressions in backend/frontend suites | Complete live provider/corpus discovery -> approval -> generation -> export acceptance remains blocked |

In ingestion resource samples (56 observations), peak API memory was 449.4 MiB and
CPU 72.09%; worker 1058.82 MiB and 204.44% CPU; PostgreSQL 52.6 MiB and 35.96% CPU.
Maximum observed DB connections: nine. These sampled values can miss peaks. BGE cold
loading separately needs considerably more transient memory; the synthetic app/worker
containers allowed 5 GiB and two CPUs each. Compose's 3 GiB defaults are **not** certified
for the target corpus or simultaneous cold startup. Do not derive host sizing from this
60-page example alone.

Detached-stream synthetic comparison queued 10,000 unique 1 KiB events. Traced Python
peak fell from 10,733,368 to 91,351 bytes (about 99.1%); delivery spool peaked at
4,194,204 bytes, overflow/disconnect cleanup occurred, producer completed. Elapsed time
was 0.0767 versus 0.1175 s: bounded storage trades overhead for a defined ceiling, not a
throughput improvement. Disk, native allocations and real provider latency are outside
that Python allocation measurement.

The completed application-only rollback rehearsal returned to the earlier local image,
passed HTTPS sign-in/health/existing-message smoke, and recovered the final images.
Rollback-to-healthy-and-smoke took 34.559 s; recovery took 28.653 s. PostgreSQL/Redis
container IDs stayed unchanged, all 60 synthetic vector rows retained fingerprint
`380390f5d13b1f4311c5b08f7c103993`, and the temporary test-only crash endpoint returned
404. This rehearsal is not a production rollback or an in-flight generation test.

The last completed Debian 13 RAG probe measured cold request 7.216 s and eight warm
requests in 1.709 s, warm p95 1479.184 ms. The earlier Debian 12 sample measured
5.711 s / 2.052 s / 1928.915 ms respectively. Host load and runtime differ, so these
are observations, not a controlled optimization claim. Both had one BGE initialization
and the same 60-vector fingerprint. The optional RAG rerun after the final application
rollback/recovery was **not executed**: automatic approval review failed because the
workspace was out of credits. Previous completed offline/model/HTTP evidence remains
valid within its recorded scope; no post-rollback RAG result is fabricated.

## Security scans and remaining exposure

Trivy v0.77.0 was verified against official release API/checksum, then used locally against
saved image archives. Public advisory data was downloaded; image contents were not uploaded.
Scans used offline package analysis, telemetry/version checks disabled and no remote package
lookup. No vulnerability ignore file or severity suppression was introduced.
Scanner findings are assessed separately from reachability; there is no automatic
acceptance of an unfixed finding merely because an upstream fix is unavailable.

| Final runtime | Critical | High | Assessment |
| --- | --- | --- | --- |
| Backend, Debian 13 | 0 | 48 raw | 47 OS high with no listed fix; one setuptools finding from stale base SBOM metadata (70.3) while actual installed distribution is 84.2.1. Raw finding retained. |
| Web, Caddy 2.11.9 | 0 | 2 | go-jose/v3 and x/net/html; still requires a reviewed fixed runtime or documented security acceptance. |
| PostgreSQL 16 / pgvector 0.8.7 hardened | 3 | 91 | Reduced from 4 critical/123 high; final critical/high findings have no listed distribution fix. |
| Redis 8.4.8 hardened | 0 | 0 | Reduced from seven high; a zero scan snapshot is not an exploitability guarantee. |

Backend was reduced from the earlier Debian 12 candidate's three critical/84 high OS
findings by moving the same Python/package lock to supported Debian 13 and applying fixes.
PostgreSQL's remaining critical entries include SQLite CVE-2025-7458, libxml2 CVE-2026-6653
and zlib CVE-2023-45853. The latter has Debian source-package/minizip applicability caveats;
scanner severity does not establish reachable exploitability. None was silently removed.

Caddy's bundled x/net/html is 0.60.0, while the
[Go advisory](https://pkg.go.dev/vuln/GO-2026-6860) identifies 0.62.0 as fixed.
The [go-jose advisory](https://github.com/go-jose/go-jose/security/advisories/GHSA-mgcc-cww5-fp2q)
has no fixed v3 release. Actual reachability through this Caddy configuration was not
certified. A zero Python/npm audit cannot clear these image findings.

Gitleaks v8.30.1 was independently checksum-verified. A completed redacted full-history
scan found **396 candidate matches across nine commits** (393 generic API-key / three
Asana-pattern matches; 376 application/config, 14 tests, six documentation). These are
candidates, not 396 independently confirmed live credentials. Secret values were redacted
and are absent from this report. Owner/security triage, revocation and rotation of any real
credentials are required; history rewriting was neither performed nor authorized.
Configured production-secret matching against pending text changes found zero hits.
This does not certify that history contains no unknown secrets.

During testing an isolated CI database credential appeared in a raw failure traceback.
That disposable role's credential was rotated, its connection reverified and two local
failure artifacts sanitized. Production credentials were not exposed or changed by that
incident. Private fixture metadata and redacted scan evidence remain ignored local files.

Automatic approval review rejected Docker Scout because scanning could transmit proprietary
image/code metadata to an external service. The review did not bypass that rejection:
local Trivy provided the image-scan evidence instead. No permission to upload images is
needed for the completed local alternative.

## Unresolved gates and required owner actions

| Gate | Evidence still required | Responsible action |
| --- | --- | --- |
| Runtime vulnerabilities | Fixed supported images or reviewed package applicability/reachability and formal acceptance | Security/release owner; rescan promoted digests |
| Historical credentials | Triage redacted candidates and rotate/revoke confirmed secrets | Credential/service owners; no values in tickets |
| Production target | Intended Linux domain/DNS, CPU/RAM/disk, supported Landlock kernel, volume UID ownership | Infrastructure owner; provide approved isolated staging matching target |
| TLS/network boundary | Public certificate issuance/renewal, real proxy/client-IP chain, deny direct DB/API access, default-deny egress/metadata restrictions | Infrastructure/network owner; test from outside and from containers |
| Authentication policy | Dedicated recoverable MFA key, enrolled privileged accounts/recovery, restrict or disable legacy administrator API key, acceptable registration policy | Security/application owner; opt-in MFA alone does not enforce the enterprise policy |
| Capacity/scaling | Sustained real simultaneous streaming/RAG/RFP/ingestion, disconnects and large documents; CPU/RSS/DB/queue p95/p99/error budgets | SRE/product owner with synthetic authorized users and provider quota; keep one API replica until shared admission/cancellation/storage are designed and tested |
| AI acceptance | Representative authorized corpus, citation grounding, SAP release/T-code SME gold set, consistency and provider failover under real quotas | SAP/product owner; deterministic guards/tests do not establish exhaustive factual correctness |
| RFP acceptance | Complete live discovery/review/approval/generation/export plus interruption/retry/download on intended topology | Product/QA owner with approved provider access/corpus |
| Disaster recovery | Consistent full-size DB/documents/exports, off-host recovery, separate MFA/key recovery, agreed RPO/RTO | DBA/storage/SRE owner; do not restore over production for the rehearsal |
| Availability/rollback | Target application rollback, stateful upgrade plan, in-flight answer/export crash recovery and sustained provider outages | Release/SRE owner; single-host PostgreSQL remains a single point of failure |
| Monitoring | Deployed structured logs/metrics, backup/certificate/queue/resource/error alerts and observed notification delivery | SRE/on-call owner; health endpoints are not alert delivery |
| Supply chain/release | Clean reviewed commit, archived immutable images/SBOMs, approval and repository protection | Owner approval before commit/push/deploy; current dirty tree is intentionally refused by release helper |

Existing prompt-injection/answer privacy, ACL/tenant checks and unsupported-code guards
are exercised by adversarial regressions; no universal prompt-injection immunity is claimed.
Provider failure tests include deterministic tier/fallback tests and actual no-provider
behavior, not an outage of the owner's real vendor accounts. No infrastructure or credential
approval is inferred from elapsed time or from the instruction to use D: storage.

## Deployment and recovery instructions

Follow [the deployment checklist](runbooks/PRODUCTION_DEPLOYMENT_CHECKLIST.md),
[application rollback runbook](runbooks/PRODUCTION_ROLLBACK.md) and
[disaster recovery guide](runbooks/DISASTER_RECOVERY.md). These are operator instructions,
not authorization to deploy.

1. Resolve the gates above, approve the final diff/commit and archive the tested image
   digests with their scan results. Do not rebuild/overwrite a rollback image tag.
2. Provision production secrets separately, including MFA and backup keys; set exact
   origins/domain/proxy policy, preserve embedding profiles and validate `.env` privately.
3. On approved target staging, validate Compose, service ownership and parser kernel,
   run database/parser/provider preflight, migrations on an isolated restored copy and
   the complete load/quality/recovery acceptance plan.
4. Before any approved rollout, quiesce writes or take coordinated DB/files snapshots,
   authenticate/upload/restore the matching backup set, and retain previous application
   images and schema compatibility evidence.
5. With explicit deployment approval, use `scripts/production/deploy.sh`. It refuses
   dirty source, uses a release lock and unique tags, starts stateful containers without
   recreating them, preflights and backs up before replacing application services.
   Infrastructure image upgrades require a separate approved backed-up procedure.
6. Verify actual TLS and every service health, sign-in/MFA/recovery, tenant boundaries,
   JSON/SSE, ingestion/checkpoint recovery, retrieval and RFP/export. Monitor the agreed
   soak and rollback window; application rollback does not undo schema/security changes.

Migration `0025_user_mfa` is additive, with parent
`0024_document_source_path_unique`. Retain encrypted factors and the MFA key. Old application
code that lacks MFA must not be reopened publicly as a convenience rollback for enrolled
users. Never downgrade/delete vectors or restore over a live database to make an old image run.

## Local evidence and modified files

Ignored `scratch/` evidence contains test XML/logs, model parity vectors, scan summaries,
image archives and private synthetic fixture metadata. Do not publish the scratch directory
or environment/log dumps wholesale. Relevant public counts are reproduced above.

The final additional Docker RAG rerun and verification-container shutdown are blocked
by automatic approval review's out-of-credits failure. Restore workspace approval-review
credits before resuming; do not bypass the review through another execution path.
Last observed healthy synthetic projects were `revclyra-production-verify-20261204`
(five services) and `revclyra-production-fresh-init-20261204` (PostgreSQL/Redis only).
They were **not reported as stopped**. To release their resources after review is restored,
stop only these projects, retaining all volumes/images:

```powershell
docker compose --env-file scratch/production-runtime/runtime.env `
  -f docker-compose.prod.yml -f scratch/production-runtime/override.yml `
  -p revclyra-production-verify-20261204 stop
docker compose --env-file scratch/production-runtime/fresh.env `
  -f docker-compose.prod.yml -f scratch/production-runtime/override.yml `
  -p revclyra-production-fresh-init-20261204 stop
```

Do not stop `sap_assistant_postgres`, remove volumes or prune owner caches/images.
The earlier separate `revclyra-postmerge-ci-ea81908d` test server is retained for future
regressions; its private credential metadata was updated after fixture rotation.

Primary evidence: `production-linux-evidence/results-production-final.xml`,
`production-frontend-linux-tests.log`, `production-browser-mfa.log`,
`production-http-results.json`, `production-ingestion-results.json`,
`production-rag-results.json`, `production-fault-results.json`, `production-dr-result.json`,
`production-stream-performance.json`, `production-embedding-evidence/embedding-trixie.json`,
`production-final-image-scan-summary.json`, `production-backend-advisories.json`,
`production-frontend-advisories.json` and the redacted history scan.

| Service | Local tested image reference | Local image/index ID | Size (bytes) / user |
| --- | --- | --- | --- |
| backend | `revclyra-production-verify-backend:20261204-trixie` | `sha256:2e05915e6b71197a4c4344cdfa319ae60c58936d55dd7b031462d554c3ee108c` | 7,117,618,231 / app |
| web | `revclyra-production-verify-web:20261204-final` | `sha256:bab2d1799229ae377085ae38e526dcda438c37179ebb0e803056f587f67542cc` | 105,755,156 / root |
| postgres | `revclyra-production-verify-postgres:20261204` | `sha256:926ea382a0f56ac288639a70df092b3a1c7b4fea6e4505c7818c7b6e22d8c091` | 660,066,225 / postgres |
| redis | `revclyra-production-verify-redis:20261204` | `sha256:d12514ded6db761992e684e3fba8868452aa0e3912f2aa814e70f96cebf5c865` | 143,105,621 / redis |

These are local Docker image/index identities, not published registry release tags.
The backend includes both required model caches (about 7.12 GB uncompressed image).
All 214 backend application/migration Python files were hash-compared with the final
image and matched. Exported archive config IDs match each scanner result; archive
config IDs, scanner artifact IDs and multi-platform index IDs are distinct identifiers.
Caddy uses the official root user with all capabilities dropped except port binding;
the API/worker, PostgreSQL and Redis use their dedicated non-root users.

The following manifest includes preceding uncommitted fixes preserved in this follow-up,
as well as new changes; it is not a claim that all files were created in this turn.

```text
.env.example
.github/workflows/ci.yml
DEPLOYMENT.md
SETUP.md
backend/Dockerfile
backend/app/api/auth.py
backend/app/api/documents.py
backend/app/api/mfa.py
backend/app/api/organisations.py
backend/app/config.py
backend/app/ingestion/__init__.py
backend/app/ingestion/healthcheck.py
backend/app/main.py
backend/app/models/__init__.py
backend/app/models/user_mfa.py
backend/app/preflight.py
backend/app/schemas/auth.py
backend/app/security/__init__.py
backend/app/security/mfa.py
backend/app/security/safe_http.py
backend/app/services/capacity.py
backend/app/services/detached_stream.py
backend/app/services/document_extractor.py
backend/app/services/embedding_model_loader.py
backend/app/services/embedding_service.py
backend/app/services/image_vision_service.py
backend/app/services/linux_parser_sandbox.py
backend/app/services/llm_service.py
backend/app/services/parser_isolation.py
backend/app/services/parser_worker.py
backend/app/services/provider_keys.py
backend/app/services/rag_service.py
backend/app/services/token_wallet.py
backend/app/services/transaction_guard.py
backend/migrations/versions/0025_user_mfa.py
backend/tests/conftest.py
backend/tests/fixtures/rag_flag_off_golden.json
backend/tests/test_audit_auth.py
backend/tests/test_backup_manifest.py
backend/tests/test_capacity_and_resilience.py
backend/tests/test_dependency_audit.py
backend/tests/test_deployment_config.py
backend/tests/test_detached_answers.py
backend/tests/test_embedding_model_loader.py
backend/tests/test_embedding_profiles.py
backend/tests/test_ingestion_queue.py
backend/tests/test_mfa.py
backend/tests/test_parser_isolation.py
backend/tests/test_preflight_and_accounts.py
backend/tests/test_production_scripts.py
backend/tests/test_provider_key_fallback.py
backend/tests/test_rag_flag_off_compat.py
backend/tests/test_reference_mode.py
backend/tests/test_security.py
backend/tests/test_ssrf_protection.py
backend/tests/test_transaction_guard.py
backend/tests/test_upload_limits.py
backend/tests/test_worker_healthcheck.py
docker-compose.prod.yml
docker/postgres/Dockerfile
docker/redis/Dockerfile
docs/HF_EMBEDDING_LIFECYCLE_2026-12-04.md
docs/PRODUCTION_READINESS_REVIEW_2026-12-04.md
docs/PRODUCTION_VERIFICATION_2026-12-04.md
docs/engineering-memory/CHANGELOG_ENGINEERING.md
docs/engineering-memory/IMPLEMENTATION_MAP.md
docs/engineering-memory/KNOWN_ISSUES.md
docs/engineering-memory/NEXT_SESSION.md
docs/engineering-memory/PROJECT_CONTEXT.md
docs/runbooks/DISASTER_RECOVERY.md
docs/runbooks/PRODUCTION_DEPLOYMENT_CHECKLIST.md
docs/runbooks/PRODUCTION_ROLLBACK.md
frontend/.dockerignore
frontend/Dockerfile
frontend/e2e/tests/authenticator.spec.ts
frontend/src/components/auth/Authenticator.test.tsx
frontend/src/components/auth/AuthenticatorField.tsx
frontend/src/components/auth/AuthenticatorSetting.tsx
frontend/src/components/auth/useSignInForm.ts
frontend/src/context/AuthContext.tsx
frontend/src/pages/LoginPage.tsx
frontend/src/pages/SettingsPage.test.tsx
frontend/src/pages/SettingsPage.tsx
frontend/src/pages/admin/AdminLoginPage.tsx
frontend/src/pages/organisation/OrgLoginPage.tsx
frontend/src/services/api.ts
scripts/production/backup.sh
scripts/production/backup_manifest.py
scripts/production/deploy.sh
scripts/production/release_id.py
scripts/production/restore-check.sh
scripts/security/audit_requirements.py
scripts/staging/test-recovery.sh
```
