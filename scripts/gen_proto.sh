#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PROTO_DIR="$ROOT_DIR/proto"

generate_for() {
  local target_dir="$1"
  local python_bin="$2"
  mkdir -p "$target_dir"
  "$python_bin" -m grpc_tools.protoc \
    -I"$PROTO_DIR" \
    --python_out="$target_dir" \
    --grpc_python_out="$target_dir" \
    "$PROTO_DIR/medical_ai.proto"
  touch "$target_dir/__init__.py"
  # 修复生成文件中顶层 import 以便作为包导入
  "$python_bin" - "$target_dir/medical_ai_pb2_grpc.py" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
txt = p.read_text(encoding="utf-8")
txt = txt.replace(
    "import medical_ai_pb2 as medical__ai__pb2",
    "from . import medical_ai_pb2 as medical__ai__pb2",
)
p.write_text(txt, encoding="utf-8")
PY
}

echo "Generating gRPC stubs for ai-service..."
generate_for "$ROOT_DIR/ai-service/app/grpc_gen" "$ROOT_DIR/ai-service/.venv/bin/python"
echo "Generating gRPC stubs for backend..."
generate_for "$ROOT_DIR/backend/app/grpc_gen" "$ROOT_DIR/backend/.venv/bin/python"
echo "Done."
