# MediGuard-Mini 训练脚手架（Colab / Linux GPU）

本目录提供与 `ai-service` 完全同契约、同 Reward 的微调与合并导出脚本。训练前请先确认已按 [GUARD_PRE_FINETUNE_REMEDIATION.md](../../docs/GUARD_PRE_FINETUNE_REMEDIATION.md) 完成金标人工复核与数据集构建。

## 执行顺序

```bash
# 1. 本地（Mac）零 GPU 干跑校验数据契约
cd ai-service
uv run python training/train_sft.py --dry-run
uv run python training/train_grpo.py --dry-run

# 2. Colab / GPU 烟雾测试（先测显存与耗时，再开全量）
python training/train_sft.py \
  --base-model Qwen/Qwen3.5-4B \
  --max-samples 200 --epochs 1 \
  --output-dir /content/drive/MyDrive/mediguard/sft_smoke

# 3. Stage 1 全量 QLoRA SFT
python training/train_sft.py \
  --base-model Qwen/Qwen3.5-4B \
  --output-dir /content/drive/MyDrive/mediguard/sft_qwen35_4b

# 4. 合并 SFT LoRA 权重
python training/export_merge.py \
  --base-model Qwen/Qwen3.5-4B \
  --adapter-dir /content/drive/MyDrive/mediguard/sft_qwen35_4b/best_adapter \
  --output-dir /content/drive/MyDrive/mediguard/sft_merged

# 5. Stage 2 GRPO（复用 eval/guard_scorer.py 的确定性 Reward）
python training/train_grpo.py \
  --model-path /content/drive/MyDrive/mediguard/sft_merged \
  --max-steps 200 \
  --output-dir /content/drive/MyDrive/mediguard/grpo_qwen35_4b

# 6. 用统一脚本评测 Base / SFT / GRPO（金标 180 + 封存盲测 holdout_blind）
uv run python eval/run_guard_baseline.py \
  --gold ../data/guard/guard_gold_180.jsonl \
  --base-url http://localhost:8001/v1 \
  --model mediguard-mini-4b \
  --disable-thinking \
  --report-name guard_qwen35_4b_sft
```

## Colab 依赖参考

```bash
pip install -U transformers peft trl datasets bitsandbytes accelerate
```

## 注意

- `data/guard/` 已被 `.gitignore` 排除，上传 Colab 时请同时核对 `ai-service/eval/dataset_manifest.snapshot.json` 中的 `sha256`。
- 若 `Qwen/Qwen3.5-4B` 在当前 Colab CUDA / `transformers` 版本上出现兼容问题，可立即改用 `--base-model Qwen/Qwen3-4B` 或 `Qwen/Qwen2.5-3B-Instruct` 兜底。
