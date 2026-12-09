"""Optional cross-encoder reorder of the ranked chunk list.

Only reorders and adds ``cross_encoder_score``; ``rerank_score`` values are
untouched so the evidence thresholds keep their meaning. The model is imported
and loaded lazily (local files only) the first time it is needed, and any load
or inference failure yields ``None`` so the caller keeps its current order.
"""
import logging
import threading
from typing import Any, Dict, List, Optional

from backend.app.config import settings

logger = logging.getLogger(__name__)

_model: Any = None
_load_failed = False
_warned = False
_last_error: Optional[str] = None
_lock = threading.Lock()


def status() -> Dict[str, Any]:
    """Feature readiness for admin diagnostics: an enabled flag alone does not mean the model can run."""
    if not settings.CROSS_ENCODER_RERANK_ENABLED:
        state = "disabled"
    elif _model is not None:
        state = "ready"
    elif _load_failed:
        state = "failed"
    else:
        state = "not_loaded"
    return {"enabled": bool(settings.CROSS_ENCODER_RERANK_ENABLED), "model": settings.CROSS_ENCODER_MODEL,
            "state": state, "error": _last_error}


def _load():
    """Return the lazily loaded CrossEncoder singleton (local files only)."""
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                from sentence_transformers import CrossEncoder

                _model = CrossEncoder(settings.CROSS_ENCODER_MODEL, local_files_only=True)
    return _model


def _warn_once(exc: Exception) -> None:
    global _warned, _last_error
    _last_error = type(exc).__name__
    if not _warned:
        _warned = True
        # Never log the query text; only the exception type.
        logger.warning(
            "Cross-encoder reorder unavailable, keeping the existing order (%s)",
            type(exc).__name__,
        )


def reorder(query: str, ranked: List[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """Reorder the first CROSS_ENCODER_CANDIDATES chunks by cross-encoder score.

    The remaining chunks keep their relative order after them. Returns None on
    any load/inference failure (logged once), including a score count that does
    not match the candidates (zip would silently drop the unscored chunks).
    """
    global _load_failed
    if not ranked or _load_failed:
        return None
    try:
        model = _load()
        k = max(1, int(settings.CROSS_ENCODER_CANDIDATES))
        head, tail = ranked[:k], ranked[k:]
        scores = list(model.predict([(query, c.get("chunk_text") or "") for c in head]))
        if len(scores) != len(head):
            raise ValueError(f"cross-encoder returned {len(scores)} scores for {len(head)} candidates")
        scored = []
        for chunk, score in zip(head, scores):
            copy = dict(chunk)
            copy["cross_encoder_score"] = round(float(score), 6)
            scored.append(copy)
        scored.sort(key=lambda c: c["cross_encoder_score"], reverse=True)
        return scored + list(tail)
    except Exception as exc:
        _warn_once(exc)
        # A model that cannot load will not load later in this process; skip retries.
        if _model is None:
            _load_failed = True
        return None
