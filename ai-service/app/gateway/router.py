from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from openai import OpenAI

from app.gateway.redact import redact_pii


@dataclass(slots=True)
class ProviderConfig:
    provider_id: str
    name: str
    base_url: str
    api_key: str
    model: str
    supports_vision: bool = False
    redact_pii: bool = True
    enabled: bool = True
    timeout_s: float = 30.0
    allow_failover: bool = True
    max_tokens: int | None = None
    extra_body: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class GatewayResult:
    content: str
    provider_id: str
    model: str
    latency_ms: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    redacted_count: int = 0
    failover_from: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class LLMGateway(Protocol):
    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        require_vision: bool = False,
        json_mode: bool = False,
        temperature: float = 0.0,
        override: ProviderConfig | None = None,
    ) -> GatewayResult: ...

    def test_provider(self, config: ProviderConfig) -> tuple[bool, int, str]: ...

    def list_provider_ids(self) -> list[str]: ...


def load_default_providers() -> list[ProviderConfig]:
    """从环境变量装配默认服务商列表（支持智谱 GLM / DeepSeek / Ollama / vLLM / 自定义）。"""
    zhipu_key = os.getenv("ZHIPU_API_KEY") or os.getenv("GLM_API_KEY") or ""
    zhipu_base = os.getenv("ZHIPU_BASE_URL", "https://open.bigmodel.cn/api/paas/v4")
    zhipu_model = os.getenv("ZHIPU_VISION_MODEL", "glm-4v-flash")
    zhipu_text_model = os.getenv("ZHIPU_TEXT_MODEL", "glm-4-flash")
    prefer_zhipu_text = bool(os.getenv("ZHIPU_TEXT_MODEL", "").strip())

    ds_key = os.getenv("DEEPSEEK_API_KEY", "")
    ds_base = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
    ds_model = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

    ollama_base = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1")
    ollama_model = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")

    vllm_base = os.getenv("VLLM_BASE_URL", "http://localhost:8001/v1")
    vllm_model = os.getenv("VLLM_MODEL", "ShaddockNH3/mediguard-mini-4b-grpo")

    glm_vision = ProviderConfig(
        provider_id="glm",
        name="智谱 GLM 视觉",
        base_url=zhipu_base,
        api_key=zhipu_key,
        model=zhipu_model,
        supports_vision=True,
        redact_pii=True,
        enabled=bool(zhipu_key),
        timeout_s=float(os.getenv("LLM_TIMEOUT_S", "25")),
    )
    glm_text = ProviderConfig(
        provider_id="glm-text",
        name="智谱 GLM 文本备选",
        base_url=zhipu_base,
        api_key=zhipu_key,
        model=zhipu_text_model,
        supports_vision=False,
        redact_pii=True,
        enabled=bool(zhipu_key),
        timeout_s=float(os.getenv("LLM_TIMEOUT_S", "25")),
    )
    providers: list[ProviderConfig] = ([glm_text, glm_vision] if prefer_zhipu_text else [glm_vision, glm_text]) + [
        ProviderConfig(
            provider_id="deepseek",
            name="DeepSeek",
            base_url=ds_base,
            api_key=ds_key,
            model=ds_model,
            supports_vision=False,
            redact_pii=True,
            enabled=bool(ds_key),
        ),
        ProviderConfig(
            provider_id="ollama",
            name="本地 Ollama",
            base_url=ollama_base,
            api_key=os.getenv("OLLAMA_API_KEY", "ollama"),
            model=ollama_model,
            supports_vision="vl" in ollama_model.lower(),
            redact_pii=False,
            enabled=os.getenv("ENABLE_OLLAMA", "0") == "1",
        ),
        ProviderConfig(
            provider_id="vllm",
            name="本地 vLLM",
            base_url=vllm_base,
            api_key=os.getenv("VLLM_API_KEY", "EMPTY"),
            model=vllm_model,
            supports_vision=False,
            redact_pii=False,
            enabled=os.getenv("ENABLE_VLLM", "0") == "1",
        ),
    ]
    return providers


def _redact_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """仅对非 system 消息执行外发前脱敏与计次，避免误扫系统提示词示例造成无隐私文本 redacted_count > 0。"""
    total = 0
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") == "system":
            cleaned.append(msg)
            continue
        content = msg.get("content")
        if isinstance(content, str):
            text, n = redact_pii(content)
            total += n
            cleaned.append({**msg, "content": text})
        elif isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    text, n = redact_pii(str(part.get("text", "")))
                    total += n
                    parts.append({**part, "text": text})
                else:
                    parts.append(part)
            cleaned.append({**msg, "content": parts})
        else:
            cleaned.append(msg)
    return cleaned, total


class OpenAICompatibleGateway:
    """统一多模型网关：脱敏 Hook + 能力匹配 + 故障自动切换 + 耗时/Token 统计。"""

    def __init__(self, providers: list[ProviderConfig] | None = None) -> None:
        self.providers = providers if providers is not None else load_default_providers()

    def list_provider_ids(self) -> list[str]:
        return [p.provider_id for p in self.providers if p.enabled]

    def _resolve_chain(self, *, require_vision: bool, override: ProviderConfig | None) -> list[ProviderConfig]:
        chain: list[ProviderConfig] = []
        if override and override.base_url and override.model:
            # 允许留空 api_key 时回落到同 provider_id 的环境变量密钥
            api_key = override.api_key
            if not api_key:
                for p in self.providers:
                    if p.provider_id == override.provider_id and p.api_key:
                        api_key = p.api_key
                        break
            override_cfg = ProviderConfig(
                provider_id=override.provider_id or "custom",
                name=override.name or override.provider_id or "自定义",
                base_url=override.base_url,
                api_key=api_key or "EMPTY",
                model=override.model,
                supports_vision=require_vision or override.supports_vision,
                redact_pii=override.redact_pii,
                enabled=True,
                timeout_s=override.timeout_s,
                allow_failover=override.allow_failover,
                max_tokens=override.max_tokens,
                extra_body=dict(override.extra_body or {}),
            )
            # 前置守卫等严格隔离调用禁止回落云端服务商，避免超时飙升与非预期外发
            if not override.allow_failover:
                return [override_cfg]
            # 仅当用户显式设置 ZHIPU_TEXT_MODEL（或已配置 DeepSeek）时才在纯文本场景插队替换默认 glm-4v-flash；实测默认 glm-4v-flash 更快（3.6s vs 8.4s）
            if not require_vision and override.provider_id == "glm" and override.model == "glm-4v-flash":
                ds_p = next((p for p in self.providers if p.provider_id == "deepseek" and p.enabled), None)
                if ds_p is not None:
                    chain.append(ds_p)
                elif os.getenv("ZHIPU_TEXT_MODEL", "").strip():
                    text_p = next((p for p in self.providers if p.provider_id == "glm-text" and p.enabled), None)
                    if text_p is not None:
                        chain.append(text_p)
            chain.append(override_cfg)
        for p in self.providers:
            if not p.enabled:
                continue
            if require_vision and not p.supports_vision:
                continue
            if any(c.provider_id == p.provider_id and c.model == p.model for c in chain):
                continue
            chain.append(p)
        return chain

    def _call_single(
        self,
        provider: ProviderConfig,
        messages: list[dict[str, Any]],
        *,
        json_mode: bool,
        temperature: float,
        disable_extra_body: bool = False,
    ) -> GatewayResult:
        redacted = 0
        payload_messages = messages
        if provider.redact_pii:
            payload_messages, redacted = _redact_messages(messages)

        client = OpenAI(
            api_key=provider.api_key,
            base_url=provider.base_url.rstrip("/"),
            timeout=provider.timeout_s,
            max_retries=0,
        )
        kwargs: dict[str, Any] = {
            "model": provider.model,
            "messages": payload_messages,
            "temperature": temperature,
        }
        if provider.max_tokens is not None and provider.max_tokens > 0:
            kwargs["max_tokens"] = provider.max_tokens
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if provider.extra_body and not disable_extra_body:
            kwargs["extra_body"] = dict(provider.extra_body)

        t0 = time.perf_counter()
        resp = client.chat.completions.create(**kwargs)
        latency_ms = int((time.perf_counter() - t0) * 1000)

        content = (resp.choices[0].message.content or "").strip() if resp.choices else ""
        usage = resp.usage
        return GatewayResult(
            content=content,
            provider_id=provider.provider_id,
            model=provider.model,
            latency_ms=latency_ms,
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
            redacted_count=redacted,
        )

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        require_vision: bool = False,
        json_mode: bool = False,
        temperature: float = 0.0,
        override: ProviderConfig | None = None,
    ) -> GatewayResult:
        chain = self._resolve_chain(require_vision=require_vision, override=override)
        if not chain:
            raise RuntimeError("未配置可用的模型服务商，请检查环境变量或模型网关设置。")

        last_err: Exception | None = None
        first_id = chain[0].provider_id
        for idx, provider in enumerate(chain):
            # 对瞬时 429 / 限流 / 超时做 1 次短退避重试；禁 failover 的本地守卫不阻塞重试
            max_attempts = 2 if provider.allow_failover else 1
            for attempt in range(max_attempts):
                try:
                    res = self._call_single(provider, messages, json_mode=json_mode, temperature=temperature)
                    if idx > 0:
                        res.failover_from = first_id
                    return res
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    msg_low = str(exc).lower()
                    # 部分兼容端不认识 extra_body / chat_template_kwargs 时剥离后重试一次
                    if provider.extra_body and any(k in msg_low for k in ("extra_body", "chat_template_kwargs", "enable_thinking", "unknown parameter", "unexpected keyword")):
                        try:
                            res = self._call_single(
                                provider,
                                messages,
                                json_mode=json_mode,
                                temperature=temperature,
                                disable_extra_body=True,
                            )
                            if idx > 0:
                                res.failover_from = first_id
                            return res
                        except Exception as inner:  # noqa: BLE001
                            last_err = inner
                            msg_low = str(inner).lower()
                            if not (json_mode and "response_format" in msg_low):
                                break
                    # 部分模型/兼容端不支持 response_format=json_object 时自动回退纯提示
                    if json_mode and "response_format" in msg_low:
                        try:
                            res = self._call_single(
                                provider,
                                messages,
                                json_mode=False,
                                temperature=temperature,
                                disable_extra_body=bool(provider.extra_body),
                            )
                            if idx > 0:
                                res.failover_from = first_id
                            return res
                        except Exception as inner:  # noqa: BLE001
                            last_err = inner
                            break
                    is_transient = (
                        "429" in msg_low
                        or "rate" in msg_low
                        or "访问量" in str(exc)
                        or "timeout" in msg_low
                        or "timed out" in msg_low
                    )
                    if is_transient and attempt + 1 < max_attempts:
                        time.sleep(1.5)
                        continue
                    break
        raise RuntimeError(f"所有模型服务商均调用失败: {last_err}")

    def test_provider(self, config: ProviderConfig) -> tuple[bool, int, str]:
        t0 = time.perf_counter()
        try:
            res = self._call_single(
                config,
                [{"role": "user", "content": "请仅回复：OK"}],
                json_mode=False,
                temperature=0.0,
            )
            return True, res.latency_ms, f"连接正常（回复：{res.content[:24]}）"
        except Exception as exc:  # noqa: BLE001
            elapsed = int((time.perf_counter() - t0) * 1000)
            return False, elapsed, f"{type(exc).__name__}: {str(exc)[:180]}"


def load_guard_provider() -> ProviderConfig | None:
    """加载可选的前置守卫小模型配置（默认关闭，仅在 ENABLE_GUARD=1 时启用）。

    独立于主对话模型路由，禁止回落至云端主模型（allow_failover=False），
    避免守卫宕机/超时时产生额外云端延迟或非预期外发。
    默认端口 8001，避开 backend FastAPI 的 8000 端口。
    """
    if os.getenv("ENABLE_GUARD", "0").strip() != "1":
        return None
    base_url = (
        os.getenv("GUARD_BASE_URL", "").strip()
        or os.getenv("VLLM_BASE_URL", "").strip()
        or "http://localhost:8001/v1"
    )
    model = (
        os.getenv("GUARD_MODEL", "").strip()
        or os.getenv("VLLM_MODEL", "").strip()
        or "ShaddockNH3/mediguard-mini-4b-grpo"
    )
    api_key = os.getenv("GUARD_API_KEY", "").strip() or os.getenv("VLLM_API_KEY", "").strip() or "EMPTY"
    timeout_s = float(os.getenv("GUARD_TIMEOUT_S", "5.0"))
    redact_flag = os.getenv("GUARD_REDACT_PII", "0").strip() == "1"
    max_tokens = int(os.getenv("GUARD_MAX_TOKENS", "256"))
    disable_thinking = os.getenv("GUARD_DISABLE_THINKING", "1").strip() == "1"
    extra_body: dict[str, Any] = (
        {"chat_template_kwargs": {"enable_thinking": False}} if disable_thinking else {}
    )
    return ProviderConfig(
        provider_id="guard",
        name="前置分诊守卫（MediGuard-Mini）",
        base_url=base_url,
        api_key=api_key,
        model=model,
        supports_vision=False,
        redact_pii=redact_flag,
        enabled=True,
        timeout_s=timeout_s,
        allow_failover=False,
        max_tokens=max_tokens,
        extra_body=extra_body,
    )
