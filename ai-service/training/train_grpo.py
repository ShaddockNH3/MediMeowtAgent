"""MediGuard-Mini Stage 2: GRPO 训练脚本（直接复用 eval/guard_scorer.py 的确定性 Reward）。

特点：
- 与离线评测 100% 共享同一 Reward 函数，消除训练/评测口径偏差。
- target_modules="auto" 自动兼容 Qwen3.5 混合架构与 Qwen3/Qwen2.5。
- 默认读取均衡难例池 grpo_prompts.jsonl（615 条）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

AI_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = AI_ROOT.parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

from app.tools.guard import GuardDecision  # noqa: E402
from eval.guard_scorer import compute_grpo_reward  # noqa: E402
from training.train_sft import resolve_lora_target_modules  # noqa: E402


def load_prompts(path: Path, limit: int = 0) -> list[dict[str, Any]]:
    rows = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return rows[:limit] if limit > 0 else rows


def guard_reward_func(completions: list[Any], gold: list[dict[str, Any]], **kwargs: Any) -> list[float]:
    """与离线评测 100% 一致的确定性 Reward 函数。"""
    rewards: list[float] = []
    for comp, g in zip(completions, gold, strict=True):
        if isinstance(comp, list) and comp:
            raw_text = str(comp[-1].get("content") or "")
        else:
            raw_text = str(comp or "")
        rewards.append(compute_grpo_reward(raw_text, g).total)
    return rewards


def _render_prompt(tokenizer: Any, messages: list[dict[str, str]], *, disable_thinking: bool = True) -> str:
    kwargs: dict[str, Any] = {"tokenize": False, "add_generation_prompt": True}
    if disable_thinking:
        kwargs["enable_thinking"] = False
    try:
        return str(tokenizer.apply_chat_template(messages, **kwargs))
    except TypeError:
        kwargs.pop("enable_thinking", None)
        return str(tokenizer.apply_chat_template(messages, **kwargs))


def main() -> None:
    parser = argparse.ArgumentParser(description="MediGuard-Mini GRPO 训练脚本（复用 guard_scorer）")
    parser.add_argument("--model-path", type=str, default="", help="Stage 1 合并后的 SFT 模型目录或 HF 仓库")
    parser.add_argument("--prompts-file", type=Path, default=REPO_ROOT / "data" / "guard" / "grpo_prompts.jsonl")
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "outputs" / "mediguard_grpo")
    parser.add_argument("--max-samples", type=int, default=0)
    parser.add_argument("--max-steps", type=int, default=200)
    parser.add_argument("--num-generations", type=int, default=4)
    parser.add_argument("--max-completion-length", type=int, default=256)
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--grad-accum", type=int, default=8)
    parser.add_argument("--lr", type=float, default=1e-5)
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lora-alpha", type=int, default=32)
    parser.add_argument("--target-modules", type=str, default="auto")
    parser.add_argument("--no-4bit", action="store_true", help="显存富裕时（如 L4 跑 2B）改用原生 bf16 LoRA 提速")
    parser.add_argument("--disable-thinking", action="store_true", default=True)
    parser.add_argument("--seed", type=int, default=20261224)
    parser.add_argument("--dry-run", action="store_true", help="仅校验 GRPO 数据集与 Reward 满分自检")
    args = parser.parse_args()

    rows = load_prompts(args.prompts_file, limit=args.max_samples)
    bad = 0
    for r in rows:
        g = r["gold"]
        ideal = GuardDecision(
            triage_level=str(g["expect_triage"]).upper(),  # type: ignore[arg-type]
            suggested_department=str(g["expect_suggested"]),
            department_match=bool(g["expect_dept_match"]),
        ).model_dump_json()
        score = guard_reward_func([ideal], [g])[0]
        if score != 2.5:
            bad += 1
            print(f"[BAD GRPO GOLD] id={r.get('id')} score={score}")
    if bad:
        raise RuntimeError(f"GRPO 提示池校验失败：{bad}/{len(rows)} 条理想输出未达到 2.5")

    print(
        json.dumps(
            {
                "mode": "dry_run" if args.dry_run else "train",
                "prompt_count": len(rows),
                "by_triage": dict(Counter(r["gold"]["expect_triage"] for r in rows)),
                "target_modules": args.target_modules,
                "all_ideal_reward_2_5": True,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if args.dry_run:
        return

    if not args.model_path:
        parser.error("正式训练必须传入 --model-path（Stage 1 合并后的 SFT 权重）")

    import torch
    from datasets import Dataset
    from peft import LoraConfig
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    from trl import GRPOConfig, GRPOTrainer

    tokenizer = AutoTokenizer.from_pretrained(args.model_path, trust_remote_code=True)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    use_bf16 = torch.cuda.is_available() and torch.cuda.is_bf16_supported()
    compute_dtype = torch.bfloat16 if use_bf16 else torch.float16
    load_kwargs: dict[str, Any] = {"device_map": "auto", "trust_remote_code": True}
    if not args.no_4bit:
        load_kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=compute_dtype,
        )
    else:
        load_kwargs["torch_dtype"] = compute_dtype
    model = AutoModelForCausalLM.from_pretrained(args.model_path, **load_kwargs)
    target_modules = resolve_lora_target_modules(model, args.target_modules)
    print(f"LoRA target_modules ({len(target_modules)}): {target_modules}")

    ds = Dataset.from_list(
        [
            {
                "prompt": _render_prompt(tokenizer, r["prompt"], disable_thinking=args.disable_thinking),
                "gold": r["gold"],
            }
            for r in rows
        ]
    )

    peft_cfg = LoraConfig(
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=target_modules,
    )

    import inspect

    grpo_params = inspect.signature(GRPOConfig.__init__).parameters
    grpo_kwargs: dict[str, Any] = {
        "output_dir": str(args.output_dir),
        "max_steps": args.max_steps,
        "per_device_train_batch_size": args.batch_size,
        "gradient_accumulation_steps": args.grad_accum,
        "learning_rate": args.lr,
        "num_generations": args.num_generations,
        "max_completion_length": args.max_completion_length,
        "logging_steps": 10,
        "save_steps": 50,
        "save_total_limit": 2,
        "bf16": use_bf16,
        "fp16": not use_bf16,
        "gradient_checkpointing": True,
        "optim": "paged_adamw_8bit",
        "seed": args.seed,
        "report_to": "none",
    }
    if "gradient_checkpointing_kwargs" in grpo_params:
        grpo_kwargs["gradient_checkpointing_kwargs"] = {"use_reentrant": False}
    grpo_cfg = GRPOConfig(**{k: v for k, v in grpo_kwargs.items() if k in grpo_params})

    trainer = GRPOTrainer(
        model=model,
        reward_funcs=guard_reward_func,
        args=grpo_cfg,
        train_dataset=ds,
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
    meta = {
        "model_path": args.model_path,
        "prompt_count": len(rows),
        "max_steps": args.max_steps,
        "target_modules": target_modules,
        "elapsed_s": round(elapsed_s, 1),
        "peak_vram_gb": round(peak_gb, 2),
        "adapter_dir": str(adapter_dir),
    }
    (args.output_dir / "train_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
