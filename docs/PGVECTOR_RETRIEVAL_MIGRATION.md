# pgvector Dense Retrieval: Migration Guide

**Status:** implemented and verified on isolated test databases on 2026-12-09. **Default unchanged:** `RAG_DENSE_BACKEND=memory`.
Code: [backend/app/services/dense_backends.py](../backend/app/services/dense_backends.py), [retrieval_service.py](../backend/app/services/retrieval_service.py) (`_database_dense`, the fill path), [readiness.py](../backend/app/services/readiness.py), [scripts/manage_dense_index.py](../backend/scripts/manage_dense_index.py).
Tests: [backend/tests/test_pgvector_dense_backend.py](../backend/tests/test_pgvector_dense_backend.py) (12, against real PostgreSQL 16 + pgvector 0.8.7).

## 1. What changes and what does not

| | `memory` (default) | `pgvector_exact` | `pgvector_hnsw` |
|---|---|---|---|
| Where dense candidates come from | NumPy product over the in-process matrix | PostgreSQL, exact cosine (`ORDER BY (distance) + 0`, which cannot use an index) | PostgreSQL, HNSW index (approximate) |
| Profile vectors held in API memory | all (N × dim float32) | none (matrix shape `(N, 0)`) | none |
| BM25, identifier channel, RRF, calibration, rerank, guards | unchanged | unchanged | unchanged |
| Access control | in-memory eligibility mask | SQL filter **and** the same in-memory mask | SQL filter **and** the same in-memory mask |
| Schema migration | none | none | none. A partial expression index is created by script, `CONCURRENTLY`. |
| Re-embedding | none | none | none |

**How a database backend fills in scores.** It returns the top `max(RAG_PGVECTOR_CANDIDATES, 60, 4·top_k)` dense candidates. For chunks that come from the BM25 or identifier channels but are outside that list, the exact similarity is then fetched by primary key (`similarities_for`). The calibrated score of every fused candidate is therefore computed from the same cosine as in `memory`.

**Access control.**
- The SQL filter is `d.allowed_groups && CAST(:groups AS varchar[])`, plus the self-authored-tier exclusion and the optional `document_name` filter.
- The in-memory mask stays authoritative. A test removes the SQL filter and shows that results are still restricted.
- Profile keys reach SQL only after a `^[a-z0-9_]{1,60}$` check plus a registry lookup. Query vectors are checked finite and bound as parameters.

**HNSW session settings.** `hnsw.ef_search = min(max(RAG_PGVECTOR_EF_SEARCH, limit), 1000)` and `hnsw.iterative_scan = relaxed_order` are set with `SET LOCAL` inside a `SAVEPOINT` that is rolled back afterwards. They never leak into the request's transaction; this is tested.

## 2. Verification results

### 2.1 Same answers as `memory` (real corpus, real model)

Run: `run_identifier_retrieval_eval --profile bge_m3 --modes dense,hybrid,reranked` on the 746-chunk corpus with real BGE-M3 vectors, once per backend.

| Backend | dense / hybrid / reranked metrics | top-1 score distributions (answerable, out-of-domain) |
|---|---|---|
| `pgvector_exact` | **identical** to `memory` (all 6 metrics × 3 modes) | identical |
| `pgvector_hnsw` | **identical** to `memory` | identical |

At 746 rows the planner usually chooses an exact scan even in HNSW mode, so this proves wiring and parity, not HNSW recall.

### 2.2 Scale: 50,000 chunks × 1024-d (synthetic clustered vectors)

**Setup:** `backend/scripts/benchmark_dense_backends.py` loaded the corpus into a dedicated database, `revclyra_emb_pgvbench_test`, migrated from empty to head `0025_user_mfa` with no errors.
- 500 documents, 10 access groups, plus a "rare" group on 1 % of documents.
- PostgreSQL ran in Docker with defaults: `shared_buffers=128MB`, 64 MB `/dev/shm`.
- 40 queries for recall and 30 for the service run. The first query of each run is excluded from latency.

**Index build:** `manage_dense_index create --profile bge_m3 --maintenance-work-mem 256MB --parallel-workers 0` took **50.3 s** for 50,000 rows. The index is **391 MB** (`m=16, ef_construction=64`).

**Dense step only (exact vs HNSW, same query, same filters):**

| Filter | k | HNSW recall vs exact (mean / min) | Exact p50 / p95 | HNSW p50 / p95 |
|---|---|---|---|---|
| none (all documents) | 10 | 1.000 / 1.00 | 392 / 616 ms | **24 / 107 ms** |
| none | 200 | 0.985 / 0.92 | 249 / 899 ms | **22 / 76 ms** |
| one group (10 % of documents) | 10 | 1.000 / 1.00 | 173 / 274 ms | **13 / 27 ms** |
| one group | 200 | 1.000 / 1.00 | 214 / 329 ms | 211 / 310 ms (the planner chose an exact plan) |
| rare group (1 %) | 10 / 200 | 1.000 / 1.00 | 11 / 28 ms | 16–18 / 23–45 ms (the filter runs first, then an exact scan) |

`hnsw.iterative_scan=relaxed_order` kept selective filters at full recall. No query returned fewer HNSW rows than exact.

**End to end (`RetrievalService.hybrid_search`, top_k 10, user in 4 of 10 groups, BM25 + identifier + fill included):**

| Backend | Process RSS growth after cache build | First query (includes cache build) | Hybrid p50 / p95 |
|---|---|---|---|
| `memory` | **+1,041 MB** (dense matrix 195 MB, plus base matrix, BM25 and metadata) | 45.1 s | **145 / 249 ms** |
| `pgvector_exact` | **+252 MB** | 18.7 s | 568 / 1,013 ms |
| `pgvector_hnsw` | **+250 MB** | 26.7 s | 290 / 375 ms |

**Reading:**
- **Memory:** the database backends cut API memory by about 790 MB at 50k chunks. The saving grows linearly (about 4 KB per chunk for BGE-M3, plus the base matrix).
- **Latency:** in-process NumPy stays fastest per query at this size. HNSW costs about 2× `memory` end to end on this host: two SQL round trips (top-N plus fill), and the planner sometimes picks an exact plan under group filters. `pgvector_exact` is only suitable for small corpora.
- **Recommendation:**
  - Stay on `memory` while the API memory budget allows it (§4).
  - Move to `pgvector_hnsw` when memory is the constraint or several API processes would each hold a copy.
  - These are laptop numbers: re-run on the production database host.

### 2.3 Index usage

At small table sizes the planner prefers a sequential scan plus sort, which is correct and cheap.
- **Partial index:** `EXPLAIN` with `enable_seqscan=off, enable_sort=off` shows `Index Scan using ix_chunk_embeddings_bge_m3_hnsw … Order By`, so the expression `(embedding::vector(1024))` and the partial predicate `embedding_key = 'bge_m3'` match the index (tested).
- **Exact query:** the exact-mode query (`+ 0`) never uses the index (tested).

## 3. Operational findings (fixed or documented)

1. **`/dev/shm` too small for parallel HNSW builds.**
   - Docker's default 64 MB failed a parallel build with `could not resize shared memory segment … 265326048 bytes: No space left on device`.
   - `docker-compose.prod.yml` now sets `shm_size: ${POSTGRES_SHM_SIZE:-1g}` for `postgres`.
   - `manage_dense_index.py` has `--parallel-workers 0` (a single-process build that needs no shared memory) and prints this advice when the error occurs.
2. **A failed `CREATE INDEX CONCURRENTLY` leaves an INVALID index,** and `IF NOT EXISTS` would then silently keep it. `create` now refuses when an invalid index exists and says to run `drop --yes` first; this was verified on the real failure above. Readiness already reports `dense_index: false` for an invalid index.
3. **Memory limit.** Shared memory counts against the container memory limit. With `pgvector_hnsw`, size `POSTGRES_MEMORY` to at least the index size plus `shared_buffers` plus `maintenance_work_mem`:
   - 50k chunks: index about 0.4 GB, so `POSTGRES_MEMORY` of about 2 GB.
   - The 2026-11-28 corpus, about 31.8k chunks: about 0.25 GB index.

## 4. Migration procedure (no downtime, reversible)

Run each step against the production database only after confirming its identity:

```bash
python -m backend.scripts.manage_dense_index status --profile bge_m3   # prints database name, host and port
```

1. **Pre-checks (read-only).** Sidecar coverage is complete (admin System page, or `GET /api/rag-inspect/embedding-coverage`). `SELECT extversion FROM pg_extension WHERE extname='vector'` returns 0.8.x or newer (`iterative_scan` needs ≥ 0.8.0).
2. **Capacity.** Set `POSTGRES_SHM_SIZE` at or above `maintenance_work_mem`, and `POSTGRES_MEMORY` per §3. Recreate the postgres container (data is on the `pgdata` volume; follow [PRODUCTION_EMBEDDING_DEPLOYMENT.md](PRODUCTION_EMBEDDING_DEPLOYMENT.md)).
3. **Build the index online:** `python -m backend.scripts.manage_dense_index create --profile bge_m3 [--maintenance-work-mem 512MB]`. Reads and ingestion continue. Exit code 0 means valid. For `minilm`, the HNSW index from the baseline migration is used.
4. **Switch one API instance:** `RAG_DENSE_BACKEND=pgvector_hnsw` (optionally `RAG_PGVECTOR_CANDIDATES=200`, `RAG_PGVECTOR_EF_SEARCH=100`). `/health/ready` stays not-ready until the index is valid.
5. **Compare.** Run `python -m backend.evaluation.run_identifier_retrieval_eval --profile bge_m3` once with `RAG_DENSE_BACKEND=memory` and once with `RAG_DENSE_BACKEND=pgvector_hnsw` against a read replica or a staging copy. Metrics must match. Watch p95 latency and database CPU.
6. **Roll out** to all API instances.

**Rollback:** set `RAG_DENSE_BACKEND=memory` and restart. Nothing else changes; the index can stay or be dropped with `manage_dense_index drop --profile bge_m3 --yes`. See [EMBEDDING_ROLLBACK_AND_RECOVERY.md](EMBEDDING_ROLLBACK_AND_RECOVERY.md).

## 5. Commands used for §2.2 (reproducible)

```bash
docker exec <isolated-pg> createdb -U <user> revclyra_emb_pgvbench_test      # dedicated, empty database
DATABASE_URL=…/revclyra_emb_pgvbench_test python -m alembic -c backend/alembic.ini upgrade head
python -m backend.scripts.benchmark_dense_backends load --chunks 50000 --docs 500
python -m backend.scripts.manage_dense_index create --profile bge_m3 --maintenance-work-mem 256MB --parallel-workers 0
python -m backend.scripts.benchmark_dense_backends recall --queries 40 --output scratch/bench/pgv-recall-50k.json
python -m backend.scripts.benchmark_dense_backends service --backend memory|pgvector_exact|pgvector_hnsw --queries 30
python -m backend.scripts.benchmark_dense_backends unload
```

The benchmark script refuses to run against a database containing any document it did not create.
