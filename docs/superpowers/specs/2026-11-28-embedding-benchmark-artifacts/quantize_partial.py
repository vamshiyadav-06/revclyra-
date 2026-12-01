"""Dynamic INT8 on a chosen subset of weight MatMuls (others stay FP32)."""
import sys, time
from pathlib import Path
import onnx
from onnxruntime.quantization import QuantType, quantize_dynamic

MODELS = Path(__file__).resolve().parent.parent / "models"
SRC = MODELS / "bge-m3-onnx/onnx/model.onnx"
SETS = {
    # P1: everything except the FFN down-projection (post-GELU inputs carry activation outliers)
    "bge-m3-int8-p1": ("attention/self/query/", "attention/self/key/", "attention/self/value/",
                       "attention/output/dense/", "intermediate/dense/"),
    # P2: attention Q/K/V + FFN up-projection only
    "bge-m3-int8-p2": ("attention/self/query/", "attention/self/key/", "attention/self/value/", "intermediate/dense/"),
}
name = sys.argv[1]
m = onnx.load(str(SRC), load_external_data=False)
inits = {i.name for i in m.graph.initializer}
nodes = [n.name for n in m.graph.node if n.op_type == "MatMul" and n.input[1] in inits
         and any(f"/{p}" in n.name or p in n.name for p in SETS[name])
         and "/output/dense/" not in n.name.replace("attention/output/dense/", "")]
dst = MODELS / name / "model.onnx"; dst.parent.mkdir(parents=True, exist_ok=True)
t = time.perf_counter()
quantize_dynamic(str(SRC), str(dst), weight_type=QuantType.QInt8, per_channel=True, op_types_to_quantize=["MatMul"],
                 nodes_to_quantize=nodes, use_external_data_format=True)
print(f"{name}: quantized {len(nodes)} of 144 weight MatMuls in {time.perf_counter()-t:.0f}s", flush=True)
