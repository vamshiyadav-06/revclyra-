import logging
import numpy as np
from typing import List, Optional
from backend.app.config import settings
from backend.app.services.embedding_profiles import get_profile
from backend.app.services.embedding_model_loader import load_once, load_sentence_transformer, model_runtime

logger = logging.getLogger(__name__)

import threading

class EmbeddingService:
    def __init__(self):
        self.embedding_dim = settings.EMBEDDING_DIM
        self.embedding_model = settings.EMBEDDING_MODEL
        self.embedding_version = settings.EMBEDDING_VERSION
        self._query_cache: dict = {}
        self._cache_lock = threading.Lock()

    def _model_key(self):
        return ("legacy", self.embedding_model, self.embedding_version, self.embedding_dim)

    def _get_model(self):
        return load_once(self._model_key(), self._load_model)

    def _load_model(self):
        # Optional FastEmbed ONNX runtime, for machines where torch DLLs are blocked (e.g. AppLocker). fastembed is
        # deliberately NOT in requirements.txt/.lock: adding it would switch every deployment's embedding runtime.
        # Without it this import fails at once and SentenceTransformer below is used (audit AI-39, retained).
        try:
            from fastembed import TextEmbedding
            logger.info("Loading FastEmbed model: %s", self.embedding_model)
            model = ("fastembed", TextEmbedding(model_name=self.embedding_model))
            logger.info("FastEmbed ONNX model loaded successfully.")
            return model
        except Exception as fe_err:
            logger.info("FastEmbed could not load configured embedding model (%s); trying SentenceTransformer.", type(fe_err).__name__)

        try:
            logger.info("Loading embedding model: %s", self.embedding_model)
            model = ("st", load_sentence_transformer(
                self.embedding_model, allow_remote=settings.EMBEDDING_ALLOW_REMOTE_DOWNLOAD,
            ))
            logger.info("SentenceTransformer model loaded successfully.")
            return model
        except Exception as e:
            logger.error("Could not load SentenceTransformer model (%s).", type(e).__name__)
            raise RuntimeError(f"Unable to load embedding model '{self.embedding_model}'.") from e

    def clear_query_cache(self) -> None:
        """Clear cached single-query embeddings (called on retrieval cache invalidation)."""
        with self._cache_lock:
            self._query_cache.clear()

    def embed_text(self, text: str) -> List[float]:
        cleaned = text.strip()
        if not cleaned:
            return [0.0] * self.embedding_dim

        cache_key = (self.embedding_model, self.embedding_version, cleaned)
        # Check embedding cache
        with self._cache_lock:
            if cache_key in self._query_cache:
                return self._query_cache[cache_key]

        tag, model = self._get_model()
        try:
            with model_runtime(self._model_key()).lock:
                if tag == "fastembed":
                    emb = list(model.embed([cleaned]))[0]
                else:
                    emb = model.encode(cleaned, convert_to_numpy=True)
            emb = np.array(emb, dtype=np.float32)
            if emb.shape != (self.embedding_dim,):
                raise ValueError(f"Expected {self.embedding_dim} dimensions, received {emb.shape}.")
            norm = np.linalg.norm(emb)
            if norm > 0:
                emb = emb / norm
            res = emb.tolist()
        except Exception as e:
            logger.error("Embedding encoding failed (%s, %s).", tag, type(e).__name__, exc_info=True)
            raise RuntimeError(f"Embedding failed for configured model '{self.embedding_model}'.") from e
        with self._cache_lock:
            if len(self._query_cache) >= 1024:
                self._query_cache.pop(next(iter(self._query_cache)))
            self._query_cache[cache_key] = res
        return res

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        cleaned_texts = [t.strip() for t in texts]
        tag, model = self._get_model()
        opt_enabled = bool(getattr(settings, "INGESTION_PHASE2_BATCH_OPT_ENABLED", True))
        st_batch_size = (
            max(1, int(getattr(settings, "EMBEDDING_INTERNAL_BATCH_SIZE", 16)))
            if opt_enabled
            else 32
        )
        try:
            with model_runtime(self._model_key()).lock:
                if tag == "fastembed":
                    embs = list(model.embed(cleaned_texts, batch_size=64))
                elif opt_enabled:
                    embs = model.encode(
                        cleaned_texts,
                        batch_size=st_batch_size,
                        convert_to_numpy=True,
                        show_progress_bar=False,
                    )
                else:
                    embs = model.encode(cleaned_texts, batch_size=32, convert_to_numpy=True)

            if opt_enabled and tag != "fastembed":
                arr = np.asarray(embs, dtype=np.float32)
                if arr.shape != (len(cleaned_texts), self.embedding_dim):
                    raise ValueError(
                        f"Expected {(len(cleaned_texts), self.embedding_dim)} dimensions, received {arr.shape}."
                    )
                norms = np.linalg.norm(arr, axis=1, keepdims=True)
                arr = np.divide(arr, norms, out=np.zeros_like(arr), where=norms > 0)
                return arr.tolist()

            result = []
            for emb in embs:
                emb = np.asarray(emb, dtype=np.float32)
                if emb.shape != (self.embedding_dim,):
                    raise ValueError(f"Expected {self.embedding_dim} dimensions, received {emb.shape}.")
                norm = np.linalg.norm(emb)
                if norm > 0:
                    emb = emb / norm
                result.append(emb.tolist())
            if len(result) != len(cleaned_texts):
                raise ValueError("Embedding model returned an unexpected number of vectors.")
            return result
        except Exception as e:
            logger.error("Batch embedding failed (%s, %s).", tag, type(e).__name__, exc_info=True)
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

    def _get_profile_model(self, profile_key: str):
        profile = get_profile(profile_key)

        def load():
            try:
                logger.info("Loading embedding profile %s at pinned revision %s", profile.key, profile.revision)
                revision = None if profile.revision == "unrecorded-local-baseline" else profile.revision
                model = load_sentence_transformer(
                    profile.model, revision=revision, device="cpu",
                    allow_remote=settings.EMBEDDING_ALLOW_REMOTE_DOWNLOAD,
                )
                model.max_seq_length = profile.max_length
                return model
            except Exception as exc:
                raise RuntimeError(
                    f"Unable to load embedding profile '{profile.key}' ({profile.model}@{profile.revision})."
                ) from exc

        return profile, load_once(("profile", profile), load)

    def embed_profile_batch(self, profile_key: str, texts: List[str], *, query: bool = False,
                            batch_size: int = 8) -> List[List[float]]:
        """Encode a pinned evaluation/retrieval profile using normalized SentenceTransformer vectors.

        `query=True` applies the BGE-small v1.5 query instruction from its model card. Documents
        use the same model revision and preprocessing without that query-only instruction.
        """
        if not texts:
            return []
        profile, model = self._get_profile_model(profile_key)
        prefix = profile.query_prefix if query else ""
        cleaned = [prefix + str(text).strip() for text in texts]
        try:
            # ST encode/tokenizers can mutate runtime settings. Serialize use of
            # the same encoder across chat, ingestion and service instances.
            with model_runtime(("profile", profile)).lock:
                encoded = model.encode(
                    cleaned, batch_size=batch_size, convert_to_numpy=True,
                    normalize_embeddings=True, show_progress_bar=False,
                )
            vectors = np.asarray(encoded, dtype=np.float32)
            if vectors.shape != (len(cleaned), profile.dimensions):
                raise ValueError(
                    f"Profile {profile.key} expected {(len(cleaned), profile.dimensions)}, got {vectors.shape}."
                )
            if not np.isfinite(vectors).all():
                raise ValueError(f"Profile {profile.key} produced non-finite components.")
            norms = np.linalg.norm(vectors, axis=1)
            if np.any(norms <= 0):
                raise ValueError(f"Profile {profile.key} produced a zero vector.")
            vectors /= norms[:, None]
            return vectors.tolist()
        except Exception as exc:
            logger.error("Profile embedding failed (%s, %s).", profile.key, type(exc).__name__)
            raise RuntimeError(f"Embedding failed for profile '{profile.key}'.") from exc

embedding_service = EmbeddingService()
