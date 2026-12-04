# CI remediation — 2026-12-01

Branch: `feature/rfp-improvements`, starting at `4a01c94d11d286163c0fb18546673cf8e9d04b23`. Working tree was clean. `target` points to `SAP-BRIM/BRIM_Deployment-`; `origin` points to the older Clyptus repository. A read-only remote check confirmed target main is still `cf652513c94996670ac3000b905ded02e41a8c80`. No commit, push, merge or deployment was performed.

## Failure matrix

| Job / failure | Evidence and correction | Regression / verification |
| --- | --- | --- |
| Compose env file | Workflow supplied interpolation env only; backend and ingest-worker still used `${APP_ENV_FILE:-.env}`. CI now sets `APP_ENV_FILE` to the same absolute temporary env path. Production defaults remain required. | Added deployment wiring regression. Development and production `config --quiet` passed, including a clean scratch directory without `.env`. |
| Frontend audit | `react-router-dom@7.18.4` directly depends on vulnerable `react-router@7.18.4`. Updated compatible patch floor and lock to 7.18.5. | Clean npm reinstall, production audit (zero vulnerabilities), 452 Vitest tests, TypeScript and build passed. Lint succeeds with existing warnings. |
| Detached bulkhead | Test used a 400ms sleep followed by garbage collection, which can outlast the worker on CI. Production producer retains the ticket and releases it in `finally`; no premature release established. Replaced timing assumption with explicit producer/consumer events. | Five parametrized repetitions retain active-count assertion after reader disposal, then verify release. Existing capacity/deadline/trace suites cover completion, failure, cancellation, timeout and saturation. |
| pgvector | Test selected the first global chunk instead of its own document. This couples it to database contents and other tests. Query now scopes both reference vector and candidates to the committed synthetic fixture. The exact reported no-row symptom was not reproduced before editing; its original CI cause remains unconfirmed (this commit already attaches a committed two-chunk fixture). | Checks both chunk ordering and cosine distances against a NumPy oracle; uses real PostgreSQL pgvector, configured baseline dimensions, existing FK/cascade cleanup. A fresh database could not be provisioned locally. |
| Trace threads | Test joins each thread before starting the next; operating systems can recycle IDs. Kept workers alive together at a barrier, while stepping the generator sequentially through explicit events. | Five parametrized repetitions retain four distinct worker IDs, trace log assertions and context cleanup. Existing exception/nesting/interleaving tests retained. |
| Identifier integrity | Committed LF bytes hash to `665d3c0637cb2e57f4fdab5c9d4e280ee48b76662f9d2e6933bc24b4d69c2a68`; Windows CRLF bytes hash to old expected `140df782434a3f2f83252d6cc734f6da05dfdb7ec54ddb905f6d53e466b8240c`. Same artifact in main; no RFP change. Added LF Git attribute, explicit LF export and final newline. Gate normalizes CRLF before hashing. | Canonical artifact hash is `9dfd9ce0dfd884e9d51d383f47ddecc4a172d5bd94aa9f7b2e913617d947ea7b`. Only final newline changed in committed artifact; all 638 entries preserved. Added repeated export equality, LF/CRLF equality, and entry-removal tamper detection. Full corpus regeneration from private source data was not run. |
| Curated evidence | Local documents intentionally excluded by repository policy; dataset requires a private book. Split always-on schema/reference assertions from explicitly marked original-file availability check. CI deselects only `external_corpus`, alongside existing live exclusion. | Original names/pages/claims/review status preserved. See `QUALITY_EVIDENCE_VALIDATION.md` for authorized command. Original corpus availability/answer quality is not claimed as passed. No PDF downloaded or substituted. |
| Additional Ruff failures | Four unused bindings/imports in new RFP code/tests fail the actual F/E9 rule set. Removed unused owner query, settings import, local provider import and test topic variable. | Exact Ruff 0.15.22 F/E9 command passes; Python compilation and pip dependency consistency pass. |
| Local late-suite stall | Authorization test called real ingestion over the local private folder. Replace ingestion with a mock only in that authorization test; assert invocation once. | Actual ingestion tests remain unchanged. |

All new GitHub Actions results remain **unverified**: the fixes are local and unpublished. No completed green run has been inspected.

## Security audit

Official npm audit returned two high package findings: vulnerable transitive `react-router` and affected parent `react-router-dom`, based on two advisories:

| Advisory | Vulnerable range | Correction |
| --- | --- | --- |
| [GHSA-2rq8-3rm6-2w8f](https://github.com/advisories/GHSA-2rq8-3rm6-2w8f), SSR route-manifest denial of service | `>=7.0.0 <7.18.5` | router and router-dom 7.18.4 → 7.18.5 |
| [GHSA-qhgm-jj2j-75wj](https://github.com/advisories/GHSA-qhgm-jj2j-75wj), vendored deserializer prototype pollution | `>=7.0.0 <7.18.5` | same compatible patch |

Dependency path: frontend → react-router-dom → react-router. npm also refreshed its compatible transitive `set-cookie-parser` from 2.7.2 to 2.7.3. No major upgrades, overrides, threshold changes or forced audit fix. `npm audit --omit=dev --audit-level=high` returned **found 0 vulnerabilities** after clean reinstall. Routing consumers are covered by the full frontend suite; manual authenticated browser workflows were not run.

## Backend verification

Reported CI baseline supplied by owner: 2,111 passed, 5 failed, 4 skipped, 7 deselected. The initial exact-node attempts were blocked by invalid local DEBUG configuration. A later combined run of the five repaired original nodes completed: **5 passed**. That preceded the additional regressions and repeated parameter cases.

Two broad local runs with inherited local settings were interrupted after stalling beyond 91%; neither has a valid final count. Fail-fast run: **76 passed, 1 failed, 8 deselected**, first failure from locally disabled rate limiting. Process-only CI overrides restore rate limiting and baseline MiniLM/384 settings without editing `.env` or production vectors. Inaccessible host pytest temp/cache folders caused clustered fixture errors; subsequent runs use workspace scratch paths. Provider keys are disabled by existing conftest; HF access is forced offline for verification.

Fresh database creation was refused by the application role (no CREATEDB); Docker reported no running containers. Local verification therefore uses the existing `_test` database and cannot establish fresh PostgreSQL migration behavior. Linux execution and actual GitHub Actions remain unverified.

Direct execution of the external-corpus file-availability assertion failed as intended, reporting two unavailable original files (`BRIM_AC240_EN_Col16.pdf` and `SAP BRIM Press Book 2nd Edition - Expertsoft.pdf`). This validates fail-closed behavior for missing evidence; it is not successful corpus validation.

Completed expanded full run (before the checksum-test import correction): **2,120 passed, 7 failed, 4 skipped, 8 deselected**, 227.81 seconds. No setup errors. All five original failure nodes, including the ten parametrized concurrency cases, passed in this run. The failures were:

* Newly added checksum test imported the package-exported gate instance rather than the module. Corrected to `import_module`; subsequent focused results below apply.
* Four `test_production_scripts.py::test_shell_scripts_parse` cases selected Windows WSL bash, which reports Access denied. Manual Git Bash parsing passed; subsequent focused run prepends Git Bash to process PATH.
* `test_memory_schema_migration.py::test_chat_memory_additive_migration_preserves_existing_data`: existing test role cannot `CREATE SCHEMA` in `sap_brim_dev_test`. Requires an appropriately privileged isolated test database; assertions unchanged.
* `test_grounded_contract_and_packing.py::test_integration_real_retriever_and_chunk_uuids`: corpus-dependent existing test retrieved a top score of 0.671 below its 0.6761 threshold. The test already skips an empty database; this reused corpus does not meet its assumption. Retrieval thresholds and assertions unchanged.

After correcting the new checksum-test import and executing the Bash path resolved by `shutil.which`, the final focused suite completed: **236 passed, 2 skipped, 1 deselected** in 43.95 seconds. It covers capacity, trace, repo comparison/integrity, PostgreSQL vectors, dataset structure, discovery, RFP generation, deployment configuration, auth, production scripts and deadlines. Both flaky cases run five times each and all ten cases passed.

**Final full run:** **2,125 passed, 2 failed, 4 skipped, 8 deselected**, 167.27 seconds, using the workflow test selection plus process-only CI-like settings, offline model access, workspace basetemp/cache and Git Bash on PATH. Remaining failures are exactly the existing corpus-score test and CREATE SCHEMA permission failure named above. No setup errors. This is an observed full-run count, not an aggregate of focused reruns. All five originally reported test nodes pass. Full local suite remains non-green; clean Linux CI is not established.

A final attempt to provision a new independent `revclyra-ci-remediation-pg` container on localhost 15432 stalled without output. The port remained closed; the start command was interrupted. No successful container/database creation was observed. Its eventual existence could not be confirmed while Docker was unresponsive; inspect this named container before retrying. No existing container or volume was removed.

## Diagnostics and repository hygiene

`test_logging_privacy.py::test_sql_errors_never_include_bound_parameters` deliberately divides by zero to verify bound-parameter privacy. Duplicate registration/concurrent uniqueness paths also deliberately exercise database constraint handling. PostgreSQL logs alone do not establish an unexpected schema failure; diagnostics were not suppressed. The exact reported duplicate-key log was not available for correlation to a particular statement.

Tracked-artifact scan found no venvs, node_modules, __pycache__, pyc/pyo, real env files, model binaries or database dumps. Only env examples are tracked. Added ignores for pyo and CI HF cache. Existing `.venv-*/` protection retained.

At this review date, `requirements-current-backup.txt` (an environment freeze unused by CI/build)
and the reviewed diagnostic `output/pdf/document-chunking-failure-report-2026-11-28.pdf`
were retained pending the owner's cleanup decision. The owner subsequently requested
removal of unnecessary testing artifacts on 4 December 2026; those two generated files
were removed. Hashed dependency locks, regression tests and reproducibility source remain.
The historical review did not run a comprehensive credential-history scan.

## Modified files

* `.github/workflows/ci.yml`: temporary service env path and explicit external-corpus separation.
* `.gitattributes`: LF checkout for integrity artifact.
* `.gitignore`: pyo/HF cache exclusions.
* `frontend/package.json`, `frontend/package-lock.json`: compatible router security patch.
* `backend/app/corpus/corpus_builder.py`: LF serialization/final newline.
* `backend/app/corpus/corpus_identifier_index.json`: final newline only.
* `backend/app/retrieval/brim_relevance_gate.py`: platform-independent newline hash input.
* `backend/app/api/document_discovery.py`, `backend/app/services/rfp_generation_service.py`: remove unused statements flagged by CI Ruff.
* `backend/tests/test_capacity_and_resilience.py`: deterministic detached lifecycle and repeats.
* `backend/tests/test_postgres_migration.py`: scoped fixture query and cosine oracle.
* `backend/tests/test_rag_trace_context.py`: live-worker synchronization and repeats.
* `backend/tests/test_repo_retrieval_and_comparison.py`: documented checksum, export/newline/tamper tests.
* `backend/tests/test_sap_brim_quality_v2_dataset.py`, `pytest.ini`: preserve evidence availability check as external-corpus evaluation.
* `backend/tests/test_deployment_config.py`: CI service env consistency regression.
* `backend/tests/test_rfp_generation.py`: unused test variable removal.
* `backend/tests/test_security.py`: isolate auth-only ingestion test from local corpus.
* `backend/tests/test_production_scripts.py`: execute the interpreter resolved by the Bash availability check (avoids Windows WSL shim precedence).
* `docs/QUALITY_EVIDENCE_VALIDATION.md`: authorized evaluation command/limits.
* This report and three engineering-memory context/map/handoff files: findings, verification and blockers.

Ignored scratch verification harnesses and generated test/build artifacts are not deliverables.

## Review and publication commands

Run in the existing feature branch after reviewing the report and resolving remaining verification limits:

```powershell
git branch --show-current
git status --short
git diff --check
git diff --stat
git diff
git add .gitattributes .gitignore .github/workflows/ci.yml frontend/package.json frontend/package-lock.json pytest.ini
git add backend/app/api/document_discovery.py backend/app/services/rfp_generation_service.py backend/app/corpus/corpus_builder.py backend/app/corpus/corpus_identifier_index.json backend/app/retrieval/brim_relevance_gate.py
git add backend/tests/test_capacity_and_resilience.py backend/tests/test_postgres_migration.py backend/tests/test_rag_trace_context.py backend/tests/test_repo_retrieval_and_comparison.py backend/tests/test_sap_brim_quality_v2_dataset.py backend/tests/test_deployment_config.py backend/tests/test_rfp_generation.py backend/tests/test_security.py
git add backend/tests/test_production_scripts.py
git add docs/CI_REMEDIATION_2026-12-01.md docs/QUALITY_EVIDENCE_VALIDATION.md docs/engineering-memory/NEXT_SESSION.md docs/engineering-memory/PROJECT_CONTEXT.md docs/engineering-memory/IMPLEMENTATION_MAP.md
git diff --cached --check
git diff --cached --stat
git commit -m "Fix CI environment, dependency audit and deterministic regressions"
git push target feature/rfp-improvements
```

These commands were supplied for owner execution; they have not been executed.
