"""Dynamic INT8 quantization (weights int8, activations quantized at run time) of the pinned official ONNX exports."""
import hashlib, sys, time
from pathlib import Path
from onnxruntime.quantization import QuantType, quantize_dynamic

MODELS = Path(__file__).resolve().parent.parent / "models"
JOBS = {
    "small": (MODELS / "bge-small-onnx/onnx/model.onnx", MODELS / "bge-small-int8/model.onnx"),
    "m3": (MODELS / "bge-m3-onnx/onnx/model.onnx", MODELS / "bge-m3-int8/model.onnx"),
}
for key in sys.argv[1:]:
    src, dst = JOBS[key]
    dst.parent.mkdir(parents=True, exist_ok=True)
    t = time.perf_counter()
    # MatMul only: the transformer's linear layers carry ~all compute. Embedding lookups (Gather) and LayerNorm
    # stay FP32, which keeps the quantization error small; per-channel scales further reduce it.
    quantize_dynamic(str(src), str(dst), weight_type=QuantType.QInt8, per_channel=True,
                     op_types_to_quantize=["MatMul"], use_external_data_format=(key == "m3"))
    size = sum(p.stat().st_size for p in dst.parent.iterdir())
    sha = hashlib.sha256(b"".join(p.read_bytes()[:1<<20] for p in sorted(dst.parent.iterdir()))).hexdigest()[:16]
    print(f"{key}: {time.perf_counter()-t:.0f}s -> {dst} {size/2**20:.0f} MB sha256:{sha}", flush=True)
