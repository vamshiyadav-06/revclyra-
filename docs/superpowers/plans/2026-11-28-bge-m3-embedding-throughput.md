# BGE-M3 Embedding Throughput Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cut BGE-M3 ingestion time on CPU-only hosts while keeping today's vectors and retrieval behaviour identical. Make embedding incremental, checkpointed, cached and observable. Add INT8 only as an approval-gated, separate profile.

**Architecture:**
- The `bge_m3` profile gets a second runtime: ONNX Runtime FP32 on the official BAAI export at the same pinned revision. It produces the same vectors (cosine 1.0000), so the profile key, version and preprocessing stay unchanged.
- Profile vectors move from `_promote` into each segment's checkpointed transaction through a staged sidecar table.
- A content-hash lookup reuses compatible vectors.
- Per-task embedding seconds and cache hits feed a throughput figure and a page-based ETA.

**Tech Stack:** FastAPI, SQLAlchemy, Alembic, PostgreSQL + pgvector, sentence-transformers/torch (existing), onnxruntime ≥ 1.24 (already in `backend/requirements.txt`), transformers tokenizers, React 18 + TypeScript + vitest.

**Spec:** `docs/superpowers/specs/2026-11-28-embedding-throughput-benchmark.md`. Read it first; its "Decisions" section is binding. Benchmark scripts and raw results: `docs/superpowers/specs/2026-11-28-embedding-benchmark-artifacts/`.

## Global Constraints

- **Repo rules:**
  - Never commit, push, deploy, `git reset`, `git checkout --` or stash. Every task ends "no commit (owner rule)".
  - Work in an isolated git worktree (superpowers:using-git-worktrees). The owner's dev backend (:8000) runs from the main working tree; `AUTO_MIGRATE=true` and reload apply new migrations and code to the owner's data.
- **Do not change** any of:
  - `RAG_DENSE_EMBEDDING_PROFILE`, `.env`, or any stored vector;
  - `document_service.chunk_page_text` / `annotate_sections`, the extractors, `_chunk_pages`.
- **`bge_m3` metadata is frozen**, so every existing row stays compatible: model `BAAI/bge-m3`, revision `5617a9f61b028005a4858fdac845db406aefb181`, version `"1"`, dimensions 1024, preprocessing string exactly as in `embedding_profiles.py`.
- **Pinned ONNX files** (repo `BAAI/bge-m3`, same revision; SHA-256 must match before use):
  - `onnx/model.onnx`: `f84251230831afb359ab26d9fd37d5936d4d9bb5d1d5410e66442f630f24435b`
  - `onnx/model.onnx_data`: `1eebfb28493f67bba03ce0ef64bfdc7fc5a3bd9d7493f818bb1d78cd798416b4`
  - `onnx/tokenizer.json`: `6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790`
  - `onnx/sentencepiece.bpe.model`: `cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865`
  - plus the small `config.json`, `tokenizer_config.json` and `special_tokens_map.json` from the same folder.
- **No new runtime dependency.** `onnx` is only for the offline INT8 build (Task 6), never imported by the app.
- **Logging:** never log chunk text, file names or vectors. Use `privacy_fingerprint` as `executor.py` does.
- **Defaults keep today's behaviour:**
  - `EMBEDDING_PROFILE_RUNTIME` defaults to `"torch"`; the owner flips it to `"onnx"` after Task 2 verification.
  - `EMBEDDING_THREADS` defaults to `0`, meaning `os.cpu_count()`.
- **Schema work:** before applying migration `0022`, the owner must stop the :8000 backend or set `AUTO_MIGRATE=false` (KNOWN_ISSUES, 2026-11-01). Tests use the `_test` database from `backend/tests/conftest.py`.
- **After each task:** add focused tests; run them plus the touched suites; run `git diff --check`; update `docs/engineering-memory/NEXT_SESSION.md` and `CHANGELOG_ENGINEERING.md`. Record only completed passing runs as passed.

## Review Focus

1. **A crash or pause between a segment's chunk commit and its profile vectors** must never leave staged chunks without vectors that promotion then skips. Expected: they commit in one transaction, and promotion fills any gap. Tests: Task 3 `test_resume_does_not_reembed_finished_segments` and `test_promote_fills_profile_vectors_missing_from_older_staged_rows`.
2. **Profile changed while a task is paused or in flight** (env edit + restart). Expected: staged vectors of another key or provenance are never promoted as the active profile. Test: Task 3 `test_staged_vectors_from_another_profile_are_not_promoted`.
3. **Cache reuse across provenance or documents.** Expected: only a vector with identical text hash and identical model, revision, version and preprocessing is reused; chunk metadata and access groups always come from the new document. Test: Task 4 `test_cache_ignores_rows_with_other_provenance` and `test_reused_vector_keeps_the_new_documents_metadata`.
4. **`EMBEDDING_PROFILE_RUNTIME=onnx` with missing or corrupt ONNX files.** Expected: warn once, use torch (same vectors), never fail ingestion or chat. Test: Task 2 `test_onnx_runtime_falls_back_to_torch_when_files_fail_verification`.
5. **Chunks longer than the model window or whitespace-only text** in the ONNX path. Expected: truncation at the profile `max_length` (8192), and an empty string encoded like torch encodes it. Tests: Task 2 `test_encoder_truncates_at_profile_max_length` and the parity test's empty and long inputs.

---

### Task 0: Finish the benchmark on a quiet machine (owner action + measurement, no code)

**Files:** none in the app. Scripts in `docs/superpowers/specs/2026-11-28-embedding-benchmark-artifacts/`, run from a scratch copy beside `models/` and `vectors/`.

- [ ] **Step 1:** Ask the owner to stop the :8000 backend or pause ingestion. Confirm that no `uvicorn` process holds BGE-M3 and at least 6 GB is free.
- [ ] **Step 2:** Run the interleaved head-to-head (`st_m3 4 8` vs `ort_m3_fp32 8 8` vs `ort_m3_int8 8 8`, two repeats, 256 chunks). Record the median ms/chunk of each in the spec's speed table, replacing the 1,136–1,461 range.
- [ ] **Step 3:** Run `concurrency_bench.py`. If layout B or C beats A by ≥ 10% aggregate chunks/s, report it to the owner before Task 2. Otherwise Decision 6 stands.
- [ ] **Step 4:** Build `bge-m3-int8-p1` and `bge-m3-int8-p2` with `quantize_partial.py`, then screen each with `screen.py`.
  - For the best one, embed the full corpus (`embed_bench.py full`, after adding the variant) and run `analyze.py`.
  - **INT8 gate**, every condition required on the full 2,135-chunk corpus:
    - top-1 same ≥ 0.90;
    - overlap@10 ≥ 0.95;
    - chunk cosine min ≥ 0.995;
    - Δhit@10 and Δmodule p@5 95% CI lower bounds ≥ −0.02;
    - speed ≥ 2.5× the PyTorch 4-thread baseline from Step 2.
- [ ] **Step 5:** Write the Step 2–4 results into the spec. Task 6 runs only if a variant passed the gate **and** the owner approves in writing.

### Task 1: Offline embedding benchmark runner in the repo

**Files:**
- Create: `backend/evaluation/embedding_runtime_benchmark.py` (port of the artifact `embed_bench.py`, `analyze.py` and `build_corpus.py`; no DB access)
- Test: `backend/tests/test_embedding_runtime_benchmark.py`

**Interfaces:**
- Produces:
  - `ranking_fidelity(ref_q, ref_c, cand_q, cand_c, k=10) -> dict` with keys `chunk_cos_mean`, `chunk_cos_min`, `query_cos_mean`, `top1_same`, `overlap_at_5`, `overlap_at_10`;
  - `identifier_hits(top_idx, texts_cf, queries, k) -> list[bool]`;
  - `paired_bootstrap_ci(a, b, n=4000, seed=7) -> tuple[float, float]`;
  - CLI `python -m backend.evaluation.embedding_runtime_benchmark {corpus,embed,analyze}`.

- [ ] **Step 1: Write failing tests**, all on tiny synthetic numpy arrays:
  - `test_identical_vectors_have_perfect_fidelity`: `top1_same == 1.0`, `overlap_at_10 == 1.0`, `chunk_cos_min == pytest.approx(1.0)`.
  - `test_swapped_top_result_lowers_top1_but_not_overlap`.
  - `test_identifier_hit_requires_all_identifiers_in_top_k_text`: query identifiers `["fkkbix_bit_mon", "fpc1"]`; only one appears in the top-5 text, so the result is `False`.
  - `test_bootstrap_ci_of_identical_samples_is_zero`.
- [ ] **Step 2:** Run `pytest backend/tests/test_embedding_runtime_benchmark.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement by porting the artifact scripts. The corpus document list and seeds (sample seed 1234, screen seed 99) are copied verbatim.
- [ ] **Step 4:** Run the tests. Expected: PASS. Update the memory files. No commit (owner rule).

### Task 2: ONNX Runtime FP32 runtime for the `bge_m3` profile + thread setting

**Files:**
- Create: `backend/app/services/onnx_embedder.py`, `backend/scripts/fetch_onnx_profile.py`
- Modify: `backend/app/services/embedding_profiles.py` (add `onnx_files: tuple[tuple[str, str], ...] = ()` of `(relative path, sha256)`, filled for `bge_m3` only); `backend/app/services/embedding_service.py` (`_get_profile_model`, `embed_profile_batch`); `backend/app/config.py`
- Test: `backend/tests/test_onnx_embedder.py`, `backend/tests/test_embedding_profiles.py`

**Interfaces:**
- Produces:
  - `class OnnxProfileEncoder(model_dir: Path, max_length: int, threads: int)` with `.encode(texts: list[str], batch_size: int) -> np.ndarray`. It returns float32, L2-normalized, CLS-pooled vectors from output 0 (`token_embeddings`), in input order. Batches are length-sorted internally.
  - `verify_onnx_files(profile: EmbeddingProfile, model_dir: Path) -> bool`.
  - Settings:
    - `EMBEDDING_PROFILE_RUNTIME: str` (`"torch"` | `"onnx"`, default `"torch"`);
    - `EMBEDDING_THREADS: int` (default 0, meaning `os.cpu_count()`);
    - `EMBEDDING_ONNX_DIR: Path` (default `<HF cache>/onnx-profiles/<profile key>`).
- `embed_profile_batch(...)` keeps its signature and return type. Callers (`embedding_storage`, `retrieval_service`, `executor`) are unchanged.

- [ ] **Step 1: Write failing unit tests** with a fake `InferenceSession` and a fake tokenizer, no model download:
  - `test_encoder_restores_input_order_after_length_sorting`: inputs `["a", "bbbb", "cc"]`; the fake returns the row index as a hidden state, so the output rows map back to the inputs.
  - `test_encoder_uses_cls_token_and_l2_normalizes`: the CLS row is `[3, 4, 0…]`, so the output is `[0.6, 0.8, 0…]`.
  - `test_encoder_truncates_at_profile_max_length`: the tokenizer is called with `truncation=True` and `max_length=8192`.
  - `test_encoder_passes_configured_threads`: `SessionOptions.intra_op_num_threads == 8` when `threads=8`.
  - `test_onnx_runtime_falls_back_to_torch_when_files_fail_verification`: with a bad checksum and `EMBEDDING_PROFILE_RUNTIME="onnx"`, the SentenceTransformer path is used and one warning is logged.
  - `test_onnx_runtime_keeps_bge_m3_sidecar_provenance`: `build_active_profile_rows` rows carry the unchanged `bge_m3` model, revision, version and preprocessing.
  - `test_torch_runtime_applies_configured_threads`: `torch.set_num_threads` is called with `os.cpu_count()` when `EMBEDDING_THREADS=0`.
- [ ] **Step 2:** Run `pytest backend/tests/test_onnx_embedder.py backend/tests/test_embedding_profiles.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement.
  - `onnx_embedder.py`:
    - tokenizer: `AutoTokenizer.from_pretrained(model_dir)`;
    - session: `ORT_ENABLE_ALL`, `inter_op_num_threads=1`, `CPUExecutionProvider`;
    - feed only the inputs the graph declares;
    - pool the CLS row and normalize, exactly as the artifact `ORTEncoder` does.
  - `embed_profile_batch`: on the ONNX runtime, prepend the query prefix (empty for `bge_m3`), encode with `batch_size`, then run the existing finite/norm/shape checks.
  - `fetch_onnx_profile.py --profile bge_m3`: `hf_hub_download` each pinned file at the pinned revision into `EMBEDDING_ONNX_DIR`, then verify the checksums. Exit non-zero on mismatch. Never logs tokens.
  - Keep the one-candidate-model eviction: only one BGE-M3 runtime may be resident (RSS: torch 2.26 GB, ONNX 2.75 GB).
- [ ] **Step 4: Parity test.** Add `test_onnx_matches_torch_bge_m3_vectors` to `test_onnx_embedder.py`, decorated `@pytest.mark.skipif(not verify_onnx_files(...), reason="pinned ONNX files not fetched")`.
  - Inputs: 12 fixed SAP BRIM sentences (one empty string, one about 3,000 words), each a document and a query.
  - Assert: min cosine vs SentenceTransformer ≥ 0.99999.
  - Run it after `python backend/scripts/fetch_onnx_profile.py --profile bge_m3`. Expected: PASS. If the files are absent, report SKIPPED, not passed.
- [ ] **Step 5: Benchmark gate.** Run Task 1's CLI `embed` + `analyze` for the ONNX FP32 runtime vs the stored `st_m3` vectors. Required:
  - chunk cosine min ≥ 0.99999, `overlap_at_10 == 1.0`;
  - ms/chunk ≤ 0.6 × the Task 0 torch baseline.
  - Record the numbers in the spec.
- [ ] **Step 6:** Run `pytest backend/tests/test_embedding_service.py backend/tests/test_embedding_profiles.py backend/tests/test_onnx_embedder.py backend/tests/test_ingestion_queue.py -q`. Expected: PASS. Update the memory files. No commit (owner rule).

### Task 3: Per-segment profile embedding with checkpointed staged vectors (migration 0022)

**Files:**
- Create: `backend/migrations/versions/0022_embedding_pipeline.py` (revision `"0022_embedding_pipeline"`, down_revision `"0021_ingestion_queue"`)
- Modify:
  - `backend/app/models/ingestion.py`: add `IngestionStagedChunkEmbedding`, plus columns on `IngestionStagedChunk` and `IngestionTask`;
  - `backend/app/models/chunk.py`: `content_sha256`;
  - `backend/app/ingestion/executor.py`: `_stage_chunks`, `_process_pdf`, `_process_whole`, `_promote`.
- Test: `backend/tests/test_ingestion_queue.py`, `backend/tests/test_ingestion_queue_migration.py`

**Interfaces:**
- Produces:
  - Table `ingestion_staged_chunk_embeddings` with columns:
    - `id` String(36) PK;
    - `staged_chunk_id` FK→`ingestion_staged_chunks.id`, `ON DELETE CASCADE`, indexed;
    - `task_id` FK→`ingestion_tasks.id`, `ON DELETE CASCADE`, indexed;
    - `embedding_key`, `model_name`, `model_revision`, `embedding_version`, `dimensions`, `preprocessing`, `embedding` Vector, with the same types and checks as `chunk_embeddings`;
    - `UNIQUE(staged_chunk_id, embedding_key)`.
  - `document_chunks.content_sha256` and `ingestion_staged_chunks.content_sha256`: String(64), nullable; indexed on `document_chunks`. Used by Task 4.
  - `ingestion_tasks.embed_seconds` Float not null, default 0, and `ingestion_tasks.cache_hits` Integer not null, default 0. Used by Tasks 4–5.
  - Model class `IngestionStagedChunkEmbedding`.

- [ ] **Step 0:** Read the NEXT_SESSION entry "Document chunking failure investigation (2026-11-28)". Seven large PDFs fail in their first segment with `PROCESSING_ERROR`, cause unconfirmed. Do not mask that failure, and do not change its error classification in this task.
- [ ] **Step 1: Write failing tests.** The `kb` fixture stays; for these tests, monkeypatch `RAG_DENSE_EMBEDDING_PROFILE="bge_m3"` and stub `embedding_service.embed_profile_batch` to return 1024-d unit vectors while counting texts.
  - `test_profile_vectors_are_staged_per_segment_and_promoted`: 6-page PDF, segment 2. The profile stub is called once per segment (3 calls) and never inside `_promote`. `chunk_embeddings` rows for the document equal `chunks_indexed`, all with key `bge_m3`.
  - `test_resume_does_not_reembed_finished_segments`: pause at the second checkpoint, then resume. Total texts sent to the profile stub equal the final chunk count.
  - `test_promote_fills_profile_vectors_missing_from_older_staged_rows`: staged rows inserted without sidecar rows (a task staged before 0022) get exactly their missing vectors at promotion.
  - `test_staged_vectors_from_another_profile_are_not_promoted`: sidecar rows with `embedding_key="bge_small_en_v1_5"` are ignored; `bge_m3` vectors are computed for those chunks.
  - In `test_ingestion_queue_migration.py`, `test_0022_adds_staged_vectors_and_progress_columns`: upgrade then downgrade succeed on the test DB, and the columns and table exist after upgrade.
- [ ] **Step 2:** Run `pytest backend/tests/test_ingestion_queue.py backend/tests/test_ingestion_queue_migration.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3:** Write the migration and models.
  - Downgrade drops exactly what upgrade added.
  - The content-hash backfill for existing rows lives in Task 4's migration step, not here.
- [ ] **Step 4:** Implement executor changes.
  - `_stage_chunks` assigns each staged row its UUID up front. When the active profile ≠ `minilm`, the same batch's texts go to `embed_profile_batch(profile_key, texts, query=False)` under `EMBED_LOCK`, adding one `IngestionStagedChunkEmbedding` per row with the active profile's provenance. Everything commits in the segment's existing `_commit`.
  - Before each segment's embedding, set and commit `task.stage = f"Embedding pages {first}-{last} of {total}"`. Whole-file tasks use `"Creating embeddings..."`, as today.
  - `_promote`:
    1. Find staged ids that lack a provenance-matching sidecar for the active profile, and embed only those.
    2. `INSERT INTO chunk_embeddings … SELECT` from the staged sidecar (`chunk_id = staged_chunk_id`), filtered by key and provenance.
    3. Keep both count verifications (chunks and profile rows == expected).
    4. Delete staged sidecar rows with the staged chunks.
- [ ] **Step 5:** Ask the owner to stop :8000 or set `AUTO_MIGRATE=false`. Run the Step 2 command. Expected: PASS. Then run the full ingestion test files plus `test_embedding_profiles.py`. Update the memory files. No commit (owner rule).

### Task 4: Content-hash vector reuse

**Files:**
- Create: `backend/app/services/embedding_cache.py`
- Modify:
  - `backend/migrations/versions/0022_embedding_pipeline.py` (only while 0022 has not been applied to any owner database; otherwise add `0023_content_hash_backfill` instead): backfill `document_chunks.content_sha256 = encode(sha256(convert_to(btrim(chunk_text, E' \t\n\r'), 'UTF8')), 'hex')`. A normalization mismatch with Python `str.strip()` can only cause a cache miss, never a wrong hit.
  - `backend/app/ingestion/executor.py`: `_stage_chunks`, plus `content_sha256` in the `_promote` column tuple.
  - `backend/app/ingestion/ingest.py`: set `content_sha256` on new `DocumentChunk` rows.
- Test: `backend/tests/test_embedding_cache.py`, `backend/tests/test_ingestion_queue.py`

**Interfaces:**
- Consumes: Task 3 columns and table.
- Produces:
  - `content_hash(text: str) -> str`: SHA-256 hex of `text.strip()` UTF-8, which is the string both encoders embed.
  - `cached_minilm_vectors(db, hashes: set[str]) -> dict[str, list[float]]`: from `document_chunks` where `embedding_model` / `embedding_version` equal `embedding_service`'s.
  - `cached_profile_vectors(db, hashes: set[str], profile: EmbeddingProfile) -> dict[str, list[float]]`: `chunk_embeddings` joined to `document_chunks`, where key, model, revision, version and preprocessing all equal the profile's.

- [ ] **Step 1: Write failing tests:**
  - `test_content_hash_ignores_surrounding_whitespace_only`.
  - `test_cache_ignores_rows_with_other_provenance`: a matching hash with a different revision returns `{}`.
  - `test_reprocessing_an_unchanged_document_embeds_nothing`: process, reprocess with force. On the second run both the `embed_batch` and profile stubs receive 0 texts, and `task.cache_hits == chunks_indexed`.
  - `test_duplicate_texts_in_one_batch_are_embedded_once`.
  - `test_reused_vector_keeps_the_new_documents_metadata`: the second document's chunk `metadata_json`, `document_id` and filename are its own.
  - `test_ingest_py_sets_content_sha256`.
- [ ] **Step 2:** Run `pytest backend/tests/test_embedding_cache.py backend/tests/test_ingestion_queue.py -q`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement.
  - `_stage_chunks` hashes each chunk and looks up both caches once per batch.
  - Only unique misses are embedded. Hits count into `task.cache_hits`.
  - The hash is stored on staged rows and carried to `document_chunks` at promotion.
- [ ] **Step 4:** Run the Step 2 command plus `test_run_ingestion_release_wiring.py` and `test_ingestion_pipeline_consistency.py`. Expected: PASS. Update the memory files. No commit (owner rule).

### Task 5: Embedding throughput and page-based ETA in admin progress

**Files:**
- Modify:
  - `backend/app/ingestion/executor.py`: time each embedding call and add the duration to `task.embed_seconds`;
  - `backend/app/ingestion/task_queue.py`: `progress_snapshot`;
  - `frontend/src/types/index.ts`, `frontend/src/components/admin/IngestionProgressPanel.tsx`.
- Test: `backend/tests/test_ingestion_queue.py`, `frontend/src/components/admin/IngestionProgressPanel.test.tsx`

**Interfaces:**
- Consumes: `IngestionTask.embed_seconds` and `cache_hits` (Task 3).
- Produces:
  - New snapshot keys: `chunks_per_second: float | None` = Σ(chunks_staged − cache_hits) / Σ embed_seconds, `None` when Σ embed_seconds is 0; and `cache_hits: int`.
  - Each `active_documents` entry gains `chunks_per_second` and `cache_hits`.
  - `eta_seconds` becomes page-based: `remaining_pages / (pages_done / elapsed)`.
    - `remaining_pages` sums over queued, running and retrying tasks: `total_pages − pages_done`, or `Document.page_count`, or 1 when both are 0.
    - Fall back to the existing task-count ETA while `pages_done == 0`.
  - TS: `chunks_per_second?: number | null; cache_hits?: number;` on the progress and active-document types.

- [ ] **Step 1: Write failing tests:**
  - `test_progress_reports_throughput_and_page_based_eta`: job started 100 s ago, one running task with 10/40 pages done and `embed_seconds=20`, `chunks_staged=50`, `cache_hits=10`. Expected: `chunks_per_second == 2.0`, `eta_seconds == 300`.
  - `test_progress_eta_falls_back_before_any_page_is_done`.
  - vitest `shows embedding speed when reported` (text `Embedding speed: 2.0 chunks/s`) and `hides embedding speed when null`.
- [ ] **Step 2:** Run `pytest backend/tests/test_ingestion_queue.py -q -k progress` and `npm --prefix frontend run test -- IngestionProgressPanel`. Expected: FAIL.
- [ ] **Step 3:** Implement. Render the speed next to the existing `Pages:` line, plus per document. Reuse the existing classes, with no new colours.
- [ ] **Step 4:** Run the Step 2 commands, the full frontend test suite and `npm --prefix frontend run build`. Expected: PASS. Check desktop light and mobile dark in the browser with intercepted API responses, as earlier sessions did. Update the memory files. No commit (owner rule).

### Task 6 (gated: only if Task 0's INT8 gate passed AND the owner approved): `bge_m3_int8` as a separate, inactive profile

**Files:**
- Create: `backend/scripts/build_onnx_int8.py`
- Modify: `backend/app/services/embedding_profiles.py`, `backend/app/services/embedding_service.py`, `backend/evaluation/run_embedding_comparison.py` (`PROFILE_KEYS`)
- Test: `backend/tests/test_embedding_profiles.py`, `backend/tests/test_onnx_embedder.py`

**Interfaces:**
- Consumes: `OnnxProfileEncoder`, `verify_onnx_files` (Task 2); the variant chosen in Task 0.
- Produces: profile `bge_m3_int8` with:
  - model `BAAI/bge-m3`, the same revision, 1024 dimensions, `max_length=8192`;
  - version `"1-int8-<variant>"`;
  - preprocessing naming the quantization (dynamic INT8, per-channel, quantized node set);
  - ONNX runtime only;
  - `onnx_files` holding the SHA-256 values that `build_onnx_int8.py` writes to its manifest.

- [ ] **Step 1: Write failing tests:**
  - `test_int8_profile_is_isolated_from_bge_m3_rows`: `bge_m3` sidecars are ignored for `bge_m3_int8` and vice versa, following `test_candidate_retrieval_skips_mismatched_revision`.
  - `test_int8_profile_refuses_torch_runtime`: a clear `RuntimeError`, with no silent FP32 vectors under the INT8 key.
- [ ] **Step 2:** Run the tests. Expected: FAIL. Then implement.
  - `build_onnx_int8.py` reproduces the Task 0 variant from the verified FP32 files with the `onnx` package, from the dev/test lock only.
  - It writes `manifest.json` with the output SHA-256.
- [ ] **Step 3:** Run the tests. Expected: PASS.
  - The backfill (`backend/scripts/backfill_embedding_profile.py --profile bge_m3_int8`) and any profile switch are **owner-run decisions**. This task never runs them and never changes `RAG_DENSE_EMBEDDING_PROFILE`.
  - Update the memory files. No commit (owner rule).

## Not changed, by decision (spec Decisions 5, 6, 10)

- The MiniLM pass stays. It is the `NOT NULL` rollback baseline and costs ~4%.
- `EMBED_LOCK` stays unless Task 0 Step 3 shows ≥ 10% gain.
- MiniLM `max_seq_length` stays 256. It does not affect retrieval while `bge_m3` is active, and changing it would re-embed the rollback baseline.
