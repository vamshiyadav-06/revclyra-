"""Phase 6D tests for opt-in same-page sibling chunk expansion."""
from backend.app.config import settings
from backend.app.services.retrieval_service import RetrievalService


def test_sibling_expansion_disabled_by_default():
    assert settings.RAG_SIBLING_EXPANSION_ENABLED is False
    assert settings.RAG_SIBLING_EXPANSION_WINDOW == 1
    assert settings.RAG_SIBLING_EXPANSION_MAX_TOKENS == 1800


def test_merge_same_page_siblings_boundaries_dedup_order_and_budget():
    ranked = [
        {"chunk_id": 10, "document_id": "docA", "document_name": "DocA.pdf", "page_number": 1, "chunk_text": "Anchor A p1 c0", "score": 0.91, "rerank_score": 0.92},
        {"chunk_id": 21, "document_id": "docB", "document_name": "DocB.pdf", "page_number": 5, "chunk_text": "Anchor B p5 c1", "score": 0.85, "rerank_score": 0.86},
    ]
    page_map = {
        ("docA", 1): [
            {"chunk_id": 10, "document_id": "docA", "document_name": "DocA.pdf", "page_number": 1, "chunk_text": "Anchor A p1 c0"},
            {"chunk_id": 11, "document_id": "docA", "document_name": "DocA.pdf", "page_number": 1, "chunk_text": "Sibling FKK_CC_CLU on same page"},
            {"chunk_id": 12, "document_id": "docA", "document_name": "DocA.pdf", "page_number": 1, "chunk_text": "Far chunk offset 2"},
        ],
        ("docB", 5): [
            {"chunk_id": 20, "document_id": "docB", "document_name": "DocB.pdf", "page_number": 5, "chunk_text": "Prev sibling B p5 c0"},
            {"chunk_id": 21, "document_id": "docB", "document_name": "DocB.pdf", "page_number": 5, "chunk_text": "Anchor B p5 c1"},
            {"chunk_id": 22, "document_id": "docB", "document_name": "DocB.pdf", "page_number": 5, "chunk_text": "Next sibling B p5 c2"},
            # Unrelated page leaked into map defensively rejected
            {"chunk_id": 99, "document_id": "docB", "document_name": "DocB.pdf", "page_number": 6, "chunk_text": "Wrong page"},
        ],
    }

    expanded = RetrievalService.merge_same_page_siblings(ranked, page_map, window=1, max_tokens=1800)
    ids = [c["chunk_id"] for c in expanded]
    # Preserves anchor order (10 then its sibling 11, then 21 then its siblings 20, 22), no duplicates, no offset-2 (12), no wrong page (99)
    assert ids == [10, 11, 21, 20, 22]
    assert len(ids) == len(set(ids))
    assert expanded[1]["is_sibling_expansion"] is True
    assert expanded[1]["sibling_of_chunk_id"] == 10
    assert expanded[1]["document_name"] == "DocA.pdf"
    assert expanded[1]["page_number"] == 1

    # Strict token budget prevents adding siblings when budget is tight
    tight = RetrievalService.merge_same_page_siblings(ranked, page_map, window=1, max_tokens=15)
    assert [c["chunk_id"] for c in tight] == [10, 21]
