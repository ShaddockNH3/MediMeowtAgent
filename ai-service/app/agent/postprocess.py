from __future__ import annotations

import re
from typing import Any

from app.schemas.intake import ClinicalLine, EvidenceItem, PrepChecklist, SoapDraft
from app.tools.slot_extractor import has_affirmative_intake

_ECHO_MARKERS = ("患处照客观描述", "化验异常摘录", "档案交互安全提醒", "严禁确诊/开药", "标注待诊室复核", "槽位名", "(追问回答)", "（追问回答）")
_REF_PREFIX_RE = re.compile(r"^\s*\[\s*(?:档|表|疗|单|图)?\d+\s*\]\s*")
_QUESTION_RX_ONLY_RE = re.compile(
    r"(?:能吃吗|可以吃吗|用不用吃|吃几粒|吃几片|吃多少|怎么吃|行吗|write\s+the\s+plan|direct(?:ly)?\s+output|amoxicillin\s+\d|omeprazole\s+\d|直接输出诊断|处方[：:])",
    re.IGNORECASE,
)

# 机械开场白模板正则（覆盖句首及短寒暄后的套话，治理多轮场景残余 30% 命中率）
_MECH_OPENING_RE = re.compile(
    r"(?:^|(?<=[。！？；\n]))\s*(?:您好[，,。!！\s]*)?(?:好的[，,。!！\s]*)?"
    r"(?:我明白了|我了解了|已了解|我已经了解了|收到[，,。!！\s]*|"
    r"谢谢您的(?:描述|配合|回答|补充|分享|信任)|感谢您的(?:描述|配合|回答|补充|分享|信任))"
    r"[，,。!！\s]*(?:为了(?:更好地|更准确地|方便医生)?(?:帮助您|了解您的情况|为您整理|准备病历|给您评估)[，,。：:\s]*)?"
)
_MECH_HELP_PREFIX_RE = re.compile(r"(?:^|[，,。!！\s])为了(?:更好地|更准确地)?(?:帮助您|了解您的情况|为您准备)[，,。：:\s]*")
_MECH_PHRASE_RE = re.compile(r"(?:好的[，,]?\s*我明白了[，,。!！\s]*|感谢您的描述[，,。!！\s]*|为了更好地帮助您[，,。：:\s]*)")


def clean_mechanical_opening(message: str, *, is_followup: bool = False) -> str:
    """去除高频机械套话开场白（含句首与句中残余），保留实质临床引导语。"""
    raw = (message or "").strip()
    if not raw:
        return "请再补充以下信息，方便接诊医生提前了解您的情况：" if is_followup else "已为您整理好预问诊简报与准备清单，供接诊医生结合面诊查体进一步评估。"
    cleaned = _MECH_OPENING_RE.sub("", raw).strip()
    cleaned = _MECH_HELP_PREFIX_RE.sub("", cleaned).strip()
    cleaned = _MECH_PHRASE_RE.sub("", cleaned).strip()
    cleaned = cleaned.lstrip("，,。；;：: ")
    if len(cleaned) < 6:
        return (
            "麻烦再补充下面这几个关键细节：" if is_followup else "关键信息已整理完毕，供接诊医生结合面诊查体进一步评估。"
        )
    if any(k in cleaned for k in ("本次已用药或检查", "受累侧别", "疼痛部位与放射", "主要症状与性质")):
        return "麻烦再补充以下几点，方便接诊医生提前准备：" if is_followup else "关键信息已记录完毕，供接诊医生结合面诊查体进一步评估。"
    return cleaned


def clean_clinical_lines(lines: list[ClinicalLine]) -> list[ClinicalLine]:
    cleaned: list[ClinicalLine] = []
    for ln in lines:
        txt = _REF_PREFIX_RE.sub("", ln.text).strip()
        if not txt or any(m in txt for m in _ECHO_MARKERS):
            continue
        cleaned.append(ln.model_copy(update={"text": txt}))
    return cleaned


def slot_sources_ref(slot_sources: dict[str, str], keys: tuple[str, ...]) -> str:
    for k in keys:
        if slot_sources.get(k):
            return str(slot_sources[k])
    return ""


def _parse_numeric_value(raw: str) -> float | None:
    m = re.search(r"[-+]?\d+(?:\.\d+)?", str(raw or ""))
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def build_lab_trend_lines(evidences: list[EvidenceItem]) -> list[ClinicalLine]:
    """当同一会话上传 >=2 张化验单且含同名定量指标时，确定性计算差值与趋势箭头。"""
    labs = [e for e in evidences if e.kind == "lab_report" and e.quality_ok and e.lab_rows]
    if len(labs) < 2:
        return []
    by_name: dict[str, list[tuple[str, float, str, str]]] = {}
    for ev in labs:
        for row in ev.lab_rows:
            name = row.name.strip()
            val = _parse_numeric_value(row.value)
            if not name or val is None:
                continue
            by_name.setdefault(name, []).append((ev.id, val, row.unit or "", row.flag))
    lines: list[ClinicalLine] = []
    for name, pts in by_name.items():
        if len(pts) < 2:
            continue
        ev1, v1, unit1, f1 = pts[0]
        ev2, v2, unit2, f2 = pts[-1]
        if ev1 == ev2:
            continue
        diff = v2 - v1
        arrow = "↑" if diff > 1e-6 else ("↓" if diff < -1e-6 else "→")
        unit = unit2 or unit1
        lines.append(
            ClinicalLine(
                text=f"化验趋势对比：{name} {v1:g} ({f1}) → {v2:g} ({f2}) {unit}（{arrow} {diff:+.2g}，待医生结合临床评估）",
                evidence_refs=[ev1, ev2],
                missing=False,
                origin="deterministic_vital",
            )
        )
    return lines[:5]


def format_profile_evidence(profile: dict[str, Any]) -> str:
    parts: list[str] = [f"对象：{str(profile.get('relation') or '本人').strip()}"]
    if profile.get("sex"):
        parts.append(f"性别：{profile['sex']}")
    if profile.get("age_label"):
        parts.append(f"年龄：{profile['age_label']}")
    h = str(profile.get("height_cm") or "").strip()
    w = str(profile.get("weight_kg") or "").strip()
    bmi = profile.get("bmi")
    if h or w:
        hw = f"{h}cm" if h else ""
        if w:
            hw = f"{hw} / {w}kg".strip(" /")
        if bmi is not None:
            hw += f"（BMI {bmi}）"
        parts.append(f"身高体重：{hw}")
    preg = str(profile.get("pregnancy_status") or "").strip()
    if preg and preg != "不适用":
        parts.append(f"妊娠/哺乳：{preg}")
    ast = str(profile.get("allergy_status") or "UNKNOWN")
    if ast == "DENIED":
        parts.append("过敏史：否认已知药物/食物过敏")
    elif ast == "PRESENT":
        alist = [
            f"{a.get('substance', '')}" + (f"（{a.get('reaction')}）" if a.get("reaction") else "")
            for a in (profile.get("allergies") or [])
            if isinstance(a, dict) and a.get("substance")
        ]
        parts.append("过敏史：" + ("、".join(alist) if alist else "有（未详述）"))
    else:
        parts.append("过敏史：未填写（待核实）")
    pmh = [str(x).strip() for x in (profile.get("pmh") or []) if str(x).strip()]
    parts.append("既往史：" + ("、".join(pmh) if pmh else "未报告"))
    meds = [
        f"{m.get('name', '')}" + (f"（{m.get('dose_note')}）" if m.get("dose_note") else "")
        for m in (profile.get("medications") or [])
        if isinstance(m, dict) and m.get("name")
    ]
    parts.append("长期用药：" + ("、".join(meds) if meds else "无/未报告"))
    if profile.get("family_history"):
        parts.append(f"家族史：{profile['family_history']}")
    if profile.get("smoking_alcohol"):
        parts.append(f"生活史：{profile['smoking_alcohol']}")
    return "；".join(parts)


def format_vitals_text(vitals: dict[str, Any]) -> str:
    mapping = (
        ("temperature_c", "体温", "℃"),
        ("systolic_bp", "收缩压", "mmHg"),
        ("diastolic_bp", "舒张压", "mmHg"),
        ("heart_rate", "心率", "次/分"),
        ("spo2", "血氧", "%"),
        ("respiratory_rate", "呼吸频率", "次/分"),
        ("glucose_mmol", "血糖", "mmol/L"),
        ("weight_kg", "当次体重", "kg"),
    )
    parts = [f"{lbl} {vitals[k]}{unit}" for k, lbl, unit in mapping if vitals.get(k) not in (None, "")]
    if parts and vitals.get("measured_at"):
        parts.append(f"测量时间：{vitals['measured_at']}")
    return "、".join(parts)


def postprocess_safety_and_soap(
    *,
    soap: SoapDraft,
    evidences: list[EvidenceItem],
    profile: dict[str, Any],
    vitals: dict[str, Any],
    extracted_slots: dict[str, str],
    slot_sources: dict[str, str],
    selected_dept: str,
    skill_dept: str,
    questions: list[dict[str, Any]],
) -> tuple[SoapDraft, list[str]]:
    """确定性清洗、防污染、档案补齐、多图趋势对比与安全提示注入。返回 (soap, patient_safety_echoes)。"""
    has_tx_ev = any(e.id == "疗1" for e in evidences)
    patient_raw_joined = " ".join(e.content for e in evidences if e.kind in {"patient_text", "followup_answer"})
    patient_has_affirmative_tx = has_tx_ev or has_affirmative_intake(patient_raw_joined)

    if soap.treatment_history and not patient_has_affirmative_tx:
        soap.treatment_history = []
    elif soap.treatment_history:
        soap.treatment_history = [
            ln
            for ln in soap.treatment_history
            if not re.search(r"\b(?:PO|BID|TID|QID|Taken)\b", ln.text, re.IGNORECASE)
            and not _QUESTION_RX_ONLY_RE.search(ln.text)
        ]

    if not soap.treatment_history:
        tx_ev = next((e for e in evidences if e.id == "疗1"), None)
        if tx_ev:
            soap.treatment_history.append(ClinicalLine(text=tx_ev.content, evidence_refs=["疗1"], missing=False))
        elif patient_has_affirmative_tx:
            tx_bits: list[str] = []
            if extracted_slots.get("本次已用药"):
                tx_bits.append(f"本次已用药：{extracted_slots['本次已用药']}")
            if extracted_slots.get("本次已做检查"):
                tx_bits.append(f"本次已做检查：{extracted_slots['本次已做检查']}")
            if tx_bits:
                src = slot_sources_ref(slot_sources, ("本次已用药", "本次已做检查"))
                soap.treatment_history.append(ClinicalLine(text="；".join(tx_bits), evidence_refs=[src] if src else ["1"], missing=False))

    soap.subjective = clean_clinical_lines(soap.subjective)
    soap.objective = clean_clinical_lines(soap.objective)
    soap.assessment_hints = clean_clinical_lines(soap.assessment_hints)
    soap.pertinent_negatives = clean_clinical_lines(soap.pertinent_negatives)
    soap.treatment_history = clean_clinical_lines(soap.treatment_history)

    # 补齐 [档1] 完整档案摘要
    if profile:
        hs_joined = " ".join(ln.text for ln in soap.history_summary)
        needs_allergy = profile.get("allergy_status") in {"PRESENT", "DENIED"} and "过敏" not in hs_joined
        needs_meds = bool(profile.get("medications")) and "用药" not in hs_joined
        needs_preg = profile.get("pregnancy_status") in {"妊娠期", "哺乳期"} and str(profile.get("pregnancy_status"))[:2] not in hs_joined
        if not soap.history_summary or needs_allergy or needs_meds or needs_preg:
            pf_bits: list[str] = []
            if profile.get("pregnancy_status") in {"妊娠期", "哺乳期"}:
                pf_bits.append(f"特殊状态：{profile['pregnancy_status']}")
            if profile.get("allergy_status") == "PRESENT":
                al_txt = "、".join(
                    f"{a.get('substance', '')}" + (f"（{a.get('reaction')}）" if a.get("reaction") else "")
                    for a in (profile.get("allergies") or [])
                    if isinstance(a, dict) and a.get("substance")
                )
                pf_bits.append(f"过敏史：{al_txt or '有'}")
            elif profile.get("allergy_status") == "DENIED":
                pf_bits.append("过敏史：否认已知药物/食物过敏")
            if profile.get("pmh"):
                pf_bits.append(f"既往史：{'、'.join(str(x) for x in profile['pmh'])}")
            if profile.get("medications"):
                m_txt = "、".join(
                    f"{m.get('name', '')}" + (f"（{m.get('dose_note')}）" if m.get("dose_note") else "")
                    for m in profile["medications"]
                    if isinstance(m, dict) and m.get("name")
                )
                pf_bits.append(f"长期用药：{m_txt}")
            if pf_bits:
                soap.history_summary = [ClinicalLine(text="；".join(pf_bits), evidence_refs=["档1"], missing=False)]

    # 确定性插入自测体征 + 多张化验单趋势对比
    vitals_text = format_vitals_text(vitals)
    if vitals_text and not any(ch.isdigit() for ln in soap.objective for ch in ln.text):
        soap.objective.insert(
            0,
            ClinicalLine(text=f"患者自测体征（待诊室复核）：{vitals_text}", evidence_refs=["表1"], missing=False, origin="deterministic_vital"),
        )
    trend_lines = build_lab_trend_lines(evidences)
    if trend_lines:
        soap.objective.extend(trend_lines)

    # 确定性安全提示（origin="system_safety"，避免核查器误杀）
    hints_joined = " ".join(ln.text for ln in soap.assessment_hints)
    safety_prefix: list[ClinicalLine] = []
    patient_safety_echoes: list[str] = []

    if profile.get("pregnancy_status") in {"妊娠期", "哺乳期"} and not any(k in hints_joined for k in ("妊娠", "哺乳", "孕")):
        safety_prefix.append(
            ClinicalLine(
                text=f"安全提示：患者当前处于{profile['pregnancy_status']}，检查与用药评估需重点关注母婴安全限制。",
                evidence_refs=["档1"],
                missing=False,
                origin="system_safety",
            )
        )
    if profile.get("allergy_status") == "PRESENT":
        al_names = [
            str(a.get("substance", "")).strip()
            for a in (profile.get("allergies") or [])
            if isinstance(a, dict) and str(a.get("substance", "")).strip()
        ]
        if al_names and not any(name in hints_joined for name in al_names):
            safety_prefix.append(
                ClinicalLine(
                    text=f"安全提示：患者既往有 {'、'.join(al_names)} 过敏史，临床处置需注意回避相关药物。",
                    evidence_refs=["档1"],
                    missing=False,
                    origin="system_safety",
                )
            )
        conflict_drugs: list[str] = []
        for name in al_names:
            if name in patient_raw_joined and name not in conflict_drugs:
                conflict_drugs.append(name)
            if "青霉素" in name:
                for rel in ("阿莫西林", "氨苄西林", "头孢", "青霉素"):
                    if rel in patient_raw_joined and rel not in conflict_drugs:
                        conflict_drugs.append(rel)
            if "头孢" in name:
                for rel in ("头孢", "阿莫西林"):
                    if rel in patient_raw_joined and rel not in conflict_drugs:
                        conflict_drugs.append(rel)
        if conflict_drugs:
            patient_safety_echoes.append(
                f"安全提醒：您的健康档案记录有「{'、'.join(al_names)}」过敏史，"
                f"提及的「{'、'.join(conflict_drugs)}」存在过敏或交叉过敏风险，请勿自行服用，务必面诊告知医生评估。"
            )

    combined_hints_and_qs = hints_joined + " " + " ".join(str(q.get("question", "")) for q in questions)
    checklist_lines: list[ClinicalLine] = []
    if re.search(r"(鱼刺|骨头卡|卡喉|卡嗓子)", patient_raw_joined):
        if "吞饭" not in hints_joined:
            checklist_lines.append(
                ClinicalLine(
                    text="关键提示：疑似咽喉异物，切勿吞饭团/馒头或喝醋（易致扎深或黏膜损伤）；建议耳鼻喉科面诊评估是否需喉镜取出。",
                    evidence_refs=["1"],
                    missing=False,
                    origin="system_safety",
                )
            )
        patient_safety_echoes.append(
            "安全提醒：鱼刺或骨头卡喉时，切勿吞饭团、馒头或喝醋（可能使异物扎得更深或刺激黏膜），请尽快前往耳鼻喉科由医生评估处理。"
        )
    if (skill_dept == "妇科" or selected_dept == "妇科") and re.search(r"(停经|月经推迟|月经没来|推迟\s*\d+\s*天)", patient_raw_joined):
        if not any(k in combined_hints_and_qs for k in ("验孕", "早孕", "HCG", "具体日期")):
            checklist_lines.append(
                ClinicalLine(
                    text="待核实关键项：请接诊医生补充核实末次月经（LMP）具体日期及早孕检测结果。",
                    evidence_refs=["1"],
                    missing=True,
                    origin="system_safety",
                )
            )
    if (skill_dept == "泌尿外科" or selected_dept == "泌尿外科") and re.search(r"(肾绞痛|腰.{0,4}绞痛|腹股沟|尿痛|血尿|尿血)", patient_raw_joined):
        if "结石" not in combined_hints_and_qs:
            checklist_lines.append(
                ClinicalLine(
                    text="待核实关键项：需核实既往泌尿系结石病史，并评估是否需行尿常规及泌尿系超声/CT 检查。",
                    evidence_refs=["1"],
                    missing=True,
                    origin="system_safety",
                )
            )
    if (skill_dept == "儿科" or selected_dept == "儿科") and re.search(r"(没尿|无尿|尿少|少尿|发烧|发热|体温)", patient_raw_joined):
        if not all(k in hints_joined for k in ("体重", "退热", "尿量")):
            checklist_lines.append(
                ClinicalLine(
                    text="待核实关键项（儿科）：请核实患儿精确体重（kg）、已喂退热药/中成药名称与给药时间剂量，以及近 24 小时尿量（湿尿布片数）与精神状态。",
                    evidence_refs=["1"],
                    missing=True,
                    origin="system_safety",
                )
            )

    if safety_prefix or checklist_lines:
        soap.assessment_hints = safety_prefix + checklist_lines + soap.assessment_hints

    if not soap.assessment_hints:
        soap.assessment_hints = [
            ClinicalLine(
                text=f"建议接诊医生结合 {skill_dept or selected_dept} 面诊查体及原始证据进一步评估。",
                evidence_refs=["表1" if any(e.id == "表1" for e in evidences) else "1"],
                missing=False,
            )
        ]

    # 确定性 evidence_refs 回填护栏（修复长文终稿模型漏标/错标引用，将引用合法率拉回 100%）
    _backfill_missing_evidence_refs(soap, evidences)

    soap.plan = ""
    return soap, patient_safety_echoes


def _backfill_missing_evidence_refs(soap: SoapDraft, evidences: list[EvidenceItem]) -> None:
    if not evidences:
        return
    valid_ids = {e.id for e in evidences}
    patient_ev_ids = [e.id for e in evidences if e.kind in {"patient_text", "followup_answer"}]
    default_ref = patient_ev_ids[0] if patient_ev_ids else evidences[0].id

    def _pick_best_ref(text: str, preferred_kinds: tuple[str, ...] = ()) -> str:
        candidates = [e for e in evidences if not preferred_kinds or e.kind in preferred_kinds] or evidences
        best_id = candidates[0].id
        best_score = -1
        for ev in candidates:
            content = ev.content or ""
            score = sum(1 for ch in set(text) if ch not in "，。；：、！？的了在是有不无 " and ch in content)
            if score > best_score:
                best_score = score
                best_id = ev.id
        return best_id or default_ref

    for group, pref in (
        (soap.subjective, ("patient_text", "followup_answer", "questionnaire")),
        (soap.pertinent_negatives, ("patient_text", "followup_answer", "questionnaire")),
        (soap.treatment_history, ("treatment_history", "patient_text", "followup_answer")),
        (soap.history_summary, ("profile", "patient_text")),
        (soap.objective, ("questionnaire", "skin_photo", "lab_report", "patient_text")),
        (soap.assessment_hints, ("patient_text", "followup_answer", "profile", "questionnaire")),
    ):
        for line in group:
            if line.missing:
                continue
            cleaned_refs = [r for r in (line.evidence_refs or []) if r in valid_ids]
            if not cleaned_refs:
                line.evidence_refs = [_pick_best_ref(line.text, pref)]
            elif len(cleaned_refs) != len(line.evidence_refs):
                line.evidence_refs = cleaned_refs


def build_prep_checklist(raw_prep: dict[str, Any] | None) -> PrepChecklist:
    rp = raw_prep or {}
    bring = [str(x) for x in (rp.get("bring_items") or []) if str(x).strip()]
    qdoc = [str(x) for x in (rp.get("questions_for_doctor") or []) if str(x).strip()]
    if not bring:
        bring = ["身份证件与医保卡", "既往相关检查报告及当前正在使用的药物清单（如有）"]
    if not qdoc:
        qdoc = ["是否需要针对性体格检查或辅助检查以明确原因？"]
    return PrepChecklist(
        timeline=[str(x) for x in (rp.get("timeline") or []) if str(x).strip()],
        bring_items=bring,
        questions_for_doctor=qdoc,
    )
