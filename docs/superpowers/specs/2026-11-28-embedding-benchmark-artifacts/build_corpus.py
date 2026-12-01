"""Chunk a fixed document subset with the production extractor + chunker (executor._chunk_pages)."""
import hashlib, json, sys, time
from pathlib import Path
ROOT = Path(sys.argv[1]); OUT = Path(sys.argv[2])
sys.path.insert(0, str(ROOT))
from backend.app.ingestion.executor import _chunk_pages, _START_SECTION
from backend.app.services.document_extractor import extract_knowledge_pdf_pages, pdf_page_count
from backend.app.config import settings
DOCS = [
 "00_Master_All_SAP_TCodes.pdf",
 "SAP FI-CA and Convergent Invoicing - Transaction code reference.pdf",
 "SAP Convergent Invoicing - Transaction code reference transcription _S4CORE 104_.pdf",
 "SAP Convergent Invoicing - Foundations_ architecture and end-to-end flow independent study guide.pdf",
 "SAP Convergent Invoicing - Billing_ invoicing and FI-CA implementation workbook _Volume 3_.pdf",
 "SAP Convergent Invoicing - Operations_ troubleshooting and governance implementation workbook _Volume 5_.pdf",
 "SAP Convergent Invoicing - Implementation insights and troubleshooting _Community Volume 1_.pdf",
 "SAP Convergent Invoicing - S4HANA BRIM technical configuration and execution guide _CI-01 to CI-12_.pdf",
 "SAP Convergent Invoicing - Billing plans and recurring and one-time item generation casebook.pdf",
 "SAP FI-CA - Invoicing process documentation _SAP ERP 6.0 EHP7 SP28_.pdf",
 "SAP FI-CA - Contract accounts receivable and payable fundamentals _SAP ERP 6.0 EHP7 SP28_ Part 1_.pdf",
 "SAP FI-CA - Complete functional overview and detailed explanation.pdf",
 "SAP S4HANA BRIM FI-CA - Technical implementation and financial operations guide _FI-CA-01 to FI-CA-11_.pdf",
 "SAP Convergent Charging - Getting started and implementation overview _2025.2_.pdf",
 "SAP Convergent Charging - S4HANA BRIM technical configuration and execution guide _CC-01 to CC-12_.pdf",
 "SAP Convergent Charging - Master guide _4.1_.pdf",
 "SAP Convergent Charging - System operations guide _4.1_.pdf",
]
seg = max(1, settings.INGESTION_SEGMENT_PAGES)
n = 0
with OUT.open("w", encoding="utf-8") as fh:
    for name in DOCS:
        path = settings.DOCUMENTS_DIR / name
        t = time.perf_counter(); total = pdf_page_count(path); state = _START_SECTION; count = 0
        for first in range(1, total + 1, seg):
            pages = extract_knowledge_pdf_pages(path, first, min(total, first + seg - 1))
            chunks, state = _chunk_pages(pages, name, state)
            for c in chunks:
                text = c["chunk_text"]
                fh.write(json.dumps({"id": n, "doc": name, "page": c.get("page_number"), "section": c.get("section"),
                                     "text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}) + "\n")
                n += 1; count += 1
        print(f"{count:5d} chunks {total:4d}p {time.perf_counter()-t:6.1f}s  {name[:80]}", flush=True)
print("TOTAL", n)
