# RevClyra enterprise RFP completion

## Baseline

Work continued on local `main` with HEAD `f3f415d` and remote `origin`. The working tree already contained uncommitted RFP remediation, questionnaire routing and Sprint changes. No commit, push, migration, or production data update was part of this work. The initial focused baseline passed 92 tests. The earlier [remediation and reproduction guide](RFP_REMEDIATION_2026-12-02.md) records the earlier quality assessment and the original recovery.

| Reported defect | Cause identified in the checkout |
|---|---|
| Peak of 9 million per second accepted | `quantity_metadata` checked a single field. Nothing compared daily volume to peak throughput or recorded intent and duration. |
| Ambiguous hosting and malformed accounting option | Deployment validation only covered a narrower private-cloud/platform alias. Options were normalized for duplicate labels but accepted malformed punctuation. |
| Explicit requirements omitted | Live responses left out some of the explicit SAP source, BRIM scope, availability target, migration window and migration deliverables. Discovery or approval then blocked on already stated requirements. |
| Questionnaire returned HTTP 503 | Later rounds repeated the chat transcript, full questionnaire records and prior options. Groq returned HTTP 413 on the third batch. Other attempts returned a null options field for free-text questions or omitted a still-unanswered mandatory question. |
| Duplicate availability | Generic nonfunctional and availability/recovery keys represented overlapping meanings. The approval snapshot preserved both keys. |
| Low Evidence 1% | The RFP chat message used the arithmetic mean of section scores, substituting zero for sections without evidence. The frontend displayed it through the ordinary question-answering badge. |
| Thin evidence | The prior isolated generation database had zero indexed chunks. Whole-module context used a broad functional retrieval query. Claim verification could lose useful statements when another marker was invalid. |
| No actionable procurement tables | The renderer received prose and bullets. The existing Word table renderer already supported native tables and repeating headers. |
| Internal and final claim references differed | The verification data used section-local evidence IDs, while the final response rewrote citations to document reference IDs. No final per-claim join reconciled them. |

## Implementation

- `backend/app/services/document_discovery.py` recomputes normalized totals and a configurable peak-to-average anomaly. It preserves the submitted value, records the calculation, invalidates a confirmation when either input changes, and offers targeted sizing and ERP edition questions. A draft can proceed with deferred decisions. Equivalent availability values consolidate into `REQ-AVAILABILITY-TARGET` with provenance. Different availability targets remain open for clarification.
- Discovery also captures an explicitly stated SAP migration source, approved BRIM modules, a numeric availability target, a historical migration window and migration deliverables using quoted customer wording. The provider prompt includes compact facts and prior questions once. Free-text inputs ignore provider-generated selectable options. A previously asked mandatory question can remain in review until it is answered.
- `backend/app/services/rfp_procurement.py` builds proposed detailed requirements, compliance rows, acceptance checks, integration rows, commercial categories, and normalized 100-point evaluation weights from the approved scope. Word and Excel consume this same model. Vendor cells and evaluator scores start blank.
- `backend/app/services/rfp_generation_service.py` adds focused searches for selected modules, keeps verified statements when other statements are rejected, checks citation groups and records final claim-to-reference links. It reports matrix integrity, traceability to detailed and acceptance IDs, open requirements and exported formats separately. RFP chat messages carry no generic grounding percentage.
- `backend/app/services/rag_service.py` carries available SAP release metadata into the citation payload for RFP verification.
- `backend/app/services/document_generator.py` reuses the existing DOCX and XLSX export path. Word includes native procurement tables, a revision history, and a native contents field. Update the contents field in Word to calculate page references. The static contents list provides a preview before updating.
- `backend/app/api/document_discovery.py` retains immutable snapshots and versioned approval. The existing owner check applies to reports and exports. The full evidence report requires both ownership and administrator access. The ordinary session response exposes summary checks and traceability with limited detail.
- `frontend/src/components/chat/DocumentQuestionnaire.tsx`, `ChatPage.tsx`, `ChatMessage.tsx` and `frontend/src/services/api.ts` show cross-field warnings, separate review checks, export recovery and the authorized internal report download.
- `backend/app/config.py` adds `RFP_PEAK_TO_AVERAGE_REVIEW_RATIO` (default 1,000) to trigger a review question. `.env.example` documents the setting. Optional JSON `RFP_EVALUATION_WEIGHTS` maps category names to positive relative weights. Only applicable categories appear, and normalized integer weights sum to 100. The existing database schema supports the change.
- Regression coverage changed in `backend/tests/test_document_discovery.py`, `backend/tests/test_rfp_generation.py` and `frontend/src/components/chat/answerHeader.test.tsx`.

Day means 86,400 seconds in the comparison. A value of 3,000,000 events/day yields an average of 34.72 events/sec. The stated 9,000,000 events/sec is 259,200× that average and would consume the stated daily volume in approximately 0.3333 seconds. The draft asks the customer or vendor to clarify the unit, duration and intended peak before setting a contractual sizing baseline.

The ERP edition question distinguishes the SAP offerings from the topology and operating responsibilities. It does not infer the target edition from “S/4HANA Hybrid” or “SAP Cloud (Private)”. [SAP offering comparison](https://help.sap.com/docs/SAP_S4HANA_CLOUD_PE/b89b8b9026e1456bb2a1df7c0d59c937/1485d139460246d2a4b936c0bb0ca272.html)

## Before and after

| Area | Earlier artifact | Enterprise output |
|---|---|---|
| Capacity | Individual numeric values and units | Original values, normalized units and a cross-field calculation with confirmation tied to the relevant answers |
| Landscape | Legacy hosting label with possible interpretation | Separate decision for the SAP edition and hosting boundary, with architecture and dependencies requested from vendors |
| Procurement | Requirements and vendor questions predominantly in prose | Requirement and acceptance IDs, blank vendor compliance fields, evidence and deviation columns, weighted evaluator criteria and commercial requests |
| Technical grounding | Section scores averaged across verified and unverified work | Separate counts and statuses for verified claims, references, coverage, consistency and exports |
| Review | Word requirements with a summarized trace view | Word and matching Excel response tables, traceability to proposed and acceptance IDs, and an administrator-only evidence report |

## Verification and artifacts

The focused backend suite passed **94 tests in 335.56 seconds** against `sap_brim_rfp_review_test`, up from 92 baseline tests. A later discovery-only run passed **26 tests in 534.36 seconds**. The full backend run was stopped shortly after 10% after recording failures and errors. The cause of those suite failures remains unverified. The full frontend suite passed **460 tests**. The frontend build, production npm audit, backend Ruff `F,E9` check, Python compilation and production Compose interpolation passed. Compose used process-local placeholders for the environment values required to interpolate the file.

The five final database-free regressions for the explicit SAP migration source, free-text options, approved module scope, availability, and the historical window and migration deliverables passed when their test functions were executed directly from `backend/tests/test_document_discovery.py`.

The backend integration tests produced fresh Word and Excel packages in `scratch/rfp-enterprise-controlled/` from a controlled scenario with simulated provider abstention. The sample has 19 proposed requirements, 19 acceptance records and 15 traceability rows. The evaluation weights sum to 100. Both authenticated exports succeeded. The evidence report shows nine technical sections, zero verified claims and zero references. Automated consistency review was unavailable in the simulated-provider run.

The configured database reports 43,580 indexed chunks carrying 384-dimensional vectors. The application loads the cached `sentence-transformers/all-MiniLM-L6-v2` profile. The isolated test database starts with zero indexed chunks. BGE-M3 was unavailable in the local cache. No corpus contents or credentials were copied into the artifacts.

Read-only PostgreSQL lexical probes found at least five visible candidates each for CC, CI and FI-CA. The probes took 5.41, 5.59 and 10.46 seconds respectively during the workstation run. The corresponding application hybrid retrieval probe lost its connection on CC and reached its 90-second SQL statement limit on CI and FI-CA. The lexical candidate counts demonstrate searchable source material. Passage relevance, release applicability and citation support are still unverified for this corpus.

The first completed live-provider replay saved every answer batch and blocked approval on the explicitly supplied SAP ECC source. The replay after the source and prompt fixes saved all batches and blocked on the explicitly supplied BRIM scope. In those two runs, a provider call on the third answer batch fell from 7,535 input tokens to 3,235. Provider selection varied across calls, so this measures a prompt reduction in the observed runs. The next HTTP replay preserved module scope and exhausted retries with HTTP 503 on the second batch after the mandatory availability field was omitted. A subsequent live service replay accepted all three batches and retained availability, then still flagged the originally stated deliverables. Those findings led to the last literal requirement and free-text option regressions.

The final isolated service replay ran all five regression functions successfully and then exhausted the configured live-provider discovery retries on the initial prompt. Its final state was a discovery error. A successful final live pass through review, approval and generation remains unverified.

The exact-input controlled API replay saved all three batches, deferred an optional question, approved the snapshot and returned both files through authenticated downloads. It used deterministic initial fact extraction, fallback planning and simulated retrieval abstention. The configured provider ran the consistency-review calls, which returned a pass. Generation took 283.30 seconds and the replay took 301.86 seconds on this workstation. The exact draft has 19 proposed requirements, 19 acceptance records, 19 traceability rows, zero verified claims and zero references.

The generated [Word draft](<../scratch/rfp-enterprise-exact-controlled/Telecommunications SAP BRIM RFP.docx>), [PDF](<../scratch/rfp-enterprise-exact-controlled/Telecommunications SAP BRIM RFP.pdf>), [vendor workbook](<../scratch/rfp-enterprise-exact-controlled/Vendor response workbook.xlsx>), [internal report](../scratch/rfp-enterprise-exact-controlled/internal-verification.json) and [traceability CSV](../scratch/rfp-enterprise-exact-controlled/requirement-traceability.csv) are under ignored scratch. Microsoft Word exported the 13-page PDF from the DOCX. Text extraction verified the three input quantities, contents heading, final page number and a compliance requirement ID. Visual sampling covered the cover, contents, compliance matrix and acceptance table. The acceptance table header appears at the bottom of page 9 and repeats above the first data row on page 10.

## Reproduction and transfer

Start with the synthetic telecommunications RFP for migration from SAP ECC to improve revenue recognition. Approve Convergent Charging, Convergent Invoicing and FI-CA, specify the last 12 months of historical data, leave the project schedule open, enter daily usage as an unscaled 2, and require 99.9% availability plus migration scripts with execution and reconciliation logs.

1. Enter 3 million events per day, S/4HANA Hybrid, SAP Cloud (Private) and Hybrid (Subscription + Usage). Skip subscriber count.
2. Enter the malformed accounting option `Manual spreadsheets, SAP FI standard, specific legacy system)` and specify GDPR.
3. Enter Migration, 9 million events per second and 90 thousand invoices per billing cycle. Skip annual customer growth.

Defer remaining optional capacity and edition decisions to produce the draft with the original values preserved. Approve the versioned snapshot, then generate and download Word and the workbook. The test `test_cross_field_capacity_and_architecture_preserve_original_answers` covers the numerical and architectural baseline. `test_telecommunications_review_exports_word_even_without_evidence` checks native Word tables and authenticated Excel export. The ignored workstation replay is `scratch/rfp_enterprise_live.py`. Set `PYTHONPATH=.` from the repository root and add `--controlled` for the simulated discovery and retrieval run.

Set `TEST_DATABASE_URL` to a pgvector database ending in `_test`. Tests must run on the isolated database. The application uses `DOCUMENT_DISCOVERY_ENABLED=true` to expose RFP discovery. Keep `RAG_DENSE_EMBEDDING_PROFILE` aligned with the actual indexed corpus for the target checkout. Use the existing provider and document-access configuration. Compose validation can use process-local placeholder values when interpolating configuration on a workstation without production variables.

```powershell
python -m pytest backend/tests -m "not live and not external_corpus" -q
npm.cmd --prefix frontend test -- --run --maxWorkers=3
npm.cmd --prefix frontend run build
npm.cmd --prefix frontend audit --omit=dev --audit-level=high
ruff check backend --select F,E9
python -m compileall -q backend/app
git diff --check
```

For transfer, inspect `git status --short` and `git diff --check`, then stage reviewed source, regression tests and documentation by explicit path. Review `git diff --cached` before committing on the intended branch and pushing to its authorized remote. Keep the ignored scratch artifacts, credentials, app environment files, private corpus and caches outside the commit. The older RFP and Sprint changes remain part of the local working tree and require their own staging decision.

## Independent review

This work changes the measurable output from prose-only requirements to structured proposals, blank vendor response fields, controlled criteria and linked acceptance records. Evidence coverage and release applicability remain separate from procurement completeness. The 45, 73 and 66 scores are the supplied historical assessments. The new result requires independent SAP and procurement review for a 90–95 score.

| Independent assessment criterion | Weight | Verification available for the sample |
|---|---:|---|
| SAP BRIM technical accuracy | 20% | Scoped vendor demonstrations for CC, CI and FI-CA. Product capabilities and release applicability require SME review. |
| Customer requirement alignment | 20% | The exact capacity figures, migration window, SAP ECC source and selected modules passed export checks. The traceability CSV has 19 rows. |
| RFP completeness | 15% | Word and Excel include compliance, acceptance, integration and commercial requests, plus weighted evaluation criteria. |
| Migration strategy and feasibility | 10% | The 12-month window, reconciliation evidence and cutover acceptance are included. Delivery feasibility remains open. |
| RAG grounding and factual accuracy | 10% | The exact controlled artifact has zero verified claims. The configured-corpus lexical probe and hybrid retrieval limitations are recorded above. |
| Enterprise document quality | 10% | Word contains seven native tables and a contents field. Excel contains six worksheets. |
| Security and compliance | 5% | The approved GDPR requirement is included. Legal applicability and the vendor's controls remain subject to review. |
| Missing requirements and assumptions | 5% | The exact draft flags peak throughput, SAP target environment, deployment and the revenue accounting process. The schedule remains open. |
| Deliverables and acceptance | 5% | The sample has 19 linked acceptance records and blank vendor response fields. |

## Remaining validation

- The configured-corpus hybrid retrieval timeouts block a demonstrated end-to-end grounding result against the internal index. The isolated live-provider environment lacks an indexed SAP corpus. The delivered draft keeps technical facts dependent on verification.
- Cross-field automation covers the reported peak, edition and availability cases. Invoice-to-subscriber and migration-volume relationships, the relationship between availability and disaster recovery, and site-specific legal and security applicability require human or vendor confirmation.
- Evaluation weights are configurable through application settings. The review UI displays results and open questions. An interactive evaluation-weight editor remains outside the implemented workflow.
- The measured timings include provider retries, workstation load and test database delays. Production latency and throughput remain unmeasured.
