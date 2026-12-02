# RevClyra RFP remediation and handover

The starting checkout was clean on `main` at `f3f415d`, the merge of PR #10. That merge already contained the adaptive RFP Builder at `4a01c94` and its CI follow-up at `e12df2b`. The earlier handoff described blocked reviews and an empty isolated corpus on another machine. The local checkout and service checks govern the results below.

## Repository baseline

| Area | Status at `f3f415d` | Implementation | Existing tests | Finding and action |
|---|---|---|---|---|
| Application and delivery | FastAPI, SQLAlchemy, Alembic, React, TypeScript and Vite present. PostgreSQL and pgvector configured with Docker. | `backend/app/main.py`, `backend/app/database.py`, `backend/migrations`, `frontend/src`, `docker-compose.yml` | Deployment, security, frontend and migration suites | Local Python 3.12.10, Node 24.14.0 and Docker CLI 29.9.3 available. PostgreSQL reachable. Default test database absent. |
| Ingestion and dense retrieval | Existing extractor, ingestion jobs, vector metadata and configurable dense profiles. BGE-M3 exists as a profile. | `ingestion_service.py`, `embedding_service.py`, `config.py`, `retrieval_service.py` | Ingestion, embedding profile and PostgreSQL migration suites | This process resolved to MiniLM. The standard MiniLM cache directory exists. The standard BGE-M3 cache directory was absent. Production settings and vectors require no change for this remediation. |
| Lexical and hybrid retrieval | Independent BM25 and SAP identifier channels, dense retrieval and reciprocal rank fusion. | `retrieval_service.py`, `brim_relevance_gate.py`, `rag_service.py` | Retrieval, corpus, scope and ranking tests | Use the existing Scholar call with a focused query and the authenticated user. |
| Evidence and providers | Scholar has evidence assessment, corrective retrieval, grounding, citation formatting and approved web fallback. Sprint uses the faster non-retrieval route. Groq, Gemini and OpenRouter are routed through existing fallback. | `rag_service.py`, `grounding_service.py`, `llm_service.py`, `rag_stages/mode.py` | Scholar/Sprint, grounding, fallback and security suites | RFP had sent drafting instructions to the question-answering path. Apply strict grounding per RFP call and compose procurement requirements independently. |
| Questionnaire and reviewer workflow | Opt-in intent trigger, adaptive questions, optional skip, review, answer receipts and optimistic versioning already shipped. | `ChatPage.tsx`, `DocumentQuestionnaire.tsx`, `api/document_discovery.py`, `services/document_discovery.py`, `schemas/document_discovery.py` | `test_document_discovery.py`, `documentDiscovery.test.ts` | Add semantic support for quotes and typed quantities, preserve original answers and flag unresolved deployment choices. |
| Approval and persistence | User/chat ownership and SHA-256 snapshot already implemented. Migration 0022 adds sessions and 0023 adds snapshots and generation state. | `models/document_discovery.py`, revisions `0022_document_discovery` and `0023_rfp_generation_state`, `api/document_discovery.py` | Snapshot immutability and PostgreSQL persistence tests | Retain the reviewed version and provenance in snapshot schema 2. Quarantine unsubstantiated timeline evidence when reading legacy data. |
| Plan, compose, verify and export | Topic planning, sequential Scholar, one bounded corrective round, per-section regeneration and owner-only DOCX already wired. | `rfp_generation_service.py`, `document_generator.py`, `api/document_discovery.py` | `test_rfp_generation.py`, `test_document_generation.py` | Correct evidence isolation, inherited context, false coverage and false rendering success. Introduce an evidence-free draft path. |

## Workflow and root causes

The chat intent starts `POST /api/document-discovery`. `start_discovery` creates or resumes the user/chat-owned `DocumentDiscoverySession`. `submit_answers` stores consolidated user messages and answer receipts, then `analyze` validates model JSON with `DiscoveryLLMAnalysis`, merges supported facts and selects the next question batch. Approval calls `approve_requirements` with the presented review version. `generate_approved_rfp` verifies ownership and the snapshot digest, queues the message, and streams `run_generation`. The generator plans topics, composes the customer requirements and vendor requests, reuses strict Scholar for technical evidence, performs bounded correction, reviews the assembled section bodies, and stores export and traceability state. `create_documents` renders the vendor-facing text and `GET /api/files/{file_id}` checks the owner at download.

| Defect and reproduction | Observed baseline source behavior | Correction and regression |
|---|---|---|
| A. Send the original three telecommunications batches and inspect executive summary and scope. | `plan_sections` gave each topic three selected related fields. `_build_section_query` and the narrative branch of `_run_section` supplied assigned rows only. The mandatory headings could have zero assigned rows. | Build a bounded snapshot context across topics. Assemble executive summary and scope directly from the approved customer facts even with empty section assignments. |
| B. Put “Migrate last 12 months only” in a consolidated answer message. | `_literal_facts` matched the first bare month count anywhere in conversation history. `validate_analysis` could also accept an unrelated quote as evidence for timeline or scope. Approval discarded evidence and the renderer labeled every row customer-approved. The historical DOCX is unavailable, so the source explains the path without establishing which extraction branch produced the reported file. | Require explicit project schedule language for mined durations. Questionnaire values remain tied to their submitted field. Unverifiable legacy schedule values are withheld. Regression covers both lexical and model extraction, the explicit 18-month case and snapshot integrity. |
| C. Simulate empty retrieval or an unavailable embedding model. | `_run_section` treated missing citations as failure. After correction, `run_generation` replaced the entire body with one generic notice. An exception could fail the export outright. | Compose procurement requests first. Run focused strict Scholar independently. Keep supported cited statements where available, and retain the procurement body in every draft. Exercise both failure modes through approval and file download. |
| D. Request improved revenue recognition with CC, CI and FI-CA. | Section prompts had no deterministic component/scope handling, and an ungrounded answer could give a misleading accounting interpretation. The exact wording in the reported file cannot be replayed without that historical output. | Ask vendors to explain revenue-accounting dependencies and general-ledger integration separately from selected components. Qualify release claims and require evidence. See the SAP source checks below. |
| E. Select “Private Cloud (SAP Cloud Platform)”. | `apply_answers` accepted the label as an ordinary confirmed string. LLM option normalization did not distinguish cloud edition and platform services. | Preserve legacy answers, mark the choice as needing clarification, and ask vendors for edition, hosting and platform responsibilities. Updated options and discovery prompts distinguish these concepts. |
| F. Enter daily event volume `2`, and skip the other volumes. | The number widget and `apply_answers` accepted a generic untyped value and the resolution status was lost. | Record amount, unit and scale separately. Display scale and unit controls, preserve the original value, classify unspecified unit/scale for clarification and keep skips deferred. |
| G. Compare the number of attributed requirements with the substance of their sections. | `_append_approved_requirements` mutated the body before `_traceability`; any nonempty body became “covered”. Every appended line counted, including deferrals. Regeneration could append again. | Store lines separately, reuse stable IDs, and distinguish recorded-only, vendor confirmation, deferred, clarification and missing. Coverage remains manual where the implementation cannot verify the substance. |
| H. Pass a Markdown heading, a table header, customer facts and a cited SAP assertion through section verification. | `_run_section` passed the entire answer and a mixed evidence list to the generic factual verifier. | Verify eligible parsed statements from the Scholar evidence branch. Customer clauses, generated procurement requests, titles and table headers do not enter that branch. Isolate supported claims and track gaps independently. |
| I. Run with no citations and an unavailable reviewer. | Empty citation sets passed subset checks. “Reviewed” was determined from the absence of findings even if the review was unavailable. Stream completion always claimed verification. | Missing required evidence fails citation validation. Unavailable automated checks report “not executed”. Document status stays “Review required”. Markdown structure and Word layout results are distinct. |
| J. Open the exported file and inspect headings, lists, tables and report boundaries. | Heading was added per requirement. DOCX parsed list numbers after incrementing and dropped HTML breaks into table cells as literal text. Internal findings were in the vendor Markdown. | One requirement block per section, distinct cover and contents, header/footer and page field, repeated Word table headers, corrected list numbering, and separate sanitized review data. |

## SAP primary-source checks

- The documented Convergent Charging responsibilities include rating and pricing, with billable items available for downstream billing. The SAP S/4HANA Convergent Invoicing documentation covers billing and invoicing and describes the connection to Contract Accounts Receivable and Payable. Edition and release support still needs vendor confirmation. [SAP Convergent Charging](https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE/a03da85e7c96487aac46d431799bebdf/2f1c530a4d1e4654bd9a719f5b415498.html) · [SAP Convergent Invoicing](https://help.sap.com/docs/PRODUCT_ID/fc005cff24e9430691c1e05ffd5f0eee/7678c9c6162c470197b88bd1044f598b.html)
- FI-CA handles contract-account transactions such as payments and receivables. SAP Revenue Accounting and Reporting covers determination of performance obligations, revenue recognition and revenue postings to the general ledger where applicable. The sample leaves the choice of revenue accounting solution open. [SAP Contract Accounts](https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE/e52c8ee6197147ec97dfc2eb8c46a3ad/0bfcc5536a51204be10000000a174cb4.html) · [SAP Revenue Accounting and Reporting](https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE/c9b5e9de6e674fb99fff88d72c352291/c7ce61533be7ff4fe10000000a44176d.html?locale=en-US&state=PRODUCTION&version=2025.001)
- SAP documents Public Edition, Private Edition and SAP S/4HANA as distinct offerings. SAP BTP provides platform services that include integration and application development. The customer’s hosting and operating model, including any hyperscaler or hybrid responsibilities, requires its own decision. [SAP offering comparison](https://help.sap.com/docs/SAP_S4HANA_CLOUD_PE/b89b8b9026e1456bb2a1df7c0d59c937/1485d139460246d2a4b936c0bb0ca272.html) · [SAP Business Technology Platform](https://www.sap.com/products/technology-platform.html)

These are manual engineering references. The live evidence report identifies references actually used in the generated document.

## Scope of the implementation

The existing FastAPI route, database session table, Scholar access filters, provider routing and single-owner export storage remain the application integration points. The discovery payload and snapshot add provenance fields to existing JSON. No Alembic revision or production configuration change is required. The frontend offers unit and scale controls and shows review state separately from the vendor draft. Internal evidence excerpts, reviewer diagnostics and scores are kept out of the regular session response. The owner-facing review shows procedural status and per-requirement traceability.

## Before and after

| Evaluation area | Original | Current evidence |
|---|---:|---|
| SAP BRIM technical accuracy | 10/20 | Vendor requests separate FI-CA, revenue accounting and GL responsibilities. RAR is a possible dependency. Editions and releases remain open. |
| Customer requirements | 11/20 | The telecommunications profile, objectives, selected scope, availability, standards and stated migration window appear in the exported Word draft. |
| Completeness | 6/15 | Applicable architecture, migration, security, performance and acceptance sections retain a substantive response request during retrieval failures. |
| Migration strategy | 4/10 | The 12-month history window governs migration scope. Vendor requests include trial loads, exceptions, control totals, reconciliation, tolerance proposals and rollback. |
| Grounding | 3/10 | Strict Scholar citations verify only eligible statements. Missing technical evidence remains visible in the internal review counts. |
| Document quality | 5/10 | The Word artifact has a separate cover, document-control details, a contents page and a page number field. Internal review findings are separate. |
| Security and compliance | 2/5 | Vendor responses must map security and privacy controls to evidence, roles and exceptions. The requested standards remain explicit. |
| Missing requirements | 2/5 | Unknown schedule, ambiguous deployment and volume of 2 stay open. Skipped volumes remain deferred. |
| Deliverables and acceptance | 2/5 | The acceptance request covers script repeatability, execution and exception logs, expected outcomes, control totals and sign-off. |
| Total | 45/100 | The new draft is available for independent scoring. The independent 90/100 target remains unverified. |

## Reproduction

For an application run, configure the existing `DATABASE_URL`, an approved LLM provider, and `DOCUMENT_DISCOVERY_ENABLED=true`. Keep the configured embedding profile and use an authorized test corpus for grounded results. Start the normal stack, create a chat, enter “I want to create an RFP”, submit these answers, review the pending decisions, approve that version and generate. The approval is for the requirement snapshot. The generated Word file stays in review status.

| Batch | Synthetic customer answers |
|---|---|
| 1 | Telecommunications. Improve revenue recognition. Existing SAP S/4HANA On-Premise, SAP ECC and SAP S/4HANA Cloud. Scope includes Convergent Charging, Convergent Invoicing and Contract Accounts Receivable and Payable (FI-CA). Implementation type is Migration. |
| 2 | Hybrid subscription and usage. Legacy deployment answer “Private Cloud (SAP Cloud Platform)”. Migrate last 12 months only. ISO 27001 and GDPR. 99.9% availability. |
| 3 | Daily usage-event value 2 with no unit or scale. Skip peak throughput, invoice volume and annual customer growth. Deliver Data Migration Scripts and Logs. |

For repeatable tests, set `TEST_DATABASE_URL` to an isolated, pgvector-enabled database ending in `_test`. Pytest applies existing migrations to that test database. Set `DEBUG=false`, `RATE_LIMIT_ENABLED=true`, `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` for offline coverage. `RFP_REVIEW_ARTIFACT_DIR=scratch/rfp-review` optionally writes the generated synthetic DOCX, internal verification report and traceability JSON from the telecommunications integration case.

```powershell
python -m pytest backend/tests/test_rfp_generation.py backend/tests/test_document_discovery.py backend/tests/test_document_generation.py -q --tb=short --basetemp=scratch/rfp-test-tmp
npm.cmd --prefix frontend test -- --run
npm.cmd --prefix frontend run build
python -m compileall -q backend/app
git diff --check
```

## Verification on this workstation

| Check | Completed result |
|---|---|
| Broad offline backend suite | 2,132 passed, 5 skipped, 8 deselected. Ran during remediation before the final lexical-fallback and stale-assumption refinements. |
| Focused RFP, security, access and Scholar suite | 118 passed, including isolated DB approval, Word export retry, revision ownership and access-filtered lexical fallback. |
| Final focused RFP suite | 92 passed after stale-assumption, technical relevance and industry/implementation coverage changes. |
| Frontend and static checks | 454 frontend tests passed with three workers. TypeScript and production build passed. Python compilation, Ruff F/E9 for changed Python files, and `git diff --check` passed. |
| Fresh database | Created `sap_brim_rfp_review_test` with pgvector, then applied the current Alembic chain through `0023_rfp_generation_state`. The application schema and production vectors were untouched. |
| Final live telecommunications run | Real providers started discovery (HTTP 201) and accepted all three answer batches (HTTP 200 each). The review had zero unresolved mandatory entries. Approval and owner-only Word download returned HTTP 200. The isolated corpus had zero indexed passages. The configured Scholar web fallback supplied five cited SAP Help references. |
| Word artifact inspection | Read back the downloaded DOCX and checked ZIP integrity, page-control XML, distinct headings, presence of approved facts, schedule left open, no literal line-break tags, no adjacent duplicated reference blocks and no embedded internal quality report. The file has 97 paragraphs and 21 headings. Word pagination and visual layout still require review. |
| Internal checks | Technical evidence and citation validity are partial. Automated consistency passed in the final live run. Readability requires manual review. The traceability matrix has 15 entries: 9 vendor confirmations, 3 deferred, 2 requiring clarification and 1 recorded only. |

The final live review artifacts are in `scratch/rfp-live-review/`. The Word file is vendor-facing. `internal-verification.json` contains the separate evidence register and requirement provenance. `requirement-traceability.csv` and the matching JSON carry the 15 trace rows. The isolated empty-corpus and embedding-failure regressions produce a separate Word file and reports in `scratch/rfp-review/`.

Remaining review covers release-specific applicability, regulated or contractual assertions, vendor scoring and acceptance, pagination in Microsoft Word and independent scoring. No SME review or production deployment occurred. The task was implemented locally on `main` without committing or pushing.
