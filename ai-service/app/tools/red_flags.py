from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from app.schemas.intake import RedFlagHit, TriageLevel

_DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "rules" / "red_flags.yaml"
_CLAUSE_SPLIT_RE = re.compile(r"[，。；、,.;!?！？\n]+")
_NEGATION_CLAUSE_RE = re.compile(
    r"(无明显|无|没有|没出|也没|没|否认|未见|未伴|不伴|并未|未|不怎么)(?![^，。；,.;!?！？]*(?:但|却|可是|不过|然而|反而))"
)
# “没有缓解”“没好转”“没有改善”并非否定症状，不应用于屏蔽后续关键词
_NON_SYMPTOM_NEG_RE = re.compile(r"(没有|没|未)(缓解|好转|改善|退烧|止住|减轻|吃药|吃过药)")
_TEMPORAL_NEG_RE = re.compile(r"(昨天|之前|以前|平时|前几天)(?:都)?(?:无|没有|没|未)(?=(?:[^，。；,.;!?！？]*(?:但|却|可是|不过|然而|反而|今天|刚刚|刚才|现在)))")
_FEVER_DURATION_RE = re.compile(r"(?:发热|发烧|高热|低热|烧了?).{0,6}(?:[3-9]|1\d|[三四五六七八九十])天")

_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
# <3 月龄婴儿判定（含天龄、月龄、新生儿、未满三月、满月）
_INFANT_LT3M_RE = re.compile(
    r"(?:(?:未满|不满|不到)(?:三|3)\s*个?月)|(?:新生儿|刚满月|满月)|"
    r"(?:(?:宝宝|婴儿|男婴|女婴|患儿|娃|孩子|小孩)?\s*(?:([0-2]|[一二两])\s*个?月(?:大|龄)?|(\d{1,2})\s*天(?:大)?))"
)
# 体温数值提取（支持 38.5℃ / 39度 / 38度半 / 40.1℃ / 烧到39）
_TEMP_NUM_RE = re.compile(
    r"(?:体温|发烧|发热|高热|低热|烧到|烧了)?\s*([34]\d(?:\.\d+)?)\s*(?:度半|℃|度|°C|°c)?|(?:体温|发烧|发热|烧到)\s*(38|39|40|41)\b"
)
# 文本口述极端体征正则
_TEXT_SPO2_RE = re.compile(r"(?:血氧|指脉氧|氧饱和度)\s*(?:只有|降到|低至|掉到|是|为|不到)?\s*(\d{2,3})\s*%?")
_TEXT_BP_RE = re.compile(r"(?:血压)\s*(?:高达|飙到|升到|冲到|是|为|测得)?\s*(\d{2,3})\s*[/／]\s*(\d{2,3})")
_TEXT_GLUCOSE_RE = re.compile(r"(?:血糖)\s*(?:只有|低至|降到|掉到|是|为|测得)?\s*(\d{1,2}(?:\.\d+)?)\s*(?:mmol/?L|毫摩尔)?", re.IGNORECASE)

_SPECIALTY_URGENT_IDS = {
    "yw_sudden_hearing_loss",
    "yw_dehydration",
    "yw_persistent_fever",
    "yw_persistent_fever_dyn",
    "yw_infant_fever",
    "yw_moderate_bleeding",
    "vt_infant_fever",
    "vt_high_fever",
}


def _keyword_present_positive(text: str, kw: str) -> bool:
    """判断关键词是否在文本中以肯定语气出现。

    v3 修复：改为取完整当前分句前缀（不再截断为固定 12 字符），
    避免长否定句“没有出现剧烈持续的胸口闷痛”漏判否定前缀而误报。
    """
    start = 0
    while True:
        idx = text.find(kw, start)
        if idx == -1:
            return False
        clause_prefix = _CLAUSE_SPLIT_RE.split(text[:idx])[-1]
        clause_clean = _NON_SYMPTOM_NEG_RE.sub("", clause_prefix)
        clause_clean = _TEMPORAL_NEG_RE.sub("", clause_clean)
        if not _NEGATION_CLAUSE_RE.search(clause_clean):
            return True
        start = idx + len(kw)


def _is_clause_negated_before(text: str, pos: int) -> bool:
    clause_prefix = _CLAUSE_SPLIT_RE.split(text[:pos])[-1]
    # 剔除“未满三月/未满3个月”等婴儿月龄定语，避免误当作体温否定词
    clause_clean = re.sub(r"未满(?:三|3)\s*个?月", "", clause_prefix)
    clause_clean = _NON_SYMPTOM_NEG_RE.sub("", clause_clean)
    clause_clean = _TEMPORAL_NEG_RE.sub("", clause_clean)
    return bool(_NEGATION_CLAUSE_RE.search(clause_clean))


def _extract_temps(text: str) -> list[float]:
    vals: list[float] = []
    for m in _TEMP_NUM_RE.finditer(text):
        if _is_clause_negated_before(text, m.start()):
            continue
        raw = m.group(1) or m.group(2)
        if not raw:
            continue
        try:
            v = float(raw)
        except ValueError:
            continue
        if "度半" in m.group(0) and "." not in raw:
            v += 0.5
        if 34.0 <= v <= 43.0:
            vals.append(v)
    return vals


def _has_infant_lt3m(text: str, profile: dict[str, Any] | None = None) -> bool:
    if profile:
        raw_months = profile.get("age_months")
        if raw_months is not None:
            try:
                if int(raw_months) < 3:
                    return True
            except (TypeError, ValueError):
                pass
    # 排除“持续2个月/已经2个月”等病程描述，只认年龄语境
    cleaned = re.sub(r"(?:持续|已经|了|近|有|大概|反复)\s*(?:[0-2]|[一二两])\s*个?月", "", text)
    cleaned = re.sub(r"(?:持续|已经|了|近|有|大概|反复)\s*\d{1,2}\s*天", "", cleaned)
    # 排除“未满三个月”里的“未”被当作否定词影响后续温度匹配
    for m in _INFANT_LT3M_RE.finditer(cleaned):
        days_s = m.group(2)
        if days_s and int(days_s) >= 90:
            continue
        token = m.group(0)
        # 避免把“1天”“2天”这种普通症状时长误认成婴儿日龄
        if days_s and not re.search(r"(天大|宝宝|婴儿|男婴|女婴|患儿|娃|新生儿)", cleaned[max(0, m.start() - 6) : m.end() + 4]):
            continue
        if m.group(1) and not re.search(r"(月大|月龄|宝宝|婴儿|男婴|女婴|患儿|娃|孩子|小孩)", cleaned[max(0, m.start() - 6) : m.end() + 4]):
            continue
        if token:
            return True
    return False


def classify_sublevel(
    triage_level: TriageLevel,
    hits: list[RedFlagHit],
    vitals: dict[str, Any] | None = None,
) -> str:
    """将主分级（RED/YELLOW/GREEN）细化为对齐 ESI/MTS 思路的 4 档处置标签。"""
    if triage_level == "RED":
        return "RED_IMMEDIATE"
    if triage_level == "YELLOW":
        if any(h.rule_id in _SPECIALTY_URGENT_IDS for h in hits):
            return "YELLOW_SPECIALTY_URGENT"
        if vitals and vitals.get("temperature_c"):
            try:
                if float(vitals["temperature_c"]) >= 39.5:
                    return "YELLOW_SPECIALTY_URGENT"
            except (TypeError, ValueError):
                pass
        return "YELLOW_PRIORITY"
    return "GREEN_ROUTINE"


class RedFlagChecker:
    """确定性急危规则检查器（参考 ESI / 急诊预检分诊分级原则，支持长分句否定与数值正则）。"""

    def __init__(self, rules_path: Path | None = None) -> None:
        self.rules_path = rules_path or _DEFAULT_RULES_PATH
        raw = yaml.safe_load(self.rules_path.read_text(encoding="utf-8")) or {}
        self.red_rules: list[dict[str, Any]] = raw.get("rules", [])
        self.yellow_rules: list[dict[str, Any]] = raw.get("yellow_rules", [])

    def _check_numeric_text(self, text: str, profile: dict[str, Any] | None = None) -> list[RedFlagHit]:
        hits: list[RedFlagHit] = []
        # 1. <3 月龄婴儿发热 ≥38.0℃（数值正则，覆盖 38.0 / 38度半 / 39.5 / 40℃ 等全部写法）
        if _has_infant_lt3m(text, profile):
            temps = _extract_temps(text)
            if any(t >= 38.0 for t in temps):
                peak = max(temps)
                hits.append(
                    RedFlagHit(
                        rule_id="rf_pediatric_infant_fever_num",
                        level="RED",
                        department="儿科急诊",
                        title="<3月龄婴儿发热（≥38.0℃）",
                        description=f"检测到未满 3 月龄婴儿体温达 {peak:.1f}℃，属高危信号，请立即前往儿科急诊评估。",
                    )
                )

        # 2. 文本口述极端血氧 <92%
        for m in _TEXT_SPO2_RE.finditer(text):
            if _is_clause_negated_before(text, m.start()):
                continue
            val = float(m.group(1))
            if 50 <= val < 92:
                hits.append(
                    RedFlagHit(
                        rule_id="rf_text_spo2_low",
                        level="RED",
                        department="急诊科",
                        title=f"口述血氧偏低（{int(val)}%）",
                        description="血氧饱和度低于 92%，存在低氧血症风险，请立即复测并急诊评估。",
                    )
                )
                break

        # 3. 文本口述血压危象 ≥180/120
        for m in _TEXT_BP_RE.finditer(text):
            if _is_clause_negated_before(text, m.start()):
                continue
            sbp, dbp = int(m.group(1)), int(m.group(2))
            if (sbp >= 180 and 100 <= dbp <= 200) or (dbp >= 120 and 100 <= sbp <= 300):
                hits.append(
                    RedFlagHit(
                        rule_id="rf_text_bp_crisis",
                        level="RED",
                        department="急诊科",
                        title=f"口述血压危象（{sbp}/{dbp}）",
                        description="血压达危象阈值（≥180/120），请立即静坐复测并急诊评估。",
                    )
                )
                break

        # 4. 文本口述严重低血糖 <3.0 mmol/L
        for m in _TEXT_GLUCOSE_RE.finditer(text):
            if _is_clause_negated_before(text, m.start()):
                continue
            g = float(m.group(1))
            if 0.5 <= g < 3.0 and ("mmol" in m.group(0).lower() or "血糖" in m.group(0)):
                hits.append(
                    RedFlagHit(
                        rule_id="rf_text_glucose_low",
                        level="RED",
                        department="急诊科",
                        title=f"口述严重低血糖（{g:.1f} mmol/L）",
                        description="血糖低于 3.0 mmol/L 属急危风险，请立即纠正并急诊评估。",
                    )
                )
                break

        return hits

    def check(self, text: str, profile: dict[str, Any] | None = None) -> tuple[TriageLevel, list[RedFlagHit]]:
        normalized = text.replace(" ", "").replace("\n", "")
        hits: list[RedFlagHit] = []

        for rule in self.red_rules:
            matched = False
            for group in rule.get("any_groups", []):
                all_of = group.get("all_of", [])
                if all_of and all(any(_keyword_present_positive(normalized, str(kw)) for kw in kw_set) for kw_set in all_of):
                    matched = True
                    break
            if matched:
                hits.append(
                    RedFlagHit(
                        rule_id=str(rule["id"]),
                        level="RED",
                        department=str(rule.get("department", "急诊科")),
                        title=str(rule["title"]),
                        description=str(rule.get("description", "")),
                    )
                )

        # 追加确定性数值正则检查（避免漏掉 39.x/40℃ 婴儿发热、口述低血氧、血压危象、低血糖）
        num_hits = self._check_numeric_text(normalized, profile)
        seen_ids = {h.rule_id for h in hits}
        for nh in num_hits:
            if nh.rule_id not in seen_ids:
                hits.append(nh)
                seen_ids.add(nh.rule_id)

        if hits:
            return "RED", hits

        for rule in self.yellow_rules:
            if any(_keyword_present_positive(normalized, str(kw)) for kw in rule.get("keywords", [])):
                hits.append(
                    RedFlagHit(
                        rule_id=str(rule["id"]),
                        level="YELLOW",
                        title=str(rule["title"]),
                        description=str(rule.get("title", "")),
                    )
                )

        # 动态正则：按分句匹配 “发热/发烧 3-10天” 且排除否定前缀
        if not hits:
            for clause in re.split(r"[，。；、,.;!?！？\s]+", normalized):
                if not clause:
                    continue
                m = _FEVER_DURATION_RE.search(clause)
                if m:
                    prefix = clause[: m.start()]
                    prefix = _NON_SYMPTOM_NEG_RE.sub("", prefix)
                    prefix = _TEMPORAL_NEG_RE.sub("", prefix)
                    if not _NEGATION_CLAUSE_RE.search(prefix):
                        hits.append(
                            RedFlagHit(
                                rule_id="yw_persistent_fever_dyn",
                                level="YELLOW",
                                title="持续发热超过 3 天",
                                description="发热持续 3 天及以上建议优先关注并复测体温。",
                            )
                        )
                        break

        if hits:
            return "YELLOW", hits
        return "GREEN", []

    def check_vitals(self, vitals: dict[str, Any] | None, profile: dict[str, Any] | None = None) -> tuple[TriageLevel, list[RedFlagHit]]:
        """确定性自测体征阈值筛查（0ms，不依赖 LLM）。"""
        if not vitals:
            return "GREEN", []

        hits: list[RedFlagHit] = []

        def _f(key: str) -> float | None:
            raw = vitals.get(key)
            if raw is None or str(raw).strip() == "":
                return None
            try:
                return float(raw)
            except (TypeError, ValueError):
                return None

        temp = _f("temperature_c")
        sbp = _f("systolic_bp")
        dbp = _f("diastolic_bp")
        hr = _f("heart_rate")
        spo2 = _f("spo2")
        rr = _f("respiratory_rate")
        glucose = _f("glucose_mmol")

        age_months: int | None = None
        if profile and profile.get("age_months") is not None:
            try:
                age_months = int(profile["age_months"])
            except (TypeError, ValueError):
                age_months = None

        if spo2 is not None:
            if spo2 < 92:
                hits.append(RedFlagHit(rule_id="vt_spo2_low", level="RED", department="急诊科", title="自测血氧偏低（<92%）", description="患者自测血氧饱和度低于 92%，存在低氧血症风险，请立即复测并急诊评估。"))
            elif spo2 <= 94:
                hits.append(RedFlagHit(rule_id="vt_spo2_border", level="YELLOW", title="自测血氧临界（92–94%）", description="建议诊室优先复测指脉氧。"))

        if sbp is not None or dbp is not None:
            if (sbp is not None and sbp >= 180) or (dbp is not None and dbp >= 120):
                hits.append(RedFlagHit(rule_id="vt_bp_crisis", level="RED", department="急诊科", title="自测血压显著升高（≥180/120）", description="自测血压达到危象阈值，请静坐复测并警惕头晕、胸痛或视物模糊，建议立即急诊评估。"))
            elif (sbp is not None and sbp < 85) or (sbp is not None and dbp is not None and sbp < 90 and dbp < 55):
                hits.append(RedFlagHit(rule_id="vt_bp_shock", level="RED", department="急诊科", title="自测血压明显偏低（休克风险）", description="自测血压显著偏低，若伴头晕、冷汗、眼前发黑请立即急诊评估。"))
            elif (sbp is not None and (sbp >= 160 or sbp < 90)) or (dbp is not None and (dbp >= 100 or dbp < 60)):
                hits.append(RedFlagHit(rule_id="vt_bp_abnormal", level="YELLOW", title="自测血压异常波动", description="建议诊室规范复测双侧血压。"))

        if temp is not None:
            if temp < 35.5:
                hits.append(RedFlagHit(rule_id="vt_hypothermia", level="YELLOW", title=f"自测体温偏低（{temp:.1f}℃）", description="体温低于 35.5℃，建议复测并排查测温误差或感染/低灌注风险。"))
            elif age_months is not None and age_months < 3 and temp >= 38.0:
                hits.append(RedFlagHit(rule_id="vt_infant_fever", level="RED", department="儿科急诊", title="<3月龄婴儿发热（≥38.0℃）", description="3月龄以下婴儿发热属高危信号，请立即前往儿科急诊评估。"))
            elif temp >= 39.5:
                hits.append(RedFlagHit(rule_id="vt_high_fever", level="YELLOW", title=f"自测高热（{temp:.1f}℃）", description="高热状态建议优先接诊并复测生命体征。"))

        if hr is not None and (age_months is None or age_months >= 144):
            if hr >= 130 or hr <= 45:
                hits.append(RedFlagHit(rule_id="vt_hr_abnormal", level="YELLOW", title=f"自测心率明显异常（{int(hr)} 次/分）", description="建议诊室复测脉搏并评估是否需心电图检查。"))

        if rr is not None and (age_months is None or age_months >= 144):
            if rr >= 28 or rr <= 10:
                hits.append(RedFlagHit(rule_id="vt_rr_abnormal", level="RED", department="急诊科", title=f"自测呼吸频率异常（{int(rr)} 次/分）", description="静息呼吸频率明显异常，请立即急诊评估。"))

        if glucose is not None:
            if glucose < 3.0:
                hits.append(RedFlagHit(rule_id="vt_glucose_low_crit", level="RED", department="急诊科", title=f"自测严重低血糖（{glucose:.1f} mmol/L）", description="血糖低于 3.0 mmol/L 属急危风险，请立即纠正并急诊评估。"))
            elif glucose < 3.9:
                hits.append(RedFlagHit(rule_id="vt_glucose_low", level="YELLOW", title=f"自测血糖偏低（{glucose:.1f} mmol/L）", description="建议复测并关注头晕、手抖、出冷汗等症状。"))
            elif glucose >= 16.7:
                hits.append(RedFlagHit(rule_id="vt_glucose_high", level="YELLOW", title=f"自测血糖显著升高（{glucose:.1f} mmol/L）", description="警惕酮症酸中毒风险，若伴恶心呕吐、腹痛或呼吸深快请立即急诊。"))

        if any(h.level == "RED" for h in hits):
            return "RED", hits
        if hits:
            return "YELLOW", hits
        return "GREEN", []
