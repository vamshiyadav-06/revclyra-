"""Central embedding registry: pinned model identities, runtime contracts and compatibility identifiers.

Every embedding the application writes or reads is described by one `EmbeddingProfile`. Stored vectors are
compatible with the running code only when the canonical model id, revision, version, dimensions and
preprocessing all match (sidecar rows), or when the canonical model id and version match (legacy 384-d core
columns, which record no revision).

This module has no dependency on application settings so that build-time tools (the Dockerfile snapshot
bake and the offline ONNX export script) can import it without the full backend environment.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import FrozenSet, Optional, Tuple

# Explicit runtime identifiers. Nothing selects a runtime implicitly: an installed package never changes
# which runtime encodes vectors (see embedding_runtime.py).
RUNTIME_PYTORCH = "pytorch"
RUNTIME_ONNX_FP32 = "onnx_fp32"
SUPPORTED_RUNTIMES: Tuple[str, ...] = (RUNTIME_PYTORCH, RUNTIME_ONNX_FP32)


@dataclass(frozen=True)
class EmbeddingProfile:
    key: str
    model: str
    revision: str
    version: str
    dimensions: int
    backend: str
    max_length: int
    # Stored verbatim in chunk_embeddings.preprocessing and compared exactly on read. Never edit the text of
    # an existing profile: that would make every stored vector of the profile incompatible.
    preprocessing: str
    query_prefix: str = ""
    document_prefix: str = ""
    pooling: str = "mean"  # "cls" | "mean"
    normalization: str = "l2"
    preprocessing_version: str = "1"
    batch_size: int = 16
    device: str = "cpu"
    precision: str = "fp32"
    # Runtimes whose output has been shown (tests/benchmarks, see docs/EMBEDDING_MODEL_COMPATIBILITY.md) to be
    # interchangeable with the vectors already stored for this profile. A runtime outside this set is refused.
    compatible_runtimes: FrozenSet[str] = field(default_factory=lambda: frozenset({RUNTIME_PYTORCH}))
    # Committed SHA-256 manifest of the required snapshot files (model_manifests/), verified before loading.
    manifest: Optional[str] = None

    @property
    def model_ref(self) -> str:
        return f"{self.model}@{self.revision}"

    @property
    def compatibility_id(self) -> str:
        """Everything that determines whether two vectors of this profile are comparable."""
        return (f"{self.model}@{self.revision}|v{self.version}|d{self.dimensions}|{self.pooling}|"
                f"{self.normalization}|pp{self.preprocessing_version}")


PROFILES = {
    "minilm": EmbeddingProfile(
        key="minilm", model="sentence-transformers/all-MiniLM-L6-v2",
        # Verified 2026-12-09: every required file of this revision matches the Hub's published sha256/blob ids
        # and is byte-identical to the older cached c9745ed1 snapshot (only README.md differs), so vectors
        # written before the pin was recorded were produced by the same weights.
        revision="1110a243fdf4706b3f48f1d95db1a4f5529b4d41", version="1", dimensions=384,
        backend="sentence-transformers", max_length=256,
        preprocessing="strip whitespace; SentenceTransformer default truncation",
        pooling="mean", batch_size=16,
        # onnx_fp32 parity measured 2026-12-09 (746 chunks, 44 queries): min cosine 0.9999998, identical top-10,
        # also for ONNX queries against PyTorch-written vectors. docs/EMBEDDING_RUNTIME_BENCHMARKS.md.
        compatible_runtimes=frozenset({RUNTIME_PYTORCH, RUNTIME_ONNX_FP32}),
        manifest="sentence-transformers--all-MiniLM-L6-v2@1110a243fdf4706b3f48f1d95db1a4f5529b4d41.json",
    ),
    "bge_m3": EmbeddingProfile(
        key="bge_m3", model="BAAI/bge-m3",
        revision="5617a9f61b028005a4858fdac845db406aefb181", version="1",
        dimensions=1024, backend="sentence-transformers-dense", max_length=8192,
        preprocessing="strip whitespace; dense-only; truncate at 8192 model tokens",
        pooling="cls", batch_size=8,
        # onnx_fp32 parity measured 2026-12-09: min cosine 0.9999999 (200 chunks, 44 queries) and 1.0 for inputs of
        # 656-2,299 tokens; identical top-1/5/10, also for ONNX queries against PyTorch-written vectors, so either
        # runtime can serve existing vectors. Inputs above ~2.3k tokens were not measured (chunks are <= ~700).
        # docs/EMBEDDING_RUNTIME_BENCHMARKS.md.
        compatible_runtimes=frozenset({RUNTIME_PYTORCH, RUNTIME_ONNX_FP32}),
        manifest="BAAI--bge-m3@5617a9f61b028005a4858fdac845db406aefb181.json",
    ),
    "bge_small_en_v1_5": EmbeddingProfile(
        key="bge_small_en_v1_5", model="BAAI/bge-small-en-v1.5",
        revision="5c38ec7c405ec4b44b94cc5a9bb96e735b38267a", version="1",
        dimensions=384, backend="sentence-transformers", max_length=512,
        preprocessing=("strip whitespace; query prefix only='Represent this sentence for searching relevant passages: '; "
                       "documents have no prefix; truncate at 512 model tokens"),
        query_prefix="Represent this sentence for searching relevant passages: ",
        pooling="cls", batch_size=32,
    ),
}

# Lower-cased spellings that load the same Hub repository. Sentence Transformers resolves a bare name such as
# "all-MiniLM-L6-v2" to "sentence-transformers/all-MiniLM-L6-v2", so both forms are the same model.
_ALIASES = {
    "all-minilm-l6-v2": "sentence-transformers/all-MiniLM-L6-v2",
    "sentence-transformers/all-minilm-l6-v2": "sentence-transformers/all-MiniLM-L6-v2",
    "bge-m3": "BAAI/bge-m3",
    "baai/bge-m3": "BAAI/bge-m3",
    "baai/bge-small-en-v1.5": "BAAI/bge-small-en-v1.5",
}


def canonical_model_id(name: Optional[str]) -> str:
    """Return the canonical Hub repository id for a configured or stored model name.

    Raw string comparison treated "all-MiniLM-L6-v2" and "sentence-transformers/all-MiniLM-L6-v2" as different
    models, which invalidated every stored vector when the configured spelling changed (audit H-3).
    """
    raw = (name or "").strip()
    if not raw:
        return ""
    known = _ALIASES.get(raw.lower())
    if known:
        return known
    if Path(raw).is_absolute() or raw.startswith((".", "~")):
        return raw  # a local directory is its own identity
    return raw if "/" in raw else f"sentence-transformers/{raw}"


def model_aliases(name: Optional[str]) -> Tuple[str, ...]:
    """Every stored spelling that denotes the same model as `name` (for SQL IN filters), canonical first."""
    canonical = canonical_model_id(name)
    if not canonical:
        return ()
    spellings = {canonical}
    if canonical.startswith("sentence-transformers/"):
        spellings.add(canonical.split("/", 1)[1])
    for alias, target in _ALIASES.items():
        if target == canonical:
            spellings.add(alias)
    raw = (name or "").strip()
    if raw:
        spellings.add(raw)
    # Stored values use the configured case; add the display spellings of the canonical id's short form.
    return (canonical, *sorted(spellings - {canonical}))


def same_model(left: Optional[str], right: Optional[str]) -> bool:
    return bool(left) and bool(right) and canonical_model_id(left) == canonical_model_id(right)


def get_profile(key: str) -> EmbeddingProfile:
    try:
        return PROFILES[key]
    except KeyError as exc:
        raise ValueError(f"Unknown dense embedding profile: {key!r}") from exc


def profile_for_model(name: Optional[str]) -> Optional[EmbeddingProfile]:
    """The registered profile whose canonical model equals `name`, if any (used for the base model)."""
    canonical = canonical_model_id(name)
    for profile in PROFILES.values():
        if profile.model == canonical:
            return profile
    return None


def manifest_path(profile: EmbeddingProfile) -> Optional[Path]:
    if not profile.manifest:
        return None
    return Path(__file__).with_name("model_manifests") / profile.manifest
