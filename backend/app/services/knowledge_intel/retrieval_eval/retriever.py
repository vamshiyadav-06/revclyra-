"""The two rankings an evaluation compares, for one question:

* baseline: the published knowledge base only (documents.kb_state = 'active'), as users are served now;
* candidate: the same, with the staged document's passages added for this evaluation only. Nothing is published:
  the staged passages are scored in memory and the document stays invisible to every other retrieval path.

Both rankings are built by the same procedure, like the production hybrid search: a dense channel (the active
embedding profile, exact pgvector search) and a lexical channel (question words found in the passage, plus exact
matches of the question's SAP term in the published passages), fused by reciprocal rank fusion. Ties get the same
rank, so neither side wins a tie by its position in a list.

The data access sits behind `Backend`, so the procedure can be tested without a database and another retriever can be
plugged in later (`Retriever.rank`)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Protocol, Sequence, Tuple

import numpy as np
from sqlalchemy.orm import Session

from backend.app.services.knowledge_intel.retrieval_eval.config import EvalConfig
from backend.app.services.knowledge_intel.retrieval_eval.metrics import RankedPassage
from backend.app.services.knowledge_intel.retrieval_eval.profile import ChunkView
from backend.app.services.knowledge_intel.retrieval_eval.questions import EvalQuestion
from backend.app.services.knowledge_intel.retrieval_eval.text import contains_term, content_tokens

RRF_K = 60


class Backend(Protocol):
    def embed(self, texts: Sequence[str]) -> List[np.ndarray]: ...

    def nearest(self, vector: np.ndarray, limit: int) -> List[Tuple[str, float]]: ...

    def similarities(self, vector: np.ndarray, chunk_ids: Sequence[str]) -> Dict[str, float]: ...

    def passages(self, chunk_ids: Sequence[str]) -> Dict[str, Tuple[Optional[str], str, str]]: ...

    def lexical(self, term: str, limit: int) -> List[str]: ...


def _unit(values) -> np.ndarray:
    vector = np.asarray(values, dtype=np.float32)
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else vector


class DatabaseBackend:
    """Published passages from PostgreSQL; the dense profile is the one chat retrieval uses."""

    def __init__(self, db: Session, profile_key: str):
        self.db = db
        self.profile_key = profile_key

    def embed(self, texts):
        from backend.app.services.embedding_service import embedding_service
        return [_unit(v) for v in embedding_service.embed_profile_batch(self.profile_key, list(texts), query=True)]

    def nearest(self, vector, limit):
        from backend.app.services import dense_backends
        return dense_backends.nearest(self.db, self.profile_key, vector, limit=limit, exact=True)

    def similarities(self, vector, chunk_ids):
        from backend.app.services import dense_backends
        return dense_backends.similarities_for(self.db, self.profile_key, vector, list(chunk_ids))

    def passages(self, chunk_ids):
        from backend.app.models.chunk import DocumentChunk
        from backend.app.models.document import Document
        ids = list(dict.fromkeys(chunk_ids))
        found = {}
        for start in range(0, len(ids), 500):
            rows = (self.db.query(DocumentChunk.id, DocumentChunk.document_id, DocumentChunk.chunk_text, Document.title)
                    .join(Document, Document.id == DocumentChunk.document_id)
                    .filter(DocumentChunk.id.in_(ids[start:start + 500])).all())
            found.update({r[0]: (r[1], r[2] or "", r[3] or "") for r in rows})
        return found

    def lexical(self, term, limit):
        from backend.app.models.chunk import DocumentChunk
        from backend.app.models.document import Document
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = (self.db.query(DocumentChunk.id).join(Document, Document.id == DocumentChunk.document_id)
                .filter(Document.kb_state == "active", DocumentChunk.chunk_text.ilike(f"%{escaped}%", escape="\\"))
                .order_by(DocumentChunk.id).limit(limit).all())
        return [r[0] for r in rows]


def _competition_ranks(scores: Dict[str, Optional[float]]) -> Dict[str, int]:
    """1 for the best score; equal scores share a rank; missing scores rank after every scored passage."""
    scored = sorted((s for s in scores.values() if s is not None), reverse=True)
    first = {}
    for i, s in enumerate(scored):
        first.setdefault(s, i + 1)
    worst = len(scored) + 1
    return {cid: (first[s] if s is not None else worst) for cid, s in scores.items()}


def lexical_score(question_tokens: Sequence[str], text: str) -> float:
    if not question_tokens:
        return 0.0
    words = set(content_tokens(text))
    return sum(1 for t in question_tokens if t in words) / len(question_tokens)


@dataclass
class RunPair:
    baseline: List[RankedPassage]
    candidate: List[RankedPassage]


class Retriever:
    def __init__(self, backend: Backend, staged: Sequence[ChunkView], config: EvalConfig,
                 staged_document_id: Optional[str] = None, staged_title: str = ""):
        self.backend = backend
        self.staged = {c.id: c for c in staged}
        self.config = config
        self.staged_document_id = staged_document_id
        self.staged_title = staged_title
        self._texts: Dict[str, Tuple[Optional[str], str, str]] = {}

    @staticmethod
    def fuse(dense: Dict[str, Optional[float]], lexical: Dict[str, float]) -> List[Tuple[str, float]]:
        """(chunk id, fused score), best first. Remaining ties: higher dense similarity, then chunk id."""
        dense_rank = _competition_ranks(dense)
        lexical_rank = _competition_ranks({cid: (s if s > 0 else None) for cid, s in lexical.items()})
        fused = {cid: 1.0 / (RRF_K + dense_rank[cid]) + 1.0 / (RRF_K + lexical_rank[cid]) for cid in dense}
        order = sorted(dense, key=lambda cid: (-fused[cid], -(dense[cid] if dense[cid] is not None else -2.0), cid))
        return [(cid, fused[cid]) for cid in order]

    def _passage(self, cid: str, dense: Optional[float], lexical: float, fused: float) -> RankedPassage:
        if cid in self.staged:
            document_id, text, title, is_new = self.staged_document_id, self.staged[cid].text, self.staged_title, True
        else:
            (document_id, text, title), is_new = self._texts.get(cid, (None, "", "")), False
        return RankedPassage(chunk_id=cid, document_id=document_id, text=text, is_new=is_new, score=round(fused, 6),
                             dense=None if dense is None else round(dense, 4), lexical=round(lexical, 4), title=title)

    def rank(self, questions: Sequence[EvalQuestion]) -> List[RunPair]:
        if not questions:
            return []
        cfg = self.config
        vectors = self.backend.embed([q.text for q in questions])
        staged_ids = list(self.staged)
        plans = []
        for question, vector in zip(questions, vectors):
            active = {cid: float(s) for cid, s in self.backend.nearest(vector, cfg.candidate_pool)}
            phrase = question.anchor if question.anchor and contains_term(question.text, question.anchor) else ""
            extra = [cid for cid in (self.backend.lexical(phrase, cfg.lexical_candidates)
                                     if phrase and cfg.lexical_candidates else []) if cid not in active]
            if extra:
                found = self.backend.similarities(vector, extra)
                active.update({cid: found.get(cid) for cid in extra})
            staged = self.backend.similarities(vector, staged_ids) if staged_ids else {}
            plans.append((question, active, staged))
        missing = {cid for _, active, _ in plans for cid in active if cid not in self._texts}
        if missing:
            self._texts.update(self.backend.passages(sorted(missing)))

        pairs = []
        for question, active, staged in plans:
            tokens = list(dict.fromkeys(content_tokens(question.text)))
            text_of = {cid: self._texts.get(cid, (None, "", ""))[1] for cid in active}
            text_of.update({cid: self.staged[cid].text for cid in staged_ids})
            lexical = {cid: lexical_score(tokens, text_of[cid]) for cid in text_of}
            baseline_dense: Dict[str, Optional[float]] = dict(active)
            candidate_dense: Dict[str, Optional[float]] = dict(active)
            candidate_dense.update({cid: staged.get(cid) for cid in staged_ids})
            runs = []
            for dense in (baseline_dense, candidate_dense):
                order = self.fuse(dense, {cid: lexical[cid] for cid in dense})[:cfg.top_k]
                runs.append([self._passage(cid, dense[cid], lexical[cid], fused) for cid, fused in order])
            pairs.append(RunPair(baseline=runs[0], candidate=runs[1]))
        return pairs
