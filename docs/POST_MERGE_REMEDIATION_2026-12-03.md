# RevClyra post-merge regression remediation

3 December 2026. Changes are local and uncommitted on `feature/revclyra-identity-improvements`. No push, main modification, deployment, owner application restart, production permission change or production reindex was performed.

## Outcome and evidence boundaries

The reported **61 failed, 2,366 passed, 6 skipped, 11 warnings** result was reproduced exactly before changing the application. The same merged source, under the documented CI defaults on an empty isolated database, completed **2,418 passed, 7 skipped, 8 deselected**, in 199.50 seconds. This separates a configuration/fixture problem from a merge-wide production regression.

Two application corrections were necessary:

1. Incremental ingestion referenced a nonexistent sidecar ORM attribute. It now uses `embedding_key` and checks dimensions and preprocessing as well as model, revision and version.
2. Additional account-enumeration testing found a pre-existing organisation-login inconsistency: an invalid unlock key for a known locked account returned 423, while the unknown-account path returned 401. Organisation login now returns the same generic 401 as the individual/admin flows, retaining the lock and recovery requirements.

The original 61 failures classify as **24 test-configuration failures, 23 fixture/profile mismatches, one corpus-dependent test assumption, two test-database permission prerequisites, seven live-service prerequisites, three failing cases of the ingestion application defect, and one missing external-corpus prerequisite**. A node-by-node matrix follows at the end.

Final verification results are recorded in the verification section below. Live/external evidence remains distinct from deterministic checks; unavailable providers/corpus are not counted as passes.

## Git baseline and attribution

Verified locally:

| Item | Value |
|---|---|
| Branch | `feature/revclyra-identity-improvements` |
| HEAD / merge | `17a40baa05a86f9b2a036dd9fc1a65a1cf29570b` |
| First parent / local implementation | `98f858d9dfcb456b4b60a20888595fc8d0ba62a7` |
| Second parent / integrated main | `783221344ae2244eef2616579eebcda749ab2a49` |
| Local `target/main` ref | `783221344ae2244eef2616579eebcda749ab2a49` |
| Backup branch | `backup/revclyra-implementations-2026-12-03`, still at `98f858d` |
| Parent merge base | `739ce5445fe8bae2ca40af03665daaf48059a021` |
| Initial working tree | Clean |

Both parents are ancestors of HEAD. Comparison with the local parent showed 69 files of incoming hardening; comparison with incoming main showed 44 files of identity/product/privacy work. The merge commit and backup branch remain intact. Remote refs were inspected locally; no fetch, commit, push, reset, clean or force operation was performed.

The incoming rate-limit, cookie logout CSRF, safe HTTP/SSRF, upload, proxy and public response controls were retained. The local `.env` selects `RATE_LIMIT_ENABLED=False`, `BRIM_ONLY_SCOPE=False` and `RAG_DENSE_EMBEDDING_PROFILE=bge_m3`; the tests that asserted security-enabled/BRIM-only/core-column-vector behavior were not isolating those assumptions. Those flags explain the actual outcomes, not middleware removal or a new identity override.

`incremental.py` is defective in both parent lines: incoming main/base uses nonexistent `ChunkEmbedding.profile`; the local implementation changes it to nonexistent `embedding_profile`. The model and migration both define `embedding_key`. This is an inherited application defect with a local attempted spelling correction, not a conflict in the incoming security filter. The organisation unlock discrepancy was found through additional three-flow response comparison, beyond the original failing list.

## Implementation

### Incremental ingestion and profile provenance

`backend/app/ingestion/incremental.py::evaluate_document_ingestion` now counts only sidecars matching the document and active profile's `embedding_key`, `model_name`, `model_revision`, `embedding_version`, `dimensions` and `preprocessing`. These agree with `models/chunk_embedding.py`, migration `0019_chunk_embedding_profiles`, `services/embedding_profiles.py`, `embedding_storage.py`, the backfill script and retrieval's compatibility checks. A missing or mismatched sidecar requests normal processing; this check does not generate, replace or delete vectors.

Nine new real PostgreSQL tests in `test_incremental_profile_compatibility.py` cover a matching BGE-M3 sidecar, missing rows and each incompatible field, a changed pinned revision without rewriting existing vectors, actual BGE filtered SQL, dense ranking, per-group result/cache isolation and self-authored exclusion. Only synthetic test rows are created and removed. The profile remains BGE-M3 in the owner's configuration. Baseline-profile fixture selection in unit tests does not switch the application or rebuild its corpus.

### Security and test isolation

`backend/tests/conftest.py` sets the documented CI test defaults before application imports: rate limiting and SAP/BRIM scope enabled, development environment, no trusted proxies, local counter storage and boolean DEBUG false. Resetting tests can therefore never clear a deployment Redis database. Production configuration and the production Redis fail-closed behavior are unchanged. Tests of optional security/scope configurations can still explicitly override the settings. Function/module fixtures retain their original assertions.

`test_audit_auth.py` compares complete public status/body traces for known and unknown accounts across individual, admin and organisation login, including wrong passwords, threshold lockout, repeated locked attempts and invalid unlock keys. Before the application correction, **two paths passed and organisation login failed** at the unlock attempt. The corrected organisation path audits the failure and returns a generic 401; it does not unlock the account, clear failures, accept a key or create a session.

New proxy tests exercise real `ProxyHeadersMiddleware` with trusted/untrusted peers, a forwarding chain and random bearer headers. The identity used by the rate limiter resolves from the trusted peer chain; random bearer text never becomes a fresh identity. Existing production middleware ordering, signature verification, per-IP/per-account limits, persistent known-account locks and dummy-password checks remain intact.

### Retrieval, T-codes and test fixtures

The `_Rows.filter` and `StopIteration` errors occur when tests that construct only the 384-dimensional core-column query contract inherit a BGE sidecar configuration. The production path correctly issues an additional filtered `ChunkEmbedding` query and streams it with `yield_per`; the fake cannot supply that query. The affected tests now explicitly select the profile their vectors/stubs represent through `baseline_dense_profile`. The three ingestion metadata fakes likewise select their intended baseline; BGE ingestion is separately tested using real sidecar SQL.

No production retrieval SQL or access filter was weakened. Exact/prefix T-code selection, exact ranking, conflicting releases, citation fields, BM25, dense retrieval, RRF, source tiers, access groups, self-authored exclusion, cache invalidation and degraded-result cache behavior retain their implementation and strong assertions. `test_audit_access.py` explicitly exercises its stubbed baseline embedding failure, so its exception/fallback/cache assertions no longer depend on an unrelated BGE model call.

The real UUID/packing integration test previously depended on whichever private corpus happened to be in the local test database. It retrieved approximately 0.671 against the unchanged 0.676 threshold. It now supplies a synthetic authorized CI passage, real database-generated UUID and controlled vector, uses the real retrieval/packing implementation, and retains the threshold, nonempty packing, UUID preservation, header and tier assertions. It no longer skips merely because CI starts empty. This is a deterministic contract test, not evidence that the private corpus meets a quality target.

### Live test separation

Ordinary tests still erase all provider keys and do not call live providers. The existing `live` marker now also requires explicit `--run-live`; only a marked, opted-in test may temporarily restore configured provider credentials, and monkeypatch teardown removes them again. Legacy full RAG scenarios require an enabled provider, Tavily and an indexed corpus; unmet prerequisites produce explicit skips. The intent analyzer remains offline for ordinary tests. Live citation checks use an administrator fixture because regular users must not receive internal provenance. No public privacy assertion was relaxed.

Standard command: `python -m pytest backend/tests -m "not live and not external_corpus" -q`.

Separate commands, using a properly isolated test database and authorized prerequisites:

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -m live --run-live -rs -q
.\.venv\Scripts\python.exe -m pytest backend/tests -m external_corpus -q
```

The external-corpus test is retained and still fails when its files are unavailable. This is not converted into a synthetic evidence check or silently skipped.

## Environment findings

The original loopback test database had **3,757 chunks and zero sidecar rows** when inspected; the reported 3,758 is consistent with transient synthetic test rows. There were no BGE-M3 vectors to match, so warnings about incomplete BGE indexing are accurate for that test database. This is incomplete test indexing, not proof that production vectors are absent or incompatible. Real BGE tests subsequently supplied their own 1024-dimensional compatible rows. Production data/index counts were not queried or changed.

The existing application/test role is neither superuser nor database creator and lacks database CREATE permission. Two new empty test databases were initially provisioned in the local container with a dedicated non-superuser owner. This enabled schema migration/idempotence tests without granting anything to the production application role.

Later, the shared container received a normal fast shutdown and exited successfully, with `OOMKilled=false`. No shutdown command was issued by this work. The owner's database was left stopped. A wholly separate `revclyra-postmerge-ci-*` pgvector container was then created on loopback port **15439**, with its own new storage, empty migration database and non-superuser application-test owner. It is a local test resource, not a deployment; its exact name is retained in ignored `scratch/postmerge-db.json`. No database or Docker volume was deleted.

Two supplemental broad Windows runs terminated with native access violations while ingestion workers/pytest were active. They produced no JUnit completion and are not reported as passes. The diagnostic stack alone does not establish an application regression or a BGE defect; no speculative worker/SQLAlchemy refactor was made. The later clean isolated run's result is listed below. A live RFP retry during the shared-database shutdown failed before creating its synthetic account due to connection refusal; that attempt is not a successful workflow test.

The original missing-provider symptoms do not mean all local credentials are absent: ordinary conftest intentionally blanks them. A credential-safe preflight found usable Groq/Gemini/OpenRouter key slots, but no Tavily key. Current OpenRouter configuration yields **zero eligible models** under the existing free-tier policy, so it cannot generate a reply. No key values, model deployment names or private configuration values are reproduced here. Provider flags/policy were not changed in saved configuration.

The required authorized PDFs, `BRIM_AC240_EN_Col16.pdf` and `SAP BRIM Press Book 2nd Edition - Expertsoft.pdf`, are absent from the configured evidence locations. No unrelated document, generated text or fabricated PDF was substituted. Set `QUALITY_EVIDENCE_DIR` only to the actual authorized source directory before running the external check.

## Verification

Completed evidence so far:

| Check | Result |
|---|---|
| Original all-tests reproduction, local configuration | **61 failed, 2,366 passed, 6 skipped**, 11 warnings; 280.60 s |
| Same merge before remediation, documented CI defaults/new empty DB | **2,418 passed, 7 skipped, 8 deselected**; 199.50 s |
| Final standard backend suite, standalone test DB / documented CI defaults | **2,431 passed, 6 skipped, 8 deselected**, 11 warnings; **172.84 s** |
| Local-config focused auth/scope/T-code/profile checks after fixture corrections | **179 passed**; 46.79 s |
| New real profile/packing/access regression group | **34 passed**; 12.05 s |
| Security-specific auth, organisation, CSRF, SSRF and Redis group after unlock correction | **124 passed**; 66.19 s |
| Trusted/untrusted proxy and forged bearer identity cases | **4 passed**; 12.06 s |
| Final focused security, proxy, offline key guard, identity/product, BRIM scope and real BGE cases | **279 passed**; **46.28 s** |
| Final live opt-in key isolation check, including OpenRouter's legacy primary-key alias | **15 passed, 2 skipped**; 10.04 s. Ordinary tests stayed key-free even with `--run-live`; live prerequisites remained explicit |
| Original unlock-response reproduction | **1 failed, 2 passed**, 31 deselected; the failed path was organisation login |
| Separately selected legacy live RAG tests | **7 skipped**, 2,438 deselected: Tavily/index prerequisites unavailable; no live RAG pass claim |
| Separately selected external corpus check | **1 failed**, 2,444 deselected: required authorized source PDFs unavailable |
| Frontend clean lockfile installation | `npm ci --no-audit --no-fund` completed, 175 packages installed; lockfile unchanged |
| Frontend regression tests | **467 passed**, 70 files; 12.35 s |
| TypeScript / frontend production build | Passed; existing approximately 501.57 kB bundle warning |
| Frontend lint | Completed with existing warnings, no errors |
| Production npm audit | **0 vulnerabilities** |
| Backend CI Ruff F/E9 | Passed |
| Python compileall / pip check | Passed; no broken requirements |
| Production Compose config / production and staging shell parse | Passed with generated dummy CI template; no service operation |
| Unfilled deployment template validator | Correctly rejected template, exit 1 |
| Git diff validation | Passed |

The final broad result is `scratch/postmerge-standalone-final.xml`. All **53** original failing nodes that belong to the standard deterministic suite pass. The seven live cases and one external-corpus case remain separate prerequisites; they are not described as repaired live successes. Compared with the 2,418-pass CI baseline, nine new BGE cases and three new auth-flow cases pass, and the former empty-corpus packing skip now runs and passes. The four additional proxy cases were added after the broad run started and were verified separately and in the final **279-pass** focused group (`scratch/postmerge-final-focused.xml`). That focused run retained the locally configured BGE profile; tests supplying baseline matrices explicitly selected their own intended profile. No matched production performance claim is made.

### Actual HTTP and provider results

`scratch/postmerge-http.json` records real loopback HTTP against a separate Uvicorn process on the isolated test database, without dependency, answer, provider or retrieval stubs. It passed:

* Actual sign-in; cookie-backed logout rejected without CSRF proof (403) and accepted with it (204).
* Local-address SSRF extraction rejected (400), then the extraction budget enforced (429).
* Known and unknown accounts both produced **401, 401, 423, 423**, with equal public bodies.
* Random bearer headers and changing spoofed forwarding headers could not reset the login-IP budget: **401, 401, 401, 429**.
* Activation verification: **400, 400, 429**; organisation requests: **202, 429**.
* Auth middleware continued sharing the forged-header peer budget and returned 429.
* Exact concise identity across Sprint, Scholar and direct RAG, both JSON and SSE; SSE matched final text and ordinary users received no citations/provider metadata.
* Ordinary-user document inventory remained forbidden (403).

The server was stopped and synthetic accounts/organisation cleaned by the harness. The owner's application on port 8000 was not restarted. Existing security tests additionally cover CSRF on bearer-plus-cookie logout, trusted proxies, redirect SSRF, DNS rebinding, egress proxy requirements, upload controls and Redis outage fail-closed behavior.

Actual constrained public-product completions succeeded with **Groq** (1,624.33 ms, 1,473 accounted tokens) and **Gemini** (2,023.27 ms, 1,447 tokens), with actual-provider recording and accepted `product_grounded` output. OpenRouter returned a public-profile fallback with no actual provider, zero generated tokens and zero eligible configured models; it remains unverified. These calls sent approved public product facts, not private chat or corpus content. They establish contextual product generation after the merge, not corpus-grounded RAG accuracy or Tavily behavior.

Full RFP adaptive discovery, deduplication, approval, generation/export, streaming, privacy, claim verification, admin settings and authorisation are covered by deterministic regression modules in the standard suite. Full live corpus-grounded RFP export is not established by those tests and remains pending authorized corpus and working external search.

The live RFP retry on the separate test container **passed** (`scratch/postmerge-rfp.json`): real sign-in and discovery, initial customer requirements, Scholar SSE developer/capability interruption, exact questionnaire/answer/version preservation, a subsequent answer batch, requirements review with no unresolved critical fields, approval, and unchanged approved snapshot/digest after a Sprint identity question. Actual provider calls generated the questionnaire; no discovery, answer or HTTP stubs were installed. The synthetic accounts were cleaned and temporary port-8016 server stopped. This verifies discovery/approval continuity, not live generated-document grounding/export.

## Dependency maintenance

`google.generativeai` emits a real upstream end-of-support warning. Google's [official archived SDK repository](https://github.com/google-gemini/deprecated-generative-ai-python) states that support ended on 30 November 2025 and recommends `google-genai`. The post-merge Gemini probe still returned a validated answer. This deprecation did not cause the 61 failures.

Migration is a separate maintenance task: update the hashed dependency lock, text/vision request and response handling, key-slot/client isolation (the current gate wraps a global SDK configuration), timeout/streaming/token/error adapters and their fake-provider regressions, then verify real Gemini fallback. A dependency-only rename is insufficient. No SDK upgrade or warning suppression was introduced during this focused remediation.

## Files changed

Application:

* `backend/app/ingestion/incremental.py`: correct mapped key and full sidecar provenance compatibility.
* `backend/app/api/organisations.py`: generic invalid-unlock response matching other login flows.

Tests:

* `backend/tests/conftest.py`: CI security defaults, safe local counters, explicit live opt-in and scoped key access, reusable baseline-vector fixture.
* `test_audit_access.py`, `test_group_a_retrieval_integrity.py`, `test_group_b_retrieval_optimization.py`, `test_identifier_lookup.py`, `test_phase7_rag_accuracy_and_consistency.py`, `test_rag_hot_path_loops.py`, `test_run_ingestion_release_wiring.py`, `test_rag_pipeline_v2.py`: make each supplied core-vector contract explicit instead of inheriting BGE settings.
* `test_grounded_contract_and_packing.py`: real SQL/UUID packing test with synthetic authorized evidence; no threshold reduction.
* `test_audit_auth.py`: three-flow complete response comparison including invalid unlock keys.
* `test_rag_and_citations.py`: synthetic administrator fixture for admin-only provenance assertions.
* New `test_incremental_profile_compatibility.py`: real BGE provenance, SQL/access/cache checks.
* New `test_proxy_identity.py`: trusted/untrusted forwarding and invalid bearer rate identity.

Documentation: this report, the three engineering-memory files, and README/SETUP test commands aligned with CI and explicit live opt-in. Local test harnesses, credential-bearing isolated connection metadata, synthetic results/logs and JUnit XML remain ignored under `scratch/postmerge*`; do not add that directory to Git. Frontend, production provider clients, retrieval SQL, database schema, `.env` and vector corpus are unchanged.

## Readiness, remaining work and commit instructions

This is a local remediation for review, not a production-readiness certification. Remaining limits include the unavailable authorized PDFs/Tavily live RAG scenarios, no eligible OpenRouter model under current policy, production BGE coverage not inspected, target deployment/browser/load checks, SDK maintenance and confirmation of the Windows native-run instability on the supported Linux CI runner. The owner's intentionally SAP-wide/rate-limit-disabled local flags are unchanged; test results exercise the security-enabled CI policy and must not be mistaken for a saved configuration change.

No migration or automatic reindex is required for these corrections. The incremental check can now correctly identify missing/incompatible sidecars when normal ingestion is explicitly requested. Audit production BGE coverage read-only before deciding on any separately approved backfill. Preserve the existing identity/public privacy/global-prompt implementation.

After reviewing the final evidence and diff, the owner can commit and push only this remediation using:

```powershell
git branch --show-current
git status --short
git diff --check
git add backend/app/api/organisations.py backend/app/ingestion/incremental.py
git add backend/tests/conftest.py backend/tests/test_audit_access.py backend/tests/test_audit_auth.py backend/tests/test_grounded_contract_and_packing.py
git add backend/tests/test_group_a_retrieval_integrity.py backend/tests/test_group_b_retrieval_optimization.py backend/tests/test_identifier_lookup.py backend/tests/test_phase7_rag_accuracy_and_consistency.py
git add backend/tests/test_rag_and_citations.py backend/tests/test_rag_hot_path_loops.py backend/tests/test_rag_pipeline_v2.py backend/tests/test_run_ingestion_release_wiring.py
git add backend/tests/test_incremental_profile_compatibility.py backend/tests/test_proxy_identity.py
git add docs/POST_MERGE_REMEDIATION_2026-12-03.md docs/engineering-memory/NEXT_SESSION.md docs/engineering-memory/PROJECT_CONTEXT.md docs/engineering-memory/IMPLEMENTATION_MAP.md
git add README.md SETUP.md
git diff --cached --check
git diff --cached --stat
git commit -m "Fix post-merge ingestion provenance and regression isolation"
git push -u target feature/revclyra-identity-improvements
```

Run these only while still on the named feature branch. These commands are instructions and were not executed. They do not modify main or rewrite the merge/backup. Re-run the documented backend CI command in Linux with a fresh test PostgreSQL service and review unmet live/corpus prerequisites before release.

## All 61 original failures

The following appendix maps every failing node from the reproduced JUnit baseline to its cause and remedy. Parameterized cases are listed separately, matching the original count. This is not a list of 61 production defects.

| # | Original failing node | Classification | Cause and disposition |
|---|---|---|---|
| 1 | `backend/tests/test_answer_endpoint_consistency.py::test_extract_url_is_rate_limited` | Test configuration | Local RATE_LIMIT_ENABLED=False disables the behavior asserted by the test. Redis was not configured. Run security-enabled CI defaults; actual 429/423 independently checked over HTTP. |
| 2 | `backend/tests/test_audit_access.py::test_rfp_lexical_fallback_keeps_access_filters_and_does_not_cache_degraded_results` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 3 | `backend/tests/test_audit_auth.py::test_f06_random_authorization_header_does_not_reset_login_limit` | Test configuration | Local RATE_LIMIT_ENABLED=False disables the behavior asserted by the test. Redis was not configured. Run security-enabled CI defaults; actual 429/423 independently checked over HTTP. |
| 4 | `backend/tests/test_audit_auth.py::test_f06_spoofed_forwarded_for_is_ignored_from_untrusted_peer` | Test configuration | Local RATE_LIMIT_ENABLED=False disables the behavior asserted by the test. Redis was not configured. Run security-enabled CI defaults; actual 429/423 independently checked over HTTP. |
| 5 | `backend/tests/test_audit_auth.py::test_f06_unknown_accounts_lock_too_so_lockout_does_not_reveal_existence` | Test configuration | Local RATE_LIMIT_ENABLED=False disables the behavior asserted by the test. Redis was not configured. Run security-enabled CI defaults; actual 429/423 independently checked over HTTP. |
| 6 | `backend/tests/test_audit_migrations.py::test_migrations_build_an_empty_database_and_are_idempotent` | Environment permission | Existing test role cannot create schema / own the designated migration database. New empty test databases owned by a dedicated non-superuser role; no production grants. |
| 7 | `backend/tests/test_brim_scope.py::test_the_scope_is_brim_only_by_default` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 8 | `backend/tests/test_brim_scope.py::test_sap_areas_with_no_brim_link_are_declined_without_a_model[How do I run payroll in SAP HCM?]` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 9 | `backend/tests/test_brim_scope.py::test_sap_areas_with_no_brim_link_are_declined_without_a_model[How do I create a production order in SAP PP?]` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 10 | `backend/tests/test_brim_scope.py::test_sap_areas_with_no_brim_link_are_declined_without_a_model[How is an inspection lot created in SAP QM?]` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 11 | `backend/tests/test_brim_scope.py::test_sap_areas_with_no_brim_link_are_declined_without_a_model[How do I create a maintenance order in SAP PM?]` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 12 | `backend/tests/test_brim_scope.py::test_sap_areas_with_no_brim_link_are_declined_without_a_model[How do I confirm a warehouse task in SAP EWM?]` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 13 | `backend/tests/test_brim_scope.py::test_the_sap_wide_scope_is_restored_by_the_flag` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 14 | `backend/tests/test_brim_scope.py::test_other_sap_area_is_out_of_scope_even_when_the_model_says_sap` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 15 | `backend/tests/test_brim_scope.py::test_scholar_declines_a_standalone_other_sap_question_without_retrieval` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 16 | `backend/tests/test_brim_scope.py::test_scholar_follow_up_that_starts_another_sap_subject_is_declined` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 17 | `backend/tests/test_brim_scope.py::test_sprint_declines_a_standalone_other_sap_question_for_free` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 18 | `backend/tests/test_brim_scope.py::test_sprint_without_a_model_declines_an_sap_area_with_no_brim_link` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 19 | `backend/tests/test_brim_scope.py::test_the_web_search_uses_the_anchored_query_and_the_old_one_when_the_scope_is_off` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 20 | `backend/tests/test_brim_scope.py::test_every_answer_prompt_keeps_the_model_inside_sap_brim[prompt0]` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 21 | `backend/tests/test_brim_scope.py::test_every_answer_prompt_keeps_the_model_inside_sap_brim[prompt1]` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 22 | `backend/tests/test_brim_scope.py::test_every_answer_prompt_keeps_the_model_inside_sap_brim[prompt2]` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 23 | `backend/tests/test_grounded_contract_and_packing.py::test_integration_real_retriever_and_chunk_uuids` | Corpus-dependent test | Arbitrary existing corpus retrieves below the calibrated packing threshold; not an identity/merge defect. Supply a synthetic authorized PostgreSQL passage and real UUID/vector fixture; retain packing threshold and UUID/header assertions. |
| 24 | `backend/tests/test_group_a_retrieval_integrity.py::test_module_aware_ranking_in_retrieval_and_reranking` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 25 | `backend/tests/test_group_b_retrieval_optimization.py::test_search_result_reuse_and_batch_sequential_optimization` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 26 | `backend/tests/test_identifier_lookup.py::test_the_documented_row_is_retrieved_ranked_first_and_suppresses_the_web_fallback[q1]` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 27 | `backend/tests/test_identifier_lookup.py::test_the_documented_row_is_retrieved_ranked_first_and_suppresses_the_web_fallback[q2]` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 28 | `backend/tests/test_identifier_lookup.py::test_the_documented_row_is_retrieved_ranked_first_and_suppresses_the_web_fallback[q3]` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 29 | `backend/tests/test_identifier_lookup.py::test_the_documented_row_is_retrieved_ranked_first_and_suppresses_the_web_fallback[q5]` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 30 | `backend/tests/test_identifier_lookup.py::test_naming_the_code_retrieves_it_without_the_description_in_any_case` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 31 | `backend/tests/test_identifier_lookup.py::test_citation_fields_point_at_the_document_and_page_holding_the_row` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 32 | `backend/tests/test_identifier_lookup.py::test_the_unreviewed_upload_is_retrievable_but_a_self_authored_one_is_still_excluded` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 33 | `backend/tests/test_identifier_lookup.py::test_without_the_row_the_web_fallback_is_still_allowed` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 34 | `backend/tests/test_identifier_lookup.py::test_a_document_outside_the_users_groups_is_never_returned_even_with_the_exact_row` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 35 | `backend/tests/test_identifier_lookup.py::test_a_code_the_fixed_pattern_does_not_know_is_still_matched_exactly` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 36 | `backend/tests/test_identifier_lookup.py::test_the_start_of_a_long_code_finds_the_codes_that_continue_it` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 37 | `backend/tests/test_identifier_lookup.py::test_the_exact_code_outranks_a_longer_code_that_only_starts_with_it` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 38 | `backend/tests/test_identifier_lookup.py::test_conflicting_rows_from_two_releases_are_both_kept_not_silently_chosen` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 39 | `backend/tests/test_identifier_lookup.py::test_the_row_survives_into_the_context_given_to_the_model` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 40 | `backend/tests/test_identifier_lookup.py::test_identifier_annotation_is_internal_only` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 41 | `backend/tests/test_memory_schema_migration.py::test_chat_memory_additive_migration_preserves_existing_data` | Environment permission | Existing test role cannot create schema / own the designated migration database. New empty test databases owned by a dedicated non-superuser role; no production grants. |
| 42 | `backend/tests/test_org_activation.py::test_activation_endpoints_are_rate_limited` | Test configuration | Local RATE_LIMIT_ENABLED=False disables the behavior asserted by the test. Redis was not configured. Run security-enabled CI defaults; actual 429/423 independently checked over HTTP. |
| 43 | `backend/tests/test_org_activation.py::test_organisation_requests_are_rate_limited` | Test configuration | Local RATE_LIMIT_ENABLED=False disables the behavior asserted by the test. Redis was not configured. Run security-enabled CI defaults; actual 429/423 independently checked over HTTP. |
| 44 | `backend/tests/test_phase7_rag_accuracy_and_consistency.py::test_phase7_sap_scope_guardrail_verified_vs_unknown_and_out_of_scope` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
| 45 | `backend/tests/test_phase7_rag_accuracy_and_consistency.py::test_phase7_repeated_query_consistency_cache_invalidation_and_auth_isolation` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 46 | `backend/tests/test_rag_and_citations.py::test_rag_knowledge_base_retrieval` | Live prerequisite | Marked live scenarios ran in an ordinary offline suite whose conftest deliberately erased provider keys; Tavily is unconfigured and the required corpus/index is unavailable in fresh CI. Keep separately executable with -m live --run-live; report unmet prerequisites. No mocked result is a live pass. |
| 47 | `backend/tests/test_rag_and_citations.py::test_rag_web_fallback_for_external_topics` | Live prerequisite | Marked live scenarios ran in an ordinary offline suite whose conftest deliberately erased provider keys; Tavily is unconfigured and the required corpus/index is unavailable in fresh CI. Keep separately executable with -m live --run-live; report unmet prerequisites. No mocked result is a live pass. |
| 48 | `backend/tests/test_rag_hot_path_loops.py::test_lexical_channel_matches_mixed_case_chunks_and_returns_original_text` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 49 | `backend/tests/test_rag_hot_path_loops.py::test_dense_search_excludes_chunks_with_unknown_embedding_provenance` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 50 | `backend/tests/test_rag_hot_path_loops.py::test_hybrid_search_results_carry_sap_release_and_never_an_empty_string` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 51 | `backend/tests/test_rag_pipeline_v2.py::test_1_strong_internal_evidence` | Live prerequisite | Marked live scenarios ran in an ordinary offline suite whose conftest deliberately erased provider keys; Tavily is unconfigured and the required corpus/index is unavailable in fresh CI. Keep separately executable with -m live --run-live; report unmet prerequisites. No mocked result is a live pass. |
| 52 | `backend/tests/test_rag_pipeline_v2.py::test_2_weak_internal_evidence_triggers_tavily` | Live prerequisite | Marked live scenarios ran in an ordinary offline suite whose conftest deliberately erased provider keys; Tavily is unconfigured and the required corpus/index is unavailable in fresh CI. Keep separately executable with -m live --run-live; report unmet prerequisites. No mocked result is a live pass. |
| 53 | `backend/tests/test_rag_pipeline_v2.py::test_3_external_evidence_improves_coverage` | Live prerequisite | Marked live scenarios ran in an ordinary offline suite whose conftest deliberately erased provider keys; Tavily is unconfigured and the required corpus/index is unavailable in fresh CI. Keep separately executable with -m live --run-live; report unmet prerequisites. No mocked result is a live pass. |
| 54 | `backend/tests/test_rag_pipeline_v2.py::test_4_both_sources_insufficient` | Live prerequisite | Marked live scenarios ran in an ordinary offline suite whose conftest deliberately erased provider keys; Tavily is unconfigured and the required corpus/index is unavailable in fresh CI. Keep separately executable with -m live --run-live; report unmet prerequisites. No mocked result is a live pass. |
| 55 | `backend/tests/test_rag_pipeline_v2.py::test_10_sse_streaming_stages` | Live prerequisite | Marked live scenarios ran in an ordinary offline suite whose conftest deliberately erased provider keys; Tavily is unconfigured and the required corpus/index is unavailable in fresh CI. Keep separately executable with -m live --run-live; report unmet prerequisites. No mocked result is a live pass. |
| 56 | `backend/tests/test_rag_pipeline_v2.py::test_11_database_retrieval_stability` | Fixture/profile mismatch | Core-column vectors or embed_text-only stubs are supplied while local BGE sidecar retrieval is selected. An extra filtered/yield_per sidecar query reaches an incomplete fake or exhausts its positional responses. Select the baseline profile in the relevant fixture; leave production sidecar SQL/access filters intact. Real BGE SQL/cache/tenant regressions added. |
| 57 | `backend/tests/test_run_ingestion_release_wiring.py::test_unchanged_unchecked_document_is_backfilled_but_still_skipped` | Production defect | ChunkEmbedding.embedding_profile is not an ORM attribute; the real mapped column is embedding_key. Both parents contain an invalid spelling (incoming parent uses profile). Use embedding_key and require model/revision/version/dimensions/preprocessing compatibility; real SQL regressions. |
| 58 | `backend/tests/test_run_ingestion_release_wiring.py::test_unchanged_checked_document_is_not_parsed` | Production defect | ChunkEmbedding.embedding_profile is not an ORM attribute; the real mapped column is embedding_key. Both parents contain an invalid spelling (incoming parent uses profile). Use embedding_key and require model/revision/version/dimensions/preprocessing compatibility; real SQL regressions. |
| 59 | `backend/tests/test_run_ingestion_release_wiring.py::test_backfill_failure_stays_null_is_still_skipped_and_the_loop_continues` | Production defect | ChunkEmbedding.embedding_profile is not an ORM attribute; the real mapped column is embedding_key. Both parents contain an invalid spelling (incoming parent uses profile). Use embedding_key and require model/revision/version/dimensions/preprocessing compatibility; real SQL regressions. |
| 60 | `backend/tests/test_sap_brim_quality_v2_dataset.py::test_curated_quality_evidence_files_are_available` | External corpus prerequisite | The two authorized evidence PDFs are absent from configured corpus locations. External-corpus test remains independently executable and fails honestly; no substitute documents. |
| 61 | `backend/tests/test_sap_restriction.py::test_sap_areas_with_no_brim_link_are_declined_by_the_brim_scope` | Test configuration | Local BRIM_ONLY_SCOPE=False intentionally enables SAP-wide behavior, including import-time SAP-wide prompts. Pin documented CI scope before application imports; SAP-wide flag tests retained. |
