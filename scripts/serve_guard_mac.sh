#!/usr/bin/env bash
set -euo pipefail

# macOS Apple Silicon 一键启动 MediGuard-Mini 4-bit 本地服务（Metal 加速，OpenAI 兼容 :8001/v1）
MODEL_REPO="${GUARD_MODEL:-ShaddockNH3/mediguard-mini-4b-grpo}"
PORT="${GUARD_PORT:-8001}"
HOST="${GUARD_HOST:-0.0.0.0}"
Q_BITS="${GUARD_Q_BITS:-4}"
CACHE_ROOT="${HOME}/.cache/mediguard"
SAFE_NAME="$(echo "${MODEL_REPO}" | tr '/' '__')"
MLX_DIR="${CACHE_ROOT}/${SAFE_NAME}-${Q_BITS}bit"

if ! command -v uv >/dev/null 2>&1; then
  echo "缺少 uv，请先安装：brew install uv" >&2
  exit 1
fi

if ! command -v mlx_lm.server >/dev/null 2>&1; then
  echo "正在通过 uv 安装 mlx-lm..."
  uv tool install mlx-lm
fi

if [ ! -f "${MLX_DIR}/config.json" ]; then
  mkdir -p "${CACHE_ROOT}"
  STAGE_DIR="${CACHE_ROOT}/_stage_${SAFE_NAME}"
  echo "首次运行：下载并量化 ${MODEL_REPO} (${Q_BITS}-bit MLX) -> ${MLX_DIR}"
  uv tool run --from mlx-lm python3 - "${MODEL_REPO}" "${STAGE_DIR}" <<'PY'
import json, shutil, sys
from pathlib import Path
from huggingface_hub import snapshot_download

repo, stage = sys.argv[1], Path(sys.argv[2])
snap = Path(snapshot_download(repo))
if stage.exists():
    shutil.rmtree(stage)
stage.mkdir(parents=True, exist_ok=True)
for item in snap.iterdir():
    if item.name == "config.json":
        cfg = json.loads(item.read_text(encoding="utf-8"))
        # mlx-lm 0.32 识别 qwen3_5 而非纯文本导出标记 qwen3_5_text
        if cfg.get("model_type") == "qwen3_5_text":
            cfg["model_type"] = "qwen3_5"
        (stage / "config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    else:
        (stage / item.name).symlink_to(item.resolve())
PY
  mlx_lm.convert --hf-path "${STAGE_DIR}" --mlx-path "${MLX_DIR}" -q --q-bits "${Q_BITS}"
  rm -rf "${STAGE_DIR}"
fi

echo "启动 MLX 4-bit 服务：http://127.0.0.1:${PORT}/v1"
echo "Docker 后台「模型网关 -> 前置守卫」填写："
echo "  接口地址: http://host.docker.internal:${PORT}/v1"
echo "  模型名称: ${MLX_DIR}"
exec mlx_lm.server --model "${MLX_DIR}" --host "${HOST}" --port "${PORT}"
