# Embedding Rollback and Recovery

**Principle:** every 2026-12-09 change can be rolled back by configuration or by redeploying the previous image. None of them changed the schema (head `0025_user_mfa`), deleted vectors or re-embedded anything. Rolling back therefore never needs a data migration.

## 1. Rollback by setting (no rebuild)

| Symptom / reason | Setting change | Effect | Data impact |
|---|---|---|---|
| ONNX runtime misbehaves | `RAG_DENSE_EMBEDDING_RUNTIME=pytorch`, `EMBEDDING_RUNTIME=pytorch` | Back to Sentence Transformers / PyTorch | None (parity 1.0; same vector key) |
| pgvector latency or errors | `RAG_DENSE_BACKEND=memory` | Back to the in-process index; needs about 1 GB per 50k chunks more API memory | None. The HNSW index can stay or be dropped. |
| Scheduler suspected | `EMBEDDING_SCHEDULER_ENABLED=False` | Previous per-model lock; no queue bound, no micro-batching | None |
| Slow or failed start from integrity hashing | `EMBEDDING_INTEGRITY_CHECK=standard` (from `full`). Use `off` only as a temporary diagnosis. | Fewer or no hashes before load | None. `off` removes the tamper check: record why and restore it. |
| Startup model preload unwanted | `EMBEDDING_PRELOAD=False` | First question pays the cold load again; readiness no longer waits for models | None |
| Threshold override wrong | `RAG_PROFILE_THRESHOLDS=` (empty) | Global thresholds | None |
| Want old full re-ingestion on profile change | `INGESTION_PROFILE_CHANGE_ACTION=reingest` | "Process all" re-ingests documents with missing or stale sidecar vectors | Re-extracts and re-embeds; slow |
| Dense profile change back to MiniLM | `RAG_DENSE_EMBEDDING_PROFILE=minilm` | Dense retrieval uses the 384-d core column, which is still written for every chunk | None. BGE-M3 sidecar rows are kept, not deleted. |

Restart the API and ingest-worker after any change. `/health/ready` and the admin System page confirm the active runtime, backend, coverage and thresholds.

## 2. Rollback by image

Redeploy the previous image tag (`IMAGE_TAG=<previous>`). Points to know:
- **Model identity.** Before 2026-12-09, model identity was a raw string comparison. The previous code needs the `.env` `EMBEDDING_MODEL` in the **same form** as the stored `document_chunks.embedding_model` values. Check with `SELECT DISTINCT embedding_model FROM document_chunks`; otherwise dense retrieval silently drops chunks under `minilm` (audit H-3).
- **Processing signatures.** New processing signatures (`p3:`) are not recognised by the previous code. Its next "Process all" marks those documents `config_changed` and re-ingests them. **Do not run "Process all" after rolling back the image** unless a full re-ingestion is acceptable.
- **Readiness path.** The previous image's health check uses `/health`; scripts in this change set use `/health/ready`. Deploy the matching `scripts/*/deploy.sh` with the image.
- **Registry and guard.** The registry and guard changes roll back with the image: COMM_PRODUCT is no longer typed, and the purpose-verb check is gone. Retrieval data is unaffected.

## 3. Recovery procedures

### 3.1 The model fails to load at startup

`/health/ready` returns 503, and the log names the profile, revision and runtime. The value of any secret is never logged.
- **"integrity" / "hash mismatch" / "missing model files".** The baked snapshot is damaged or the image is wrong. Rebuild the image; the bake step re-verifies. Do **not** download at runtime (the image is offline by design).
- **ONNX artefact refused** (revision, pooling, dimension or source-manifest mismatch, or tampered files). Re-export from the pinned snapshot, or roll back the runtime (§1).
- **Unknown runtime or profile.** Fix the setting; the startup message names it.

### 3.2 Query embedding overloaded or timing out

The admin page shows "Searches without dense retrieval" > 0 (RFP), or users see errors in chat.
- Confirm load: request rate against the measured capacity (BGE-M3 PyTorch about 13 QPS with the scheduler; [EMBEDDING_RUNTIME_BENCHMARKS.md](EMBEDDING_RUNTIME_BENCHMARKS.md)).
- Options, in order:
  1. lower `MAX_CONCURRENT_ANSWERS`;
  2. `RAG_DENSE_EMBEDDING_RUNTIME=onnx_fp32` for the API, after parity;
  3. more API replicas, with memory budgeted per replica (consider `pgvector_hnsw` so replicas do not each hold the dense matrix);
  4. a dedicated embedding service (deferred; see the final report).

### 3.3 Sidecar coverage below 100 %

The admin page shows coverage < total, or the readiness log warns. Chunks without vectors stay findable through BM25 and identifiers.

Fill the gap with a backfill:
```bash
python -m backend.scripts.backfill_embedding_profile --profile bge_m3 [--run-id <id>]
```
- **Resumable:** re-running with the printed `--run-id` continues from the checkpoint.
- **Failures:** they are recorded per batch with the exception type and cause. The run can be repeated; pending vectors are always re-queried.

### 3.4 HNSW index invalid or missing (`RAG_DENSE_BACKEND=pgvector_hnsw`)

`/health/ready` reports `dense_index: false`.
```bash
python -m backend.scripts.manage_dense_index status --profile bge_m3
python -m backend.scripts.manage_dense_index drop --profile bge_m3 --yes     # only if status says exists + invalid
python -m backend.scripts.manage_dense_index create --profile bge_m3 [--parallel-workers 0]
```
- **If the build fails with a shared-memory error,** raise `POSTGRES_SHM_SIZE` or use `--parallel-workers 0`.
- **To keep serving during the rebuild,** set `RAG_DENSE_BACKEND=memory` or `pgvector_exact` temporarily.

### 3.5 A wrong SAP answer traced to KB content

Reclassify the source document as `self_authored` with the audited `PATCH /api/documents/{id}/tier`. It is excluded from retrieval immediately; this is reversible and nothing is deleted. See [KNOWLEDGE_BASE_INTEGRITY_REPORT.md](KNOWLEDGE_BASE_INTEGRITY_REPORT.md) §3.

## 4. What is never done automatically

- Deleting or overwriting stored vectors, including legacy or other-profile rows.
- Changing `vector(...)` dimensions or the vector key of stored rows.
- Re-ingesting the corpus. A profile change is a backfill unless `INGESTION_PROFILE_CHANGE_ACTION=reingest`.
- Downloading models at runtime.
- Changing thresholds. Overrides are explicit configuration only.
