# Embedding throughput: benchmark results and design decisions

Date: 2026-11-28. Status: **awaiting owner review**. Nothing in the application, database, `.env` or active profile was changed.

## Owner requirements (2026-11-27)

- Keep BGE-M3 (`RAG_DENSE_EMBEDDING_PROFILE=bge_m3`) and make ingestion faster on CPU-only hosts **without compromising retrieval accuracy**.
- Benchmark BGE-small and BGE-M3 ONNX INT8 against the current BGE-M3 with identical SAP BRIM documents and questions, before implementation.
- Investigate: dual embedding, ONNX INT8, batch/threads, `EMBED_LOCK`, incremental embedding, checkpoints, progress/throughput/ETA, content-hash caching, MiniLM truncation, compatibility of old and new vectors.
- Chunking architecture unchanged. Target 3–5× embedding throughput, proven by benchmark.
- Do not delete vectors, change the active profile, commit, push or deploy without approval.

## Method

- **Host:** i5-11320H (4 cores / 8 threads), 15.8 GB RAM, no GPU, Windows 11, torch 2.15, onnxruntime 1.32.
- **Corpus:** 17 knowledge-base PDFs (1,014 pages: CI, FI-CA, CC, T-code references) chunked by the production code (`extract_knowledge_pdf_pages` + `executor._chunk_pages`): **2,135 chunks**. Extraction + chunking took ~3 s in total.
- **Questions:** 228 unique queries from `dev_questions`, `heldout_questions`, `sap_brim_questions`.
- **Models:** pinned revisions from `embedding_profiles.py`. ONNX files are BAAI's official exports at the same revisions; INT8 variants were produced locally from them.
- **Retrieval:** dense-only cosine top-k over the same corpus. BM25, RRF, rerank and citations consume the ranked chunks unchanged, so dense ranking is the variable under test.
- **Labels:** no SME-validated labels exist for this corpus. The only page-labelled set (`sap_brim_quality_v2`) cites documents that are not in `knowledge_base/documents`. Accuracy is therefore measured two ways:
  - **fidelity to the current BGE-M3** (label-free; identical rankings imply identical downstream retrieval);
  - **non-circular proxies:** identifier hit@k on 45 identifier questions whose identifiers occur in the corpus, and module precision@5 on 114 module-tagged questions, with paired bootstrap 95% CIs. Proxies are not gold accuracy.
- **Scripts and raw results:** `2026-11-28-embedding-benchmark-artifacts/`.
- **Caveat:** the owner's dev backend started mid-run (23:39) with BGE-M3 loaded and the embedded worker busy. The throughput sweeps below finished before that; later timings are only used as within-run ratios.

## Results

### Speed (same 256 real chunks, ms per chunk, lower is better)

| Variant | Threads | Batch | ms/chunk | vs production |
|---|---|---|---|---|
| **PyTorch BGE-M3 (production config)** | 4 | 8 | 1,461 / 1,136 (two runs) | 1.0× |
| PyTorch BGE-M3 | 4 | 16 / 32 | 1,374 / 1,478 | ≈1.0× |
| PyTorch BGE-M3 | 8 | 8 | 857 | 1.3–1.7× |
| ONNX Runtime BGE-M3 FP32 | 8 | 8 | 664 | 1.7–2.2× |
| ONNX Runtime BGE-M3 dynamic INT8 | 4 | 8 | 434 | 2.6–3.4× |
| ONNX Runtime BGE-M3 dynamic INT8 | 8 | 8 | **330** | **3.4–4.4×** |
| ONNX Runtime BGE-M3 dynamic INT8 | 8 | 16 | 387 | (more padding) |
| PyTorch BGE-small | 8 | 32 | 85 | 13–17× |
| ONNX BGE-small INT8 | 8 | 32 | 82 | 14–18× |
| MiniLM (legacy column, always runs) | 4 | 32 | 47 | n/a |

- Batch size does not matter; threads do. PyTorch defaults to 4 threads, one per physical core.
- Blockwise 8-bit weights (`MatMulNBits`, block 32) ran at FP32 speed, giving no speedup on this CPU.
- Peak RSS: PyTorch BGE-M3 2.26 GB, ONNX FP32 2.75 GB, ONNX INT8 1.9 GB.

### Fidelity to the current BGE-M3

| Variant | Chunk cosine mean / min | Query cosine mean | Top-1 same | Top-10 overlap |
|---|---|---|---|---|
| ONNX FP32 (256-chunk screen) | 1.0000 / 1.0000 | 1.0000 | 100% | 100% |
| Blockwise 8-bit, FP32 compute (screen) | 0.9997 / 0.9993 | 0.9998 | 96.5% | 98.5% |
| Blockwise 8-bit, INT8 compute (screen) | 0.9992 / 0.9983 | 0.9995 | 94.7% | 97.3% |
| **Dynamic INT8 (full 2,135-chunk corpus)** | 0.9847 / 0.9750 | 0.9883 | **71.1%** | **82.6%** |

Proxy metrics on the full corpus; Δ is the 95% CI of the difference from current BGE-M3:

| Variant | Identifier hit@5 | Identifier hit@10 | Module p@5 | Δhit@10 | Δmodule p@5 |
|---|---|---|---|---|---|
| **BGE-M3 (current)** | 0.556 | 0.667 | 0.735 | n/a | n/a |
| BGE-M3 dynamic INT8 | 0.511 | 0.689 | 0.751 | (0.000, 0.067) | (0.002, 0.030) |
| BGE-small | 0.444 | 0.511 | 0.688 | (−0.289, −0.044) | (−0.086, −0.009) |
| BGE-small INT8 | 0.422 | 0.511 | 0.702 | (−0.289, −0.044) | (−0.072, 0.005) |
| MiniLM | 0.422 | 0.467 | 0.704 | (−0.333, −0.067) | (−0.082, 0.016) |

### Whole knowledge base (production chunker; two >2,000-page PDFs excluded by `MAX_PDF_PAGES`)

- 111 documents, 31,849 chunks.
- 2,132 chunks (6.7%) are exact duplicate texts.
- MiniLM tokens p50/p95/max: 216 / 334 / 1,044. 19.3% of chunks exceed MiniLM's 256 tokens, dropping 7.4% of all tokens from MiniLM vectors.
- BGE-M3 tokens p50/p95: 242 / 354. No truncation.
- Full re-embed at the production speed: about 10–13 hours.

## Decisions

1. **The ONNX FP32 runtime for `bge_m3` is a lossless speedup (1.7–2.2×).** Vectors equal the PyTorch vectors (cosine 1.0000), so they share the existing `bge_m3` profile key, version and preprocessing. Existing vectors stay valid, with no re-embedding and no profile change.
2. **Threads:** use all logical cores (`os.cpu_count()`) for embedding. Batch stays 8 for BGE-M3.
3. **Dynamic INT8 does not meet "without compromising accuracy" yet.** 17% of top-10 results change versus the current model. Proxies are not worse, but proxies cannot prove equivalence.
   - INT8 goes in only as a **separate, inactive profile** (`bge_m3_int8`), after a partial-quantization variant passes the fidelity gate (Plan Task 0) and the owner approves.
   - Its vectors are never mixed with `bge_m3` rows: retrieval already rejects rows whose model, revision, version or preprocessing differ.
4. **BGE-small is not comparable.** It is 13–17× faster but clearly worse on both proxies (Δhit@10 CI entirely below 0). Do not switch.
5. **Dual embedding stays.** The MiniLM column is `NOT NULL`, it is the instant rollback path (`profile=minilm`) and RAG-inspector input, and it costs ~47 ms/chunk (4% today). The real waste is the slow BGE-M3 runtime and its placement at promotion.
6. **`EMBED_LOCK` stays** as one in-process embedding gate. Intra-op threads already saturate the CPU, and extraction, chunking and DB work already run outside the lock. The concurrency measurement is pending (Task 0) and can only change this decision with evidence.
7. **Incremental embedding and checkpoints.** BGE-M3 vectors are computed per segment and committed with that segment's checkpoint in a staged sidecar table, instead of all at once inside `_promote`, which is uncheckpointed and mislabelled. Pause, resume and crash recovery then never redo finished segments.
8. **Progress.** Each task records embedding seconds and cache hits. The admin progress shows chunks/s and a page-based ETA. Today's ETA is task-count based and wrong for large PDFs.
9. **Content-hash cache.** A chunk whose normalized text hash and provenance match an existing compatible vector reuses it:
   - 6.7% on a fresh full ingest;
   - ~100% when re-processing unchanged documents (retries, re-uploads, reprocess).
10. **MiniLM truncation: no change now.** It does not affect retrieval while `bge_m3` is active. Changing it would re-embed the rollback baseline. Revisit only if `minilm` becomes active again.

## Projected end-to-end embedding time per chunk (MiniLM + BGE-M3)

| Configuration | ms/chunk | Speedup | Accuracy |
|---|---|---|---|
| Today (PyTorch, 4 threads) | 1,183–1,508 | 1.0× | n/a |
| ONNX FP32, 8 threads (Tasks 2–4) | ~711 | **1.7–2.1×**; ~1.8–2.3× with cache on a fresh ingest | identical |
| Plus INT8 profile, if it passes the gate and is approved (Task 6) | ~377 | **3.1–4.0×** | gated |

**The 3–5× target is reachable only with an INT8 profile that passes the fidelity gate, or on re-processing (cache).** The lossless path delivers about 2×.

## Side findings (not in scope)

- Two "Error code reference" PDFs (3,130 and 3,242 pages) exceed `MAX_PDF_PAGES=2000`. The queue rejects them as `PAGE_LIMIT_EXCEEDED`.
- `cpu_load_per_core()` returns `None` on Windows (no `os.getloadavg`), so the `HIGH_CPU` throttle never fires there.
