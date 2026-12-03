import re
import sys
import threading
import time
import hashlib
from contextlib import contextmanager
from pathlib import Path
from typing import List, Dict, Any, Iterator, Optional, Tuple

from backend.app.config import settings
from backend.app.services.document_extractor import clean_knowledge_text, extract_knowledge_pdf_pages

_DOC_META_LOCAL = threading.local()
_TOKENIZER_LOCK = threading.Lock()
_MINILM_TOKENIZER = None


def _get_minilm_tokenizer():
    """Lazily obtain the local MiniLM WordPiece tokenizer without network calls."""
    global _MINILM_TOKENIZER
    if _MINILM_TOKENIZER is not None:
        return _MINILM_TOKENIZER
    with _TOKENIZER_LOCK:
        if _MINILM_TOKENIZER is not None:
            return _MINILM_TOKENIZER
        try:
            from backend.app.services.embedding_service import embedding_service
            tag, model = embedding_service._get_model()
            if tag == "st" and getattr(model, "tokenizer", None) is not None:
                _MINILM_TOKENIZER = model.tokenizer
                return _MINILM_TOKENIZER
        except Exception:
            pass
        from transformers import AutoTokenizer
        model_id = settings.EMBEDDING_MODEL
        if "/" not in model_id:
            model_id = f"sentence-transformers/{model_id}"
        _MINILM_TOKENIZER = AutoTokenizer.from_pretrained(
            model_id,
            local_files_only=True,
        )
        return _MINILM_TOKENIZER


@contextmanager
def bind_document_metadata_cache(
    filename: str,
    file_hash: str = "",
    document_id: str = "",
) -> Iterator[None]:
    """Binds a per-attempt, thread-local metadata cache for a single document."""
    if not getattr(settings, "INGESTION_PHASE3_METADATA_CACHE_ENABLED", True):
        yield
        return
    prev = getattr(_DOC_META_LOCAL, "cache", None)
    _DOC_META_LOCAL.cache = {
        "key": (document_id, filename, file_hash),
        "doc_info": None,
    }
    try:
        yield
    finally:
        _DOC_META_LOCAL.cache = prev


class DocumentService:
    # Curated metadata lookup for known SAP publications
    SAP_DOC_METADATA = {
        "pdfdownload.pdf": {
            "title": "SAP S/4HANA Subscription Order Management (SOM) Guide",
            "module": "SOM / BRIM",
            "product": "SAP S/4HANA BRIM"
        },
        "SAP CC.pdf": {
            "title": "SAP Convergent Charging (CC) Implementation Guide",
            "module": "CC / BRIM",
            "product": "SAP Convergent Charging"
        },
        "SAP CI1.pdf": {
            "title": "SAP Convergent Invoicing Documentation (Part 1)",
            "module": "CI / BRIM",
            "product": "SAP Convergent Invoicing"
        },
        "SAP CI2.pdf": {
            "title": "SAP Convergent Invoicing Documentation (Part 2)",
            "module": "CI / BRIM",
            "product": "SAP Convergent Invoicing"
        },
        "SAP CI3.pdf": {
            "title": "SAP Convergent Invoicing Documentation (Part 3)",
            "module": "CI / BRIM",
            "product": "SAP Convergent Invoicing"
        },
        "SAP CI4.pdf": {
            "title": "SAP Convergent Invoicing Documentation (Part 4)",
            "module": "CI / BRIM",
            "product": "SAP Convergent Invoicing"
        },
        "SAP FI-CA.pdf": {
            "title": "SAP Contract Accounts Receivable and Payable (FI-CA) Guide",
            "module": "FI-CA / BRIM",
            "product": "SAP FI-CA"
        },
        "2020_S4H_BRIM_SOM_Device_as_a_Service.pdf": {
            "title": "SAP S/4HANA BRIM SOM: Device as a Service (DaaS) Architecture",
            "module": "SOM / BRIM",
            "product": "SAP S/4HANA BRIM"
        },
        "Authorizations-in-S4-HANA-and-Fiori.pdf": {
            "title": "Authorizations and Security Architecture in SAP S/4HANA and Fiori",
            "module": "Security / Basis / Fiori",
            "product": "SAP S/4HANA"
        },
        "Billing_and_Revenue_Innovation_Management.pdf": {
            "title": "SAP Billing and Revenue Innovation Management (BRIM) Solution Overview",
            "module": "BRIM Architecture",
            "product": "SAP BRIM"
        },
        "BR234_EN_SOM 2.pdf": {
            "title": "BR234: SAP S/4HANA Subscription Order Management (SOM) Course Handbook",
            "module": "SOM / BRIM",
            "product": "SAP S/4HANA BRIM"
        },
        "BRIM Q Bank.pdf": {
            "title": "SAP BRIM Certification and Technical Interview Question Bank",
            "module": "BRIM Architecture",
            "product": "SAP BRIM"
        },
        "BRIM_AC240_EN_Col16.pdf": {
            "title": "AC240: SAP BRIM Solution Overview & End-to-End Integration Handbook",
            "module": "BRIM Core",
            "product": "SAP BRIM"
        },
        "Budget billing.pdf": {
            "title": "SAP FI-CA & BRIM Budget Billing Plan Configuration Guide",
            "module": "FI-CA / BRIM",
            "product": "SAP FI-CA"
        },
        "E_Book_ABAP_RESTful_Programming_Model_2020_Rel_NW_wwwERPExamsCom.pdf": {
            "title": "ABAP RESTful Application Programming Model (RAP) Reference Guide",
            "module": "ABAP RAP / Development",
            "product": "SAP S/4HANA & BTP"
        },
        "RAR Contract Reversal Process.pdf": {
            "title": "SAP Revenue Accounting and Reporting (RAR) Contract Reversal Process",
            "module": "RAR / Revenue Accounting",
            "product": "SAP S/4HANA RAR"
        },
        "SAP BRIM Press Book 2nd Edition - Expertsoft.pdf": {
            "title": "SAP Press: SAP Billing and Revenue Innovation Management (2nd Edition)",
            "module": "BRIM End-to-End",
            "product": "SAP BRIM"
        },
        "SAP Revenue Recognition (RAR) Processing Flow, Exemptions, Reversals & System Integration.pdf": {
            "title": "SAP RAR Revenue Recognition Processing Flow, Exemptions, & System Integration",
            "module": "RAR / Revenue Accounting",
            "product": "SAP S/4HANA RAR"
        },
        "SAP-PRESS-Catalog-Shop.pdf": {
            "title": "SAP Press Technical & Architecture Publication Catalog",
            "module": "SAP Reference",
            "product": "SAP Ecosystem"
        },
        "SIMPL_OP1709.pdf": {
            "title": "Simplification List for SAP S/4HANA Enterprise Management",
            "module": "S/4HANA Transition",
            "product": "SAP S/4HANA"
        },
        "mg.pdf": {
            "title": "SAP BRIM Master Guide: Solution Landscapes & Implementation Strategy",
            "module": "BRIM Architecture",
            "product": "SAP BRIM"
        },
        "SAP_BRIM_CC_Convergent_Charging_Advanced_Architecture.pdf": {
            "title": "SAP Convergent Charging (CC) Advanced Architecture & Implementation Guide",
            "module": "CC / BRIM",
            "product": "SAP Convergent Charging"
        },
        "SAP_BRIM_FICA_Contract_Accounts_Master_Handbook.pdf": {
            "title": "SAP Contract Accounts Receivable and Payable (FI-CA) Master Configuration & Architecture Guide",
            "module": "FI-CA / BRIM",
            "product": "SAP FI-CA"
        },
        "SAP_BRIM_Convergent_Invoicing_CIT_BIT_Master_Architecture.pdf": {
            "title": "SAP Convergent Invoicing (CI) Consumption & Billable Item Management Master Guide",
            "module": "CI / BRIM",
            "product": "SAP Convergent Invoicing"
        },
        "SAP_BRIM_SOM_Subscription_Order_Management_Master_Guide.pdf": {
            "title": "SAP Subscription Order Management (SOM) Master Configuration & Order Distribution Guide",
            "module": "SOM / BRIM",
            "product": "SAP S/4HANA BRIM"
        },
        "SAP_BRIM_End_to_End_Integration_and_SPRO_Cookbook.pdf": {
            "title": "SAP BRIM End-to-End Integration, SPRO Customizing Cookbook & War-Room Guide",
            "module": "BRIM End-to-End",
            "product": "SAP BRIM"
        }
    }

    @staticmethod
    def get_document_info(filename: str, sample_text: str = "") -> Dict[str, str]:
        """
        Dynamically derives title, module, and product from lookup or content heuristics.
        """
        cache = (
            getattr(_DOC_META_LOCAL, "cache", None)
            if getattr(settings, "INGESTION_PHASE3_METADATA_CACHE_ENABLED", True)
            else None
        )
        if cache is not None and cache["key"][1] == filename and cache["doc_info"] is not None:
            return dict(cache["doc_info"])

        if filename in DocumentService.SAP_DOC_METADATA:
            info = dict(DocumentService.SAP_DOC_METADATA[filename])
            if cache is not None and cache["key"][1] == filename:
                # Known SAP publications have fixed document-level metadata independent of sample_text.
                cache["doc_info"] = dict(info)
            return info

        if cache is not None and cache["key"][1] == filename and "clean_title" in cache:
            lower_fn = cache["lower_fn"]
            clean_title = cache["clean_title"]
        else:
            lower_fn = filename.lower()
            clean_title = re.sub(r"[\-_]+", " ", Path(filename).stem).strip()
            clean_title = re.sub(r"\s+", " ", clean_title).title()
            if cache is not None and cache["key"][1] == filename:
                cache["lower_fn"] = lower_fn
                cache["clean_title"] = clean_title

        lower_txt = sample_text[:1000].lower() if sample_text else ""
        combined = f"{lower_fn} {lower_txt}"

        module = "General SAP"
        product = "SAP ERP"

        if "som" in combined or "subscription" in combined:
            module = "SOM / BRIM"
            product = "SAP S/4HANA BRIM"
        elif "fi-ca" in combined or "fica" in combined or "contract accounts" in combined:
            module = "FI-CA / BRIM"
            product = "SAP FI-CA"
        elif "convergent charging" in combined or " cc " in combined:
            module = "CC / BRIM"
            product = "SAP Convergent Charging"
        elif "convergent invoicing" in combined or " ci " in combined:
            module = "CI / BRIM"
            product = "SAP Convergent Invoicing"
        elif "rar" in combined or "revenue accounting" in combined:
            module = "RAR / Revenue Accounting"
            product = "SAP S/4HANA RAR"
        elif "brim" in combined or "billing and revenue" in combined:
            module = "BRIM Architecture"
            product = "SAP BRIM"
        elif "fiori" in combined or "authorization" in combined or "security" in combined:
            module = "Security / Fiori"
            product = "SAP S/4HANA"
        elif "abap" in combined or "rap" in combined:
            module = "ABAP RAP"
            product = "SAP S/4HANA & BTP"
        elif "s/4" in combined or "s4hana" in combined:
            module = "S/4HANA Core"
            product = "SAP S/4HANA"

        return {
            "title": clean_title,
            "module": module,
            "product": product
        }

    @staticmethod
    def compute_file_hash(file_path: Path) -> str:
        """Computes SHA-256 hash for strict idempotency."""
        from backend.app.ingestion.perf import get_active_tracker
        tracker = get_active_tracker()
        t0 = time.perf_counter() if tracker else 0.0
        hasher = hashlib.sha256()
        with open(file_path, "rb") as f:
            while chunk := f.read(65536):
                hasher.update(chunk)
        result = hasher.hexdigest()
        if tracker:
            tracker.add_stage("metadata_calc_s", time.perf_counter() - t0)
        return result

    @staticmethod
    def clean_text(text: str) -> str:
        """Knowledge-base cleaner (SAP Help Portal boilerplate removed); see document_extractor.clean_knowledge_text."""
        return clean_knowledge_text(text)

    @staticmethod
    def page_headings(cleaned_text: str) -> List[str]:
        """Headings on one cleaned page: numbered sections ("1.1 Flexible Billing", "Chapter 2", "Section 3.4")
        or short uppercase topic titles (returned in title case)."""
        headings = []
        lines = [l.strip() for l in cleaned_text.split("\n") if l.strip()]
        for line in lines:
            if (
                re.match(r"^(?:(?:Section|Chapter)\s+\d+(?:\.\d+)*|\d+(?:\.\d+)+\s+[A-Z0-9].*|\d+\s+[A-Z][A-Za-z0-9\s\-_/:]{3,50})$", line)
                and len(line) < 70
            ):
                headings.append(line)
            elif len(line) < 45 and line.isupper() and not line.startswith("PAGE"):
                headings.append(line.title())
        return headings

    @staticmethod
    def annotate_sections(
        pages: List[Dict[str, Any]], active_section: str = "Overview", active_subsection: str = ""
    ) -> Tuple[List[Dict[str, Any]], Tuple[str, str]]:
        """Adds the active chapter/section to each cleaned page ("page" or "page_number" key), carrying the last
        heading forward across pages. Returns the annotated pages and the state after the last page, so a
        caller that reads a document in segments (the upload queue) continues exactly where it stopped."""
        from backend.app.ingestion.perf import get_active_tracker
        tracker = get_active_tracker()
        t0 = time.perf_counter() if tracker else 0.0
        annotated = []
        for page in pages:
            text = page.get("text", "") or ""
            headings = DocumentService.page_headings(text)
            if headings:
                active_section = headings[0]
                active_subsection = headings[1] if len(headings) > 1 else ""
            annotated.append({
                "page_number": page.get("page_number", page.get("page", 1)),
                "text": text,
                "headings": headings,
                "active_section": active_section,
                "active_subsection": active_subsection,
            })
        if tracker:
            tracker.add_stage("text_preprocessing_s", time.perf_counter() - t0)
        return annotated, (active_section, active_subsection)

    @staticmethod
    def extract_pdf_pages(file_path: Path) -> List[Dict[str, Any]]:
        """
        Extracts text and section structure from each page (PyMuPDF, pypdf fallback), tracking the active
        chapter and section hierarchy across pages. Same page reader and cleaner as the upload queue.
        """
        pages = extract_knowledge_pdf_pages(file_path, 1, sys.maxsize)
        return DocumentService.annotate_sections(pages)[0]

    @staticmethod
    def extract_text_file(file_path: Path) -> List[Dict[str, Any]]:
        """
        Extracts markdown or text files, segmenting by header boundaries (# or ##)
        as pseudo-pages to preserve structure.
        """
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            raw_text = f.read()

        cleaned = DocumentService.clean_text(raw_text)
        if not cleaned:
            return []

        # Split on markdown H1/H2 boundaries (# or ##)
        sections = re.split(r"\n(?=#{1,2}\s+)", cleaned)
        pages_data = []

        for idx, sec in enumerate(sections, start=1):
            sec_clean = sec.strip()
            if not sec_clean:
                continue

            # Detect heading
            first_line = sec_clean.split("\n")[0].strip("# ").strip()
            heading = first_line if first_line and len(first_line) < 80 else f"Section {idx}"

            pages_data.append({
                "page_number": idx,
                "text": sec_clean,
                "headings": [heading],
                "active_section": heading,
                "active_subsection": ""
            })

        return pages_data

    @staticmethod
    def extract_document_pages(file_path: Path) -> List[Dict[str, Any]]:
        """Universal document extractor supporting PDF, Markdown, and text formats."""
        suffix = file_path.suffix.lower()
        if suffix == ".pdf":
            return DocumentService.extract_pdf_pages(file_path)
        elif suffix in [".txt", ".md", ".markdown"]:
            return DocumentService.extract_text_file(file_path)
        else:
            # Fallback for plain text readable formats
            try:
                return DocumentService.extract_text_file(file_path)
            except Exception:
                return []

    @staticmethod
    def _detect_chunk_type(text: str) -> str:
        """Determines the semantic archetype of the chunk."""
        if re.search(r"(?:Step\s+\d+|\bProcedure\b|\bPrerequisites\b|\bHow\s+to\b|\n\s*\d+\.\s+[A-Z])", text, re.IGNORECASE):
            return "procedure"
        if re.search(r"(?:\|.*\|.*\||\bTable\s+\d+|\bField\s+Name\b.*\bDescription\b)", text, re.IGNORECASE):
            return "table"
        if re.search(r"(?:\bOverview\b|\bIntroduction\b|\bArchitecture\b|\bSummary\b)", text, re.IGNORECASE):
            return "overview"
        return "concept"

    @staticmethod
    def _build_chunk_record(
        chunk_idx: int,
        page_number: int,
        document_name: str,
        active_section: str,
        active_subsection: str,
        chunk_content: str,
        doc_info: Dict[str, Any],
        token_count: Optional[int] = None,
    ) -> Dict[str, Any]:
        seg_type = DocumentService._detect_chunk_type(chunk_content)
        meta: Dict[str, Any] = {
            "document_title": doc_info["title"],
            "filename": document_name,
            "page_number": page_number,
            "section": active_section,
            "subsection": active_subsection,
            "chunk_type": seg_type,
            "product": doc_info["product"],
            "module": doc_info["module"],
            "source": "knowledge_base",
            "char_length": len(chunk_content),
            "has_procedure": (seg_type == "procedure"),
            "has_table": (seg_type == "table"),
        }
        if token_count is not None:
            meta["token_count"] = token_count
        return {
            "chunk_index": chunk_idx,
            "page_number": page_number,
            "document_name": document_name,
            "section": active_section,
            "subsection": active_subsection,
            "chunk_text": chunk_content,
            "chunk_type": seg_type,
            "metadata": meta,
        }

    @staticmethod
    def _chunk_page_token_aware(
        cleaned: str,
        page_number: int,
        document_name: str,
        active_section: str,
        active_subsection: str,
        doc_info: Dict[str, Any],
        target_tokens: int,
        overlap_tokens: int,
        max_content_tokens: int,
    ) -> List[Dict[str, Any]]:
        """Structure-aware token-bounded chunker using MiniLM WordPiece offsets.

        Never splits inside SAP identifiers/words and strictly caps each chunk
        at <= max_content_tokens (254) so zero tokens are truncated by MiniLM (256).
        """
        tokenizer = _get_minilm_tokenizer()
        enc = tokenizer(
            cleaned,
            add_special_tokens=False,
            return_offsets_mapping=True,
            truncation=False,
        )
        ids = enc["input_ids"]
        offsets = enc["offset_mapping"]
        n = len(ids)
        if n == 0:
            return []

        effective_target = min(max(32, int(target_tokens)), int(max_content_tokens))
        effective_overlap = min(max(0, int(overlap_tokens)), effective_target // 2)

        if n <= effective_target:
            return [
                DocumentService._build_chunk_record(
                    0, page_number, document_name, active_section, active_subsection,
                    cleaned, doc_info, token_count=n,
                )
            ]

        def _snap_end_to_word(pos: int, floor_pos: int) -> int:
            if pos >= len(cleaned) or pos <= floor_pos:
                return pos
            # Avoid splitting an SAP identifier, path, or word (alnum, _, /, -)
            if cleaned[pos - 1] not in " \t\r\n" and cleaned[pos] not in " \t\r\n":
                ws = max(cleaned.rfind(" ", floor_pos, pos), cleaned.rfind("\n", floor_pos, pos), cleaned.rfind("\t", floor_pos, pos))
                if ws > floor_pos:
                    return ws
            return pos

        def _snap_start_to_word(pos: int, ceil_pos: int) -> int:
            if pos <= 0 or pos >= ceil_pos:
                return pos
            if cleaned[pos - 1] not in " \t\r\n" and cleaned[pos] not in " \t\r\n":
                # Move forward to next whitespace so we don't start mid-identifier
                m = re.search(r"\s+", cleaned[pos:ceil_pos])
                if m:
                    return pos + m.end()
            return pos

        chunks: List[Dict[str, Any]] = []
        chunk_idx = 0
        start_tok = 0

        while start_tok < n:
            end_tok = min(start_tok + effective_target, n)
            char_start = offsets[start_tok][0]
            if chunk_idx > 0:
                char_start = _snap_start_to_word(char_start, offsets[min(end_tok - 1, n - 1)][1])
            char_end = offsets[end_tok - 1][1]

            if end_tok < n and char_end > char_start:
                min_char = char_start + int((char_end - char_start) * 0.60)
                window = cleaned[char_start:char_end]
                rel_min = max(0, min_char - char_start)
                chosen_end: Optional[int] = None

                # 1. Paragraph break
                p_break = window.rfind("\n\n", rel_min)
                if p_break != -1:
                    chosen_end = char_start + p_break
                else:
                    # 2. Numbered step / bullet break
                    step_match = None
                    for m in re.finditer(r"\n(?:\d+\.|\-|\*|Step\s+\d+:?)\s+", window[rel_min:]):
                        step_match = char_start + rel_min + m.start()
                    if step_match and step_match > char_start:
                        chosen_end = step_match
                    else:
                        # 3. Sentence break
                        sent_break = max(window.rfind(". ", rel_min), window.rfind(".\n", rel_min))
                        if sent_break != -1:
                            chosen_end = char_start + sent_break + 1
                        else:
                            # 4. Line break (preserves table rows)
                            line_break = window.rfind("\n", rel_min)
                            if line_break != -1:
                                chosen_end = char_start + line_break

                if chosen_end and chosen_end > char_start:
                    char_end = chosen_end
                else:
                    char_end = _snap_end_to_word(char_end, char_start + 1)

                # Sync end_tok to char_end
                while end_tok > start_tok + 1 and offsets[end_tok - 1][1] > char_end:
                    end_tok -= 1

            chunk_content = cleaned[char_start:char_end].strip()
            if chunk_content:
                # Guarantee zero truncation on re-tokenization
                actual_ids = tokenizer(chunk_content, add_special_tokens=False, truncation=False)["input_ids"]
                while len(actual_ids) > max_content_tokens and end_tok > start_tok + 1:
                    end_tok = max(start_tok + 1, end_tok - max(1, len(actual_ids) - max_content_tokens))
                    char_end = _snap_end_to_word(offsets[end_tok - 1][1], char_start + 1)
                    chunk_content = cleaned[char_start:char_end].strip()
                    actual_ids = tokenizer(chunk_content, add_special_tokens=False, truncation=False)["input_ids"]

                if len(chunk_content) >= 60 or chunk_idx == 0:
                    chunks.append(
                        DocumentService._build_chunk_record(
                            chunk_idx, page_number, document_name, active_section, active_subsection,
                            chunk_content, doc_info, token_count=len(actual_ids),
                        )
                    )
                    chunk_idx += 1

            if end_tok >= n:
                break
            start_tok = max(end_tok - effective_overlap, start_tok + 1)

        return chunks

    @staticmethod
    def deduplicate_chunks(chunks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Deduplicate exact normalized duplicate chunks within the same document and page.

        Preserves repeated content across different documents or different pages, as well as
        chunks with distinct SAP technical identifiers or releases.
        """
        if not chunks:
            return []
        from backend.app.services.sap_technical_patterns import extract_sap_identifiers
        seen: set = set()
        out: List[Dict[str, Any]] = []
        for idx, ch in enumerate(chunks):
            txt = ch.get("chunk_text") or ""
            norm_txt = re.sub(r"\s+", " ", txt.strip().lower())
            techs = tuple(sorted(extract_sap_identifiers(norm_txt)))
            rel = (ch.get("metadata") or {}).get("sap_release") or ch.get("sap_release")
            key = (ch.get("document_name"), ch.get("page_number"), norm_txt, techs, rel)
            if key in seen:
                continue
            seen.add(key)
            ch_copy = dict(ch)
            ch_copy["chunk_index"] = len(out)
            out.append(ch_copy)
        return out

    @staticmethod
    def chunk_page_text(
        text: str,
        page_number: int,
        document_name: str,
        active_section: str,
        active_subsection: str = "",
        target_chunk_size: Optional[int] = None,
        chunk_overlap: Optional[int] = None,
        token_aware: Optional[bool] = None,
        target_tokens: Optional[int] = None,
        overlap_tokens: Optional[int] = None,
        max_content_tokens: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        Structure-aware hierarchical chunker designed for SAP enterprise documentation:
        - Targets 1,000-1,400 chars.
        - Preserves procedure integrity (Title, Prerequisites, Steps 1..N, Result).
        - Preserves tables and structured data.
        - Splits on logical paragraph/procedure breaks rather than cutting sentences.
        """
        if not text or len(text.strip()) < 30:
            return []

        from backend.app.ingestion.perf import get_active_tracker
        tracker = get_active_tracker()
        t_chunk_start = time.perf_counter() if tracker else 0.0
        cleaned = text.strip()
        t_meta = time.perf_counter() if tracker else 0.0
        doc_info = DocumentService.get_document_info(document_name, sample_text=cleaned)
        meta_elapsed = (time.perf_counter() - t_meta) if tracker else 0.0
        if tracker:
            tracker.add_stage("metadata_calc_s", meta_elapsed)

        use_token_aware = (
            bool(token_aware)
            if token_aware is not None
            else bool(getattr(settings, "INGESTION_TOKEN_AWARE_CHUNKING_ENABLED", False))
        )
        if use_token_aware:
            tok_target = int(target_tokens if target_tokens is not None else getattr(settings, "INGESTION_TOKEN_CHUNK_TARGET", 230))
            tok_overlap = int(overlap_tokens if overlap_tokens is not None else getattr(settings, "INGESTION_TOKEN_CHUNK_OVERLAP", 35))
            tok_max = int(max_content_tokens if max_content_tokens is not None else getattr(settings, "INGESTION_TOKEN_MAX_CONTENT", 254))
            tok_chunks = DocumentService._chunk_page_token_aware(
                cleaned,
                page_number=page_number,
                document_name=document_name,
                active_section=active_section,
                active_subsection=active_subsection,
                doc_info=doc_info,
                target_tokens=tok_target,
                overlap_tokens=tok_overlap,
                max_content_tokens=tok_max,
            )
            if tracker:
                tracker.add_stage("chunking_s", max(0.0, (time.perf_counter() - t_chunk_start) - meta_elapsed))
            return DocumentService.deduplicate_chunks(tok_chunks)

        target_chunk_size = int(target_chunk_size if target_chunk_size is not None else getattr(settings, "INGESTION_CHUNK_SIZE", 1200))
        chunk_overlap = int(chunk_overlap if chunk_overlap is not None else getattr(settings, "INGESTION_CHUNK_OVERLAP", 200))
        # Detect structural features
        chunk_type = DocumentService._detect_chunk_type(cleaned)
        has_procedure = (chunk_type == "procedure")
        has_table = (chunk_type == "table")

        # If page text is within standard chunk size range, keep as a single unified chunk
        if len(cleaned) <= target_chunk_size + 350:
            if tracker:
                tracker.add_stage("chunking_s", max(0.0, (time.perf_counter() - t_chunk_start) - meta_elapsed))
            return [{
                "chunk_index": 0,
                "page_number": page_number,
                "document_name": document_name,
                "section": active_section,
                "subsection": active_subsection,
                "chunk_text": cleaned,
                "chunk_type": chunk_type,
                "metadata": {
                    "document_title": doc_info["title"],
                    "filename": document_name,
                    "page_number": page_number,
                    "section": active_section,
                    "subsection": active_subsection,
                    "chunk_type": chunk_type,
                    "product": doc_info["product"],
                    "module": doc_info["module"],
                    "source": "knowledge_base",
                    "char_length": len(cleaned),
                    "has_procedure": has_procedure,
                    "has_table": has_table
                }
            }]

        chunks = []
        start = 0
        text_length = len(cleaned)
        chunk_idx = 0

        while start < text_length:
            end = min(start + target_chunk_size, text_length)

            # If not at the end of the text, seek a clean logical boundary
            if end < text_length:
                # 1. Paragraph boundary
                p_break = cleaned.rfind("\n\n", start + 300, end)
                if p_break != -1:
                    end = p_break
                else:
                    # 2. Numbered step boundary (e.g. "\n1. ", "\n2. ", "\nStep ")
                    step_match = None
                    for m in re.finditer(r"\n(?:\d+\.|\-|\*|Step\s+\d+:?)\s+", cleaned[start + 300 : end]):
                        step_match = start + 300 + m.start()
                    if step_match:
                        end = step_match
                    else:
                        # 3. Sentence boundary (". ", ".\n")
                        sent_break = max(
                            cleaned.rfind(". ", start + 300, end),
                            cleaned.rfind(".\n", start + 300, end)
                        )
                        if sent_break != -1:
                            end = sent_break + 1
                        else:
                            # 4. Line break
                            line_break = cleaned.rfind("\n", start + 300, end)
                            if line_break != -1:
                                end = line_break

            chunk_content = cleaned[start:end].strip()
            if len(chunk_content) >= 60:
                seg_type = DocumentService._detect_chunk_type(chunk_content)
                chunks.append({
                    "chunk_index": chunk_idx,
                    "page_number": page_number,
                    "document_name": document_name,
                    "section": active_section,
                    "subsection": active_subsection,
                    "chunk_text": chunk_content,
                    "chunk_type": seg_type,
                    "metadata": {
                        "document_title": doc_info["title"],
                        "filename": document_name,
                        "page_number": page_number,
                        "section": active_section,
                        "subsection": active_subsection,
                        "chunk_type": seg_type,
                        "product": doc_info["product"],
                        "module": doc_info["module"],
                        "source": "knowledge_base",
                        "char_length": len(chunk_content),
                        "has_procedure": (seg_type == "procedure"),
                        "has_table": (seg_type == "table")
                    }
                })
                chunk_idx += 1

            if end >= text_length:
                break
            start = max(end - chunk_overlap, start + 100)

        if tracker:
            tracker.add_stage("chunking_s", max(0.0, (time.perf_counter() - t_chunk_start) - meta_elapsed))
        return DocumentService.deduplicate_chunks(chunks)


document_service = DocumentService()
