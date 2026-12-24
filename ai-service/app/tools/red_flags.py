from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from app.schemas.intake import RedFlagHit, TriageLevel

_DEFAULT_RULES_PATH = Path(__file__).resolve().parent.parent / "rules" / "red_flags.yaml"
_NEGATION_CLAUSE_RE = re.compile(
    r"(无明显|无|没有|没出|也没|没|否认|未见|未伴|不伴|并未|未|不怎么)(?![^，。；,.;!?！？]*(?:但|却|可是|不过|然而|反而))"
)
# “没有缓解”“没好转”“没有改善”并非否定症状，不应用于屏蔽后续关键词
_NON_SYMPTOM_NEG_RE = re.compile(r"(没有|没|未)(缓解|好转|改善|退烧|止住|减轻|吃药|吃过药)")
_TEMPORAL_NEG_RE = re.compile(r"(昨天|之前|以前|平时|前几天)(?:都)?(?:无|没有|没|未)")
_FEVER_DURATION_RE = re.compile(r"(?:发热|发烧|高热|低热|烧了?).{0,6}(?:[3-9]|1\d|[三四五六七八九十])天")


def _keyword_present_positive(text: str, kw: str) -> bool:
    """判断关键词是否在文本中以肯定语气出现（过滤同一分句内的否定表述，但放行“但/今天/没缓解”等转折）。"""
    start = 0
    while True:
        idx = text.find(kw, start)
        if idx == -1:
            return False
        clause_start = max(0, idx - 12)
        clause = text[clause_start:idx]
        clause = re.split(r"[，。；、,.;!?！？]", clause)[-1]
        # 若只是“没有缓解/没吃药”这类非症状否定或“昨天没有”历史否定，不屏蔽当前词
        clause_clean = _NON_SYMPTOM_NEG_RE.sub("", clause)
        clause_clean = _TEMPORAL_NEG_RE.sub("", clause_clean)
        if not _NEGATION_CLAUSE_RE.search(clause_clean):
            return True
        start = idx + len(kw)


class RedFlagChecker:
    """确定性急危规则检查器（参考 ESI / 急诊预检分诊分级原则，支持中文否定词与口语变体）。"""

    def __init__(self, rules_path: Path | None = None) -> None:
        self.rules_path = rules_path or _DEFAULT_RULES_PATH
        raw = yaml.safe_load(self.rules_path.read_text(encoding="utf-8")) or {}
        self.red_rules: list[dict[str, Any]] = raw.get("rules", [])
        self.yellow_rules: list[dict[str, Any]] = raw.get("yellow_rules", [])

    def check(self, text: str) -> tuple[TriageLevel, list[RedFlagHit]]:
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

        # 动态正则：按分句匹配 “发热/发烧 3-10天” 且排除否定前缀（防“无发热，咳嗽三天”跨分句误报）
        if not hits:
            for clause in re.split(r"[，。；、,.;!?！？\s]+", normalized):
                if not clause:
                    continue
                m = _FEVER_DURATION_RE.search(clause)
                if m:
                    prefix = clause[max(0, m.start() - 6) : m.start()]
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
