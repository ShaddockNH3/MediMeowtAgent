from __future__ import annotations

import re
from typing import Any

from app.schemas.intake import ComplexityTier

# 动态轮次预算（经 docs/DESIGN.md 审批确认）：SIMPLE 4 / STANDARD 6 / COMPLEX 8
COMPLEXITY_MAX_ROUNDS: dict[ComplexityTier, int] = {
    "SIMPLE": 4,
    "STANDARD": 6,
    "COMPLEX": 8,
}

# 跨系统模糊主诉或高鉴别难度主诉
_AMBIGUOUS_CHIEF_RE = re.compile(
    r"(头晕|眩晕|头昏|腹痛|肚子疼|胃痛|胸闷|胸痛|气短|乏力|消瘦|不明原因|反复发烧|反复发热|全身.{0,4}痛|浑身难受|体重下降|盗汗|浮肿|水肿)"
)

# 跨系统关键词分组（同时命中 >= 2 个系统则升级为 COMPLEX）
_SYSTEM_GROUPS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(咳嗽|咳痰|喘|气短|胸闷|鼻塞|咽痛)"),
    re.compile(r"(胃痛|腹痛|肚子疼|腹泻|拉肚子|反酸|恶心|呕吐|便秘|黑便)"),
    re.compile(r"(头晕|头痛|头疼|麻木|无力|失眠|抽搐|视物模糊)"),
    re.compile(r"(皮疹|红疹|发痒|风团|脱皮|水疱|荨麻疹)"),
    re.compile(r"(尿频|尿急|尿痛|血尿|腰疼|腰痛|肾绞痛)"),
    re.compile(r"(月经|停经|白带|外阴|下腹坠痛|阴道出血)"),
    re.compile(r"(心慌|心悸|血压|早搏|胸口疼)"),
)

_HIGH_RISK_MED_RE = re.compile(r"(华法林|阿司匹林|氯吡格雷|利伐沙班|达比加群|抗凝|胰岛素|氨氯地平|硝苯地平|美托洛尔|激素|泼尼松|地塞米松)")


def assess_complexity(
    *,
    visit_type: str,
    symptom_text: str,
    profile: dict[str, Any] | None,
    questionnaire: dict[str, str] | None,
    extracted_slots: dict[str, str] | None,
    required_slots: list[str] | None,
    explicit_tier: str = "",
) -> tuple[ComplexityTier, int]:
    """按临床复杂度与人群风险评估问诊难度并分配动态轮次上限。"""
    tier_up = (explicit_tier or "").strip().upper()
    if tier_up in COMPLEXITY_MAX_ROUNDS:
        typed: ComplexityTier = tier_up  # type: ignore[assignment]
        return typed, COMPLEXITY_MAX_ROUNDS[typed]

    pf = profile or {}
    txt = symptom_text or ""
    q = questionnaire or {}
    slots = extracted_slots or {}
    req = required_slots or []

    # 1. 高危特殊人群直接升级 COMPLEX（上限 8 轮）
    preg = str(pf.get("pregnancy_status") or "")
    if preg in {"妊娠期", "哺乳期"} or re.search(r"(怀孕|孕妇|哺乳期|孕\d+周)", txt):
        return "COMPLEX", COMPLEXITY_MAX_ROUNDS["COMPLEX"]

    age_years = pf.get("age_years")
    age_months = pf.get("age_months")
    try:
        if age_months is not None and int(age_months) < 36:
            return "COMPLEX", COMPLEXITY_MAX_ROUNDS["COMPLEX"]
        if age_years is not None and (int(age_years) < 3 or int(age_years) >= 65):
            return "COMPLEX", COMPLEXITY_MAX_ROUNDS["COMPLEX"]
    except (TypeError, ValueError):
        pass

    pmh = [str(x) for x in (pf.get("pmh") or []) if str(x).strip()]
    meds_blob = " ".join(str(m.get("name", "")) for m in (pf.get("medications") or []) if isinstance(m, dict))
    if len(pmh) >= 2 or _HIGH_RISK_MED_RE.search(meds_blob):
        return "COMPLEX", COMPLEXITY_MAX_ROUNDS["COMPLEX"]

    # 2. 模糊/跨系统主诉升级 COMPLEX（上限 8 轮）
    hit_systems = sum(1 for pat in _SYSTEM_GROUPS if pat.search(txt))
    if hit_systems >= 2 or _AMBIGUOUS_CHIEF_RE.search(txt):
        return "COMPLEX", COMPLEXITY_MAX_ROUNDS["COMPLEX"]

    # 3. 复诊/慢病随访 或 已填写大量问卷且非高危单系统主诉 -> SIMPLE（上限 4 轮）
    if str(visit_type or "").upper() == "FOLLOWUP":
        return "SIMPLE", COMPLEXITY_MAX_ROUNDS["SIMPLE"]

    if req and (len(q) >= 4 or len(slots) / max(1, len(req)) >= 0.6):
        return "SIMPLE", COMPLEXITY_MAX_ROUNDS["SIMPLE"]

    return "STANDARD", COMPLEXITY_MAX_ROUNDS["STANDARD"]
