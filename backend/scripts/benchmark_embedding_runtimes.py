"""Benchmark and compare embedding runtimes (PyTorch vs ONNX FP32) for one pinned profile.

Measure one runtime per process (models are large; two BGE-M3 copies in one process would distort memory):

  python -m backend.scripts.benchmark_embedding_runtimes measure --profile bge_m3 --runtime pytorch \
      --onnx-dir D:/revclyra-onnx --out-dir <dir> [--docs 200] [--concurrency 1,4,8,16,32]
  python -m backend.scripts.benchmark_embedding_runtimes measure --profile bge_m3 --runtime onnx_fp32 ...
  python -m backend.scripts.benchmark_embedding_runtimes compare <dir>/bge_m3-pytorch.json <dir>/bge_m3-onnx_fp32.json

`measure` reads chunk texts from DATABASE_URL (read-only), queries from the SAP BRIM identifier dataset, and
records: load time, RSS, single-query latency p50/p95/p99, document throughput, and concurrent query latency
through the production InferenceScheduler versus the old one-lock-per-model behaviour. Vectors are saved
next to the JSON so `compare` can report vector parity and ranking agreement, including the
"ONNX queries against existing PyTorch document vectors" case that decides whether re-embedding is needed.

The ONNX runtime is benchmarked even while a profile does not yet list it as compatible: that gate exists
so production cannot use an unproven runtime; this tool produces the proof. Nothing is written to the DB.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import statistics
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATASET = ROOT / "backend" / "evaluation" / "datasets" / "sap_brim_identifier_retrieval_v1.jsonl"


def _pct(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    rank = (len(ordered) - 1) * pct
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (rank - low), 2)


def _rss_mb():
    import psutil
    info = psutil.Process().memory_info()
    peak = getattr(info, "peak_wset", None) or getattr(info, "peak_rss", None)
    private = getattr(info, "private", None)
    return {"rss_mb": round(info.rss / 2**20, 1), "peak_rss_mb": round(peak / 2**20, 1) if peak else None,
            "private_mb": round(private / 2**20, 1) if private else None}


def _queries():
    return [json.loads(line)["query"] for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]


def _documents(limit):
    from sqlalchemy import text
    from backend.app.database import SessionLocal
    with SessionLocal() as db:
        rows = db.execute(text("SELECT id, chunk_text FROM document_chunks ORDER BY id LIMIT :n"), {"n": limit}).all()
    return [r[0] for r in rows], [r[1] for r in rows]


def measure(args) -> int:
    from backend.app.config import settings
    from backend.app.services.embedding_profiles import RUNTIME_ONNX_FP32, RUNTIME_PYTORCH, get_profile
    from backend.app.services.embedding_runtime import load_encoder
    from backend.app.services.embedding_scheduler import INTERACTIVE, InferenceScheduler, SchedulerConfig

    base = get_profile(args.profile)
    # Benchmark-only: allow the runtime under test (see module docstring).
    profile = dataclasses.replace(base, compatible_runtimes=frozenset({RUNTIME_PYTORCH, RUNTIME_ONNX_FP32}))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{profile.key}-{args.runtime}"

    queries = [profile.query_prefix + q for q in _queries()]
    doc_ids, docs = _documents(args.docs)
    docs = [profile.document_prefix + d for d in docs]
    report = {"profile": profile.key, "model": profile.model, "revision": profile.revision, "runtime": args.runtime,
              "dimensions": profile.dimensions, "max_length": profile.max_length, "cpu_count": os.cpu_count(),
              "queries": len(queries), "documents": len(docs),
              "document_chars_mean": round(statistics.mean(len(d) for d in docs), 1) if docs else 0,
              "memory_before_load": _rss_mb()}

    started = time.perf_counter()
    model, info = load_encoder(profile, args.runtime, allow_remote=False, integrity_mode=args.integrity,
                               onnx_dir=args.onnx_dir, onnx_threads=args.onnx_threads)
    model.max_seq_length = profile.max_length
    report["load_seconds"] = round(time.perf_counter() - started, 2)
    report["runtime_info"] = {k: v for k, v in info.items() if k != "files"}
    report["memory_after_load"] = _rss_mb()

    def encode(texts, batch_size):
        return np.asarray(model.encode(texts, batch_size=batch_size, convert_to_numpy=True,
                                       normalize_embeddings=True, show_progress_bar=False), dtype=np.float32)

    for q in queries[:3]:  # warm-up (allocator, kernels)
        encode([q], 1)
    latencies, qvecs = [], []
    for q in queries:
        t = time.perf_counter()
        qvecs.append(encode([q], 1)[0])
        latencies.append((time.perf_counter() - t) * 1000)
    report["single_query_ms"] = {"p50": _pct(latencies, .5), "p95": _pct(latencies, .95),
                                 "p99": _pct(latencies, .99), "mean": round(statistics.mean(latencies), 2)}

    t = time.perf_counter()
    dvecs = encode(docs, profile.batch_size) if docs else np.zeros((0, profile.dimensions), np.float32)
    doc_seconds = time.perf_counter() - t
    report["documents_per_second"] = round(len(docs) / doc_seconds, 3) if docs else None
    report["document_batch_size"] = profile.batch_size
    report["memory_after_documents"] = _rss_mb()

    concurrency = {}
    for level in [int(x) for x in args.concurrency.split(",") if x.strip()]:
        per_thread = max(1, args.queries_per_thread)
        for mode in ("scheduler", "lock"):
            lock = threading.Lock()
            scheduler = InferenceScheduler(f"bench-{mode}", lambda batch: encode(batch, max(len(batch), 1)),
                                           SchedulerConfig(max_interactive_queue=max(32, level),
                                                           interactive_timeout_s=600)) if mode == "scheduler" else None
            lat, errors = [], []
            barrier = threading.Barrier(level)

            def worker(i):
                barrier.wait()
                for j in range(per_thread):
                    text = queries[(i * per_thread + j) % len(queries)]
                    t0 = time.perf_counter()
                    try:
                        if scheduler is not None:
                            scheduler.submit([text], INTERACTIVE)
                        else:
                            with lock:
                                encode([text], 1)
                        lat.append((time.perf_counter() - t0) * 1000)
                    except Exception as exc:  # noqa: BLE001 - recorded, not hidden
                        errors.append(type(exc).__name__)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(level)]
            t0 = time.perf_counter()
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            wall = time.perf_counter() - t0
            row = {"requests": level * per_thread, "wall_s": round(wall, 2),
                   "throughput_qps": round(len(lat) / wall, 2), "p50_ms": _pct(lat, .5), "p95_ms": _pct(lat, .95),
                   "max_ms": round(max(lat), 1) if lat else None, "errors": errors}
            if scheduler is not None:
                status = scheduler.status()
                row["scheduler"] = {"counters": status.get("counters"), "batch_size": status.get("batch_size"),
                                    "encode_ms": status.get("encode_ms")}
                scheduler.shutdown()
            concurrency.setdefault(str(level), {})[mode] = row
            print(f"concurrency={level} {mode}: {row['throughput_qps']} q/s p95={row['p95_ms']} ms", flush=True)
    report["concurrency"] = concurrency
    report["memory_peak"] = _rss_mb()
    report["torch_threads"] = info.get("threads")
    report["measured_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    np.save(out_dir / f"{stem}-queries.npy", np.asarray(qvecs, dtype=np.float32))
    np.save(out_dir / f"{stem}-docs.npy", dvecs)
    (out_dir / f"{stem}-doc-ids.json").write_text(json.dumps(doc_ids), encoding="utf-8")
    (out_dir / f"{stem}.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("load_seconds", "single_query_ms", "documents_per_second",
                                             "memory_peak")}, indent=2))
    return 0


def _rank_agreement(q_a, d_a, q_b, d_b, k_values=(1, 5, 10)):
    top_a = np.argsort(-(q_a @ d_a.T), axis=1)
    top_b = np.argsort(-(q_b @ d_b.T), axis=1)
    out = {}
    for k in k_values:
        overlaps = [len(set(top_a[i, :k]) & set(top_b[i, :k])) / k for i in range(len(q_a))]
        out[f"overlap_at_{k}"] = round(float(np.mean(overlaps)), 4)
        out[f"min_overlap_at_{k}"] = round(float(np.min(overlaps)), 4)
    out["top1_agreement"] = round(float(np.mean(top_a[:, 0] == top_b[:, 0])), 4)
    return out


def compare(args) -> int:
    a_path, b_path = Path(args.reference), Path(args.candidate)
    a, b = json.loads(a_path.read_text()), json.loads(b_path.read_text())
    if (a["profile"], a["revision"]) != (b["profile"], b["revision"]):
        raise SystemExit("reports are for different profiles/revisions")
    load = lambda p, name: np.load(p.with_name(p.stem + f"-{name}.npy"))  # noqa: E731
    qa, qb, da, db = load(a_path, "queries"), load(b_path, "queries"), load(a_path, "docs"), load(b_path, "docs")
    if json.loads(a_path.with_name(a_path.stem + "-doc-ids.json").read_text()) != \
            json.loads(b_path.with_name(b_path.stem + "-doc-ids.json").read_text()):
        raise SystemExit("document sets differ")

    def cos(x, y):
        c = (x * y).sum(axis=1)
        return {"min": round(float(c.min()), 7), "p01": round(float(np.percentile(c, 1)), 7),
                "mean": round(float(c.mean()), 7), "max_abs_component_diff": round(float(np.abs(x - y).max()), 7)}

    result = {
        "profile": a["profile"], "revision": a["revision"], "reference": a["runtime"], "candidate": b["runtime"],
        "query_vector_parity": cos(qa, qb), "document_vector_parity": cos(da, db),
        "ranking_candidate_queries_and_documents": _rank_agreement(qa, da, qb, db),
        "ranking_candidate_queries_vs_reference_documents": _rank_agreement(qa, da, qb, da),
        "speed": {r["runtime"]: {"load_s": r["load_seconds"], "query_p50_ms": r["single_query_ms"]["p50"],
                                 "query_p95_ms": r["single_query_ms"]["p95"],
                                 "query_p99_ms": r["single_query_ms"]["p99"],
                                 "documents_per_second": r["documents_per_second"],
                                 "peak_rss_mb": r["memory_peak"]["peak_rss_mb"],
                                 "rss_after_load_mb": r["memory_after_load"]["rss_mb"]} for r in (a, b)},
    }
    text = json.dumps(result, indent=2)
    print(text)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("measure")
    m.add_argument("--profile", required=True)
    m.add_argument("--runtime", required=True, choices=("pytorch", "onnx_fp32"))
    m.add_argument("--onnx-dir", default=os.getenv("EMBEDDING_ONNX_DIR", ""))
    m.add_argument("--onnx-threads", type=int, default=0)
    m.add_argument("--integrity", default="standard", choices=("off", "standard", "full"))
    m.add_argument("--out-dir", required=True)
    m.add_argument("--docs", type=int, default=200)
    m.add_argument("--concurrency", default="1,4,8,16,32")
    m.add_argument("--queries-per-thread", type=int, default=2)
    c = sub.add_parser("compare")
    c.add_argument("reference")
    c.add_argument("candidate")
    c.add_argument("--output")
    args = parser.parse_args()
    return measure(args) if args.command == "measure" else compare(args)


if __name__ == "__main__":
    raise SystemExit(main())
