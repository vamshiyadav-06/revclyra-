# BRIM Knowledge Folders Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a BRIM folder in the Super Admin (Knowledge & AI) with eight category folders. Uploaded and chunked documents are filed into them automatically, and each folder shows its stored data and topic coverage.

**Architecture:**
- A pure, deterministic classifier and topic checklist (`backend/app/knowledge/`) reuse the existing `module_tagger.MODULE_RULES`.
- A service stores one row per document in a new `document_categories` table. It is called, guarded, after document processing succeeds or fails, and on demand ("Reclassify all").
- An admin-only `/knowledge/brim` API feeds two new Super Admin pages.
- Retrieval, chunk metadata and embeddings are untouched.

**Tech Stack:** FastAPI, SQLAlchemy, Alembic, PostgreSQL + pgvector; React 18, react-router v6, TypeScript, vitest; puppeteer-core with Edge for browser checks.

**Spec:** `docs/superpowers/specs/2026-11-24-brim-knowledge-folders-design.md` (approved 2026-11-24). Read it before any task; section numbers below (§) refer to it.

## Global Constraints

- **Never commit.** No `git commit`, `git reset`, `git checkout --` or stash. Every task ends with "no commit (owner rule)".
- **Do not modify:**
  - `backend/app/corpus/module_tagger.py`, `tier_definitions.py`;
  - retrieval, ranking or context-packing code;
  - chunk `metadata_json`;
  - embeddings, prompts, auth.

  Import `MODULE_RULES` and `DOCUMENT_MODULE_PRIORS` read-only.
- **Category ids, in this order:** `som, cc, ci, fica, cm, rar, cross_module, unclassified`.
- **Display names**, exactly:
  - "SOM: Subscription Order Management"
  - "CC: Convergent Charging"
  - "CI: Convergent Invoicing"
  - "FI-CA: Contract Accounts Receivable & Payable"
  - "CM: Convergent Mediation"
  - "RAR: Revenue Accounting & Reporting"
  - "Cross-Module Integration"
  - "Unclassified Documents"
- **Versions:** `CLASSIFIER_VERSION = "1"`, `CHECKLIST_VERSION = "1"`. Any threshold or topic change bumps the matching version.
- **Owner fact:** `SAP CI1.pdf` to `SAP CI4.pdf` are SAP Cloud Integration manuals. They must classify as `unclassified`, never `ci`.
- **Backend tests that need PostgreSQL** run only against the throwaway DB. Set `TEST_DATABASE_URL=postgresql://sap_brim_dev:<pw from .env SAP_BRIM_DB_PASSWORD, URL-escaped>@127.0.0.1:5434/sap_brim_redesign_test` (the name ends in `_test`, which conftest requires).
- **Never touch the owner's live system:** the backend on :8000 and DB `sap_brim_dev`. The only exception is Task 7, which reads `sap_brim_dev` with a SELECT-only, read-only transaction (owner-approved).
- **Admin UI:**
  - chat-workspace style (flat pages, hairlines, 32px buttons and 28px in tables, 12–13px text);
  - reuse `admin-shell.css` classes (`adm-card`, `adm-card-head`, `adm-tiles`, `adm-btn`, `adm-btn-sm`, `org-*` tables, badges);
  - new CSS rules go in `admin-shell.css`, scoped under `.adm-shell`;
  - light and dark mode;
  - no mock or hardcoded figures.
- **Disk:** the C: drive was full (0 MB). Before Task 10 (browser), confirm `(Get-PSDrive C).Free` > 2 GB; if not, stop and tell the owner.

## Review Focus

1. **Stale rows after re-upload or re-processing.** The upload resets a document to `pending` and keeps its old chunks; a failed run purges them. Expected: such a document no longer counts toward coverage, and the next list call reclassifies it. Test: Task 4 `test_stale_row_is_reclassified_by_ensure_rows`.
2. **Renamed uploads.** Uploads rename files (`[^\w\s\-\.]` becomes `_`, plus `_<6 hex>` on a name clash). Expected: a known-document prior still matches. Test: Task 1 `test_normalise_filename_strips_upload_rewrites`.
3. **Large documents.** Reclassifying a document with thousands of chunks must not load embeddings. Expected: only `chunk_text` is read, in batches. Test: Task 4 `test_classify_reads_only_chunk_text`.
4. **No-op moves.** Moving a document to the folder it is already in, or resetting a document that is already automatic. Expected: 200, unchanged row, no audit event. Test: Task 4 `test_noop_move_records_no_audit`.
5. **An empty folder.** A valid folder with no documents (e.g. `rar` on a small library). Expected: empty documents state and 0% coverage with the full topic list missing, not an error. Tests: Task 6 `test_empty_folder_returns_topics_all_missing` and Task 9 `renders an empty folder with its full checklist`.

---

### Task 1: BRIM classifier (pure function)

**Files:**
- Create: `backend/app/knowledge/__init__.py` (empty), `backend/app/knowledge/brim_classifier.py`
- Test: `backend/tests/test_brim_classifier.py`

**Interfaces:**
- Produces:
  - `CATEGORY_IDS: tuple[str, ...]` (the order in Global Constraints) and `CATEGORY_NAMES: dict[str, str]`.
  - `MODULE_TO_CATEGORY = {"SOM": "som", "CC": "cc", "CI": "ci", "FI-CA": "fica", "CM": "cm", "RAR": "rar"}`.
  - `CLASSIFIER_VERSION = "1"`.
  - `normalise_filename(name: str) -> str`.
  - `@dataclass(frozen=True) class BrimClassification: category: str; reason: str; confidence: float; module_shares: dict[str, float]; secondary_modules: list[str]`. `reason` is one of `not_chunked`, `weak_evidence`, `classified`. The `module_shares` keys are module codes plus `"integration"` and `"general"`.
  - `classify_chunks(chunk_texts: Sequence[str], filename: str) -> BrimClassification`.

- [ ] **Step 1: Write the failing tests** in `backend/tests/test_brim_classifier.py` (pure; no DB):

```python
from backend.app.knowledge.brim_classifier import classify_chunks, normalise_filename, CATEGORY_IDS

SOM = "The provider contract is created from the solution quotation and distributed through order distribution infrastructure."
CC = "Convergent Charging rates usage with the charge plan; the chargeable item is passed on after rating logic."
CI = "Convergent Invoicing groups billable items into a billing document during the billing process."
FICA = "In contract accounts receivable and payable the dunning procedure works on open items of the contract account."
INTEG = CC + " " + CI  # two modules, comparable strength

def test_category_order():
    assert CATEGORY_IDS == ("som", "cc", "ci", "fica", "cm", "rar", "cross_module", "unclassified")

def test_no_chunks_is_not_chunked():
    r = classify_chunks([], "x.pdf")
    assert (r.category, r.reason, r.confidence) == ("unclassified", "not_chunked", 0.0)

def test_single_module_document():
    r = classify_chunks([SOM] * 8 + ["Intro page."] * 2, "som_guide.pdf")
    assert r.category == "som" and r.reason == "classified" and r.confidence >= 0.6

def test_abbreviations_alone_never_classify():
    text = "CI CI CI CC CC RAR RAR ODI FI-CA FICA SOM CM BIT CIT POB SSP RAI CDR"
    assert classify_chunks([text] * 10, "notes.pdf").category == "unclassified"

def test_cloud_integration_manual_is_not_ci():
    ci_cloud = ("SAP Cloud Integration (CI) iFlow design: configure the integration flow, CPI adapters, "
                "message mapping and the CI tenant. CI monitoring shows message processing logs.")
    r = classify_chunks([ci_cloud] * 20, "SAP CI1.pdf")
    assert r.category == "unclassified" and r.reason == "weak_evidence"

def test_integration_document_is_cross_module():
    assert classify_chunks([INTEG] * 6 + [CC] * 2 + [CI] * 2, "flow.pdf").category == "cross_module"

def test_brim_overview_goes_to_cross_module():
    overview = "SAP Billing and Revenue Innovation Management (SAP BRIM) covers the end-to-end order-to-cash process for subscriptions."
    assert classify_chunks([overview] * 10, "overview.pdf").category == "cross_module"

def test_filename_prior_survives_upload_rename():
    weak = "This chapter describes the configuration steps."
    r = classify_chunks([weak, CC], "SAP_CC_3fa9c1.pdf")  # prior 'SAP CC.pdf' after upload rewrite + clash suffix
    assert r.category == "cc"

def test_normalise_filename_strips_upload_rewrites():
    assert normalise_filename("SAP Revenue Recognition (RAR) Processing Flow, Exemptions, Reversals & System Integration.pdf") \
        == normalise_filename("SAP Revenue Recognition _RAR_ Processing Flow_ Exemptions_ Reversals _ System Integration_a1b2c3.pdf")

def test_secondary_modules_listed():
    r = classify_chunks([SOM] * 7 + [CC] * 2 + ["x"], "som.pdf")
    assert r.category == "som" and "CC" in r.secondary_modules
```

- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest backend/tests/test_brim_classifier.py -q`. Expected: it fails with ImportError.

- [ ] **Step 3: Implement `backend/app/knowledge/brim_classifier.py`** following spec §5.2 exactly, with these pinned values:
  - **Strong-match threshold:** weight ≥ 2.0.
  - **Abbreviation test:** `re.sub(r"[\s\-]", "", match).isalpha() and len(...) <= 4`.
  - **Module counted:** at least one strong match and a total score ≥ 2.0. The total uses the same diminishing-returns formula as `score_chunk_modules`: `weight * (1 + 0.3 * min(n - 1, 4))`.
  - **Integration:** two or more modules counted, each ≥ 0.6 × the top score.
  - **Decision thresholds:** evidence < 0.15 → weak; top ≥ 0.45 and ≥ 1.5 × second → that module; integration ≥ 0.25, or two or more modules ≥ 0.20, or (general ≥ 0.25 and top < 0.45) → `cross_module`.
  - **Secondary modules:** share ≥ 0.10, excluding the chosen one.
  - **Confidence:** for a module, its share; for `cross_module`, `min(1.0, integration + top two module shares)`; for `unclassified`, 0.0.
  - **`normalise_filename`:** lower-case; drop the extension; strip a trailing `_[0-9a-f]{6}`; replace every run of non-alphanumerics with one space; strip.
  - **Priors:** build a normalised-name dict from `DOCUMENT_MODULE_PRIORS` once. A prior adds one strong match for its module on every chunk.
  - **BRIM-generic patterns** (module-level constant `GENERIC_BRIM_PATTERNS`, case-insensitive):
    - `billing\s+and\s+revenue\s+innovation\s+management`
    - `\bsap\s+brim\b`
    - `end[-\s]to[-\s]end\s+brim`
    - `order[-\s]to[-\s]cash`
  - **Confidence check:** `test_single_module_document` expects ≥ 0.6 at 8/10 single-module chunks, which matches the formula.

- [ ] **Step 4: Run** the same command. Expected: all pass. If `test_cloud_integration_manual_is_not_ci` fails, check whether a CI phrase pattern matched (e.g. "message processing" isn't one), and fix the abbreviation test, not the expectations.

- [ ] **Step 5:** no commit (owner rule).

---

### Task 2: Coverage topic checklist

**Files:**
- Create: `backend/app/knowledge/brim_coverage_topics.py`
- Test: `backend/tests/test_brim_coverage_topics.py`

**Interfaces:**
- Consumes: `CATEGORY_IDS` (Task 1).
- Produces:
  - `CHECKLIST_VERSION = "1"`.
  - `@dataclass(frozen=True) class Topic: id: str; label: str; patterns: tuple[re.Pattern, ...]; min_chunks: int = 3`.
  - `CHECKLIST: dict[str, tuple[Topic, ...]]`, keyed by every category except `unclassified`.
  - `count_topic_hits(chunk_texts: Sequence[str]) -> dict[str, int]`. It counts the chunks matching each topic (a chunk counts at most once per topic) and omits zero counts.
  - `topic_status(hits: int, min_chunks: int) -> Literal["covered", "thin", "missing"]`.

- [ ] **Step 1: Write the failing tests:**

```python
from backend.app.knowledge.brim_coverage_topics import CHECKLIST, count_topic_hits, topic_status
from backend.app.knowledge.brim_classifier import CATEGORY_IDS

def test_every_category_but_unclassified_has_8_to_15_topics():
    assert set(CHECKLIST) == set(CATEGORY_IDS) - {"unclassified"}
    assert all(8 <= len(topics) <= 15 for topics in CHECKLIST.values())

def test_topic_ids_unique_and_prefixed():
    ids = [t.id for cat, ts in CHECKLIST.items() for t in ts]
    assert len(ids) == len(set(ids))
    assert all(t.id.startswith(f"{cat}.") for cat, ts in CHECKLIST.items() for t in ts)

def test_no_topic_matches_a_bare_abbreviation():
    for abbr in ["CI", "CC", "CM", "SOM", "RAR", "ODI", "BIT", "CIT", "FICA", "FI-CA", "POB", "SSP", "RAI", "CDR"]:
        assert count_topic_hits([f"See {abbr} for details."]) == {}, abbr

def test_hits_count_chunks_not_occurrences():
    hits = count_topic_hits(["dunning dunning dunning procedure", "dunning level 2", "nothing here"])
    assert hits["fica.dunning"] == 2

def test_topic_status_thresholds():
    assert [topic_status(n, 3) for n in (0, 1, 2, 3, 9)] == ["missing", "thin", "thin", "covered", "covered"]

def test_cross_module_has_handoff_topics():
    ids = {t.id for t in CHECKLIST["cross_module"]}
    assert {"cross_module.som_cc_replication", "cross_module.cc_ci_chargeable_items",
            "cross_module.ci_fica_posting", "cross_module.rar_integration", "cross_module.cm_cc_events"} <= ids
```

- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest backend/tests/test_brim_coverage_topics.py -q`. Expected: it fails with ImportError.

- [ ] **Step 3: Write the checklist** (8–15 topics per category) from the strong phrases in `MODULE_RULES`, `corpus/target_identifiers_verification.md` and `KNOWLEDGE_GAP_REPORT.md`, using the spec §5.3 examples.
  - The FI-CA topic id for dunning must be `fica.dunning`.
  - The five Cross-Module ids above are required.
  - Patterns are phrase or identifier regexes only, never a bare ≤ 4-letter abbreviation.
  - Topic labels are short human phrases, e.g. "Provider contract", "Dunning".

- [ ] **Step 4: Run** the tests. Expected: they pass.

- [ ] **Step 5:** no commit (owner rule).

---

### Task 3: Migration 0020 and model

**Files:**
- Create: `backend/migrations/versions/0020_document_categories.py`, `backend/app/models/document_category.py`
- Modify: `backend/app/models/__init__.py` (import and add `DocumentCategory` to `__all__`)
- Test: `backend/tests/test_document_categories_migration.py`

**Interfaces:**
- Produces: the ORM `DocumentCategory`, `__tablename__ = "document_categories"`. Its columns are exactly those in spec §5.4:
  - `document_id` is a PK with FK `documents.id` `ondelete="CASCADE"`;
  - `category` is indexed;
  - `module_shares` and `topic_hits` are `Text` holding JSON;
  - `confidence` is `Float`, default 0;
  - `classified_at` and `updated_at` are `DateTime` (timezone-naive, UTC, as in `Document`).

- [ ] **Step 1: Write the failing tests.** Copy the offline SQLite pattern from `backend/tests/test_document_release_migration_ingest.py:1-45`:
  - `test_revision_ids`: `revision == "0020_document_categories"`, `down_revision == "0019_chunk_embedding_profiles"`.
  - `test_upgrade_creates_table_with_columns`: the column set equals the spec §5.4 names.
  - `test_upgrade_is_idempotent`: upgrade twice, no error. Guard with `inspector.has_table`, like 0019.
  - `test_upgrade_skips_without_documents_table`.
  - `test_downgrade_drops_table`.

- [ ] **Step 2: Run** `.venv\Scripts\python -m pytest backend/tests/test_document_categories_migration.py -q`. Expected: FAIL (file missing).

- [ ] **Step 3: Implement** the migration (create the table and the index `ix_document_categories_category`; downgrade drops both) and the model.

- [ ] **Step 4: Run** the tests, then apply the migration to the throwaway DB only:
  `$env:DATABASE_URL=<throwaway URL>; .venv\Scripts\python -c "from backend.app.database import run_migrations; run_migrations()"`.
  Expected: the tests pass, and `\d document_categories` exists in `sap_brim_redesign_test`.

- [ ] **Step 5:** no commit (owner rule).

---

### Task 4: Classification service

**Files:**
- Create: `backend/app/services/knowledge_classification_service.py`
- Test: `backend/tests/test_knowledge_classification_service.py` (PostgreSQL via `TEST_DATABASE_URL`, see Global Constraints)

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces, as module-level functions:
  - `classify_document(db: Session, document_id: str) -> DocumentCategory`
  - `classify_all(db: Session) -> dict` with keys `classified`, `unclassified`, `failed`, `duration_ms`
  - `ensure_rows(db: Session) -> int` (the number of rows created or refreshed)
  - `set_category(db: Session, document_id: str, category: str | None, principal: Any, request: Any = None) -> DocumentCategory`
  - `summary(db: Session) -> dict`
  - `folder(db: Session, category: str) -> dict`

  The shapes of `summary` and `folder` are exactly the GET responses in spec §5.6. Topic entries carry `{id, label, chunks, status, min_chunks}`. `coverage` carries `{percent, covered, thin, missing, total, stale}`; `percent` is an int, rounded.

  Raises `KeyError` for an unknown document or category, and `ValueError` for an invalid category.

- [ ] **Step 1: Write the failing tests.** Each test makes its own `Document` rows (unique filename `pytest-brim-<uuid>.pdf`, `status="completed"`) and `DocumentChunk` rows, then deletes them at teardown. The chunk construction follows `backend/tests/test_audit_access.py:51-54`, with `embedding=[0.0] * (settings.EMBEDDING_DIM - 1) + [1.0]`.
  - `test_classify_document_files_som_and_stores_evidence`: row `category == "som"`, `source == "auto"`, `chunk_count == 10`, `topic_hits` JSON includes a `som.` key, and both versions are set.
  - `test_document_without_chunks_is_not_chunked`.
  - `test_manual_move_survives_reclassification`:
    - `set_category(..., "cc", principal=admin_user)`, then `classify_document`;
    - the row has `category == "cc"`, `source == "manual"`, `auto_category == "som"`, and `moved_by == admin_user.id`.
  - `test_reset_returns_to_auto`: `set_category(..., None, ...)` → `category == auto_category`, `source == "auto"`.
  - `test_manual_move_shows_unclassified_without_chunks`: after the chunks are deleted, `folder(db, "unclassified")` lists the document with reason `not_chunked`; the row keeps `source == "manual"`.
  - `test_stale_row_is_reclassified_by_ensure_rows`: change the stored `chunk_count` to 99 → `ensure_rows` refreshes it to the live count.
  - `test_noop_move_records_no_audit`: count `AuditEvent` rows with `action == "document_category_changed"` before and after a same-category move; they are equal.
  - `test_classify_reads_only_chunk_text`: monkeypatch `Session.query` via a spy, or assert using SQLAlchemy `before_cursor_execute` that no executed SELECT on `document_chunks` contains `embedding`.
  - `test_summary_counts_and_coverage`:
    - `summary(db)["categories"]` has 8 entries, in order;
    - the `som` entry's `documents` ≥ 1 and `chunks` ≥ 10;
    - `unclassified` has `coverage is None`;
    - a non-completed document's hits are not counted.
  - `test_invalid_category_raises`: `set_category(..., "xyz", ...)` raises `ValueError`.

- [ ] **Step 2: Run** `$env:TEST_DATABASE_URL=<throwaway>; .venv\Scripts\python -m pytest backend/tests/test_knowledge_classification_service.py -q`. Expected: it fails with ImportError.

- [ ] **Step 3: Implement.**
  - **Reading chunks:** `db.query(DocumentChunk.chunk_text).filter(...).order_by(DocumentChunk.chunk_index).yield_per(500)`.
  - **Upsert:** use `db.merge`, or get-then-update.
  - **Audit:** `audit_log.record("document_category_changed", principal=principal, request=request, target=document_id, details={"from": old, "to": new})`, only when the effective category changes.
  - **Live-data rule** (spec §5.3): stored hits count only when the document's status is `completed`, the stored `chunk_count` equals the live count (one grouped count query), and both versions are current. `ensure_rows` creates missing rows and reclassifies the rows that fail this rule.
  - **`summary` and `folder`** call `ensure_rows` first.
  - **Figures:** pages and size come from `Document.page_count` and `file_size_bytes`; chunks are live counts.
  - **Overall coverage** = the mean of the 7 category percents (int).

- [ ] **Step 4: Run** the tests. Expected: all pass. Also run the existing `backend/tests/test_audit_access.py` against the same URL; it should pass as before.

- [ ] **Step 5:** no commit (owner rule).

---

### Task 5: Guarded hook in document processing

**Files:**
- Modify: `backend/app/services/document_processing_service.py`. Add a module-level `_classify_quietly(db, document_id: str) -> None`. Call it right after the Step 8 success commit (around line 698), and at the end of the `except` cleanup after `db.commit()` (around line 726).
- Test: `backend/tests/test_brim_processing_hook.py`

**Interfaces:**
- Consumes: `knowledge_classification_service.classify_document` (Task 4).
- Produces: `_classify_quietly`. It never raises: on any exception it calls `db.rollback()` and logs `logger.warning("document_ref=%s classification failed (%s)", document_id[:8], type(err).__name__)`.

- [ ] **Step 1: Write the failing tests:**
  - `test_classify_quietly_swallows_errors`: monkeypatch `classify_document` to raise `RuntimeError`, pass a `MagicMock` db, and assert that nothing is raised and `db.rollback.called`.
  - `test_processing_files_document_and_survives_classifier_error`:
    - follow the end-to-end pattern in `backend/tests/test_document_processing_concurrency.py`, with one small `.txt` document mentioning "provider contract … solution quotation" and embeddings stubbed as there;
    - after processing, the document has `status == "completed"` and a `document_categories` row with `category == "som"`;
    - repeat with `classify_document` monkeypatched to raise: still `completed`.

- [ ] **Step 2: Run** them. Expected: FAIL.

- [ ] **Step 3: Implement** the helper and the two call sites. Make no other change to the pipeline.

- [ ] **Step 4: Run** the new tests plus `backend/tests/test_document_processing_concurrency.py`. Expected: all pass.

- [ ] **Step 5:** no commit (owner rule).

---

### Task 6: Admin API

**Files:**
- Create: `backend/app/api/knowledge_categories.py` (`router = APIRouter(prefix="/knowledge/brim", tags=["BRIM Knowledge"])`)
- Modify: `backend/app/main.py`. Import it and add `app.include_router(knowledge_categories_router, prefix=settings.API_V1_STR)` after `documents_router`.
- Test: `backend/tests/test_knowledge_categories_api.py` (TestClient; PostgreSQL)

**Interfaces:**
- Consumes: Task 4 functions. The auth dependency is `authenticate_document_operator` from `backend.app.api.documents`.
- Produces the four endpoints in spec §5.6. Pydantic body `CategoryMove(category: Optional[Literal[*CATEGORY_IDS]])`; an invalid value gives 422 automatically.
  - **Reclassify:** a module-level `threading.Lock`. Use `acquire(blocking=False)`; if it fails → 409 "Reclassification already running". If `document_processing_service.get_progress_status()["is_processing"]` → 409 "Document processing is running".
  - **Errors:** `KeyError` → 404.

- [ ] **Step 1: Write the failing tests:**
  - `test_requires_super_admin`: no token → 403, and a regular user's token → 403, on all four endpoints. Make the user the way `backend/tests/test_admin_portal_security.py` does.
  - `test_categories_shape`: the admin gets 8 categories in order, each with `id, name, documents, pages, chunks, size_bytes, coverage`, plus `totals`.
  - `test_unknown_folder_404` (`/knowledge/brim/categories/xyz`).
  - `test_empty_folder_returns_topics_all_missing`: on a fresh `rar` folder (skip if the test DB has RAR documents), `topics` is non-empty, every status is `missing`, and `coverage.percent == 0`.
  - `test_move_invalid_category_422`, `test_move_unknown_document_404`, `test_move_and_reset_roundtrip`.
  - `test_reclassify_409_while_processing`: monkeypatch `get_progress_status` to return `{"is_processing": True}`.

- [ ] **Step 2: Run** them. Expected: FAIL (404 for the routes).

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run** the new tests plus `backend/tests/test_admin_portal_security.py`. Expected: all pass.

- [ ] **Step 5:** no commit (owner rule).

---

### Task 7: Read-only validation on the owner's library

**Files:**
- Create: `backend/scripts/brim_classification_report.py`
- Output: `docs/superpowers/specs/2026-11-24-brim-knowledge-folders/classification-report.md`

**Interfaces:**
- Consumes: `classify_chunks` and `count_topic_hits` (Tasks 1–2). No ORM writes.

- [ ] **Step 1: Write the script.**
  - It takes `--database-url`. It opens one connection and runs `SET TRANSACTION READ ONLY` first, then only `SELECT`s `documents(id, filename, status)` and `document_chunks(document_id, chunk_text)` ordered by `chunk_index`.
  - It writes a Markdown table (filename, status, chunks, category, confidence, top shares) plus per-category coverage, using the same rules as `summary()`.
  - It never imports `backend.app.database` (that would bind the app engine).

- [ ] **Step 2: Run it** against `sap_brim_dev`. Build the URL from `.env`, without printing it.
  - Expected checks, written at the top of the report as PASS/FAIL:
    - `SAP CI1–CI4.pdf` → `unclassified`;
    - every document named in `DOCUMENT_MODULE_PRIORS` that is present lands in its prior's category;
    - no category is above 60% of all chunked documents.
  - On FAIL: tune only the §5.2 thresholds or the abbreviation rule, bump `CLASSIFIER_VERSION`, re-run Task 1 tests, and re-run the script.

- [ ] **Step 3:** Confirm `sap_brim_dev` is unchanged: `SELECT count(*) FROM document_categories` must fail with "relation does not exist", because no migration was run there.

- [ ] **Step 4:** no commit (owner rule).

---

### Task 8: Frontend API client, navigation and routes

**Files:**
- Modify: `frontend/src/services/api.ts`
  - Add `adminKnowledgeRequest`, modelled on `adminSecurityRequest` (line 923). Base `${API_BASE_URL}/knowledge/brim`; fallback error "Could not load BRIM knowledge."
  - Add types `BrimCategoryId`, `BrimCoverage`, `BrimCategorySummary`, `BrimSummary`, `BrimTopic`, `BrimFolderDocument`, `BrimFolder`, matching spec §5.6.
  - Add `apiBrimCategories()`, `apiBrimFolder(id)`, `apiMoveDocumentCategory(documentId, category | null)`, `apiReclassifyBrim()`.
- Modify: `frontend/src/components/admin/shell/adminNav.ts`
  - Add `'brim'` to `AdminPageId`.
  - First item of the `knowledge` group: `{ id: 'brim', label: 'BRIM', to: '/admin/brim', icon: Folder }`.
  - `findAdminPage`: an exact match, else the item whose `to` is a path prefix followed by `/` (only `/admin/brim/...` today).
- Modify: `frontend/src/components/admin/shell/AdminSidebar.tsx`. Pass `end={item.id !== 'brim'}` to the `NavLink`.
- Modify: `frontend/src/pages/admin/adminRoutes.tsx`. Add `brim: <AdminBrimPage />` to `ADMIN_PAGE_ELEMENTS`, and an extra child route `brim/:category` → `<AdminBrimFolderPage />`. Task 9 creates the pages; until then, create them as files exporting a component that renders the standard loading state.
- Modify: `frontend/src/pages/DocumentManagementPage.tsx`. Call `notifyAdminDataChanged()` where a processing run completes (the SSE / status handler that sees `is_processing` go false).
- Test: `frontend/src/components/admin/shell/adminNav.test.ts`, `frontend/src/pages/admin/AdminLayout.test.tsx`, `frontend/src/services/apiBase.test.ts`

- [ ] **Step 1: Write the failing tests:**
  - adminNav: `findAdminPage('/admin/brim/ci')?.id === 'brim'`; `groupForPath('/admin/brim') === 'knowledge'`; the `knowledge` group's first item is `brim`.
  - AdminLayout: `render('/admin/brim/ci')` → `currentLinks(html)` equals `['/admin/brim']`; the sidebar contains `BRIM`.
  - apiBase: `apiBrimFolder('fica')` requests `/api/knowledge/brim/categories/fica`; `apiMoveDocumentCategory('d1', null)` sends a PATCH with body `{"category":null}`.

- [ ] **Step 2: Run** `cd frontend; npx vitest run src/components/admin src/pages/admin src/services`. Expected: FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run** the same command, plus `npx tsc -b --noEmit`. Expected: they pass, and tsc is clean.

- [ ] **Step 5:** no commit (owner rule).

---

### Task 9: BRIM pages

**Files:**
- Create:
  - `frontend/src/pages/admin/AdminBrimPage.tsx`
  - `frontend/src/pages/admin/AdminBrimFolderPage.tsx`
  - `frontend/src/components/admin/brim/BrimCoverageBar.tsx`
  - `frontend/src/components/admin/brim/brimFormat.ts` (`formatBytes(n)`, `confidenceLabel(c): 'High' | 'Medium' | 'Low'` with cut-offs 0.6 and 0.35, `sortTopicsForReview(topics)` ordering missing, then thin, then covered)
- Modify: `frontend/src/components/admin/shell/admin-shell.css` (new `.adm-folder-*`, `.adm-coverage-*` rules, scoped under `.adm-shell`, with dark variants)
- Test: `frontend/src/pages/admin/AdminBrim.test.tsx`, `frontend/src/components/admin/brim/brimFormat.test.ts`

**Interfaces:**
- Consumes: Task 8 API functions and types; `AdminCardHeader`, `AdminTile`, `onAdminDataChanged`.
- Produces: the page components named above.

- [ ] **Step 1: Write the failing tests.** Use static markup with an injected initial state: the pages take an optional `initial?: BrimSummary | BrimFolder` prop used only by tests, otherwise they fetch.
  - brimFormat: `formatBytes(0) === '0 B'`, `formatBytes(1536) === '1.5 KB'`, `formatBytes(5 * 1024 ** 2) === '5.0 MB'`; `confidenceLabel(0.6) === 'High'`, `confidenceLabel(0.35) === 'Medium'`, `confidenceLabel(0.34) === 'Low'`; `sortTopicsForReview` puts `missing` first.
  - AdminBrimPage:
    - renders 8 folder links with hrefs `/admin/brim/<id>`, in order, with names exactly as in Global Constraints;
    - a coverage row shows "72% covered · 4 topics to cover" for `{percent: 72, missing: 3, thin: 1}`;
    - Unclassified shows "N need review";
    - the stale banner text "Checklist changed — reclassify to update" appears when any coverage is `stale`;
    - the loading state shows `adm-skeleton`; the error state shows the message with a Retry button.
  - AdminBrimFolderPage:
    - a breadcrumb link to `/admin/brim`;
    - "Still to cover" lists the missing topics before the thin ones;
    - a document row shows a "Moved" badge when `source === 'manual'`, plus a "Reset to automatic" option;
    - an Unclassified `not_chunked` row links to `/admin/documents`;
    - **renders an empty folder with its full checklist:** no documents, so the empty text "No documents in this folder yet." appears and every topic is listed as Missing.

- [ ] **Step 2: Run** `cd frontend; npx vitest run src/pages/admin src/components/admin/brim`. Expected: FAIL.

- [ ] **Step 3: Implement** to spec §5.7.
  - **Move action:** a native `<select>` (`adm-select` styled 28px) inside the row. On change, call `apiMoveDocumentCategory`, then `notifyAdminDataChanged()`, then reload.
  - **Reclassify all:** an inline confirm ("Reclassify all documents? This can take a minute.") with Confirm and Cancel, then a result line "Filed N documents · M unclassified · K failed".
  - **Reloads** on focus and on `onAdminDataChanged`.

- [ ] **Step 4: Run** the tests, then the full `npx vitest run src`, `npx tsc -b --noEmit`, `npx vite build`, and `npx oxlint` on the changed files. Expected: all pass; no new oxlint warnings in the changed files.

- [ ] **Step 5:** no commit (owner rule).

---

### Task 10: Browser verification, report and handover

**Files:**
- Modify: the scratchpad `e2e/admin-redesign.mjs`. Add a BRIM section, or create a sibling `e2e/brim.mjs` that reuses its sign-in helpers.
- Create: `docs/superpowers/specs/2026-11-24-brim-knowledge-folders/REPORT.md` and `screenshots/`
- Modify:
  - `docs/engineering-memory/NEXT_SESSION.md`, `CHANGELOG_ENGINEERING.md`, `IMPLEMENTATION_MAP.md`;
  - the Super Admin redesign rollback patch, or add a new `brim.patch` covering only this feature's files: new files via `git diff --no-index /dev/null <file>`, modified files via `git diff -- <file>`; verify with `git apply -R --check`.

- [ ] **Step 1:** Check that C: has more than 2 GB free. Start the throwaway stack (scratchpad `redesign-test/start-test-stack.ps1`). Its `AUTO_MIGRATE` applies 0020.

- [ ] **Step 2: Browser checks** (Edge, light and dark; 1440, 1024 and 390 wide). Each is a PASS line:
  - BRIM is under Knowledge & AI, with the single highlight on `/admin/brim` and `/admin/brim/som`.
  - 8 folders in order; the figures equal `GET /api/knowledge/brim/categories`.
  - **Automatic filing:** upload a small `.txt` about SOM provider contracts via the Documents page, then process it. Without any BRIM action, it appears in the SOM folder.
  - Move it to CC: it shows "Moved"; reset it: back in SOM.
  - Reclassify all works, and shows 409 text while processing runs.
  - An empty folder shows the empty state and the full checklist.
  - No horizontal scroll at 390; zero console errors.

- [ ] **Step 3: Write the report.**
  - Write REPORT.md: what was built, verification results (separating pre-existing from new failures), the Task 7 classification report summary, screenshots, rollback.
  - Update the engineering memory files.
  - Stop the test servers and confirm :8000 still returns 200.

- [ ] **Step 4:** no commit (owner rule).
