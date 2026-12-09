# Embedding Production Remediation Report

**Period:** 2026-12-08 to 2026-12-09. **Branch:** `feature/embedding-production-hardening` (uncommitted; nothing pushed or deployed).
**Input:** [EMBEDDING_ARCHITECTURE_PRODUCTION_AUDIT.md](EMBEDDING_ARCHITECTURE_PRODUCTION_AUDIT.md).
**Verification environment:**
- Isolated PostgreSQL 16 + pgvector 0.8.7 container `revclyra-emb-hardening-pg` on 127.0.0.1:15460, with `*_test` databases only. The sibling project's database (port 5434) was never connected to.
- Project `.venv` (Python 3.12.10, torch 2.15.0+cpu, sentence-transformers 6.2.0).

**Status legend:**
- **IV** implemented and verified;
- **IN** implemented, not verified (reason given);
- **P** partial;
- **D** deferred / not implemented;
- **NR** not recommended.

## 1. Findings

| ID | Finding (audit) | Status | What was done | Verification |
|---|---|---|---|---|
| H-1 | BGE-M3 query embedding serialised (~5 QPS) | **IV** | `embedding_scheduler.InferenceScheduler`: bounded interactive/bulk queues, micro-batching (≤16), interactive priority, bulk slicing, overload (`EmbeddingOverloaded`) and timeout (`EmbeddingTimeout`). The previous lock is kept behind `EMBEDDING_SCHEDULER_ENABLED=False`. | Benchmark: PyTorch BGE-M3 13.3–13.9 QPS at 16–32 concurrent (lock: 4.4–5.0), p95 at N=32 11.7 s → 2.4 s. Unit tests for overload, timeout, priority and the batch split. [Benchmarks](EMBEDDING_RUNTIME_BENCHMARKS.md) §4 |
| H-2 | Memory headroom (2.54 GB models vs 3 GB limit) | **P** | Measured per runtime. Added `RAG_DENSE_BACKEND=pgvector_*`, which removes the dense matrix from the API (−790 MB at 50k chunks). Documented sizing. | Measured on a laptop and a synthetic 50k corpus. **Not certified on the production corpus or host**; container limits not changed. |
| H-3 | Model identity compared as raw strings | **IV** | `canonical_model_id` / `model_aliases` / `same_model`: comparisons accept both forms and writes store the canonical id. Covers retrieval, ingestion cache, incremental, chat memory, message model and pgvector SQL (`= ANY(:models)`). Templates aligned. | Tests in `test_embedding_production_hardening.py`, `test_embedding_profiles.py`, `test_incremental_profile_compatibility.py` |
| H-4 | Silent FastEmbed runtime switch | **IV** | FastEmbed branch removed. Explicit `EMBEDDING_RUNTIME` / `RAG_DENSE_EMBEDDING_RUNTIME` (`pytorch`, `onnx_fp32`), checked against the profile's `compatible_runtimes`; unknown values stop startup. FastEmbed not installed. | Tests (refusal of unknown and incompatible runtimes); `pip list` has no fastembed |
| H-5 | Thresholds not calibrated for BGE-M3 | **P** | Measured raw and calibrated distributions on a 44-case set. Raw BGE-M3 out-of-domain cosine reaches 0.49, but the calibrated, reranked score at 0.60 rejects 100 % of out-of-domain cases for both profiles, so **no threshold change**. Added validated per-profile overrides (`RAG_PROFILE_THRESHOLDS`) at every read site. | 13 threshold tests. [Accuracy report](SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md) §3. Labels are not SME-reviewed and the corpus is a stand-in, hence P. |
| M-1 | MiniLM revision unpinned | **IN** | Pinned `1110a243…` in the profile. Committed SHA-256 manifests for MiniLM and BGE-M3. The Docker bake fetches exact revisions, keeps only manifest files and verifies all hashes. | Loader and manifest unit tests pass. **A Docker build was not run** (host disk and memory). |
| M-2 | Profile change forces full re-ingestion | **IV** | `ep=` removed from the processing signature (`p3:`); legacy signatures are accepted. `INGESTION_PROFILE_CHANGE_ACTION=backfill` (default). Backfill failures record the exception type and cause. | Tests: pre-upgrade documents are not reprocessed; real processing changes are still detected. The backfill ran 746 chunks with a resume. |
| M-3 | No integrity verification; pickle weights | **P** | `EMBEDDING_INTEGRITY_CHECK` off / standard / full against the committed manifests, before any load, for PyTorch snapshots and ONNX artefacts (with their own manifest, bound to the source manifest's SHA-256). | Tamper, missing-file and mismatch tests. **BGE-M3 still loads `pytorch_model.bin`**: the pinned revision is hash-verified, but safetensors is not used (switching formats was not evaluated for parity). |
| M-4 | Cold first question; `/health` ignores models | **IV** | `EMBEDDING_PRELOAD` loads and warms in the background. `/health/ready` covers base readiness, models, retrieval index and HNSW index; `/health` stays liveness. Image health check and deploy scripts use `/health/ready`. | Readiness tests; admin page shows readiness detail |
| M-5 | MiniLM truncates at 256 tokens | **NR** | Unchanged. Fixing it would change MiniLM vectors (re-embedding) and does not affect BGE-M3 ranking. | n/a |
| M-6 | Relevance gate loads MiniLM at import | **IV** | Anchors embedded lazily on first use. A failure raises `AnchorEmbeddingsUnavailable` instead of using zero vectors that drop every chunk. | Tests |
| M-7 | RFP silently degrades to lexical-only | **IV** | A context-scoped fallback tracker retries once on a transient overload or timeout. Remaining failures are counted per exception type, surfaced on the admin page, and the RFP section is flagged degraded. | Tests (retry recovers; retry fails → flagged; keyword-only section flagged) |
| M-8 | Sidecar coverage only in logs | **IV** | `embedding_coverage` service; super-admin `GET /api/rag-inspect/embedding-coverage`; System page shows coverage per profile. | Role-boundary test; frontend tests |
| M-9 | Thread scaling host-specific | **D** | `EMBEDDING_ONNX_THREADS` added (0 = ORT default); torch threads unchanged. | Must be measured on the production host. |
| L-1 | Unused weight files baked | **IN** | The bake keeps only manifest-listed files. | Not verified by a build |
| L-2 | Unused HNSW indexes | **P** | The `document_chunks` HNSW index is now used by `RAG_DENSE_BACKEND=pgvector_hnsw` for `minilm`. The `messages` index is still unused. Not dropped: dropping is destructive and the gain is small. | n/a |
| L-3 | Cross-encoder enabled-but-missing fails quietly | **IV** | `cross_encoder.status()` (disabled / not_loaded / ready / failed, last error) on the admin page. | Tests |
| L-4 | Chat-memory cosine in Python | **NR** | Unchanged; acceptable at current sizes. | n/a |

## 2. New findings during remediation

| ID | Sev | Finding | Status | Verification |
|---|---|---|---|---|
| N-1 | M | The BGE-M3 profile matrix was reloaded from the database every 30 s (cache TTL), whatever changed. | **IV**: revalidated by sidecar signature (row count + max `created_at`); reloads only on change. | `test_profile_matrix_is_not_reloaded_while_base_index_and_sidecar_rows_are_unchanged` |
| N-2 | M | Admin diagnostics reported the base model's revision from configuration even when it was unregistered. An unknown dense profile crashed `required_models`. | **IV**: revision only from the registry (None if unregistered). The unknown profile is reported as `invalid_profile`. | `test_system_config.py` |
| N-3 | H (deploy) | A parallel pgvector HNSW build fails in Docker's default 64 MB `/dev/shm`. | **IV** (script + compose): `shm_size: ${POSTGRES_SHM_SIZE:-1g}`; `manage_dense_index --parallel-workers`; clear error advice. | Reproduced the failure, then built with `--parallel-workers 0` (50k rows, 50 s). Compose change **not** started in a real deployment. |
| N-4 | M | A failed `CREATE INDEX CONCURRENTLY` leaves an INVALID index that `IF NOT EXISTS` would silently keep. | **IV**: `create` refuses and tells the operator to drop first; readiness reports invalid indexes. | Verified on the real invalid index |
| N-5 | H (accuracy) | Wrong-purpose T-code claims with a purpose verb outside the operation families passed through word overlap (2/24 in the guard eval). | **IV**: the purpose verb must appear in the evidence about that identifier (whole-verb match). | Guard eval 22/24 → 24/24 removed; 0 new false removals; 4 regression test cases |
| N-6 | M (accuracy) | The registry mistyped `FKKINV_REV_S` as a Fiori app; `COMM_PRODUCT` (a table) was absent, so a table presented as a transaction relied on retrieval luck. | **IV**: registry corrected from public catalogues; `object_type_conflict` critical check. | 12 regression test cases (`test_object_type_registry_guard.py`, 16 in total) plus the audit tool tests; guard eval unchanged on the stand-in corpus (already removed there) |
| N-7 | M (accuracy) | About 40 % of correct T-code statements are removed by strict object matching even when the code is in the evidence. | **D**: fail-closed by design; relaxing it needs SME-reviewed data and false-acceptance measurement. | Measured: [Accuracy report](SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md) §5 |

## 3. Phase coverage (task phases 0–7)

| Phase | Status | Notes |
|---|---|---|
| 0 Isolation and baseline | IV | Unique container, port, databases (`revclyra_emb_*_test`) and scratch paths. Baseline worktree test run recorded. |
| 1 Correctness | IV | H-3, H-4, M-1 (IN for the Docker build), M-3 (P), M-4. BGE-M3 revision `5617a9f6…` unchanged. |
| 2 Performance | IV | Scheduler; ONNX FP32 with measured parity for both profiles, opt-in; no INT8. |
| 3 Retrieval scalability | IV / D | Dense backend abstraction with exact and HNSW, access filters in SQL **and** in memory, verified on 746 real and 50k synthetic chunks. Dedicated embedding service **deferred**; see the final report §5. |
| 4 Accuracy | P | KB integrity audit and tool; T-code verification incl. COMM_PRODUCT vs COMMPR01; per-profile thresholds; guard strengthened without relaxation. SME review outstanding. |
| 5 Ingestion and RFP | IV | Sidecar backfill instead of re-ingestion; no unnecessary re-ingestion after upgrade; explicit RFP degraded mode. |
| 6 Admin diagnostics | IV | Live runtime, revision, integrity, coverage, readiness detail, degraded counters, cross-encoder status, effective thresholds (API). No secrets, paths or env contents exposed (tests). |
| 7 Verification and docs | P | Backend and frontend suites, migration from empty to head, and docs are done. **Docker build/start, pip-audit and load or recovery tests on a production-like host were not run.** See the final report. |

## 4. Files

New:
- **Services:** `dense_backends.py`, `embedding_coverage.py`, `embedding_runtime.py`, `embedding_scheduler.py`, `readiness.py`, `retrieval_thresholds.py`, `model_manifests/`.
- **Scripts:** `bake_embedding_models.py`, `export_onnx_embedding.py`, `benchmark_embedding_runtimes.py`, `benchmark_dense_backends.py`, `manage_dense_index.py`, `audit_kb_identifiers.py`.
- **Evaluation:** `run_identifier_retrieval_eval.py`, `run_transaction_guard_eval.py`, `datasets/sap_brim_identifier_retrieval_v1.jsonl`.
- **Tests:** `test_embedding_production_hardening.py`, `test_pgvector_dense_backend.py`, `test_retrieval_thresholds.py`, `test_object_type_registry_guard.py`, `test_kb_identifier_audit.py`.

Modified: 43 tracked files; run `git diff --stat` for the list. No migration was added.
