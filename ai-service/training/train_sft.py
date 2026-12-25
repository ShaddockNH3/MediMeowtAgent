"""MediGuard-Mini Stage 1: QLoRA SFT 训练脚本（面向 Colab / Linux GPU）。

特点：
- 默认目标模型 Qwen/Qwen3.5-4B，兼容 Qwen3-4B / Qwen2.5-3B-Instruct 兜底。
- target_modules="auto" 自动识别线性层，兼容 Qwen3.5 混合架构（Gated DeltaNet）。
- 强制关闭 thinking 渲染，输出严格单 JSON 对象。
- 支持 --max-samples 200 烟雾测试（打印显存峰值与步速估算）与 --dry-run 本地干跑。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

AI_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = AI_ROOT.parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

from app.tools.guard import parse_guard_decision  # noqa: E402

_DEFAULT_EXCLUDED_LINEAR_NAMES = {"lm_head", "embed_tokens", "norm", "input_layernorm", "post_attention_layernorm"}
_STANDARD_QWEN_TARGETS = ("q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj")


def resolve_lora_target_modules(model: Any, spec: str) -> list[str]:
    """发现适合 LoRA 的线性投影层名（兼容 Qwen3.5 混合架构与标准 Transformer，避开异常小层/视觉塔）。"""
    cleaned = (spec or "auto").strip()
    if cleaned.lower() != "auto":
        return [x.strip() for x in cleaned.split(",") if x.strip()]

    import torch.nn as nn

    found: set[str] = set()
    for name, module in model.named_modules():
        leaf = name.split(".")[-1]
        if leaf in _DEFAULT_EXCLUDED_LINEAR_NAMES:
            continue
        if any(skip in name for skip in ("visual.", "vision_tower.", "audio.", "multi_modal_projector.", "mtp.")):
            continue
        if isinstance(module, nn.Linear) or module.__class__.__name__.startswith(("Linear4bit", "Linear8bit")):
            # 优先收集标准注意力/MLP 投影 + Qwen3.5 常见 DeltaNet 线性投影，排除输出极小的 gate 标量层（如 in_proj_a/b）
            out_f = getattr(module, "out_features", 0)
            if leaf in _STANDARD_QWEN_TARGETS or (leaf in {"in_proj_qkv", "in_proj_z", "out_proj"} and out_f >= 64):
                found.add(leaf)
    if not found:
        return list(_STANDARD_QWEN_TARGETS)
    return sorted(found)


def load_jsonl(path: Path, limit: int = 0) -> list[dict[str, Any]]:
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return rows[:limit] if limit > 0 else rows


def validate_sft_rows(rows: list[dict[str, Any]]) -> None:
    bad = 0
    for r in rows:
        msgs = r.get("messages") or []
        if len(msgs) != 3 or [m.get("role") for m in msgs] != ["system", "user", "assistant"]:
            bad += 1
            continue
        dec, err = parse_guard_decision(str(msgs[2].get("content") or ""))
        if dec is None:
            bad += 1
            print(f"[BAD SFT ROW] id={r.get('id')} err={err}")
    if bad:
        raise RuntimeError(f"SFT 数据校验失败：{bad}/{len(rows)} 条不合格")


def render_chat_text(tokenizer: Any, messages: list[dict[str, str]], *, disable_thinking: bool = True) -> str:
    kwargs: dict[str, Any] = {"tokenize": False, "add_generation_prompt": False}
    if disable_thinking:
        kwargs["enable_thinking"] = False
    try:
        return str(tokenizer.apply_chat_template(messages, **kwargs))
    except TypeError:
        kwargs.pop("enable_thinking", None)
        return str(tokenizer.apply_chat_template(messages, **kwargs))


def _load_causal_lm(base_model: str, bnb_cfg: Any | None, dtype: Any) -> Any:
    from transformers import AutoModelForCausalLM

    kwargs: dict[str, Any] = {"device_map": "auto", "trust_remote_code": True}
    if bnb_cfg is not None:
        kwargs["quantization_config"] = bnb_cfg
    else:
        import inspect
        sig = inspect.signature(AutoModelForCausalLM.from_pretrained).parameters
        kwargs["dtype" if "dtype" in sig else "torch_dtype"] = dtype
    try:
        return AutoModelForCausalLM.from_pretrained(base_model, **kwargs)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"无法用 AutoModelForCausalLM 加载 {base_model}：{type(exc).__name__}: {exc}\n"
            "若为 Qwen3.5 算子/封装兼容问题，请升级 transformers 或改用 --base-model Qwen/Qwen3-4B / Qwen/Qwen2.5-3B-Instruct。"
        ) from exc


def main() -> None:
    parser = argparse.ArgumentParser(description="MediGuard-Mini QLoRA SFT 训练脚本")
    parser.add_argument("--base-model", type=str, default="Qwen/Qwen3.5-4B")
    parser.add_argument("--train-file", type=Path, default=REPO_ROOT / "data" / "guard" / "train.jsonl")
    parser.add_argument("--val-file", type=Path, default=REPO_ROOT / "data" / "guard" / "val.jsonl")
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "outputs" / "mediguard_sft")
    parser.add_argument("--max-samples", type=int, default=0, help=">0 时仅取前 N 条做烟雾测试")
    parser.add_argument("--max-seq-length", type=int, default=1536)
    parser.add_argument("--epochs", type=float, default=3.0)
    parser.add_argument("--lr", type=float, default=2e-4)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--grad-accum", type=int, default=4)
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lora-alpha", type=int, default=32)
    parser.add_argument("--lora-dropout", type=float, default=0.05)
    parser.add_argument("--target-modules", type=str, default="auto", help="auto 自动探测或逗号分隔层名")
    parser.add_argument("--no-4bit", action="store_true", help="显存富裕时（如 L4 跑 2B）改用原生 bf16 LoRA，消除 4-bit 反量化开销")
    parser.add_argument("--no-grad-ckpt", action="store_true", help="显存富裕时（如 L4 跑 2B）关闭 gradient checkpointing 提速")
    parser.add_argument("--seed", type=int, default=20261224)
    parser.add_argument("--disable-thinking", action="store_true", default=True)
    parser.add_argument("--dry-run", action="store_true", help="仅校验数据契约，不加载模型权重")
    args = parser.parse_args()

    train_rows = load_jsonl(args.train_file, limit=args.max_samples)
    val_rows = load_jsonl(args.val_file, limit=min(64, args.max_samples) if args.max_samples > 0 else 0)
    validate_sft_rows(train_rows)
    validate_sft_rows(val_rows)

    print(
        json.dumps(
            {
                "mode": "dry_run" if args.dry_run else "train",
                "base_model": args.base_model,
                "train_count": len(train_rows),
                "val_count": len(val_rows),
                "target_modules": args.target_modules,
                "output_dir": str(args.output_dir),
                "schema_ok": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if args.dry_run:
        return

    import torch
    from datasets import Dataset
    from peft import LoraConfig, prepare_model_for_kbit_training
    from transformers import AutoTokenizer, BitsAndBytesConfig
    from trl import SFTConfig, SFTTrainer

    tokenizer = AutoTokenizer.from_pretrained(args.base_model, trust_remote_code=True)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    use_bf16 = torch.cuda.is_available() and torch.cuda.is_bf16_supported()
    compute_dtype = torch.bfloat16 if use_bf16 else torch.float16
    bnb_cfg = None
    if not args.no_4bit:
        bnb_cfg = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=compute_dtype,
        )
    model = _load_causal_lm(args.base_model, bnb_cfg, compute_dtype)
    if bnb_cfg is not None:
        model = prepare_model_for_kbit_training(model)
    elif not args.no_grad_ckpt and hasattr(model, "gradient_checkpointing_enable"):
        model.gradient_checkpointing_enable()
        if hasattr(model, "enable_input_require_grads"):
            model.enable_input_require_grads()

    target_modules = resolve_lora_target_modules(model, args.target_modules)
    print(f"Model class: {model.__class__.__name__}")
    print(f"LoRA target_modules ({len(target_modules)}): {target_modules}")

    peft_cfg = LoraConfig(
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=args.lora_dropout,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=target_modules,
    )

    train_ds = Dataset.from_list(
        [{"text": render_chat_text(tokenizer, r["messages"], disable_thinking=args.disable_thinking)} for r in train_rows]
    )
    val_ds = Dataset.from_list(
        [{"text": render_chat_text(tokenizer, r["messages"], disable_thinking=args.disable_thinking)} for r in val_rows]
    )

    import inspect

    sft_params = inspect.signature(SFTConfig.__init__).parameters
    cfg_kwargs: dict[str, Any] = {
        "output_dir": str(args.output_dir),
        "num_train_epochs": args.epochs,
        "per_device_train_batch_size": args.batch_size,
        "per_device_eval_batch_size": max(1, min(args.batch_size, 2)),
        "gradient_accumulation_steps": args.grad_accum,
        "learning_rate": args.lr,
        "lr_scheduler_type": "cosine",
        "logging_steps": 10,
        "save_strategy": "epoch",
        "save_total_limit": 2,
        "load_best_model_at_end": True,
        "metric_for_best_model": "eval_loss",
        "bf16": use_bf16,
        "fp16": not use_bf16,
        "gradient_checkpointing": not args.no_grad_ckpt,
        "optim": "adamw_torch_fused" if args.no_4bit else "paged_adamw_8bit",
        "dataset_text_field": "text",
        "seed": args.seed,
        "report_to": "none",
    }
    if "warmup_ratio" in sft_params:
        cfg_kwargs["warmup_ratio"] = 0.05
    elif "warmup_steps" in sft_params:
        cfg_kwargs["warmup_steps"] = max(2, int(len(train_rows) * args.epochs / max(1, args.batch_size * args.grad_accum) * 0.05))
    if "eval_strategy" in sft_params:
        cfg_kwargs["eval_strategy"] = "epoch"
    elif "evaluation_strategy" in sft_params:
        cfg_kwargs["evaluation_strategy"] = "epoch"
    if "max_length" in sft_params:
        cfg_kwargs["max_length"] = args.max_seq_length
    elif "max_seq_length" in sft_params:
        cfg_kwargs["max_seq_length"] = args.max_seq_length
    if not args.no_grad_ckpt and "gradient_checkpointing_kwargs" in sft_params:
        cfg_kwargs["gradient_checkpointing_kwargs"] = {"use_reentrant": False}

    sft_cfg = SFTConfig(**cfg_kwargs)
    print("SFTConfig active keys:", sorted(cfg_kwargs.keys()))

    trainer = SFTTrainer(
        model=model,
        args=sft_cfg,
        train_dataset=train_ds,
        eval_dataset=val_ds,
        peft_config=peft_cfg,
        processing_class=tokenizer,
    )
    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    trainer.train()
    elapsed_s = time.perf_counter() - t0
    peak_gb = (torch.cuda.max_memory_allocated() / (1024**3)) if torch.cuda.is_available() else 0.0

    args.output_dir.mkdir(parents=True, exist_ok=True)
    adapter_dir = args.output_dir / "best_adapter"
    trainer.save_model(str(adapter_dir))
    tokenizer.save_pretrained(str(adapter_dir))

    steady_step_s = 0.0
    if trainer.state.total_flos and trainer.state.global_step > 1:
        # 用稳态步速（粗估剔除首步编译）便于准确预测耗时
        steady_step_s = round(elapsed_s / max(1, trainer.state.global_step), 2)
    meta = {
        "base_model": args.base_model,
        "train_count": len(train_rows),
        "val_count": len(val_rows),
        "epochs": args.epochs,
        "batch_size": args.batch_size,
        "grad_accum": args.grad_accum,
        "grad_ckpt": not args.no_grad_ckpt,
        "target_modules": target_modules,
        "elapsed_s": round(elapsed_s, 1),
        "global_steps": trainer.state.global_step,
        "avg_step_s": steady_step_s,
        "peak_vram_gb": round(peak_gb, 2),
        "adapter_dir": str(adapter_dir),
    }
    (args.output_dir / "train_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
