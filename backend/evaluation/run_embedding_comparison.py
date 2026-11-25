"""Run paired retrieval measurements for MiniLM, BGE-M3 and BGE-small v1.5.

Requires PostgreSQL with migration 0019 applied and candidate sidecar backfills completed.
This runner never makes generation/provider calls; supported-answer and citation quality remain
pending until reviewed answer labels and a separately authorized end-to-end run are supplied.
"""
import argparse
import ctypes
import json
import os
import statistics
import time
from pathlib import Path

from backend.app.config import settings
from backend.app.database import SessionLocal
from backend.app.models.chunk import DocumentChunk
from backend.app.services.embedding_profiles import PROFILES
from backend.app.services.embedding_service import embedding_service
from backend.app.services.retrieval_service import retrieval_service
from backend.evaluation.retrieval_evaluator import RetrievalEvaluator

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = ROOT / "evaluation" / "datasets" / "embedding_upgrade_review_draft.jsonl"
PROFILE_KEYS = ("minilm", "bge_small_en_v1_5", "bge_m3")


def _percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int((len(ordered) - 1) * pct))], 2)


def _load_cases(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _memory_mb():
    try:
        import psutil
        info = psutil.Process().memory_info()
        peak = getattr(info, "peak_wset", None) or getattr(info, "peak_rss", None)
        return {
            "rss_mb_after_run": round(info.rss / (1024 * 1024), 1),
            "peak_rss_mb": round(peak / (1024 * 1024), 1) if peak else None,
        }
    except Exception:
        pass
    if os.name == "nt":
        class _Counters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]
        try:
            counters = _Counters()
            counters.cb = ctypes.sizeof(counters)
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetCurrentProcess.restype = ctypes.c_void_p
            handle = kernel.GetCurrentProcess()
            api = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
            api.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Counters), ctypes.c_ulong]
            api.restype = ctypes.c_int
            if api(handle, ctypes.byref(counters), counters.cb):
                return {
                    "rss_mb_after_run": round(counters.WorkingSetSize / (1024 * 1024), 1),
                    "peak_rss_mb": round(counters.PeakWorkingSetSize / (1024 * 1024), 1),
                }
        except Exception:
            pass
    return {"rss_mb_after_run": None, "peak_rss_mb": None}


def _identifier_hit(case, results):
    expected = [str(v).casefold() for v in case.get("expected_identifiers", []) if str(v).strip()]
    if not expected:
        return None
    retrieved_text = "\n".join(str(row.get("chunk_text") or "") for row in results[:5]).casefold()
    return all(value in retrieved_text for value in expected)


def _encode(profile_key, texts, *, query=False, batch_size=8):
    if profile_key == "minilm":
        if query:
            return [embedding_service.embed_text(text) for text in texts]
        return embedding_service.embed_batch(texts)
    return embedding_service.embed_profile_batch(profile_key, texts, query=query, batch_size=batch_size)


def run(dataset_path=DEFAULT_DATASET, *, top_k=10, include_heuristic_rerank=False,
        include_neural_rerank=False):
    cases = _load_cases(Path(dataset_path))
    results = {}
    original_profile = settings.RAG_DENSE_EMBEDDING_PROFILE
    original_warmup = settings.RETRIEVAL_CACHE_WARMUP
    original_cross_encoder = settings.CROSS_ENCODER_RERANK_ENABLED
    settings.RETRIEVAL_CACHE_WARMUP = False
    settings.CROSS_ENCODER_RERANK_ENABLED = include_neural_rerank
    try:
        with SessionLocal() as db:
            corpus_chunks = db.query(DocumentChunk).count()
            for profile_key in PROFILE_KEYS:
                profile = PROFILES[profile_key]
                settings.RAG_DENSE_EMBEDDING_PROFILE = profile_key
                retrieval_service.invalidate_cache(rewarm_delay=0)
                sample_queries = [case["query"] for case in cases[:8]] or ["SAP BRIM billable item"]
                cold_start_at = time.perf_counter()
                _encode(profile_key, sample_queries[:1], query=True, batch_size=1)
                cold_model_seconds = time.perf_counter() - cold_start_at
                throughput_at = time.perf_counter()
                _encode(profile_key, sample_queries, query=True, batch_size=8)
                throughput_seconds = max(time.perf_counter() - throughput_at, 1e-9)
                elapsed_ms = []
                retrieval_scores = []
                identifier_hits = []
                missing_label_count = 0
                for case in cases:
                    started = time.perf_counter()
                    ranked = retrieval_service.hybrid_search(db, case["query"], top_k=top_k)
                    elapsed_ms.append((time.perf_counter() - started) * 1000)
                    if include_heuristic_rerank or include_neural_rerank:
                        from backend.app.services.reranking_service import reranking_service
                        ranked, _, _ = reranking_service.rerank_kb(case["query"], ranked, top_n=top_k)
                    report = RetrievalEvaluator.evaluate(
                        case["query"], ranked, expected_evidence=case.get("expected_evidence"),
                        labels_review_status=case.get("review_status"),
                    )
                    retrieval_scores.append(report)
                    hit = _identifier_hit(case, ranked)
                    if case.get("review_status") not in {"sme_validated", "independently_reviewed"}:
                        missing_label_count += 1
                    elif hit is not None:
                        identifier_hits.append(hit)
                memory_stats = _memory_mb()
                results[profile_key] = {
                    "model": profile.model,
                    "revision": profile.revision,
                    "dimensions": profile.dimensions,
                    "preprocessing": profile.preprocessing,
                    "query_prefix": profile.query_prefix,
                    "corpus_chunks": corpus_chunks,
                    "queries": len(cases),
                    "independently_reviewed_queries": len(cases) - missing_label_count,
                    "cold_model_load_and_first_query_seconds": round(cold_model_seconds, 3),
                    "cold_start_total_ms": round(cold_model_seconds * 1000 + (elapsed_ms[0] if elapsed_ms else 0), 2),
                    "cold_retrieval_cache_build_ms": round(elapsed_ms[0], 2) if elapsed_ms else None,
                    "query_embedding_throughput_per_second": round(len(sample_queries) / throughput_seconds, 2),
                    "warm_retrieval_p50_ms": _percentile(elapsed_ms[1:] or elapsed_ms, 0.50),
                    "warm_retrieval_p95_ms": _percentile(elapsed_ms[1:] or elapsed_ms, 0.95),
                    **memory_stats,
                    "recall_at_5": None,
                    "recall_at_10": None,
                    "mrr": None,
                    "identifier_accuracy_at_5": round(sum(identifier_hits) / len(identifier_hits), 4) if identifier_hits else None,
                    "supported_answer_rate": None,
                    "citation_correctness": None,
                    "label_status": "awaiting independent review" if missing_label_count else "reviewed",
                    "retrieval_metric_rows": retrieval_scores,
                    "end_to_end_p50_ms": None,
                    "end_to_end_p95_ms": None,
                    "neural_reranker_enabled": include_neural_rerank,
                    "heuristic_rerank_included": include_heuristic_rerank,
                }
                measured = [row for row in retrieval_scores if row.get("status") == "MEASURED"]
                if measured:
                    for name in ("recall_at_5", "recall_at_10", "mrr"):
                        results[profile_key][name] = round(statistics.mean(row[name] for row in measured), 4)
    finally:
        settings.RAG_DENSE_EMBEDDING_PROFILE = original_profile
        settings.RETRIEVAL_CACHE_WARMUP = original_warmup
        settings.CROSS_ENCODER_RERANK_ENABLED = original_cross_encoder
        retrieval_service.invalidate_cache(rewarm_delay=0)
    return {
        "dataset": str(Path(dataset_path)),
        "top_k": top_k,
        "same_corpus_queries_filters_and_rrf": True,
        "reranking_is_separate_experiment": True,
        "results": results,
        "unmeasured": ["supported_answer_rate", "citation_correctness", "end_to_end_latency"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--heuristic-rerank", action="store_true", help="Run a second heuristic rerank comparison")
    parser.add_argument("--neural-rerank", action="store_true", help="Run an isolated cross-encoder rerank comparison")
    parser.add_argument("--output", type=Path, default=ROOT / "evaluation" / "embedding_comparison_results.json")
    args = parser.parse_args()
    report = run(args.dataset, top_k=args.top_k, include_heuristic_rerank=args.heuristic_rerank,
                 include_neural_rerank=args.neural_rerank)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
