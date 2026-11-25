"""Export and int8-quantize intfloat/multilingual-e5-small to ONNX for local CPU inference.

Never commit generated artifacts under models/ (gitignored).

Exact Optimum CLI commands (for full PyTorch -> ONNX -> int8 export):
  pip install "optimum[onnxruntime]" transformers torch
  optimum-cli export onnx --model intfloat/multilingual-e5-small --task feature-extraction models/multilingual-e5-small-fp32
  optimum-cli onnxruntime quantize --onnx_model models/multilingual-e5-small-fp32 --avx2 -o models/multilingual-e5-small-int8

Lightweight ONNX download + ORT int8 dynamic quantization (no PyTorch required):
  python scripts/export_models.py --mode download-onnx
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MODEL_ID = "intfloat/multilingual-e5-small"
DEFAULT_FP32_DIR = BASE_DIR / "models" / "multilingual-e5-small-fp32"
DEFAULT_INT8_DIR = BASE_DIR / "models" / "multilingual-e5-small-int8"


def export_with_optimum(model_id: str, fp32_dir: Path, int8_dir: Path) -> None:
    """Run optimum-cli export + onnxruntime int8 quantization."""
    fp32_dir.mkdir(parents=True, exist_ok=True)
    int8_dir.mkdir(parents=True, exist_ok=True)

    export_cmd = [
        sys.executable,
        "-m",
        "optimum.exporters.onnx",
        "--model",
        model_id,
        "--task",
        "feature-extraction",
        str(fp32_dir),
    ]
    subprocess.run(export_cmd, check=True)

    quant_cmd = [
        "optimum-cli",
        "onnxruntime",
        "quantize",
        "--onnx_model",
        str(fp32_dir),
        "--avx2",
        "-o",
        str(int8_dir),
    ]
    subprocess.run(quant_cmd, check=True)


def download_and_quantize_onnx(model_id: str, fp32_dir: Path, int8_dir: Path) -> Path:
    """Download official ONNX + tokenizer files from Hugging Face and dynamic-quantize to int8."""
    from huggingface_hub import hf_hub_download
    from onnxruntime.quantization import QuantType, quantize_dynamic

    fp32_dir.mkdir(parents=True, exist_ok=True)
    int8_dir.mkdir(parents=True, exist_ok=True)

    files_to_fetch = [
        ("onnx/model.onnx", "model.onnx"),
        ("onnx/tokenizer.json", "tokenizer.json"),
        ("onnx/tokenizer_config.json", "tokenizer_config.json"),
        ("onnx/special_tokens_map.json", "special_tokens_map.json"),
        ("onnx/config.json", "config.json"),
    ]
    for repo_path, local_name in files_to_fetch:
        downloaded = Path(hf_hub_download(repo_id=model_id, filename=repo_path))
        shutil.copy2(downloaded, fp32_dir / local_name)
        if local_name != "model.onnx":
            shutil.copy2(downloaded, int8_dir / local_name)

    fp32_onnx = fp32_dir / "model.onnx"
    int8_onnx = int8_dir / "model_quantized.onnx"
    quantize_dynamic(
        model_input=str(fp32_onnx),
        model_output=str(int8_onnx),
        weight_type=QuantType.QInt8,
    )
    return int8_onnx


def inspect_exported_model(onnx_path: Path) -> None:
    """Inspect and print actual input and output tensor metadata from the ONNX graph."""
    import onnxruntime as ort

    sess = ort.InferenceSession(str(onnx_path), providers=["CPUExecutionProvider"])
    print(f"Inspected ONNX file: {onnx_path} ({onnx_path.stat().st_size / (1024 * 1024):.2f} MB)")
    print("Inputs:")
    for inp in sess.get_inputs():
        print(f"  - {inp.name}: shape={inp.shape}, type={inp.type}")
    print("Outputs:")
    for out in sess.get_outputs():
        print(f"  - {out.name}: shape={out.shape}, type={out.type}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Export and quantize multilingual-e5-small to ONNX int8")
    parser.add_argument("--model-id", default=DEFAULT_MODEL_ID)
    parser.add_argument("--fp32-dir", type=Path, default=DEFAULT_FP32_DIR)
    parser.add_argument("--int8-dir", type=Path, default=DEFAULT_INT8_DIR)
    parser.add_argument("--mode", choices=("download-onnx", "optimum"), default="download-onnx")
    args = parser.parse_args()

    if args.mode == "optimum":
        export_with_optimum(args.model_id, args.fp32_dir, args.int8_dir)
        target = next(args.int8_dir.glob("*.onnx"))
    else:
        target = download_and_quantize_onnx(args.model_id, args.fp32_dir, args.int8_dir)

    inspect_exported_model(args.fp32_dir / "model.onnx")
    inspect_exported_model(target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
