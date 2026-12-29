"""统一评估端点加载器与线程安全按次计费限额包装器（严禁日志打印密钥或端点地址）。"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from app.gateway.router import GatewayResult, LLMGateway, OpenAICompatibleGateway, ProviderConfig

AI_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = AI_ROOT.parent


def load_eval_dotenv() -> None:
    load_dotenv(AI_ROOT / ".env", override=False)
    if not (os.getenv("ZHIPU_API_KEY") or os.getenv("GLM_API_KEY")):
        for alt in (REPO_ROOT.parent / "fzu-assistant" / ".env", REPO_ROOT.parent / "fzu-assistant-new" / ".env"):
            if alt.exists():
                load_dotenv(alt, override=False)


def get_eval_provider(slot: str) -> tuple[ProviderConfig, float]:
    """根据 slot ('A' | 'B' | 'glm') 返回 (ProviderConfig, cost_per_call)。"""
    load_eval_dotenv()
    s = slot.strip().upper()
    if s in {"A", "B"}:
        base_url = os.getenv("EVAL_BASE_URL", "").strip()
        api_key = os.getenv("EVAL_API_KEY", "").strip()
        model = os.getenv(f"EVAL_MODEL_{s}", "").strip()
        cost = float(os.getenv(f"EVAL_COST_{s}", "1.5" if s == "A" else "3.0"))
        if not (base_url and api_key and model):
            raise RuntimeError(f"缺少 EVAL_BASE_URL / EVAL_API_KEY / EVAL_MODEL_{s} 环境变量")
        cfg = ProviderConfig(
            provider_id=f"eval_{s.lower()}",
            name=f"Eval-{s}",
            base_url=base_url,
            api_key=api_key,
            model=model,
            supports_vision=False,
            redact_pii=True,
            enabled=True,
            timeout_s=float(os.getenv("EVAL_TIMEOUT_S", "45.0")),
            allow_failover=False,
        )
        return cfg, cost
    if s == "GLM":
        key = os.getenv("ZHIPU_API_KEY") or os.getenv("GLM_API_KEY") or ""
        if not key:
            raise RuntimeError("缺少 ZHIPU_API_KEY")
        cfg = ProviderConfig(
            provider_id="glm",
            name="GLM-Flash",
            base_url=os.getenv("ZHIPU_BASE_URL", "https://open.bigmodel.cn/api/paas/v4"),
            api_key=key,
            model=os.getenv("ZHIPU_TEXT_MODEL", "glm-4-flash"),
            supports_vision=False,
            redact_pii=True,
            enabled=True,
            timeout_s=30.0,
            allow_failover=False,
        )
        return cfg, 0.0
    raise ValueError(f"未知评测 slot: {slot}")


class CallBudgetExceeded(RuntimeError):
    """超过 --max-calls 硬上限时立即安全中断。"""


class CallCountingGateway:
    """线程安全按次计费计数器与硬上限刹车包装器。"""

    def __init__(self, inner: LLMGateway | None = None, *, max_calls: int = 0, cost_per_call: float = 0.0, default_override: ProviderConfig | None = None) -> None:
        self._inner = inner or OpenAICompatibleGateway(providers=[default_override] if default_override else None)
        self._max_calls = max_calls
        self._cost_per_call = cost_per_call
        self._default_override = default_override
        self._lock = threading.Lock()
        self.calls = 0
        self.errors = 0

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        require_vision: bool = False,
        json_mode: bool = False,
        temperature: float = 0.0,
        override: ProviderConfig | None = None,
    ) -> GatewayResult:
        with self._lock:
            if self._max_calls > 0 and self.calls >= self._max_calls:
                raise CallBudgetExceeded(f"已达按次调用硬上限 max_calls={self._max_calls}")
            self.calls += 1
        try:
            return self._inner.chat(
                messages,
                require_vision=require_vision,
                json_mode=json_mode,
                temperature=temperature,
                override=override or self._default_override,
            )
        except Exception:
            with self._lock:
                self.errors += 1
            raise

    def test_provider(self, config: ProviderConfig) -> tuple[bool, int, str]:
        return self._inner.test_provider(config)

    def list_provider_ids(self) -> list[str]:
        return [self._default_override.provider_id] if self._default_override else self._inner.list_provider_ids()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "calls": self.calls,
                "errors": self.errors,
                "cost_per_call": self._cost_per_call,
                "est_credits": round(self.calls * self._cost_per_call, 2),
                "max_calls": self._max_calls,
            }
