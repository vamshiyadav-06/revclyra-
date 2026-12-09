# Embedding model compatibility

What makes two stored vectors comparable, which changes need re-embedding, and how RevClyra enforces it.
Verified against the code on branch `feature/embedding-production-hardening` (2026-12-09).

## 1. Profiles (registry: `backend/app/services/embedding_profiles.py`)

| Key | Model (canonical Hub id) | Revision (pinned) | Dim | Pooling | Max tokens | Query / document prefix | Runtimes accepted | Integrity manifest |
|---|---|---|---|---|---|---|---|---|
| `minilm` | `sentence-transformers/all-MiniLM-L6-v2` | `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` | 384 | mean | 256 | none / none | `pytorch` | `model_manifests/sentence-transformers--all-MiniLM-L6-v2@1110a243….json` |
| `bge_m3` | `BAAI/bge-m3` | `5617a9f61b028005a4858fdac845db406aefb181` | 1024 | CLS | 8192 | none / none | `pytorch` (see §5 for `onnx_fp32`) | `model_manifests/BAAI--bge-m3@5617a9f6….json` |
| `bge_small_en_v1_5` | `BAAI/bge-small-en-v1.5` | `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a` | 384 | CLS | 512 | instruction / none | `pytorch` | none (inactive profile) |

All profiles L2-normalise output vectors; similarity is cosine (dot product of unit vectors).

`EmbeddingProfile.compatibility_id` lists everything that decides comparability:
`model@revision | version | dimensions | pooling | normalization | preprocessing_version`.

### MiniLM revision pin (was unpinned, audit M-1)

`1110a243…` is the revision the Hub served on 2026-12-09. Every required file (`model.safetensors`, `config.json`,
tokenizer files, pooling config, `modules.json`, …) matches the Hub's published SHA-256 / git blob id, and is
byte-identical to the older locally cached snapshot `c9745ed1…` (only `README.md` differs). Vectors written before
the pin was recorded were therefore produced by the same weights. **No re-embedding is needed for the pin.**

## 2. Model identity (audit H-3)

`"all-MiniLM-L6-v2"` and `"sentence-transformers/all-MiniLM-L6-v2"` load the same repository. They used to compare
unequal as raw strings, so changing the spelling in `.env` silently disabled every stored vector. Now:

* `canonical_model_id()` maps every spelling to the canonical Hub id; `same_model()` compares canonically.
* New rows store the canonical id (`DocumentChunk.embedding_model` default, chat-message provenance).
* SQL filters use `embedding_model IN model_aliases(...)`, so rows stored with the short spelling stay valid.
* The retrieval index compares canonical ids, cached per stored spelling.
* Templates (`.env.example`, `.env.production.example`, `docker-compose.prod.yml`, Dockerfile) use the canonical id.

## 3. Where vectors live

| Store | Column | Written by | Used for ranking when |
|---|---|---|---|
| Core | `document_chunks.embedding vector(384)` + `embedding_model`, `embedding_version` | Ingestion (base model) | `RAG_DENSE_EMBEDDING_PROFILE=minilm` |
| Sidecar | `chunk_embeddings.embedding vector` (untyped; CHECK 384 or 1024) + `embedding_key`, `model_name`, `model_revision`, `embedding_version`, `dimensions`, `preprocessing` | Ingestion (dense profile ≠ minilm) and `backfill_embedding_profile` | `RAG_DENSE_EMBEDDING_PROFILE=bge_m3` (or another non-minilm profile) |
| Chat memory | `messages.embedding` + model provenance | Chat | conversation recall (base model) |

A sidecar row is used only when **all** provenance fields equal the active profile (`compatible_sidecar()` in
`services/embedding_coverage.py`; the same predicate is used by retrieval, coverage reports, backfill and the
pgvector backend). Rows of other profiles or revisions stay in place, unused, and are never deleted automatically.

## 4. What needs re-embedding

| Change | Effect on stored vectors | Action |
|---|---|---|
| Spelling of `EMBEDDING_MODEL` (short vs full id) | None (canonical comparison) | none |
| Pinning MiniLM to `1110a243…` | None (byte-identical weights, §1) | none |
| `RAG_DENSE_EMBEDDING_PROFILE` minilm → bge_m3 | Sidecar must contain bge_m3 rows | `python -m backend.scripts.backfill_embedding_profile --profile bge_m3` (resumable; no re-extraction, no re-chunking). Incremental ingestion now reports `profile_backfill_required` instead of re-ingesting (audit M-2). |
| bge_m3 → minilm (rollback) | Core vectors are always written, so ranking can return immediately | none |
| Model revision, pooling, normalisation, max length, preprocessing, prefix | Not comparable | new profile key or `version` bump, then backfill |
| Chunk size / overlap / extraction version | Chunks change | re-ingestion (processing signature changes) |
| Runtime PyTorch → ONNX FP32 (same revision) | Comparable **only with measured parity** | see §5 |
| INT8 / FP16 quantisation | Not comparable by default (2026-11-28 screen: 82.6 % top-10 agreement for INT8) | not supported |

### Processing signature

`ingestion/incremental.py::current_processing_signature()` (`p3:` hash) covers extraction, chunking and the base
embedding (canonical model id + version). It no longer contains the dense profile (`ep=`), so changing the dense
profile never forces re-ingestion. `accepted_processing_signatures()` also accepts the legacy signatures written
before this change (either model spelling, with or without `ep=<any registered profile>`), so existing documents
are not reprocessed after the upgrade. `INGESTION_PROFILE_CHANGE_ACTION=reingest` restores the old behaviour.

## 5. Runtimes

`EMBEDDING_RUNTIME` (base model) and `RAG_DENSE_EMBEDDING_RUNTIME` (dense profile) select `pytorch` or
`onnx_fp32` explicitly. There is no automatic substitution: the FastEmbed branch was removed (audit H-4), and an
unknown runtime, or a runtime not listed in the profile's `compatible_runtimes`, stops the application at startup
with a message naming the setting.

ONNX FP32 artefacts are produced offline by `backend/scripts/export_onnx_embedding.py` from the pinned, SHA-256
verified snapshot, into `<EMBEDDING_ONNX_DIR>/<profile>@<revision>/` with an `onnx_manifest.json` that records the
source revision, the SHA-256 of the source manifest, pooling, opset, exporter versions and per-file SHA-256. The
loader refuses an artefact whose manifest does not match the profile (revision, pooling, dimensions, source
manifest) or whose files fail the integrity check.

**Accepted runtimes (measured 2026-12-09):**

| Profile | `compatible_runtimes` | Default | Parity evidence (PyTorch vs ONNX FP32, same pinned revision) | Re-embedding needed to switch |
|---|---|---|---|---|
| `minilm` @ `1110a243…` | `pytorch`, `onnx_fp32` | `pytorch` | 44 queries + 746 documents: min cosine 0.9999998, max component diff 2e-7; top-1/5/10 overlap 1.0, including ONNX queries against stored PyTorch documents | **No** |
| `bge_m3` @ `5617a9f6…` | `pytorch`, `onnx_fp32` | `pytorch` | 44 queries + 200 documents: min cosine 0.9999999, max component diff 2.9e-6; top-1/5/10 overlap 1.0; long inputs to 2,299 tokens min cosine 1.0000 | **No** |
| `bge_small_en_v1_5` | `pytorch` | `pytorch` | not measured | n/a (inactive) |

The vector provenance (model, revision, version, preprocessing) is the same for both runtimes. Stored vectors therefore stay valid, and the runtime is recorded in diagnostics, not in the vector key. Any other profile, a new revision, or an ONNX artefact exported differently needs its own parity run before its runtime may be added to `compatible_runtimes`. Full data: [EMBEDDING_RUNTIME_BENCHMARKS.md](EMBEDDING_RUNTIME_BENCHMARKS.md). INT8 is not offered.

## 6. Integrity (audit M-3)

`EMBEDDING_INTEGRITY_CHECK`:

* `off` – presence only (previous behaviour).
* `standard` (default) – every manifest file present with the recorded size; files ≤ 64 MB hashed (config,
  tokenizer, pooling). Adds well under a second at start-up.
* `full` – every file hashed, including the 2.27 GB BGE-M3 weights (seconds; used by the Docker bake step).

Downloads with a manifest fetch exactly the manifest's files (the unused `colbert_linear.pt`, `sparse_linear.pt`
and duplicate weight formats are no longer pulled, audit L-1). A mismatch raises `ModelIntegrityError` and the
model is reported `failed` in readiness and the admin runtime panel; it is never loaded.

Note: BGE-M3 at the pinned revision ships `pytorch_model.bin` (a pickle). The safetensors file in the local cache
belongs to an unmerged Hub PR (`refs/pr/130`) and was not adopted. The SHA-256 check is what guards the pickle.
