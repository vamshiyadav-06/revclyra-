"""Process-wide embedding service: one entry point for every embedding the application computes.

* Base model (EMBEDDING_MODEL, 384-d): document_chunks.embedding, chat memory, relevance gate. Its configured
  name is canonicalised, so "all-MiniLM-L6-v2" and "sentence-transformers/all-MiniLM-L6-v2" are one identity,
  and it loads at the registered pinned revision when one exists.
* Dense retrieval profiles (RAG_DENSE_EMBEDDING_PROFILE, e.g. bge_m3 1024-d): chunk_embeddings sidecar rows and
  query vectors.

Runtimes are explicit (EMBEDDING_RUNTIME / RAG_DENSE_EMBEDDING_RUNTIME). Inference goes through a bounded
per-model scheduler (embedding_scheduler.py) unless EMBEDDING_SCHEDULER_ENABLED=False, which restores the
previous per-model lock.
"""
import logging
import os
import threading
import time
from typing import Dict, List, Optional, Tuple

import numpy as np

from backend.app.config import settings
from backend.app.services.embedding_model_loader import load_once, load_sentence_transformer, model_runtime
from backend.app.services.embedding_profiles import (
    RUNTIME_PYTORCH, EmbeddingProfile, canonical_model_id, get_profile, profile_for_model,
)
from backend.app.services.embedding_runtime import load_encoder
from backend.app.services.embedding_scheduler import (
    BULK, INTERACTIVE, EmbeddingUnavailable, InferenceScheduler, SchedulerConfig,
)

logger = logging.getLogger(__name__)

# Status per loaded model key: state is not_loaded | loading | ready | failed.
_status: Dict[tuple, dict] = {}
_status_lock = threading.Lock()
_schedulers: Dict[tuple, InferenceScheduler] = {}
_schedulers_lock = threading.Lock()


def _reset_after_fork():
    global _status_lock, _schedulers_lock, _status, _schedulers
    _status, _schedulers = {}, {}
    _status_lock, _schedulers_lock = threading.Lock(), threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)


def _set_status(key: tuple, **fields) -> None:
    with _status_lock:
        entry = _status.setdefault(key, {"state": "not_loaded"})
        entry.update(fields)


def _scheduler_config(profile: bool = False) -> SchedulerConfig:
    """`profile`: the scheduler of an embedding profile model (BGE-M3), whose slices are smaller so a chat
    question waits less for the bulk work in front of it (EMBEDDING_PROFILE_BULK_SLICE)."""
    slice_setting = ("EMBEDDING_PROFILE_BULK_SLICE", 1) if profile else ("EMBEDDING_BULK_SLICE", 4)
    return SchedulerConfig(
        max_interactive_queue=max(1, int(getattr(settings, "EMBEDDING_MAX_QUEUED_QUERIES", 32))),
        max_bulk_queue=max(1, int(getattr(settings, "EMBEDDING_MAX_QUEUED_BULK", 8))),
        max_interactive_batch=max(1, int(getattr(settings, "EMBEDDING_QUERY_MAX_BATCH", 16))),
        bulk_slice=max(1, int(getattr(settings, *slice_setting))),
        interactive_timeout_s=float(getattr(settings, "EMBEDDING_QUERY_TIMEOUT_SECONDS", 15.0)),
        bulk_timeout_s=float(getattr(settings, "EMBEDDING_BULK_TIMEOUT_SECONDS", 900.0)),
    )


def _base_profile() -> EmbeddingProfile:
    """The registered profile for EMBEDDING_MODEL, or an explicit unpinned profile for a custom model."""
    registered = profile_for_model(settings.EMBEDDING_MODEL)
    if registered is not None:
        return registered
    return EmbeddingProfile(
        key="custom-base", model=canonical_model_id(settings.EMBEDDING_MODEL), revision="", version="1",
        dimensions=int(settings.EMBEDDING_DIM), backend="sentence-transformers", max_length=256,
        preprocessing="strip whitespace; SentenceTransformer default truncation",
    )


class EmbeddingService:
    def __init__(self):
        self.embedding_dim = settings.EMBEDDING_DIM
        # Canonical id: stored on new rows and compared (canonically) against stored rows.
        self.embedding_model = canonical_model_id(settings.EMBEDDING_MODEL)
        self.configured_embedding_model = settings.EMBEDDING_MODEL
        self.embedding_version = settings.EMBEDDING_VERSION
        self._query_cache: dict = {}
        self._cache_lock = threading.Lock()

    # ------------------------------------------------------------------ identities
    @staticmethod
    def base_runtime() -> str:
        return str(getattr(settings, "EMBEDDING_RUNTIME", RUNTIME_PYTORCH) or RUNTIME_PYTORCH).strip().lower()

    @staticmethod
    def dense_runtime() -> str:
        return str(getattr(settings, "RAG_DENSE_EMBEDDING_RUNTIME", RUNTIME_PYTORCH) or RUNTIME_PYTORCH).strip().lower()

    def base_profile(self) -> EmbeddingProfile:
        return _base_profile()

    def _model_key(self):
        return ("legacy", self.embedding_model, self.embedding_version, self.embedding_dim, self.base_runtime())

    @staticmethod
    def _profile_key(profile: EmbeddingProfile, runtime: str) -> tuple:
        return ("profile", profile, runtime)

    # ------------------------------------------------------------------ loading
    def _load(self, key: tuple, profile: EmbeddingProfile, runtime: str, label: str):
        started = time.perf_counter()
        _set_status(key, state="loading", role=label, profile=profile.key, model=profile.model,
                    revision=profile.revision or None, runtime=runtime, expected_dimensions=profile.dimensions,
                    error=None)
        try:
            if profile.key == "custom-base":
                model = load_sentence_transformer(profile.model, device="cpu",
                                                  allow_remote=settings.EMBEDDING_ALLOW_REMOTE_DOWNLOAD)
                model.max_seq_length = profile.max_length
                info = {"runtime": RUNTIME_PYTORCH, "device": "cpu", "precision": "fp32",
                        "integrity": {"status": "unverified", "reason": "unregistered model without a pinned revision"}}
            else:
                model, info = load_encoder(
                    profile, runtime,
                    allow_remote=settings.EMBEDDING_ALLOW_REMOTE_DOWNLOAD,
                    integrity_mode=str(getattr(settings, "EMBEDDING_INTEGRITY_CHECK", "standard")),
                    onnx_dir=getattr(settings, "EMBEDDING_ONNX_DIR", "") or None,
                    onnx_threads=int(getattr(settings, "EMBEDDING_ONNX_THREADS", 0)),
                    # Looked up at call time: the module attribute is the one construction seam.
                    st_loader=lambda *a, **kw: load_sentence_transformer(*a, **kw),
                )
            reported = getattr(model, "get_embedding_dimension", None) or getattr(model, "get_sentence_embedding_dimension", None)
            loaded_dim = reported() if callable(reported) else profile.dimensions
            if loaded_dim is not None and int(loaded_dim) != profile.dimensions:
                raise ValueError(f"{profile.model} produces {loaded_dim} dimensions, profile expects {profile.dimensions}.")
            _set_status(key, state="ready", load_seconds=round(time.perf_counter() - started, 3),
                        loaded_at=time.time(), loaded_dimensions=int(loaded_dim) if loaded_dim else None, **info)
            return model
        except Exception as exc:
            # Actionable but credential/path free: the exception class and the first line of its message.
            reason = f"{type(exc).__name__}: {str(exc).splitlines()[0][:200] if str(exc) else ''}"
            _set_status(key, state="failed", error=reason, load_seconds=round(time.perf_counter() - started, 3))
            raise

    @staticmethod
    def _load_wait(priority: str) -> float:
        """How long a caller waits for a model that is still loading (cold start, startup preload). Interactive
        work (chat, retrieval queries) waits briefly and then degrades; bulk work (ingestion) waits longer. No
        caller waits without limit."""
        if priority == INTERACTIVE:
            return max(0.0, float(getattr(settings, "EMBEDDING_LOAD_WAIT_SECONDS", 2.0)))
        return max(0.0, float(getattr(settings, "EMBEDDING_BULK_TIMEOUT_SECONDS", 900.0)))

    def _get_model(self, wait_timeout: Optional[float] = None):
        """Return (tag, model) for the base model. tag is "st" (PyTorch) or "onnx". Raises ModelStillLoading
        after `wait_timeout` seconds (default: the bulk wait) while the model is still loading."""
        def factory():
            if int(settings.EMBEDDING_DIM) != _base_profile().dimensions:
                raise ValueError(
                    f"EMBEDDING_DIM={settings.EMBEDDING_DIM} does not match {self.embedding_model} "
                    f"({_base_profile().dimensions} dimensions); the core vector columns would reject its output.")
            return self._load_model()
        wait = self._load_wait(BULK) if wait_timeout is None else wait_timeout
        return load_once(self._model_key(), factory, wait_timeout=wait)

    def _load_model(self):
        profile, runtime = _base_profile(), self.base_runtime()
        try:
            model = self._load(self._model_key(), profile, runtime, "base")
        except Exception as e:
            logger.error("Could not load the base embedding model (%s).", type(e).__name__)
            raise RuntimeError(f"Unable to load embedding model '{self.embedding_model}'.") from e
        return ("st" if runtime == RUNTIME_PYTORCH else "onnx", model)

    def _get_profile_model(self, profile_key: str, wait_timeout: Optional[float] = None):
        profile = get_profile(profile_key)
        runtime = self.dense_runtime()
        key = self._profile_key(profile, runtime)

        def load():
            try:
                logger.info("Loading embedding profile %s at pinned revision %s (%s)", profile.key, profile.revision, runtime)
                return self._load(key, profile, runtime, "dense")
            except Exception as exc:
                raise RuntimeError(
                    f"Unable to load embedding profile '{profile.key}' ({profile.model}@{profile.revision}, {runtime})."
                ) from exc

        wait = self._load_wait(BULK) if wait_timeout is None else wait_timeout
        return profile, load_once(key, load, wait_timeout=wait)

    # ------------------------------------------------------------------ scheduling
    def _scheduler(self, key: tuple, model, encode) -> Optional[InferenceScheduler]:
        if not getattr(settings, "EMBEDDING_SCHEDULER_ENABLED", True):
            return None
        with _schedulers_lock:
            current = _schedulers.get(key)
            if current is not None and getattr(current, "_model_ref", None) is model:
                return current
            if current is not None:
                current.shutdown(timeout=0.5)
            label = key[1].key if key[0] == "profile" else "base"
            scheduler = InferenceScheduler(f"{label}:{key[-1]}", encode, _scheduler_config(profile=key[0] == "profile"))
            scheduler._model_ref = model
            _schedulers[key] = scheduler
            return scheduler

    def _run(self, key: tuple, model, encode, texts: List[str], priority: str) -> np.ndarray:
        scheduler = self._scheduler(key, model, encode)
        if scheduler is None:
            with model_runtime(key).lock:
                return np.asarray(encode(texts), dtype=np.float32)
        return scheduler.submit(texts, priority=priority)

    @staticmethod
    def _record_output(key: tuple, dims: int) -> None:
        with _status_lock:
            entry = _status.get(key)
            if entry is not None:
                entry["observed_dimensions"] = int(dims)

    # ------------------------------------------------------------------ base model API
    def clear_query_cache(self) -> None:
        """Clear cached single-query embeddings (called on retrieval cache invalidation)."""
        with self._cache_lock:
            self._query_cache.clear()

    def _encode_base(self, texts: List[str], priority: str) -> np.ndarray:
        tag, model = self._get_model(wait_timeout=self._load_wait(priority))
        st_batch = max(1, int(getattr(settings, "EMBEDDING_INTERNAL_BATCH_SIZE", 16)))

        def encode(batch: List[str]):
            return model.encode(batch, batch_size=st_batch, convert_to_numpy=True, show_progress_bar=False)

        arr = self._run(self._model_key(), model, encode, texts, priority)
        if arr.shape != (len(texts), self.embedding_dim):
            raise ValueError(f"Expected {(len(texts), self.embedding_dim)} dimensions, received {arr.shape}.")
        if not np.isfinite(arr).all():
            raise ValueError("Base embedding produced non-finite components.")
        self._record_output(self._model_key(), arr.shape[1])
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        return np.divide(arr, norms, out=np.zeros_like(arr), where=norms > 0)

    def embed_text(self, text: str) -> List[float]:
        cleaned = text.strip()
        if not cleaned:
            return [0.0] * self.embedding_dim

        cache_key = (self.embedding_model, self.embedding_version, cleaned)
        with self._cache_lock:
            if cache_key in self._query_cache:
                return self._query_cache[cache_key]
        # A single text is interactive (chat): it never waits for a cold model longer than the interactive load
        # wait; ModelStillLoading lets the caller degrade. Load failures propagate unchanged (actionable message).
        self._get_model(wait_timeout=self._load_wait(INTERACTIVE))
        try:
            res = self._encode_base([cleaned], INTERACTIVE)[0].tolist()
        except EmbeddingUnavailable:
            raise
        except Exception as e:
            logger.error("Embedding encoding failed (%s).", type(e).__name__, exc_info=True)
            raise RuntimeError(f"Embedding failed for configured model '{self.embedding_model}'.") from e
        with self._cache_lock:
            if len(self._query_cache) >= 1024:
                self._query_cache.pop(next(iter(self._query_cache)))
            self._query_cache[cache_key] = res
        return res

    def embed_batch(self, texts: List[str], *, priority: str = BULK) -> List[List[float]]:
        if not texts:
            return []
        cleaned_texts = [t.strip() for t in texts]
        self._get_model(wait_timeout=self._load_wait(priority))
        try:
            return self._encode_base(cleaned_texts, priority).tolist()
        except EmbeddingUnavailable:
            raise
        except Exception as e:
            logger.error("Batch embedding failed (%s).", type(e).__name__, exc_info=True)
            raise RuntimeError(f"Embedding failed for configured model '{self.embedding_model}'.") from e

    @staticmethod
    def configure_worker_torch_threads(mode: str = "external") -> Optional[int]:
        """Safely tune PyTorch intra-op CPU threads for ingestion workers without oversubscribing SMT cores
        or starving the API/chatbot in embedded mode. Returns the applied thread count or None."""
        if not getattr(settings, "INGESTION_PHASE2_BATCH_OPT_ENABLED", True):
            return None
        try:
            import torch
            from backend.app.ingestion.resources import effective_cpu_cores

            configured = int(getattr(settings, "INGESTION_TORCH_THREADS", 0))
            if configured > 0:
                target = configured
            else:
                physical = effective_cpu_cores(logical=False)
                # Leave 2 cores free for FastAPI/chat when running embedded; use physical cores in external worker.
                target = max(1, physical - 2) if mode == "embedded" else max(1, physical)
            torch.set_num_threads(target)
            return target
        except Exception:
            return None

    # ------------------------------------------------------------------ dense profile API
    def embed_profile_batch(self, profile_key: str, texts: List[str], *, query: bool = False,
                            batch_size: int = 8, priority: Optional[str] = None) -> List[List[float]]:
        """Encode with a pinned retrieval profile. Queries are interactive, documents are bulk work.

        `query=True` applies the profile's query instruction (BGE-small v1.5). Documents use the same model
        revision and preprocessing without it.
        """
        if not texts:
            return []
        priority = priority or (INTERACTIVE if query else BULK)
        profile, model = self._get_profile_model(profile_key, wait_timeout=self._load_wait(priority))
        prefix = profile.query_prefix if query else profile.document_prefix
        cleaned = [prefix + str(text).strip() for text in texts]
        key = self._profile_key(profile, self.dense_runtime())
        scheduled = getattr(settings, "EMBEDDING_SCHEDULER_ENABLED", True)

        def encode(batch: List[str]):
            return model.encode(
                batch, batch_size=max(len(batch), 1) if scheduled else batch_size, convert_to_numpy=True,
                normalize_embeddings=True, show_progress_bar=False,
            )

        try:
            vectors = self._run(key, model, encode, cleaned, priority)
            if vectors.shape != (len(cleaned), profile.dimensions):
                raise ValueError(
                    f"Profile {profile.key} expected {(len(cleaned), profile.dimensions)}, got {vectors.shape}."
                )
            if not np.isfinite(vectors).all():
                raise ValueError(f"Profile {profile.key} produced non-finite components.")
            norms = np.linalg.norm(vectors, axis=1)
            if np.any(norms <= 0):
                raise ValueError(f"Profile {profile.key} produced a zero vector.")
            self._record_output(key, vectors.shape[1])
            vectors = vectors / norms[:, None]
            return vectors.tolist()
        except EmbeddingUnavailable as exc:
            logger.warning("Profile embedding unavailable (%s, %s).", profile.key, type(exc).__name__)
            raise
        except Exception as exc:
            logger.error("Profile embedding failed (%s, %s).", profile.key, type(exc).__name__)
            raise RuntimeError(f"Embedding failed for profile '{profile.key}'.") from exc

    # ------------------------------------------------------------------ lifecycle and diagnostics
    def required_models(self) -> List[Tuple[str, tuple]]:
        """(label, status key) of the models this process needs to answer questions."""
        required = [("base", self._model_key())]
        dense = settings.RAG_DENSE_EMBEDDING_PROFILE
        if dense != "minilm":
            try:
                required.append(("dense", self._profile_key(get_profile(dense), self.dense_runtime())))
            except ValueError:  # unknown profile: startup refuses it; diagnostics must still render
                required.append(("dense", ("invalid_profile", dense)))
        return required

    def warm_up(self) -> Dict[str, str]:
        """Load and run each required model once (startup preload). Never raises; returns state per model.
        It runs in the background, so it waits for each load with the bulk wait, not the interactive one."""
        outcome = {}
        try:
            self._get_model(wait_timeout=self._load_wait(BULK))
            self._encode_base(["warm-up"], INTERACTIVE)
            outcome["base"] = "ready"
        except Exception as exc:
            outcome["base"] = f"failed: {type(exc).__name__}"
        dense = settings.RAG_DENSE_EMBEDDING_PROFILE
        if dense != "minilm":
            try:
                self._get_profile_model(dense, wait_timeout=self._load_wait(BULK))
                self.embed_profile_batch(dense, ["warm-up"], query=True)
                outcome["dense"] = "ready"
            except Exception as exc:
                outcome["dense"] = f"failed: {type(exc).__name__}"
        return outcome

    def models_ready(self) -> Tuple[bool, Dict[str, str]]:
        """Readiness from recorded state only: never loads a model or runs inference."""
        states = {}
        with _status_lock:
            for label, key in self.required_models():
                states[label] = ("invalid_profile" if key[0] == "invalid_profile"
                                 else _status.get(key, {}).get("state", "not_loaded"))
        return all(state == "ready" for state in states.values()), states

    def runtime_status(self) -> Dict:
        """Actual loaded-model state for admin diagnostics (no paths, no credentials)."""
        with _status_lock:
            models = []
            for key, entry in _status.items():
                models.append({k: v for k, v in entry.items() if k != "traceback"})
        with _schedulers_lock:
            schedulers = {s.name: s.status() for s in _schedulers.values()}
        ready, states = self.models_ready()
        return {
            "configured": {
                "base_model": self.configured_embedding_model,
                "base_model_canonical": self.embedding_model,
                "base_runtime": self.base_runtime(),
                "dense_profile": settings.RAG_DENSE_EMBEDDING_PROFILE,
                "dense_runtime": self.dense_runtime(),
                "integrity_check": getattr(settings, "EMBEDDING_INTEGRITY_CHECK", "standard"),
                "scheduler_enabled": bool(getattr(settings, "EMBEDDING_SCHEDULER_ENABLED", True)),
            },
            "models": models,
            "required_ready": ready,
            "required_states": states,
            "schedulers": schedulers,
        }


def shutdown_embedding_runtimes(timeout: float = 5.0) -> None:
    """Fail queued requests and stop scheduler workers (graceful process shutdown)."""
    with _schedulers_lock:
        schedulers = list(_schedulers.values())
        _schedulers.clear()
    for scheduler in schedulers:
        scheduler.shutdown(timeout=timeout)


embedding_service = EmbeddingService()
