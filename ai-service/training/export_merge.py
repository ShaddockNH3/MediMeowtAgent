"""合并 LoRA Adapter 到基座权重，导出可供 vLLM / MLX / llama.cpp 部署的完整模型目录。"""

from __future__ import annotations

import argparse
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="合并 MediGuard-Mini LoRA Adapter 与基座模型")
    parser.add_argument("--base-model", type=str, default="Qwen/Qwen3.5-4B")
    parser.add_argument("--adapter-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()

    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer

    dtype = torch.bfloat16 if torch.cuda.is_available() and torch.cuda.is_bf16_supported() else torch.float16
    base = AutoModelForCausalLM.from_pretrained(
        args.base_model,
        torch_dtype=dtype,
        device_map="auto",
        trust_remote_code=True,
    )
    merged = PeftModel.from_pretrained(base, str(args.adapter_dir)).merge_and_unload()
    tokenizer = AutoTokenizer.from_pretrained(str(args.adapter_dir), trust_remote_code=True)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    merged.save_pretrained(str(args.output_dir), safe_serialization=True)
    tokenizer.save_pretrained(str(args.output_dir))
    print(f"Merged model saved -> {args.output_dir}")
    print(
        f"Next step (vLLM :8001): vllm serve {args.output_dir} "
        "--served-model-name mediguard-mini-4b --port 8001 --max-model-len 2048"
    )


if __name__ == "__main__":
    main()
