# Embedding Architecture — Production Audit

**Date:** 2026-12-08  **Scope:** `revclyra-` checkout at `622422b` (clean working tree)  **Type:** audit only. No source, configuration, database, model-cache or dependency changes were made.

> **Status (2026-12-09).** This document records the audit-time state. The remediation of these findings, with what was implemented, verified, deferred or not recommended, is in [EMBEDDING_PRODUCTION_REMEDIATION_REPORT.md](EMBEDDING_PRODUCTION_REMEDIATION_REPORT.md). §8 and §10.4 were completed afterwards with remediation-session measurements, because the audit-time retrieval run did not finish.

All paths are relative to `revclyra-/`. Each finding is labelled:

- **[V] Verified:** read in code or measured in this session.
- **[I] Inferred:** follows from verified facts but was not observed at runtime.
- **[U] Unverified:** could not be checked; see §18.

---

## 1. Executive summary

The admin screen's three statements are **configuration echoes, not runtime introspection** ([backend/app/api/rag_inspect.py:42-51, 68-85](../backend/app/api/rag_inspect.py)). The endpoint returns `settings.RAG_DENSE_EMBEDDING_PROFILE`, `settings.EMBEDDING_MODEL` and `settings.EMBEDDING_DIM`. It never asks whether a model loaded, which revision is on disk, or how many stored vectors match. [V]

What the code actually does when `RAG_DENSE_EMBEDDING_PROFILE=bge_m3`:

| Concern | Reality |
|---|---|
| Dense retrieval (query + document side) | **BAAI/bge-m3 @ `5617a9f6…`**, 1024-d, CLS pooling, L2-normalised. Sentence Transformers 6.2.0 on **PyTorch 2.15 CPU, FP32**. Document vectors live in the sidecar table `chunk_embeddings`. [V] |
| `document_chunks.embedding` (NOT NULL, 384-d) | **MiniLM (`all-MiniLM-L6-v2`)** is still computed for every chunk at ingestion. Under `bge_m3` it is **not used for ranking**; it is kept for schema and rollback. [V] |
| Chat memory (store + recall) | MiniLM, 384-d, `messages.embedding`. [V] |
| BRIM relevance gate | MiniLM. It is **loaded eagerly at import time**, but only the GitHub-repo feature uses it, and that feature is **off by default**. [V] |
| ONNX Runtime | **Not used for embeddings.** It is installed only for RapidOCR. ONNX FP32 for BGE-M3 was benchmarked and planned on 2026-11-28 but **never implemented**. [V] |
| FastEmbed | **Not installed** in the lock or the image. The code still tries it first for the base model, which is a latent silent-runtime-switch hazard. [V] |
| pgvector | Used only as **storage**. All similarity search is an in-process NumPy matrix product. The two HNSW indexes are never used by any query. [V] |

**Verdict.** The dual-model design is internally consistent and well guarded: sidecar provenance checks, dimension check constraints, and fail-loud chat retrieval. It is **not production-ready at the declared container sizes and concurrency** for these reasons:

1. BGE-M3 query embedding is serialised per process, with a measured ceiling of about 5 QPS. At 8 concurrent questions, p95 is 2.45 s and p99 is 3.66 s.
2. The API process holds both models (measured peak RSS 2.54 GB before any corpus index) inside a 3 GB container limit.
3. The base model's revision is unpinned.
4. The relevance thresholds were tuned before BGE-M3 and were never re-calibrated for it.
5. No SME-validated retrieval gold set exists.

**Recommendation: Option A (keep the dual-model architecture), with targeted fixes (§14). No model migration and no re-embedding.** ONNX FP32 (Option B) is the most promising performance step. It could not be benchmarked in this session without installing or downloading components (§10). Treat it as a gated experiment, not a decision.

---

## 2. Actual active embedding models

| Role | Model | Revision | Dim | Pooling | Max seq | Normalisation | Source |
|---|---|---|---|---|---|---|---|
| Base / legacy | `sentence-transformers/all-MiniLM-L6-v2`. The config default is the full id; `.env.example` and the Docker arg use the short id `all-MiniLM-L6-v2`. | **Not pinned in code** (`"unrecorded-local-baseline"`). The image holds `1110a243fdf4706b3f48f1d95db1a4f5529b4d41`. | 384 | mean | 256 | ST `Normalize` module, then manual L2 again | [config.py:258-263](../backend/app/config.py), [embedding_profiles.py:19-25](../backend/app/services/embedding_profiles.py), [embedding_service.py:26-48](../backend/app/services/embedding_service.py) |
| Dense profile `bge_m3` | `BAAI/bge-m3` | `5617a9f61b028005a4858fdac845db406aefb181` (pinned) | 1024 | CLS | 8192 | `normalize_embeddings=True`, then manual L2 | [embedding_profiles.py:26-31](../backend/app/services/embedding_profiles.py), [embedding_service.py:162-216](../backend/app/services/embedding_service.py) |
| Optional cross-encoder (off) | `cross-encoder/ms-marco-MiniLM-L-6-v2` | unpinned | n/a | n/a | default | n/a | [config.py:318, 331](../backend/app/config.py), [rag_stages/cross_encoder.py:22-31](../backend/app/services/rag_stages/cross_encoder.py) |
| Defined, inactive | `BAAI/bge-small-en-v1.5` | `5c38ec7c…` | 384 | CLS | 512 | as BGE-M3 | [embedding_profiles.py:32-39](../backend/app/services/embedding_profiles.py) |

The `Transformer → Pooling → Normalize` module graphs, pooling modes, dtype and max sequence lengths above were **measured** by loading both models from the production image (§10.1). [V]

The image `revclyra-production-verify-backend:20261204-final` (built 2026-12-04) contains `/opt/hf-cache` with exactly MiniLM and BGE-M3 (2.4 GB) and `HF_HUB_OFFLINE=1`. Having BGE-M3 baked in proves the image was built with `RAG_DENSE_EMBEDDING_PROFILE=bge_m3` ([backend/Dockerfile:41-47](../backend/Dockerfile)). [V] Whether that image is the one serving the screen you saw is [U].

## 3. Actual active inference runtimes

| Runtime | Status | Evidence |
|---|---|---|
| Sentence Transformers 6.2.0 + PyTorch 2.15.0+cpu | **Active for both models.** Device `cpu`, `float32`, 4 intra-op threads by default (one per physical core). | Lock pins; `pip list` in the image; measured load [V] |
| Hugging Face Transformers 5.22.1 / tokenizers 0.23.3 | Active underneath ST. Also used directly by `AutoTokenizer` as a fallback tokenizer for token-aware chunking, which is off by default. | [document_service.py:18-42](../backend/app/services/document_service.py) [V] |
| FastEmbed | **Absent** from the lock and the image. The code's **first choice** for the base model: `from fastembed import TextEmbedding` raises `ImportError`, then ST is used. | [embedding_service.py:27-37](../backend/app/services/embedding_service.py) [V] |
| ONNX Runtime 1.31.1 | Installed, **used only by RapidOCR**. No embedding code path imports it. `onnx`/`onnxscript` are absent, so models cannot be exported in the runtime. The loader deliberately skips `onnx/*` files. | [requirements.txt](../backend/requirements.txt), [embedding_model_loader.py:140-144](../backend/app/services/embedding_model_loader.py), measured import probe [V] |
| ONNX FP32 / INT8 for embeddings | **Not implemented.** Only a benchmark and plan exist. | [docs/superpowers/specs/2026-11-28-embedding-throughput-benchmark.md](superpowers/specs/2026-11-28-embedding-throughput-benchmark.md), [plans/2026-11-28-bge-m3-embedding-throughput.md](superpowers/plans/2026-11-28-bge-m3-embedding-throughput.md) [V] |
| OpenVINO, TEI, FlagEmbedding | Not present. | grep and image `pip list` [V] |
| GPU | None. The image uses the CPU wheel; the Dockerfile comment says "the backend never uses a GPU". | [Dockerfile:22-24](../backend/Dockerfile) [V] |

**Fallback behaviour**

- **Base model: FastEmbed → ST.** A failure of either is fatal for the call (`RuntimeError`). It is *safe today only because fastembed is not installed*. If anyone later installs `fastembed` (for example via a transitive dependency), the base model silently switches to FastEmbed's ONNX MiniLM. Its vectors are close but not bit-identical, and nothing records the runtime. See issue **H-4**. [V code / I consequence]
- **BGE-M3: no runtime fallback.** A load or encode failure raises. In chat this fails the question; there is no silent lexical degradation. In RFP generation it silently degrades to lexical-only retrieval (`lexical_fallback_on_embedding_error`, [rfp_generation_service.py:596-597](../backend/app/services/rfp_generation_service.py)). [V]
- **Relevance gate:** if MiniLM fails at import, the anchors become **zero vectors** and only an error is logged ([brim_relevance_gate.py:152-163](../backend/app/retrieval/brim_relevance_gate.py)). Every anchor similarity is then 0, so every candidate repository chunk is dropped. [V]

## 4. Model responsibility mapping

These are for `RAG_DENSE_EMBEDDING_PROFILE=bge_m3`. With `minilm`, every "BGE-M3" row becomes MiniLM, using the 384-d core column.

| Operation | Model actually executed | Batch | Entry point (file:line) | Notes |
|---|---|---|---|---|
| Document ingestion: chunk vectors (core column) | MiniLM | outer 64 (`EMBED_BATCH_SIZE`), ST internal 16 | [ingestion/executor.py:116-130](../backend/app/ingestion/executor.py), [embedding_service.py:89-138](../backend/app/services/embedding_service.py) | Always runs, whatever the profile [V] |
| Document ingestion: profile vectors (sidecar) | BGE-M3 | 64 outer, 8 internal | [executor.py:474-493](../backend/app/ingestion/executor.py), [embedding_storage.py:8-28](../backend/app/services/embedding_storage.py) | Only when profile ≠ minilm [V] |
| Legacy synchronous ingest | MiniLM + BGE-M3 sidecar | same | [ingestion/ingest.py:309, 366-371](../backend/app/ingestion/ingest.py) | Bulk insert is disabled under BGE [V] |
| Parent/child chunk embedding | **Not implemented.** Chunks are flat. "Siblings" are merged at query time from the same page. | n/a | [retrieval_service.py `merge_same_page_siblings`](../backend/app/services/retrieval_service.py) | [V] |
| Query embedding (dense) | BGE-M3, no query prefix | 1 (or batch of aspects) | [retrieval_service.py:511-544](../backend/app/services/retrieval_service.py) | [V] |
| Dense semantic retrieval | NumPy `matrix @ q` over the in-memory 1024-d sidecar matrix | n/a | [retrieval_service.py:407-473, 679-687](../backend/app/services/retrieval_service.py) | Not pgvector [V] |
| Hybrid retrieval | Dense + BM25 + exact identifier + RRF | n/a | [retrieval_service.py:546-740, 917-1150](../backend/app/services/retrieval_service.py) | [V] |
| Chat memory storage | MiniLM (`messages.embedding`, 384-d) | 1 | [api/messages.py:775, 863, 1024, 1331, 1345](../backend/app/api/messages.py), [conversation_memory_service.py:522-532](../backend/app/services/conversation_memory_service.py) | Synchronous in the request; a failure stores `None` and logs a warning [V] |
| Chat memory retrieval | MiniLM; Python dot product over candidates | 1 | [conversation_memory_service.py:360-400](../backend/app/services/conversation_memory_service.py) | Model/version string equality filter [V] |
| Relevance / scope gating (BRIM gate) | MiniLM anchors | 7 anchors | [brim_relevance_gate.py:152-255](../backend/app/retrieval/brim_relevance_gate.py) | Only for GitHub repo chunks, off by default [V] |
| SAP / BRIM scope decision for questions | **No embedding.** LLM intent analyser plus rules. | n/a | [rag_service.py:1866-1950](../backend/app/services/rag_service.py) | [V, agent trace] |
| Corrective retrieval | BGE-M3, via `retrieve` → `hybrid_search` | n/a | [rag_service.py:589-593](../backend/app/services/rag_service.py), `rag_stages/corrective_retrieval.py:80-189` | 1 round, 3 s optional budget [V, agent trace] |
| Document similarity / discovery | **No embedding.** LLM plus string matching. | n/a | `services/document_discovery.py:387` | [V, agent trace] |
| RFP evidence retrieval | BGE-M3 via `rag_service.process_query`, strict grounding, **lexical fallback on embedding error** | n/a | [rfp_generation_service.py:596-597](../backend/app/services/rfp_generation_service.py) | [V] |
| Reranking (`rerank_kb`) | **No embedding.** Lexical and rule boosts on the calibrated score. | n/a | [reranking_service.py:29-205](../backend/app/services/reranking_service.py) | [V] |
| Cross-encoder rerank | ms-marco MiniLM CE, **disabled**, and **not baked into the image** | head 20 | [cross_encoder.py](../backend/app/services/rag_stages/cross_encoder.py) | Enabling it in Docker fails closed (`local_files_only`) and silently keeps the order [V/I] |
| Web (SAP docs) ingestion | **No embedding** is written (`web_doc_chunks.embedding` is NULL), and nothing in the app queries that table | n/a | `retrieval/sap_web_doc_ingest.py:386-405` | [V, agent trace] |
| GitHub repo store | MiniLM write and in-memory query | n/a | [repo_store.py:123, 184](../backend/app/retrieval/repo_store.py) | Off by default [V] |
| Answer/claim validation | **No embedding.** Lexical plus identifier registry. | n/a | `grounding_service.py`, `sap_identifier_validator.py`, [transaction_guard.py](../backend/app/services/transaction_guard.py) | [V] |

## 5. Configured versus runtime configuration

| Setting | Configured (code default) | `.env.example` / prod Compose | Effective in prod image | Displayed on admin screen | Comment |
|---|---|---|---|---|---|
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | `all-MiniLM-L6-v2` | Whatever `.env` sets. Both forms resolve to the same HF repo. | `sentence-transformers/all-MiniLM-L6-v2`, so the serving env either has no `EMBEDDING_MODEL` or uses the long form [I] | **String identity**: see H-3 |
| `EMBEDDING_DIM` | 384 (env-overridable via pydantic-settings) | 384 | 384 | 384 | Display echoes the setting, not the model output |
| `RAG_DENSE_EMBEDDING_PROFILE` | `minilm` | `minilm` | `bge_m3` ([U] serving env; the image build arg was bge_m3) | `bge_m3` | |
| `EMBEDDING_ALLOW_REMOTE_DOWNLOAD` | True | not set | True, but `HF_HUB_OFFLINE=1` in the image overrides it | n/a | Dev machines without `HF_HUB_OFFLINE` may hit the Hub for missing files |
| `CROSS_ENCODER_RERANK_ENABLED` | False | False | False | n/a | Model not baked |
| `REFERENCE_MODE_ENABLED` | True | n/a | True | n/a | Affects validation (§8) |
| Torch threads (API) | not set, so torch default 4 | n/a | 4 | n/a | The worker calls `configure_worker_torch_threads` ([worker.py:75](../backend/app/ingestion/worker.py)) |

The admin hint "Base model: stored chunk vectors, chat memory and the relevance gate" ([AdminSystemPage.tsx:28-29](../frontend/src/pages/admin/AdminSystemPage.tsx)) is **partly misleading under `bge_m3`**. The base model's stored chunk vectors are not used for ranking, and the relevance gate is dormant unless repository sources are enabled. [V]

This checkout contains **no `.env` and no `.venv`**. The sibling folder `D:\New folder\SAP_BRIM_Ai` is a different variant on branch `chore/production-cleanup-env-2026-12-04`: Voyage provider, `EMBEDDING_DIM=2048`, migrations 0026–0027, uncommitted changes. It owns the only local Postgres (`sap_assistant_postgres`, port 5434). `scripts/dev/start-backend.ps1` defaults to port 5434, so **running this checkout in dev would attach it to a database migrated past its own head (0025) with a different embedding schema.** [V files / I consequence]

## 6. Database vector compatibility analysis

| Table.column | Type | Writer model | Reader | Index | Provenance |
|---|---|---|---|---|---|
| `document_chunks.embedding` | `vector(EMBEDDING_DIM)` = 384, NOT NULL | MiniLM | in-memory index ([retrieval_service.py:316-330](../backend/app/services/retrieval_service.py)) | HNSW cosine ([database.py:111-116](../backend/app/database.py)), **unused** | `embedding_model`, `embedding_version` strings; **no revision** |
| `chunk_embeddings.embedding` | `vector` (untyped) plus `CHECK dimensions IN (384,1024)` and `CHECK vector_dims(embedding)=dimensions` | profile model (BGE-M3) | in-memory profile matrix ([retrieval_service.py:420-450](../backend/app/services/retrieval_service.py)) | none (an untyped vector cannot be HNSW-indexed) | `embedding_key`, `model_name`, `model_revision`, `embedding_version`, `dimensions`, `preprocessing` ([0019 migration](../backend/migrations/versions/0019_chunk_embedding_profiles.py)) |
| `messages.embedding` | `vector(384)` | MiniLM | Python loop | HNSW cosine ([0001_baseline.py:49-50](../backend/migrations/versions/0001_baseline.py)), **unused** | model/version strings, set by an ORM event ([models/message.py:42-45](../backend/app/models/message.py)) |
| `ingestion_staged_chunks.embedding` | `vector(384)` ([0021:100](../backend/migrations/versions/0021_ingestion_queue.py)) | MiniLM | promote step | none | n/a |
| `github_repo_chunks.embedding` | `vector(384)` NOT NULL | MiniLM | in-memory | none | none |
| `web_doc_chunks.embedding` | `vector(384)` nullable | **never written** | **never read** | none | none |

**Answers to §4 of the brief**

- **Independent storage:** yes. 384-d MiniLM vectors stay in the core column; 1024-d BGE-M3 vectors are in a separate table keyed by `(chunk_id, embedding_key)`. [V]
- **Query/document model compatibility:**
  - The profile path rejects any sidecar row whose model, revision, version or preprocessing differs, or whose dimensions or norms are invalid ([retrieval_service.py:435-450](../backend/app/services/retrieval_service.py)). It logs a warning when coverage is incomplete (451-455). [V]
  - The core path checks `embedding_model`/`embedding_version` **string equality** against the running setting ([retrieval_service.py:369-372](../backend/app/services/retrieval_service.py)). [V]
- **Revisions tracked:** sidecar yes; core column and messages **no**. MiniLM is also unpinned at build time, so a rebuild can fetch a newer upstream commit with no record. [V]
- **Normalisation and metric:** consistent. Every vector is L2-normalised on write and again on read; the metric is the dot product (= cosine). The HNSW indexes use `vector_cosine_ops`, which would be consistent if they were ever used. [V]
- **Profile switching:**
  - Vectors cannot be mixed: the query cache and result cache are keyed by profile and model identity ([retrieval_service.py:497-541, 573-577](../backend/app/services/retrieval_service.py)).
  - Switching **does** change the ingestion processing signature (`ep=<profile>`, [incremental.py:23-31, 84-91](../backend/app/ingestion/incremental.py)). The next "process all" marks **every** document `config_changed` and fully re-ingests it: re-extract, re-chunk, re-embed MiniLM *and* BGE. The cheaper sidecar-only path, `scripts/backfill_embedding_profile.py`, is resumable via `embedding_backfill_runs`.
  - Issue M-2. [V]
- **Missing or partial vectors:** handled at query time. Chunks without a compatible sidecar row are **excluded from the dense channel only**; BM25 and the identifier channel still see them. The only signal is a log warning. It is not on the admin screen. [V]
- **Silent model fallback in retrieval:** none in chat. RFP falls back to lexical-only (§3). [V]
- **Live coverage and stored dimensions:** **not verified**. No database compatible with this checkout was reachable (§18). [U]

**Read-only SQL to run on the serving database** (not executed here):

```sql
SELECT embedding_model, embedding_version, vector_dims(embedding) AS dims, count(*) FROM document_chunks GROUP BY 1,2,3;
SELECT embedding_key, model_name, model_revision, embedding_version, dimensions, preprocessing, count(*) FROM chunk_embeddings GROUP BY 1,2,3,4,5,6;
SELECT count(*) AS chunks_without_bge FROM document_chunks dc WHERE NOT EXISTS (
  SELECT 1 FROM chunk_embeddings ce WHERE ce.chunk_id = dc.id AND ce.embedding_key = 'bge_m3'
  AND ce.model_revision = '5617a9f61b028005a4858fdac845db406aefb181');
SELECT embedding_model, embedding_version, count(*) FILTER (WHERE embedding IS NOT NULL) AS with_vec, count(*) FROM messages GROUP BY 1,2;
SELECT version, count(*) FROM documents GROUP BY 1;  -- processing signatures (ep=… changes force re-ingestion)
SELECT version_num FROM alembic_version;
```

## 7. Actual architecture diagram (as implemented, profile `bge_m3`)

```
                    ┌──────────────────────────── INGEST-WORKER container (same image) ─────────────────────────┐
 upload / KB file → │ parser sandbox (PyMuPDF / RapidOCR via onnxruntime)                                        │
                    │   → clean_knowledge_text → annotate_sections → char chunker 1200/200 (token chunker OFF)   │
                    │   → MiniLM ST/PyTorch FP32 (mean, 256 tok, TRUNCATES) ──► ingestion_staged_chunks(384)     │
                    │   → _promote: BGE-M3 ST/PyTorch FP32 (CLS, 8192) under EMBED_LOCK, background lease renew  │
                    │        → document_chunks.embedding(384, NOT NULL, unused for ranking under bge_m3)         │
                    │        → chunk_embeddings(1024, key=bge_m3, rev/version/preproc recorded)                  │
                    └──────────────────────────────────────────────┬────────────────────────────────────────────┘
                                                                   │ PostgreSQL 16 + pgvector 0.8.7 (storage only;
                                                                   │ HNSW indexes on chunks/messages never queried)
 ┌──────────────────────────────────────────── BACKEND (API) container ─┴───────────────────────────────────────────┐
 │ import time: BRIM relevance gate → loads MiniLM, embeds 7 anchors (≈5–9 s)                                          │
 │ startup: background build of in-memory index = all chunks: 384 matrix + BM25 postings + identifier index;          │
 │          then 1024 profile matrix from chunk_embeddings. BGE-M3 model is NOT preloaded (first question pays ~7 s). │
 │                                                                                                                    │
 │ question → identity / memory-intent shortcuts (memory recall: MiniLM)                                              │
 │          → intent analyser (LLM) → scope gate (rules + LLM, no embeddings)                                         │
 │          → aspect split → per aspect / batch:                                                                       │
 │               query → BGE-M3 (no prefix, serialized RLock, ~180 ms) ─► NumPy dense top-60   ┐                    │
 │               BM25 over full corpus (k1/b, identifier ×1.4) ────────────────────────────────┼─► RRF k=60           │
 │               exact identifier index (tech_ids + token index, prefix expansion) ────────────┘  w 1.0/0.85/1.30   │
 │               → near-dup suppression → calibrated score 0.60·cos+0.25·cov+0.10·id+0.05·phrase                     │
 │          → rerank_kb (lexical/rule boosts; cross-encoder OFF) → internal confidence → evidence quality             │
 │          → corrective retrieval (≤1 round, same BGE path) → web fallback (Tavily) if match < 0.70                  │
 │          → evidence selection (lexical) → evidence prep (context packer OFF) → answer-style router                 │
 │          → LLM generation → grounding verify (lexical + identifier registry)                                       │
 │          → REFERENCE MODE: transaction_guard removes sentences with unverified T-codes + user note                 │
 │          → store messages (+ MiniLM embedding of user and assistant text)                                          │
 └────────────────────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

Stage references: [rag_service.py:2091-2596](../backend/app/services/rag_service.py), [retrieval_service.py:546-1150](../backend/app/services/retrieval_service.py), [reranking_service.py:29-205](../backend/app/services/reranking_service.py), [rag_service.py:907-972](../backend/app/services/rag_service.py). [V]

## 8. SAP BRIM retrieval accuracy findings

> **Provenance of this section.** The audit-time retrieval run (2026-12-08) did not complete: its container exited at 640/746 BGE-M3 document encodes. The measurements below come from the remediation session on **2026-12-09**, on the same 746-chunk stand-in corpus, with the code at that time. Full method, per-case data and limits are in [SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md](SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md). [V]

**Evaluation set:** [backend/evaluation/datasets/sap_brim_identifier_retrieval_v1.jsonl](../backend/evaluation/datasets/sap_brim_identifier_retrieval_v1.jsonl). It has 44 cases (22 dev / 22 held-out):
- 24 purpose → identifier: 12 T-codes × 2 phrasings;
- 10 exact-identifier;
- 2 multi-identifier;
- 8 out-of-domain.

Purposes were verified against public SAP object catalogues. Labels are **agent-verified, pending SME review**.

| Mode (answerable, n=36) | MiniLM hit@1 / hit@5 / MRR@10 | BGE-M3 hit@1 / hit@5 / MRR@10 |
|---|---|---|
| Dense only | 0.472 / 0.806 / 0.632 | 0.500 / 0.750 / 0.623 |
| Hybrid (dense + BM25 + identifier, RRF) | 0.778 / 0.917 / 0.848 | 0.778 / 0.944 / 0.840 |
| Hybrid + `rerank_kb` (production order) | 0.778 / 0.944 / 0.861 | **0.861 / 0.944 / 0.906** |
| Lexical only (dense channel disabled) | 0.833 / 0.972 / 0.889 | same corpus and code path: 0.833 / 0.972 / 0.889 |

Findings:
1. **Exact identifier queries are solved by the identifier and BM25 channels.** Hybrid hit@1 is 1.0 for both profiles; dense alone reaches 0.6 (MiniLM) and 0.7 (BGE-M3). [V]
2. **The weak category is purpose → identifier** ("which transaction reverses an FI-CA document?"). Reranked hit@1 is 0.79 for BGE-M3, 0.67 for MiniLM and 0.75 for lexical only. On this identifier-heavy set, BGE-M3 adds about +0.03 hit@1 over lexical only in the production order. That is a small gain on 36 cases, not a significant one. [V]
3. **H-5 is confirmed for raw cosine but does not reach the gate.**
   - BGE-M3 assigns out-of-domain questions raw cosines up to **0.49**; MiniLM's maximum is 0.21. Its answerable minimum is 0.51; MiniLM's is 0.43.
   - The thresholds act on the *calibrated* score (0.60·cos + 0.25·coverage + 0.10·identifier + 0.05·phrase), and after `rerank_kb` that score separates the classes for both profiles. At 0.60 it accepts 94 % of answerable and **0 %** of out-of-domain cases.
   - No threshold change is therefore justified by this data. Per-profile overrides now exist (`RAG_PROFILE_THRESHOLDS`) for when an SME-reviewed set says otherwise. [V]
4. **Knowledge-base content, not the embedding runtime, causes the remaining wrong answers.**
   - `00_Master_All_SAP_TCodes.pdf` (p.37) lists `COMM_PRODUCT` as a T-code. Public SAP catalogues list it as the CRM product **table**; the transaction is `COMMPR01`.
   - Purpose questions also fail where the KB text never states the purpose in the user's words.
   - See [KNOWLEDGE_BASE_INTEGRITY_REPORT.md](KNOWLEDGE_BASE_INTEGRITY_REPORT.md). [V]
5. **Runtime has no effect on ranking.**
   - ONNX FP32 vectors match PyTorch for both models: minimum cosine 0.9999998, top-10 overlap 1.0.
   - The pgvector exact and HNSW backends reproduce the in-memory metrics exactly on this corpus. [V]

## 9. Production reliability findings

Severity: **C** critical, **H** high, **M** medium, **L** low.

| ID | Sev | Finding | Evidence |
|---|---|---|---|
| H-1 | **H** | **BGE-M3 query embedding is a per-process serialisation point.** Measured at 1/4/8 concurrent requests: p50 171/795/1,071 ms, p95 199/1,210/2,450 ms, p99 3,660 ms at 8. Throughput is flat at about 5 QPS. `MAX_CONCURRENT_ANSWERS=16`, and multi-aspect, corrective and hop queries each add embeds. There is no timeout around the embed. | `model_runtime(...).lock` held during `encode` ([embedding_service.py:197-201](../backend/app/services/embedding_service.py)); §10.3 [V] |
| H-2 | **H** | **Memory headroom.** API process with both models: peak RSS **2.54 GB** measured without any corpus index. The full-KB index (about 31.8k chunks: 384-d + 1024-d matrices + per-chunk `Counter`s and metadata) comes on top. The Compose default is `BACKEND_MEMORY=3g` and `INGEST_WORKER_MEMORY=3g`. The 2026-12-04 verification states "tested API/worker 5 GiB … Compose 3 GiB defaults not certified". OOM-kill risk under load or a rebuild. | [docker-compose.prod.yml:151-154, 224-227](../docker-compose.prod.yml), [NEXT_SESSION.md:53](engineering-memory/NEXT_SESSION.md), §10.1 [V measured / I for full corpus] |
| H-3 | **H** | **Base-model compatibility depends on a raw string.** `EMBEDDING_MODEL="all-MiniLM-L6-v2"` and `"sentence-transformers/all-MiniLM-L6-v2"` load the same weights but compare unequal. Changing the form in `.env` (the template and the code default disagree) makes every stored chunk `embedding_compatible=False`: dense retrieval goes silent under `minilm`, chat-memory vectors are ignored, and incremental ingestion re-ingests every document as `embedding_mismatch`. | [config.py:258](../backend/app/config.py) vs [.env.example:175](../.env.example) / [docker-compose.prod.yml:105](../docker-compose.prod.yml); [retrieval_service.py:369-372](../backend/app/services/retrieval_service.py); [conversation_memory_service.py:388-392](../backend/app/services/conversation_memory_service.py); [incremental.py:102-114](../backend/app/ingestion/incremental.py) [V] |
| H-4 | **H** | **Silent runtime switch hazard.** The base model tries FastEmbed (ONNX) *before* ST. Installing `fastembed`, even transitively, switches the runtime with no config change, no provenance change and different numerics, and FastEmbed downloads from its own CDN unless pre-cached (the image is offline, so that load fails and falls back; on dev hosts it reaches the network). | [embedding_service.py:27-37](../backend/app/services/embedding_service.py) [V code / I impact] |
| H-5 | **H** | **Thresholds not calibrated for BGE-M3.** One global `SIMILARITY_THRESHOLD` 0.60, `INTERNAL_EVIDENCE_THRESHOLD` 0.70 and `DOCUMENT_MATCH_THRESHOLD` 0.70 apply to a score that is 60 % raw cosine of *whichever* profile is active. BGE-M3 and MiniLM have different cosine distributions (§8). This drives web fallback and thin-evidence decisions. | [config.py:271-278](../backend/app/config.py), [retrieval_service.py:1122-1125](../backend/app/services/retrieval_service.py), [rag_service.py:1031](../backend/app/services/rag_service.py) [V code / see §8 for measured distributions] |
| M-1 | M | **MiniLM revision unpinned.** The Docker build resolves the current `main` when there is no cache. Core vectors record only `"1"`. A rebuild can change base vectors silently. | [embedding_profiles.py:21-22](../backend/app/services/embedding_profiles.py), [Dockerfile:34-38](../backend/Dockerfile) [V] |
| M-2 | M | **A profile change forces full re-ingestion,** not a sidecar backfill (`ep=` in the processing signature). | [incremental.py:23-31, 84-91](../backend/app/ingestion/incremental.py) [V] |
| M-3 | M | **No model integrity verification** beyond file presence (`validate_snapshot`). No hash check. The BGE-M3 weights load from `pytorch_model.bin` (pickle) rather than safetensors. | [embedding_model_loader.py:72-112](../backend/app/services/embedding_model_loader.py); image listing [V] |
| M-4 | M | **The first question after each restart pays the BGE-M3 cold load** (measured about 7.0–7.3 s), and other questions queue behind it. Readiness (`/health`) checks only DB and Redis, not model load or index completeness. | [main.py:48-80, 283-320](../backend/app/main.py) [V] |
| M-5 | M | **MiniLM truncation.** 256-token limit vs the 1,200-char chunker: on the test corpus 61.5 % of chunks exceed 256 tokens and 19 % of tokens are dropped (the 2026-11-28 full-KB scan: 19.3 % / 7.4 %). This matters for chat memory, the gate and `minilm` fallback/rollback quality; it does not affect BGE-M3 ranking. | §10.2 [V] |
| M-6 | M | **Relevance-gate init at import.** Any import of `backend.app.retrieval.*` loads MiniLM (about 5–9 s) in every process, including the ingestion worker. A failure yields zero anchors, so every repo chunk is dropped, logged once. | [retrieval/__init__.py:9](../backend/app/retrieval/__init__.py), [brim_relevance_gate.py:126-127, 152-163](../backend/app/retrieval/brim_relevance_gate.py); smoke test [V] |
| M-7 | M | **RFP generation silently degrades to lexical-only** when the query embedding fails (logged at INFO). The RFP evidence quality then differs from chat with no visible flag. | [rfp_generation_service.py:596-597](../backend/app/services/rfp_generation_service.py), [retrieval_service.py:605-615](../backend/app/services/retrieval_service.py) [V] |
| M-8 | M | **Incomplete sidecar coverage is visible only in logs.** Chunks without BGE vectors drop out of the dense channel. | [retrieval_service.py:451-455](../backend/app/services/retrieval_service.py) [V] |
| M-9 | M | **8 torch threads are slower than 4 inside the 8-vCPU Docker VM** (BGE-M3 docs 1,451 vs 1,094 ms/chunk; MiniLM 58.5 vs 30.2). This contradicts the 2026-11-28 host result, so thread tuning must be measured on the target host. | §10.2 [V] |
| L-1 | L | Duplicate MiniLM weights (`model.safetensors` + `pytorch_model.bin`) and BGE-M3 `colbert_linear.pt`/`sparse_linear.pt` are baked but unused. | image listing [V] |
| L-2 | L | Unused HNSW indexes cost write time and disk on every chunk and message insert. | [database.py:111-116](../backend/app/database.py), [0001_baseline.py:50](../backend/migrations/versions/0001_baseline.py) [V] |
| L-3 | L | The cross-encoder can be enabled by a flag but is not baked, so in Docker it fails closed with a single warning. | [cross_encoder.py:22-74](../backend/app/services/rag_stages/cross_encoder.py), [Dockerfile:34-47](../backend/Dockerfile) [V/I] |
| L-4 | L | Chat-memory recall computes cosine in pure Python per candidate. Acceptable at current history sizes. | [conversation_memory_service.py:384-396](../backend/app/services/conversation_memory_service.py) [V] |

**Confirmed adequate [V]**

- **Offline operation:** the image sets `HF_HUB_OFFLINE=1`; the loader resolves snapshots cache-first and uses `local_files_only`.
- **Concurrent loading:** `load_once` publishes only fully initialised models and fork-resets its registry.
- **Queue recovery:** PostgreSQL leases, background lease renewal during long promote steps, release on shutdown, checkpoint/resume, and a worker heartbeat healthcheck.
- **Restart policy:** `restart: unless-stopped`.
- **Fail-loud chat embedding errors.**
- **Dimension and finiteness checks** on every encode.
- **No pgvector query** can mix dimensions.

## 10. Benchmark results

**Environment (measured):**
- Image `revclyra-production-verify-backend:20261204-final`, running **this checkout's backend read-only-mounted**.
- `--network none`, Docker Desktop VM with 8 vCPU / 7.8 GiB (host i5-11320H, 4C/8T, 15.8 GB).
- Python 3.12.16, ST 6.2.0, torch 2.15.0+cpu, onnxruntime 1.31.1.

**Corpus:** 746 chunks produced by the production extractor and chunker (`extract_pdf_pages` + `executor._chunk_pages`; parser run in-process). The source is 9 T-code reference PDFs from the sibling checkout's `knowledge_base/documents`; this checkout's KB is empty.

**It is a stand-in, not the production corpus.** Scripts and raw JSON are outside the repository (§18).

### 10.1 Cold start and memory (fresh process each, 2 runs)

| Model | Cold load + first encode | Peak RSS | Threads | dtype / device | Pooling / max seq |
|---|---|---|---|---|---|
| MiniLM | 5.22 s / 4.99 s | 505 MB | 4 | float32 / cpu | mean / 256 |
| BGE-M3 | 7.00 s / 7.33 s | 1,967 MB | 4 | float32 / cpu | cls / 8192 |
| Both in one process (API reality) | n/a | **2,544 MB** | 4 | n/a | n/a |

Importing the relevance gate (which loads MiniLM) took 9.0 s in a separate smoke run.

### 10.2 Warm latency and throughput (production entry points, query cache cleared per call)

| Measure | MiniLM | BGE-M3 |
|---|---|---|
| Single query p50 / p95 / p99 (n=104) | **8.95 / 10.57 / 10.95 ms** | **181.8 / 240.7 / 253.0 ms** |
| Documents, 4 threads | 30.2 ms/chunk (33.1 chunks/s, n=256) | **1,093.7 ms/chunk (0.91 chunks/s, n=64)** |
| Documents, 8 threads | 58.5 ms/chunk | 1,451.5 ms/chunk |
| Token stats (746 chunks) | p50/p95/max 283/482/682; **61.5 % > 256**; 19.0 % of tokens truncated | p50/p95/max 314/478/643; none truncated |

### 10.3 Concurrency (N threads × 6 distinct queries; the shared encoder lock is production behaviour)

| N | MiniLM p50/p95/p99 ms, QPS | BGE-M3 p50/p95/p99 ms, QPS | Errors |
|---|---|---|---|
| 1 | 11.2 / 13.0 / 13.1, 90 | 171 / 199 / 205, 5.7 | 0 |
| 4 | 28.8 / 82.4 / 105.4, 92 | 795 / 1,210 / 1,307, 5.0 | 0 |
| 8 | 5.0 / 63.3 / 73.2, 137 | 1,071 / 2,450 / 3,660, 5.1 | 0 |

### 10.4 Retrieval quality

Measured 2026-12-09 in the remediation session (the audit-time run did not complete; see §8):
- Raw results: `python -m backend.evaluation.run_identifier_retrieval_eval --profile {minilm,bge_m3}`.
- Summary: §8.
- Full tables, threshold sweeps and per-category and per-split results: [SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md](SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md).
- Runtime speed and parity: [EMBEDDING_RUNTIME_BENCHMARKS.md](EMBEDDING_RUNTIME_BENCHMARKS.md).

### 10.5 Not run (with reason)

| Test | Status | Reason |
|---|---|---|
| ONNX Runtime FP32 (MiniLM, BGE-M3) | **Not run** | No ONNX embedding model exists on disk (searched D:\New folder, the HF cache and the scratch area). Export needs `onnx`/`onnxscript`, which are absent from the production runtime. The BGE-M3 ONNX download is about 2.2 GB, and both download and install were prohibited without approval. |
| ONNX Runtime INT8 | **Not run** | `onnxruntime.quantization` cannot import without `onnx`. |
| FastEmbed | **Not run** | Not installed; installing is prohibited. |
| VRAM | n/a | No GPU. |
| Live DB / end-to-end LLM answers | **Not run** | No compatible database (§18). No provider keys were used, by design. |

**Historical, not re-verified** (2026-11-28, Windows host, same pinned revisions; [spec](superpowers/specs/2026-11-28-embedding-throughput-benchmark.md)):
- BGE-M3 ONNX FP32: 664 ms/chunk at 8 threads vs PyTorch 1,136–1,461 ms at 4 threads, with cosine 1.0000 vs PyTorch and 100 % top-10 agreement on a 256-chunk screen.
- Dynamic INT8: 330 ms/chunk, but only 82.6 % top-10 agreement.
- Peak RSS: PyTorch 2.26 GB, ONNX FP32 2.75 GB, INT8 1.9 GB.

## 11. Critical and high-priority issues

No **Critical** issue was verified. The **High** issues are H-1 to H-5 in §9. The remediation session found one more issue, N-1: the BGE-M3 profile matrix was reloaded from the database every 30 s. It is Medium severity and is listed in [EMBEDDING_PRODUCTION_REMEDIATION_REPORT.md](EMBEDDING_PRODUCTION_REMEDIATION_REPORT.md). The most consequential under real load are H-1 (serialised BGE-M3 queries) and H-2 (memory limits). Both are capacity limits that surface as latency or OOM kills, not as wrong answers.

## 12. Unused or duplicate implementations

| Item | Status | Reference |
|---|---|---|
| FastEmbed branch in `_load_model` | Dead in the lock and image; hazardous if revived | [embedding_service.py:27-37](../backend/app/services/embedding_service.py) |
| `bge_small_en_v1_5` profile | Defined, inactive; the 2026-11-28 proxies showed it worse than BGE-M3 | [embedding_profiles.py:32-39](../backend/app/services/embedding_profiles.py) |
| HNSW indexes on `document_chunks` and `messages` | Never queried | §6 |
| `web_doc_chunks.embedding` | Never written or read | `models/web_doc_chunk.py`, `sap_web_doc_ingest.py` |
| Core 384-d chunk vectors under `bge_m3` | Written and loaded into RAM, unused for ranking (rollback value only) | [retrieval_service.py:316-330, 628](../backend/app/services/retrieval_service.py) |
| BRIM relevance gate + repo store (MiniLM) | Loaded at import; the feature flags are off | §4 |
| Context packing service | Present, not used for generation (flag off) | `config.py` `CONTEXT_PACKING_FOR_GENERATION_ENABLED` |
| Cross-encoder | Flag off, model not baked | §9 L-3 |
| Two model loaders | `embedding_model_loader.load_sentence_transformer` (cache-validated) and a separate `CrossEncoder(..., local_files_only=True)` and `AutoTokenizer.from_pretrained` fallback that bypass `resolve_snapshot` | [cross_encoder.py:28-30](../backend/app/services/rag_stages/cross_encoder.py), [document_service.py:34-41](../backend/app/services/document_service.py) |
| `torch`, `onnxruntime` | Both needed (embeddings / OCR) | n/a |
| Hard-coded `"minilm"` branches | 14 sites across retrieval, ingestion, cache, incremental and inspect; a profile abstraction would remove them | agent trace §10 |

## 13. Recommended production architecture

| Option | Accuracy | Stability | Performance | Memory | Complexity | Re-embed | Migration risk | Verdict |
|---|---|---|---|---|---|---|---|---|
| **A. Keep dual model** (+ fixes in §14) | Unchanged; BGE-M3 is better on proxies (§8, 2026-11-28) | Good once H-1..H-5 are fixed | Same | Same | None | **None** | None | **Recommended now** |
| B. Same models, ONNX FP32 runtime | Equal if cosine ≈ 1.0 holds (historical evidence) | New runtime surface; must keep provenance and a CI parity test | Historical 1.7–2.2× for ingestion; query latency unmeasured | +0.5 GB (historical) | Medium (export pipeline, pooling and normalisation re-implemented) | None if parity holds | Low-medium | **Gated experiment**: adopt only after a parity + latency benchmark on the target host |
| C. FastEmbed | Unknown for the pinned BGE-M3 revision; different numerics | Network-fetched model artefacts by default | Unmeasured | Unmeasured | Medium | Likely full BGE re-embed if parity fails | Medium-high | Not recommended (no evidence) |
| D. Dedicated embedding service (e.g. TEI or an internal ST/ONNX service) | Same models | Removes double model load (API + worker), central batching and back-pressure | Can batch concurrent queries (fixes H-1) | Saves about 2 GB per extra process | High (new service, networking, health) | None | Medium | **Next step if concurrency > ~4 simultaneous questions** |
| E. Single model (BGE-M3 for everything) | Better chat-memory recall; no MiniLM truncation | Simpler | Every message embed becomes about 180 ms, competing with retrieval for the same lock | −0.5 GB | Medium (schema: `messages`, staged chunks, repo tables are `vector(384)`) | Messages + core column | Medium | Not now; revisit after D |
| F. No changes | n/a | H-1..H-5 remain | n/a | n/a | n/a | n/a | n/a | Not recommended |

**Justification**
- No evidence in this audit shows that a model change would improve accuracy enough to justify re-embedding.
- The failures observed in §8 are dominated by knowledge-base content (a table listed as a T-code, purposes never stated in the user's words) and by purpose → identifier phrasing (measured 2026-12-09, §8), not by the embedding runtime.
- The measured problems are capacity and operability problems, which fixes within Option A (and later D) address without touching stored vectors.

## 14. Prioritised remediation plan

These are recommendations only; none are implemented.

| # | Priority | Action | Fixes |
|---|---|---|---|
| 1 | P0 | Run the §6 read-only SQL on the serving database. Record coverage, dimensions and alembic head. | §18 blockers |
| 2 | P0 | Set `BACKEND_MEMORY`/`INGEST_WORKER_MEMORY` from a measured full-corpus peak (the 2026-12-04 run used 5 GiB) and certify it. | H-2 |
| 3 | P1 | Canonicalise the model id (resolve `all-MiniLM-L6-v2` → `sentence-transformers/all-MiniLM-L6-v2` before comparison and storage), or compare on a canonical id. Align `.env.example`, Compose and config. | H-3 |
| 4 | P1 | Remove or guard the FastEmbed branch behind an explicit `EMBEDDING_RUNTIME` setting that is recorded in provenance. | H-4 |
| 5 | P1 | Build an SME-validated BRIM retrieval gold set: the 13 T-codes here plus description queries. Re-calibrate the three thresholds per profile. | H-5, §8 |
| 6 | P1 | Admission control and a timeout for query embedding (bounded queue, `MAX_CONCURRENT_ANSWERS` sized to the measured ~5 QPS). Preload BGE-M3 during startup warm-up and expose model + index readiness separately from `/health`. | H-1, M-4 |
| 7 | P2 | Pin the MiniLM revision (`1110a243…`) in the profile and the Dockerfile. Add a sha256 manifest check for the baked snapshots; prefer safetensors for BGE-M3. | M-1, M-3 |
| 8 | P2 | Show sidecar coverage (compatible / total) on the admin System page. Make RFP lexical fallback visible in the RFP output. | M-7, M-8 |
| 9 | P2 | Drop `ep=` from the processing signature; use `backfill_embedding_profile.py` for profile changes. | M-2 |
| 10 | P2 | Option B experiment: ONNX FP32 parity (cosine ≥ 0.9999, identical top-10) and latency on the target host, behind a new runtime flag. | performance |
| 11 | P3 | Lazy-load the relevance gate only when repo sources are enabled. Drop the unused HNSW indexes after confirming no external SQL depends on them. Trim unused weight files from the image. | M-6, L-1, L-2 |
| 12 | P3 | Correct the admin hint text for the base model under non-minilm profiles. | §5 |

## 15. Migration and re-embedding requirements

- **Current state:** no re-embedding is required by this audit. Existing vectors are compatible with the running code *provided* that stored `embedding_model` strings equal the running `EMBEDDING_MODEL` and sidecar rows carry revision `5617a9f6…`, version `1` and the exact preprocessing string. Unverified (§6 SQL).
- **If items 3 or 7 are implemented:** stored core and message rows need a provenance **metadata** update (canonical id, revision), not new vectors. Do it under a migration with rollback.
- **Option B (ONNX FP32):** no re-embedding if parity holds. Keep the `bge_m3` key only if parity is proven; otherwise add a new key and backfill.
- **Option E:** re-embed `messages` (and change `vector(384)` columns) or add a sidecar for messages.
- **Full BGE-M3 re-embed time** (sidecar only, via the backfill script) at the measured 1.09 s/chunk with 4 threads: about **9.7 h for 31,849 chunks** (chunk count from the 2026-11-28 scan, [U] for today's corpus). Avoid the `ep=` full re-ingestion path, which also re-extracts and re-embeds MiniLM.

## 16. Production readiness score

| Criterion | Weight | Score | Basis |
|---|---|---|---|
| Model identity, pinning, integrity | 10 | 6 | BGE pinned; MiniLM unpinned; no hashes |
| Offline availability | 10 | 8 | Baked + `HF_HUB_OFFLINE`; cross-encoder not baked |
| Vector compatibility and provenance | 15 | 11 | Strong sidecar checks; base column string identity; no base revision |
| Failure handling and fallbacks | 15 | 10 | Fail-loud chat; latent FastEmbed switch; zero-anchor gate; silent RFP fallback |
| Performance and concurrency | 15 | 6 | 5 QPS serialised BGE; 2.45 s p95 at 8 concurrent; 1.1 s/chunk ingestion |
| Resource sizing | 10 | 4 | 2.54 GB models-only vs 3 GB limit; not certified |
| Observability and readiness | 10 | 5 | Stage traces exist; no model readiness or coverage metrics |
| Retrieval-quality evidence | 15 | 5 | At audit time there was no gold set and the audit-time retrieval run did not complete. A 44-case agent-verified set was built during remediation (§8), but no set is SME-reviewed yet. |
| **Total** | **100** | **55** | |

This score covers only the embedding subsystem. It is not a whole-product score, and it is capped by the unverified live-database state.

## 17. Source references for significant findings

All significant findings above carry inline `file:line` links. The key anchors:

- [embedding_service.py:26-48, 55-138, 162-216](../backend/app/services/embedding_service.py)
- [embedding_model_loader.py:38-153](../backend/app/services/embedding_model_loader.py)
- [embedding_profiles.py:18-40](../backend/app/services/embedding_profiles.py)
- [embedding_storage.py:8-28](../backend/app/services/embedding_storage.py)
- [retrieval_service.py:294-544, 917-1150](../backend/app/services/retrieval_service.py)
- [ingestion/executor.py:51-53, 116-130, 463-500](../backend/app/ingestion/executor.py)
- [ingestion/ingest.py:309-371](../backend/app/ingestion/ingest.py)
- [ingestion/incremental.py:20-140](../backend/app/ingestion/incremental.py)
- [conversation_memory_service.py:360-400, 522-532](../backend/app/services/conversation_memory_service.py)
- [brim_relevance_gate.py:119-163, 231-300](../backend/app/retrieval/brim_relevance_gate.py)
- [rag_service.py:907-972, 2091-2596](../backend/app/services/rag_service.py)
- [transaction_guard.py:8-29](../backend/app/services/transaction_guard.py)
- [rag_inspect.py:42-85](../backend/app/api/rag_inspect.py)
- [models/chunk.py:10-47](../backend/app/models/chunk.py), [models/chunk_embedding.py](../backend/app/models/chunk_embedding.py), [models/message.py:22-45](../backend/app/models/message.py)
- [0019_chunk_embedding_profiles.py](../backend/migrations/versions/0019_chunk_embedding_profiles.py), [0001_baseline.py:49-50](../backend/migrations/versions/0001_baseline.py)
- [database.py:111-116](../backend/app/database.py)
- [backend/Dockerfile:28-53](../backend/Dockerfile), [docker-compose.prod.yml:100-230](../docker-compose.prod.yml)
- [config.py:116-166, 257-278, 309-358](../backend/app/config.py)

## 18. Unverified assumptions and remaining blockers

1. **Serving environment unknown.** The screen you saw (`bge_m3`, long-form MiniLM id) could not be reproduced from this checkout, which has no `.env`. The image built 2026-12-04 has BGE-M3 baked, but which host and image serve the screen is unknown.
2. **No database compatible with this checkout was reachable.**
   - The only local Postgres (`sap_assistant_postgres`) belongs to the sibling Voyage variant (migrations 0026–0027, `EMBEDDING_DIM=2048`), and it was stopped.
   - It was **not started**: it holds another variant's data, and this checkout's head is 0025.
   - Stored dimensions, sidecar coverage, message vector provenance and processing signatures are therefore **unverified**. Run the §6 SQL.
3. **Corpus.** The benchmarks used 746 chunks from 9 T-code PDFs, not the production KB (111 documents / about 31.8k chunks per 2026-11-28). The repository's `generate_sap_docs.py` / `generate_brim_master_docs.py` write synthetic "realistic SAP manuals" into `knowledge_base/documents`; whether any are in the production KB is unverified.
4. **Ground truth.** Relevance labels are "chunk contains the exact identifier". T-code meanings were checked against the stand-in KB text and general SAP knowledge, **not against SAP Help Portal pages in this session**. `COMM_PRODUCT` is listed in the KB as a SOM "T-code" ("Product master (CRM-based SOM)"); in SAP it is the CRM product-master **table**, and the maintenance transaction is `COMMPR01`. Treat that KB entry as suspect until an SME confirms it.
5. **LLM generation and validation outcomes** were traced in code, not executed (no provider calls by design). Generated answers before and after validation for the 13 cases are therefore **not available**.
6. **ONNX / FastEmbed / INT8** were not benchmarked (§10.5). The historical figures are from 2026-11-28 and were not re-run.
7. **Docker VM vs production host:** thread-scaling results (M-9) are specific to this VM.

**Audit artefacts.** These are outside the repository, in the session scratch directory `D:\pip-temp\claude\s\822493627394\scratchpad\bench\`: `bench.py`, `corpus.py`, `run.sh`, and `out/*.json`. They are not part of the codebase and may be cleared by routine cleanup.
