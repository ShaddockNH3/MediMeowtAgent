#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

# 仅在本地开发环境未配置 ZHIPU_API_KEY 时尝试从同级 fzu-assistant-new/.env 注入（不写入仓库）
if [ -z "${ZHIPU_API_KEY:-}" ] && [ -f "$ROOT_DIR/ai-service/.env" ]; then
  set -a
  source "$ROOT_DIR/ai-service/.env"
  set +a
fi

trap 'kill 0 2>/dev/null || true' EXIT

echo "[1/3] Starting ai-service (gRPC :50051)..."
(cd "$ROOT_DIR/ai-service" && uv run python -m app.server) &

echo "[2/3] Starting backend (FastAPI :8000)..."
(cd "$ROOT_DIR/backend" && uv run uvicorn app.main:app --host 127.0.0.1 --port 8000) &

echo "[3/3] Starting frontend (Vite :5173)..."
(cd "$ROOT_DIR/frontend" && pnpm dev) &

wait
