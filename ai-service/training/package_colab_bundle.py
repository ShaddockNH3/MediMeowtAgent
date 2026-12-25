"""打包 MediGuard-Mini 自包含 Colab 训练数据包（严禁打入 .env / 密钥 / 本地数据库 / 原始全量语料）。

输出：
  data/guard/mediguard_colab_bundle.tar.gz
  data/guard/mediguard_colab_bundle.sha256
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

AI_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = AI_ROOT.parent

REQUIRED_REL_PATHS = [
    # 守卫契约与依赖模块（最小子集）
    "ai-service/app/__init__.py",
    "ai-service/app/agent/__init__.py",
    "ai-service/app/agent/verifier.py",
    "ai-service/app/gateway/__init__.py",
    "ai-service/app/gateway/redact.py",
    "ai-service/app/gateway/router.py",
    "ai-service/app/rules/red_flags.yaml",
    "ai-service/app/schemas/__init__.py",
    "ai-service/app/schemas/intake.py",
    "ai-service/app/tools/__init__.py",
    "ai-service/app/tools/guard.py",
    "ai-service/app/tools/media.py",
    "ai-service/app/tools/red_flags.py",
    "ai-service/app/tools/skills_loader.py",
    # 评测与训练脚本
    "ai-service/eval/guard_scorer.py",
    "ai-service/eval/run_guard_system_ab.py",
    "ai-service/eval/dataset_manifest.snapshot.json",
    "ai-service/training/__init__.py",
    "ai-service/training/train_sft.py",
    "ai-service/training/train_grpo.py",
    "ai-service/training/eval_hf.py",
    "ai-service/training/export_merge.py",
    # 干净数据集与冻结考卷
    "data/guard/train.jsonl",
    "data/guard/val.jsonl",
    "data/guard/grpo_prompts.jsonl",
    "data/guard/guard_gold_180.jsonl",
    "data/guard/holdout_blind.jsonl",
    "data/guard/dataset_manifest.json",
]

FORBIDDEN_PARTS = {".env", "runtime", "medmind.db", "uploads", "__pycache__", ".venv"}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> None:
    # 确保 training/__init__.py 存在以便 `from training.train_sft import ...` 稳定导入
    init_py = AI_ROOT / "training" / "__init__.py"
    if not init_py.exists():
        init_py.write_text("", encoding="utf-8")

    files_to_pack: list[Path] = []
    for rel in REQUIRED_REL_PATHS:
        p = REPO_ROOT / rel
        if not p.exists():
            raise FileNotFoundError(f"缺少打包必需文件：{rel}")
        files_to_pack.append(p)

    # 附带所有科室 SKILL.md（SkillRegistry 列表依赖）
    for skill_md in sorted((AI_ROOT / "app" / "skills").glob("*/SKILL.md")):
        files_to_pack.append(skill_md)

    out_dir = REPO_ROOT / "data" / "guard"
    out_dir.mkdir(parents=True, exist_ok=True)
    bundle_path = out_dir / "mediguard_colab_bundle.tar.gz"
    sha_path = out_dir / "mediguard_colab_bundle.sha256"

    file_hashes: dict[str, str] = {}
    with tarfile.open(bundle_path, "w:gz") as tar:
        for p in files_to_pack:
            rel = p.relative_to(REPO_ROOT).as_posix()
            if any(part in FORBIDDEN_PARTS for part in p.parts) or p.name.startswith(".env"):
                raise RuntimeError(f"安全拦截：禁止打入敏感/运行态文件 {rel}")
            raw = p.read_bytes()
            file_hashes[rel] = _sha256_bytes(raw)
            info = tarfile.TarInfo(name=rel)
            info.size = len(raw)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(raw))

        manifest_bytes = (json.dumps({"files": file_hashes}, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        info = tarfile.TarInfo(name="BUNDLE_FILES_SHA256.json")
        info.size = len(manifest_bytes)
        info.mode = 0o644
        tar.addfile(info, io.BytesIO(manifest_bytes))

    bundle_sha = _sha256_bytes(bundle_path.read_bytes())
    sha_path.write_text(f"{bundle_sha}  {bundle_path.name}\n", encoding="utf-8")

    size_mb = bundle_path.stat().st_size / (1024 * 1024)
    print(
        json.dumps(
            {
                "bundle_path": str(bundle_path),
                "size_mb": round(size_mb, 2),
                "file_count": len(files_to_pack),
                "sha256": bundle_sha,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
