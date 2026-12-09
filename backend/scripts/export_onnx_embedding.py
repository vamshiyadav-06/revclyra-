"""Offline, reproducible ONNX FP32 export of a pinned embedding profile (build/preparation stage only).

  python backend/scripts/export_onnx_embedding.py --profile bge_m3 --out <EMBEDDING_ONNX_DIR>

Requirements (export environment only; NOT part of backend/requirements.lock or the runtime image):
torch, transformers, sentence-transformers (same pins as the lock) plus onnx and onnxscript.

What it does:
1. Resolves the pinned snapshot from the local Hugging Face cache (no download: HF_HUB_OFFLINE is forced) and
   verifies every file against the committed SHA-256 manifest ("full").
2. Exports the profile's transformer (input_ids, attention_mask -> last_hidden_state) in FP32 with dynamic
   batch and sequence axes. Pooling and L2 normalisation are not baked into the graph; the runtime
   (embedding_runtime.OnnxSentenceEncoder) applies the profile's pooling exactly like Sentence Transformers.
3. Copies the tokenizer files, writes onnx_manifest.json (source revision, source-manifest SHA-256, opset,
   exporter versions, per-file SHA-256) and runs a parity smoke test against the PyTorch model.

The output directory is <out>/<profile>@<revision>/. Large weights are stored as ONNX external data.
"""
import argparse
import gc
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.services.embedding_model_loader import (  # noqa: E402
    load_manifest, manifest_sha256, resolve_snapshot, verify_snapshot_integrity,
)
from backend.app.services.embedding_profiles import get_profile, manifest_path  # noqa: E402

TOKENIZER_FILES = ("tokenizer.json", "tokenizer_config.json", "special_tokens_map.json")
SMOKE_TEXTS = [
    "How do I reverse an FI-CA document with FP08?",
    "Convergent Invoicing transfers billable items into billing documents (FKKBIX_MA).",
    "Revenue Accounting Item Monitor FARR_RAI_MON shows revenue accounting items and their processing status.",
    "Subscription Order Management integrates with SAP Convergent Charging for usage rating.",
    "short",
]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def consolidate_external_data(directory: Path, graph_name: str = "model.onnx",
                              data_name: str = "model.onnx.data") -> None:
    """Merge every external tensor into one data file by streaming bytes.

    The TorchScript exporter writes one file per large tensor. Re-loading the graph with its data and saving
    it again would hold another full copy of the weights in memory (~2.3 GB for BGE-M3); this copies the bytes
    in 1 MiB blocks and only rewrites tensor locations in the (small) graph proto.
    """
    import onnx
    from onnx.external_data_helper import ExternalDataInfo, _get_all_tensors, uses_external_data

    graph_path = directory / graph_name
    proto = onnx.load(str(graph_path), load_external_data=False)
    staging = directory / (data_name + ".staging")
    sources: set[Path] = set()
    with staging.open("wb") as out:
        for tensor in _get_all_tensors(proto):
            if not uses_external_data(tensor):
                continue
            info = ExternalDataInfo(tensor)
            source = (directory / info.location).resolve()
            if source.parent != directory.resolve():
                raise SystemExit(f"external tensor {tensor.name!r} points outside the export directory")
            sources.add(source)
            out.write(b"\0" * ((-out.tell()) % 4096))  # page-align like onnx.save_model does
            offset = out.tell()
            with source.open("rb") as src:
                src.seek(info.offset or 0)
                remaining = info.length if info.length else None
                while remaining is None or remaining > 0:
                    block = src.read(1 << 20 if remaining is None else min(1 << 20, remaining))
                    if not block:
                        break
                    out.write(block)
                    if remaining is not None:
                        remaining -= len(block)
                if remaining:
                    raise SystemExit(f"external tensor {tensor.name!r} is truncated")
            del tensor.external_data[:]
            for key, value in (("location", data_name), ("offset", str(offset)),
                               ("length", str(out.tell() - offset))):
                entry = tensor.external_data.add()
                entry.key, entry.value = key, value
            tensor.data_location = onnx.TensorProto.EXTERNAL
    if not sources:  # small model: the exporter embedded the weights in the graph
        staging.unlink()
        return
    for source in sources:
        source.unlink()
    staging.rename(directory / data_name)
    onnx.save_model(proto, str(graph_path))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--opset", type=int, default=18)
    args = parser.parse_args()

    import numpy as np
    import onnx
    import torch
    import transformers
    import sentence_transformers
    from sentence_transformers import SentenceTransformer

    profile = get_profile(args.profile)
    source_manifest_file = manifest_path(profile)
    if source_manifest_file is None:
        raise SystemExit(f"Profile {profile.key} has no committed manifest; refusing to export unverified weights.")
    source_manifest = load_manifest(source_manifest_file)
    snapshot = resolve_snapshot(profile.model, revision=profile.revision, allow_remote=False, manifest=source_manifest)
    print("verifying source snapshot (full SHA-256)...", flush=True)
    verify_snapshot_integrity(snapshot, source_manifest, "full")

    out_dir = Path(args.out) / f"{profile.key}@{profile.revision}"
    tmp_dir = out_dir.with_name(out_dir.name + ".partial")
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True)

    torch.manual_seed(0)
    model = SentenceTransformer(str(snapshot), device="cpu", local_files_only=True)
    model.max_seq_length = profile.max_length
    model.eval()
    transformer = model[0].auto_model.eval().float()

    class Wrapper(torch.nn.Module):
        def __init__(self, inner):
            super().__init__()
            self.inner = inner

        def forward(self, input_ids, attention_mask):
            return self.inner(input_ids=input_ids, attention_mask=attention_mask).last_hidden_state

    tokenizer = model.tokenizer
    pad_token = tokenizer.pad_token
    # Reference vectors come from the PyTorch model *before* export so it can be freed before the ONNX
    # session is created (peak memory stays near one copy of the weights plus the exporter's working set).
    ref = model.encode(SMOKE_TEXTS, batch_size=8, convert_to_numpy=True, normalize_embeddings=True)
    sample = tokenizer(SMOKE_TEXTS[:2], padding=True, return_tensors="pt")
    started = time.time()
    with torch.inference_mode():
        torch.onnx.export(
            Wrapper(transformer), (sample["input_ids"], sample["attention_mask"]), str(tmp_dir / "model.onnx"),
            input_names=["input_ids", "attention_mask"], output_names=["last_hidden_state"],
            dynamic_axes={"input_ids": {0: "batch", 1: "sequence"}, "attention_mask": {0: "batch", 1: "sequence"},
                          "last_hidden_state": {0: "batch", 1: "sequence"}},
            opset_version=args.opset, do_constant_folding=True, dynamo=False, external_data=True,
        )
    print(f"exported in {time.time() - started:.1f}s", flush=True)
    del model, transformer, tokenizer, sample
    gc.collect()
    # One data file next to the graph (deterministic layout), streamed rather than re-loaded.
    consolidate_external_data(tmp_dir)
    onnx.checker.check_model(str(tmp_dir / "model.onnx"))

    for name in TOKENIZER_FILES:
        shutil.copyfile(Path(snapshot) / name, tmp_dir / name)

    files = {}
    for path in sorted(tmp_dir.iterdir()):
        files[path.name] = {"size": path.stat().st_size, "sha256": _sha256(path)}
    manifest = {
        "schema": 1, "kind": "onnx_export", "profile": profile.key, "model": profile.model,
        "revision": profile.revision, "source_manifest": source_manifest_file.name,
        "source_manifest_sha256": manifest_sha256(source_manifest_file),
        "pooling": profile.pooling, "normalization": profile.normalization, "dimensions": profile.dimensions,
        "max_length": profile.max_length, "precision": "fp32", "opset": args.opset,
        "model_file": "model.onnx", "output_name": "last_hidden_state", "pad_token": pad_token,
        "exporter": {"torch": torch.__version__, "transformers": transformers.__version__,
                     "sentence_transformers": sentence_transformers.__version__, "onnx": onnx.__version__,
                     "method": "torch.onnx.export(dynamo=False)"},
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": files,
    }
    (tmp_dir / "onnx_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    # Parity smoke test through the production runtime class.
    from backend.app.services.embedding_runtime import OnnxSentenceEncoder
    encoder = OnnxSentenceEncoder(tmp_dir, profile, threads=0, integrity_mode="standard")
    got = encoder.encode(SMOKE_TEXTS, batch_size=8, normalize_embeddings=True)
    cos = (ref * got).sum(axis=1)
    print(f"parity cosine min={cos.min():.6f} mean={cos.mean():.6f}", flush=True)
    if float(cos.min()) < 0.9999:
        raise SystemExit("ONNX export failed the parity smoke test (cosine < 0.9999); artefact not published.")

    if out_dir.exists():
        shutil.rmtree(out_dir)
    tmp_dir.rename(out_dir)
    print(f"wrote {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
