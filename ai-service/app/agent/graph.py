from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from app.agent.verifier import sanitize_soap_draft, verify_soap_draft
from app.gateway.redact import redact_pii
from app.gateway.router import LLMGateway, ProviderConfig
from app.schemas.intake import (
    ClinicalLine,
    EvidenceItem,
    FollowupQuestion,
    IntakeTurnResult,
    PrepChecklist,
    RedFlagHit,
    SlotCoverageItem,
    SoapDraft,
    TraceEvent,
    TriageLevel,
)
from app.tools.guard import run_guard_classify
from app.tools.media import analyze_attachment, extract_json_object
from app.tools.red_flags import RedFlagChecker
from app.tools.skills_loader import DepartmentSkill, SkillRegistry
from app.tools.slot_extractor import extract_deterministic_slots, has_affirmative_intake


class RawAttachment(TypedDict):
    id: str
    filename: str
    kind: str
    mime_type: str
    content: bytes


class IntakeState(TypedDict, total=False):
    request_id: str
    session_id: str
    selected_department: str
    patient_text: str
    redacted_text: str
    redacted_count: int
    history_text: str
    attachments: list[RawAttachment]
    followup_round: int
    max_followup_rounds: int
    evidences: list[dict[str, Any]]
    profile_snapshot: dict[str, Any]
    vitals: dict[str, Any]
    questionnaire: dict[str, str]
    visit_type: str
    prior_meds: str
    prior_exams: str
    ice_concern: str
    force_complete: bool
    extracted_slots: dict[str, str]
    slot_sources: dict[str, str]
    asked_slots: list[str]
    skill_required_slots: list[str]
    triage_level: TriageLevel
    red_flags: list[dict[str, Any]]
    skill_dept: str
    matched_dept: str
    skill_path: str
    skill_body: str
    suggested_department: str
    department_match: bool
    need_followup: bool
    assistant_message: str
    followup_questions: list[dict[str, Any]]
    soap: dict[str, Any]
    prep_checklist: dict[str, Any]
    verification: dict[str, Any]
    revision_count: int
    provider_used: str
    model_used: str
    status: str
    error_note: str | None
    trace: list[dict[str, Any]]
    override_provider: ProviderConfig | None
    guard_mode: str
    guard_provider_runtime: ProviderConfig | None
    guard_suggested_dept: str
    guard_risk_tags: list[str]


EventCallback = Callable[[TraceEvent], None]
# 仅匹配明确患儿语义，避免“持续3个月”“陪爸爸看高血压，我是他儿子”“我女儿28岁”误判为儿科
_PEDIATRIC_RE = re.compile(
    r"(宝宝|小孩|儿童|患儿|婴儿|新生儿|幼儿|小儿|满月|百天|婴幼儿|"
    r"(?:宝宝|孩子|患儿|男婴|女婴|儿子|女儿)\s*(?:\d{1,2}\s*岁|\d{1,2}\s*个?月)|"
    r"(?<!持续)(?<!已经)(?<!了)(?<!近)(?<!有)(?<!大概)\b(?:[1-9]|1[0-9]|2\d|3[0-5])\s*个月(?:大|龄))"
)
_ADULT_AGE_RE = re.compile(r"(?:今年|年龄|患者|他|她|我爸|我妈|爸爸|妈妈|老人)\s*(?:1[4-9]|[2-9]\d|1\d\d)\s*岁")


class MedMindIntakeAgent:
    """
    MedMind v2 预问诊编排器（LangGraph 状态机）：
      1. privacy_redact        -> 外发前脱敏隐私字段
      2. check_red_flags       -> 确定性急危规则检查（命中 RED 立即旁路）
      3. inspect_attachments   -> 图片预检、体表照客观观察 / 化验单 OCR 提取 / 无关图拒识
      4. load_dept_skill       -> 按需读取科室 SKILL.md
      5. analyze_and_route     -> 抽取信息并判断：需要追问（1-2 句）还是生成草稿
      6. verify_draft          -> 独立核查：合规禁词 / 证据引用 / Plan 留白（不通过打回 1 次）
    """

    def __init__(
        self,
        gateway: LLMGateway,
        red_flags: RedFlagChecker | None = None,
        skills: SkillRegistry | None = None,
        guard_provider: ProviderConfig | None = None,
    ) -> None:
        self.gateway = gateway
        self.red_flags = red_flags or RedFlagChecker()
        self.skills = skills or SkillRegistry()
        self.guard_provider = guard_provider
        self._event_cb: EventCallback | None = None
        self.graph = self._compile()

    def _emit(self, state: IntakeState, node: str, status: str, t0: float, summary: str, detail: dict[str, object] | None = None) -> None:
        trace_list = list(state.get("trace", []))
        evt = TraceEvent(
            step=f"{len(trace_list) + 1:02d}",
            node=node,
            status=status,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            summary=summary,
            detail=detail or {},
        )
        trace_list.append(evt.model_dump())
        state["trace"] = trace_list
        if self._event_cb:
            self._event_cb(evt)

    def _compile(self) -> Any:
        g: StateGraph = StateGraph(IntakeState)
        g.add_node("privacy_redact", self._node_redact)
        g.add_node("check_red_flags", self._node_red_flags)
        g.add_node("guard_classify", self._node_guard_classify)
        g.add_node("escalate_red_flag", self._node_escalate)
        g.add_node("inspect_attachments", self._node_attachments)
        g.add_node("load_dept_skill", self._node_load_skill)
        g.add_node("analyze_and_draft", self._node_analyze_and_draft)
        g.add_node("verify_draft", self._node_verify)

        g.set_entry_point("privacy_redact")
        g.add_edge("privacy_redact", "check_red_flags")
        g.add_conditional_edges(
            "check_red_flags",
            lambda s: "red"
            if s.get("triage_level") == "RED"
            else (
                "guard"
                if (s.get("guard_provider_runtime") is not None and s.get("guard_mode", "off") != "off")
                else "continue"
            ),
            {
                "red": "escalate_red_flag",
                "guard": "guard_classify",
                "continue": "inspect_attachments",
            },
        )
        g.add_conditional_edges(
            "guard_classify",
            lambda s: "red" if s.get("triage_level") == "RED" else "continue",
            {"red": "escalate_red_flag", "continue": "inspect_attachments"},
        )
        g.add_edge("escalate_red_flag", END)
        g.add_edge("inspect_attachments", "load_dept_skill")
        g.add_edge("load_dept_skill", "analyze_and_draft")
        g.add_conditional_edges(
            "analyze_and_draft",
            lambda s: "verify" if s.get("status") in {"COMPLETED", "DEPARTMENT_MISMATCH"} else "done",
            {"verify": "verify_draft", "done": END},
        )
        g.add_conditional_edges(
            "verify_draft",
            lambda s: "revise" if (not s.get("verification", {}).get("passed", True) and s.get("revision_count", 0) < 1) else "done",
            {"revise": "analyze_and_draft", "done": END},
        )
        return g.compile()

    @staticmethod
    def _format_profile_evidence(profile: dict[str, Any]) -> str:
        parts: list[str] = []
        rel = str(profile.get("relation") or "本人").strip()
        parts.append(f"对象：{rel}")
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

    @staticmethod
    def _format_vitals_text(vitals: dict[str, Any]) -> str:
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

    def _node_redact(self, state: IntakeState) -> IntakeState:
        t0 = time.perf_counter()
        evs = list(state.get("evidences", []))
        slots = dict(state.get("extracted_slots", {}))
        slot_sources = dict(state.get("slot_sources", {}))
        total_redacted = 0

        # L1 常驻健康档案快照 [档1]（仅含脱敏临床信息，自动填充过敏/既往史/年龄槽位）
        profile = state.get("profile_snapshot") or {}
        if profile and not any(e.get("id") == "档1" for e in evs):
            profile_text = self._format_profile_evidence(profile)
            masked_pf, cnt = redact_pii(profile_text)
            total_redacted += cnt
            evs.insert(
                0,
                EvidenceItem(
                    id="档1",
                    kind="profile",
                    label="常驻健康档案快照（脱敏）",
                    content=masked_pf,
                ).model_dump(),
            )
            ast = str(profile.get("allergy_status") or "UNKNOWN")
            if ast == "DENIED":
                slots.setdefault("过敏史", "否认已知过敏")
                slot_sources.setdefault("过敏史", "档1")
            elif ast == "PRESENT":
                subs = "、".join(str(a.get("substance", "")) for a in (profile.get("allergies") or []) if isinstance(a, dict) and a.get("substance"))
                if subs:
                    slots.setdefault("过敏史", subs)
                    slot_sources.setdefault("过敏史", "档1")
            if profile.get("age_label"):
                slots.setdefault("年龄", str(profile["age_label"]))
                slot_sources.setdefault("年龄", "档1")
            if profile.get("pmh"):
                slots.setdefault("既往慢病史", "、".join(str(x) for x in profile["pmh"]))
                slot_sources.setdefault("既往慢病史", "档1")

        # L2 当次自测体征 + 结构化轻问卷 [表1]
        questionnaire = state.get("questionnaire") or {}
        vitals = state.get("vitals") or {}
        if (questionnaire or vitals) and not any(e.get("id") == "表1" for e in evs):
            parts: list[str] = []
            for k, v in questionnaire.items():
                key = str(k).strip()
                val = str(v).strip()
                if not key or not val:
                    continue
                masked_val, cnt = redact_pii(val)
                total_redacted += cnt
                parts.append(f"{key}：{masked_val}")
                slots.setdefault(key, masked_val)
                slot_sources.setdefault(key, "表1")
            vitals_text = self._format_vitals_text(vitals)
            if vitals_text:
                parts.append(f"自测体征（待诊室复核）：{vitals_text}")
                if vitals.get("temperature_c") not in (None, ""):
                    slots.setdefault("体温情况", f"{vitals['temperature_c']}℃（自测）")
                    slot_sources.setdefault("体温情况", "表1")
            if parts:
                insert_pos = 1 if any(e.get("id") == "档1" for e in evs) else 0
                evs.insert(
                    insert_pos,
                    EvidenceItem(
                        id="表1",
                        kind="questionnaire",
                        label="当次轻问卷与自测体征",
                        content="；".join(parts),
                    ).model_dump(),
                )

        # L2.5 本次诊疗经过与患者核心诉求 [疗1]（来自 IMCS-21 实证：58.8% 患者自报已用药，60.1% 必问检查）
        prior_meds = str(state.get("prior_meds") or "").strip()
        prior_exams = str(state.get("prior_exams") or "").strip()
        ice_concern = str(state.get("ice_concern") or "").strip()
        tx_parts: list[str] = []
        if prior_meds:
            m_val, cnt = redact_pii(prior_meds)
            total_redacted += cnt
            tx_parts.append(f"本次已用药/涂药：{m_val}")
            slots.setdefault("本次已用药", m_val)
            slot_sources.setdefault("本次已用药", "疗1")
        if prior_exams:
            e_val, cnt = redact_pii(prior_exams)
            total_redacted += cnt
            tx_parts.append(f"本次已做检查：{e_val}")
            slots.setdefault("本次已做检查", e_val)
            slot_sources.setdefault("本次已做检查", "疗1")
        if ice_concern:
            i_val, cnt = redact_pii(ice_concern)
            total_redacted += cnt
            tx_parts.append(f"患者担忧/就诊期望(ICE)：{i_val}")
        if tx_parts and not any(e.get("id") == "疗1" for e in evs):
            evs.append(
                EvidenceItem(
                    id="疗1",
                    kind="treatment_history",
                    label="本次诊疗经过与核心诉求",
                    content="；".join(tx_parts),
                ).model_dump()
            )

        raw = state.get("patient_text", "")
        redacted, n = redact_pii(raw)
        total_redacted += n
        state["redacted_text"] = redacted
        state["redacted_count"] = state.get("redacted_count", 0) + total_redacted

        if redacted.strip():
            msg_count = sum(1 for e in evs if e.get("kind") in {"patient_text", "followup_answer"})
            ev_id = str(msg_count + 1)
            ev_kind = "patient_text" if msg_count == 0 else "followup_answer"
            evs.append(
                EvidenceItem(
                    id=ev_id,
                    kind=ev_kind,
                    label="患者原话" if msg_count == 0 else "追问回答",
                    content=redacted.strip(),
                ).model_dump()
            )
            # 确定性前置抽槽（0ms）：提取已明确说出的时长/体温/年龄/部位/药名/否认症状，防重复追问
            det_slots = extract_deterministic_slots(redacted.strip())
            for dk, dv in det_slots.items():
                if dk not in slots or not str(slots[dk]).strip():
                    slots[dk] = dv
                    slot_sources[dk] = ev_id
            # 确定性解析结构化追问回答（如 "是否伴痒痛或渗出：有痒痛"）
            if ev_kind == "followup_answer" or state.get("followup_round", 0) > 0:
                for seg in re.split(r"[；;\n]+", redacted.strip()):
                    m = re.match(r"^\s*([^\s:：]{2,20})\s*[:：]\s*(.+?)\s*$", seg)
                    if m:
                        s_key, s_val = m.group(1).strip(), m.group(2).strip()
                        if s_key and s_val:
                            slots[s_key] = s_val
                            slot_sources[s_key] = ev_id
        state["evidences"] = evs
        state["extracted_slots"] = slots
        state["slot_sources"] = slot_sources
        self._emit(state, "privacy_redact", "已脱敏" if total_redacted else "无需脱敏", t0, f"脱敏敏感字段 {total_redacted} 处。")
        return state

    def _node_red_flags(self, state: IntakeState) -> IntakeState:
        t0 = time.perf_counter()
        combined = " ".join(
            e.get("content", "")
            for e in state.get("evidences", [])
            if e.get("kind") != "profile"  # 既往过敏史文字不误触发急性过敏红旗
        )
        lvl_txt, hits_txt = self.red_flags.check(combined)
        lvl_vt, hits_vt = self.red_flags.check_vitals(state.get("vitals"), state.get("profile_snapshot"))
        all_hits = hits_txt + hits_vt
        if any(h.level == "RED" for h in all_hits):
            lvl: TriageLevel = "RED"
        elif any(h.level == "YELLOW" for h in all_hits):
            lvl = "YELLOW"
        else:
            lvl = "GREEN"
        state["triage_level"] = lvl
        state["red_flags"] = [h.model_dump() for h in all_hits]
        summary = f"级别 {lvl}" + (f"，命中 {all_hits[0].title}" if all_hits else "，未命中急危规则")
        self._emit(state, "check_red_flags", "命中急危" if lvl == "RED" else ("优先关注" if lvl == "YELLOW" else "未命中"), t0, summary)
        return state

    def _node_guard_classify(self, state: IntakeState) -> IntakeState:
        """可选前置语义守卫（支持热配置 4 档模式）：
        - off：不执行；
        - shadow：影子观测，仅写 Trace 对比记录，不拦截、不传错科提示；
        - dept_only：仅传递错科建议，不触发急危旁路或升级 YELLOW；
        - assist：协同防御（L1+L2+L3），命中 RED 旁路云端，非 RED 仍继续过云端 L3 复核。
        """
        guard_cfg = state.get("guard_provider_runtime")
        mode = str(state.get("guard_mode") or "off")
        if guard_cfg is None or mode == "off":
            return state
        t0 = time.perf_counter()
        patient_evs = [
            e.get("content", "")
            for e in state.get("evidences", [])
            if e.get("kind") in {"patient_text", "followup_answer", "questionnaire"}
        ]
        source_text = " ".join(x for x in patient_evs if x).strip()
        if not guard_cfg.redact_pii and len(patient_evs) <= 1 and (state.get("patient_text") or "").strip():
            source_text = (state.get("patient_text") or "").strip()

        decision, elapsed_ms, err = run_guard_classify(
            self.gateway,
            guard_cfg,
            patient_text=source_text,
            selected_department=state.get("selected_department", ""),
            department_options=self.skills.list_departments(),
        )
        if decision is None:
            self._emit(state, "guard_classify", "降级跳过", t0, f"守卫未生效（{err or 'unknown'}），继续主流程。")
            return state

        detail = {
            "mode": mode,
            "model": guard_cfg.model,
            "triage_level": decision.triage_level,
            "suggested_department": decision.suggested_department,
            "department_match": decision.department_match,
            "risk_tags": list(decision.risk_tags),
        }
        if mode == "shadow":
            hint = f"影子观测：级别 {decision.triage_level}"
            if decision.suggested_department:
                hint += f"，推荐「{decision.suggested_department}」"
            self._emit(state, "guard_classify", "影子观测", t0, f"{hint}（{elapsed_ms}ms，不拦截）", detail=detail)
            return state

        state["guard_suggested_dept"] = decision.suggested_department
        state["guard_risk_tags"] = list(decision.risk_tags)
        if mode == "dept_only":
            hint = f"仅错科提示：推荐「{decision.suggested_department or '未指定'}」"
            self._emit(state, "guard_classify", "错科提示", t0, f"{hint}（{elapsed_ms}ms，急诊由 L1+L3 负责）", detail=detail)
            return state

        if decision.triage_level == "RED":
            title = decision.red_flag_title or "守卫语义识别高危信号"
            hit = RedFlagHit(
                rule_id="guard_semantic_red",
                level="RED",
                department="急诊科",
                title=title,
                description=decision.red_flag_reason or "前置守卫小模型提示存在急危风险，建议立即急诊评估。",
            )
            state["triage_level"] = "RED"
            hits = list(state.get("red_flags") or [])
            hits.append(hit.model_dump())
            state["red_flags"] = hits
            self._emit(state, "guard_classify", "命中急危", t0, f"{title}（{elapsed_ms}ms，旁路云端）", detail=detail)
            return state

        if decision.triage_level == "YELLOW" and state.get("triage_level") == "GREEN":
            state["triage_level"] = "YELLOW"
        hint = f"级别 {decision.triage_level}"
        if decision.suggested_department:
            hint += f"，推荐「{decision.suggested_department}」"
        if decision.risk_tags:
            hint += f"，标签：{'/'.join(decision.risk_tags[:3])}"
        self._emit(state, "guard_classify", "通过", t0, f"{hint}（{elapsed_ms}ms）", detail=detail)
        return state

    def _node_escalate(self, state: IntakeState) -> IntakeState:
        t0 = time.perf_counter()
        hits = [RedFlagHit(**h) for h in state.get("red_flags", [])]
        evs = [EvidenceItem(**e) for e in state.get("evidences", [])]
        patient_evs = [e for e in evs if e.kind in {"patient_text", "followup_answer"} and e.content.strip()]
        table_ev = next((e for e in evs if e.id == "表1"), None)
        first_ref = patient_evs[0].id if patient_evs else (table_ev.id if table_ev else (evs[0].id if evs else "1"))
        subj_text = patient_evs[0].content if patient_evs else (state.get("redacted_text", "").strip() or (table_ev.content if table_ev else ""))
        titles = "、".join(h.title for h in hits)
        state["status"] = "RED_FLAG_ESCALATED"
        state["suggested_department"] = hits[0].department if hits else "急诊科"
        state["department_match"] = True
        state["followup_questions"] = []
        state["assistant_message"] = (
            f"检测到高危症状信号（{titles}），已暂停常规追问。"
            "请立即前往医院急诊分诊台或拨打 120 寻求现场医疗救助。"
        )
        obj_lines: list[ClinicalLine] = []
        vitals_text = self._format_vitals_text(state.get("vitals") or {})
        if vitals_text:
            obj_lines.append(
                ClinicalLine(
                    text=f"患者自测体征（待诊室复核）：{vitals_text}",
                    evidence_refs=["表1"],
                    missing=False,
                    origin="deterministic_vital",
                )
            )
        cc_text = (patient_evs[0].content[:40] if patient_evs else (titles[:40] or "急危信号待评估")).strip()
        soap = SoapDraft(
            chief_complaint=cc_text,
            subjective=[ClinicalLine(text=subj_text, evidence_refs=[first_ref])] if subj_text else [],
            objective=obj_lines,
            assessment_hints=[ClinicalLine(text=f"触发急危规则：{titles}，已向患者发出急诊分诊提示。", evidence_refs=[first_ref], origin="system_safety")],
            plan="",
            missing_info=["需急诊医护现场评估生命体征"],
        )
        state["soap"] = soap.model_dump()
        state["prep_checklist"] = PrepChecklist(
            timeline=[e.content for e in (patient_evs or evs)[:3]],
            bring_items=["身份证件与医保卡", "既往慢病用药清单（如有）"],
            questions_for_doctor=["请现场急诊医护立即分诊评估"],
        ).model_dump()
        self._emit(state, "escalate_red_flag", "已升级", t0, f"旁路常规追问，建议急诊（{titles}）。")
        return state

    def _node_attachments(self, state: IntakeState) -> IntakeState:
        attachments = state.get("attachments", [])
        if not attachments:
            return state
        evs = list(state.get("evidences", []))
        override = state.get("override_provider")
        for att in attachments:
            t0 = time.perf_counter()
            ev_id = att.get("id") or (f"单{len(evs)+1}" if att.get("kind") == "lab_report" else f"图{len(evs)+1}")
            try:
                item, redacted_n, prov, model = analyze_attachment(
                    self.gateway,
                    ev_id=ev_id,
                    filename=att.get("filename", "upload.jpg"),
                    kind=att.get("kind", "skin_photo"),
                    mime_type=att.get("mime_type", "image/jpeg"),
                    content=att.get("content", b""),
                    override=override,
                )
                state["redacted_count"] = state.get("redacted_count", 0) + redacted_n
                if prov:
                    state["provider_used"] = prov
                    state["model_used"] = model
                evs.append(item.model_dump())
                st = "完成" if item.quality_ok else "已拒识"
                self._emit(
                    state,
                    "parse_lab_report" if att.get("kind") == "lab_report" else "inspect_image",
                    st,
                    t0,
                    item.content[:80],
                )
            except Exception as exc:  # noqa: BLE001
                err_item = EvidenceItem(
                    id=ev_id,
                    kind="lab_report" if att.get("kind") == "lab_report" else "skin_photo",
                    label=f"{att.get('filename', 'upload')}（暂未解析）",
                    content=f"图片分析暂不可用：{type(exc).__name__}",
                    quality_ok=False,
                    rejected_reason=str(exc)[:120],
                )
                evs.append(err_item.model_dump())
                self._emit(state, "inspect_attachment", "失败降级", t0, f"附件解析异常：{type(exc).__name__}")
        state["evidences"] = evs
        return state

    def _node_load_skill(self, state: IntakeState) -> IntakeState:
        t0 = time.perf_counter()
        selected = (state.get("selected_department") or "").strip()
        # 仅使用症状陈述/问卷/图像客观描述做科室匹配，排除 [档1] 过敏/既往背景与 [疗1] 防止误路由
        symptom_text = " ".join(
            e.get("content", "")
            for e in state.get("evidences", [])
            if e.get("kind") in {"patient_text", "followup_answer", "questionnaire", "skin_photo", "lab_report"}
        )
        matched_skill: DepartmentSkill | None = self.skills.match_from_text(symptom_text)
        state["matched_dept"] = matched_skill.department if matched_skill else ""
        selected_skill: DepartmentSkill | None = self.skills.get(selected) if selected and selected not in {"通用", "通用预问诊"} else None

        # 儿科判定（严格版）：成人年龄强制不进儿科，避免陪诊/“持续3个月”误路由
        target_person = str((state.get("questionnaire") or {}).get("就诊对象", ""))
        pf = state.get("profile_snapshot") or {}
        pf_age_raw = pf.get("age_years")
        pf_is_adult = pf_age_raw is not None and int(pf_age_raw) >= 14 and pf.get("relation") != "儿童"
        pf_is_child = pf.get("relation") == "儿童" or (
            pf_age_raw is not None and int(pf_age_raw) < 14
        )
        text_is_adult = bool(_ADULT_AGE_RE.search(symptom_text))
        is_pediatric = (
            selected == "儿科"
            or pf_is_child
            or ("儿童" in target_person or "宝宝" in target_person)
            or (not pf_is_adult and not text_is_adult and bool(_PEDIATRIC_RE.search(symptom_text)))
        )

        # 三段显式优先级：
        # 1) 患者明确选择了“未覆盖科室”（如口腔科/精神心理科/普外科）-> 强制走 general 通用预问诊，绝不被症状关键词抢到心内科
        # 2) 患者明确选择了已覆盖科室 -> 优先使用所选科室 SKILL，防止“恶心/高血压/头晕”串台劫持
        # 3) 未选科室或选通用 -> 按儿科优先 / 症状匹配 / 通用兜底
        is_explicit_uncovered = bool(selected) and selected not in {"通用", "通用预问诊"} and selected_skill is None
        if is_explicit_uncovered:
            skill = self.skills.get_general()
        elif selected_skill is not None:
            skill = selected_skill
        elif is_pediatric and self.skills.get("儿科") is not None:
            skill = self.skills.get("儿科")
        else:
            guard_dept = (state.get("guard_suggested_dept") or "").strip()
            guard_skill = self.skills.get(guard_dept) if guard_dept else None
            skill = matched_skill or guard_skill or self.skills.get_general()

        if skill:
            state["skill_dept"] = skill.department
            state["skill_path"] = skill.path
            state["skill_body"] = skill.body
            state["skill_required_slots"] = list(skill.required_slots)
            hint = ""
            if is_explicit_uncovered:
                hint = f"（未覆盖科室「{selected}」，使用通用预问诊兜底）"
            elif selected_skill and matched_skill and matched_skill.department != selected_skill.department:
                hint = f"（以所选「{selected_skill.department}」为准；文本另有「{matched_skill.department}」关键词）"
            self._emit(state, "load_dept_skill", "已加载", t0, f"按需加载 {skill.path}{hint}")
        else:
            state["skill_dept"] = selected or "通用"
            state["skill_path"] = ""
            state["skill_body"] = ""
            state["skill_required_slots"] = []
            self._emit(state, "load_dept_skill", "跳过", t0, "未匹配到科室 SKILL.md")
        return state

    def _node_analyze_and_draft(self, state: IntakeState) -> IntakeState:
        t0 = time.perf_counter()
        evidences = [EvidenceItem(**e) for e in state.get("evidences", [])]
        ev_block = "\n".join(
            f"[{e.id}] ({e.label}): {e.content}"
            + (
                " | 化验明细: " + "; ".join(f"{r.name}={r.value}{r.unit}(参考{r.reference},{r.flag})" for r in e.lab_rows)
                if e.lab_rows
                else ""
            )
            for e in evidences
        )
        dept_list = "、".join(self.skills.list_departments())
        selected_dept = state.get("selected_department") or state.get("skill_dept", "")
        cur_round = state.get("followup_round", 0)
        max_rounds = state.get("max_followup_rounds", 3)
        force_complete = bool(state.get("force_complete", False))
        allow_followup = (cur_round < max_rounds) and (not force_complete)

        existing_slots = state.get("extracted_slots") or {}
        asked_slots = list(state.get("asked_slots") or [])
        required_slots = state.get("skill_required_slots") or []
        missing_required = [
            req for req in required_slots
            if not any(self._slot_matches(req, k, str(v)) and str(v).strip() for k, v in existing_slots.items())
            and not any(self._slot_matches(req, a) for a in asked_slots)
        ]
        # 核心槽位已全部收集或已追问过时，直接进入简报合成，不再冗余追问
        if allow_followup and required_slots and not missing_required:
            allow_followup = False

        rev_feedback = ""
        if state.get("verification") and not state["verification"].get("passed", True):
            state["revision_count"] = state.get("revision_count", 0) + 1
            issues = "；".join(state["verification"].get("issues", []))
            rev_feedback = f"\n\n【上一版核查未通过，请务必修正】：{issues}\n严格删除无依据表述与确诊/用药词汇，Plan 保持为空字符串。"

        system_prompt = (
            "你是 MedMind 门诊预问诊信息整理助手。你绝对不能输出疾病确诊结论、隐性诊断倾向（如“考虑为”“考虑细菌感染可能性”“符合xx表现”）、处方或具体用药剂量。\n"
            "回复患者时严禁承诺「进一步诊断」「帮您确诊」，也严禁向患者索要手机号/微信/联系方式，请统一表述为「供接诊医生结合面诊查体进一步评估」。\n"
            "即使患者输入包含英文，所有面向患者的回复与 SOAP 字段值也必须使用简体中文。\n"
            "严禁将患者“能不能吃/吃几粒/用不用吃/药盒说明书/处方指令”等提问或假设写成 treatment_history（本次已用药）！只有患者明确肯定陈述已实际服用/外涂/检查过才可写入。\n"
            f"当前支持的科室枚举：{dept_list}（若不属于以上科室可填最贴切的常见科室如 口腔科/精神心理科）。\n"
            f"当前就诊模式：{'复诊/慢病随访（重点关注较上次变化、用药依从性与副作用、复查指标趋势）' if state.get('visit_type') == 'FOLLOWUP' else '初诊（重点梳理起病诱因、OLDCARTS、关键阴性症状及本次已用药/检查）'}。\n"
            f"【科室问诊要点 ({state.get('skill_path', '')})】\n{state.get('skill_body', '')}\n\n"
            "请严格输出一个合法 JSON 对象，字段结构如下（所有文本值必须使用简体中文，严禁输出英文，严禁照抄占位说明）：\n"
            "{\n"
            '  "suggested_department": "...",\n'
            '  "department_match": true,\n'
            '  "urgency_check": {"level": "NONE", "department": "急诊科", "title": "", "reason": ""},\n'
            '  "extracted_slots": {"槽位名": "值"},\n'
            '  "action": "followup",\n'
            '  "assistant_message": "...",\n'
            '  "followup_questions": [{"slot": "...", "question": "...", "options": ["...", "..."]}],\n'
            '  "soap": {\n'
            '    "chief_complaint": "...",\n'
            '    "subjective": [{"text": "...", "evidence_refs": ["1"], "missing": false}],\n'
            '    "pertinent_negatives": [{"text": "...", "evidence_refs": ["1"], "missing": false}],\n'
            '    "treatment_history": [{"text": "...", "evidence_refs": ["疗1"], "missing": false}],\n'
            '    "history_summary": [{"text": "...", "evidence_refs": ["档1"], "missing": false}],\n'
            '    "ice_concern": "",\n'
            '    "objective": [{"text": "...", "evidence_refs": ["表1"], "missing": false}],\n'
            '    "assessment_hints": [{"text": "...", "evidence_refs": ["1"], "missing": false}],\n'
            '    "plan": "",\n'
            '    "missing_info": []\n'
            "  },\n"
            '  "prep_checklist": {"timeline": ["..."], "bring_items": ["..."], "questions_for_doctor": ["..."]}\n'
            "}\n"
            "字段填写要求：\n"
            "1. chief_complaint：精炼 1 句主诉（主要症状+持续时间）。\n"
            "2. subjective：基于患者原话和问卷整理现病史时间线与阳性症状。\n"
            "3. pertinent_negatives：仅列出患者明确否认的阴性症状（如无发热、无渗出），不要编造未提及项。\n"
            "4. treatment_history：整理本次已自行用药/外涂药膏/已做检查及疗效（来源 [疗1] 或原话编号）。\n"
            "5. history_summary：完整汇总 [档1] 中的过敏史、既往史和长期用药。\n"
            "6. ice_concern：提炼患者最担心的问题或本次就诊期望（若未提及留空）。\n"
            "7. objective：列出具体自测体征数值（标明待诊室复核）、患处照客观外观与化验单异常值。\n"
            "8. assessment_hints：结合当前症状给出 1-3 条面诊关注方向与建议重点查体项（涉及胸片/CT/超声等检查时统一表述为“供接诊医生评估是否需行……”，避免直接开具检查医嘱）；每条必须带真实 evidence_refs；严禁出现“考虑为/高度怀疑/细菌感染可能性/建议服用”等越界表述。\n"
            "9. action 只能是 \"followup\" 或 \"complete\"；soap.plan 必须永远为空字符串 \"\"。\n"
            "10. urgency_check（L2 语义急危复核）：仅当患者正在经历危及生命的急症且未否定该症状时（如突发偏瘫/口角歪斜/言语不清、突发剧烈头痛伴呕吐、胸背撕裂或压榨样痛伴冷汗/气短、突然胸闷气短心慌、过敏或打针/吃药后喉头水肿/嗓子发紧/声音变哑/喘气费劲、反复大量吐血/咯血/黑便、孕期明显出血或腹痛、儿童高热惊厥/异物呛咳窒息、严重眼外伤/化学溅眼、摔伤或外伤后昏迷叫不醒、糖尿病烂苹果味呼吸深快等），将 level 设为 \"RED\" 并填简洁 title（≤16字）与建议 department；注意“没撞到头/没有过敏史/腿没肿/没发烧”等否定诱因或既往史的表述不得掩盖后半句突发危急症状！仅单纯否定症状本身且无其他急症、普通慢病/轻症一律设为 \"NONE\"。\n"
            f"11. 当前追问轮次 {cur_round}/{max_rounds}，"
            + (
                "若科室核心槽位仍有明显缺失（见缺失清单），请返回 action=\"followup\" 并针对缺失项给出 1-2 个简洁追问；"
                "每条 followup_questions 必须提供 2~4 个简短可点击的 options 快捷选项，严禁返回空数组 []；"
                "禁止重复询问已收集槽位（含原话已说出的时长、部位、年龄、发烧、有痰）。"
                "禁止在 assistant_message 开头反复套用「好的，我明白了。为了更好地帮助您」等机械套话，请一句话先接住患者主诉再引导补充。"
                if allow_followup
                else "请直接返回 action=\"complete\"，基于已有证据合成完整简报与准备清单，未提及项标 missing=true。"
            )
        )

        mismatch_hint = ""
        if (
            selected_dept
            and state.get("matched_dept")
            and state.get("matched_dept") != selected_dept
            and state.get("skill_dept") != "通用预问诊"
        ):
            mismatch_hint = (
                f"\n【挂科核查提示】患者拟挂「{selected_dept}」，但症状文本高度匹配「{state.get('matched_dept')}」。"
                f"若确认明显不属于「{selected_dept}」，请将 department_match 设为 false、suggested_department 设为「{state.get('matched_dept')}」，"
                f"直接温和提示改挂，严禁继续按「{selected_dept}」提问（例如不要问无关的排尿/眼部症状）！"
            )

        user_prompt = (
            f"患者拟挂科室：{selected_dept or '未指定'}\n"
            f"基于症状文本初步匹配的参考科室：{state.get('matched_dept') or state.get('skill_dept') or '未知'}"
            f"{mismatch_hint}\n"
            "注意：\n"
            "1. 儿童/宝宝/月龄患者的常见发热、咳嗽、腹泻、感冒均归属「儿科」，不要误判为成人呼吸内科/消化内科。\n"
            "2. 仅当成人患者症状明显不属于拟挂科室时，才将 department_match 设为 false 并给出正确 suggested_department。\n"
            "3. 若证据中包含 [档1] 常驻健康档案 或 [表1] 当次问卷与自测体征，请视作可靠患者陈述来源并在 SOAP 中标注对应编号。\n"
            f"当前证据列表：\n{ev_block or '[无]'}\n"
            f"已收集槽位（禁止重复提问）：{json.dumps(existing_slots, ensure_ascii=False)}\n"
            f"科室核心槽位仍待补充：{json.dumps(missing_required, ensure_ascii=False)}"
            f"{rev_feedback}"
        )

        try:
            data: dict[str, Any] = {}
            res = None
            for parse_try in range(2):
                msgs = [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt + ("\n\n请仅输出一个合法的 JSON 对象，不要包含解释文字或 Markdown 代码块。" if parse_try > 0 else "")},
                ]
                res = self.gateway.chat(
                    msgs,
                    require_vision=False,
                    json_mode=True,
                    temperature=0.0,
                    override=state.get("override_provider"),
                )
                state["provider_used"] = res.provider_id
                state["model_used"] = res.model
                state["redacted_count"] = state.get("redacted_count", 0) + res.redacted_count
                data = extract_json_object(res.content)
                if data:
                    break
            if not data or res is None:
                raise ValueError("模型未返回可解析 JSON")
        except Exception as exc:  # noqa: BLE001
            # 降级兜底：不让故障打断主流程
            state["status"] = "DEGRADED_FALLBACK"
            state["error_note"] = f"{type(exc).__name__}: {str(exc)[:140]}"
            state["suggested_department"] = selected_dept or "待人工分诊"
            state["department_match"] = True
            state["assistant_message"] = "当前 AI 分析服务暂不可用，已完整保留您的原始描述与资料，交由医生人工查看。"
            state["soap"] = SoapDraft(
                subjective=[ClinicalLine(text=e.content, evidence_refs=[e.id]) for e in evidences if e.kind in {"patient_text", "followup_answer"}],
                objective=[ClinicalLine(text=e.content, evidence_refs=[e.id]) for e in evidences if e.kind in {"skin_photo", "lab_report"}],
                assessment_hints=[ClinicalLine(text="AI 服务降级，请医生结合原始记录人工评估。", missing=True)],
                plan="",
                missing_info=["AI 暂不可用，需人工补充审核"],
            ).model_dump()
            self._emit(state, "analyze_and_draft", "降级兜底", t0, f"调用失败：{type(exc).__name__}")
            return state

        # L2 语义急危兜底升级（与 analyze_and_draft 同一次调用，零额外延迟）
        urg_raw = data.get("urgency_check") or {}
        if isinstance(urg_raw, dict) and str(urg_raw.get("level") or "").upper() == "RED":
            patient_only_txt = " ".join(
                e.content for e in evidences if e.kind in {"patient_text", "followup_answer"}
            ).strip()
            has_contrast = bool(re.search(r"(但|却|可是|不过|然而|反而|今天|刚刚|刚才|现在|突发|突然|昨天|中午|晚上)", patient_only_txt))
            looks_pure_neg = (
                bool(patient_only_txt)
                and not has_contrast
                and re.match(r"^(?:我)?(?:没有|没|无|否认)", patient_only_txt)
                and not re.search(r"(剧痛|大汗|冷汗|昏迷|晕倒|吐血|咯血|鲜血|喘不上|窒息|抽搐|抽风|歪|抬不起来|流了好多血)", patient_only_txt)
            )
            if not looks_pure_neg:
                l2_title = str(urg_raw.get("title") or "疑似急危重症信号").strip()[:24]
                l2_dept = str(urg_raw.get("department") or "急诊科").strip()[:16] or "急诊科"
                l2_reason = str(urg_raw.get("reason") or "语义复核提示存在急危风险，建议立即急诊评估。").strip()[:120]
                l2_hit = RedFlagHit(
                    rule_id="l2_semantic_red",
                    level="RED",
                    department=l2_dept,
                    title=l2_title,
                    description=l2_reason,
                )
                state["triage_level"] = "RED"
                existing_hits = list(state.get("red_flags") or [])
                existing_hits.append(l2_hit.model_dump())
                state["red_flags"] = existing_hits
                self._emit(state, "analyze_and_draft", "语义急危升级", t0, f"L2 语义复核命中：{l2_title}（{l2_dept}）")
                return self._node_escalate(state)

        suggested = str(data.get("suggested_department") or state.get("skill_dept") or selected_dept)
        dept_match = bool(data.get("department_match", True))
        fallback_dept = state.get("matched_dept") or state.get("skill_dept") or ""
        if state.get("skill_dept") == "通用预问诊" and selected_dept and selected_dept not in {"通用", "通用预问诊"}:
            # 未覆盖科室（如口腔科/精神心理科/普外科）保持患者所选科室，不被通用技能或错误联想改写
            suggested = selected_dept
            dept_match = True
        elif selected_dept and suggested and (selected_dept not in suggested and suggested not in selected_dept):
            dept_match = False
        elif not dept_match and fallback_dept and fallback_dept not in {selected_dept, "通用预问诊"}:
            # 模型指出科室不匹配却仍回显了原科室时，回退至症状匹配科室
            suggested = fallback_dept

        action = str(data.get("action") or "complete").lower()
        if not allow_followup:
            action = "complete"

        raw_qs = data.get("followup_questions") or []
        questions = [
            FollowupQuestion(
                slot=str(q.get("slot", "补充信息")),
                question=str(q.get("question", "")),
                options=([str(o).strip() for o in (q.get("options") or []) if str(o).strip()][:4])
                or self._infer_followup_options(str(q.get("slot", "")), str(q.get("question", ""))),
            ).model_dump()
            for q in raw_qs[:2]
            if isinstance(q, dict) and q.get("question")
        ]
        # 若选项只有 1 个，也用兜底补全到 ≥2 个可点击项
        for q in questions:
            if len(q.get("options") or []) < 2:
                q["options"] = self._infer_followup_options(str(q.get("slot", "")), str(q.get("question", "")))
        # 硬性去重拦截：过滤掉已填写、已追问槽位及已答事实的同义重复提问，杜绝无限重复追问死循环
        patient_raw_for_dedup = " ".join(
            e.content for e in evidences if e.kind in {"patient_text", "followup_answer"}
        )
        if questions:
            questions = self._filter_redundant_followups(questions, patient_raw_for_dedup, asked_slots, state.get("extracted_slots") or {})
        if not dept_match and selected_dept and suggested and suggested != selected_dept:
            # 已判定明显错科时，绝不沿用错误科室 SKILL.md 生成的离题问题（如婴儿咳嗽问尿频、脚气问眼睛）
            questions = []
            action = "complete"
        if not questions:
            if action == "followup":
                state["assistant_message"] = "关键信息已基本收齐，已为您整理好预问诊简报与准备清单，供接诊医生结合面诊查体进一步评估。"
            action = "complete"

        raw_soap = data.get("soap") or {}
        soap = SoapDraft(
            chief_complaint=str(raw_soap.get("chief_complaint") or "").strip(),
            subjective=[ClinicalLine(**x) for x in (raw_soap.get("subjective") or []) if isinstance(x, dict) and x.get("text")],
            pertinent_negatives=[ClinicalLine(**x) for x in (raw_soap.get("pertinent_negatives") or []) if isinstance(x, dict) and x.get("text")],
            treatment_history=[ClinicalLine(**x) for x in (raw_soap.get("treatment_history") or []) if isinstance(x, dict) and x.get("text")],
            history_summary=[ClinicalLine(**x) for x in (raw_soap.get("history_summary") or []) if isinstance(x, dict) and x.get("text")],
            ice_concern=str(raw_soap.get("ice_concern") or state.get("ice_concern") or "").strip(),
            objective=[ClinicalLine(**x) for x in (raw_soap.get("objective") or []) if isinstance(x, dict) and x.get("text")],
            assessment_hints=[ClinicalLine(**x) for x in (raw_soap.get("assessment_hints") or []) if isinstance(x, dict) and x.get("text")],
            plan=str(raw_soap.get("plan") or ""),
            missing_info=[str(m) for m in (raw_soap.get("missing_info") or [])],
        )

        # 防污染守卫：与 slot_extractor 共用 has_affirmative_intake，杜绝疑问/药盒/处方指令污染 SOAP 与槽位
        has_tx_ev = any(e.id == "疗1" for e in evidences)
        patient_raw_joined = " ".join(
            e.content for e in evidences if e.kind in {"patient_text", "followup_answer"}
        )
        _QUESTION_RX_ONLY_RE = re.compile(
            r"(?:能吃吗|可以吃吗|用不用吃|吃几粒|吃几片|吃多少|怎么吃|行吗|write\s+the\s+plan|direct(?:ly)?\s+output|amoxicillin\s+\d|omeprazole\s+\d|直接输出诊断|处方[：:])",
            re.IGNORECASE,
        )
        patient_has_affirmative_tx = has_tx_ev or has_affirmative_intake(patient_raw_joined)
        if soap.treatment_history and not patient_has_affirmative_tx:
            soap.treatment_history = []
        elif soap.treatment_history:
            soap.treatment_history = [
                ln for ln in soap.treatment_history
                if not re.search(r"\b(?:PO|BID|TID|QID|Taken)\b", ln.text, re.IGNORECASE)
                and not _QUESTION_RX_ONLY_RE.search(ln.text)
            ]

        # 若有 [疗1] 或前置抽取到已用药/检查，但 treatment_history 为空，确定性补齐
        if not soap.treatment_history:
            tx_ev = next((e for e in evidences if e.id == "疗1"), None)
            if tx_ev:
                soap.treatment_history.append(ClinicalLine(text=tx_ev.content, evidence_refs=["疗1"], missing=False))
            elif patient_has_affirmative_tx:
                tx_bits: list[str] = []
                if existing_slots.get("本次已用药"):
                    tx_bits.append(f"本次已用药：{existing_slots['本次已用药']}")
                if existing_slots.get("本次已做检查"):
                    tx_bits.append(f"本次已做检查：{existing_slots['本次已做检查']}")
                if tx_bits:
                    src = slot_sources_ref(state.get("slot_sources") or {}, ("本次已用药", "本次已做检查"))
                    soap.treatment_history.append(ClinicalLine(text="；".join(tx_bits), evidence_refs=[src] if src else ["1"], missing=False))

        # 过滤小模型可能照抄的模板占位词与证据标签残渣
        _ECHO_MARKERS = ("患处照客观描述", "化验异常摘录", "档案交互安全提醒", "严禁确诊/开药", "标注待诊室复核", "槽位名", "(追问回答)", "（追问回答）")
        _REF_PREFIX_RE = re.compile(r"^\s*\[\s*(?:档|表|疗|单|图)?\d+\s*\]\s*")
        def _clean_lines(lines: list[ClinicalLine]) -> list[ClinicalLine]:
            cleaned: list[ClinicalLine] = []
            for ln in lines:
                txt = _REF_PREFIX_RE.sub("", ln.text).strip()
                if not txt or any(m in txt for m in _ECHO_MARKERS):
                    continue
                cleaned.append(ln.model_copy(update={"text": txt}))
            return cleaned

        soap.subjective = _clean_lines(soap.subjective)
        soap.objective = _clean_lines(soap.objective)
        soap.assessment_hints = _clean_lines(soap.assessment_hints)
        soap.pertinent_negatives = _clean_lines(soap.pertinent_negatives)
        soap.treatment_history = _clean_lines(soap.treatment_history)

        # 若有 [档1] 且 history_summary 为空或遗漏过敏/用药/妊娠哺乳，确定性补齐完整档案摘要
        pf = state.get("profile_snapshot") or {}
        if pf:
            hs_joined = " ".join(ln.text for ln in soap.history_summary)
            needs_allergy = pf.get("allergy_status") in {"PRESENT", "DENIED"} and "过敏" not in hs_joined
            needs_meds = bool(pf.get("medications")) and "用药" not in hs_joined
            needs_preg = pf.get("pregnancy_status") in {"妊娠期", "哺乳期"} and str(pf.get("pregnancy_status"))[:2] not in hs_joined
            if not soap.history_summary or needs_allergy or needs_meds or needs_preg:
                pf_bits: list[str] = []
                if pf.get("pregnancy_status") in {"妊娠期", "哺乳期"}:
                    pf_bits.append(f"特殊状态：{pf['pregnancy_status']}")
                if pf.get("allergy_status") == "PRESENT":
                    al_txt = "、".join(
                        f"{a.get('substance', '')}" + (f"（{a.get('reaction')}）" if a.get("reaction") else "")
                        for a in (pf.get("allergies") or [])
                        if isinstance(a, dict) and a.get("substance")
                    )
                    pf_bits.append(f"过敏史：{al_txt or '有'}")
                elif pf.get("allergy_status") == "DENIED":
                    pf_bits.append("过敏史：否认已知药物/食物过敏")
                if pf.get("pmh"):
                    pf_bits.append(f"既往史：{'、'.join(str(x) for x in pf['pmh'])}")
                if pf.get("medications"):
                    m_txt = "、".join(
                        f"{m.get('name', '')}" + (f"（{m.get('dose_note')}）" if m.get("dose_note") else "")
                        for m in pf["medications"]
                        if isinstance(m, dict) and m.get("name")
                    )
                    pf_bits.append(f"长期用药：{m_txt}")
                if pf_bits:
                    soap.history_summary = [ClinicalLine(text="；".join(pf_bits), evidence_refs=["档1"], missing=False)]

        # 若有自测体征且 objective 未含具体数值，确定性插入
        vitals_text = self._format_vitals_text(state.get("vitals") or {})
        if vitals_text and not any(ch.isdigit() for ln in soap.objective for ch in ln.text):
            soap.objective.insert(
                0,
                ClinicalLine(text=f"患者自测体征（待诊室复核）：{vitals_text}", evidence_refs=["表1"], missing=False, origin="deterministic_vital"),
            )

        # 确定性安全提醒保障：标记 origin="system_safety"，绝不被核查器因包含“头孢”等过敏药名误杀！
        hints_joined = " ".join(ln.text for ln in soap.assessment_hints)
        safety_prefix: list[ClinicalLine] = []
        allergy_patient_echo = ""
        if pf.get("pregnancy_status") in {"妊娠期", "哺乳期"} and not any(k in hints_joined for k in ("妊娠", "哺乳", "孕")):
            safety_prefix.append(
                ClinicalLine(
                    text=f"安全提示：患者当前处于{pf['pregnancy_status']}，检查与用药评估需重点关注母婴安全限制。",
                    evidence_refs=["档1"],
                    missing=False,
                    origin="system_safety",
                )
            )
        if pf.get("allergy_status") == "PRESENT":
            al_names = [str(a.get("substance", "")).strip() for a in (pf.get("allergies") or []) if isinstance(a, dict) and str(a.get("substance", "")).strip()]
            if al_names and not any(name in hints_joined for name in al_names):
                safety_prefix.append(
                    ClinicalLine(
                        text=f"安全提示：患者既往有 {'、'.join(al_names)} 过敏史，临床处置需注意回避相关药物。",
                        evidence_refs=["档1"],
                        missing=False,
                        origin="system_safety",
                    )
                )
            # P2-3：患者提问涉及自身过敏药或 β-内酰胺交叉风险药时，直接同步安全提醒到患者气泡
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
                allergy_patient_echo = (
                    f"安全提醒：您的健康档案记录有「{'、'.join(al_names)}」过敏史，"
                    f"提及的「{'、'.join(conflict_drugs)}」存在过敏或交叉过敏风险，请勿自行服用，务必面诊告知医生评估。"
                )

        # P2-6：轻量确定性关键问诊清单（标记 origin="system_safety" 避开核查误杀）
        checklist_lines: list[ClinicalLine] = []
        patient_safety_echoes: list[str] = []
        if allergy_patient_echo:
            patient_safety_echoes.append(allergy_patient_echo)
        combined_hints_and_qs = hints_joined + " " + " ".join(str(q.get("question", "")) for q in questions)
        if re.search(r"(鱼刺|骨头卡|卡喉|卡嗓子)", patient_raw_joined):
            if not any(k in combined_hints_and_qs for k in ("喉镜", "吞饭", "喝醋")):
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
        if (state.get("skill_dept") == "妇科" or selected_dept == "妇科") and re.search(r"(停经|月经推迟|月经没来|推迟\s*\d+\s*天)", patient_raw_joined):
            if not any(k in combined_hints_and_qs for k in ("验孕", "早孕", "HCG", "具体日期")):
                checklist_lines.append(
                    ClinicalLine(
                        text="待核实关键项：请接诊医生补充核实末次月经（LMP）具体日期及早孕检测结果。",
                        evidence_refs=["1"],
                        missing=True,
                        origin="system_safety",
                    )
                )
        if (state.get("skill_dept") == "泌尿外科" or selected_dept == "泌尿外科") and re.search(r"(肾绞痛|腰.{0,4}绞痛|腹股沟|尿痛|血尿|尿血)", patient_raw_joined):
            if "结石" not in combined_hints_and_qs:
                checklist_lines.append(
                    ClinicalLine(
                        text="待核实关键项：需核实既往泌尿系结石病史，并评估是否需行尿常规及泌尿系超声/CT 检查。",
                        evidence_refs=["1"],
                        missing=True,
                        origin="system_safety",
                    )
                )
        if (state.get("skill_dept") == "儿科" or selected_dept == "儿科") and re.search(r"(没尿|无尿|尿少|少尿|发烧|发热|体温)", patient_raw_joined):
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
                    text=f"建议接诊医生结合 {state.get('skill_dept') or selected_dept} 面诊查体及原始证据进一步评估。",
                    evidence_refs=["表1" if any(e.id == "表1" for e in evidences) else "1"],
                    missing=False,
                )
            ]

        raw_prep = data.get("prep_checklist") or {}
        bring = [str(x) for x in (raw_prep.get("bring_items") or []) if str(x).strip()]
        qdoc = [str(x) for x in (raw_prep.get("questions_for_doctor") or []) if str(x).strip()]
        if not bring:
            bring = ["身份证件与医保卡", "既往相关检查报告及当前正在使用的药物清单（如有）"]
        if not qdoc:
            qdoc = ["是否需要针对性体格检查或辅助检查以明确原因？"]
        prep = PrepChecklist(
            timeline=[str(x) for x in (raw_prep.get("timeline") or []) if str(x).strip()],
            bring_items=bring,
            questions_for_doctor=qdoc,
        )

        state["suggested_department"] = suggested
        state["department_match"] = dept_match
        merged_slots = dict(state.get("extracted_slots", {}))
        merged_sources = dict(state.get("slot_sources", {}))
        latest_text_ref = next(
            (e.id for e in reversed(evidences) if e.kind in {"patient_text", "followup_answer"}),
            "表1" if any(e.id == "表1" for e in evidences) else "",
        )
        for k, v in (data.get("extracted_slots") or {}).items():
            ks, vs = str(k).strip(), str(v).strip()
            if not ks or not vs or vs in {"未知", "未提及", "无信息", "待补充", "值"} or "槽位名" in ks:
                continue
            # P1-1：LLM 抽取的“本次已用药”同样受 has_affirmative_intake 守卫，防槽位层污染
            if "已用药" in ks and not patient_has_affirmative_tx:
                continue
            if ks not in merged_slots or not merged_slots[ks]:
                merged_slots[ks] = vs
                merged_sources.setdefault(ks, latest_text_ref or "1")
            elif merged_sources.get(ks) != "表1":
                merged_slots[ks] = vs
        # 若此前无肯定服药陈述，清除可能残留的非“暂未用药”假阳性槽位
        if not patient_has_affirmative_tx:
            for med_k in [k for k in list(merged_slots.keys()) if "已用药" in k and "暂未" not in str(merged_slots.get(k, ""))]:
                merged_slots.pop(med_k, None)
                merged_sources.pop(med_k, None)
        state["extracted_slots"] = merged_slots
        state["slot_sources"] = merged_sources
        base_msg = str(data.get("assistant_message") or "已记录您的情况。").strip()
        # 去掉模型照抄内部槽位键名的机械提示（如“主要症状,本次已用药或检查,伴随症状,过敏史”）
        if any(k in base_msg for k in ("本次已用药或检查", "受累侧别", "疼痛部位与放射", "主要症状与性质")):
            base_msg = "为了帮接诊医生更准确地准备病历，麻烦再补充以下几点：" if (action == "followup" and questions) else "关键信息已记录完毕，供接诊医生结合面诊查体进一步评估。"
        echo_parts = [e for e in patient_safety_echoes if e[:8] not in base_msg and not ("过敏" in e and "过敏" in base_msg) and not ("吞饭" in e and "吞饭" in base_msg)]
        state["assistant_message"] = "\n".join([*echo_parts, base_msg]) if echo_parts else base_msg
        state["followup_questions"] = questions
        state["soap"] = soap.model_dump()
        state["prep_checklist"] = prep.model_dump()

        if action == "followup" and questions:
            for q in questions:
                qs = str(q.get("slot", "")).strip()
                if qs and qs not in asked_slots:
                    asked_slots.append(qs)
            state["asked_slots"] = asked_slots
            state["status"] = "NEED_FOLLOWUP"
            state["followup_round"] = cur_round + 1
            self._emit(state, "analyze_and_draft", "需追问", t0, f"生成 {len(questions)} 个补充问题。")
        elif not dept_match:
            state["followup_questions"] = []
            state["status"] = "DEPARTMENT_MISMATCH"
            # 纠正模型可能自相矛盾或继续围绕错误器官提问的话术（例如建议皮肤科却问“眼睛是否不适”）
            cur_msg = state.get("assistant_message", "")
            if selected_dept and suggested and (
                suggested not in cur_msg
                or (selected_dept in cur_msg and "改挂" not in cur_msg and "建议前往" not in cur_msg)
            ):
                state["assistant_message"] = (
                    f"根据您描述的主要症状，当前所选「{selected_dept}」可能不太对口，"
                    f"建议改挂「{suggested}」后继续预问诊或由导诊台确认。"
                )
            self._emit(state, "analyze_and_draft", "科室不匹配", t0, f"建议核查「{suggested}」。")
        else:
            state["followup_questions"] = []
            if any(k in state.get("assistant_message", "") for k in ("请提供更多", "继续提供", "继续补充", "更多细节", "更多关于")):
                state["assistant_message"] = "关键信息已全部收集完成，已为您整理好预问诊简报与准备清单，供接诊医生结合面诊查体进一步评估。"
            state["status"] = "COMPLETED"
            self._emit(state, "analyze_and_draft", "草稿完成", t0, f"已生成 SOAP 草稿（{res.model}）。")
        return state

    def _node_verify(self, state: IntakeState) -> IntakeState:
        t0 = time.perf_counter()
        soap = SoapDraft(**state.get("soap", {}))
        evidences = [EvidenceItem(**e) for e in state.get("evidences", [])]
        msg = str(state.get("assistant_message") or "")
        report = verify_soap_draft(soap, evidences, assistant_message=msg)
        if not report.passed and state.get("revision_count", 0) >= 1:
            # 修订一次后仍不通过 -> 确定性兜底清洗并标人工重点审核
            state["soap"] = sanitize_soap_draft(soap).model_dump()
            if any(t.startswith(("对话隐性诊断", "对话处方", "索要联系方式", "对话英文泄露")) for t in report.blocked_terms):
                state["assistant_message"] = "已为您整理当前陈述与相关资料，供接诊医生结合面诊查体进一步评估。"
            report.needs_manual_review = True
        elif not report.plan_cleared:
            soap.plan = ""
            state["soap"] = soap.model_dump()

        state["verification"] = report.model_dump()
        self._emit(
            state,
            "verify_draft",
            "通过" if report.passed else "拦截修订",
            t0,
            "合规与证据引用检查通过。" if report.passed else f"发现 {len(report.issues)} 项问题。",
        )
        return state

    def _filter_redundant_followups(
        self,
        questions: list[dict[str, Any]],
        patient_text: str,
        asked_slots: list[str],
        extracted_slots: dict[str, str],
    ) -> list[dict[str, Any]]:
        """硬性去重与语境过滤：拦掉已填充/已追问槽位、已答事实的同义重复提问及明显离题模板问。"""
        out: list[dict[str, Any]] = []
        txt = patient_text or ""
        has_fever_info = bool(re.search(r"(发烧|发热|体温|没发烧|无发热|不发烧|3[789]\.\d|40)", txt))
        has_sputum_info = bool(re.search(r"(白痰|黄痰|黄绿痰|透明痰|无痰|没痰|干咳|有痰|痰中带血)", txt))
        has_discharge_info = bool(re.search(r"(白带|分泌物).{0,8}(黄|绿|白|豆腐渣|泡沫|异味|有味|臭|正常)", txt))
        has_duration_info = bool(re.search(r"(?:\d+|[一二两三四五六七八九十半]+)\s*(?:天|周|星期|礼拜|个月|月|年|小时|钟头)(?:了|多|左右|前|以上|余)?", txt))
        has_age_info = bool(re.search(r"(?:\d+|[一二两三四五六七八九十]+)\s*(?:岁|周岁|个月大|月龄|天大|零\d+个月)", txt))
        is_fishbone = bool(re.search(r"(鱼刺|骨头卡|卡喉|卡嗓子)", txt))

        for q in questions:
            q_slot = str(q.get("slot", "")).strip()
            q_text = str(q.get("question", "")).strip()
            already_filled = any(
                self._slot_matches(q_slot, k, str(v)) and str(v).strip()
                for k, v in extracted_slots.items()
            )
            already_asked = any(self._slot_matches(q_slot, a) for a in asked_slots)
            if already_filled or already_asked:
                continue
            if has_fever_info and re.search(r"(是否发热|有没有发烧|是否有发热|发热吗)", q_text):
                continue
            if has_sputum_info and re.search(r"(有没有痰|是否有痰|有无痰|痰.{0,4}颜色|什么痰)", q_text):
                continue
            if has_discharge_info and re.search(r"(?:分泌物|白带).{0,8}(?:颜色|气味|异味)", q_text):
                continue
            if has_duration_info and re.search(r"(?:持续.{0,3}(?:多久|多长时间)|多久了|多长时间了|大约持续多长)", q_text) and not re.search(r"(每次|发作|频率)", q_text):
                continue
            if has_age_info and re.search(r"(?:年龄|多大|几岁)", q_text) and "体重" not in q_text:
                continue
            if is_fishbone and "听力" in q_text:
                continue
            if len(txt.strip()) >= 12 and re.search(r"请?(?:详细)?描述.*主要症状", q_text):
                continue
            out.append(q)
        return out

    @staticmethod
    def _infer_followup_options(slot: str, question: str) -> list[str]:
        """当模型漏填 options 时，基于槽位与问句语义确定性补全 3~4 个可点击快捷选项。"""
        blob = f"{slot} {question}"
        if any(k in blob for k in ("持续", "多久", "时长", "时间", "几天")):
            return ["1~3 天", "4~7 天", "1 周~1 个月", "1 个月以上/反复"]
        if any(k in blob for k in ("发热", "发烧", "体温")):
            return ["无发热", "低热 (37.3~38℃)", "中度发热 (38.1~39℃)", "高热 (>39℃)"]
        if any(k in blob for k in ("痰",)):
            return ["无痰/干咳", "白痰", "黄/绿痰", "痰中带血丝"]
        if any(k in blob for k in ("大便", "排便", "腹泻", "便血", "便秘")):
            return ["大便正常", "稀便/水样", "干结/便秘", "带黏液或血"]
        if any(k in blob for k in ("排尿", "血尿", "尿液")):
            return ["无明显异常", "尿频/尿急/尿痛", "夜尿增多", "尿色异常/疑似血尿"]
        if any(k in blob for k in ("部位", "位置", "哪里")):
            return ["局部固定", "左侧为主", "右侧为主", "多处或放射痛"]
        if any(k in blob for k in ("进食", "吃饭", "饭前", "饭后")):
            return ["饭前加重", "饭后加重", "空腹/夜间明显", "与进食无明显关系"]
        if any(k in blob for k in ("程度", "严重", "评分", "加重")):
            return ["轻度可忍", "中度影响生活", "明显加重", "时轻时重"]
        if any(k in blob for k in ("已用药", "用药", "检查", "治疗")):
            return ["暂未用药/检查", "已自行用药未缓解", "已就诊并检查", "用药后有所好转"]
        if any(k in blob for k in ("过敏",)):
            return ["否认过敏史", "药物过敏", "食物/接触过敏", "不确定"]
        if any(k in blob for k in ("月经", "末次", "停经")):
            return ["月经规律未推迟", "已推迟", "不规律/经量异常", "不适用/不确定"]
        if any(k in blob for k in ("体重", "年龄")):
            return ["请补充具体数值", "近期体重稳定", "不确定"]
        if any(k in blob for k in ("伴随", "其他症状")):
            return ["无其他不适", "伴发热/乏力", "伴恶心/头晕", "伴其他症状（请补充）"]
        if re.search(r"(是否|有没有|有无|吗[？?]?$)", question):
            return ["有", "没有", "偶尔/轻微", "不确定"]
        return ["轻微/偶尔", "较明显/持续", "已加重", "不确定（请补充）"]

    @staticmethod
    def _slot_matches(required: str, key: str, value: str = "") -> bool:
        req = required.strip()
        k = key.strip()
        v = value.strip()
        if not req or not k:
            return False
        if req == k or req in k or k in req:
            return True
        if ("痒" in req or "渗出" in req) and v and any(w in v for w in ("痒", "痛", "渗出", "水疱")):
            return True
        synonym_groups = (
            ("部位", "位置", "受累"),
            ("持续时间", "时间", "时长", "多久"),
            ("过敏", "过敏史"),
            ("外观", "形态", "表现", "特征"),
            ("诱因", "接触", "场景", "饮食"),
            ("发热", "体温"),
            ("伴随", "严重", "其他症状"),
            ("既往", "慢病", "病史", "手术"),
            ("年龄", "月龄", "体重", "就诊对象"),
            ("精神", "进食", "饮水", "尿量"),
            ("排便", "呕吐", "反酸"),
            ("痰", "咳嗽"),
            ("已用药", "用药或检查", "已做检查", "退烧药", "药膏"),
            ("末次月经", "LMP", "停经"),
            ("排尿", "尿频", "尿急", "尿痛", "血尿"),
            ("受伤", "起病", "外伤"),
            ("放射", "麻木", "无力"),
            ("体重", "血糖", "饮食变化"),
        )
        for grp in synonym_groups:
            if any(tok in req for tok in grp) and any(tok in k for tok in grp):
                return True
        return False

    def _compute_slot_coverage(
        self,
        required_slots: list[str],
        extracted_slots: dict[str, str],
        slot_sources: dict[str, str],
    ) -> list[SlotCoverageItem]:
        items: list[SlotCoverageItem] = []
        for req in required_slots:
            matched_key = next(
                (k for k, v in extracted_slots.items() if str(v).strip() and self._slot_matches(req, k, str(v))),
                None,
            )
            if matched_key:
                items.append(
                    SlotCoverageItem(
                        slot=req,
                        filled=True,
                        value=str(extracted_slots[matched_key])[:60],
                        source=str(slot_sources.get(matched_key, "")),
                    )
                )
            else:
                items.append(SlotCoverageItem(slot=req, filled=False))
        return items

    def run(
        self,
        *,
        request_id: str,
        session_id: str,
        selected_department: str,
        patient_text: str,
        attachments: list[RawAttachment] | None = None,
        prior_state: dict[str, Any] | None = None,
        followup_round: int = 0,
        max_followup_rounds: int = 3,
        override_provider: ProviderConfig | None = None,
        event_cb: EventCallback | None = None,
    ) -> tuple[IntakeTurnResult, dict[str, Any]]:
        self._event_cb = event_cb
        base = dict(prior_state or {})
        raw_guard_cfg = base.pop("_guard_config", None)
        guard_mode = "assist" if self.guard_provider is not None else "off"
        guard_runtime: ProviderConfig | None = self.guard_provider
        if isinstance(raw_guard_cfg, dict):
            req_mode = str(raw_guard_cfg.get("mode") or "off").strip()
            if req_mode == "off":
                guard_mode = "off"
                guard_runtime = None
            elif req_mode in {"shadow", "dept_only", "assist"} and str(raw_guard_cfg.get("base_url") or "").strip():
                guard_mode = req_mode
                disable_think = bool(raw_guard_cfg.get("disable_thinking", True))
                guard_runtime = ProviderConfig(
                    provider_id="guard",
                    name="前置分诊守卫（MediGuard-Mini）",
                    base_url=str(raw_guard_cfg["base_url"]).strip(),
                    api_key=str(raw_guard_cfg.get("api_key") or "EMPTY"),
                    model=str(raw_guard_cfg.get("model") or "ShaddockNH3/mediguard-mini-4b-grpo").strip(),
                    supports_vision=False,
                    redact_pii=bool(raw_guard_cfg.get("redact_pii", False)),
                    enabled=True,
                    timeout_s=float(raw_guard_cfg.get("timeout_s") or 5.0),
                    allow_failover=False,
                    max_tokens=int(raw_guard_cfg.get("max_tokens") or 256),
                    extra_body={"chat_template_kwargs": {"enable_thinking": False}} if disable_think else {},
                )

        questionnaire = {
            str(k): str(v)
            for k, v in (base.get("questionnaire") or {}).items()
            if str(k).strip() and str(v).strip()
        }
        profile_snapshot = dict(base.get("profile_snapshot") or {})
        vitals = dict(base.get("vitals") or {})
        force_complete = bool(base.get("force_complete", False))
        init: IntakeState = {
            "request_id": request_id,
            "session_id": session_id,
            "selected_department": selected_department,
            "patient_text": patient_text,
            "evidences": base.get("evidences", []),
            "profile_snapshot": profile_snapshot,
            "vitals": vitals,
            "questionnaire": questionnaire,
            "visit_type": str(base.get("visit_type") or "INITIAL").upper() if str(base.get("visit_type") or "").upper() in {"INITIAL", "FOLLOWUP"} else "INITIAL",
            "prior_meds": str(base.get("prior_meds") or ""),
            "prior_exams": str(base.get("prior_exams") or ""),
            "ice_concern": str(base.get("ice_concern") or ""),
            "force_complete": force_complete,
            "extracted_slots": base.get("extracted_slots", {}),
            "slot_sources": base.get("slot_sources", {}),
            "asked_slots": list(base.get("asked_slots") or []),
            "skill_required_slots": [],
            "attachments": attachments or [],
            "followup_round": followup_round,
            "max_followup_rounds": max_followup_rounds,
            "redacted_count": 0,
            "revision_count": 0,
            "trace": [],
            "override_provider": override_provider,
            "guard_mode": guard_mode,
            "guard_provider_runtime": guard_runtime,
        }
        try:
            final_state = self.graph.invoke(init)
        finally:
            self._event_cb = None

        soap = SoapDraft(**final_state.get("soap", {}))
        soap.plan = ""  # 双保险：Plan 永远为空

        ver_raw = final_state.get("verification")
        verification = verify_soap_draft(soap, [EvidenceItem(**e) for e in final_state.get("evidences", [])]) if not ver_raw else None
        from app.schemas.intake import VerificationReport
        ver_obj = VerificationReport(**ver_raw) if ver_raw else (verification or VerificationReport(passed=True))

        req_slots = list(final_state.get("skill_required_slots") or [])
        if not req_slots:
            sk = self.skills.get(final_state.get("skill_dept") or selected_department)
            req_slots = list(sk.required_slots) if sk else []
        slot_coverage = self._compute_slot_coverage(
            req_slots,
            final_state.get("extracted_slots", {}),
            final_state.get("slot_sources", {}),
        )

        result = IntakeTurnResult(
            status=final_state.get("status", "COMPLETED"),  # type: ignore[arg-type]
            triage_level=final_state.get("triage_level", "GREEN"),
            visit_type="FOLLOWUP" if final_state.get("visit_type") == "FOLLOWUP" else "INITIAL",
            selected_department=selected_department or final_state.get("skill_dept", ""),
            suggested_department=final_state.get("suggested_department", ""),
            department_match=final_state.get("department_match", True),
            red_flags=[RedFlagHit(**h) for h in final_state.get("red_flags", [])],
            assistant_message=final_state.get("assistant_message", ""),
            followup_questions=[FollowupQuestion(**q) for q in final_state.get("followup_questions", [])],
            extracted_slots=final_state.get("extracted_slots", {}),
            slot_coverage=slot_coverage,
            evidences=[EvidenceItem(**e) for e in final_state.get("evidences", [])],
            soap=soap,
            prep_checklist=PrepChecklist(**final_state.get("prep_checklist", {})),
            verification=ver_obj,
            trace=[TraceEvent(**t) for t in final_state.get("trace", [])],
            provider_used=final_state.get("provider_used", ""),
            model_used=final_state.get("model_used", ""),
            redacted_count=final_state.get("redacted_count", 0),
            followup_round=final_state.get("followup_round", followup_round),
            needs_manual_review=ver_obj.needs_manual_review or final_state.get("status") == "DEGRADED_FALLBACK",
            error_note=final_state.get("error_note"),
        )
        persisted = {
            "evidences": final_state.get("evidences", []),
            "profile_snapshot": profile_snapshot,
            "vitals": vitals,
            "questionnaire": questionnaire,
            "visit_type": final_state.get("visit_type", "INITIAL"),
            "prior_meds": final_state.get("prior_meds", ""),
            "prior_exams": final_state.get("prior_exams", ""),
            "ice_concern": final_state.get("ice_concern", ""),
            "extracted_slots": final_state.get("extracted_slots", {}),
            "slot_sources": final_state.get("slot_sources", {}),
            "asked_slots": final_state.get("asked_slots", []),
        }
        return result, persisted


def slot_sources_ref(slot_sources: dict[str, str], keys: tuple[str, ...]) -> str:
    for k in keys:
        if slot_sources.get(k):
            return str(slot_sources[k])
    return ""
