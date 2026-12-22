# Production Embedding Deployment

**For:** operators deploying RevClyra with the hardened embedding subsystem (2026-12-09 changes).
**Not verified here:** a real Docker image build and a production-host start. Both were not run, because the build host lacked disk and memory (see [PRODUCTION_READINESS_FINAL_REPORT.md](PRODUCTION_READINESS_FINAL_REPORT.md)). Do them in staging first (§6).

## 1. What a deployment needs

| Item | Requirement |
|---|---|
| Base image build | `docker compose -f docker-compose.prod.yml build backend`. The build bakes the base model (`EMBEDDING_MODEL`) and, unless it is `minilm`, the dense profile, each **at its pinned revision**. It keeps only the manifest-listed files and SHA-256-verifies every file; **the build fails on any mismatch** (`backend/scripts/bake_embedding_models.py`). Needs network access to the Hugging Face Hub at build time only. |
| Build args | `EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2` (the canonical id; the short form is accepted and canonicalised), and `RAG_DENSE_EMBEDDING_PROFILE=bge_m3` (or `minilm`). |
| Runtime | `HF_HUB_OFFLINE=1` (set in the image). Models load from `/opt/hf-cache` only. |
| Disk | Image about +2.3 GB for BGE-M3. ONNX artefacts, optional: about 2.3 GB for BGE-M3, mounted, not baked. |
| Memory (API) | PyTorch: about 2.3 GB peak for BGE-M3 plus about 0.6 GB for MiniLM, plus the retrieval cache. The cache is about 1 GB per 50k chunks with `RAG_DENSE_BACKEND=memory` and about 0.25 GB with pgvector. **Set `BACKEND_MEMORY` from a measured full-corpus peak**; the 2026-12-04 run used 5 GiB. ONNX FP32 adds about 0.5 GB for BGE-M3. |
| Memory (postgres) with `pgvector_hnsw` | HNSW index size (about 0.4 GB per 50k BGE-M3 chunks) + `shared_buffers` + `maintenance_work_mem`. Set `POSTGRES_SHM_SIZE` ≥ `maintenance_work_mem` (default `1g`). |
| Health | Liveness `GET /health` (process and dependencies up). Readiness `GET /health/ready`: models loaded, retrieval index built, and the HNSW index valid when `pgvector_hnsw` is configured. The image `HEALTHCHECK` and `scripts/*/deploy.sh` use `/health/ready`. |

## 2. Configuration reference (`.env`)

All of these are in [.env.production.example](../.env.production.example) and validated at startup. An invalid value stops the application with a message naming the setting; the value itself is never logged.

| Setting | Default | Notes |
|---|---|---|
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | Canonical id; pinned to revision `1110a243…` |
| `RAG_DENSE_EMBEDDING_PROFILE` | `minilm` | `bge_m3` for production retrieval (revision `5617a9f6…`) |
| `EMBEDDING_RUNTIME` / `RAG_DENSE_EMBEDDING_RUNTIME` | `pytorch` | `onnx_fp32` is accepted for `minilm`/`bge_m3` (parity measured), and needs `EMBEDDING_ONNX_DIR` |
| `EMBEDDING_ONNX_DIR` | empty | Directory with `<profile>@<revision>/onnx_manifest.json`; mount it read-only |
| `EMBEDDING_INTEGRITY_CHECK` | `standard` | `standard`: sizes + SHA-256 of files ≤ 64 MB. `full`: hash everything, slower start. `off`: not recommended. |
| `EMBEDDING_SCHEDULER_ENABLED` | `True` | Bounded queue and micro-batching |
| `EMBEDDING_MAX_QUEUED_QUERIES` / `EMBEDDING_QUERY_TIMEOUT_SECONDS` | 32 / 15 | Beyond these, the query embedding is refused (`EmbeddingOverloaded`/`EmbeddingTimeout`) instead of waiting without bound. In chat the question fails loudly, as before. RFP retrieval retries once, then runs lexical-only and flags the section as degraded. |
| `EMBEDDING_PRELOAD` | `True` | Readiness waits for the models |
| `RAG_DENSE_BACKEND` | `memory` | See [PGVECTOR_RETRIEVAL_MIGRATION.md](PGVECTOR_RETRIEVAL_MIGRATION.md) |
| `RAG_PGVECTOR_CANDIDATES` / `RAG_PGVECTOR_EF_SEARCH` | 200 / 100 | pgvector backends only |
| `RAG_PROFILE_THRESHOLDS` | empty | Per-profile threshold JSON; leave empty unless an SME-reviewed evaluation says otherwise |
| `INGESTION_PROFILE_CHANGE_ACTION` | `backfill` | A profile change is a sidecar backfill, not a re-ingestion |

## 3. First deployment or upgrade from the pre-2026-12-09 code

**Upgrading needs no schema migration and no re-embedding.** The head stays at `0025_user_mfa`. Verified on 2026-12-09 by migrating an empty database from base to head with no errors.

1. **Identify the target database** before any command: `python -m backend.scripts.manage_dense_index status --profile bge_m3` prints the database name, host and port and changes nothing. Never point this deployment at another project's database.
2. **Back up** (`pg_dump`) and record the read-only checks from the audit, §6 SQL. In particular, `SELECT embedding_model, count(*) FROM document_chunks GROUP BY 1` must show the MiniLM id in either form; both are accepted.
3. **Build the image** with the args in §1. Check that `docker build` printed `verified` for every baked file.
4. **Start.** Wait for `/health/ready` = 200. On the admin **System** page, confirm:
   - models: canonical id, pinned revision, runtime, integrity status;
   - dense coverage: compatible / total sidecar vectors (100 % expected);
   - thresholds: the global values. Per-profile effective values are in the runtime diagnostics (`retrieval.thresholds`);
   - "Searches without dense retrieval": "None since start".
5. **Coverage gaps,** if any, need a sidecar backfill only. Resumable, and the API keeps serving:
   ```bash
   docker compose -f docker-compose.prod.yml exec ingest-worker python -m backend.scripts.backfill_embedding_profile --profile bge_m3
   ```
   At the measured ~1.1 s per chunk on 4 threads, 31.8k chunks take about 9.7 h. Schedule it off-peak. "Process all" no longer re-ingests every document after a profile change.
6. **Smoke test:** ask one known question per area. Check that a reference-mode answer with an unverifiable T-code shows the "could not be confirmed" note.

## 4. Optional: ONNX FP32 for the API

1. Export offline in an isolated venv with `onnx` installed (never in the runtime image):
   ```bash
   python -m backend.scripts.export_onnx_embedding --profile bge_m3 --out /srv/revclyra-onnx
   ```
2. On the target host, re-run the parity check from [EMBEDDING_RUNTIME_BENCHMARKS.md](EMBEDDING_RUNTIME_BENCHMARKS.md) §6 with those exact artefacts. Accept only cosine ≥ 0.9999 and top-10 overlap 1.0.
3. Mount `/srv/revclyra-onnx` read-only into `backend`. Set `EMBEDDING_ONNX_DIR` to the mount path and `RAG_DENSE_EMBEDDING_RUNTIME=onnx_fp32`. Leave the ingestion worker on `pytorch`.
4. Restart. The admin page must show runtime `onnx_fp32` and integrity verified. The loader refuses an artefact whose manifest does not match the pinned revision, pooling or dimensions, or whose files fail their hashes.

No re-embedding is needed in either direction.

## 5. Optional: pgvector HNSW

Follow [PGVECTOR_RETRIEVAL_MIGRATION.md](PGVECTOR_RETRIEVAL_MIGRATION.md) §4: set `POSTGRES_SHM_SIZE` and `POSTGRES_MEMORY`, build the index `CONCURRENTLY`, switch one instance, compare, then roll out.

## 6. Staging verification checklist (not yet done for this change set)

- [ ] `docker compose -f docker-compose.prod.yml build` succeeds with `RAG_DENSE_EMBEDDING_PROFILE=bge_m3`; every baked file is SHA-256 verified.
- [ ] Containers become `healthy` via `/health/ready` within the start period (BGE-M3 load ~7–19 s).
- [ ] Measured peak RSS of `backend` and `ingest-worker` with the real corpus is below the limits.
- [ ] `run_identifier_retrieval_eval --profile bge_m3` on a staging copy of the KB matches or beats the 2026-12-09 baseline.
- [ ] Kill the backend container during a question: on restart, `/health/ready` returns 503 until the models are loaded, then 200.
- [ ] With `EMBEDDING_MAX_QUEUED_QUERIES=1` and concurrent questions, excess questions fail fast with an error (check the wording users see), and RFP sections built meanwhile are flagged degraded.
