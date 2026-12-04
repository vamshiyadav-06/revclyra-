"""Cache-first SentenceTransformer loading and process-local encoder ownership.

No model files are synthesized or patched. In particular, older Normalize modules
legitimately have no config.json. Resolve a complete snapshot before construction
so optional-file probes stay on disk, even when Hub access is enabled.
"""
import json
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)


@dataclass
class _Runtime:
    lock: threading.RLock = field(default_factory=threading.RLock)
    model: object = None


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


def load_once(key: tuple, factory: Callable):
    runtime = model_runtime(key)
    with runtime.lock:
        if runtime.model is None:
            # Publish only a fully initialized model. A failed load remains retryable.
            runtime.model = factory()
        return runtime.model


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


def resolve_snapshot(model: str, *, revision=None, allow_remote=True):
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
        # Snapshot download lists real repo files, so nonexistent optional configs
        # are never requested. Exclude alternate runtimes and documentation assets.
        snapshot = Path(snapshot_download(
            repo, revision=revision, cache_dir=cache_dir,
            allow_patterns=["*.json", "*.txt", "*.model", "*.safetensors", "*.bin", "*.pt"],
            ignore_patterns=["onnx/*", "openvino/*", "imgs/*"],
        ))
        validate_snapshot(snapshot)
    return snapshot


def load_sentence_transformer(model: str, *, revision=None, device=None, allow_remote=True):
    snapshot = resolve_snapshot(model, revision=revision, allow_remote=allow_remote)
    from sentence_transformers import SentenceTransformer
    # Never let an optional config lookup or model-card discovery reach the Hub.
    return SentenceTransformer(str(snapshot), revision=revision, device=device, local_files_only=True)
