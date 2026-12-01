"""Embedding benchmark harness (scratch only; never touches the project DB).

usage:
  embed_bench.py throughput <variant> --threads N --batch B --sample K
  embed_bench.py full <variant> --threads N --batch B          -> vectors/<variant>.npy (+ _q.npy for queries)

variants:
  st_minilm          SentenceTransformer all-MiniLM-L6-v2 (legacy column; max 256 tokens)
  st_m3              SentenceTransformer BAAI/bge-m3 @5617a9f, max_seq_length 8192  (current production path)
  st_small           SentenceTransformer BAAI/bge-small-en-v1.5 @5c38ec7, max 512, query prefix
  ort_m3_fp32        ONNX Runtime, official BAAI onnx export @5617a9f
  ort_m3_int8        ONNX Runtime, dynamic INT8 quantization of the official export
  ort_small_fp32 / ort_small_int8
"""
import argparse, json, os, random, sys, time
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
MODELS = HERE.parent / "models"
CORPUS = HERE / "corpus.jsonl"
QUERIES = HERE / "queries.jsonl"
VEC = HERE / "vectors"
M3_REV = "5617a9f61b028005a4858fdac845db406aefb181"
SMALL_REV = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
SMALL_PREFIX = "Represent this sentence for searching relevant passages: "

VARIANTS = {
    "st_minilm": dict(kind="st", model="sentence-transformers/all-MiniLM-L6-v2", rev=None, maxlen=None, prefix=""),
    "st_m3": dict(kind="st", model="BAAI/bge-m3", rev=M3_REV, maxlen=8192, prefix=""),
    "st_small": dict(kind="st", model="BAAI/bge-small-en-v1.5", rev=SMALL_REV, maxlen=512, prefix=SMALL_PREFIX),
    "ort_m3_fp32": dict(kind="ort", onnx=MODELS / "bge-m3-onnx/onnx/model.onnx", tok=MODELS / "bge-m3-onnx/onnx", maxlen=8192, prefix=""),
    "ort_m3_int8": dict(kind="ort", onnx=MODELS / "bge-m3-int8/model.onnx", tok=MODELS / "bge-m3-onnx/onnx", maxlen=8192, prefix=""),
    "ort_small_fp32": dict(kind="ort", onnx=MODELS / "bge-small-onnx/onnx/model.onnx", tok=None, maxlen=512, prefix=SMALL_PREFIX),
    "ort_small_int8": dict(kind="ort", onnx=MODELS / "bge-small-int8/model.onnx", tok=None, maxlen=512, prefix=SMALL_PREFIX),
}


def peak_rss_mb():
    try:
        import psutil
        i = psutil.Process().memory_info()
        return round((getattr(i, "peak_wset", None) or i.rss) / 2**20)
    except Exception:
        return None


class STEncoder:
    def __init__(self, cfg, threads):
        os.environ["HF_HUB_OFFLINE"] = "1"
        import torch
        torch.set_num_threads(threads)
        from sentence_transformers import SentenceTransformer
        kw = {"revision": cfg["rev"]} if cfg["rev"] else {}
        self.m = SentenceTransformer(cfg["model"], device="cpu", **kw)
        if cfg["maxlen"]:
            self.m.max_seq_length = cfg["maxlen"]
        self.tokenizer = self.m.tokenizer

    def encode(self, texts, batch):
        v = self.m.encode(texts, batch_size=batch, convert_to_numpy=True, normalize_embeddings=True,
                          show_progress_bar=False)
        return np.asarray(v, dtype=np.float32)


class ORTEncoder:
    def __init__(self, cfg, threads):
        import onnxruntime as ort
        from transformers import AutoTokenizer
        os.environ["HF_HUB_OFFLINE"] = "1"
        tok_src = cfg["tok"] or (MODELS / "bge-small-onnx")
        if cfg["tok"] is None:  # bge-small onnx folder has no tokenizer: use the pinned HF cache snapshot
            self.tokenizer = AutoTokenizer.from_pretrained("BAAI/bge-small-en-v1.5", revision=SMALL_REV)
        else:
            self.tokenizer = AutoTokenizer.from_pretrained(str(tok_src))
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.sess = ort.InferenceSession(str(cfg["onnx"]), so, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.sess.get_inputs()}
        self.maxlen = cfg["maxlen"]

    def encode(self, texts, batch):
        order = sorted(range(len(texts)), key=lambda i: -len(texts[i]))  # length-sorted -> minimal padding
        out = np.zeros((len(texts), 0), dtype=np.float32)
        res = [None] * len(texts)
        for s in range(0, len(order), batch):
            idx = order[s:s + batch]
            enc = self.tokenizer([texts[i] for i in idx], padding=True, truncation=True, max_length=self.maxlen,
                                 return_tensors="np")
            feed = {k: enc[k].astype(np.int64) for k in ("input_ids", "attention_mask", "token_type_ids")
                    if k in self.inputs and k in enc}
            if "token_type_ids" in self.inputs and "token_type_ids" not in feed:
                feed["token_type_ids"] = np.zeros_like(feed["input_ids"])
            hidden = self.sess.run(None, feed)[0]
            cls = hidden[:, 0, :] if hidden.ndim == 3 else hidden  # CLS pooling (both BGE models)
            cls = cls / np.linalg.norm(cls, axis=1, keepdims=True)
            for j, i in enumerate(idx):
                res[i] = cls[j]
        return np.stack(res).astype(np.float32)


def load(variant, threads):
    cfg = VARIANTS[variant]
    return cfg, (STEncoder if cfg["kind"] == "st" else ORTEncoder)(cfg, threads)


def corpus_texts():
    return [json.loads(l)["text"] for l in CORPUS.open(encoding="utf-8")]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["throughput", "full"])
    ap.add_argument("variant", choices=sorted(VARIANTS))
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--sample", type=int, default=256)
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    t0 = time.perf_counter()
    cfg, enc = load(a.variant, a.threads)
    load_s = time.perf_counter() - t0
    texts = corpus_texts()
    if a.mode == "throughput":
        rnd = random.Random(1234)
        sample = rnd.sample(texts, min(a.sample, len(texts)))  # identical sample for every variant
        enc.encode(sample[:a.batch], a.batch)  # warm-up
        t = time.perf_counter()
        enc.encode(sample, a.batch)
        dt = time.perf_counter() - t
        print(json.dumps({"variant": a.variant, "tag": a.tag, "threads": a.threads, "batch": a.batch,
                          "chunks": len(sample), "seconds": round(dt, 2), "chunks_per_s": round(len(sample) / dt, 2),
                          "ms_per_chunk": round(dt / len(sample) * 1000, 1), "load_s": round(load_s, 1),
                          "peak_rss_mb": peak_rss_mb(), "pid": os.getpid(), "t_end": time.time()}), flush=True)
    else:
        VEC.mkdir(exist_ok=True)
        t = time.perf_counter()
        v = enc.encode(texts, a.batch)
        dt = time.perf_counter() - t
        np.save(VEC / f"{a.variant}.npy", v)
        queries = [json.loads(l)["query"] for l in QUERIES.open(encoding="utf-8")]
        q = enc.encode([cfg["prefix"] + x for x in queries], 32)
        np.save(VEC / f"{a.variant}_q.npy", q)
        print(json.dumps({"variant": a.variant, "threads": a.threads, "batch": a.batch, "chunks": len(texts),
                          "seconds": round(dt, 1), "chunks_per_s": round(len(texts) / dt, 2),
                          "peak_rss_mb": peak_rss_mb()}), flush=True)


if __name__ == "__main__":
    main()
