#!/usr/bin/env bash
set -euo pipefail

# Export intfloat/multilingual-e5-small to ONNX and int8-quantize using Optimum.
# Output goes into models/ (gitignored).
#
# Full Optimum export path (requires optimum[onnxruntime], transformers, torch):
#   optimum-cli export onnx --model intfloat/multilingual-e5-small --task feature-extraction models/multilingual-e5-small-fp32
#   optimum-cli onnxruntime quantize --onnx_model models/multilingual-e5-small-fp32 --avx2 -o models/multilingual-e5-small-int8
#
# Lightweight path (uses pre-exported ONNX from Hugging Face + onnxruntime dynamic int8 quantization):
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

python "$ROOT_DIR/scripts/export_models.py" --mode download-onnx
