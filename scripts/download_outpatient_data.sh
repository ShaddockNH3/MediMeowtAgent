#!/usr/bin/env bash
# 下载真实公开中文门诊与多模态评测数据集到 data/（该目录已在 .gitignore 中排除，不提交大文件）
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DATA_DIR="${ROOT_DIR}/data"
mkdir -p "${DATA_DIR}/meddg" "${DATA_DIR}/scin"

echo "=== 1. MedDG（消化内科真实问诊，17,864 条，含 5 类实体标注）==="
echo "仓库地址：https://github.com/lwgkzl/MedDG"
if [ ! -d "${DATA_DIR}/meddg/.git" ]; then
  git clone --depth 1 https://github.com/lwgkzl/MedDG.git "${DATA_DIR}/meddg" || \
    echo "[提示] 网络受限时请手动下载数据集并放入 ${DATA_DIR}/meddg/"
else
  echo "已存在：${DATA_DIR}/meddg"
fi

echo ""
echo "=== 2. Google SCIN（消费级手机实拍患处照，10,000+ 张）==="
echo "公开说明：https://github.com/google-research/scin"
echo "Hugging Face 镜像：https://huggingface.co/datasets/google/scin"
echo "建议按需抽取 40 张样例（含近景/远景 + 低质拒识对照）存入 ${DATA_DIR}/scin/。"

echo ""
echo "=== 3. MedDialog-CN / ReMeDi / RJUA-QA 参考链接 ==="
echo "- MedDialog-CN（29 一级科 / 172 二级科）: https://github.com/UCSD-AI4H/Medical-Dialogue-System"
echo "- ReMeDi（40 临床域 + 精标槽位）: https://github.com/yanguojun123/Medical-Dialogue"
echo "- RJUA-QA（仁济医院泌尿外科）: https://github.com/alipay/RJU_Ant_QA"
echo "- IMCS-21（已在仓库）: ./scripts/download_imcs21.sh"
