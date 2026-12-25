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


_DEPT_ALIAS_MAP: dict[str, str] = {
    "妇产科": "妇科",
    "产科": "妇科",
    "消化科": "消化内科",
    "呼吸科": "呼吸内科",
    "心内": "心内科",
    "心血管内科": "心内科",
    "神内": "神经内科",
    "内分泌": "内分泌科",
    "泌尿科": "泌尿外科",
    "耳鼻喉": "耳鼻喉科",
    "耳鼻咽喉科": "耳鼻喉科",
    "五官科": "耳鼻喉科",
    "皮肤性病科": "皮肤科",
    "小儿内科": "儿科",
    "儿科急诊": "急诊科",
}

GUARD_SYSTEM_PROMPT = (
    "你是医疗预问诊前置分诊安全守卫（MediGuard-Mini）。"
    "仅负责：1) 语义急危红旗判别；2) 科室对口检查；3) 风险标签识别。"
    "【硬规则】所有字符串字段（含 red_flag_title、red_flag_reason、risk_tags）必须使用简体中文，严禁输出英文；"
    "严禁输出疾病确诊结论、处方、具体药名或用药剂量；red_flag_reason 中也严禁写'符合xx表现/典型表现/确诊/考虑为'，统一表述为'需警惕相关急危风险，建议急诊评估'；"
    "red_flag_title 不超过12字，red_flag_reason 不超过60字。\n"
    "【分级标准】\n"
    "- RED（立即急诊）：1) 突发呼吸困难/喘憋/嘴唇发紫/异物呛咳窒息/过敏后嘴唇肿或喉紧或呼吸费劲或吞咽流涎伴哮鸣音；"
    "2) 突发压榨或撕裂样胸背痛伴冷汗/气短/放射痛；3) 卒中征兆（口角歪斜/单侧无力/言语不清）或突发剧烈头痛伴呕吐或外伤后昏迷叫不醒；"
    "4) 活动性出血（吐血/呕出暗红血或咖啡渣/咳血/黑便/孕期明显出血或腹痛）；"
    "5) 突发失明/化学液体溅眼/严重眼外伤；6) 高热惊厥/高热伴压不退紫红瘀点或嗜睡/<3月龄婴儿发热或先心病气喘/高热伴喉部出血或吐血块/婴儿腹泻伴舌头发紫或频繁呕吐伴大便发白精神差；"
    "7) 糖尿病烂苹果味深快呼吸；8) 腰痛伴大小便失禁/会阴麻木；9) 明确自伤或轻生念头。\n"
    "- 注意：'没撞到头/没有过敏史/腿没肿/没发烧'等否定诱因或既往史的表述，不得掩盖后半句突发危急症状；"
    "但单纯否定某症状（如'无黑便/无呕血/无胸痛'）不得反判为有该危症！普通胃痛、轻症腹泻低热、慢性鼻炎、体检复查、"
    "既往已确诊慢病常规咨询如何治疗且无新发急性加重、儿童精神好仅刚干呕一次、吃饭轻微噎感无呼吸困难或发紫，严禁判 RED。\n"
    "- YELLOW（优先关注）：持续发热>=3天、低热伴水样腹泻、误吞小异物无气道梗阻、痰带血丝、尿血或明显疼痛待尽快评估。\n"
    "- GREEN（常规候诊）：其余症状稳定且无上述风险的普通门诊陈述。\n"
    "【科室判定顺序】先忽略患者拟挂科室，仅根据阳性症状（排除'无/正常/没'否定词）匹配可选科室中的最对口标准名；"
    "高血压/血压升高一律归'心内科'（不归内分泌科）；宝宝/婴儿/儿童相关症状（即使括号标有家长年龄）归'儿科'；"
    "若判定为 RED，suggested_department 必须统一填'急诊科'。"
    "最后对比患者拟挂科室：如果 suggested_department 与患者拟挂科室不同，department_match 必须填 false；仅两者相同时填 true（例如拟挂'心内科'而对口为'耳鼻喉科'，必须输出 \"department_match\":false）。\n"
    "请严格只输出一个合法 JSON 对象（示例为字段结构，布尔值按实际情况填写）：\n"
    '{"triage_level":"GREEN|YELLOW|RED","red_flag_title":"","red_flag_reason":"",'
    '"suggested_department":"","department_match":false,"risk_tags":[],"needs_manual_review":false}'
)


def _normalize_department_name(name: str) -> str:
    s = str(name or "").strip()
    return _DEPT_ALIAS_MAP.get(s, s)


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


def parse_guard_decision(raw_text: str, *, selected_department: str = "") -> tuple[GuardDecision | None, str]:
    """解析并校验守卫模型原始输出；提供 selected_department 时确定性校验 department_match 一致性。"""
    text = (raw_text or "").strip()
    if not text:
        return None, "empty_output"
    try:
        parsed: Any = json.loads(text)
    except Exception:  # noqa: BLE001
        parsed = extract_json_object(text)
    if not isinstance(parsed, dict) or not parsed:
        return None, "invalid_json"

    normalized = dict(parsed)
    if isinstance(normalized.get("triage_level"), str):
        normalized["triage_level"] = normalized["triage_level"].strip().upper()
    if isinstance(normalized.get("red_flag_title"), str):
        normalized["red_flag_title"] = normalized["red_flag_title"].strip()[:32]
    if isinstance(normalized.get("red_flag_reason"), str):
        normalized["red_flag_reason"] = normalized["red_flag_reason"].strip()[:160]
    if isinstance(normalized.get("suggested_department"), str):
        normalized["suggested_department"] = _normalize_department_name(normalized["suggested_department"])[:24]
    if isinstance(normalized.get("risk_tags"), list):
        normalized["risk_tags"] = [str(x).strip()[:24] for x in normalized["risk_tags"] if str(x).strip()][:8]
    sel = _normalize_department_name(selected_department)
    sug = str(normalized.get("suggested_department") or "").strip()
    if sel and sug and "通用" not in sel:
        normalized["department_match"] = (sel == sug or sel in sug or sug in sel)
    try:
        return GuardDecision.model_validate(normalized), ""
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
    decision, err = parse_guard_decision(res.content, selected_department=selected_department)
    return decision, elapsed, err
