"""Benchmark RAG_DENSE_BACKEND=memory / pgvector_exact / pgvector_hnsw on a synthetic corpus.

Run against a dedicated, migrated, otherwise-empty database (it refuses to touch a database that holds any
document it did not create):

  python -m backend.scripts.benchmark_dense_backends load --chunks 50000 --docs 500
  python -m backend.scripts.manage_dense_index create --profile bge_m3
  python -m backend.scripts.benchmark_dense_backends recall --output scratch/bench/pgv-recall.json
  python -m backend.scripts.benchmark_dense_backends service --backend memory --output ...   (one per process)
  python -m backend.scripts.benchmark_dense_backends unload

Vectors are clustered unit vectors (256 topic centres) so neighbourhoods look like a real corpus rather than
uniform noise; they are synthetic, so the numbers measure the retrieval backends, not answer quality.
`recall`  : dense step only - exact vs HNSW top-k overlap, with no filter, a 1-of-G group filter and a rare
            (1 % of documents) group, plus latency for each.
`service` : RetrievalService.hybrid_search end to end with the chosen backend - cache build time, process RSS
            growth after the cache is built, and per-query latency.
"""
from __future__ import annotations

import argparse
import io
import json
import statistics
import sys
import time
import uuid
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PREFIX = "pgvbench-"
WORDS = ("billable item invoicing dunning payment lot contract account revenue reversal installment plan monitor "
         "transfer raw data convergent charging subscription order provider contract partner settlement "
         "consumption rating discount tax posting clearing document").split()
CENTRES = 256


def _generator(seed: int, dim: int):
    centres = np.random.default_rng(seed + dim).standard_normal((CENTRES, dim)).astype(np.float32)
    centres /= np.linalg.norm(centres, axis=1, keepdims=True)

    def draw(rng, n):
        noise = rng.standard_normal((n, dim)).astype(np.float32)
        noise /= np.linalg.norm(noise, axis=1, keepdims=True)
        v = 0.75 * centres[rng.integers(0, CENTRES, n)] + 0.66 * noise
        return v / np.linalg.norm(v, axis=1, keepdims=True)
    return draw


def _vec(row) -> str:
    return "[" + ",".join(f"{x:.5f}" for x in row) + "]"


def _guard(db):
    from sqlalchemy import text
    foreign = db.execute(text("SELECT count(*) FROM documents WHERE filename NOT LIKE :p"),
                         {"p": PREFIX + "%"}).scalar()
    if foreign:
        raise SystemExit(f"refusing: the database holds {foreign} document(s) this benchmark did not create")


def load(args):
    from backend.app.config import settings
    from backend.app.database import SessionLocal, engine
    from backend.app.services.embedding_profiles import get_profile
    from backend.app.services.embedding_service import embedding_service

    with SessionLocal() as db:
        _guard(db)
    profile = get_profile("bge_m3")
    rng = np.random.default_rng(args.seed)
    draw_dense, draw_base = _generator(args.seed, profile.dimensions), _generator(args.seed, 384)
    per_doc = args.chunks // args.docs
    started = time.perf_counter()
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        docs, chunks, embs = io.StringIO(), io.StringIO(), io.StringIO()
        doc_ids = []
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        for d in range(args.docs):
            doc_id = str(uuid.uuid4())
            doc_ids.append(doc_id)
            groups = [f"g{d % args.groups}"] + (["rare"] if d % 100 == 0 else [])
            docs.write("\t".join([doc_id, f"{PREFIX}{d:05d}.pdf", "bench", uuid.uuid4().hex * 2, "1.0", "1", "pdf",
                                  "0", "official_sap", "completed", "Indexed", "t", "{" + ",".join(groups) + "}",
                                  now, now]) + "\n")
        cur.copy_expert("COPY documents (id, filename, title, file_hash, version, page_count, file_type, "
                        "file_size_bytes, source_tier, status, stage, vector_indexed, allowed_groups, created_at, "
                        "updated_at) FROM STDIN", io.StringIO(docs.getvalue()))
        model, version = embedding_service.embedding_model, embedding_service.embedding_version
        for d, doc_id in enumerate(doc_ids):
            base, dense = draw_base(rng, per_doc), draw_dense(rng, per_doc)
            for i in range(per_doc):
                chunk_id = str(uuid.uuid4())
                words = " ".join(rng.choice(WORDS, size=40))
                chunks.write("\t".join([chunk_id, doc_id, f"{PREFIX}{d:05d}.pdf", str(i), str(1 + i // 4), words,
                                        _vec(base[i]), model, version]) + "\n")
                embs.write("\t".join([str(uuid.uuid4()), chunk_id, profile.key, profile.model, profile.revision,
                                      profile.version, str(profile.dimensions),
                                      profile.preprocessing.replace("\\", "\\\\").replace("\t", "\\t"),
                                      _vec(dense[i])]) + "\n")
            if (d + 1) % 50 == 0 or d + 1 == len(doc_ids):
                cur.copy_expert("COPY document_chunks (id, document_id, document_name, chunk_index, page_number, "
                                "chunk_text, embedding, embedding_model, embedding_version) FROM STDIN",
                                io.StringIO(chunks.getvalue()))
                cur.copy_expert("COPY chunk_embeddings (id, chunk_id, embedding_key, model_name, model_revision, "
                                "embedding_version, dimensions, preprocessing, embedding) FROM STDIN",
                                io.StringIO(embs.getvalue()))
                raw.commit()
                chunks, embs = io.StringIO(), io.StringIO()
                print(f"loaded documents={d + 1} chunks={(d + 1) * per_doc}", flush=True)
        cur.execute("ANALYZE documents; ANALYZE document_chunks; ANALYZE chunk_embeddings")
        raw.commit()
    finally:
        raw.close()
    print(json.dumps({"documents": args.docs, "chunks": per_doc * args.docs, "groups": args.groups,
                      "seconds": round(time.perf_counter() - started, 1), "database": settings.DATABASE_URL.rsplit("/", 1)[1]}))


def unload(_args):
    from sqlalchemy import text
    from backend.app.database import SessionLocal
    with SessionLocal() as db:
        _guard(db)
        n = db.execute(text("DELETE FROM documents WHERE filename LIKE :p"), {"p": PREFIX + "%"}).rowcount
        db.commit()
    print(f"deleted {n} benchmark documents (chunks and sidecar rows cascade)")


def _queries(args, dim):
    rng = np.random.default_rng(args.seed + 7)
    vectors = _generator(args.seed, dim)(rng, args.queries)
    texts = [" ".join(rng.choice(WORDS, size=4)) for _ in range(args.queries)]
    return texts, vectors


def _pct(values):
    values = sorted(values)
    return {"n": len(values), "p50_ms": round(statistics.median(values), 2),
            "p95_ms": round(values[min(len(values) - 1, int(0.95 * len(values)))], 2),
            "mean_ms": round(statistics.mean(values), 2)}


def recall(args):
    from sqlalchemy import text
    from backend.app.config import settings
    from backend.app.database import SessionLocal
    from backend.app.services import dense_backends

    settings.INCLUDE_SELF_AUTHORED_DOCS = False
    _, vectors = _queries(args, 1024)
    filters = {"none": None, "one_group": frozenset({"g0"}), "rare_group": frozenset({"rare"})}
    out = {"queries": args.queries, "ef_search": settings.RAG_PGVECTOR_EF_SEARCH, "results": {}}
    with SessionLocal() as db:
        _guard(db)
        out["chunks"] = db.execute(text("SELECT count(*) FROM chunk_embeddings WHERE embedding_key='bge_m3'")).scalar()
        out["index"] = dense_backends.index_status(db, "bge_m3")
        for name, groups in filters.items():
            for k in (10, args.candidates):
                lat = {"exact": [], "hnsw": []}
                overlap, short = [], 0
                for q in vectors:
                    t = time.perf_counter()
                    exact = dense_backends.nearest(db, "bge_m3", q, limit=k, allowed_groups=groups, exact=True)
                    lat["exact"].append((time.perf_counter() - t) * 1000)
                    t = time.perf_counter()
                    approx = dense_backends.nearest(db, "bge_m3", q, limit=k, allowed_groups=groups, exact=False)
                    lat["hnsw"].append((time.perf_counter() - t) * 1000)
                    truth = {c for c, _ in exact}
                    overlap.append(len(truth & {c for c, _ in approx}) / max(1, len(truth)))
                    short += len(approx) < len(exact)
                out["results"][f"{name}@{k}"] = {
                    "recall": round(statistics.mean(overlap), 4), "min_recall": round(min(overlap), 4),
                    "queries_with_fewer_hnsw_rows": short,
                    "exact": _pct(lat["exact"][1:]), "hnsw": _pct(lat["hnsw"][1:])}
                print(name, k, out["results"][f"{name}@{k}"], flush=True)
    _write(args, out)


def service(args):
    import psutil
    from backend.app.config import settings
    from backend.app.database import SessionLocal
    from backend.app.services.embedding_service import embedding_service
    from backend.app.services.retrieval_service import RetrievalService

    settings.RAG_DENSE_BACKEND = args.backend
    settings.RAG_DENSE_EMBEDDING_PROFILE = "bge_m3"
    settings.RETRIEVAL_CACHE_WARMUP = False
    texts, dense = _queries(args, 1024)
    _, base = _queries(args, 384)
    by_text = {t: i for i, t in enumerate(texts)}
    embedding_service.embed_profile_batch = lambda key, batch, **kw: [
        (dense if key == "bge_m3" else base)[by_text[t]].tolist() for t in batch]
    embedding_service.embed_text = lambda t: base[by_text[t]].tolist()
    embedding_service.embed_batch = lambda batch, **kw: [base[by_text[t]].tolist() for t in batch]

    proc = psutil.Process()
    svc = RetrievalService()
    groups = frozenset({"g0", "g1", "g2", "g3"})
    with SessionLocal() as db:
        _guard(db)
        rss0 = proc.memory_info().rss
        t = time.perf_counter()
        svc.hybrid_search(db, texts[0], top_k=10, allowed_groups=groups)
        first = (time.perf_counter() - t) * 1000
        rss1 = proc.memory_info().rss
        lat = []
        for q in texts[1:]:
            svc._query_result_cache.clear()
            t = time.perf_counter()
            svc.hybrid_search(db, q, top_k=10, allowed_groups=groups)
            lat.append((time.perf_counter() - t) * 1000)
    matrix = svc._profile_caches.get("bge_m3", (None, np.zeros((0, 0))))[1]
    out = {"backend": args.backend, "first_query_including_cache_build_ms": round(first, 1),
           "rss_growth_after_cache_build_mb": round((rss1 - rss0) / 2**20, 1),
           "rss_after_mb": round(proc.memory_info().rss / 2**20, 1),
           "dense_matrix_mb": round(matrix.nbytes / 2**20, 1), "dense_matrix_shape": list(matrix.shape),
           "hybrid_search": _pct(lat)}
    print(json.dumps(out))
    _write(args, out)


def _write(args, out):
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(json.dumps(out, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("load", "unload", "recall", "service"))
    parser.add_argument("--chunks", type=int, default=50000)
    parser.add_argument("--docs", type=int, default=500)
    parser.add_argument("--groups", type=int, default=10)
    parser.add_argument("--queries", type=int, default=50)
    parser.add_argument("--candidates", type=int, default=200)
    parser.add_argument("--backend", default="memory", choices=("memory", "pgvector_exact", "pgvector_hnsw"))
    parser.add_argument("--seed", type=int, default=20261209)
    parser.add_argument("--output")
    args = parser.parse_args()
    {"load": load, "unload": unload, "recall": recall, "service": service}[args.command](args)


if __name__ == "__main__":
    main()
