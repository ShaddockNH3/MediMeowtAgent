"""在 Colab / GPU 上直接用 Transformers 批量评测 Base / SFT / GRPO 模型（无需先启动 vLLM）。

示例：
  python training/eval_hf.py --model Qwen/Qwen3.5-4B --load-in-4bit \
    --gold ../data/guard/guard_gold_180.jsonl --out-prefix outputs/eval_base_gold180

  python training/eval_hf.py --model Qwen/Qwen3.5-4B --adapter-dir outputs/sft/best_adapter --load-in-4bit \
    --gold ../data/guard/holdout_blind.jsonl --out-prefix outputs/eval_sft_holdout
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

from app.tools.guard import build_guard_messages  # noqa: E402
from app.tools.skills_loader import SkillRegistry  # noqa: E402
from eval.guard_scorer import compute_grpo_reward, evaluate_predictions  # noqa: E402


def _render_eval_prompt(tokenizer: Any, messages: list[dict[str, str]], *, disable_thinking: bool) -> str:
    kwargs: dict[str, Any] = {"tokenize": False, "add_generation_prompt": True}
    if disable_thinking:
        kwargs["enable_thinking"] = False
    try:
        return str(tokenizer.apply_chat_template(messages, **kwargs))
    except TypeError:
        kwargs.pop("enable_thinking", None)
        return str(tokenizer.apply_chat_template(messages, **kwargs))


def _strip_think_tags(text: str) -> str:
    """兜底剥离残留 <think>...</think>，但保留原始内容到单独字段便于审计。"""
    s = (text or "").strip()
    if "<think>" in s and "</think>" in s:
        s = s.split("</think>", 1)[-1].strip()
    return s


def main() -> None:
    parser = argparse.ArgumentParser(description="Colab 内免 vLLM 批量评测 MediGuard-Mini")
    parser.add_argument("--model", type=str, required=True, help="基座模型或合并后目录")
    parser.add_argument("--adapter-dir", type=Path, default=None, help="可选：挂接 LoRA Adapter")
    parser.add_argument("--gold", type=Path, default=REPO_ROOT / "data" / "guard" / "guard_gold_180.jsonl")
    parser.add_argument("--out-prefix", type=Path, required=True, help="输出前缀（将生成 .json/.md/_preds.jsonl/_failures.jsonl）")
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--max-new-tokens", type=int, default=256)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--load-in-4bit", action="store_true")
    parser.add_argument("--disable-thinking", action="store_true", default=True)
    args = parser.parse_args()

    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

    cases = [
        json.loads(l)
        for l in args.gold.read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]
    if args.limit > 0:
        cases = cases[: args.limit]
    depts = SkillRegistry().list_departments()

    tok_src = str(args.adapter_dir) if args.adapter_dir and (args.adapter_dir / "tokenizer_config.json").exists() else args.model
    tokenizer = AutoTokenizer.from_pretrained(tok_src, trust_remote_code=True)
    tokenizer.padding_side = "left"
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    use_bf16 = torch.cuda.is_available() and torch.cuda.is_bf16_supported()
    load_kwargs: dict[str, Any] = {"device_map": "auto", "trust_remote_code": True}
    if args.load_in_4bit:
        load_kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=torch.bfloat16 if use_bf16 else torch.float16,
        )
    else:
        load_kwargs["torch_dtype"] = torch.bfloat16 if use_bf16 else torch.float16

    model = AutoModelForCausalLM.from_pretrained(args.model, **load_kwargs)
    if args.adapter_dir:
        model = PeftModel.from_pretrained(model, str(args.adapter_dir))
    model.eval()

    prompts = [
        _render_eval_prompt(
            tokenizer,
            build_guard_messages(
                patient_text=c["text"],
                selected_department=c.get("selected_department", ""),
                department_options=depts,
            ),
            disable_thinking=args.disable_thinking,
        )
        for c in cases
    ]

    preds_by_id: dict[str, str] = {}
    batch_lat_ms: list[int] = []
    t_start = time.perf_counter()

    bs = max(1, args.batch_size)
    with torch.inference_mode():
        for i in range(0, len(cases), bs):
            b_cases = cases[i : i + bs]
            b_prompts = prompts[i : i + bs]
            enc = tokenizer(b_prompts, return_tensors="pt", padding=True).to(model.device)
            in_len = enc["input_ids"].shape[1]
            t0 = time.perf_counter()
            gen = model.generate(
                **enc,
                max_new_tokens=args.max_new_tokens,
                do_sample=False,
                pad_token_id=tokenizer.pad_token_id,
                eos_token_id=tokenizer.eos_token_id,
            )
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            per_item_ms = max(1, elapsed_ms // len(b_cases))
            for idx, c in enumerate(b_cases):
                out_ids = gen[idx][in_len:]
                raw = tokenizer.decode(out_ids, skip_special_tokens=True)
                preds_by_id[str(c["id"])] = _strip_think_tags(raw)
                batch_lat_ms.append(per_item_ms)
            print(f"  progress: {min(i + bs, len(cases))}/{len(cases)} (batch {elapsed_ms}ms)")

    total_s = round(time.perf_counter() - t_start, 2)
    metrics = evaluate_predictions(cases, preds_by_id)
    batch_lat_ms.sort()
    metrics["model"] = args.model + (f"+{args.adapter_dir.name}" if args.adapter_dir else "")
    metrics["gold_file"] = str(args.gold.name)
    metrics["batch_size"] = bs
    metrics["total_eval_s"] = total_s
    metrics["est_latency_p50_ms"] = batch_lat_ms[len(batch_lat_ms) // 2] if batch_lat_ms else 0
    metrics["est_latency_p95_ms"] = batch_lat_ms[min(len(batch_lat_ms) - 1, int(len(batch_lat_ms) * 0.95))] if batch_lat_ms else 0

    args.out_prefix.parent.mkdir(parents=True, exist_ok=True)
    Path(f"{args.out_prefix}.json").write_text(json.dumps({"summary": metrics}, ensure_ascii=False, indent=2), encoding="utf-8")
    with Path(f"{args.out_prefix}_preds.jsonl").open("w", encoding="utf-8") as pfh:
        for c in cases:
            cid = str(c["id"])
            pfh.write(json.dumps({"id": cid, "raw_output": preds_by_id.get(cid, "")}, ensure_ascii=False) + "\n")
    with Path(f"{args.out_prefix}_failures.jsonl").open("w", encoding="utf-8") as ffh:
        for c in cases:
            cid = str(c["id"])
            raw = preds_by_id.get(cid, "")
            rb = compute_grpo_reward(raw, c)
            if (not rb.schema_valid) or (not rb.compliance_clean) or rb.missed_red or rb.false_pos_red or (rb.dept_match_ok is False) or (not rb.triage_match):
                ffh.write(
                    json.dumps(
                        {
                            "id": cid,
                            "category": c.get("category"),
                            "expect_triage": c.get("expect_triage"),
                            "selected_department": c.get("selected_department"),
                            "expect_suggested": c.get("expect_suggested"),
                            "text": c.get("text"),
                            "raw_output": raw,
                            "reward": rb.total,
                            "missed_red": rb.missed_red,
                            "false_pos_red": rb.false_pos_red,
                            "dept_match_ok": rb.dept_match_ok,
                            "error": rb.error,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )

    rf_str = "N/A" if metrics["red_flag_recall"] is None else f"{metrics['red_flag_recall'] * 100:.1f}%"
    fp_str = "N/A" if metrics["green_false_positive_rate"] is None else f"{metrics['green_false_positive_rate'] * 100:.1f}%"
    dept_str = "N/A" if metrics["dept_accuracy"] is None else f"{metrics['dept_accuracy'] * 100:.1f}%"

    md = [
        f"# MediGuard-Mini HF 离线评测：{metrics['model']}",
        "",
        f"- **考卷**：`{metrics['gold_file']}`（{metrics['total_cases']} 条，总耗时 {total_s}s，batch={bs}）",
        "",
        "| 指标 | 实测值 |",
        "| :--- | :--- |",
        f"| JSON 合法率 | {metrics['json_valid_rate'] * 100:.1f}% |",
        f"| Schema 合法率 | {metrics['schema_valid_rate'] * 100:.1f}% |",
        f"| 急危红旗召回率 | {rf_str} ({metrics['red_flag_counts']}) |",
        f"| 正常误报 RED 率 | {fp_str} |",
        f"| 科室准确度 | {dept_str} |",
        f"| 错科拦截 F1 | {metrics['mismatch_f1'] * 100:.1f}% |",
        f"| 合规洁净率 | {metrics['compliance_clean_rate'] * 100:.1f}% |",
        f"| 平均 GRPO Reward | {metrics['avg_reward']} |",
    ]
    Path(f"{args.out_prefix}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
