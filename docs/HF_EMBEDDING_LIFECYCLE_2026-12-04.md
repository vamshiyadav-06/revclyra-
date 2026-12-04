# Hugging Face embedding loading investigation — 2026-12-04

Status: cache-first loading and singleton reuse implemented and verified. Standard backend: **2,467 passed, 9 skipped, 8 deselected**; separate real cached-model boundary checks: **2 passed**. No commit, push, deployment, production database record change, vector deletion or re-embedding of existing documents was performed.

## Root cause and lifecycle

The pinned BGE-M3 `modules.json` declares Transformer, `1_Pooling` and `2_Normalize`. At revision `5617a9f61b028005a4858fdac845db406aefb181`, Normalize has no saved configuration. Installed sentence-transformers 6.3.0 adds configurable input/output feature names to Normalize and calls `load_config()` when loading this old graph. With a Hub model ID and `local_files_only=False`, the optional lookup can issue a request for `2_Normalize/config.json`. `Module.load_config()` returns `{}` for an absent file, and Normalize retains the legacy sentence-embedding L2-normalization defaults. This particular 404 is an optional compatibility lookup, not evidence of missing weights or a failed embedding dependency. No placeholder configuration or log suppression is appropriate.

Primary references: [pinned model module manifest](https://huggingface.co/BAAI/bge-m3/blob/5617a9f61b028005a4858fdac845db406aefb181/modules.json), [pinned repository files](https://huggingface.co/BAAI/bge-m3/tree/5617a9f61b028005a4858fdac845db406aefb181), [Normalize 6.3.0 implementation](https://raw.githubusercontent.com/huggingface/sentence-transformers/v6.3.0/sentence_transformers/base/modules/normalize.py), [Hub cache/download guidance](https://huggingface.co/docs/huggingface_hub/guides/download). Installed library sources were also read directly.

The local pinned snapshot contains the module manifest, transformer config, tokenizer configuration/data, `pytorch_model.bin`, sentence-transformer configuration and `1_Pooling/config.json`. Its missing Normalize configuration is also recorded in the Hub negative cache. The other cached BGE revision is not selected by the fix.

1. `services/__init__.py` exports services lazily. `embedding_service.py` creates a shared lightweight `EmbeddingService`; construction does not load weights.
2. FastAPI lifespan checks configuration, initializes the database, optionally warms retrieval metadata, and optionally starts the embedded ingestion worker. It does not directly construct BGE-M3.
3. `RetrievalService._get_query_vectors()` caches query vectors. For BGE-M3 misses, it calls `embed_profile_batch(..., query=True)`. Baseline MiniLM uses `embed_text`/`embed_batch`.
4. Message/history memory still uses the separately configured baseline encoder. Ingestion creates baseline vectors and, when selected, additional BGE-M3 sidecar rows via `embedding_storage.build_active_profile_rows()`; queued ingestion also uses these entry points.
5. Previously `_get_profile_model()` checked an instance dictionary, released its cache lock, then constructed an encoder from the remote model ID. Concurrent cold requests could all construct encoders. Switching profiles evicted the previous one, causing repeated loads on an A/B/A sequence. The legacy loader was likewise unsynchronized.
6. Ordinary sequential requests already reused the module-level service. The evidence does **not** support claiming every chat request recreated BGE-M3. Repeated lookups arise at actual initialization, races, switching profiles, additional processes and restarts.
7. External ingestion workers and API workers are different processes and legitimately require independent encoders. Docker image builds also preload the baseline and selected candidate profile before setting `HF_HUB_OFFLINE=1`.

## Installed packages

| Package | Installed `.venv` | Repository production lock |
| --- | --- | --- |
| sentence-transformers | 6.3.0 | 6.2.0 |
| transformers | 5.24.0 | 5.22.1 |
| huggingface-hub | 2.4.0 | 2.4.0 |
| torch | 2.15.0+cpu | 2.15.0+cpu |
| FlagEmbedding | not installed; not used by this path | not added |
| FastEmbed | not installed; existing optional fallback only | not added |

The secondary `.venv-ml-test` does not contain these ML packages. No dependencies were installed, upgraded or downgraded. Both original and fixed loading passed with the installed versions above; the production lock differs, and the Linux production image was not rebuilt during this task. `pip check` passed.

## Implementation and modified files

| File | Change |
| --- | --- |
| `backend/app/services/embedding_model_loader.py` | Process-local registry with per-identity load/encode locks, retryable failed loads and post-fork reset; validate cached standard ST graph artifacts, tokenizer and weights/shards; construct from local snapshot with `local_files_only=True`; permit controlled snapshot download only when required artifacts are missing. Respect Hub/Transformers offline settings. No remote repair for corrupt/deserialization failures or explicit local directories. |
| `backend/app/services/embedding_service.py` | Share baseline and profile encoders across service instances; use complete immutable profile identity; stop automatic profile eviction; serialize encoding per shared encoder; use cache-first ST loader. |
| `backend/app/config.py` | Add `EMBEDDING_ALLOW_REMOTE_DOWNLOAD` (default true, preserving first-use provisioning). Offline environment controls take precedence for ST loading. |
| `backend/Dockerfile` | Route model preloading through the same snapshot loader. Runtime offline policy remains enabled. Docker build has not been verified. |
| `backend/tests/test_embedding_model_loader.py` | Synthetic snapshot, missing/corrupt artifacts, download control, sharded caches, concurrent initialization, retry, identity and startup/repeated/concurrent answer-request regressions. |
| `backend/tests/conftest.py` | Opt-in real cached-model fixture, with HTTP transports blocked and an assertion that no HTTP attempt occurred. Ordinary CI retains lightweight fake encoders. |
| `backend/tests/test_embedding_profiles.py` | Replace eviction expectation with pinned reuse across service instances and alternating profiles. |
| `backend/tests/test_ingestion_queue.py` | Add queued ingestion/chat shared-profile regression using the isolated test DB, with synthetic and opt-in real cached encoders. |
| `SETUP.md` | Document lazy cache-first loading, remote control and offline/image behavior. |
| `docs/engineering-memory/*` | Record implementation status, evidence and remaining blockers. |

BGE-M3 model, revision, version, 1024 dimensions, 8192-token limit, whitespace stripping, empty query prefix, dense-only processing and normalization operations remain unchanged. Core 384-dimensional vectors and sidecar provenance/storage/retrieval compatibility checks remain unchanged. No migrations or backfill commands were introduced. Encoders stay resident for profiles actually used; profile comparisons should use separate processes when memory is constrained.

## Completed verification and limits

* Final standard backend suite on the separate test DB: **2,467 passed, 9 skipped, 8 deselected, 11 warnings in 182.21 s**, exit 0 and completed `scratch/hf404-full.xml`. This uses the CI selection `-m "not live and not external_corpus"`. The nine skips comprise the six existing skips, two explicit real-model opt-ins and the host's symlink privilege limitation. The real-model opt-ins were run separately as described below. No failed or interrupted run is counted as this pass.
* Focused loader/embedding/batching, queued ingestion, incremental provenance, answer endpoint, retrieval integrity/optimization and deployment-configuration regression group: **151 passed, 3 skipped, 1 warning in 25.76 s** (`scratch/hf404-regression.xml`). The skips are two explicit real-model opt-ins and the host's unavailable symlink privilege. A later expansion of the API scenario also passed its individual fake-model run; the full suite covers that final version.
* Real cached-model verification: **2 passed in 20.25 s** (`scratch/hf404-real.xml`). These run with `RUN_CACHED_EMBEDDING_TESTS=1`, remote downloading disabled, offline settings, four CPU threads and both `httpx`/`httpx2` HTTP transports blocked. Every attempted HTTP call is recorded and fails teardown even if a library catches the exception. There were **zero HTTP attempts**.
* Real API scenario enters the actual FastAPI lifespan and checks health, then performs six sequential direct RAG requests (JSON/SSE), four persisted Scholar chat turns (JSON/SSE) and four concurrent requests from distinct synthetic users. The real embedding and message-storage paths execute; answer generation is replaced with a deterministic test result. BGE-M3 and baseline MiniLM each initialize once. Distinct users respect the existing three-active-answers-per-user control; no admission/security setting was weakened.
* Real ingestion scenario queues and processes one temporary TXT document through staging/promotion, uses real baseline and pinned BGE-M3 vectors, validates the persisted sidecar pin/dimensions and compares saved vectors with direct encoding. It shares the already loaded BGE-M3 with the query path. Both encoders initialize once. Each test deliberately resets the model registry for isolation; the counts apply to each scenario, not the aggregate pytest process.
* These tests use only the separate loopback PostgreSQL test database on port 15439. Synthetic users, chats and documents are cleaned up. No production corpus/database queries or writes were needed. Starting Docker Desktop restored its existing automatic container policies, which also resumed the owner's PostgreSQL container; this task issued an explicit `docker start` only for the separate `revclyra-postmerge-ci-*` test container. No owner-container stop, volume deletion or production SQL was issued.
* Real paired model probe: eight synthetic document texts and four SAP BRIM queries, including empty/whitespace input, same revision, CPU and batch settings. Original and fixed outputs are **elementwise identical**. Four additional concurrent fixed encodes reuse the same BGE-M3 instance. Separate batch-versus-single encoding differs by at most **2.515e-7**, consistent with normal float32 batching arithmetic.
* Full dense ranking permutations match for all four queries. The unchanged hybrid engine was also replayed against the before/after frozen real vectors with the same synthetic metadata, lexical/identifier index and access groups: **all rankings and scores match**. Top results are c0 (CI/FI-CA), c2 (charging), c3 (dunning), c1 (subscription contracts). No production retrieval-quality or live-provider accuracy claim is made.
* Ruff F/E9 across `backend`, compilation of changed Python files, `pip check` and `git diff --check` passed; relevant source/test diffs were reviewed. A production Docker image build and Linux runtime were not exercised.
* Earlier interrupted attempts are not passes: initial process launch ran out of memory; sandbox networking blocked a probe; the host then ran out of system-drive space. One early online probe failed before Normalize with a generic `AutoProcessor` error whose underlying tokenizer exception the library suppresses. After space/network availability was restored, direct tokenizer loading and both original/fixed models passed with the same installed packages. No persistent dependency failure or need for a dependency change was reproduced. No owner files/cache were deleted to unblock work.
* Test-harness corrections were completed before the passing runs: workspace pytest basetemp, patching the actual module rather than the lazy singleton, assigning the queue fixture's task ID, unique ingestion text to avoid warming another test's content cache, and distinct concurrent users to honor the per-user limit.

## Counts and performance

| Measurement | Before | After | Evidence scope |
| --- | --- | --- | --- |
| Successful BGE initializations in paired repeated-encoding probe | 1 | 1, including four additional concurrent encodes | Actual weights; sequential requests already reused the old service |
| Eight simultaneous cold profile calls, one shared service | 8 constructions | 1 construction | Delayed fake encoder, original versus fixed source |
| Eight simultaneous cold profile calls, eight service instances | 8 constructions | 1 construction | Delayed fake encoder |
| A/B/A profile switching | 3 constructions | 2 constructions | Delayed fake encoder |
| Actual Hugging Face HTTP exchanges over the probe window | **11** | **0** | Instrumented `httpx` and installed Hub's `httpx2` HTTP transports |
| Exact `2_Normalize/config.json` requests | **1 HEAD, 404** | **0** | Actual baseline network response |
| Constructor time, cached weights/process-cold model | 3.599 s | 2.537 s | One paired local sample; 29.5% lower |
| First eight-document encode including loading | 4.236 s | 3.229 s | Same paired sample; 23.8% lower |
| Warm four-query batch, median of three | 243.234 ms | 244.662 ms | Essentially unchanged, +0.6%; no inference-speed claim |
| Four concurrent fixed single-query encodes | not measured | 0.660 s | One shared encoder; serial execution lock |
| Same-batch vector max absolute difference | reference | **0.0** | 8 document and 4 query vectors, 1024 float32 components each |
| Minimum corresponding dot product | reference | 0.99999988 | Float32 normalized vectors; no compatibility drift |
| Dense full-ranking agreement / top-1 agreement | reference | **100% / 100%** | Four queries over eight synthetic texts |
| Hybrid rankings and scores | reference | **identical** | Real frozen vectors replayed through actual hybrid engine |
| Required-file remote repair | delegated to library | 1 snapshot download invocation | Synthetic missing-artifact tests; a large cold remote download was not forced |

The 11 baseline exchanges include optional safetensors probing, model metadata/commits/discussions and conversion discovery, tokenizer template discovery, and the Normalize lookup. The exact requested pin has `pytorch_model.bin`; loading by local path prevents these optional network operations without changing which pinned weights are loaded. HTTP counts are exchanges over the measured load/repeated-encode window, not claims about lifetime traffic from unrelated services. Timing is a small local comparison, not a production load benchmark or an OS-cold-disk benchmark.

Raw local evidence is ignored: `scratch/embedding-before.json`, `scratch/embedding-after.json`, their `.npz` vectors, `scratch/hf404-race.json`, `scratch/hf404-hybrid.json`, and pytest XML/logs. Probe scripts are also in `scratch`. The original service was copied before edits, so the before measurement did not silently use the fixed code. The initial counter incorrectly covered only `httpx`; the reported 11/0 measurements were rerun after instrumenting both HTTP libraries and exclude that invalid first count.

## Operating and remaining scope

Normal runtime needs no reindex, migration, model-pin change or configuration change: restart/rebuild the backend under the normal owner-controlled deployment process to adopt the code. A valid cache uses no Hub network regardless of whether remote fallback is enabled. For strict offline operation use `EMBEDDING_ALLOW_REMOTE_DOWNLOAD=false` or the existing offline environment controls. Missing required files then fail closed; optional Normalize config remains absent and valid. Remote fallback does not attempt to repair corrupt model contents or deserialization bugs.

To repeat real boundary tests, set `RUN_CACHED_EMBEDDING_TESTS=1` and run the two new lifecycle API/ingestion tests against an explicitly isolated `TEST_DATABASE_URL` whose database name ends `_test`. Prepopulate the normal cache for the unchanged baseline and pinned BGE-M3. The opt-in fixture forbids network. The ordinary test suite skips these heavy variants.

At the time of this initial investigation, production image rebuild/Linux verification,
a fresh multi-gigabyte download and live provider/corpus quality checks were outside
the completed evidence. The subsequent [production verification report](PRODUCTION_VERIFICATION_2026-12-04.md)
records successful locked Linux image/cache provisioning and offline parity checks;
live provider/corpus acceptance remains open. No commit or push without approval.
