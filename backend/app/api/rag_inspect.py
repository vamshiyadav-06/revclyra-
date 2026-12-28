"""
RAG Inspection API Endpoints
Provides full transparency into the RAG pipeline:
- Document ingestion status (all files in knowledge base, chunk counts, embedding coverage)
- Per-query similarity search with individual chunk scores
- KB confidence signals vs web search score comparison
- Real-time evidence source winner
"""
import logging
from typing import List, Dict, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.services.retrieval_thresholds import effective_thresholds, retrieval_threshold
from backend.app.database import get_db
from backend.app.models.document import Document
from backend.app.models.chunk import DocumentChunk
from backend.app.security.auth import get_current_admin_user
from backend.app.models.user import User
from backend.app.services.retrieval_service import retrieval_service
from backend.app.services.reranking_service import reranking_service
from backend.app.services.embedding_profiles import canonical_model_id, get_profile, profile_for_model
from backend.app.services.embedding_service import embedding_service
from backend.app.services.llm_service import llm_service, _model_pool_scope, _model_pools
from backend.app.services.evidence_selection_service import evidence_selection_service
from backend.app.services.web_search_service import web_search_service
from backend.app.ingestion.ingest import discover_knowledge_base_files
from backend.app.services.kb_visibility import in_production, is_ki_managed_path

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/rag-inspect", tags=["RAG Inspection"])


class SimilarityTestRequest(BaseModel):
    query: str
    top_k: int = 10
    include_web_search: bool = False


def _retrieval_embedding() -> Dict[str, Any]:
    """The model that embeds queries for dense retrieval (RAG_DENSE_EMBEDDING_PROFILE, as retrieval_service reads it)."""
    profile_key = settings.RAG_DENSE_EMBEDDING_PROFILE
    if profile_key == "minilm":  # retrieval_service embeds with the base embedding_service model
        base_profile = profile_for_model(settings.EMBEDDING_MODEL)  # None for an unregistered base model
        return {"profile": profile_key, "model": canonical_model_id(settings.EMBEDDING_MODEL),
                "dimensions": settings.EMBEDDING_DIM, "revision": base_profile.revision if base_profile else None,
                "runtime": embedding_service.base_runtime()}
    try:
        profile = get_profile(profile_key)
    except ValueError:
        return {"profile": profile_key, "model": None, "dimensions": None}
    return {"profile": profile_key, "model": profile.model, "dimensions": profile.dimensions,
            "revision": profile.revision, "runtime": embedding_service.dense_runtime()}


def _runtime_diagnostics() -> Dict[str, Any]:
    """Actual process state (what is loaded and how it behaves), not configuration echoes. No paths/secrets."""
    from importlib import import_module
    from backend.app.services.rag_stages import cross_encoder
    from backend.app.services.retrieval_service import degraded_retrieval_counts

    gate_module = import_module("backend.app.retrieval.brim_relevance_gate")
    return {
        "embedding": embedding_service.runtime_status(),
        "retrieval": {
            "dense_backend": settings.RAG_DENSE_BACKEND,
            "index_ready": retrieval_service.index_ready(),
            "index_coverage": retrieval_service.coverage_snapshot(),
            "degraded_lexical_only_searches": degraded_retrieval_counts(),
            # Under a non-minilm dense profile the 384-d base chunk vectors are written and kept for rollback
            # but are not used for dense ranking.
            "base_chunk_vectors_used_for_ranking": settings.RAG_DENSE_EMBEDDING_PROFILE == "minilm",
            "thresholds": effective_thresholds(),
        },
        "features": {
            "relevance_gate": {**gate_module.brim_relevance_gate.status(),
                               "enabled": bool(getattr(settings, "REPO_SOURCE_ENABLED", False))},
            "cross_encoder": cross_encoder.status(),
        },
    }


def _answer_model_chain() -> List[Dict[str, Any]]:
    """The models a first answer attempt tries, in order: the same walk as LLMService.generate_answer
    (each model pool, then each allowed provider with a key, then that provider's models in the pool)."""
    chain: List[Dict[str, Any]] = []
    for pool in _model_pools():
        with _model_pool_scope(pool):
            for provider in llm_service._provider_order(regeneration_index=0):
                if not llm_service._has_api_key(provider):
                    continue
                for model in llm_service._get_models(provider, regeneration_index=0):
                    chain.append({"provider": provider, "model": model, "last_resort": pool == "last_resort"})
    return chain


def _relative(path, root) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


@router.get("/system-config")
def get_system_config(current_user: User = Depends(get_current_admin_user)) -> Dict[str, Any]:
    """The live model and threshold settings, for the admin System tab. No secrets."""
    return {
        # Base model: chat memory, the base chunk column and (when repository sources are on) the relevance gate.
        "embedding_model": settings.EMBEDDING_MODEL,
        "embedding_dim": settings.EMBEDDING_DIM,
        "retrieval_embedding": _retrieval_embedding(),
        "runtime": _runtime_diagnostics(),
        # Preferred provider and its first model (also the query rewriter's model).
        "llm_provider": settings.LLM_PROVIDER,
        "llm_model": settings.LLM_MODEL,
        "answer_model_chain": _answer_model_chain(),
        "similarity_threshold": retrieval_threshold("SIMILARITY_THRESHOLD"),
        "internal_evidence_threshold": retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD"),
        # The answer grounding gate (same value the retrieval sandbox reports).
        "grounding_threshold": settings.ANSWER_GROUNDING_THRESHOLD,
        "admin_api_key_enabled": bool(settings.ADMIN_API_KEY),
        "signed_in_admin": current_user.email,
    }


@router.get("/embedding-coverage")
def get_embedding_coverage(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user),
) -> Dict[str, Any]:
    """Stored-vector compatibility measured in the database: compatible, legacy-spelling, stale, missing."""
    from backend.app.services.embedding_coverage import coverage_report
    return coverage_report(db, settings.RAG_DENSE_EMBEDDING_PROFILE, embedding_service.embedding_model,
                           embedding_service.embedding_version)


@router.get("/documents")
def get_document_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user)
) -> Dict[str, Any]:
    """
    Returns the full ingestion status for every document in the knowledge base.
    For each file: whether it has been indexed, how many chunks, embedding coverage.
    """
    indexed_docs = db.query(Document).filter(in_production()).all()
    # Files Knowledge Intelligence manages are listed only once they are published (production documents).
    published_paths = {d.source_path for d in indexed_docs if d.source_path}
    root = settings.DOCUMENTS_DIR
    discovered_files = [f for f in discover_knowledge_base_files()
                        if not is_ki_managed_path(_relative(f, root)) or _relative(f, root) in published_paths]
    discovered_names = {f.name for f in discovered_files}

    # Chunk and embedding counts for every document in one grouped query, not two COUNTs per document (API-12).
    counts = {
        document_id: (total, embedded)
        for document_id, total, embedded in db.query(
            DocumentChunk.document_id,
            func.count(DocumentChunk.id),
            func.count(DocumentChunk.embedding),
        ).group_by(DocumentChunk.document_id)
    }
    indexed_map: Dict[str, Dict] = {}
    for doc in indexed_docs:
        chunk_count, embedded_count = counts.get(doc.id, (0, 0))
        indexed_map[doc.filename] = {
            "document_id": str(doc.id),
            "title": doc.title,
            "filename": doc.filename,
            "page_count": doc.page_count,
            "chunk_count": chunk_count,
            "embedded_count": embedded_count,
            "embedding_coverage": round(embedded_count / chunk_count, 4) if chunk_count > 0 else 0.0,
            "is_indexed": chunk_count > 0,
            "status": "indexed" if chunk_count > 0 else "empty",
            "file_hash": doc.file_hash,
        }

    documents = []
    for file_path in discovered_files:
        filename = file_path.name
        file_size_mb = round(file_path.stat().st_size / (1024 * 1024), 2) if file_path.exists() else 0
        if filename in indexed_map:
            doc_info = dict(indexed_map[filename])
            doc_info["file_size_mb"] = file_size_mb
            doc_info["file_path"] = str(file_path)
            documents.append(doc_info)
        else:
            documents.append({
                "document_id": None,
                "title": filename.replace(".pdf", "").replace("_", " "),
                "filename": filename,
                "file_size_mb": file_size_mb,
                "file_path": str(file_path),
                "page_count": 0,
                "chunk_count": 0,
                "embedded_count": 0,
                "embedding_coverage": 0.0,
                "is_indexed": False,
                "status": "not_indexed",
                "file_hash": None,
            })

    for filename, info in indexed_map.items():
        if filename not in discovered_names:
            info_copy = dict(info)
            info_copy["file_size_mb"] = 0
            info_copy["file_path"] = "FILE_NOT_ON_DISK"
            info_copy["status"] = "orphaned"
            documents.append(info_copy)

    production_chunks = db.query(DocumentChunk).join(Document, Document.id == DocumentChunk.document_id).filter(
        in_production())
    total_chunks = production_chunks.count()
    total_embedded = production_chunks.filter(DocumentChunk.embedding != None).count()

    source_documents = [d for d in documents if d["status"] != "orphaned"]
    orphaned_documents = [d for d in documents if d["status"] == "orphaned"]

    return {
        "summary": {
            "total_files_discovered": len(discovered_files),
            "source_files_indexed": sum(1 for d in source_documents if d["is_indexed"]),
            "source_files_not_indexed": sum(1 for d in source_documents if not d["is_indexed"]),
            "indexed_documents_total": len(indexed_docs),
            "orphaned_indexed_documents": len(orphaned_documents),
            "total_chunks": total_chunks,
            "total_embedded_chunks": total_embedded,
            "overall_embedding_coverage": round(total_embedded / total_chunks, 4) if total_chunks > 0 else 0.0,
            "embedding_model": settings.EMBEDDING_MODEL,
            "embedding_dim": settings.EMBEDDING_DIM,
            "internal_evidence_threshold": retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD"),
            "grounding_threshold": settings.ANSWER_GROUNDING_THRESHOLD,
            "web_fallback_enabled": settings.WEB_FALLBACK_ENABLED,
        },
        "documents": documents
    }


@router.post("/similarity-search")
def test_similarity_search(
    request: SimilarityTestRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user)
) -> Dict[str, Any]:

    """
    Runs full retrieval + reranking for the given query and returns per-chunk scores,
    internal evidence confidence signals, web search results, source comparison, and winner.
    """
    query = request.query.strip()
    if not query:
        return {"error": "Query cannot be empty"}

    kb_candidates = retrieval_service.hybrid_search(db, query, top_k=max(request.top_k * 2, 50))
    top_kb_chunks, kb_rerank_score, has_sufficient = reranking_service.rerank_kb(
        query, kb_candidates, top_n=request.top_k
    )

    internal_confidence_data = evidence_selection_service.compute_internal_confidence(
        query, top_kb_chunks
    )
    internal_conf = internal_confidence_data["confidence"]
    should_trigger_tavily = internal_confidence_data["should_trigger_tavily"]

    web_results = []
    web_score = 0.0
    web_triggered = False
    if (should_trigger_tavily or request.include_web_search) and settings.WEB_FALLBACK_ENABLED:
        web_triggered = True
        try:
            raw_web = web_search_service.search_sap_authoritative(query)
            if raw_web:
                top_web, web_score = reranking_service.rerank_web(query, raw_web, top_n=5)
                web_results = top_web
        except Exception as e:
            logger.warning(f"Web search error: {e}")

    evidence_selection = evidence_selection_service.select_strongest_evidence(
        query=query,
        internal_candidates=top_kb_chunks,
        external_candidates=web_results,
        internal_confidence_data=internal_confidence_data
    )
    selected_source = evidence_selection.get("source_type", "knowledge_base")
    selected_quality = evidence_selection.get("selected_evidence_quality", 0.0)

    chunk_rows = []
    for i, chunk in enumerate(top_kb_chunks[:request.top_k]):
        chunk_rows.append({
            "rank": i + 1,
            "chunk_id": str(chunk.get("chunk_id", "")),
            "document_name": chunk.get("document_name", ""),
            "page_number": chunk.get("page_number", 0),
            "section": chunk.get("section", ""),
            "vector_score": round(float(chunk.get("vector_score", 0.0)), 4),
            "keyword_score": round(float(chunk.get("bm25_score", chunk.get("keyword_score", 0.0))), 4),
            "hybrid_score": round(float(chunk.get("score", 0.0)), 4),
            "rerank_score": round(float(chunk.get("rerank_score", chunk.get("score", 0.0))), 4),
            "snippet": (chunk.get("chunk_text", ""))[:300] + ("..." if len(chunk.get("chunk_text", "")) > 300 else ""),
        })

    web_rows = []
    for i, w in enumerate(web_results[:5]):
        web_rows.append({
            "rank": i + 1,
            "title": w.get("title", ""),
            "url": w.get("url", ""),
            "domain": w.get("domain", ""),
            "score": round(float(w.get("score", w.get("rerank_score", 0.0))), 4),
            "authority_tier": w.get("authority_tier", 2),
            "snippet": (w.get("snippet", ""))[:300],
        })

    kb_wins = selected_source in ("knowledge_base", "combined")

    return {
        "query": query,
        "retrieval_summary": {
            "total_candidates_retrieved": len(kb_candidates),
            "chunks_after_reranking": len(top_kb_chunks),
            "top_kb_rerank_score": round(kb_rerank_score, 4),
            "has_sufficient_kb_evidence": has_sufficient,
        },
        "internal_confidence": {
            "confidence": round(internal_conf, 4),
            "confidence_pct": f"{internal_conf * 100:.1f}%",
            "threshold": retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD"),
            "passes_threshold": internal_conf >= retrieval_threshold("INTERNAL_EVIDENCE_THRESHOLD"),
            "would_trigger_web_search": should_trigger_tavily,
            "signals": internal_confidence_data.get("signals", {}),
            "reason": internal_confidence_data.get("reason", ""),
        },
        "web_search": {
            "triggered": web_triggered,
            "results_count": len(web_results),
            "top_web_score": round(web_score, 4),
            "results": web_rows,
        },
        "evidence_selection": {
            "selected_source": selected_source,
            "selected_evidence_quality": round(selected_quality, 4),
            "kb_wins": kb_wins,
            "web_wins": selected_source == "web",
            "summary": evidence_selection.get("selection_summary", ""),
            "internal_eval": evidence_selection.get("internal_eval", {}),
            "external_eval": evidence_selection.get("external_eval", {}),
            "combined_eval": evidence_selection.get("combined_eval", {}),
        },
        "score_comparison": {
            "kb_score": round(internal_conf, 4),
            "kb_score_pct": f"{internal_conf * 100:.1f}%",
            "web_score": round(web_score, 4),
            "web_score_pct": f"{web_score * 100:.1f}%",
            "winning_source": selected_source,
            "winning_score": round(selected_quality, 4),
            "winning_score_pct": f"{selected_quality * 100:.1f}%",
            "score_difference": round(abs(internal_conf - web_score), 4),
        },
        "top_chunks": chunk_rows,
    }
