"""SAP BRIM identifier-labelled retrieval evaluation (dense / hybrid / lexical-only), one profile per process.

  python -m backend.evaluation.run_identifier_retrieval_eval --profile bge_m3 --output <file.json>
  python -m backend.evaluation.run_identifier_retrieval_eval --profile minilm --modes dense,hybrid,lexical

Labels (datasets/sap_brim_identifier_retrieval_v1.jsonl): each answerable case names the SAP identifiers a
correct answer must be grounded on. For purpose questions those identifiers were verified against public SAP
transaction catalogues; for identifier questions the identifier itself is the label. A chunk is relevant when
its text contains one of the case's identifiers as a whole token. Labels are independent of the retriever (no
chunk ids from any retrieval run), but they are agent-verified, not SME-reviewed — report them as such.

Metrics per answerable case: hit@1, hit@5, MRR@10, nDCG@10 (binary relevance, ideal = min(10, relevant chunks
in the corpus)) and identifier recall@5/@10 (share of expected identifiers present in the top-k text). Top-1
raw dense cosine and calibrated hybrid score are recorded for answerable and out-of-domain cases so
thresholds can be set per profile from measured distributions. Read-only: nothing is written to the DB.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATASET = Path(__file__).resolve().parent / "datasets" / "sap_brim_identifier_retrieval_v1.jsonl"


def _pattern(identifier: str):
    return re.compile(r"(?<![A-Za-z0-9_/])" + re.escape(identifier) + r"(?![A-Za-z0-9_])", re.IGNORECASE)


def _case_metrics(case, ranked_ids, texts_by_id, relevant_ids):
    patterns = [_pattern(i) for i in case["expected_identifiers"]]
    rel = [cid in relevant_ids for cid in ranked_ids[:10]]
    first = next((i for i, r in enumerate(rel, 1) if r), None)
    dcg = sum(1 / math.log2(i + 1) for i, r in enumerate(rel, 1) if r)
    idcg = sum(1 / math.log2(i + 1) for i in range(1, min(10, len(relevant_ids)) + 1))

    def id_recall(k):
        text = "\n".join(texts_by_id[c] for c in ranked_ids[:k])
        return sum(bool(p.search(text)) for p in patterns) / len(patterns)

    return {"hit_at_1": float(bool(rel[:1] and rel[0])), "hit_at_5": float(any(rel[:5])),
            "mrr_at_10": 1 / first if first else 0.0, "ndcg_at_10": dcg / idcg if idcg else 0.0,
            "identifier_recall_at_5": id_recall(5), "identifier_recall_at_10": id_recall(10)}


def _summ(rows, keys):
    return {k: round(statistics.mean(r[k] for r in rows), 4) for k in keys} if rows else {}


def _dist(values):
    if not values:
        return None
    v = sorted(values)
    return {"n": len(v), "min": round(v[0], 4), "p10": round(float(np.percentile(v, 10)), 4),
            "median": round(float(np.median(v)), 4), "p90": round(float(np.percentile(v, 90)), 4),
            "max": round(v[-1], 4)}


def run(profile_key: str, modes, split: str, top_k: int = 10):
    from sqlalchemy import text
    from backend.app.config import settings
    from backend.app.database import SessionLocal
    from backend.app.models.chunk import DocumentChunk
    from backend.app.models.chunk_embedding import ChunkEmbedding
    from backend.app.services.embedding_coverage import compatible_sidecar
    from backend.app.services.embedding_profiles import get_profile
    from backend.app.services.embedding_service import embedding_service
    from backend.app.services.reranking_service import reranking_service
    from backend.app.services.retrieval_service import retrieval_service

    metric_keys = ("hit_at_1", "hit_at_5", "mrr_at_10", "ndcg_at_10", "identifier_recall_at_5",
                   "identifier_recall_at_10")
    cases = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]
    if split != "all":
        cases = [c for c in cases if c["split"] == split]
    profile = get_profile(profile_key)
    settings.RAG_DENSE_EMBEDDING_PROFILE = profile_key
    settings.RETRIEVAL_CACHE_WARMUP = False
    settings.CROSS_ENCODER_RERANK_ENABLED = False

    with SessionLocal() as db:
        rows = db.execute(text("SELECT id, chunk_text FROM document_chunks")).all()
        texts_by_id = {r[0]: r[1] for r in rows}
        relevant = {c["id"]: {cid for cid, t in texts_by_id.items()
                              if any(_pattern(i).search(t) for i in c["expected_identifiers"])} for c in cases}
        if profile_key == "minilm":
            vec_rows = db.query(DocumentChunk.id, DocumentChunk.embedding).all()
        else:
            vec_rows = (db.query(DocumentChunk.id, ChunkEmbedding.embedding)
                        .join(ChunkEmbedding, compatible_sidecar(profile)).all())
        ids = [r[0] for r in vec_rows]
        matrix = np.asarray([np.asarray(r[1], dtype=np.float32) for r in vec_rows], dtype=np.float32)

        def qvec(q):
            if profile_key == "minilm":
                return np.asarray(embedding_service.embed_text(q), dtype=np.float32)
            return np.asarray(embedding_service.embed_profile_batch(profile_key, [q], query=True)[0], np.float32)

        report = {"profile": profile_key, "model": profile.model, "revision": profile.revision,
                  "runtime": embedding_service.base_runtime() if profile_key == "minilm"
                  else embedding_service.dense_runtime(),
                  "split": split, "corpus_chunks": len(texts_by_id), "dense_vectors": len(ids),
                  "label_status": "agent_verified_pending_sme", "modes": {}}
        for mode in modes:
            per_case, answerable, ood_top, ans_top, latency = [], [], [], [], []
            original = retrieval_service._query_vectors_or_fallback
            if mode == "lexical":
                retrieval_service._query_vectors_or_fallback = lambda pk, qs: (None, 0)
            retrieval_service.invalidate_cache(rewarm_delay=0)
            try:
                for case in cases:
                    started = time.perf_counter()
                    if mode == "dense":
                        sims = matrix @ qvec(case["query"])
                        order = np.argsort(-sims)[:top_k]
                        ranked = [ids[i] for i in order]
                        top_score = float(sims[order[0]])
                    elif mode == "reranked":
                        # The production path: hybrid candidates (TOP_K) -> heuristic KB rerank. Its top score
                        # is what SIMILARITY_THRESHOLD judges ("sufficient evidence").
                        candidates = retrieval_service.hybrid_search(db, case["query"], top_k=settings.TOP_K)
                        reranked, top_score, sufficient = reranking_service.rerank_kb(
                            case["query"], candidates, top_n=top_k)
                        ranked = [r["chunk_id"] for r in reranked]
                    else:
                        results = retrieval_service.hybrid_search(db, case["query"], top_k=top_k)
                        ranked = [r["chunk_id"] for r in results]
                        top_score = float(results[0]["score"]) if results else 0.0
                    latency.append((time.perf_counter() - started) * 1000)
                    row = {"id": case["id"], "category": case["category"], "split": case["split"],
                           "top_score": round(float(top_score), 4)}
                    if mode == "reranked":
                        row["sufficient_evidence"] = bool(sufficient)
                    if case["answerable"]:
                        row.update({k: round(v, 4) for k, v in
                                    _case_metrics(case, ranked, texts_by_id, relevant[case["id"]]).items()})
                        row["relevant_in_corpus"] = len(relevant[case["id"]])
                        answerable.append(row)
                        ans_top.append(top_score)
                    else:
                        ood_top.append(top_score)
                    per_case.append(row)
            finally:
                retrieval_service._query_vectors_or_fallback = original
            by_category = {}
            for row in answerable:
                by_category.setdefault(row["category"], []).append(row)
            report["modes"][mode] = {
                "score_kind": {"dense": "raw cosine", "reranked": "heuristic rerank top score"}.get(
                    mode, "calibrated hybrid score"),
                "answerable": _summ(answerable, metric_keys),
                "by_category": {k: _summ(v, metric_keys) for k, v in sorted(by_category.items())},
                "by_split": {s: _summ([r for r in answerable if r["split"] == s], metric_keys)
                             for s in sorted({r["split"] for r in answerable})},
                "top1_score_answerable": _dist(ans_top), "top1_score_out_of_domain": _dist(ood_top),
                "threshold_sweep": {f"{t:.2f}": {"answerable_accepted": round(sum(v >= t for v in ans_top) / len(ans_top), 4)
                                                 if ans_top else None,
                                                 "out_of_domain_accepted": round(sum(v >= t for v in ood_top) / len(ood_top), 4)
                                                 if ood_top else None}
                                    for t in (0.30, 0.40, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80)},
                "latency_ms": {"p50": round(float(np.median(latency[1:] or latency)), 2),
                               "p95": round(float(np.percentile(latency[1:] or latency, 95)), 2)},
                "cases": per_case,
            }
            summary = report["modes"][mode]["answerable"]
            print(f"{profile_key} {mode}: " + " ".join(f"{k}={v}" for k, v in summary.items()), flush=True)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--modes", default="dense,hybrid,reranked,lexical")
    parser.add_argument("--split", default="all", choices=("all", "dev", "heldout"))
    parser.add_argument("--output")
    args = parser.parse_args()
    report = run(args.profile, [m for m in args.modes.split(",") if m], args.split)
    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
