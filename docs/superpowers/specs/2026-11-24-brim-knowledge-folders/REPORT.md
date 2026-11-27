# BRIM Knowledge Folders: Phase 1 report

Date: 2026-11-24. Spec: `../2026-11-24-brim-knowledge-folders-design.md`, where §10 holds the owner's Phase 1 conditions. Plan: `../../plans/2026-11-24-brim-knowledge-folders.md`.

Nothing is committed, pushed or deployed. All writes and tests made in this work used the throwaway database `sap_brim_redesign_test`; this work connected to the owner's database `sap_brim_dev` only through read-only connections (the classification report and the incident checks).

**However, `sap_brim_dev` was changed.** The owner's own backend, which runs from this working tree, applied migration 0020 to it and filed its 64 documents, and an admin made one manual move there. The owner chose to keep it. See §11.

## 1. What was built

- **BRIM in the sidebar:** a **BRIM** entry under Knowledge & AI (`/admin/brim`) shows the eight folders in the agreed order. It stays highlighted inside a folder.
  - Each folder row shows its documents, chunks, pages, stored data and Preliminary Topic Coverage.
  - Unclassified shows "N need review" instead of a coverage figure.
- **Folder pages** (`/admin/brim/<id>`) show:
  - the folder's figures;
  - the topic list, sorted with the topics needing evidence first, each with one of four evidence levels;
  - the documents, with confidence, other modules, and badges (Moved, Duplicate, Awaiting classification, Classification failed, Not chunked);
  - a folder picker plus an explicit **Move** / **Reset** button per document.
- **Automatic filing:**
  - After a document is processed (or fails), its id is queued for a background worker. The hook only enqueues, so filing can never block or fail ingestion.
  - The worker classifies each document from its chunk text, in its own transaction with a per-document advisory lock, and retries 3 times.
- **Manual moves** are kept across reclassification and audited (`document_category_changed`). **Reclassify all** queues every document (202), is exclusive (409) and is audited (`brim_reclassify_all`).
- **Staleness:**
  - A classification is current only while the document's file hash, processing status, chunk count and chunk insertion-order range, classifier version and taxonomy version all match.
  - Re-upload, re-processing, failed processing, changed content with the same chunk count, and classifier changes are all detected without rescanning.
  - Reads never classify. They report "awaiting classification" and hand the ids to the worker.
- **Coverage wording:** the metric is **Preliminary Topic Coverage — keyword evidence, not verified knowledge**, with four levels:
  - Matching evidence;
  - Requires verification (matches only from unreviewed or self-authored documents);
  - Limited evidence;
  - No matching evidence.

  The UI never says "covered" or "complete", and tests enforce this.
- **No RAG change:** retrieval, embeddings, chunking, ranking, answer generation, T-code verification, citations, billing, prompts and auth are untouched. The only change to an existing backend service is the enqueue-only hook in `document_processing_service.py` (two calls plus one helper).

## 2. Architecture

```mermaid
flowchart LR
  subgraph Ingestion["Document processing (unchanged)"]
    P[DocumentProcessingService<br/>_execute_pipeline] -->|commit completed / failed| H[queue_brim_classification<br/>enqueue only, never raises]
  end
  H --> Q[(In-process queue<br/>deduplicated)]
  subgraph Worker["Background classification worker (daemon thread)"]
    Q --> W[_process: own SessionLocal per attempt<br/>3 attempts, backoff 1 s / 4 s]
    W -->|pg_try_advisory_xact_lock| C[classify_document]
    C -->|reads chunk_text only| DC[(document_chunks)]
    C --> K[brim_classifier.classify_chunks<br/>+ brim_coverage_topics.count_topic_hits]
    C -->|upsert| T1[(document_categories)]
    C -->|replace| T2[(document_module_mappings)]
    C -->|replace keyword rows| T3[(document_topic_evidence)]
    W -->|after 3 failures| F[mark_failed: state=failed,<br/>stores identity]
  end
  subgraph API["/api/knowledge/brim (Super Admin only)"]
    G1[GET /categories] --> S[summary / folder<br/>one grouped aggregate, no classification]
    G2[GET /categories/{id}] --> S
    S -->|missing or stale ids| Q
    PM[PATCH /documents/{id}/category] --> SC[set_category + audit]
    RC[POST /reclassify 202/409] --> Q
  end
  UI[Super Admin › Knowledge & AI › BRIM<br/>AdminBrimPage / AdminBrimFolderPage] --> API
  MR[(corpus/module_tagger.MODULE_RULES<br/>read-only)] --> K
```

The classifier is pure and deterministic. It reuses `MODULE_RULES` read-only, with these rules:

- **Strong evidence:** weight ≥ 2.0, and the matched text is neither a bare abbreviation ("CI", "RAR", "FI-CA") nor a generic business term ("billing document", "dunning", "open items", "IFRS 15", …).
- **Filename prior:** it can only break an exact tie between two modules the content already supports.
- **Assigning a module:** below a 45% dominant share, the top module must lead the second by 1.5× and hold half of the module evidence. Otherwise the document goes to Cross-Module.
- **BRIM-wide wording** ("SAP BRIM", "order-to-cash", "offer-to-cash") files overview documents under Cross-Module.

## 3. Database schema (migration `0020_document_categories`, single head after `0019`)

Three new tables; no existing table is altered. Every foreign key is `documents.id ON DELETE CASCADE`.

| Table | Columns | Keys / indexes |
|---|---|---|
| `document_categories` | `document_id`, `category`, `auto_category`, `source` (auto/manual), `reason` (classified/weak_evidence/not_chunked), `confidence`, `state` (pending/classified/failed), `attempts`, `last_error` (exception type only), `classifier_version`, `taxonomy_version`, `source_file_hash`, `chunk_signature` (`status\|count:min:max insertion_order`), `moved_by`, `classified_at`, `updated_at` | PK `document_id`; `ix_document_categories_category` |
| `document_module_mappings` | `document_id`, `module`, `role` (primary/secondary), `share`, `chunk_count`, `classifier_version` | PK (`document_id`, `module`) |
| `document_topic_evidence` | `document_id`, `topic_id`, `taxonomy_version`, `evidence_kind` ('keyword' in Phase 1), `matched_chunks`, `authoritative_chunks` | PK (`document_id`, `topic_id`, `taxonomy_version`, `evidence_kind`); `ix_document_topic_evidence_topic` |

**Downgrade** drops only these three tables and their indexes, and the migration is idempotent. It is applied to:
- the throwaway database (by this work);
- `sap_brim_dev`, by the owner's own backend through `AUTO_MIGRATE` (§11).

## 4. API

All four endpoints require a Super Administrator (`authenticate_document_operator`, the same guard as `/api/documents`): anonymous requests get 401/403 and regular users 403. Errors return a generic message and log the exception type only.

| Method and path | Purpose | Responses |
|---|---|---|
| `GET /api/knowledge/brim/categories` | All eight folders with figures and preliminary coverage | 200 (see below), 500 |
| `GET /api/knowledge/brim/categories/{id}` | One folder: figures, topics, documents | 200, 404 unknown folder, 500 |
| `PATCH /api/knowledge/brim/documents/{id}/category` | Body `{"category": "<id>"}` moves the document; `{"category": null}` resets it to automatic. The field is required, and extra keys are rejected. | 200 `{document_id, category, auto_category, source}`, 404 unknown document, 422 invalid body or folder, 500 |
| `POST /api/knowledge/brim/reclassify` | Queues every document | 202 `{status: "queued", queued}`, 409 while a run or document processing is active, 500 |

**`GET /categories` → 200:**
- `categories[]`: for each of the eight folders in order, `{id, name, documents, pages, chunks, size_bytes, awaiting_classification, failed, coverage}`.
  - `coverage` is `null` for Unclassified.
  - Otherwise it is `{basis: "keyword_evidence", percent, total, matching, requires_verification, limited, none, awaiting_classification}`.
- `totals`: `{…stats, preliminary_coverage_percent}`.
- Also `classifier_version`, `taxonomy_version`, `last_classified_at`, `reclassify_running` and `queued`.

**`GET /categories/{id}` → 200:**
- The folder stats.
- `topics[]`: `{id, label, status, matched_chunks, authoritative_chunks, min_chunks}`.
- `documents[]`: `{id, title, filename, status, pages, chunks, size_bytes, source_tier, category, auto_category, reason, confidence, source, state, last_error, awaiting_classification, duplicate_of, classified_at, secondary_modules}`.

No chunk text, file path, `.env` value or retrieval metadata is returned.

## 5. Real-library classification (read-only)

`backend/scripts/brim_classification_report.py` reads `documents` and `document_chunks` from `sap_brim_dev`. The connection is opened with `default_transaction_read_only=on`, and the transaction is also `SET TRANSACTION READ ONLY`. The full report, with the evidence for every document, was written to `classification-report.md` / `.json` (classifier v4, taxonomy v3). Those files listed every knowledge-base file name and document id, so they were removed from the repository on 2026-11-27 (knowledge-base documents are never committed; audit INF-19). Regenerate them outside the repository with `BRIM_REPORT_DB_URL=... python -m backend.scripts.brim_classification_report --out <folder>`.

- **64 documents, 54 with chunks.** Checks: 18 PASS and 1 REVIEW.
- **SAP CI1–CI4**, each inspected from its own text:
  - Cloud Integration terms: 895 / 182 / 1552 / 1327;
  - Convergent Invoicing terms: 0 in each;
  - the excerpts are SAP Cloud Integration help pages (iFlows, adapters, Integration Advisor);
  - all four land in **Unclassified**, as their content says they should.
- **Known documents** (from the corpus priors) land in their module folder, with one exception. `SAP_BRIM_SOM_Subscription_Order_Management_Master_Guide.pdf` goes to Cross-Module: it is 36% integration content, against 27% SOM.
- **Off-domain documents in Unclassified** (sampled read-only):
  - `Fi-CA.pdf` and `Accounts.pdf`: S/4HANA invoice templates and FI customer master. They mention dunning and open items but never a contract account.
  - T-code lists, SAP HANA, the SAP PRESS catalogue, and CI1–CI4.
- **Duplicates:** `mg.pdf` (official) is treated as the original and `master_guide.pdf` as its duplicate, so its evidence is counted once.

## 6. Distribution across the eight folders (real library, classifier v4)

| Folder | Documents | With chunks | Chunks | Pages |
|---|---:|---:|---:|---:|
| SOM: Subscription Order Management | 4 | 4 | 1,232 | 649 |
| CC: Convergent Charging | 13 | 13 | 5,295 | 2,358 |
| CI: Convergent Invoicing | 3 | 3 | 57 | 53 |
| FI-CA: Contract Accounts Receivable & Payable | 8 | 8 | 1,643 | 746 |
| CM: Convergent Mediation | 1 | 1 | 26 | 17 |
| RAR: Revenue Accounting & Reporting | 3 | 3 | 278 | 137 |
| Cross-Module Integration | 11 | 11 | 991 | 413 |
| Unclassified Documents | 21 | 11 | 6,426 | 14,514 |

Of the 21 in Unclassified:
- **10 failed ingestion.** They have no chunks and show as "Not chunked", with a link to Documents.
- **11 have no BRIM evidence.**

The largest folder holds 24% of the chunked documents (limit 60%).

On the live database, an admin later moved one document from CC to FI-CA by hand (see §11).

## 7. Preliminary Topic Coverage (keyword evidence, not verified knowledge)

| Folder | Matching evidence | Requires verification | Limited evidence | No matching evidence | % of topics with matching evidence |
|---|---:|---:|---:|---:|---:|
| SOM | 11 | 0 | 1 | 0 | 92% |
| CC | 13 | 0 | 0 | 0 | 100% |
| CI | 10 | 2 | 0 | 0 | 83% |
| FI-CA | 14 | 0 | 0 | 0 | 100% |
| CM | 3 | 4 | 0 | 3 | 30% |
| RAR | 3 | 8 | 1 | 0 | 25% |
| Cross-Module | 7 | 1 | 0 | 0 | 88% |

- **No matching evidence:** CM event collection, deduplication and event enrichment.
- **RAR:** most of its evidence is from unreviewed or self-authored documents, so it shows "Requires verification".
- **What 100% means:** for CC and FI-CA it means every topic in the *preliminary* checklist (13 and 14 topics) has keyword evidence. It does **not** mean the module is fully covered. One authoritative chunk is enough for "Matching evidence" (KNOWN_ISSUES BRIM-002). The Phase 2 taxonomy and verification address this.

## 8. Automated tests

Backend tests for BRIM (102), all run against the throwaway database:

| File | Tests | Covers |
|---|---:|---|
| `test_brim_classifier.py` | 24 | abbreviations, generic terms, Cloud Integration, filename prior (supporting only), wrong filenames, multi-module, BRIM overviews, offer-to-cash, clear lead, majority |
| `test_brim_coverage_topics.py` | 12 | 8–15 topics per folder, no bare abbreviations, generic text gives no evidence, both word orders, four statuses |
| `test_document_categories_migration.py` | 7 | revision chain, columns, keys, cascades, idempotency, downgrade, model/index parity |
| `test_knowledge_classification_service.py` | 26 | see below |
| `test_brim_processing_hook.py` | 13 | see below |
| `test_knowledge_categories_api.py` | 16 | see below |
| `test_brim_classification_report.py` | 4 | read-only engine, Cloud Integration vs CI verdict |

- **Service tests** cover:
  - staleness from file hash, chunk signature and status; same-count content change; re-upload;
  - reads never classify;
  - manual move, reset, and no-op moves (no audit);
  - duplicates counted once, with the authoritative copy as the original;
  - cascade delete;
  - 4-thread concurrency and the advisory-lock `LOCKED` result;
  - tier change applied at read time;
  - failure recording without retry storms.
- **Hook and worker tests** cover:
  - retries with a fresh session each attempt; recording the failure type;
  - a worker that survives broken sessions; locked documents retried;
  - end to end through the real pipeline (success and failure), with processing still completing when queueing or the classifier fails.
- **API tests** cover:
  - 401/403 for anonymous and regular users on all four routes, and refused requests queue nothing;
  - response shapes, 404, 422 (including empty or misspelled bodies), move/reset;
  - 202/409 exclusivity, 409 while processing, generic 500s, audit of Reclassify all.

Frontend: `vitest run src` → 58 files, 358 tests passed. `tsc -b --noEmit` exit 0; `vite build` passes; `oxlint` on the new and changed files gives exit 0 with no warnings.

## 9. RAG regression comparison

Full `pytest backend/tests -m "not live"` on the throwaway database, before any change and after all changes:

| | Passed | Failed | Errors | Skipped | Total |
|---|---:|---:|---:|---:|---:|
| Before (baseline) | 1,758 | 66 | 19 | 3 | 1,846 |
| After | 1,861 | 64 | 19 | 3 | 1,947 (+101 new BRIM tests, all passing; the 102nd was added by the final-review fix, after this run) |

- 4 tests that failed before now pass.
- Of 704 retrieval, answer, citation and embedding tests, 701 have the same outcome.
- Two tests changed from pass to fail: `test_audit_access::test_f01_user_outside_the_group_cannot_retrieve_the_chunk` and `test_rag_pipeline_v2::test_11_database_retrieval_stability`.
  - Both were re-run from a **copy of the backend with the BRIM change reversed**, against the same database, and gave the same result as the real tree: f01 passes, test_11 fails.
  - The cause is test-database contents. The existing test `test_security::test_admin_ingestion_allowed_with_admin_key` ingests the real knowledge-base folder into the test database. At baseline it stopped partway because C: was full; this time it completed (81 minutes). The real chunks now outrank test_11's fixture chunk, and f01 only fails in full-suite order.
  - **No BRIM regression.** The 64 remaining failures and 19 errors exist at baseline too.

## 10. Browser verification (66/66 passed)

Edge (headless, puppeteer) against a throwaway stack: backend :8010 → `sap_brim_redesign_test`, frontend :5199. `DOCUMENTS_DIR` pointed to a scratch folder, so uploads never touched the real knowledge base. Results are in `browser-results.json` and screenshots in `screenshots/`.

Checked:
- BRIM is first under Knowledge & AI, with exactly one highlighted link, including inside folders.
- Eight folders, in order, named as in the API; tiles equal the API totals.
- The tile is named "Preliminary Topic Coverage", and the pages never claim coverage.
- **Upload → process → filed in SOM** with no BRIM action. Topics use only the four levels.
- Arrow keys on the folder picker never move a document.
- Move → CC, marked Moved; focus goes to the Documents heading. Reset → back to SOM, automatic.
- Reclassify all asks for confirmation, with Confirm focused; it reports the queued count, and a second run is refused (409).
- An empty folder shows the empty state and the full checklist. An unknown folder id redirects to the overview.
- Light and dark mode at 1440, 1024 and 390 wide: no horizontal page scroll, and zero console errors.

## 11. Independent reviews and fixes

Five checkpoints, each a fresh reviewer.

| Checkpoint | Findings | Outcome |
|---|---|---|
| 1 — classification accuracy (Tasks 1–2) | 2 High, 4 Medium, 3 Low | All fixed with failing-first tests. Highlights: generic words were counted as evidence; documents with no evidence were filed in SOM; the filename prior did more than break ties; broad topic patterns. |
| 2 — database, ingestion, transactions (Tasks 3–5) | 0 Critical, 1 High, 2 Medium, 4 Low | Fixed: failed rows were re-queued on every read; status was missing from the identity; locked jobs were dropped; tier changes were ignored; index name; session-factory crash. Deferred: the worker is per process (BRIM-001); a half-applied migration is not repaired. |
| 3 — API security and real-data accuracy (Tasks 6–7) | 0 Critical/High, 3 Medium, 5 Low | Fixed: majority rule; offer-to-cash; integration threshold; generic CI/SOM/RAR topic phrases; duplicate original chosen by tier; required PATCH body; audit of Reclassify all. Kept: one authoritative chunk is enough for Matching (BRIM-002, owner's §10.7). |
| 4 — frontend, accessibility, API integration (Tasks 8–9) | 0 Critical, 2 High, 6 Medium, 6 Low | Fixed: the select moved documents on arrow keys; polling stopped after one failed refresh; out-of-order responses; unknown folder ids; not-chunked moves; focus and feedback after a move; live region repeating every poll; copy and CSS items. Deferred: BRIM-003. |
| 5 — final architecture, security, regression | see §13 | |

**Incident.** Your own backend (:8000) runs from this working tree, with `AUTO_MIGRATE` defaulting to True. It applied migration 0020 to `sap_brim_dev` and filed the 64 documents when the BRIM page was opened. One admin also made a manual move (CC → FI-CA) there.
- This work did not cause it: every connection made here to `sap_brim_dev` was read-only, and its `documents` table shows no test inserts or deletes.
- But I had said your running system was untouched without warning that uncommitted code goes live when your server restarts or reloads. That was my mistake.
- You chose to keep the database as it is. Rows written by older classifier versions re-queue themselves on the next page load.

## 12. Rollback

- **Code:** the work is now committed, so roll it back with `git revert` of the commits that introduced it. The `brim-knowledge-folders.patch` this section used to name was removed on 2026-11-27: after later commits it no longer reverse-applied (`git apply -R --check` failed; audit INF-17).
- **Database:** downgrade before reverting the code, on any database where 0020 was applied (`sap_brim_redesign_test`, and `sap_brim_dev` by your backend):

  ```
  alembic -c backend/alembic.ini downgrade 0019_chunk_embedding_profiles
  ```

  This drops only the three BRIM tables, including the folder assignments and the manual move.

- **Why the order matters:** if the code is reverted first, the 0020 migration file disappears while a database is still at 0020. A backend starting with `AUTO_MIGRATE` on then fails with "Can't locate revision 0020_document_categories". Downgrade first, then revert.

## 13. Final review (checkpoint 5)

A fresh reviewer read the whole change set, the spec, the plan and every ledger ruling, and re-ran the BRIM backend tests (101), the admin vitest (133) and `tsc`. **Verdict: ready with fixes. No Critical or security issue; ingestion is isolated.**

Important findings, both fixed:
1. **This report misstated the owner's database** (it said "only read" and "still at 0019"). Corrected in the header and §3.
2. **The duplicate rule ignored whether the original copy could count.** If the preferred copy failed ingestion or was unfiled, the good copy was also excluded and the content gave zero evidence.
   - Now the original is a copy whose evidence can count first, then tier, then upload date. The service and the report script use the same rule.
   - Test `test_duplicate_original_is_a_copy_that_can_count`, RED then GREEN. BRIM backend tests: 102 passed. The real-library report is unchanged, since no real duplicate is affected.

Minor findings, deferred (§14):
- `mark_failed` can overwrite a good classification in a rare cross-process race.
- The empty-folder tests are conditional on the shared test database.
- The Confidence column for moved documents shows the automatic folder's confidence.
- Each GET runs a `GROUP BY` over all chunks (fine at about 16k chunks).
- Upserts use lock + get-or-create rather than `ON CONFLICT` (§10.5; safe because every writer takes the advisory lock first).

## 14. Readiness assessment

**Ready for owner review and acceptance testing on the owner's own backend. Not committed.**

- **Works and verified:**
  - automatic filing after processing;
  - manual overrides;
  - staleness detection;
  - isolation from ingestion;
  - admin-only API;
  - both pages in light and dark mode at three widths.
- **RAG behaviour unchanged:** shown by the regression comparison and the no-BRIM control run.
- **Coverage is honestly labelled:** "Preliminary Topic Coverage" is keyword evidence. Treat CC/FI-CA "100%" as "every preliminary topic has some keyword evidence", not as complete knowledge.
- **Known limits (KNOWN_ISSUES BRIM-001 to BRIM-003):**
  - The worker is per process, so with several uvicorn workers the queue counts and the Reclassify-all lock are per process.
  - One authoritative chunk is enough for "Matching evidence".
  - Small UI follow-ups.
  - The deferred minors above.
- **Needs the owner:**
  - restart the :8000 backend, which was stopped for this work;
  - review the one REVIEW case (SOM Master Guide → Cross-Module) and the manual move made on the live database;
  - decide on commit and deployment;
  - approve or adjust the Phase 2 plan.

## 15. Engineering documentation

Updated in `docs/engineering-memory/`:
- `NEXT_SESSION.md`;
- `CHANGELOG_ENGINEERING.md`;
- `IMPLEMENTATION_MAP.md`;
- `DECISIONS.md`;
- `KNOWN_ISSUES.md` (BRIM-001 to BRIM-003).

The Phase 2 plan is `PHASE2_PLAN.md`.
