"""Aggregate throughput of one shared ORT INT8 session under different locking/thread layouts (256 chunks total)."""
import json, random, sys, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import embed_bench as eb

texts = eb.corpus_texts()
sample = random.Random(1234).sample(texts, 256)
halves = [sample[0::2], sample[1::2]]

for label, intra, callers, use_lock in [("A lock, intra8, 2 callers", 8, 2, True),
                                         ("B nolock, intra8, 2 callers", 8, 2, False),
                                         ("C nolock, intra4, 2 callers", 4, 2, False)]:
    _, enc = eb.load("ort_m3_int8", intra)
    enc.encode(sample[:8], 8)
    lock = threading.Lock()

    def work(chunks):
        for s in range(0, len(chunks), 8):
            if use_lock:
                with lock:
                    enc.encode(chunks[s:s + 8], 8)
            else:
                enc.encode(chunks[s:s + 8], 8)

    t = time.perf_counter()
    ths = [threading.Thread(target=work, args=(h,)) for h in halves[:callers]]
    [x.start() for x in ths]; [x.join() for x in ths]
    dt = time.perf_counter() - t
    print(json.dumps({"layout": label, "seconds": round(dt, 1), "chunks_per_s": round(256 / dt, 2),
                      "peak_rss_mb": eb.peak_rss_mb()}), flush=True)
    del enc
