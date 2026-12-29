"""Cache-first SentenceTransformer loading and process-local encoder ownership.

No model files are synthesized or patched. In particular, older Normalize modules
legitimately have no config.json. Resolve a complete snapshot before construction
so optional-file probes stay on disk, even when Hub access is enabled.

The image build runs this module before the backend code exists there (backend/Dockerfile), so at import time it
may use only the standard library: no backend.app import here.
"""
import json
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from concurrent.futures import Future, TimeoutError as FutureTimeout
from typing import Callable, Optional

logger = logging.getLogger(__name__)


@dataclass
class _Runtime:
    # Serialises inference when the scheduler is disabled. A model load never holds it, so inference and callers
    # waiting for a model are never queued behind a load that can take minutes on a cold start.
    lock: threading.RLock = field(default_factory=threading.RLock)
    model: object = None
    loading: Optional[Future] = None  # the load in progress, shared by every caller waiting for it
    state_lock: threading.Lock = field(default_factory=threading.Lock)


_runtimes: dict[tuple, _Runtime] = {}
_registry_lock = threading.Lock()


def _reset_after_fork():
    global _runtimes, _registry_lock
    _runtimes = {}
    _registry_lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)


def model_runtime(key: tuple) -> _Runtime:
    with _registry_lock:
        if key not in _runtimes:
            _runtimes[key] = _Runtime()
        return _runtimes[key]


class EmbeddingUnavailable(RuntimeError):
    """The embedding runtime cannot serve requests (loading, shut down or failed)."""


class ModelStillLoading(EmbeddingUnavailable):
    """The model is still loading and did not finish within the caller's wait. The load goes on in the background;
    the caller degrades (no embedding, lexical-only retrieval) or tries again later."""


def _run_load(runtime: _Runtime, future: Future, factory: Callable) -> None:
    try:
        model = factory()
    except BaseException as exc:  # handed to every waiting caller; a failed load remains retryable
        with runtime.state_lock:
            runtime.loading = None
        future.set_exception(exc)
        return
    with runtime.state_lock:
        # Publish only a fully initialized model.
        runtime.model = model
        runtime.loading = None
    future.set_result(model)


def load_once(key: tuple, factory: Callable, wait_timeout: Optional[float] = None):
    """The model for `key`, loaded once per process.

    The load runs on its own background thread, never on the caller's, and concurrent callers share it. A caller
    waits for it at most `wait_timeout` seconds (None: until it ends) and then gets ModelStillLoading while the load
    continues. A load failure is raised to the callers waiting for it, and the next call tries again."""
    runtime = model_runtime(key)
    model = runtime.model
    if model is not None:
        return model
    with runtime.state_lock:
        if runtime.model is not None:
            return runtime.model
        future = runtime.loading
        if future is None:
            future = runtime.loading = Future()
            threading.Thread(target=_run_load, args=(runtime, future, factory),
                             name="embedding-model-load", daemon=True).start()
    wait = None if wait_timeout is None else max(0.0, float(wait_timeout))
    try:
        return future.result(timeout=wait)
    except FutureTimeout:
        logger.warning("[EMBEDDING] Model still loading after waiting %.1f s; continuing without it (the load "
                       "goes on in the background).", wait)
        raise ModelStillLoading("The embedding model is still loading.") from None


class MissingModelFiles(FileNotFoundError):
    """A required snapshot artifact is absent; remote repair may be appropriate."""


def _require(path: Path):
    if not path.is_file():
        raise MissingModelFiles(f"Required embedding artifact missing: {path.name}")


def _relative_file(directory: Path, name: str) -> Path:
    relative = Path(name)
    # Check manifest traversal lexically. Hub snapshot files legitimately symlink
    # to the sibling blobs directory; resolving those would reject valid shards.
    if relative.anchor or ".." in relative.parts:
        raise ValueError("Embedding manifest path escapes its snapshot.")
    return directory / relative


def validate_snapshot(directory: Path):
    """Reject incomplete standard ST graphs instead of silently using mean pooling.

    Validate metadata, tokenizer and weights before constructing torch objects.
    Deserialization/architecture errors are deliberately not download triggers.
    """
    manifest = directory / "modules.json"
    _require(manifest)
    modules = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(modules, list) or not modules:
        raise ValueError("Invalid embedding module manifest.")
    for module in modules:
        module_dir = _relative_file(directory, module["path"])
        kind = module["type"].rsplit(".", 1)[-1]
        if kind == "Normalize":
            # Stateless legacy Normalize intentionally saves no directory/config.
            continue
        if kind == "Transformer":
            _require(module_dir / "config.json")
            _require(module_dir / "tokenizer_config.json")
            if not any((module_dir / name).is_file() for name in (
                "tokenizer.json", "vocab.txt", "vocab.json", "sentencepiece.bpe.model", "spiece.model",
            )):
                raise MissingModelFiles("Required embedding tokenizer missing.")
            weights = ("model.safetensors", "pytorch_model.bin")
            if not any((module_dir / name).is_file() for name in weights):
                indexes = [module_dir / (name + ".index.json") for name in weights]
                index = next((path for path in indexes if path.is_file()), None)
                if index is None:
                    raise MissingModelFiles("Required embedding weights missing.")
                shards = json.loads(index.read_text(encoding="utf-8"))["weight_map"]
                if not shards:
                    raise ValueError("Empty embedding weight index.")
                for name in set(shards.values()):
                    _require(_relative_file(module_dir, name))
        elif kind == "Pooling":
            config = module_dir / "config.json"
            _require(config)
            json.loads(config.read_text(encoding="utf-8"))
        elif not module_dir.is_dir():
            raise MissingModelFiles("Required embedding module directory missing.")


class ModelIntegrityError(RuntimeError):
    """A snapshot file exists but does not match its committed SHA-256 manifest (corrupt or substituted)."""


INTEGRITY_MODES = ("off", "standard", "full")
# "standard" hashes every manifest file below this size (configs, tokenizers) and checks the size of larger
# weight files; "full" hashes everything (used at image build time and on demand).
_STANDARD_HASH_LIMIT = 64 * 1024 * 1024


def load_manifest(path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != 1 or not isinstance(data.get("files"), dict) or not data["files"]:
        raise ValueError("Invalid embedding model manifest.")
    return data


def manifest_sha256(path) -> str:
    """Identity of a committed manifest (line endings normalised so Windows checkouts agree)."""
    import hashlib

    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_snapshot_integrity(snapshot: Path, manifest: dict, mode: str = "standard") -> dict:
    """Check snapshot files against a committed manifest. Raises on any missing or mismatching file."""
    if mode not in INTEGRITY_MODES:
        raise ValueError(f"Unknown embedding integrity mode {mode!r}.")
    if mode == "off":
        return {"status": "skipped", "mode": mode, "files": 0}
    hashed = 0
    for name, expected in sorted(manifest["files"].items()):
        path = _relative_file(Path(snapshot), name)
        if not path.is_file():
            raise MissingModelFiles(f"Required embedding artifact missing: {name}")
        size = path.stat().st_size
        if size != int(expected["size"]):
            raise ModelIntegrityError(f"Embedding artifact {name} has an unexpected size.")
        if mode == "full" or size <= _STANDARD_HASH_LIMIT:
            if _sha256(path) != expected["sha256"]:
                raise ModelIntegrityError(f"Embedding artifact {name} failed its SHA-256 check.")
            hashed += 1
    return {
        "status": "verified" if hashed == len(manifest["files"]) else "verified_sizes_and_small_files",
        "mode": mode, "files": len(manifest["files"]), "hashed_files": hashed,
        "revision": manifest.get("revision"),
    }


def resolve_snapshot(model: str, *, revision=None, allow_remote=True, manifest: dict | None = None):
    from huggingface_hub import constants, snapshot_download, try_to_load_from_cache

    cache_dir = os.getenv("SENTENCE_TRANSFORMERS_HOME") or None
    local_path = Path(model)
    is_local = local_path.is_dir()
    if local_path.is_absolute() and not is_local:
        raise MissingModelFiles("Local embedding directory does not exist.")
    repo = model if "/" in model else f"sentence-transformers/{model}"
    if is_local:
        snapshot = local_path
    else:
        cached = try_to_load_from_cache(repo, "modules.json", revision=revision, cache_dir=cache_dir)
        snapshot = Path(cached).parent if isinstance(cached, str) else None
    try:
        if snapshot is None:
            raise MissingModelFiles("Embedding snapshot is not cached.")
        validate_snapshot(snapshot)
    except MissingModelFiles:
        offline = constants.HF_HUB_OFFLINE or os.getenv("TRANSFORMERS_OFFLINE", "").lower() in {"1", "true", "yes"}
        if is_local or not allow_remote or offline:
            raise MissingModelFiles("Required embedding files unavailable locally; remote download is disabled.") from None
        logger.info("Downloading missing embedding snapshot artifacts for %s at %s", repo, revision or "cached/default revision")
        if manifest is not None:
            # Pinned profile: fetch exactly the files the committed manifest names, nothing else (no unused
            # duplicate weights, ColBERT/sparse heads, ONNX or OpenVINO exports).
            allow, ignore = sorted(manifest["files"]), None
        else:
            # Snapshot download lists real repo files, so nonexistent optional configs
            # are never requested. Exclude alternate runtimes and documentation assets.
            allow = ["*.json", "*.txt", "*.model", "*.safetensors", "*.bin", "*.pt"]
            ignore = ["onnx/*", "openvino/*", "imgs/*"]
        snapshot = Path(snapshot_download(
            repo, revision=revision, cache_dir=cache_dir, allow_patterns=allow, ignore_patterns=ignore,
        ))
        validate_snapshot(snapshot)
    return snapshot


def load_sentence_transformer(model: str, *, revision=None, device=None, allow_remote=True,
                              manifest: dict | None = None, integrity_mode: str = "off"):
    snapshot = resolve_snapshot(model, revision=revision, allow_remote=allow_remote, manifest=manifest)
    if manifest is not None:
        verify_snapshot_integrity(snapshot, manifest, integrity_mode)
    from sentence_transformers import SentenceTransformer
    # Never let an optional config lookup or model-card discovery reach the Hub.
    return SentenceTransformer(str(snapshot), revision=revision, device=device, local_files_only=True)
