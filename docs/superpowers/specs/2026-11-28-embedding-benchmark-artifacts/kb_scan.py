"""Whole-KB scan with the production chunker: chunk counts, duplicate chunk texts (cache potential), token lengths."""
import collections, hashlib, json, sys, time
from pathlib import Path
ROOT = Path(sys.argv[1]); sys.path.insert(0, str(ROOT))
import os; os.environ["HF_HUB_OFFLINE"] = "1"
from backend.app.ingestion.executor import _chunk_pages, _START_SECTION
from backend.app.services.document_extractor import extract_knowledge_pdf_pages, pdf_page_count
from backend.app.services.document_service import document_service
from backend.app.config import settings
from transformers import AutoTokenizer

mini = AutoTokenizer.from_pretrained("sentence-transformers/all-MiniLM-L6-v2")
m3 = AutoTokenizer.from_pretrained(str(Path(__file__).resolve().parent.parent / "models/bge-m3-onnx/onnx"))
seg = max(1, settings.INGESTION_SEGMENT_PAGES)
hashes = collections.Counter(); per_doc = {}; mini_len = []; m3_len = []; t0 = time.perf_counter()
for path in sorted(settings.DOCUMENTS_DIR.iterdir()):
    if path.suffix.lower() not in {".pdf", ".txt", ".md", ".markdown"}:
        continue
    texts = []
    if path.suffix.lower() == ".pdf":
        try:
            total = pdf_page_count(path)
        except Exception as exc:
            print("SKIPPED", type(exc).__name__, path.name[:70], flush=True); continue
        state = _START_SECTION
        for first in range(1, total + 1, seg):
            chunks, state = _chunk_pages(extract_knowledge_pdf_pages(path, first, min(total, first + seg - 1)), path.name, state)
            texts += [c["chunk_text"] for c in chunks]
    else:
        pages = document_service.extract_text_file(path)
        texts = [c["chunk_text"] for p in pages for c in document_service.chunk_page_text(
            text=p["text"], page_number=p["page_number"], document_name=path.name,
            active_section=p["active_section"], active_subsection=p["active_subsection"])]
    per_doc[path.name] = len(texts)
    for t in texts:
        hashes[hashlib.sha256(t.strip().encode()).hexdigest()] += 1
    # token lengths on every 5th chunk (fast enough, representative)
    for t in texts[::5]:
        mini_len.append(len(mini(t)["input_ids"])); m3_len.append(len(m3(t)["input_ids"]))
total = sum(per_doc.values()); unique = len(hashes)
import numpy as np
ml = np.array(mini_len); bl = np.array(m3_len)
print(json.dumps({
    "documents": len(per_doc), "chunks": total, "unique_chunk_texts": unique,
    "duplicate_chunks": total - unique, "duplicate_pct": round(100 * (total - unique) / total, 1),
    "scan_seconds": round(time.perf_counter() - t0, 1),
    "minilm_tokens_p50_p95_max": [int(np.percentile(ml, 50)), int(np.percentile(ml, 95)), int(ml.max())],
    "minilm_pct_over_256": round(100 * float(np.mean(ml > 256)), 1),
    "minilm_mean_tokens_dropped_when_over": round(float(np.mean(ml[ml > 256] - 256)), 1) if (ml > 256).any() else 0,
    "minilm_pct_tokens_dropped_overall": round(100 * float(np.clip(ml - 256, 0, None).sum() / ml.sum()), 1),
    "bge_small_pct_over_512_same_bert_vocab": round(100 * float(np.mean(ml > 512)), 2),
    "bge_m3_tokens_p50_p95_max": [int(np.percentile(bl, 50)), int(np.percentile(bl, 95)), int(bl.max())],
    "bge_m3_pct_over_512": round(100 * float(np.mean(bl > 512)), 1),
    "top_docs_by_chunks": sorted(per_doc.items(), key=lambda kv: -kv[1])[:6],
}, indent=1))
