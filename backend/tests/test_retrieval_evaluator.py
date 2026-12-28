from backend.evaluation.retrieval_evaluator import RetrievalEvaluator


def _chunk(document, page, chunk_id="unused", relevance=None):
    row = {"document_name": document, "page_number": page, "chunk_id": chunk_id, "chunk_text": "SAP BRIM evidence"}
    if relevance is not None:
        row["relevance"] = relevance
    return row


def test_retriever_generated_chunk_ids_are_not_scored_as_gold():
    result = RetrievalEvaluator.evaluate(
        "q", [_chunk("A.pdf", 1, "same-id")], [], gold_chunk_ids=["same-id"]
    )
    assert result["status"] == "NOT ESTABLISHED"
    assert result["recall_at_5"] is None
    assert result["mrr"] is None
    assert result["gold_chunk_ids_ignored"] is True


def test_source_checked_but_unreviewed_page_labels_do_not_establish_metrics():
    result = RetrievalEvaluator.evaluate(
        "q", [_chunk("A.pdf", 1)], [], expected_evidence=[{"document": "A.pdf", "page": 1}],
        labels_review_status="source_checked_not_sme_validated",
    )
    assert result["status"] == "NOT ESTABLISHED"
    assert result["ndcg_at_10"] is None


def test_independently_reviewed_document_pages_produce_ranked_metrics():
    result = RetrievalEvaluator.evaluate(
        "q",
        [_chunk("Noise.pdf", 4), _chunk("A.pdf", 1), _chunk("A.pdf", 1, "duplicate-chunk")],
        [],
        expected_evidence=[{"document": "A.pdf", "page": 1, "relevance": 2}],
        labels_review_status="sme_validated",
    )
    assert result["status"] == "MEASURED"
    assert result["recall_at_5"] == 1.0
    assert result["recall_at_10"] == 1.0
    assert result["mrr"] == 0.5
    assert result["ndcg_at_10"] == 0.6309


def test_unretrieved_reviewed_evidence_has_zero_recall_and_mrr():
    result = RetrievalEvaluator.evaluate(
        "q", [_chunk("Noise.pdf", 4)], [],
        expected_evidence=[{"document_name": "A.pdf", "page_number": 1}],
        labels_review_status="independently_reviewed",
    )
    assert result["recall_at_5"] == 0.0
    assert result["mrr"] == 0.0
    assert result["ndcg_at_10"] == 0.0


def test_provisional_labels_give_provisional_metrics():
    result = RetrievalEvaluator.evaluate(
        "q", [_chunk("Noise.pdf", 4), _chunk("A.pdf", 1)], [],
        expected_evidence=[{"document": "A.pdf", "page": 1}], labels_review_status="draft", provisional=True,
    )
    assert result["status"] == "PROVISIONAL"
    assert (result["recall_at_5"], result["recall_at_10"], result["mrr"]) == (1.0, 1.0, 0.5)
    assert result["label_basis"] == "agent-checked document/page labels, not independently reviewed"


def test_without_the_flag_unreviewed_labels_still_give_no_metrics():
    unreviewed = RetrievalEvaluator.evaluate(
        "q", [_chunk("A.pdf", 1)], [], expected_evidence=[{"document": "A.pdf", "page": 1}],
        labels_review_status="draft",
    )
    assert unreviewed["status"] == "NOT ESTABLISHED" and unreviewed["recall_at_10"] is None
    reviewed = RetrievalEvaluator.evaluate(
        "q", [_chunk("A.pdf", 1)], [], expected_evidence=[{"document": "A.pdf", "page": 1}],
        labels_review_status="sme_validated", provisional=True,
    )
    assert reviewed["status"] == "MEASURED"   # reviewed labels stay official with the flag
