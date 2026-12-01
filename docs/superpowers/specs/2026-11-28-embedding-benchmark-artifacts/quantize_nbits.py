"""Blockwise 8-bit weight quantization (MatMulNBits) of the pinned official bge-m3 ONNX export."""
import sys, time
from pathlib import Path
import onnx
from onnxruntime.quantization.matmul_nbits_quantizer import DefaultWeightOnlyQuantConfig, MatMulNBitsQuantizer

MODELS = Path(__file__).resolve().parent.parent / "models"
SRC = MODELS / "bge-m3-onnx/onnx/model.onnx"
name, block, acc = sys.argv[1], int(sys.argv[2]), (None if sys.argv[3] == "none" else int(sys.argv[3]))
dst = MODELS / name / "model.onnx"
dst.parent.mkdir(parents=True, exist_ok=True)
t = time.perf_counter()
cfg = DefaultWeightOnlyQuantConfig(block_size=block, is_symmetric=True, accuracy_level=acc, bits=8)
q = MatMulNBitsQuantizer(onnx.load(str(SRC)), bits=8, block_size=block, is_symmetric=True, accuracy_level=acc,
                         algo_config=cfg)
q.process()
q.model.save_model_to_file(str(dst), use_external_data_format=True)
size = sum(p.stat().st_size for p in dst.parent.iterdir())
print(f"{name}: block={block} accuracy_level={acc} {time.perf_counter()-t:.0f}s {size/2**20:.0f} MB", flush=True)
