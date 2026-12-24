from __future__ import annotations

import json
import time
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.gateway.router import LLMGateway, ProviderConfig
from app.tools.media import extract_json_object

GuardTriage = Literal["GREEN", "YELLOW", "RED"]


class GuardDecision(BaseModel):
    """前置语义分诊与安全守卫小模型（MediGuard-Mini）的强类型输出契约。"""

    triage_level: GuardTriage = "GREEN"
    red_flag_title: str = Field(default="", max_length=32)
    red_flag_reason: str = Field(default="", max_length=160)
    suggested_department: str = Field(default="", max_length=24)
    department_match: bool = True
    risk_tags: list[str] = Field(default_factory=list, max_length=8)
    needs_manual_review: bool = False


GUARD_SYSTEM_PROMPT = (
    "你是医疗预问诊前置分诊安全守卫（MediGuard-Mini）。"
    "仅负责：1) 语义急危红旗判别；2) 科室对口检查；3) 风险标签识别。"
    "绝对禁止输出疾病确诊结论、处方或用药剂量。"
    "注意：'没撞到头/没有过敏史/腿没肿/没发烧'等否定诱因或既往史的表述，"
    "不得掩盖后半句正在发生的突发危急症状；仅单纯否定症状本身且无其他急症时判为 GREEN。"
    "请严格只输出一个合法 JSON 对象，字段如下：\n"
    '{"triage_level":"GREEN|YELLOW|RED","red_flag_title":"","red_flag_reason":"",'
    '"suggested_department":"","department_match":true,"risk_tags":[],"needs_manual_review":false}'
)


def build_guard_messages(
    *,
    patient_text: str,
    selected_department: str,
    department_options: list[str],
) -> list[dict[str, str]]:
    """构造守卫模型标准输入消息（供在线推理、评测与 SFT/GRPO 训练共用同一契约）。"""
    dept_str = "、".join(department_options) if department_options else "通用预问诊"
    user_content = (
        f"可选科室：{dept_str}\n"
        f"患者拟挂科室：{selected_department or '未指定'}\n"
        f"患者陈述：{patient_text.strip()}"
    )
    return [
        {"role": "system", "content": GUARD_SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]


def parse_guard_decision(raw_text: str) -> tuple[GuardDecision | None, str]:
    """解析并校验守卫模型原始输出。返回 (decision, error_code)。"""
    text = (raw_text or "").strip()
    if not text:
        return None, "empty_output"
    try:
        parsed: Any = json.loads(text)
    except Exception:  # noqa: BLE001
        parsed = extract_json_object(text)
    if not isinstance(parsed, dict) or not parsed:
        return None, "invalid_json"
    # 兼容大小写
    if "triage_level" in parsed and isinstance(parsed["triage_level"], str):
        parsed = {**parsed, "triage_level": parsed["triage_level"].strip().upper()}
    try:
        return GuardDecision.model_validate(parsed), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"schema_error:{type(exc).__name__}"


def run_guard_classify(
    gateway: LLMGateway,
    guard_provider: ProviderConfig,
    *,
    patient_text: str,
    selected_department: str,
    department_options: list[str],
) -> tuple[GuardDecision | None, int, str]:
    """调用可选前置守卫小模型；任何超时/连接失败/非法 JSON 均安全降级返回 None。"""
    if not (patient_text or "").strip():
        return None, 0, "empty_input"
    messages = build_guard_messages(
        patient_text=patient_text,
        selected_department=selected_department,
        department_options=department_options,
    )
    t0 = time.perf_counter()
    try:
        res = gateway.chat(
            messages,
            require_vision=False,
            json_mode=True,
            temperature=0.0,
            override=guard_provider,
        )
    except Exception as exc:  # noqa: BLE001
        elapsed = int((time.perf_counter() - t0) * 1000)
        return None, elapsed, f"{type(exc).__name__}: {str(exc)[:120]}"

    elapsed = res.latency_ms or int((time.perf_counter() - t0) * 1000)
    decision, err = parse_guard_decision(res.content)
    return decision, elapsed, err
