"""Explicit embedding runtimes. A runtime is chosen by configuration only (EMBEDDING_RUNTIME /
RAG_DENSE_EMBEDDING_RUNTIME); installing a package never changes it, and there is no silent fallback from one
runtime or model to another.

Both runtimes expose the subset of SentenceTransformer.encode() that the application uses, so callers and
tests treat them alike:

* `pytorch`   - SentenceTransformer on PyTorch CPU FP32 from the pinned, manifest-verified HF snapshot.
* `onnx_fp32` - an ONNX export of the same pinned weights (backend/scripts/export_onnx_embedding.py), run by
                ONNX Runtime's CPU provider with the model card's pooling and L2 normalisation re-implemented
                here. It is accepted for a profile only when the profile lists it in compatible_runtimes, which
                requires measured parity against the stored PyTorch vectors.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from backend.app.services.embedding_model_loader import (
    MissingModelFiles, ModelIntegrityError, load_manifest, load_sentence_transformer, manifest_sha256,
    verify_snapshot_integrity,
)
from backend.app.services.embedding_profiles import (
    RUNTIME_ONNX_FP32, RUNTIME_PYTORCH, SUPPORTED_RUNTIMES, EmbeddingProfile, manifest_path,
)

logger = logging.getLogger(__name__)

ONNX_MANIFEST = "onnx_manifest.json"


class RuntimeNotAllowed(ValueError):
    """The configured runtime is unknown or not proven compatible with this profile's stored vectors."""


def check_runtime(profile: EmbeddingProfile, runtime: str) -> None:
    if runtime not in SUPPORTED_RUNTIMES:
        raise RuntimeNotAllowed(f"Unknown embedding runtime {runtime!r}; supported: {', '.join(SUPPORTED_RUNTIMES)}.")
    if runtime not in profile.compatible_runtimes:
        raise RuntimeNotAllowed(
            f"Runtime {runtime!r} is not validated for embedding profile {profile.key!r} "
            f"(validated: {', '.join(sorted(profile.compatible_runtimes))})."
        )


def onnx_artifact_dir(base: str | os.PathLike, profile: EmbeddingProfile) -> Path:
    return Path(base) / f"{profile.key}@{profile.revision}"


class OnnxSentenceEncoder:
    """ONNX Runtime FP32 encoder reproducing the Sentence Transformers pipeline of one pinned profile."""

    def __init__(self, directory: Path, profile: EmbeddingProfile, *, threads: int = 0,
                 integrity_mode: str = "standard"):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        directory = Path(directory)
        manifest_file = directory / ONNX_MANIFEST
        if not manifest_file.is_file():
            raise MissingModelFiles("ONNX embedding manifest missing; run backend/scripts/export_onnx_embedding.py.")
        manifest = load_manifest(manifest_file)
        expected = {
            "profile": profile.key, "model": profile.model, "revision": profile.revision,
            "pooling": profile.pooling, "dimensions": profile.dimensions, "precision": "fp32",
        }
        for key, value in expected.items():
            if manifest.get(key) != value:
                raise ModelIntegrityError(f"ONNX artifact {key} {manifest.get(key)!r} does not match profile {value!r}.")
        source = manifest_path(profile)
        if source is not None and manifest.get("source_manifest_sha256") != manifest_sha256(source):
            raise ModelIntegrityError("ONNX artifact was exported from different source weights than the pinned manifest.")
        self.integrity = verify_snapshot_integrity(directory, manifest, integrity_mode)
        self.manifest = manifest
        self.profile = profile
        self.max_seq_length = int(manifest.get("max_length", profile.max_length))

        tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        tokenizer.enable_truncation(max_length=self.max_seq_length)
        pad_token = manifest["pad_token"]
        pad_id = tokenizer.token_to_id(pad_token)
        if pad_id is None:
            raise ModelIntegrityError("ONNX tokenizer has no padding token.")
        tokenizer.enable_padding(pad_id=pad_id, pad_token=pad_token)
        self.tokenizer = tokenizer

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(0, int(threads))
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        options.log_severity_level = 3
        self.session = ort.InferenceSession(
            str(directory / manifest["model_file"]), sess_options=options, providers=["CPUExecutionProvider"],
        )
        self._inputs = {i.name for i in self.session.get_inputs()}
        self._output = manifest.get("output_name", "last_hidden_state")
        self.threads = options.intra_op_num_threads

    def _run(self, texts: List[str]) -> np.ndarray:
        encodings = self.tokenizer.encode_batch(texts)
        ids = np.asarray([e.ids for e in encodings], dtype=np.int64)
        mask = np.asarray([e.attention_mask for e in encodings], dtype=np.int64)
        feeds = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._inputs:
            feeds["token_type_ids"] = np.zeros_like(ids)
        hidden = self.session.run([self._output], feeds)[0]
        if self.profile.pooling == "cls":
            pooled = hidden[:, 0]
        elif self.profile.pooling == "mean":
            weights = mask[..., None].astype(np.float32)
            pooled = (hidden * weights).sum(axis=1) / np.clip(weights.sum(axis=1), 1e-9, None)
        else:
            raise ValueError(f"Unsupported pooling {self.profile.pooling!r}.")
        return np.asarray(pooled, dtype=np.float32)

    def encode(self, sentences, batch_size: int = 8, convert_to_numpy: bool = True,
               normalize_embeddings: bool = False, show_progress_bar: bool = False, **_ignored):
        single = isinstance(sentences, str)
        texts = [sentences] if single else list(sentences)
        if not texts:
            return np.zeros((0, self.profile.dimensions), dtype=np.float32)
        # Length-sorted batches, as Sentence Transformers does, so padding stays small.
        order = sorted(range(len(texts)), key=lambda i: -len(texts[i]))
        out = np.zeros((len(texts), self.profile.dimensions), dtype=np.float32)
        step = max(1, int(batch_size))
        for start in range(0, len(order), step):
            idx = order[start:start + step]
            out[idx] = self._run([texts[i] for i in idx])
        if normalize_embeddings:
            norms = np.linalg.norm(out, axis=1, keepdims=True)
            out = np.divide(out, norms, out=np.zeros_like(out), where=norms > 0)
        return out[0] if single else out

    def describe(self) -> Dict:
        return {
            "runtime": RUNTIME_ONNX_FP32, "device": "cpu", "precision": "fp32", "threads": self.threads,
            "opset": self.manifest.get("opset"), "exporter": self.manifest.get("exporter"),
            "integrity": self.integrity,
        }


def load_encoder(profile: EmbeddingProfile, runtime: str, *, allow_remote: bool, integrity_mode: str,
                 onnx_dir: Optional[str] = None, onnx_threads: int = 0, device: str = "cpu", st_loader=None):
    """Load the encoder for (profile, runtime) or raise. Never substitutes another runtime or model.

    `st_loader` lets the service keep a single patchable Sentence Transformers construction seam."""
    check_runtime(profile, runtime)
    if runtime == RUNTIME_PYTORCH:
        manifest_file = manifest_path(profile)
        manifest = load_manifest(manifest_file) if manifest_file is not None and manifest_file.is_file() else None
        model = (st_loader or load_sentence_transformer)(
            profile.model, revision=profile.revision, device=device, allow_remote=allow_remote,
            manifest=manifest, integrity_mode=integrity_mode if manifest is not None else "off",
        )
        model.max_seq_length = profile.max_length
        integrity = ({"status": "unverified", "reason": "no committed manifest for this profile"}
                     if manifest is None else {"status": "verified" if integrity_mode == "full" else
                                               ("skipped" if integrity_mode == "off" else "verified_sizes_and_small_files"),
                                               "mode": integrity_mode, "revision": manifest.get("revision")})
        return model, {"runtime": RUNTIME_PYTORCH, "device": device, "precision": "fp32", "integrity": integrity,
                       "threads": _torch_threads()}
    if not onnx_dir:
        raise MissingModelFiles("EMBEDDING_ONNX_DIR is not configured for the onnx_fp32 runtime.")
    encoder = OnnxSentenceEncoder(onnx_artifact_dir(onnx_dir, profile), profile, threads=onnx_threads,
                                  integrity_mode=integrity_mode)
    return encoder, encoder.describe()


def _torch_threads() -> Optional[int]:
    try:
        import torch
        return int(torch.get_num_threads())
    except Exception:
        return None


def describe_artifact(directory: Path) -> Dict:
    try:
        return json.loads((Path(directory) / ONNX_MANIFEST).read_text(encoding="utf-8"))
    except Exception:
        return {}
