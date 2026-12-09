# Embedding Runtime Benchmarks (PyTorch vs ONNX Runtime FP32, scheduler vs lock)

**Measured:** 2026-12-09, by `backend/scripts/benchmark_embedding_runtimes.py` (one runtime per process).
**Interpreter:** project `.venv`: Python 3.12.10, torch 2.15.0+cpu, sentence-transformers 6.2.0, transformers 5.22.1, onnxruntime 1.31.1.
**Host:** Windows 11 laptop, i5-11320H (4 cores / 8 threads), 15.8 GB RAM, on battery/AC as found. During the runs, 1.8–2.8 GB of commit was free, the machine was paging, and OneDrive used about one core.
**Raw output:** `scratch/bench/*.json` (git-ignored; regenerate with the commands in §6).

> **These are relative numbers from a noisy developer laptop, not production capacity figures.** Re-run §6 on the target host before sizing.

## 1. Models and artefacts

| Profile | Model @ revision | Dim | Pooling | ONNX artefact |
|---|---|---|---|---|
| `minilm` | `sentence-transformers/all-MiniLM-L6-v2` @ `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` | 384 | mean | `model.onnx` 90 MB (weights inline) |
| `bge_m3` | `BAAI/bge-m3` @ `5617a9f61b028005a4858fdac845db406aefb181` | 1024 | CLS | `model.onnx` 1.36 MB + `model.onnx.data` 2,265,989,136 bytes |

**How the ONNX files were made.** Each was exported from the SHA-256-verified pinned snapshot by `backend/scripts/export_onnx_embedding.py`:
- `torch.onnx.export(dynamo=False)`, opset 18;
- external data streamed into one file;
- `onnx.checker` passed.

Each artefact directory has an `onnx_manifest.json` recording:
- the source revision and the SHA-256 of the source manifest;
- pooling, dimensions and opset;
- exporter versions and the SHA-256 of every file.

The loader refuses a mismatched or tampered artefact; tests in `test_embedding_production_hardening.py` cover this. FP32 only; INT8 was not produced and is not offered.

## 2. Vector parity (decides whether stored vectors stay valid)

Both runtimes encoded the same inputs, from the 746-chunk stand-in corpus and the 44 evaluation queries. The ranking check also searched **ONNX query vectors against stored PyTorch document vectors**, which is the production situation after a runtime switch.

| Measure | MiniLM | BGE-M3 |
|---|---|---|
| Query vectors (n=44): min / mean cosine | 0.9999999 / 1.0000000 | 0.9999999 / 1.0000000 |
| Document vectors: n, min cosine | 746, 0.9999998 | 200, 0.9999999 |
| Max absolute component difference | 2e-7 | 2.9e-6 |
| Top-1 / top-5 / top-10 overlap (ONNX queries × PyTorch documents) | 1.0 / 1.0 / 1.0 (minimum 1.0) | 1.0 / 1.0 / 1.0 (minimum 1.0) |
| Long inputs (5 texts, ~512 to 2,299 tokens) | n/a (256-token model) | min cosine 1.0000 |

**Decision:** `onnx_fp32` is added to `compatible_runtimes` for `minilm` and `bge_m3`, and **no re-embedding is required** to switch either way. `pytorch` stays the default. Any other profile, revision or export method needs its own parity run.

## 3. Single-process speed and memory

| Measure | MiniLM PyTorch | MiniLM ONNX | BGE-M3 PyTorch | BGE-M3 ONNX |
|---|---|---|---|---|
| Load time | 13.5 s | **0.3 s** | 18.9 s | **5.2 s** |
| Single query p50 / p95 / p99 | 12.6 / 18.5 / 19.4 ms | **2.9 / 3.5 / 3.7 ms** | 226 / 353 / 424 ms | **63 / 123 / 163 ms** |
| Documents per second (batch 16 MiniLM, 8 BGE-M3) | **23.6** | 16.2 | **0.77** | 0.67 |
| RSS after load | 521 MB | 192 MB | 744 MB | 1,510 MB |
| Peak RSS (after documents) | 670 MB | 471 MB | **2,250 MB** | 2,783 MB |

Reading:
- **Queries:** ONNX is about **3.6–4.3× faster** for both models.
- **Document throughput:** slightly *lower* with ONNX on this host (−14 % BGE-M3, −31 % MiniLM). Bulk ingestion does not get faster.
- **BGE-M3 memory:** ONNX holds about **+530 MB** more peak RSS. PyTorch loads `pytorch_model.bin` lazily (RSS after load 744 MB), while ORT materialises the full graph.
- **MiniLM memory:** ONNX uses less.

## 4. Concurrency: bounded scheduler vs the previous per-model lock

N client threads each sent 2 (BGE-M3) or 4 (MiniLM) distinct queries. "Lock" reproduces the previous behaviour: one global lock around `encode`, one query per call. "Scheduler" is `embedding_scheduler.InferenceScheduler`: a bounded interactive queue with micro-batching (max batch 16).

| BGE-M3 PyTorch | N=1 | N=4 | N=8 | N=16 | N=32 |
|---|---|---|---|---|---|
| Lock: QPS, p95 | 1.2, 1,241 ms | 3.1, 1,887 ms | 3.8, 2,579 ms | 5.0, 5,551 ms | 4.4, 11,742 ms |
| Scheduler: QPS, p95 | 2.7, 398 ms | 9.7, 442 ms | 6.2, 1,655 ms | **13.3, 1,272 ms** | **13.9, 2,411 ms** |

| BGE-M3 ONNX | N=1 | N=4 | N=8 | N=16 | N=32 |
|---|---|---|---|---|---|
| Lock: QPS, p95 | 14.9, 73 ms | 14.9, 443 ms | 12.4, 1,090 ms | 15.4, 1,615 ms | 15.1, 3,728 ms |
| Scheduler: QPS, p95 | 15.6, 67 ms | 17.8, 248 ms | 15.8, 561 ms | 16.7, 970 ms | 15.9, **2,170 ms** |

| MiniLM | Lock QPS / p95 (N=8, N=32) | Scheduler QPS / p95 (N=8, N=32) |
|---|---|---|
| PyTorch | 35.9 / 363 ms, 54.1 / 812 ms | 42.0 / 330 ms, **180.5 / 216 ms** |
| ONNX | 193.7 / 99 ms, 244.4 / 345 ms | 277.8 / 38 ms, **365.3 / 92 ms** |

Reading:
- **PyTorch:** the scheduler raises BGE-M3 throughput from about 4–5 QPS to about **13–14 QPS** at 16–32 concurrent queries, and cuts p95 at N=32 from 11.7 s to 2.4 s.
- **ONNX:** BGE-M3 is already about 15 QPS without batching, so the scheduler mainly bounds tail latency (p95 at N=32: 3.7 s → 2.2 s).
- **Errors:** none in any run. Overload and timeout behaviour is covered by unit tests (`test_embedding_production_hardening.py`), not by this load run.
- **Noise:** small-N figures carry large uncertainty (2–4 requests per thread). The N=8 PyTorch scheduler row is lower than N=4, which shows the host's noise.

## 5. Recommendation

1. **Keep `pytorch` as the default.** It has the lowest BGE-M3 memory, and ingestion throughput is equal or better.
2. **Use `RAG_DENSE_EMBEDDING_RUNTIME=onnx_fp32` for the API process** when query latency matters more than about 0.5 GB of extra RSS. Do this only after re-running the parity command (§6) on the target host with the artefacts you will deploy. No re-embedding is needed.
3. **Keep the ingestion worker on `pytorch`.**
4. **Keep `EMBEDDING_SCHEDULER_ENABLED=True`.** It is the largest single concurrency improvement for PyTorch.
5. **Do not use INT8.** Historical (2026-11-28) top-10 agreement was 82.6 %, which fails the parity bar.

## 6. Commands (reproduce)

```bash
# 1. Export (offline, from the verified local snapshot; needs onnx in an isolated venv, not the runtime image)
python -m backend.scripts.export_onnx_embedding --profile bge_m3 --out D:/revclyra-onnx   # writes D:/revclyra-onnx/bge_m3@<revision>/
# 2. Measure each runtime in its own process (EMBEDDING_PRELOAD=False keeps the app from loading a second copy;
#    DATABASE_URL points at a database holding the corpus, read-only)
python -m backend.scripts.benchmark_embedding_runtimes measure --profile bge_m3 --runtime pytorch   --onnx-dir D:/revclyra-onnx --out-dir scratch/bench
python -m backend.scripts.benchmark_embedding_runtimes measure --profile bge_m3 --runtime onnx_fp32 --onnx-dir D:/revclyra-onnx --out-dir scratch/bench
# 3. Compare (parity + ranking + speed table)
python -m backend.scripts.benchmark_embedding_runtimes compare scratch/bench/bge_m3-pytorch.json scratch/bench/bge_m3-onnx_fp32.json --output scratch/bench/bge_m3-parity.json
```

Not measured here:
- GPU (none present);
- INT8 (not offered);
- a dedicated embedding service (see [PRODUCTION_READINESS_FINAL_REPORT.md](PRODUCTION_READINESS_FINAL_REPORT.md) §5);
- the production host.
