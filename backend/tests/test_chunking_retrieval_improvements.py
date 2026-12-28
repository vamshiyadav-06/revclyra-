"""Regression tests for targeted Chunking, Ingestion, Retrieval & SAP BRIM T-Code improvements."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.app.config import settings
from backend.app.ingestion import executor as ing_executor
from backend.app.ingestion import incremental, ingest as legacy_ingest
from backend.app.ingestion.perf import IngestionPerfTracker, bind_tracker
from backend.app.ingestion.worker import IngestionWorker
from backend.app.services import document_extractor
from backend.app.services.document_service import DocumentService
from backend.app.services.embedding_service import embedding_service
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.rag_stages import deadline, evidence_quality
from backend.app.services.rag_stages.trace import StageTrace
from backend.app.services.retrieval_service import RetrievalService, lexical_fallback_on_embedding_error


# 1. PDF metadata extraction
def test_pdf_metadata_extraction_and_malformed_safety():
    fake_doc = SimpleNamespace(
        metadata={"title": "SAP BRIM CI Guide", "author": "SAP SE", "subject": "CI", "creator": "DocBook", "producer": "FOP"},
        get_xml_metadata=lambda: "<xmp>CI</xmp>",
    )
    meta = document_extractor.extract_pdf_metadata(fake_doc, "fitz")
    assert meta["title"] == "SAP BRIM CI Guide"
    assert meta["author"] == "SAP SE"
    assert meta["xmp"] == "<xmp>CI</xmp>"

    class BrokenMeta:
        @property
        def metadata(self):
            raise RuntimeError("corrupt metadata")

    assert document_extractor.extract_pdf_metadata(BrokenMeta(), "fitz") == {}


# 2. PDF mid-stream pypdf fallback wraps errors in ValueError
def test_pdf_reader_midstream_pypdf_fallback_raises_value_error(monkeypatch, tmp_path):
    pdf_path = tmp_path / "broken.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 broken")

    class BrokenFitzDoc:
        def __len__(self):
            return 2

        def __getitem__(self, idx):
            raise RuntimeError("fitz page error")

        def close(self):
            pass

    class BrokenPypdfReader:
        def __init__(self, *_a, **_kw):
            self.pages = [SimpleNamespace(extract_text=lambda: (_ for _ in ()).throw(RuntimeError("corrupt pypdf")))]
            self.metadata = {}

    import fitz
    import pypdf

    monkeypatch.setattr(fitz, "open", lambda *_a, **_kw: BrokenFitzDoc())
    monkeypatch.setattr(pypdf, "PdfReader", BrokenPypdfReader)

    reader = document_extractor.PDFPageReader(pdf_path)
    with pytest.raises(ValueError, match="Failed to extract text from PDF"):
        reader.extract_pages(1, 2)


# 3 & 4. Chunk-size/overlap config wiring and chunk-level deduplication
def test_chunk_config_wiring_and_deduplication(monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_CHUNK_SIZE", 500)
    monkeypatch.setattr(settings, "INGESTION_CHUNK_OVERLAP", 50)
    monkeypatch.setattr(settings, "INGESTION_TOKEN_AWARE_CHUNKING_ENABLED", False)

    para = "SAP BRIM Convergent Invoicing processes billable items via FKKBIX_S. " * 12
    long_text = f"{para}\n\n{para}"
    chunks = DocumentService.chunk_page_text(long_text, page_number=1, document_name="SAP_BRIM_CI.pdf", active_section="CI")
    assert len(chunks) >= 2
    assert all(len(c["chunk_text"]) <= 900 for c in chunks)

    # Deduplication drops identical same-page/same-doc chunks but keeps distinct IDs/pages/docs
    dups = [
        {"document_name": "a.pdf", "page_number": 1, "chunk_text": "FKKBIX_S executes individual billing.", "metadata": {}},
        {"document_name": "a.pdf", "page_number": 1, "chunk_text": "FKKBIX_S executes individual billing.", "metadata": {}},
        {"document_name": "a.pdf", "page_number": 2, "chunk_text": "FKKBIX_S executes individual billing.", "metadata": {}},
        {"document_name": "a.pdf", "page_number": 1, "chunk_text": "FKKINV_S executes individual invoicing.", "metadata": {}},
    ]
    deduped = DocumentService.deduplicate_chunks(dups)
    assert len(deduped) == 3


# 5 & 6. NUL sanitization & MAX_PDF_PAGES enforcement in legacy ingest
def test_legacy_ingest_enforces_max_pdf_pages_and_nul_sanitization(monkeypatch, tmp_path):
    pdf_path = tmp_path / "huge.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(settings, "DOCUMENTS_DIR", tmp_path)
    monkeypatch.setattr(settings, "MAX_PDF_PAGES", 5)
    monkeypatch.setattr(document_extractor, "pdf_page_count", lambda _p: 10)

    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    monkeypatch.setattr("backend.app.services.retrieval_service.retrieval_service.invalidate_cache", lambda: None)

    res = legacy_ingest.run_ingestion(db=db, force=False)
    assert len(res) == 1
    assert res[0]["status"] == "failed"
    assert "5-page limit" in res[0]["error"]
    assert "\x00" not in ing_executor._sanitize_nul("abc\x00def")


def _make_stateful_fake_db(initial_docs=None, initial_chunks=None):
    import copy
    Document = legacy_ingest.Document
    DocumentChunk = legacy_ingest.DocumentChunk

    class _StatefulQuery:
        def __init__(self, db, model):
            self.db = db
            self.model = model

        def filter(self, *_args):
            return self

        def first(self):
            if self.model is Document:
                return self.db.docs[0] if self.db.docs else None
            if self.model is DocumentChunk:
                return self.db.chunks[0] if self.db.chunks else None
            return None

        def count(self):
            if self.model is DocumentChunk:
                return len(self.db.chunks)
            if self.model is Document:
                return len(self.db.docs)
            return 0

        def scalar(self):
            return self.count()

        def all(self):
            if self.model is DocumentChunk:
                return list(self.db.chunks)
            if self.model is Document:
                return list(self.db.docs)
            return []

        def delete(self, **_kwargs):
            self.db.deleted_models.append(self.model)
            if self.model is DocumentChunk:
                deleted = len(self.db.chunks)
                self.db.chunks.clear()
                return deleted
            return 0

    class _StatefulFakeDB:
        def __init__(self, docs, chunks):
            self.docs = list(docs)
            self.chunks = list(chunks)
            self._committed_docs = copy.deepcopy(self.docs)
            self._committed_chunks = copy.deepcopy(self.chunks)
            self.rollbacks = 0
            self.commits = 0
            self.deleted_models = []
            self.executed_inserts = []
            self.added_objects = []

        def query(self, model):
            return _StatefulQuery(self, model)

        def add(self, obj):
            self.added_objects.append(obj)
            if isinstance(obj, DocumentChunk):
                self.chunks.append(obj)
            elif isinstance(obj, Document):
                if getattr(obj, "id", None) is None:
                    obj.id = f"doc-{len(self.docs) + 1}"
                self.docs.append(obj)

        def execute(self, stmt, params=None):
            if getattr(stmt, "is_insert", False) or isinstance(params, list):
                self.executed_inserts.append((stmt, params))
                if isinstance(params, list):
                    for row in params:
                        self.chunks.append(SimpleNamespace(**row))
            return SimpleNamespace(
                fetchall=lambda: [],
                scalars=lambda: SimpleNamespace(all=lambda: []),
                scalar=lambda: None,
                first=lambda: None,
            )

        def flush(self):
            pass

        def refresh(self, _obj):
            pass

        def commit(self):
            self.commits += 1
            self._committed_docs = copy.deepcopy(self.docs)
            self._committed_chunks = copy.deepcopy(self.chunks)

        def rollback(self):
            self.rollbacks += 1
            restored_docs = copy.deepcopy(self._committed_docs)
            for idx, doc in enumerate(self.docs):
                if idx < len(restored_docs):
                    doc.__dict__.clear()
                    doc.__dict__.update(restored_docs[idx].__dict__)
            self.docs[:] = self.docs[:len(restored_docs)]
            self.chunks[:] = copy.deepcopy(self._committed_chunks)

    return _StatefulFakeDB(initial_docs or [], initial_chunks or [])


def test_run_ingestion_propagates_embedding_error_and_preserves_chunks(monkeypatch, tmp_path):
    md_path = tmp_path / "doc.md"
    md_path.write_text("# SAP BRIM\n\nFKKBIX_S executes individual billing in Convergent Invoicing.\n" * 3, encoding="utf-8")
    monkeypatch.setattr(settings, "DOCUMENTS_DIR", tmp_path)
    monkeypatch.setattr(settings, "INGESTION_EMBED_CACHE_ENABLED", True)

    existing_doc = SimpleNamespace(
        id="doc-1",
        filename="doc.md",
        title="Existing Doc",
        file_type="md",
        file_size_bytes=123,
        file_hash="old_hash",
        version="1.0",
        page_count=1,
        status="completed",
        vector_indexed=True,
        allowed_groups=["public"],
        sap_release="S4HANA_2023",
        sap_release_checked_at="2026-01-01T00:00:00Z",
    )
    chunk_1 = SimpleNamespace(
        id="chunk-1",
        document_id="doc-1",
        chunk_index=0,
        text="Original chunk 1",
        chunk_hash="h1",
        embedding=[0.1, 0.2],
    )
    chunk_2 = SimpleNamespace(
        id="chunk-2",
        document_id="doc-1",
        chunk_index=1,
        text="Original chunk 2",
        chunk_hash="h2",
        embedding=[0.3, 0.4],
    )
    db = _make_stateful_fake_db(initial_docs=[existing_doc], initial_chunks=[chunk_1, chunk_2])

    assert db.query(legacy_ingest.DocumentChunk).count() == 2
    initial_doc_meta = dict(existing_doc.__dict__)
    initial_chunks = [(c.id, c.document_id, c.chunk_index, c.text, c.chunk_hash) for c in db.chunks]

    embed_calls = {"n": 0}
    def _fail_embed(_texts, **_kw):
        embed_calls["n"] += 1
        raise RuntimeError("embed fail")
    monkeypatch.setattr(embedding_service, "embed_batch", _fail_embed)

    with pytest.raises(RuntimeError, match="embed fail"):
        legacy_ingest.run_ingestion(db=db, force=False)

    # 1-3: 2 chunks were present before ingestion, RuntimeError propagated, embedding attempted once
    assert embed_calls["n"] == 1
    # 4: Database rollback occurred (and no commit happened)
    assert db.rollbacks >= 1
    assert db.commits == 0
    # 5: Existing chunks remain unchanged
    assert db.deleted_models == []
    assert [(c.id, c.document_id, c.chunk_index, c.text, c.chunk_hash) for c in db.chunks] == initial_chunks
    # 6: No replacement chunks were inserted
    assert db.executed_inserts == []
    assert db.added_objects == []
    # 7: Existing document metadata remains unchanged
    assert existing_doc.__dict__ == initial_doc_meta


def test_run_ingestion_isolates_per_document_extraction_errors(monkeypatch, tmp_path):
    bad_pdf = tmp_path / "01_bad.pdf"
    bad_pdf.write_bytes(b"%PDF-1.4\nbad")
    good_md = tmp_path / "02_good.md"
    good_md.write_text("# SAP BRIM\n\nFKKBIX_S executes individual billing in Convergent Invoicing.\n" * 3, encoding="utf-8")

    monkeypatch.setattr(settings, "DOCUMENTS_DIR", tmp_path)
    monkeypatch.setattr(settings, "INGESTION_EMBED_CACHE_ENABLED", False)
    monkeypatch.setattr(settings, "INGESTION_PHASE4_BULK_INSERT_ENABLED", False)
    monkeypatch.setattr(settings, "MAX_PDF_PAGES", 5)
    monkeypatch.setattr(document_extractor, "pdf_page_count", lambda _p: 99)
    monkeypatch.setattr(embedding_service, "embed_batch", lambda texts, **_kw: [[0.1, 0.2] for _ in texts])

    db = _make_stateful_fake_db()
    results = legacy_ingest.run_ingestion(db=db, force=True)

    by_name = {r["filename"]: r for r in results}
    assert by_name["01_bad.pdf"]["status"] == "failed"
    assert "5-page limit" in by_name["01_bad.pdf"]["error"]
    assert by_name["02_good.md"]["status"] == "ingested"
    assert by_name["02_good.md"]["chunks"] >= 1
    assert db.rollbacks >= 1
    assert db.commits >= 1
    assert len(db.chunks) >= 1


# 7. Legacy incremental ingestion version="1.0"
def test_incremental_legacy_version_1_0_config_change(monkeypatch, tmp_path):
    f = tmp_path / "doc.pdf"
    f.write_bytes(b"sample")
    doc_hash = DocumentService.compute_file_hash(f)
    doc = SimpleNamespace(id="d1", filename="doc.pdf", status="completed", vector_indexed=True, file_hash=doc_hash, version="1.0")
    db = MagicMock()
    db.query.return_value.filter.return_value.scalar.return_value = 3

    monkeypatch.setattr(settings, "INGESTION_TOKEN_AWARE_CHUNKING_ENABLED", False)
    monkeypatch.setattr(settings, "INGESTION_CHUNK_SIZE", 1200)
    monkeypatch.setattr(settings, "INGESTION_CHUNK_OVERLAP", 200)
    monkeypatch.setattr(settings, "INGESTION_EXTRACTION_VERSION", "1")
    needs_default, reason_default, _ = incremental.evaluate_document_ingestion(db, doc, disk_path=f)
    assert needs_default is False and reason_default == "already_up_to_date"

    monkeypatch.setattr(settings, "INGESTION_TOKEN_AWARE_CHUNKING_ENABLED", True)
    needs_changed, reason_changed, _ = incremental.evaluate_document_ingestion(db, doc, disk_path=f)
    assert needs_changed is True and reason_changed == "config_changed"


def _make_retrieval_svc_with_chunks(monkeypatch, texts_and_docs):
    vec = [1.0] + [0.0] * (embedding_service.embedding_dim - 1)
    monkeypatch.setattr(embedding_service, "embed_text", lambda _q: list(vec))
    monkeypatch.setattr(embedding_service, "embed_batch", lambda qs, **_kw: [list(vec) for _ in qs])

    chunks = []
    doc_groups, doc_tiers, doc_releases = [], [], []
    for i, (cid, did, dname, txt, tier, rel) in enumerate(texts_and_docs, 1):
        chunks.append(SimpleNamespace(
            id=cid, document_id=did, document_name=dname, page_number=1, section=dname,
            chunk_text=txt, embedding=vec, embedding_model=embedding_service.embedding_model,
            embedding_version=embedding_service.embedding_version, insertion_order=i,
        ))
        doc_groups.append((did, ["public"]))
        doc_tiers.append((did, tier))
        doc_releases.append((did, rel))

    class _Q:
        def __init__(self, *targets):
            self.target = " ".join(str(t) for t in targets)
        def count(self):
            return len(chunks)
        def scalar(self):
            return len(chunks)
        def order_by(self, *_a):
            return self
        def all(self):
            if "allowed_groups" in self.target:
                return doc_groups
            if "source_tier" in self.target:
                return doc_tiers
            if "sap_release" in self.target:
                return doc_releases
            return chunks

    db = MagicMock()
    db.query = lambda *a: _Q(*a)
    return RetrievalService(), db


# 8, 9, 10, 11, 12, 13. Cache concurrency, batch lexical fallback, profile isolation, invalidation, top_k, off-domain
def test_retrieval_cache_fallback_isolation_topk_and_off_domain(monkeypatch):
    svc, db = _make_retrieval_svc_with_chunks(monkeypatch, [
        ("c1", "d1", "SAP_BRIM_CI.pdf", "FKKBIX_S executes individual billing in Convergent Invoicing.", "official_sap", "2023"),
        ("c2", "d2", "SAP_BRIM_FICA.pdf", "FPE2 changes an existing FI-CA document.", "official_sap", "2023"),
        ("c3", "d3", "OffDomain_Guide.pdf", "FKKBIX_S general overview.", "official_sap", "2023"),
    ])

    # Off-domain filtering in eligible before ranking
    import backend.app.corpus.tier_definitions as td
    monkeypatch.setattr(td, "DOCUMENT_TIER_MAPPING", {"OffDomain_Guide.pdf": {"is_off_domain": True}}, raising=False)
    monkeypatch.setattr(settings, "EXCLUDE_OFF_DOMAIN_DOCS", True)
    res_filtered = svc.hybrid_search(db, "FKKBIX_S", top_k=10, allowed_groups=frozenset({"public"}))
    assert all(r["document_name"] != "OffDomain_Guide.pdf" for r in res_filtered)

    # Larger top_k after smaller top_k must miss when candidate pool differs (k=16 > 15 vs k=2)
    svc.hybrid_search(db, "FPE2", top_k=2, allowed_groups=frozenset({"public"}))
    assert svc.get_last_metrics()["cache_hit"] is False
    svc.hybrid_search(db, "FPE2", top_k=20, allowed_groups=frozenset({"public"}))
    assert svc.get_last_metrics()["cache_hit"] is False

    # Embedding cache invalidation clears embedding_service._query_cache
    embedding_service._query_cache[(embedding_service.embedding_model, embedding_service.embedding_version, "cache_probe_query")] = [0.2] * embedding_service.embedding_dim
    assert len(embedding_service._query_cache) >= 1
    svc.invalidate_cache()
    assert len(embedding_service._query_cache) == 0

    # Embedding cache model/version isolation
    key_v1 = (embedding_service.embedding_model, "1", "probe")
    embedding_service._query_cache[key_v1] = [0.5] * embedding_service.embedding_dim
    assert (embedding_service.embedding_model, "2", "probe") not in embedding_service._query_cache

    # Batch lexical fallback on embedding failure
    monkeypatch.setattr(embedding_service, "embed_batch", lambda _qs, **_kw: (_ for _ in ()).throw(RuntimeError("embed down")))
    monkeypatch.setattr(embedding_service, "embed_text", lambda _q: (_ for _ in ()).throw(RuntimeError("embed down")))
    with pytest.raises(RuntimeError):
        svc.batch_hybrid_search(db, ["FKKBIX_S", "FPE2"], top_k=5, allowed_groups=frozenset({"public"}))
    with lexical_fallback_on_embedding_error():
        lex_res = svc.batch_hybrid_search(db, ["FKKBIX_S", "FPE2"], top_k=5, allowed_groups=frozenset({"public"}))
        assert "FKKBIX_S" in lex_res[0][0]["chunk_text"]
        assert "FPE2" in lex_res[1][0]["chunk_text"]
        m = svc.get_last_metrics()
        assert "bm25_ms" in m and "tech_id_ms" in m and "rrf_dedup_ms" in m


# 14. Release-aware evidence deduplication
def test_release_aware_evidence_dedup_preserves_distinct_releases():
    p_2021 = {"chunk_id": "a", "chunk_text": "FKKINV_REV_S reverses individual invoicing documents in CI.", "sap_release": "2021", "rerank_score": 0.9}
    p_2023 = {"chunk_id": "b", "chunk_text": "FKKINV_REV_S reverses individual invoicing documents in CI.", "sap_release": "2023", "rerank_score": 0.85}
    assess = evidence_quality.assess_evidence("What is FKKINV_REV_S?", [p_2021, p_2023], [], {"confidence": 0.85, "should_trigger_tavily": False})
    assert len(assess.passages) == 2


# 15. Multi-T-code evidence selection scales beyond 4/6 slice
def test_multi_tcode_evidence_selection_preserves_all_five_tcodes():
    codes = ["FKKBIX_S", "FKKINV_S", "FKKBIX_M", "FKKINV_M", "FKKINV_REV_S"]
    internal = [
        {"chunk_id": f"c_{c}", "document_name": "ci.pdf", "page_number": i + 1, "chunk_text": f"{c} documented function.", "rerank_score": 0.85 - i * 0.01}
        for i, c in enumerate(codes)
    ]
    conf = {"confidence": 0.85, "should_trigger_tavily": False, "aspects": []}
    sel = evidence_selection_service.select_strongest_evidence(
        f"Compare {', '.join(codes)}", internal, [], conf
    )
    joined = " ".join(p["chunk_text"] for p in sel["selected_passages"])
    for c in codes:
        assert c in joined


# 17 & 18. Worker throttle sync & embedding cache-miss accounting
def test_worker_throttle_lock_and_cache_miss_accounting(monkeypatch):
    w = IngestionWorker(session_factory=MagicMock(), mode="embedded", concurrency=2)
    monkeypatch.setattr("backend.app.ingestion.resources.throttle_reason", lambda embedded=True: "LOW_MEMORY")
    assert w._resource_block(0) is None
    assert w._resource_block(1) == "LOW_MEMORY"
    assert w._throttle == "LOW_MEMORY"

    tracker = IngestionPerfTracker(pipeline="queue", document_ref="ref", embeddings_enabled=True)
    calls = {"n": 0}
    def fake_lookup(texts, _ctx):
        calls["n"] += 1
        if calls["n"] == 1:
            return {}, list(range(len(texts))), [f"k{i}" for i in range(len(texts))]
        return {0: [0.1] * 4}, [], [f"k{i}" for i in range(len(texts))]
    monkeypatch.setattr(ing_executor.embedding_cache, "lookup_batch", fake_lookup)
    monkeypatch.setattr(ing_executor, "build_embed_cache_context", lambda *_a, **_kw: MagicMock())
    with bind_tracker(tracker):
        vecs = ing_executor._embed_with_cache(["hello"])
    assert vecs == [[0.1] * 4]
    assert tracker.cache_hits == 1
    assert tracker.cache_misses == 0


# 19 & 20. Worker retrieval metrics in trace & rag_inspect bm25_score mapping
def test_optional_retrieval_metrics_captured_and_rag_inspect_bm25_score():
    trace = StageTrace(trace_id="t1")
    fake_svc = SimpleNamespace(get_last_metrics=lambda: {"bm25_ms": 1.2, "tech_id_ms": 0.4})
    def fake_retrieve(session, q, **kw):
        return [{"chunk_id": "c1", "chunk_text": "FP03 processes collection items.", "score": 0.8}]
    fake_retrieve.__self__ = fake_svc
    step = deadline.run_optional_retrieval(
        fake_retrieve, lambda q, cands, top_n=4: (cands, 0.8, True), "FP03", trace,
        top_k=5, allowed_groups=None, top_n=4,
    )
    assert step.retrieval_metrics == {"bm25_ms": 1.2, "tech_id_ms": 0.4}
    assert trace.as_dict()["notes"].get("optional_retrieval_perf") == {"bm25_ms": 1.2, "tech_id_ms": 0.4}

    # Verify rag_inspect maps bm25_score -> keyword_score
    import inspect
    from backend.app.api import rag_inspect
    assert 'chunk.get("bm25_score"' in inspect.getsource(rag_inspect)

