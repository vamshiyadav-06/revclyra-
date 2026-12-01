"""Fidelity + speed screen of an ONNX bge-m3 variant vs stored PyTorch bge-m3 vectors (same 256 chunks, 228 queries)."""
import json, random, sys, time
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent))
import embed_bench as eb

onnx_dir, threads = sys.argv[1], int(sys.argv[2])
cfg = dict(eb.VARIANTS["ort_m3_fp32"]); cfg["onnx"] = eb.MODELS / onnx_dir / "model.onnx"
enc = eb.ORTEncoder(cfg, threads)
texts = eb.corpus_texts()
idx = random.Random(99).sample(range(len(texts)), 256)
ref_c = np.load(eb.VEC / "st_m3.npy")[idx]; ref_q = np.load(eb.VEC / "st_m3_q.npy")
queries = [json.loads(l)["query"] for l in eb.QUERIES.open(encoding="utf-8")]
enc.encode([texts[i] for i in idx[:8]], 8)
t = time.perf_counter(); C = enc.encode([texts[i] for i in idx], 8); dt = time.perf_counter() - t
Q = enc.encode(queries, 32)
cc = np.sum(C * ref_c, 1); qc = np.sum(Q * ref_q, 1)
# ranking fidelity inside the 256-chunk pool: per query, top-10 of candidate vs reference
rt = np.argsort(-(ref_q @ ref_c.T), 1)[:, :10]; ct = np.argsort(-(Q @ C.T), 1)[:, :10]
ov = np.mean([len(set(a) & set(b)) / 10 for a, b in zip(rt, ct)]); top1 = np.mean(rt[:, 0] == ct[:, 0])
print(json.dumps({"variant": onnx_dir, "threads": threads, "ms_per_chunk": round(dt / 256 * 1000, 1),
                  "chunk_cos_mean": round(float(cc.mean()), 5), "chunk_cos_min": round(float(cc.min()), 5),
                  "query_cos_mean": round(float(qc.mean()), 5), "pool_top1_same": round(float(top1), 3),
                  "pool_overlap@10": round(float(ov), 3), "peak_rss_mb": eb.peak_rss_mb()}), flush=True)
