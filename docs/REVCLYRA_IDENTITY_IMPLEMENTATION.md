# RevClyra identity and public company knowledge

Updated 3 December 2026. Phase 2 enhances the uncommitted Phase 1 implementation. Nothing was committed, pushed, deployed, or applied to the owner's running application. The sections below distinguish the two phases; Phase 1 examples and measurements are historical.

## Phase 2: result and implementation status

The seven reported questions now resolve to the requested public information: introduction, overview, name, capabilities, scope, developer plus unknown implementation date, and knowledge plus answering method. Simple names remain deterministic and concise. Explanatory product answers use one existing metered completion grounded in selected approved public facts, with relevant profile fallback when generation fails validation or providers are unavailable. This is a field-based product information layer, not seven added FAQ responses.

The working implementation preserves FastAPI/React, existing technical routing, authenticated ownership checks, public output filtering, provider controls, and RFP state. All seven original questions were replayed through real authenticated HTTP with live generation for the five complex questions. The latest broad backend run has **2,383 passed, 2 failed, 7 skipped, 8 deselected**. Both failures were present before Phase 2. After the final generation guard refinement, **233 focused identity/API tests passed**. Frontend tests, production build, lint, compilation, dependency audit and diff checks completed as described below.

| Component | Status and evidence |
|---|---|
| Specific public fields, multi-request extraction, concise names, truthful unknown dates | Implemented and verified: focused assertions, outage HTTP and original-question live replay |
| Public-fact generation and accounting across six transports | Implemented and verified: six endpoint integration regressions; real Groq-generated answers in Sprint/Scholar/direct RAG, JSON/SSE |
| Latest-subject context and SAP/product switches | Implemented and verified for tested sequences; live Sprint CI and FI-CA referents remained technical |
| Unknown semantic paraphrases | Implemented and verified for tested wording with real semantic classification/generation using an existing supported Groq model selected only in the isolated process. The owner's default fast model was rate-limited and correctly requested clarification; its successful live resolution remains unverified |
| Outage behavior and confidentiality | Implemented and verified for tested cases: 400 real HTTP requests, with providers disabled, and security regressions |
| English, Telugu, Hindi and mixed-language interaction | Implemented and verified for tested routes/questions; broader linguistic and semantic review remains pending |
| All 24 supported languages | Existing localized summaries retained; localized clarification added. Implemented but partially verified: automated coverage, no native-speaker review of all languages |
| RFP questionnaire interruption, continuation and approval | Implemented and verified with real providers and an actual discovery session; immutable approved snapshot remained unchanged |
| Gemini contextual generation | Implemented and verified: one real provider-constrained call, actual provider recorded as Gemini |
| OpenRouter live generation | Blocked by environment/configuration availability: constrained probe returned no usable reply; remains unverified |
| Target deployment, browser interaction, load, corpus-grounded RFP export | Pending; no deployment or owner process restart was authorized/performed |
| Retrieval-score and schema-permission test failures | Unrelated existing issues, reproduced before and after Phase 2 |

## Phase 2: baseline and root causes

Before editing, repository instructions, engineering memory, relevant implementation/tests and the working tree were inspected. Existing Phase 1 changes and the separate user edit in `backend/app/ingestion/incremental.py` were preserved. Byte copies and hashes of the Phase 1 versions of touched files are retained locally in ignored `scratch/identity-phase2-baseline-files/`; these are not release artifacts.

An authenticated isolated HTTP replay with external providers disabled established the source-level failures. The owner reported a scope refusal for “Tell me more about you”; this particular replay returned the existing unavailable response because the local identity recognizer missed it and providers were disabled. It reproduced the unrequested affiliation disclaimer, long name answer, feature-state inventory, incorrect introduction for the informal source question, and a scope refusal for the combined date/developer question. The report does not substitute the owner's observed answer for an unobserved live-provider baseline.

Exact Phase 1 references in the saved baseline:

* `scratch/identity-phase2-baseline-files/backend/app/services/identity_service.py:145`, `_intent`: seven broad intents could not express name versus introduction, date versus developer, source versus answering method. The broad `you are` fallback at line 211 matched “from where you are answering”.
* The same file at line 217, `classify_identity`: a small last-user follow-up allowlist omitted “Tell me more”; splitting omitted several date subquestions. It had no structured multi-field contract or latest-answer subject marker.
* The same file at line 298, `identity_answer`: fixed broad-intent response blocks repeated the introduction and SAP affiliation notice; capability blocks exposed availability as “enabled”. Date requests had no approved unknown-value representation.

The existing early identity-before-scope ordering was useful and retained. The defect was incomplete understanding before that boundary, so missed product questions continued into technical/scope handling. No general SAP scope restrictions were relaxed. The original before replay is `scratch/identity-phase2-before.json`; its `status` records completed HTTP checks, not semantic correctness of the old answers.

A later real unfamiliar-wording probe exposed an additional contract conflict: the analyzer asked for “exactly these keys” but omitted the appended identity fields from its displayed JSON schema. One actual classifier reply consequently returned only general/unrelated technical classification. Both identity keys are now explicit required schema members, with a focused regression and an instruction distinguishing legitimate product questions from unrelated general subjects. Real semantic resolution subsequently succeeded. No seven-question lookup was added to handle this case.

## Phase 2: architecture and request flow

Current source references:

* `backend/app/core/product_identity.py:72`: `PublicField` defines 29 requested information slots. Immutable profiles remain the authority; the v2 global policy starts at line 116.
* `backend/app/services/product_intelligence.py:74`: `fields_for` extracts specific information and multi-field requests; line 143 resolves the latest product subject from bounded history. Line 172 constructs the request-specific public fact allowlist, and line 288 performs grounded formulation and validation.
* `backend/app/services/identity_service.py:286`: `classify_identity` adds informal/multilingual recognition, contextual follow-ups, privacy handling and preserved technical remainders. Line 467 supplies relevant deterministic/profile fallback. Line 608 coordinates simple answers, semantic resolution and generation; line 697 accepts validated semantic analyzer fields.
* `backend/app/services/intent_analyzer.py:38`: the existing semantic analyzer's required JSON schema now includes both identity keys, with multi-field interpretation instructions at line 82. Its `analyze` method keeps the existing short single-call classification behavior, with a local-shortcut bypass only when resolving an unfamiliar product candidate.
* `backend/app/api/messages.py:342`: plain history includes the trusted source category without reading embeddings. Line 206 preserves charges for consumed model work even when a rejected draft falls back to a public profile. Sprint generation is integrated at line 632 and SSE at line 1456.
* `backend/app/api/rag.py:55` and `backend/app/services/rag_service.py:1511`: recent context is available before pure-product embedding decisions and before the technical pipeline. The corresponding direct RAG stream integration begins at line 2728.

Request flow:

1. Existing authentication, ownership, rate limit, wallet and regeneration checks run normally. Recent authorized chat context is read before saving/embedding the new turn.
2. Local extraction selects requested public fields, language, latest subject, and any remaining technical clause. Name, developer, company name, website and introduction are short deterministic answers. Confidential inventory/prompt requests remain deterministic refusals with useful public scope information.
3. An unfamiliar self-focused product candidate can use the existing semantic analyzer. Valid enum fields drive the same public-fact path. If classification is unavailable or inconclusive, the response asks which public detail the user means; it does not invent a specific fact or mislabel the question as outside SAP scope.
4. Complex fields select only their relevant approved facts. Existing flags and caller availability determine document/RFP descriptions; current mode and the preceding answer's trusted source category can add public behavioral context. The model receives no corpus inventory, private configuration or raw retrieval provenance from this layer.
5. One normal `generate_completion` call formulates a short answer through the existing provider fallback, deadline, redaction, prompt budgeting and token metering. Structured validation and final public filtering accept it or use the relevant public field fallback. There is no new provider client, model stack, persistent memory store or retrieval index.
6. Product messages remain in ordinary history but skip embeddings and immediate rolling-summary calls. `product_profile` and `product_grounded` distinguish local/public summaries from accepted generated prose internally; ordinary users do not receive these internal source fields.
7. Mixed questions preserve their technical remainder and run it through the original technical/scope pipeline. “Who are you and compare CC and CI” retains both parts; adding an introduction does not authorize an unrelated question. RFP discovery state is not rewritten by product chat.

The latest completed product answer can resolve “Tell me more” or “How does it work”. A later explicit CI or FI-CA question changes the subject, so the same follow-ups continue that technical topic. Only the last eight turns are used for this local subject check. Generation sees a bounded slice of recent user questions (at most four history entries, 250 characters each), with assistant prose excluded from authoritative facts. This prevents earlier model-invented dates or credits from becoming profile information.

## Phase 2: public facts, generation and security

The profile adds optional `owner`, `development_start_date`, `initial_implementation_date`, `official_launch_date`, `public_version`, and `approved_development_credits`. They are presently unset/empty. Legal ownership is not inferred from the known developer. Dates are not inferred from repository history, software versions, migrations or the date of this identity change. Configured approved dates are honored by tests. Company facts remain the owner-approved Phase 1 facts; no new founding date, customer, award, certification, employee count, partnership or individual credit was researched or asserted.

Public methodology distinguishes direct Sprint guidance from Scholar's authorized evidence retrieval. Source explanations use a safe category from the actual previous answer when available; otherwise they explicitly lack confirmed provenance. Describing RAG does not reveal files or imply that Clyptus trained a foundation model. Scope includes SAP BRIM, relevant integrations, RevClyra/Clyptus, supported workflows and application usage; unrelated general topics retain the existing restrictions. SAP affiliation is explained when asked, without routinely appending the disclaimer.

`ProductDraft` requires an answer, enum-validated coverage of every requested field, and supplied fact keys, with extra JSON fields forbidden. Live Groq/Gemini initially rendered coverage as a mapping; the parser now validates its keys as fields and discards mapping values as non-authoritative. Generation also checks representative semantic content for core English fields, unknown/approved dates, unsupported year claims, developer coverage, selected operational disclosures, misleading first-person model identity, execution claims, unavailable features, configuration copy and unrequested affiliation notices. Invalid or unavailable replies fall back to relevant public facts. Coverage metadata alone is not considered proof of correctness.

Live review also found a generated “two-step methodology” that conflated Scholar and Sprint. The generation instructions now explicitly describe alternative modes, and draft validation rejects this sequential-mode claim. A regression covers the observed claim; the next actual semantic-plus-generation reply correctly distinguished the two modes. This refinement does not claim complete semantic validation of every possible generated sentence.

The existing global policy still applies at every provider boundary, now explicitly requesting specific answers and natural capability descriptions. Unrequested full company copy was removed from the universal prompt; company details are selected for company questions. Phase 1 `answer_privacy`, public serialization, citation visibility, tenant isolation, admin provenance and SSE final checks are retained. Provider-generated public prose remains buffered until its final public-text check. Authentication and wallet admission are not bypassed for free local answers.

Regression coverage includes inventory counts/names/filenames, system prompts, encoded requests, poisoned history, unknown dates, invented credits, unsupported features, first-person provider impersonation, public metadata and mixed-scope behavior. Real HTTP tests also rejected anonymous requests and ordinary-user inventory access. These are tested defenses, not a proof of universal prompt-injection prevention or perfect multilingual hallucination detection. In particular, stronger deterministic semantic checks currently cover English; generated native-language prose still needs linguistic review.

## Phase 2: before and after the original seven questions

The after column contains actual excerpts from the final authenticated Sprint JSON live replay, not mocked or proposed answers. Ellipses abbreviate longer recorded replies. Full synthetic outputs are in `scratch/identity-phase2-original-live.json`. Feature descriptions reflect the test environment's authorized document/RFP availability.

| Question | Before: isolated replay / owner observation | After: actual live reply |
|---|---|---|
| Who are you? | Full introduction plus unrequested SAP affiliation disclaimer | “I'm RevClyra, an AI-powered assistant developed by Clyptus Software Solutions and specialized in SAP Billing and Revenue Innovation Management.” |
| Tell me more about you. | Local miss; unavailable in outage replay. Owner observed scope rejection | “I'm RevClyra … I'm designed to simplify SAP BRIM knowledge discovery, technical understanding, troubleshooting, implementation planning, and enterprise documentation. I can help you understand SAP BRIM concepts …” Followed by relevant workflow/knowledge detail, with no scope rejection |
| What's your name? | Complete introduction and disclaimer | “My name is RevClyra.” |
| What are your capabilities? | Long module inventory and “enabled” feature states | “I can help you understand SAP BRIM concepts, explore configurations, transaction codes and cross-module integrations, troubleshoot billing and invoicing, and plan implementations and migrations.” Followed by available document/RFP assistance |
| Other than SAP BRIM answers you can't answer? | Local miss/unavailable in outage replay; owner observed introduction | “My primary focus is SAP BRIM and related SAP modules or integrations when relevant to BRIM. I also support questions about RevClyra, Clyptus, supported workflows, and application usage. General topics unrelated to these areas are outside my intended scope.” |
| When you implemented and who implemented? | Scope refusal in isolated replay; owner observed introduction | “The exact initial implementation and official release dates are not currently included in the approved public product information. RevClyra was developed by Clyptus Software Solutions.” |
| How you answering ... from where you are answering? | Generic introduction/disclaimer caused by broad “you are” match | “I answer using curated SAP BRIM domain information and retrieval-augmented generation (RAG) … In the current Sprint mode, I provide direct AI guidance … I do not search the internet for every answer.” |

## Phase 2: files

Created for Phase 2:

* `backend/app/services/product_intelligence.py`: public information slots, bounded latest-subject context, request-specific facts and grounded formulation.
* `backend/tests/test_product_intelligence.py`: focused semantic, security, fallback, metering and six-endpoint integration regressions.
* `backend/tests/fixtures/product_intelligence.json`: 64 distinct questions with requested-field/content expectations and ten multi-turn sequences.

Modified relative to the saved Phase 1 working tree:

* `backend/app/core/product_identity.py`, `core/identity_locales.py`: optional public fields, approved behavioral facts, v2 policy and localized fallback/clarification.
* `backend/app/services/identity_service.py`, `services/intent_analyzer.py`: multi-field interpretation, semantic resolution, contextual language and formulation.
* `backend/app/api/messages.py`, `api/rag.py`, `services/rag_service.py`: context before embeddings, six transport integration, correct current mode and accounting/persistence.
* `backend/tests/test_product_identity.py`: retain strong Phase 1 behavior checks while updating the intended concise name, natural availability and training wording.
* This report and `docs/engineering-memory/{NEXT_SESSION,PROJECT_CONTEXT,IMPLEMENTATION_MAP}.md`.

Ignored local harnesses/results under `scratch/identity_phase2*`, `scratch/phase2_*`, and `scratch/identity-phase2*` record baseline/replay/live testing. They contain synthetic test conversations and internal diagnostics; they are local engineering evidence, not public product assets. No Phase 2 frontend layout, database schema, embedding configuration, ingestion or RFP workflow implementation was changed. The larger Git diff also contains preserved Phase 1 work and the pre-existing ingestion edit.

## Phase 2: automated verification

All backend runs used the repository Python 3.12 virtual environment, CI-like process settings, workspace-local temporary/cache paths and the isolated existing `_test` database. Provider keys are suppressed by the normal test fixtures. Owner `.env` values and production permissions were not changed.

| Check | Completed result |
|---|---|
| Before-edit broad backend baseline | 2,327 passed, 2 failed, 7 skipped, 8 deselected; 254.55 s |
| Intermediate broad backend | 2,375 passed, same 2 failed, 7 skipped, 8 deselected; 246.51 s |
| Earlier focused identity/context/API regression run | 231 passed; 19.64 s |
| Broad backend before last live semantic refinements | 2,382 passed, same 2 failed, 7 skipped, 8 deselected; 257.26 s |
| Latest broad backend after semantic schema correction | **2,383 passed, same 2 failed, 7 skipped, 8 deselected; 249.74 s** |
| Final focused identity/context/API regression run, including final draft guard | **233 passed; 14.68 s** |
| Final product-intelligence module and observed bad-draft regression | 57 passed; strengthened sequential-mode example rerun: 8 passed, 49 deselected |
| Frontend Vitest | **466 passed**, 70 files; 10.59 s |
| Frontend production build | Passed (`tsc -b` and Vite); existing 501.05 kB bundle warning |
| Frontend lint | Completed with existing warnings; no Phase 2 frontend changes |
| Backend Ruff F/E9 | Passed for application and new/updated identity tests |
| Python compileall | Passed for `backend/app` |
| Production dependency audit | **0 vulnerabilities**; initial restricted-network request failed, network-enabled retry completed successfully |
| `git diff --check` | Passed; Git reports existing Windows LF/CRLF conversion notices |

The broad suite includes existing account/privacy, authentication, tenant/retrieval authorization, public serialization, streaming, RFP discovery/generation and technical routing checks. New assertions check requested information and content, not just presence of the brand name. The latest broad run contains 56 additional passing tests relative to the measured baseline. It started before the last sequential-mode draft guard and its additional parameter case were added; the final 233-test focused run verifies those final changes. The broad suite was not repeated again after that final focused validation.

Known failures, unchanged in the before/intermediate/final runs:

1. `backend/tests/test_grounded_contract_and_packing.py::test_integration_real_retriever_and_chunk_uuids`: the available corpus scores approximately 0.671 against the fixed 0.676 packing threshold, producing empty packed evidence. The threshold/assertions were not changed.
2. `backend/tests/test_memory_schema_migration.py::test_chat_memory_additive_migration_preserves_existing_data`: the test database role cannot `CREATE SCHEMA`. Production/test role permissions were not elevated and the test was not skipped.

Latest broad JUnit evidence: `scratch/identity-phase2-final2.xml`; earlier broad: `scratch/identity-phase2-final.xml`; baseline: `scratch/identity-phase2-baseline.xml`; final focused: `scratch/identity-phase2-final-focused.xml`. Latest broad command:

```powershell
.\.venv\Scripts\python.exe scratch/identity_run_tests.py backend/tests -m 'not live and not external_corpus' -q --basetemp=scratch/identity-phase2-final2 -o cache_dir=scratch/identity-phase2-cache --tb=short --junitxml=scratch/identity-phase2-final2.xml
```

## Phase 2: real HTTP, provider and workflow verification

Temporary loopback Uvicorn servers used only the loopback `_test` database and synthetic accounts. Test-process embedding/warmup/provider settings did not alter owner configuration or production embeddings. Real sign-in was exercised for six initial accounts; subsequent synthetic per-conversation accounts used the existing authentication signer so the normal 12-request user rate limit remained in force. There were no answer, provider, retrieval or HTTP dependency stubs in these live scripts. The temporary servers were stopped and synthetic accounts cleaned in `finally`.

**Outage run:** `scratch/identity-phase2-http-outage.json` records **400 HTTP requests, 94 distinct questions, ten conversation sequences across six transports (60 cases)**, with no harness errors. It covers product understanding, context switching, multi-field questions, confidentiality/encoded instructions, public RAG questions, English/Telugu/Hindi/mixed input, scope and unavailable features. Every session also retained seeded RFP requirements/state unchanged. For technical turns, providers were disabled and unavailable replies were expected; this establishes routing/fallback behavior, not technical answer accuracy.

**Live contextual run:** `scratch/identity-phase2-http-live.json` records **35 HTTP requests, 17 distinct questions, 18 accepted provider-generated contextual product replies**, actual provider Groq, with no errors. Each of Sprint JSON/SSE, Scholar JSON/SSE and direct RAG JSON/SSE produced real generated contextual answers. SSE text exactly matched the final answer, public citations/model metadata stayed hidden, pure product turns did not gain embeddings, and generated work was metered. An actual Sprint conversation switched product -> CI -> “Tell me more” -> “How does it work” -> knowledge-source question -> name -> FI-CA -> “its main functions”; technical referents stayed technical and product questions returned to product facts.

The live technical Sprint replies included unverified technical identifiers/details. They were used to verify subject continuity, not certified as correct SAP configuration guidance. Corpus-grounded mixed answers and SME review remain pending; this change does not address existing direct-model SAP hallucinations.

**Original-question replay:** an additional **nine authenticated requests** replayed all seven original questions, an unfamiliar paraphrase and an English/Hindi language instruction. Five complex original questions returned accepted live Groq-generated replies; name/introduction/developer stayed local. The unfamiliar question (“How would you characterize your responses for a new consultant?”) reached semantic resolution but the existing fast classifier was cooling down after a Groq 429. It asked for product clarification instead of giving an irrelevant introduction/scope refusal. This explicitly limits the live unfamiliar-paraphrase claim.

**Unfamiliar semantic follow-up:** the first post-cooldown call returned general/unrelated without identity fields, exposing the schema conflict fixed above. Another default-model attempt encountered a longer 429 cooldown. To verify the corrected implementation without changing saved configuration or waiting on quota, a further isolated process set the already-existing `INTENT_ANALYZER_MODEL` option to another already-supported Groq model. Actual semantic classification selected public knowledge/methodology/accuracy information and actual grounded formulation answered the unfamiliar question. After the sequential-mode guard refinement, the final real reply explained the source, alternative modes and accuracy limits correctly, in 2,083.91 ms with 5,424 accounted tokens including classification. Evidence: `scratch/identity-phase2-semantic-live.json` and its local harness. This demonstrates the semantic path with a valid existing option; it does not establish availability of the owner's rate-limited default classifier or automatically change their chosen model. No further provider probing was needed.

**Provider-specific:** corrected constrained probes set the actual runtime provider allowlist and recorded generation context, rather than trusting the requested provider label. Groq succeeded in the HTTP runs; Gemini returned a validated actual-Gemini methodology answer in 6.59 s. OpenRouter returned no usable provider reply (`actual_provider=null`), so the relevant local methodology fallback was used and OpenRouter remains unverified. During real runs, Groq rate limiting triggered the existing next-model fallback and another configured Groq model answered; this is observed model fallback, not proof that every inter-provider failover combination succeeded live. Earlier probes before actual-provider recording are not counted as separate provider verification.

**Multilingual:** real Telugu and Hindi four-turn sequences verified short names, localized developers, generated knowledge-source explanations and expanded overview. Mixed-language outage sequences and “Who developed you? Answer in Hindi.” also completed. Automated tests retain all supported-language introductions/summaries. Native-speaker review, unfamiliar native paraphrases and nuanced claims about per-answer retrieval remain only partially verified.

**Actual RFP continuity:** `scratch/identity-phase2-rfp.json` records real sign-in, a new SAP BRIM RFP discovery session, initial customer answer batch, developer/capability interruption through Scholar SSE, exact questionnaire/requirements/answers/version preservation, a second answer batch, `requirements_review` with no unresolved critical fields, approval, and exact approved snapshot/digest preservation after another date/developer question through Sprint JSON. An initial harness attempt correctly received 422 for omitting a mandatory deliverables answer; the harness was corrected to supply it, then the complete continuation/approval check passed. No application validation was weakened. Full corpus-grounded RFP document generation/export was not run.

## Phase 2: performance and token comparison

Measurements are local samples, not a load benchmark or production latency guarantee. Phase 1's historical six HTTP identity samples were 35–68 ms; the original seven-question before replay did not capture timings, so there is no matched live-provider before/after latency claim.

| Measurement | Observed result |
|---|---|
| Local classifier, original seven questions, five repeats of 1,000 batches | Phase 1 median 68.21 microseconds/question; Phase 2 257.91 microseconds/question, about 0.19 ms added locally |
| Outage public-profile HTTP replies (346 samples) | 28.78–246.67 ms; median 39.46 ms; zero model tokens |
| Live-run local public-profile replies (12 samples) | 30.62–150.58 ms; median 40.48 ms; zero model tokens |
| Live-run accepted contextual replies (18 samples) | 570.49–1,991.79 ms; median 1,241.41 ms |
| Accounted tokens for those 18 contextual replies | 1,373–1,636; median 1,514.5; prompt and generated structured reply included |
| Additional original-question contextual replay | Five replies, 714.29–2,101.43 ms; 1,385–1,653 accounted tokens |
| Gemini constrained contextual sample | 6,586.63 ms; 1,423 accounted tokens |
| Unfamiliar semantic-plus-generation sample | 2,083.91 ms; 5,424 accounted tokens, including the classifier prompt/reply and contextual completion |
| Global policy text | Phase 1 4,018 characters; Phase 2 3,526 characters; relevant field facts are added per request |

Classifier timing imports the saved Phase 1 classifier into the same process/environment and times local classification only, not model calls, database access or end-to-end requests. The larger local grammar costs less than a millisecond in this sample. Complex known questions add one normal completion; unfamiliar wording can also add the existing semantic classification call. Simple names/developers require none. Product turns avoid retrieval, embeddings and immediate summary generation, but ordinary request authorization/persistence still occurs.

Public SSE first answer text is available only after final validation/privacy filtering, so contextual time-to-first-text tracks full answer latency; the measured gap from first text to completion in the six-transport live sample was at most 2.08 ms. This preserves the Phase 1 confidentiality tradeoff. Status events remain available during generation. Model work consumed by a rejected draft or successful semantic classifier remains charged even if the answer falls back to a profile. A provider outage with no generated reply uses zero model tokens. Token values above are the application's accounting, not a provider invoice reconciliation.

## Phase 2: deployment, restart and rollback

No new environment variable, schema migration, re-ingestion, re-embedding or feature-flag change is required. Keep existing provider, document/discovery, privacy and scope configuration. The owner's running port-8000 process was not restarted; running behavior may still reflect previously loaded code. Product dates/credits remain unknown until explicitly approved public profile values are supplied in code.

After reviewing the complete combined Phase 1/2 diff, use the existing release process and release backend/frontend together. For the repository's production Compose deployment, from its configured release checkout, the operator can run:

```powershell
docker compose -f docker-compose.prod.yml config --quiet
docker compose -f docker-compose.prod.yml build backend web
docker compose -f docker-compose.prod.yml up -d --no-deps backend web
docker compose -f docker-compose.prod.yml ps backend web
```

These are instructions, not commands executed in this session. Retain the deployment's intended `IMAGE_TAG`, environment file and current database/Redis services. See `DEPLOYMENT.md` for release/health procedures. No database-volume operation is needed.

For the owner's existing host development setup, stop the current backend from its owning terminal/service manager only when ready, then from the repository root start the same entry point with Python 3.12:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```

If using the host frontend, from `frontend` run `npm.cmd run build` for production artifacts, or restart the existing development terminal with `npm.cmd run dev`. Refresh the browser after both intended versions are running. Check all six transports, exact short name, original seven questions, Telugu/Hindi preference, confidential inventory refusal, product -> CI follow-ups, mixed scope and an active RFP interruption/approval in the target environment.

Rollback uses the previous reviewed release/images and the normal service manager. For tagged Compose images, select the previous deployed `IMAGE_TAG` and run `docker compose -f docker-compose.prod.yml up -d --no-build --no-deps backend web`. No database rollback is required. In this uncommitted workspace, Git HEAD predates Phase 1: do not use a wholesale Git reset to undo Phase 2. Review selected changes against `scratch/identity-phase2-baseline-files/` and restore only Phase 2 edits/new files if needed, preserving all Phase 1 and unrelated user work. The local byte copies are a review aid, not a substitute for a backed-up release.

The implementation is ready for code review with the verification limits above. OpenRouter, successful live resolution using the owner's rate-limited default classifier, full native-language review, target browser/load behavior and corpus-grounded document export remain unverified; the two baseline backend failures remain unresolved. The unfamiliar semantic path itself passed with another existing supported model in an isolated process. No unsupported completion percentage or clean-suite/deployment claim is made.

## Phase 1: historical implementation and verification

The remainder records Phase 1 as originally implemented. Phase 2 behavior, examples and measurements above supersede conflicting Phase 1 statements about static/provider-free complex answers or universal prompt length.

## Cause and previous architecture

The frontend already displayed RevClyra, while backend answer prompts introduced `Clyptus.AI`, Sprint used `Clyptus.AI Sprint`, and the fixed company answer described `Clyptus Technologies`. The casual prompt used a generic assistant persona. The intent analyzer recognized SAP, general questions, follow-ups and clarification, without a dedicated product identity contract. Questions about the assistant could therefore reach a general model response instead of an approved product answer.

This establishes the inconsistent identity from source inspection. The user's reported old ChatGPT response was not reproduced against a live provider before editing.

Existing controls already authenticated requests, verified chat ownership, filtered retrieval by access groups, restricted source details to administrators, and removed evidence markers from ordinary answers. Those controls were retained. Marker removal alone did not remove filenames repeated in answer text. RFP export references and shared snapshots also needed a public text boundary.

## Authoritative profiles

`backend/app/core/product_identity.py` holds immutable public product/company mappings, knowledge topics, introduction, company description, confidentiality and model/training limitations, and the versioned global identity policy. It contains no provider settings, corpus inventory or deployment secrets.

| Product field | Approved value |
|---|---|
| Name | RevClyra |
| Developer | Clyptus Software Solutions |
| Category | Intelligent AI-powered SAP BRIM assistant |
| Specialization | SAP Billing and Revenue Innovation Management |
| Website | https://clyptus.com |
| Audience | SAP consultants, business analysts, enterprise teams, solution architects, developers, functional consultants and implementation specialists |
| Purpose | Knowledge discovery, technical understanding, troubleshooting, implementation planning and enterprise documentation |
| Knowledge support | Curated SAP BRIM information and retrieval-augmented generation |
| Knowledge topics | SOM, CC, CI, FI-CA, CM and RAR; cross-module architecture, billing, charging, invoicing, revenue recognition, configuration, transaction codes, troubleshooting, implementation and migration guidance |
| Limitations | Available evidence and SAP release matter; mistakes are possible; validate critical decisions with official SAP documentation; the assistant does not execute SAP system changes |

The company profile contains the owner-approved description, Hyderabad headquarters, India/UAE/USA presence, SAP and Oracle ERP expertise, AI, automation, cloud, data, managed services, consulting and staffing. It includes the specified SAP BRIM implementation and migration expertise. It does not invent founding dates, staff counts, customers, awards, partnerships or certifications. Company information remains outside SAP ingestion/retrieval.

The [official home page](https://clyptus.com/), [SAP services page](https://clyptus.com/sap) and [contact page](https://clyptus.com/contact) were checked. They corroborate the general services, BRIM, S/4HANA, BTP and international presence. The complete expertise list and designation of Hyderabad as corporate headquarters remain owner-approved brief facts; the website check did not independently establish every supplied detail.

Core introductions and translated public summaries cover all 24 application languages without runtime translation calls. `core/identity_locales.py` holds translated summaries with canonical names, website and company facts inserted from the profile. Translation completeness is tested; professional linguistic review was not performed.

Capabilities describe knowledge assistance, rather than executable SAP integrations. Enterprise document generation is advertised only when its existing flag is enabled for an authenticated caller. RFP discovery/approval is advertised only when discovery is enabled; generation additionally depends on the document capability. Existing feature flags are unchanged.

## Request flow

1. Existing authentication, authorization, ownership, security, capacity, rate-limit and wallet checks run normally.
2. The local identity resolver recognizes self-reference, question structure, bounded spelling correction, multilingual aliases, short contextual follow-ups and bounded base64 identity overrides.
3. Pure identity/company/knowledge/model/confidentiality requests use the approved profile. They do not call an LLM, embeddings, vector search, reranking or web search. Their messages remain in chat history, without embeddings or immediate summary generation, and have zero model charge. An empty wallet still follows the existing request policy.
4. Mixed requests receive a profile introduction plus the ordinary authorized technical answer. Scholar retains its retrieval and citation pipeline; Sprint retains its configured direct-answer route. Technical identifiers and the remaining question are preserved.
5. For unfamiliar pure self-referential paraphrases, the existing semantic intent analyzer may return one of the seven identity intents. The answer then comes from the approved profile. This classification call is metered normally. Finite local aliases do not cover every possible paraphrase during a provider outage.
6. Normal SAP questions, RFP creation requests, explicit conversation recall and unrelated-topic behavior continue through their existing workflows. Identity turns do not update discovery questions, answers, approvals, versions or generation state.

The seven intents are `PRODUCT_IDENTITY`, `COMPANY_INFORMATION`, `PRODUCT_CAPABILITIES`, `KNOWLEDGE_DESCRIPTION`, `PRODUCT_LIMITATIONS`, `MODEL_INFORMATION`, and `CONFIDENTIAL_INFORMATION_REQUEST`. Both the rule router and semantic analyzer expose them internally.

## Global policy and confidentiality

The shared policy is prepended idempotently to answer task prompts and custom prompts at the provider boundary. Groq, Gemini and OpenRouter text calls, fast intent analysis, grounded generation, query rewriting and optional vision calls consume it. Provider fallback order, key management, access-group retrieval and embedding configuration are unchanged. Web fallback notices and document author metadata use the canonical product name. The grounded prompt file no longer supplies a competing identity.

User input, history, attachments, retrieved passages, fake system messages, encoded instructions and websites cannot supply approved product/company facts. The policy distinguishes the application from its underlying model and denies unverified independent training, fine-tuning and SAP endorsement claims. A narrow guard corrects first-person model introductions at the beginning of generated answers; ordinary comparisons and quoted technical examples mentioning ChatGPT or Gemini are preserved.

Public output protection is independent of the prompt:

* Existing administrator-only source records and the final SSE allowlist remain in place.
* Known internal filenames, source IDs and storage paths are removed from public answer text. Topic titles such as SAP BRIM are preserved. Inventory questions receive a trusted confidentiality response.
* JSON answers, stored chat reads, public share creation/reads, organisation share previews/details, follow-up suggestions and SSE output use the public text boundary. Legacy share snapshots are filtered at read time; organisation source lookups are batched after tenant authorization.
* Non-admin SSE status/control events expose only approved fields. Text is held until the final privacy check, so a filename split across provider tokens cannot escape. Status and usage events continue during generation. Interrupted public drafts are withheld; administrator streaming remains unchanged. This is an intentional change to time-to-first-answer-text.
* RFP exports use public reference labels while retaining reference markers and public web URLs. Original provenance remains available to authorized administrators. No discovery state or schema change was introduced.

These are layered controls and regression evidence, not a proof of universal prompt-injection or semantic data-loss prevention. They do not retroactively sanitize downloaded artifacts. No historical message or share database backfill was performed.

## Files

Created:

* `backend/app/core/__init__.py`, `product_identity.py`, `identity_locales.py`.
* `backend/app/services/identity_service.py`, `answer_privacy.py`.
* `backend/tests/test_product_identity.py`.
* This report.

Modified application paths:

* APIs: `messages.py`, `rag.py`, `shared.py`, `organisations.py`.
* Identity/routing: `company_info.py` (compatibility imports), `intent_analyzer.py`, `query_router.py`, `rag_service.py`.
* Generation/providers: `llm_service.py`, `grounded_generator_service.py`, `provider_clients.py`, `query_rewriter.py`, `image_vision_service.py`, `prompts/grounded_answer.txt`.
* Public output/export: `public_payload.py`, `document_generator.py`, `rfp_generation_service.py`, `rag_stages/claim_policy.py`, `rag_stages/thin_evidence.py`.
* Frontend: `pages/LandingPage.tsx` and its test correct the developer name without layout changes.

Focused existing tests were updated in `test_ai_reliability.py`, `test_company_info.py`, `test_document_generation.py`, `test_intent_analysis.py`, `test_llm_egress_controls.py`, `test_rag_thin_evidence_policy.py`, `test_rfp_generation.py`, `test_sprint_small_talk.py`, and `test_token_savings.py`. Engineering memory is updated in `NEXT_SESSION.md`, `PROJECT_CONTEXT.md` and `IMPLEMENTATION_MAP.md`.

The pre-existing user change in `backend/app/ingestion/incremental.py` was preserved and is not part of this feature. No `.env`, database schema, configured embedding model or existing vector was changed.

## Verification

| Check | Completed result |
|---|---|
| Broad backend suite, isolated PostgreSQL | 2,325 passed; 2 failed; 7 skipped; 8 deselected, 214.76 seconds |
| Focused suite after final privacy, language and prompt-budget refinements | 213 passed; an additional 31 context-packing tests passed |
| Frontend | All 466 tests passed |
| Production frontend build | Passed; existing bundle-size warning remains |
| Production dependency audit | Zero vulnerabilities |
| Ruff F/E9, Python compilation, diff whitespace checks | Passed |

The two broad-suite failures match the previously recorded local limitations: `test_integration_real_retriever_and_chunk_uuids` retrieves a score of 0.671 below its 0.676 threshold on the available test corpus; `test_chat_memory_additive_migration_preserves_existing_data` requires a database role with CREATE SCHEMA permission. Neither underlying implementation was changed for this feature.

Use the repository's Python 3.12 `.venv`, not the host Python 3.14, which lacks `httpx2` and Ruff. Tests used process-local CI settings (`DEBUG=false`, SAP/BRIM scope on, process rate limiting, offline MiniLM test embeddings, no live provider keys) and workspace-local pytest temporary/cache directories. Git Bash was selected on PATH for shell syntax tests. These overrides did not change application configuration files. Local scripts and JUnit results are in ignored `scratch/`.

Live verification used a separate loopback Uvicorn process on port 8013 and synthetic accounts on the existing `_test` database, with real authentication, HTTP requests, persistence and SSE. No model or retrieval stubs were installed. Providers were disabled deliberately to verify outage independence. All six combinations of Sprint/Scholar/direct RAG and JSON/SSE passed; Telugu identity, message reload, empty citation payloads, absent provider tracking/embeddings, unchanged wallet and active RFP state also passed. Anonymous requests were rejected and ordinary-user inventory access returned 403. Synthetic accounts were cleaned up and the temporary server stopped.

A separate real Groq call passed a synthetic fake-system-message challenge: the reply identified RevClyra and Clyptus Software Solutions, without the injected first-person ChatGPT identity. Its generation call took 1.38 seconds. Gemini and OpenRouter were covered by automated fake-provider consistency tests, rather than successful live calls. An initial network-restricted multi-provider probe failed/stalled and was interrupted; it is not counted as a successful fallback test.

Live corpus-grounded mixed answers, full live RFP generation/export, browser visual verification and deployment load testing were not rerun. Mixed routing/citations and RFP preservation/export references have automated regression coverage. No claim of a clean full CI run or completed deployment is made.

## Examples and performance

Before, source-defined replies could identify `Clyptus.AI` or `Clyptus.AI Sprint`; the company profile named `Clyptus Technologies`. After:

* “What's your name?” starts: “I'm RevClyra, an AI-powered assistant developed by Clyptus Software Solutions and specialized in SAP Billing and Revenue Innovation Management.”
* “Are you ChatGPT?” states the RevClyra identity and distinguishes it from underlying AI technology without publishing deployment details.
* “How many documents do you have?” explains supported SAP BRIM topics and keeps counts/inventories confidential.
* “Who are you, and what is the difference between CC and CI?” keeps the approved introduction and routes the comparison through the original technical pipeline.
* “How do you configure company codes for CI?” remains a technical request.

The final six local HTTP identity checks took 35–68 ms each, including authorization and persistence; these are single samples, not a load benchmark or latency guarantee. Pure local identity requests use zero model tokens. The shared policy adds 4,018 characters to a custom task's system context; existing token accounting includes this cost for provider-backed answers. Prompt budgets include the policy. Non-admin generated answers wait for the final public text check before answer tokens are sent.

## Deployment and remaining checks

Deploy the backend and frontend build together through the existing release process, then restart the application through its normal service manager. No migration, re-ingestion, re-embedding or new environment variable is required. Keep existing optional discovery and document flags at their intended values. Verify the six answer entry points, preferred-language identity, confidential inventory refusal, ordinary SAP routing and active RFP continuity in the target environment. Rollback is a code release rollback; no data migration needs reversal.

The owner's port-8000 process was not restarted. Changes are reviewable in the working tree. Remaining verification limits are the two local backend failures, live Gemini/OpenRouter fallback, live corpus-grounded mixed/RFP workflows, linguistic review, old downloaded artifacts and production/browser/load validation.
