"""Liveness vs readiness for the API process.

* /health (liveness): the process answers and the database is reachable (unchanged).
* /health/ready (readiness): additionally the schema is at this code's migration head, the required embedding
  models are loaded (when preloading is on) or at least not failed, and the retrieval index is built (when the
  warm-up is on). It reads recorded state only: it never loads a model or runs inference, so orchestrators can
  poll it cheaply. Public output is booleans only; details are admin-only (rag-inspect/system-config).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Dict, List, Tuple

from sqlalchemy import text

from backend.app.config import settings
from backend.app.services.embedding_profiles import PROFILES, SUPPORTED_RUNTIMES

logger = logging.getLogger(__name__)

_head_cache: Dict[str, str] = {}
_preload_state = {"started": False, "finished": False, "outcome": {}}
_preload_lock = threading.Lock()


def embedding_settings_errors() -> List[str]:
    """Configuration that cannot work. Checked at startup so the service fails with an actionable message."""
    errors = []
    if settings.RAG_DENSE_EMBEDDING_PROFILE not in PROFILES:
        errors.append(f"RAG_DENSE_EMBEDDING_PROFILE={settings.RAG_DENSE_EMBEDDING_PROFILE!r} is not a registered profile "
                      f"({', '.join(PROFILES)}).")
    for name in ("EMBEDDING_RUNTIME", "RAG_DENSE_EMBEDDING_RUNTIME"):
        value = str(getattr(settings, name, "pytorch")).strip().lower()
        if value not in SUPPORTED_RUNTIMES:
            errors.append(f"{name}={value!r} is not supported ({', '.join(SUPPORTED_RUNTIMES)}).")
    dense = PROFILES.get(settings.RAG_DENSE_EMBEDDING_PROFILE)
    runtime = str(getattr(settings, "RAG_DENSE_EMBEDDING_RUNTIME", "pytorch")).strip().lower()
    if dense is not None and runtime in SUPPORTED_RUNTIMES and runtime not in dense.compatible_runtimes:
        errors.append(f"RAG_DENSE_EMBEDDING_RUNTIME={runtime!r} is not validated for profile {dense.key!r} "
                      f"(validated: {', '.join(sorted(dense.compatible_runtimes))}).")
    if getattr(settings, "EMBEDDING_INTEGRITY_CHECK", "standard") not in ("off", "standard", "full"):
        errors.append("EMBEDDING_INTEGRITY_CHECK must be off, standard or full.")
    if getattr(settings, "RAG_DENSE_BACKEND", "memory") not in ("memory", "pgvector_exact", "pgvector_hnsw"):
        errors.append("RAG_DENSE_BACKEND must be memory, pgvector_exact or pgvector_hnsw.")
    if getattr(settings, "INGESTION_PROFILE_CHANGE_ACTION", "backfill") not in ("backfill", "reingest"):
        errors.append("INGESTION_PROFILE_CHANGE_ACTION must be backfill or reingest.")
    try:
        from backend.app.services.retrieval_thresholds import parse_profile_thresholds
        parse_profile_thresholds(getattr(settings, "RAG_PROFILE_THRESHOLDS", ""))
    except ValueError as exc:
        errors.append(str(exc))
    return errors


def start_model_preload() -> None:
    """Load and warm the required models once, in the background, so traffic is not admitted cold."""
    with _preload_lock:
        if _preload_state["started"]:
            return
        _preload_state["started"] = True

    def run():
        from backend.app.services.embedding_service import embedding_service
        try:
            outcome = embedding_service.warm_up()
        except Exception as exc:  # warm_up never raises; defensive
            outcome = {"error": type(exc).__name__}
        _preload_state["outcome"] = outcome
        _preload_state["finished"] = True
        failed = {k: v for k, v in outcome.items() if v != "ready"}
        if failed:
            logger.error("[EMBEDDING] Model preload incomplete: %s", failed)
        else:
            logger.info("[EMBEDDING] Required embedding models loaded and warmed.")

    threading.Thread(target=run, name="embedding-preload", daemon=True).start()


def _schema_head() -> str:
    if "head" not in _head_cache:
        from alembic.script import ScriptDirectory
        from backend.app.database import _alembic_config
        _head_cache["head"] = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    return _head_cache["head"]


def readiness_report(db) -> Tuple[bool, Dict[str, bool]]:
    """(ready, checks). Cheap: one SELECT, a cached script head and in-memory state."""
    checks: Dict[str, bool] = {}
    try:
        current = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
        checks["database"] = True
        checks["schema"] = current == _schema_head()
    except Exception:
        checks["database"] = False
        checks["schema"] = False

    from backend.app.services.embedding_service import embedding_service
    ready, states = embedding_service.models_ready()
    if getattr(settings, "EMBEDDING_PRELOAD", True):
        checks["embedding_models"] = ready
    else:  # loaded on first use: only a recorded failure makes the service not ready
        checks["embedding_models"] = all(state != "failed" for state in states.values())

    from backend.app.services.retrieval_service import retrieval_service
    if settings.RETRIEVAL_CACHE_WARMUP:
        checks["retrieval_index"] = retrieval_service.index_ready()
    else:
        checks["retrieval_index"] = True

    from backend.app.services import dense_backends
    if dense_backends.dense_backend() == dense_backends.PGVECTOR_HNSW and checks["database"]:
        # Without a valid index PostgreSQL would fall back to a sequential scan on every chat query.
        if not _dense_index_fresh():  # a valid index is re-checked at most once a minute
            _dense_index_cache.update({"valid": _dense_index_valid(db), "checked_at": time.monotonic()})
        checks["dense_index"] = bool(_dense_index_cache.get("valid"))
    return all(checks.values()), checks


_dense_index_cache: Dict[str, object] = {}
_DENSE_INDEX_RECHECK_SECONDS = 60.0


def _dense_index_fresh() -> bool:
    checked = _dense_index_cache.get("checked_at")
    return bool(_dense_index_cache.get("valid")) and checked is not None and         time.monotonic() - float(checked) < _DENSE_INDEX_RECHECK_SECONDS


def _dense_index_valid(db) -> bool:
    from backend.app.services import dense_backends
    try:
        return bool(dense_backends.index_status(db, settings.RAG_DENSE_EMBEDDING_PROFILE)["valid"])
    except Exception:
        return False
