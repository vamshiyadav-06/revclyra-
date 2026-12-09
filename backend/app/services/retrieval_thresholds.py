"""Per-embedding-profile retrieval thresholds.

The calibrated retrieval score is 0.60 x raw dense cosine plus lexical/identifier terms, and each embedding
model has its own cosine scale. A threshold tuned for one profile is therefore not automatically right for
another. RAG_PROFILE_THRESHOLDS (JSON) overrides selected thresholds for the active dense profile only:

    RAG_PROFILE_THRESHOLDS='{"bge_m3": {"INTERNAL_EVIDENCE_THRESHOLD": 0.72}}'

Unset (the default) means every threshold is the global setting, exactly as before. Values are validated at
startup (readiness.embedding_settings_errors); an invalid value stops the application rather than being
ignored. Recommendations and the measurements behind them: docs/SAP_BRIM_RETRIEVAL_ACCURACY_REPORT.md.
"""
from __future__ import annotations

import json
import threading
from typing import Dict, Tuple

from backend.app.config import settings

# Thresholds that act on retrieval scores (and therefore depend on the embedding model's cosine scale).
# Answer-grounding and deduplication thresholds are not embedding-profile dependent and are not overridable.
PROFILE_THRESHOLD_NAMES = ("SIMILARITY_THRESHOLD", "INTERNAL_EVIDENCE_THRESHOLD", "DOCUMENT_MATCH_THRESHOLD")

_lock = threading.Lock()
_parsed: Tuple[str, Dict[str, Dict[str, float]]] = ("", {})


def parse_profile_thresholds(raw: str) -> Dict[str, Dict[str, float]]:
    """Parse and validate RAG_PROFILE_THRESHOLDS. Raises ValueError with an operator-readable message."""
    from backend.app.services.embedding_profiles import PROFILES

    if not (raw or "").strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"RAG_PROFILE_THRESHOLDS is not valid JSON ({exc.msg}).") from None
    if not isinstance(data, dict):
        raise ValueError("RAG_PROFILE_THRESHOLDS must be a JSON object keyed by embedding profile.")
    parsed: Dict[str, Dict[str, float]] = {}
    for profile_key, overrides in data.items():
        if profile_key not in PROFILES:
            raise ValueError(f"RAG_PROFILE_THRESHOLDS names unknown embedding profile {profile_key!r}.")
        if not isinstance(overrides, dict):
            raise ValueError(f"RAG_PROFILE_THRESHOLDS[{profile_key!r}] must be an object of threshold values.")
        clean: Dict[str, float] = {}
        for name, value in overrides.items():
            if name not in PROFILE_THRESHOLD_NAMES:
                raise ValueError(f"RAG_PROFILE_THRESHOLDS[{profile_key!r}] sets {name!r}; only "
                                 f"{', '.join(PROFILE_THRESHOLD_NAMES)} can be set per profile.")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 < float(value) < 1.0:
                raise ValueError(f"RAG_PROFILE_THRESHOLDS[{profile_key!r}][{name!r}] must be a number between 0 and 1.")
            clean[name] = float(value)
        parsed[profile_key] = clean
    return parsed


def _overrides() -> Dict[str, Dict[str, float]]:
    global _parsed
    raw = getattr(settings, "RAG_PROFILE_THRESHOLDS", "") or ""
    cached_raw, cached = _parsed
    if raw == cached_raw:
        return cached
    with _lock:
        parsed = parse_profile_thresholds(raw)
        _parsed = (raw, parsed)
        return parsed


def retrieval_threshold(name: str) -> float:
    """The threshold `name` for the active dense profile (global setting unless overridden)."""
    if name not in PROFILE_THRESHOLD_NAMES:
        raise KeyError(name)
    profile = getattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm") or "minilm"
    override = _overrides().get(profile, {}).get(name)
    return float(override) if override is not None else float(getattr(settings, name))


def effective_thresholds() -> Dict[str, Dict]:
    """Admin diagnostics: effective value, global value and source for each profile-dependent threshold."""
    profile = getattr(settings, "RAG_DENSE_EMBEDDING_PROFILE", "minilm") or "minilm"
    overrides = _overrides().get(profile, {})
    return {
        name: {"effective": retrieval_threshold(name), "global": float(getattr(settings, name)),
               "source": f"profile:{profile}" if name in overrides else "global"}
        for name in PROFILE_THRESHOLD_NAMES
    }
