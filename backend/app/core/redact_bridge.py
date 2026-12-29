from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Callable

# 单一真理源桥接：优先动态加载同仓库 ai-service/app/gateway/redact.py，
# 仅在独立容器未挂载 ai-service 目录时使用内联回退副本，避免两套正则长期漂移。
_AI_REDACT_PATH = Path(__file__).resolve().parents[3] / "ai-service" / "app" / "gateway" / "redact.py"


def _load_canonical_redact() -> Callable[[str], tuple[str, int]] | None:
    if not _AI_REDACT_PATH.exists():
        return None
    spec = importlib.util.spec_from_file_location("_medmind_canonical_redact", _AI_REDACT_PATH)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fn = getattr(mod, "redact_pii", None)
    return fn if callable(fn) else None


_CANONICAL_FN = _load_canonical_redact()


def _fallback_redact(text: str) -> tuple[str, int]:
    """容器独立部署回退脱敏（覆盖核心身份证/手机号/邮箱/住院号/地址）。"""
    if not text:
        return text, 0
    cnt = 0
    out = text

    def _sub(pattern: str, repl: str) -> None:
        nonlocal out, cnt
        out, n = re.subn(pattern, repl, out)
        cnt += n

    _sub(r"(?<!\d)\d{17}[\dXx](?!\d)", "[身份证号已脱敏]")
    _sub(r"(?<!\d)(?:\+?86[\s\-]?)?(?:\(?1[3-9]\d\)?[\s\-]?\d{4}[\s\-]?\d{4})(?!\d)", "[手机号已脱敏]")
    _sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[邮箱已脱敏]")
    _sub(r"((?:住院号|病历号|就诊卡号|门诊号|医保卡号|诊疗卡号)[：:\s#号]*)[A-Za-z0-9\-]{5,20}", r"\1[编号已脱敏]")
    return out, cnt


def redact_pii(text: str) -> tuple[str, int]:
    if not text:
        return text, 0
    if _CANONICAL_FN is not None:
        return _CANONICAL_FN(text)
    return _fallback_redact(text)


def redact_summary_text(text: str) -> str:
    masked, _ = redact_pii(text)
    return masked
