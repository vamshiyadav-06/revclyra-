"""Compare stored benchmark vectors. Dense-only retrieval over the same 2,135 production chunks and 228 queries.

Fidelity: candidate vs the current production encoder (st_m3) — no labels needed; identical rankings = identical
retrieval behaviour downstream (BM25, RRF, rerank and citations consume the same ranked chunks).
Proxies (NOT gold accuracy): identifier hit@k and module precision@5; paired bootstrap CI vs st_m3.
"""
import collections, json, random, sys
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
VEC = HERE / "vectors"
corpus = [json.loads(l) for l in (HERE / "corpus.jsonl").open(encoding="utf-8")]
queries = [json.loads(l) for l in (HERE / "queries.jsonl").open(encoding="utf-8")]
texts_cf = [c["text"].casefold() for c in corpus]
REF = "st_m3"
variants = [v for v in sys.argv[1:]] or sorted(p.stem for p in VEC.glob("*.npy") if not p.stem.endswith("_q"))


def doc_modules(name):
    n = name.casefold(); m = set()
    if "convergent charging" in n: m.add("CC")
    if "convergent invoicing" in n: m.add("CI")
    if "fi-ca" in n: m.add("FI-CA")
    if "tcodes" in n: m |= {"CC", "CI", "FI-CA"}
    return m


chunk_mod = [doc_modules(c["doc"]) for c in corpus]


def rank(variant, k=10):
    C = np.load(VEC / f"{variant}.npy"); Q = np.load(VEC / f"{variant}_q.npy")
    S = Q @ C.T
    top = np.argsort(-S, axis=1)[:, :k]
    return C, Q, top


def boot_diff(a, b, n=4000, seed=7):
    a = np.asarray(a, float); b = np.asarray(b, float); r = random.Random(seed); idx = list(range(len(a))); d = []
    for _ in range(n):
        s = [r.choice(idx) for _ in idx]; d.append(a[s].mean() - b[s].mean())
    return round(float(np.percentile(d, 2.5)), 3), round(float(np.percentile(d, 97.5)), 3)


# proxy label sets
id_q = [i for i, q in enumerate(queries) if q["identifiers"]
        and all(any(x.casefold() in t for t in texts_cf) for x in q["identifiers"])]
mod_q = [i for i, q in enumerate(queries) if q["modules"] and set(q["modules"]) <= {"CC", "CI", "FI-CA"}
         and not q["refusal"]]
print(f"corpus={len(corpus)} chunks, queries={len(queries)}; identifier-answerable={len(id_q)}; module-scorable={len(mod_q)}")
print("module tag vocabulary:", collections.Counter(m for q in queries for m in q["modules"]).most_common())

ref_C, ref_Q, ref_top = rank(REF)
per = {}
for v in variants:
    C, Q, top = rank(v)
    row = {}
    if v != REF and C.shape == ref_C.shape:
        cos = np.sum(C * ref_C, axis=1); qcos = np.sum(Q * ref_Q, axis=1)
        row["chunk_cos_mean/min"] = f"{cos.mean():.4f}/{cos.min():.4f}"
        row["query_cos_mean/min"] = f"{qcos.mean():.4f}/{qcos.min():.4f}"
    if v != REF:
        row["top1_same"] = round(float(np.mean(top[:, 0] == ref_top[:, 0])), 3)
        row["overlap@5"] = round(float(np.mean([len(set(a[:5]) & set(b[:5])) / 5 for a, b in zip(top, ref_top)])), 3)
        row["overlap@10"] = round(float(np.mean([len(set(a) & set(b)) / 10 for a, b in zip(top, ref_top)])), 3)
    hit5 = [all(x.casefold() in "\n".join(texts_cf[j] for j in top[i, :5]) for x in queries[i]["identifiers"]) for i in id_q]
    hit10 = [all(x.casefold() in "\n".join(texts_cf[j] for j in top[i, :10]) for x in queries[i]["identifiers"]) for i in id_q]
    modp = [np.mean([bool(chunk_mod[j] & set(queries[i]["modules"])) for j in top[i, :5]]) for i in mod_q]
    row["ident_hit@5"] = round(float(np.mean(hit5)), 3); row["ident_hit@10"] = round(float(np.mean(hit10)), 3)
    row["module_p@5"] = round(float(np.mean(modp)), 3)
    per[v] = (row, hit5, hit10, modp)

for v, (row, hit5, hit10, modp) in per.items():
    if v != REF:
        _, rh5, rh10, rmp = per[REF]
        row["Δhit@5 95%CI"] = boot_diff(hit5, rh5); row["Δhit@10 95%CI"] = boot_diff(hit10, rh10)
        row["Δmodule_p@5 95%CI"] = boot_diff(modp, rmp)
    print(f"\n[{v}]" + (" (reference: current production bge-m3 PyTorch)" if v == REF else ""))
    for k, val in row.items():
        print(f"  {k:22s} {val}")
