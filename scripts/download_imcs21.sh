#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="$ROOT_DIR/data/imcs21"
mkdir -p "$OUT_DIR"

echo "Downloading IMCS-21 dev set from Hugging Face (Aunderline/IMCS-NER)..."
curl -fsSL "https://huggingface.co/datasets/Aunderline/IMCS-NER/resolve/main/IMCS_dev.json" -o "$OUT_DIR/IMCS_dev.json"
echo "Downloading IMCS-V2-MRG 100-case dev subset (wyp/cblue-mrg)..."
curl -fsSL "https://huggingface.co/datasets/wyp/cblue-mrg/resolve/main/IMCS-V2_dev_100_trans.json" -o "$OUT_DIR/IMCS-V2_dev_100_trans.json"
ls -lh "$OUT_DIR"
