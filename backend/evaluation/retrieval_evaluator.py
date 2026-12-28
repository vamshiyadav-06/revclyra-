import math
from typing import Any, Dict, List, Optional


class RetrievalEvaluator:
    """Measure retrieval only against independently reviewed document/page labels."""

    @staticmethod
    def _page(chunk: Dict[str, Any]) -> Optional[int]:
        value = chunk.get("page_number", chunk.get("page"))
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @classmethod
    def _key(cls, value: Dict[str, Any]):
        document = str(value.get("document_name") or value.get("document") or "").strip().casefold()
        page = cls._page(value)
        return (document, page) if document and page is not None else None

    @classmethod
    def evaluate(
        cls,
        query: str,
        retrieved_chunks: List[Dict[str, Any]],
        expected_keywords: Optional[List[str]] = None,
        gold_chunk_ids: Optional[List[str]] = None,
        *,
        expected_evidence: Optional[List[Dict[str, Any]]] = None,
        labels_review_status: Optional[str] = None,
        provisional: bool = False,
    ) -> Dict[str, Any]:
        """Return ranked metrics only when page labels are explicitly independently reviewed.

        With ``provisional=True``, labels that are not independently reviewed (for example agent-checked pages
        awaiting expert review) give the same metrics marked ``PROVISIONAL``; they are never ``MEASURED``.

        ``gold_chunk_ids`` is retained for compatibility but is deliberately never scored:
        chunk IDs created by the retriever under test are circular labels.
        """
        reviewed = labels_review_status in {"sme_validated", "independently_reviewed"}
        use_labels = reviewed or provisional
        expected = {}
        if use_labels:
            for row in expected_evidence or []:
                key = cls._key(row)
                if key:
                    try:
                        grade = max(0, int(row.get("relevance", 1)))
                    except (TypeError, ValueError):
                        grade = 1
                    expected[key] = max(expected.get(key, 0), grade)

        ranked_keys = []
        seen = set()
        for chunk in retrieved_chunks or []:
            key = cls._key(chunk)
            if key and key not in seen:
                ranked_keys.append(key)
                seen.add(key)

        if not use_labels or not expected or not any(grade > 0 for grade in expected.values()):
            retrieval = {
                "status": "NOT ESTABLISHED",
                "recall_at_5": None,
                "recall_at_10": None,
                "mrr": None,
                "ndcg_at_10": None,
                "label_basis": (
                    "no positive independently reviewed document/page labels" if reviewed
                    else "no positive agent-checked document/page labels" if provisional
                    else "independently reviewed document/page relevance labels unavailable"
                ),
            }
        else:
            relevant = {key for key, grade in expected.items() if grade > 0}
            top5 = set(ranked_keys[:5])
            top10 = set(ranked_keys[:10])
            first_rank = next((i for i, key in enumerate(ranked_keys, 1) if key in relevant), None)
            dcg = sum(
                (2 ** expected.get(key, 0) - 1) / math.log2(rank + 1)
                for rank, key in enumerate(ranked_keys[:10], 1)
            )
            ideal_grades = sorted(expected.values(), reverse=True)[:10]
            idcg = sum((2 ** grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(ideal_grades, 1))
            retrieval = {
                "status": "MEASURED" if reviewed else "PROVISIONAL",
                "recall_at_5": round(len(relevant & top5) / len(relevant), 4),
                "recall_at_10": round(len(relevant & top10) / len(relevant), 4),
                "mrr": round(1 / first_rank, 4) if first_rank else 0.0,
                "ndcg_at_10": round(dcg / idcg, 4) if idcg else 0.0,
                "label_basis": (
                    "independently reviewed document/page relevance labels" if reviewed
                    else "agent-checked document/page labels, not independently reviewed"
                ),
            }

        # Kept as a diagnostic only. It must not be presented as gold retrieval quality.
        keywords = [str(word).casefold() for word in (expected_keywords or []) if str(word).strip()]
        top5_text = " ".join(str(c.get("chunk_text") or c.get("snippet") or "").casefold()
                             for c in (retrieved_chunks or [])[:5])
        all_text = " ".join(str(c.get("chunk_text") or c.get("snippet") or "").casefold()
                             for c in (retrieved_chunks or []))
        return {
            **retrieval,
            "keyword_coverage_proxy_at_5": round(sum(k in top5_text for k in keywords) / len(keywords), 4) if keywords else None,
            "keyword_coverage_proxy_all": round(sum(k in all_text for k in keywords) / len(keywords), 4) if keywords else None,
            "gold_chunk_ids_ignored": bool(gold_chunk_ids),
        }


retrieval_evaluator = RetrievalEvaluator()
