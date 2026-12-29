from __future__ import annotations

import json
import re
import time
from typing import Any

from langgraph.graph import END, StateGraph

from app.agent.complexity import assess_complexity
from app.agent.followup_policy import (
    compute_coverage_ratio,
    compute_slot_coverage,
    filter_redundant_followups,
    get_missing_slots,
    infer_followup_options,
    is_correction_text,
    merge_slot_value,
    should_stop_followup,
)
from app.agent.postprocess import (
    build_prep_checklist,
    clean_mechanical_opening,
    format_profile_evidence,
    format_vitals_text,
    postprocess_safety_and_soap,
)
from app.agent.prompts import build_followup_prompts, build_revision_prompts, build_synthesis_prompts
from app.agent.state import EVENT_CB_VAR, EventCallback, IntakeState, RawAttachment, emit_trace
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
    SoapDraft,
    TraceEvent,
    TriageLevel,
    VerificationReport,
)
from app.tools.guard import run_guard_classify
from app.tools.media import analyze_attachment, extract_json_object
from app.tools.red_flags import RedFlagChecker, classify_sublevel
from app.tools.skills_loader import DepartmentSkill, SkillRegistry
from app.tools.slot_extractor import extract_deterministic_slots, has_affirmative_intake

_PEDIATRIC_RE = re.compile(
    r"(宝宝|小孩|儿童|患儿|婴儿|新生儿|幼儿|小儿|满月|百天|婴幼儿|"
    r"(?:宝宝|孩子|患儿|男婴|女婴|儿子|女儿)\s*(?:\d{1,2}\s*岁|\d{1,2}\s*个?月)|"
    r"(?<!持续)(?<!已经)(?<!了)(?<!近)(?<!有)(?<!大概)\b(?:[1-9]|1[0-9]|2\d|3[0-5])\s*个月(?:大|龄))"
)
_ADULT_AGE_RE = re.compile(r"(?:今年|年龄|患者|他|她|我爸|我妈|爸爸|妈妈|老人)\s*(?:1[4-9]|[2-9]\d|1\d\d)\s*岁")


def _build_ev_block(evidences: list[EvidenceItem]) -> str:
    return "\n".join(
        f"[{e.id}] ({e.label}): {e.content}"
        + (
            " | 化验明细: " + "; ".join(f"{r.name}={r.value}{r.unit}(参考{r.reference},{r.flag})" for r in e.lab_rows)
            if e.lab_rows
            else ""
        )
        for e in evidences
    )


def _check_l3_urgency(data: dict[str, Any], evidences: list[EvidenceItem], state: IntakeState, t0: float) -> bool:
    urg_raw = data.get("urgency_check") or {}
    if not (isinstance(urg_raw, dict) and str(urg_raw.get("level") or "").upper() == "RED"):
        return False
    patient_only_txt = " ".join(e.content for e in evidences if e.kind in {"patient_text", "followup_answer"}).strip()
    has_contrast = bool(re.search(r"(但|却|可是|不过|然而|反而|今天|刚刚|刚才|现在|突发|突然|昨天|中午|晚上)", patient_only_txt))
    looks_pure_neg = (
        bool(patient_only_txt)
        and not has_contrast
        and re.match(r"^(?:我)?(?:没有|没|无|否认)", patient_only_txt)
        and not re.search(r"(剧痛|大汗|冷汗|昏迷|晕倒|吐血|咯血|鲜血|喘不上|窒息|抽搐|抽风|歪|抬不起来|流了好多血)", patient_only_txt)
    )
    if looks_pure_neg:
        return False
    l3_title = str(urg_raw.get("title") or "疑似急危重症信号").strip()[:24]
    l3_dept = str(urg_raw.get("department") or "急诊科").strip()[:16] or "急诊科"
    l3_reason = str(urg_raw.get("reason") or "语义复核提示存在急危风险，建议立即急诊评估。").strip()[:120]
    state["triage_level"] = "RED"
    state["triage_sublevel"] = "RED_IMMEDIATE"
    hits = list(state.get("red_flags") or [])
    hits.append(RedFlagHit(rule_id="l2_semantic_red", level="RED", department=l3_dept, title=l3_title, description=l3_reason).model_dump())
    state["red_flags"] = hits
    emit_trace(state, "urgency_review", "语义急危升级", t0, f"L3 语义复核命中：{l3_title}（{l3_dept}）")
    return True


def _resolve_dept_suggestion(data: dict[str, Any], state: IntakeState) -> tuple[str, bool]:
    selected_dept = state.get("selected_department") or state.get("skill_dept", "")
    suggested = str(data.get("suggested_department") or state.get("skill_dept") or selected_dept)
    dept_match = bool(data.get("department_match", True))
    fallback_dept = state.get("matched_dept") or state.get("skill_dept") or ""

    # 儿科防误劫持：已选儿科（或档案为儿童）且非急诊/明显外科外伤时，儿童常见消化/呼吸/耳鼻喉/皮肤症状统一留在儿科
    pf = state.get("profile_snapshot") or {}
    pf_age = pf.get("age_years")
    is_child_ctx = (
        selected_dept == "儿科"
        or pf.get("relation") == "儿童"
        or (pf_age is not None and int(pf_age) < 14)
    )
    adult_internal_depts = {"消化内科", "呼吸内科", "耳鼻喉科", "皮肤科", "心内科", "神经内科", "内分泌科", "通用预问诊"}
    if is_child_ctx and selected_dept == "儿科" and suggested in adult_internal_depts:
        return "儿科", True

    if state.get("skill_dept") == "通用预问诊" and selected_dept and selected_dept not in {"通用", "通用预问诊"}:
        suggested = selected_dept
        dept_match = True
    elif selected_dept and suggested and (selected_dept not in suggested and suggested not in selected_dept):
        dept_match = False
    elif not dept_match and fallback_dept and fallback_dept not in {selected_dept, "通用预问诊"}:
        suggested = fallback_dept
    return suggested, dept_match


class MedMindIntakeAgent:
    """MedMind v3 双阶段解耦预问诊编排器（LangGraph + ContextVar 并发安全 + 动态轮次）。"""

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
        self.graph = self._compile()

    def _compile(self) -> Any:
        g: StateGraph = StateGraph(IntakeState)
        g.add_node("privacy_redact", self._node_redact)
        g.add_node("check_red_flags", self._node_red_flags)
        g.add_node("guard_classify", self._node_guard_classify)
        g.add_node("escalate_red_flag", self._node_escalate)
        g.add_node("inspect_attachments", self._node_attachments)
        g.add_node("route_and_assess", self._node_route_and_assess)
        g.add_node("followup_turn", self._node_followup_turn)
        g.add_node("synthesize_soap", self._node_synthesize_soap)
        g.add_node("verify_draft", self._node_verify)
        g.add_node("revise_draft", self._node_revise_draft)

        g.set_entry_point("privacy_redact")
        g.add_edge("privacy_redact", "check_red_flags")
        g.add_conditional_edges(
            "check_red_flags",
            lambda s: "red"
            if s.get("triage_level") == "RED"
            else ("guard" if (s.get("guard_provider_runtime") is not None and s.get("guard_mode", "off") != "off") else "continue"),
            {"red": "escalate_red_flag", "guard": "guard_classify", "continue": "inspect_attachments"},
        )
        g.add_conditional_edges(
            "guard_classify",
            lambda s: "red" if s.get("triage_level") == "RED" else "continue",
            {"red": "escalate_red_flag", "continue": "inspect_attachments"},
        )
        g.add_edge("escalate_red_flag", END)
        g.add_edge("inspect_attachments", "route_and_assess")
        g.add_conditional_edges(
            "route_and_assess",
            lambda s: "followup" if not s.get("should_synthesize", True) else "synthesize",
            {"followup": "followup_turn", "synthesize": "synthesize_soap"},
        )
        g.add_conditional_edges(
            "followup_turn",
            lambda s: "red"
            if s.get("triage_level") == "RED"
            else (
                "verify"
                if s.get("status") in {"COMPLETED", "DEPARTMENT_MISMATCH"} and s.get("soap") and not s.get("should_synthesize")
                else ("synthesize" if s.get("should_synthesize") else "done")
            ),
            {"red": "escalate_red_flag", "verify": "verify_draft", "synthesize": "synthesize_soap", "done": END},
        )
        g.add_conditional_edges(
            "synthesize_soap",
            lambda s: "verify" if s.get("status") in {"COMPLETED", "DEPARTMENT_MISMATCH"} else "done",
            {"verify": "verify_draft", "done": END},
        )
        g.add_conditional_edges(
            "verify_draft",
            lambda s: "revise" if (not s.get("verification", {}).get("passed", True) and s.get("revision_count", 0) < 1) else "done",
            {"revise": "revise_draft", "done": END},
        )
        g.add_edge("revise_draft", "verify_draft")
        return g.compile()

    def _call_json(self, state: IntakeState, system_prompt: str, user_prompt: str) -> tuple[dict[str, Any], Any]:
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
            user_prompt = user_prompt + "\n\n【注意】请精简每条 text 到 30 字以内，只输出合法 JSON 对象。"
        if not data or res is None:
            raise ValueError("模型未返回可解析 JSON")
        return data, res

    def _node_redact(self, state: IntakeState) -> IntakeState:
        t0 = time.perf_counter()
        evs = list(state.get("evidences", []))
        slots = dict(state.get("extracted_slots", {}))
        slot_sources = dict(state.get("slot_sources", {}))
        slot_history = list(state.get("slot_history", []))
        total_redacted = 0
        new_gains = 0

        profile = state.get("profile_snapshot") or {}
        if profile and not any(e.get("id") == "档1" for e in evs):
            masked_pf, cnt = redact_pii(format_profile_evidence(profile))
            total_redacted += cnt
            evs.insert(0, EvidenceItem(id="档1", kind="profile", label="常驻健康档案快照（脱敏）", content=masked_pf).model_dump())
            ast = str(profile.get("allergy_status") or "UNKNOWN")
            if ast == "DENIED":
                merge_slot_value(slots, slot_sources, slot_history, "过敏史", "否认已知过敏", "档1")
            elif ast == "PRESENT":
                subs = "、".join(str(a.get("substance", "")) for a in (profile.get("allergies") or []) if isinstance(a, dict) and a.get("substance"))
                if subs:
                    merge_slot_value(slots, slot_sources, slot_history, "过敏史", subs, "档1")
            if profile.get("age_label"):
                merge_slot_value(slots, slot_sources, slot_history, "年龄", str(profile["age_label"]), "档1")
            if profile.get("pmh"):
                merge_slot_value(slots, slot_sources, slot_history, "既往慢病史", "、".join(str(x) for x in profile["pmh"]), "档1")

        questionnaire = state.get("questionnaire") or {}
        vitals = state.get("vitals") or {}
        if (questionnaire or vitals) and not any(e.get("id") == "表1" for e in evs):
            parts: list[str] = []
            for k, v in questionnaire.items():
                key, val = str(k).strip(), str(v).strip()
                if not key or not val:
                    continue
                masked_val, cnt = redact_pii(val)
                total_redacted += cnt
                parts.append(f"{key}：{masked_val}")
                merge_slot_value(slots, slot_sources, slot_history, key, masked_val, "表1")
            vitals_text = format_vitals_text(vitals)
            if vitals_text:
                parts.append(f"自测体征（待诊室复核）：{vitals_text}")
                if vitals.get("temperature_c") not in (None, ""):
                    merge_slot_value(slots, slot_sources, slot_history, "体温情况", f"{vitals['temperature_c']}℃（自测）", "表1")
            if parts:
                insert_pos = 1 if any(e.get("id") == "档1" for e in evs) else 0
                evs.insert(insert_pos, EvidenceItem(id="表1", kind="questionnaire", label="当次轻问卷与自测体征", content="；".join(parts)).model_dump())

        tx_parts: list[str] = []
        prior_meds, prior_exams, ice_concern = str(state.get("prior_meds") or "").strip(), str(state.get("prior_exams") or "").strip(), str(state.get("ice_concern") or "").strip()
        if prior_meds:
            m_val, cnt = redact_pii(prior_meds)
            total_redacted += cnt
            tx_parts.append(f"本次已用药/涂药：{m_val}")
            merge_slot_value(slots, slot_sources, slot_history, "本次已用药", m_val, "疗1")
        if prior_exams:
            e_val, cnt = redact_pii(prior_exams)
            total_redacted += cnt
            tx_parts.append(f"本次已做检查：{e_val}")
            merge_slot_value(slots, slot_sources, slot_history, "本次已做检查", e_val, "疗1")
        if ice_concern:
            i_val, cnt = redact_pii(ice_concern)
            total_redacted += cnt
            tx_parts.append(f"患者担忧/就诊期望(ICE)：{i_val}")
        if tx_parts and not any(e.get("id") == "疗1" for e in evs):
            evs.append(EvidenceItem(id="疗1", kind="treatment_history", label="本次诊疗经过与核心诉求", content="；".join(tx_parts)).model_dump())

        raw = state.get("patient_text", "")
        redacted, n = redact_pii(raw)
        total_redacted += n
        state["redacted_text"] = redacted
        state["redacted_count"] = state.get("redacted_count", 0) + total_redacted

        if redacted.strip():
            msg_count = sum(1 for e in evs if e.get("kind") in {"patient_text", "followup_answer"})
            ev_id = str(msg_count + 1)
            ev_kind = "patient_text" if msg_count == 0 else "followup_answer"
            evs.append(EvidenceItem(id=ev_id, kind=ev_kind, label="患者原话" if msg_count == 0 else "追问回答", content=redacted.strip()).model_dump())
            allow_override = (ev_kind == "followup_answer") and is_correction_text(redacted.strip())
            for dk, dv in extract_deterministic_slots(redacted.strip()).items():
                if merge_slot_value(slots, slot_sources, slot_history, dk, dv, ev_id, allow_override=allow_override):
                    new_gains += 1
            if ev_kind == "followup_answer" or state.get("followup_round", 0) > 0:
                for seg in re.split(r"[；;\n]+", redacted.strip()):
                    m = re.match(r"^\s*([^\s:：]{2,20})\s*[:：]\s*(.+?)\s*$", seg)
                    if m and merge_slot_value(slots, slot_sources, slot_history, m.group(1), m.group(2), ev_id, allow_override=True):
                        new_gains += 1

        state["evidences"] = evs
        state["extracted_slots"] = slots
        state["slot_sources"] = slot_sources
        state["slot_history"] = slot_history
        state["new_slot_count"] = new_gains
        emit_trace(state, "privacy_redact", "已脱敏" if total_redacted else "无需脱敏", t0, f"脱敏敏感字段 {total_redacted} 处。")
        return state

    def _node_red_flags(self, state: IntakeState) -> IntakeState:
        t0 = time.perf_counter()
        combined = " ".join(e.get("content", "") for e in state.get("evidences", []) if e.get("kind") != "profile")
        _, hits_txt = self.red_flags.check(combined, state.get("profile_snapshot"))
        _, hits_vt = self.red_flags.check_vitals(state.get("vitals"), state.get("profile_snapshot"))
        all_hits = hits_txt + hits_vt
        lvl: TriageLevel = "RED" if any(h.level == "RED" for h in all_hits) else ("YELLOW" if any(h.level == "YELLOW" for h in all_hits) else "GREEN")
        state["triage_level"] = lvl
        state["triage_sublevel"] = classify_sublevel(lvl, all_hits, state.get("vitals"))
        state["red_flags"] = [h.model_dump() for h in all_hits]
        summary = f"级别 {lvl}（{state['triage_sublevel']}）" + (f"，命中 {all_hits[0].title}" if all_hits else "，未命中急危规则")
        emit_trace(state, "check_red_flags", "命中急危" if lvl == "RED" else ("优先关注" if lvl == "YELLOW" else "未命中"), t0, summary)
        return state

    def _node_guard_classify(self, state: IntakeState) -> IntakeState:
        guard_cfg = state.get("guard_provider_runtime")
        mode = str(state.get("guard_mode") or "off")
        if guard_cfg is None or mode == "off":
            return state
        t0 = time.perf_counter()
        patient_evs = [e.get("content", "") for e in state.get("evidences", []) if e.get("kind") in {"patient_text", "followup_answer", "questionnaire"}]
        source_text = " ".join(x for x in patient_evs if x).strip()
        if not guard_cfg.redact_pii and len(patient_evs) <= 1 and (state.get("patient_text") or "").strip():
            source_text = (state.get("patient_text") or "").strip()
        decision, elapsed_ms, err = run_guard_classify(
            self.gateway, guard_cfg, patient_text=source_text,
            selected_department=state.get("selected_department", ""),
            department_options=self.skills.list_departments(),
        )
        if decision is None:
            emit_trace(state, "guard_classify", "降级跳过", t0, f"守卫未生效（{err or 'unknown'}），继续主流程。")
            return state
        detail = {"mode": mode, "model": guard_cfg.model, "triage_level": decision.triage_level, "suggested_department": decision.suggested_department, "department_match": decision.department_match, "risk_tags": list(decision.risk_tags)}
        if mode == "shadow":
            emit_trace(state, "guard_classify", "影子观测", t0, f"影子观测：级别 {decision.triage_level}（{elapsed_ms}ms，不拦截）", detail=detail)
            return state
        state["guard_suggested_dept"] = decision.suggested_department
        state["guard_risk_tags"] = list(decision.risk_tags)
        if mode == "dept_only":
            emit_trace(state, "guard_classify", "错科提示", t0, f"仅错科提示：推荐「{decision.suggested_department or '未指定'}」（{elapsed_ms}ms）", detail=detail)
            return state
        if decision.triage_level == "RED":
            title = decision.red_flag_title or "守卫语义识别高危信号"
            hit = RedFlagHit(rule_id="guard_semantic_red", level="RED", department="急诊科", title=title, description=decision.red_flag_reason or "前置守卫提示存在急危风险，建议立即急诊评估。")
            state["triage_level"] = "RED"
            state["triage_sublevel"] = "RED_IMMEDIATE"
            state["red_flags"] = list(state.get("red_flags") or []) + [hit.model_dump()]
            emit_trace(state, "guard_classify", "命中急危", t0, f"{title}（{elapsed_ms}ms，旁路云端）", detail=detail)
            return state
        if decision.triage_level == "YELLOW" and state.get("triage_level") == "GREEN":
            state["triage_level"] = "YELLOW"
            state["triage_sublevel"] = "YELLOW_PRIORITY"
        emit_trace(state, "guard_classify", "通过", t0, f"级别 {decision.triage_level}（{elapsed_ms}ms）", detail=detail)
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
        state["triage_sublevel"] = "RED_IMMEDIATE"
        state["suggested_department"] = hits[0].department if hits else "急诊科"
        state["department_match"] = True
        state["followup_questions"] = []
        state["assistant_message"] = f"检测到高危症状信号（{titles}），已暂停常规追问。请立即前往医院急诊分诊台或拨打 120 寻求现场医疗救助。"
        obj_lines: list[ClinicalLine] = []
        vitals_text = format_vitals_text(state.get("vitals") or {})
        if vitals_text:
            obj_lines.append(ClinicalLine(text=f"患者自测体征（待诊室复核）：{vitals_text}", evidence_refs=["表1"], missing=False, origin="deterministic_vital"))
        cc_text = (patient_evs[0].content[:40] if patient_evs else (titles[:40] or "急危信号待评估")).strip()
        state["soap"] = SoapDraft(
            chief_complaint=cc_text,
            subjective=[ClinicalLine(text=subj_text, evidence_refs=[first_ref])] if subj_text else [],
            objective=obj_lines,
            assessment_hints=[ClinicalLine(text=f"触发急危规则：{titles}，已向患者发出急诊分诊提示。", evidence_refs=[first_ref], origin="system_safety")],
            plan="",
            missing_info=["需急诊医护现场评估生命体征"],
        ).model_dump()
        state["prep_checklist"] = PrepChecklist(
            timeline=[e.content for e in (patient_evs or evs)[:3]],
            bring_items=["身份证件与医保卡", "既往慢病用药清单（如有）"],
            questions_for_doctor=["请现场急诊医护立即分诊评估"],
        ).model_dump()
        emit_trace(state, "escalate_red_flag", "已升级", t0, f"旁路常规追问，建议急诊（{titles}）。")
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
                    self.gateway, ev_id=ev_id, filename=att.get("filename", "upload.jpg"),
                    kind=att.get("kind", "skin_photo"), mime_type=att.get("mime_type", "image/jpeg"),
                    content=att.get("content", b""), override=override,
                )
                state["redacted_count"] = state.get("redacted_count", 0) + redacted_n
                if prov:
                    state["provider_used"] = prov
                    state["model_used"] = model
                evs.append(item.model_dump())
                emit_trace(state, "parse_lab_report" if att.get("kind") == "lab_report" else "inspect_image", "完成" if item.quality_ok else "已拒识", t0, item.content[:80])
            except Exception as exc:  # noqa: BLE001
                err_item = EvidenceItem(id=ev_id, kind="lab_report" if att.get("kind") == "lab_report" else "skin_photo", label=f"{att.get('filename', 'upload')}（暂未解析）", content=f"图片分析暂不可用：{type(exc).__name__}", quality_ok=False, rejected_reason=str(exc)[:120])
                evs.append(err_item.model_dump())
                emit_trace(state, "inspect_attachment", "失败降级", t0, f"附件解析异常：{type(exc).__name__}")
        state["evidences"] = evs
        return state

    def _node_route_and_assess(self, state: IntakeState) -> IntakeState:
        t0 = time.perf_counter()
        selected = (state.get("selected_department") or "").strip()
        symptom_text = " ".join(e.get("content", "") for e in state.get("evidences", []) if e.get("kind") in {"patient_text", "followup_answer", "questionnaire", "skin_photo", "lab_report"})
        matched_skill: DepartmentSkill | None = self.skills.match_from_text(symptom_text)
        state["matched_dept"] = matched_skill.department if matched_skill else ""
        selected_skill: DepartmentSkill | None = self.skills.get(selected) if selected and selected not in {"通用", "通用预问诊"} else None

        target_person = str((state.get("questionnaire") or {}).get("就诊对象", ""))
        pf = state.get("profile_snapshot") or {}
        pf_age_raw = pf.get("age_years")
        pf_is_adult = pf_age_raw is not None and int(pf_age_raw) >= 14 and pf.get("relation") != "儿童"
        pf_is_child = pf.get("relation") == "儿童" or (pf_age_raw is not None and int(pf_age_raw) < 14)
        is_pediatric = (
            selected == "儿科"
            or pf_is_child
            or ("儿童" in target_person or "宝宝" in target_person)
            or (not pf_is_adult and not _ADULT_AGE_RE.search(symptom_text) and bool(_PEDIATRIC_RE.search(symptom_text)))
        )
        is_explicit_uncovered = bool(selected) and selected not in {"通用", "通用预问诊"} and selected_skill is None
        if is_explicit_uncovered:
            skill = self.skills.get_general()
        elif selected_skill is not None:
            skill = selected_skill
        elif is_pediatric and self.skills.get("儿科") is not None:
            skill = self.skills.get("儿科")
        else:
            guard_skill = self.skills.get((state.get("guard_suggested_dept") or "").strip())
            skill = matched_skill or guard_skill or self.skills.get_general()

        req_slots = list(skill.required_slots) if skill else []
        crit_slots = list(skill.critical_slots) if skill else []
        state["skill_dept"] = skill.department if skill else (selected or "通用")
        state["skill_path"] = skill.path if skill else ""
        state["skill_body"] = skill.body if skill else ""
        state["skill_required_slots"] = req_slots
        state["skill_critical_slots"] = crit_slots

        tier, auto_max = assess_complexity(
            visit_type=state.get("visit_type", "INITIAL"),
            symptom_text=symptom_text,
            profile=pf,
            questionnaire=state.get("questionnaire"),
            extracted_slots=state.get("extracted_slots"),
            required_slots=req_slots,
            explicit_tier=state.get("explicit_complexity_tier", ""),
        )
        explicit_max = state.get("explicit_max_rounds")
        eff_max = explicit_max if (explicit_max is not None and explicit_max > 0) else auto_max
        state["complexity_tier"] = tier
        state["adaptive_max_rounds"] = eff_max
        state["max_followup_rounds"] = eff_max

        stop, reason = should_stop_followup(
            followup_round=state.get("followup_round", 0),
            max_rounds=eff_max,
            force_complete=bool(state.get("force_complete", False)),
            required_slots=req_slots,
            critical_slots=crit_slots,
            extracted_slots=state.get("extracted_slots") or {},
            asked_slots=state.get("asked_slots") or [],
            zero_gain_streak=int(state.get("zero_gain_streak", 0)),
            reopen_turn=bool(state.get("reopen_turn", False)),
        )
        state["should_synthesize"] = stop
        emit_trace(
            state,
            "route_and_assess",
            "准备合成" if stop else "进入追问",
            t0,
            f"加载 {state['skill_path'] or '默认'} · 复杂度 {tier}（上限 {eff_max} 轮）" + (f" · 收口:{reason}" if stop else ""),
        )
        return state

    def _mismatch_hint(self, state: IntakeState) -> str:
        selected_dept = state.get("selected_department") or ""
        matched_dept = state.get("matched_dept") or ""
        if selected_dept and matched_dept and matched_dept != selected_dept and state.get("skill_dept") != "通用预问诊":
            return (
                f"\n【挂科核查提示】患者拟挂「{selected_dept}」，但症状文本高度匹配「{matched_dept}」。"
                f"若确认明显不属于「{selected_dept}」，请将 department_match 设为 false、suggested_department 设为「{matched_dept}」，"
                f"温和提示改挂，严禁继续按「{selected_dept}」提问！"
            )
        return ""

    def _node_followup_turn(self, state: IntakeState) -> IntakeState:
        """阶段 A：轻量追问轮（零 SOAP 输出，大幅降低耗时与截断降级）。"""
        t0 = time.perf_counter()
        evidences = [EvidenceItem(**e) for e in state.get("evidences", [])]
        req_slots = state.get("skill_required_slots") or []
        crit_slots = state.get("skill_critical_slots") or req_slots[:3]
        asked_slots = list(state.get("asked_slots") or [])
        existing_slots = dict(state.get("extracted_slots") or {})
        missing_crit = get_missing_slots(crit_slots, existing_slots, asked_slots)
        missing_req = get_missing_slots(req_slots, existing_slots, asked_slots)

        sys_p, usr_p = build_followup_prompts(
            state=state,
            ev_block=_build_ev_block(evidences),
            dept_list="、".join(self.skills.list_departments()),
            missing_critical=missing_crit,
            missing_required=missing_req,
            mismatch_hint=self._mismatch_hint(state),
        )
        try:
            data, _ = self._call_json(state, sys_p, usr_p)
        except Exception as exc:  # noqa: BLE001
            emit_trace(state, "followup_turn", "转入兜底合成", t0, f"轻量追问调用失败：{type(exc).__name__}")
            state["should_synthesize"] = True
            return state

        if _check_l3_urgency(data, evidences, state, t0):
            return state

        # 合并本轮槽位更新并计算真实信息增益
        slot_sources = dict(state.get("slot_sources") or {})
        slot_history = list(state.get("slot_history") or [])
        latest_ref = next((e.id for e in reversed(evidences) if e.kind in {"patient_text", "followup_answer"}), "1")
        patient_raw = " ".join(e.content for e in evidences if e.kind in {"patient_text", "followup_answer"})
        has_tx_ev = any(e.id == "疗1" for e in evidences)
        patient_has_tx = has_tx_ev or has_affirmative_intake(patient_raw)
        allow_override = is_correction_text(state.get("redacted_text") or "")
        gains = int(state.get("new_slot_count", 0))
        for k, v in (data.get("slot_updates") or data.get("extracted_slots") or {}).items():
            if "已用药" in str(k) and not patient_has_tx:
                continue
            if merge_slot_value(existing_slots, slot_sources, slot_history, str(k), str(v), latest_ref, allow_override=allow_override):
                gains += 1
        state["extracted_slots"] = existing_slots
        state["slot_sources"] = slot_sources
        state["slot_history"] = slot_history
        state["pertinent_negatives_delta"] = [str(x).strip() for x in (data.get("pertinent_negatives_delta") or []) if str(x).strip()]

        suggested, dept_match = _resolve_dept_suggestion(data, state)
        state["suggested_department"] = suggested
        state["department_match"] = dept_match
        selected_dept = state.get("selected_department") or ""

        if not dept_match and selected_dept and suggested and suggested != selected_dept:
            state["followup_questions"] = []
            state["should_synthesize"] = False
            state["status"] = "DEPARTMENT_MISMATCH"
            msg = clean_mechanical_opening(str(data.get("assistant_message") or ""), is_followup=False)
            if suggested not in msg or (selected_dept in msg and "改挂" not in msg and "建议前往" not in msg):
                msg = f"根据您描述的主要症状，当前所选「{selected_dept}」可能不太对口，建议改挂「{suggested}」后继续预问诊或由导诊台确认。"
            state["assistant_message"] = msg
            state["soap"] = SoapDraft(
                chief_complaint=(state.get("redacted_text") or "")[:20],
                subjective=[ClinicalLine(text=e.content, evidence_refs=[e.id]) for e in evidences if e.kind in {"patient_text", "followup_answer"}][:3],
                assessment_hints=[ClinicalLine(text=f"当前所选「{selected_dept}」可能错科，建议改挂「{suggested}」继续预问诊。", evidence_refs=[latest_ref], origin="system_safety")],
                plan="",
            ).model_dump()
            emit_trace(state, "followup_turn", "科室不匹配", t0, f"建议改挂「{suggested}」（可一键转科续聊）。")
            return state

        raw_qs = data.get("followup_questions") or []
        questions = [
            FollowupQuestion(
                slot=str(q.get("slot", "补充信息")),
                question=str(q.get("question", "")),
                options=([str(o).strip() for o in (q.get("options") or []) if str(o).strip()][:4])
                or infer_followup_options(str(q.get("slot", "")), str(q.get("question", ""))),
            ).model_dump()
            for q in raw_qs[:2]
            if isinstance(q, dict) and q.get("question")
        ]
        for q in questions:
            if len(q.get("options") or []) < 2:
                q["options"] = infer_followup_options(str(q.get("slot", "")), str(q.get("question", "")))
        if questions:
            questions = filter_redundant_followups(questions, patient_raw, asked_slots, existing_slots)

        # 若有 inline soap（兼容单轮 mock），直接走内联合成而不触发缺失红线追问兜底
        raw_inline_soap = data.get("soap")
        has_inline_soap = isinstance(raw_inline_soap, dict) and bool(
            raw_inline_soap.get("subjective") or raw_inline_soap.get("assessment_hints") or raw_inline_soap.get("chief_complaint")
        )
        if has_inline_soap and (bool(data.get("should_complete", False)) or not questions):
            return self._apply_synthesis_payload(state, data, evidences, t0, model_label=state.get("model_used", ""))

        # 确定性早停护栏：前 2 轮仍有红线必查缺口且患者未错科时，不因模型提前收口或漏题而放弃关键追问
        still_missing_crit = get_missing_slots(crit_slots, existing_slots, asked_slots)
        cur_round = int(state.get("followup_round", 0))
        if not questions and still_missing_crit and cur_round < 2 and dept_match and not state.get("reopen_turn"):
            fallback_slot = still_missing_crit[0]
            fq_text = f"请问您的「{fallback_slot}」具体是什么情况？"
            questions = [
                FollowupQuestion(
                    slot=fallback_slot,
                    question=fq_text,
                    options=infer_followup_options(fallback_slot, fq_text),
                ).model_dump()
            ]
        elif (bool(data.get("should_complete", False)) or not questions) and not (still_missing_crit and cur_round == 0 and dept_match):
            state["should_synthesize"] = True
            emit_trace(state, "followup_turn", "收敛转终稿", t0, "核心信息已齐或无有效新追问，转入 SOAP 合成。")
            return state
        elif bool(data.get("should_complete", False)) and still_missing_crit and cur_round == 0 and dept_match:
            # 第 1 轮模型误设 should_complete=true，但返回了有效追问时，继续追问
            pass

        for q in questions:
            qs = str(q.get("slot", "")).strip()
            if qs and qs not in asked_slots:
                asked_slots.append(qs)
        state["asked_slots"] = asked_slots
        state["zero_gain_streak"] = 0 if (state.get("followup_round", 0) == 0 or gains > 0) else int(state.get("zero_gain_streak", 0)) + 1
        state["followup_round"] = state.get("followup_round", 0) + 1
        state["followup_questions"] = questions
        state["assistant_message"] = clean_mechanical_opening(str(data.get("assistant_message") or ""), is_followup=True)
        state["should_synthesize"] = False
        state["status"] = "NEED_FOLLOWUP"
        state["soap"] = SoapDraft(plan="").model_dump()
        emit_trace(state, "followup_turn", "需追问", t0, f"第 {state['followup_round']}/{state['adaptive_max_rounds']} 轮，生成 {len(questions)} 题（轻量模式）。")
        return state

    def _apply_synthesis_payload(self, state: IntakeState, data: dict[str, Any], evidences: list[EvidenceItem], t0: float, *, model_label: str) -> IntakeState:
        suggested, dept_match = _resolve_dept_suggestion(data, state)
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

        merged_slots = dict(state.get("extracted_slots") or {})
        merged_sources = dict(state.get("slot_sources") or {})
        slot_history = list(state.get("slot_history") or [])
        latest_ref = next((e.id for e in reversed(evidences) if e.kind in {"patient_text", "followup_answer"}), "表1" if any(e.id == "表1" for e in evidences) else "1")
        patient_raw = " ".join(e.content for e in evidences if e.kind in {"patient_text", "followup_answer"})
        patient_has_tx = any(e.id == "疗1" for e in evidences) or has_affirmative_intake(patient_raw)
        for k, v in (data.get("extracted_slots") or {}).items():
            if "已用药" in str(k) and not patient_has_tx:
                continue
            merge_slot_value(merged_slots, merged_sources, slot_history, str(k), str(v), latest_ref)
        if not patient_has_tx:
            for med_k in [k for k in list(merged_slots.keys()) if "已用药" in k and "暂未" not in str(merged_slots.get(k, ""))]:
                merged_slots.pop(med_k, None)
                merged_sources.pop(med_k, None)

        soap, patient_echoes = postprocess_safety_and_soap(
            soap=soap, evidences=evidences,
            profile=state.get("profile_snapshot") or {}, vitals=state.get("vitals") or {},
            extracted_slots=merged_slots, slot_sources=merged_sources,
            selected_dept=state.get("selected_department") or "", skill_dept=state.get("skill_dept") or "",
            questions=[],
        )

        state["extracted_slots"] = merged_slots
        state["slot_sources"] = merged_sources
        state["slot_history"] = slot_history
        state["suggested_department"] = suggested
        state["department_match"] = dept_match
        state["followup_questions"] = []
        state["should_synthesize"] = False
        state["soap"] = soap.model_dump()
        state["prep_checklist"] = build_prep_checklist(data.get("prep_checklist")).model_dump()

        base_msg = clean_mechanical_opening(str(data.get("assistant_message") or ""), is_followup=False)
        if any(k in base_msg for k in ("请提供更多", "继续提供", "继续补充", "更多细节")):
            base_msg = "关键信息已收集完成，已为您整理好预问诊简报与准备清单，供接诊医生结合面诊查体进一步评估。"
        selected_dept = state.get("selected_department") or ""
        if not dept_match:
            state["status"] = "DEPARTMENT_MISMATCH"
            if selected_dept and suggested and (suggested not in base_msg or (selected_dept in base_msg and "改挂" not in base_msg and "建议前往" not in base_msg)):
                base_msg = f"根据您描述的主要症状，当前所选「{selected_dept}」可能不太对口，建议改挂「{suggested}」后继续预问诊或由导诊台确认。"
        else:
            state["status"] = "COMPLETED"
        echo_parts = [e for e in patient_echoes if e[:8] not in base_msg and not ("过敏" in e and "过敏" in base_msg) and not ("吞饭" in e and "吞饭" in base_msg)]
        state["assistant_message"] = "\n".join([*echo_parts, base_msg]) if echo_parts else base_msg
        emit_trace(state, "synthesize_soap", "草稿完成", t0, f"已生成 SOAP 终稿（{model_label}）。")
        return state

    def _node_synthesize_soap(self, state: IntakeState) -> IntakeState:
        """阶段 B：终稿合成轮（生成完整三态分离 SOAP 与患者准备清单）。"""
        t0 = time.perf_counter()
        evidences = [EvidenceItem(**e) for e in state.get("evidences", [])]
        sys_p, usr_p = build_synthesis_prompts(
            state=state,
            ev_block=_build_ev_block(evidences),
            dept_list="、".join(self.skills.list_departments()),
            mismatch_hint=self._mismatch_hint(state),
        )
        try:
            data, res = self._call_json(state, sys_p, usr_p)
        except Exception as exc:  # noqa: BLE001
            state["status"] = "DEGRADED_FALLBACK"
            state["error_note"] = f"{type(exc).__name__}: {str(exc)[:140]}"
            state["suggested_department"] = state.get("selected_department") or "待人工分诊"
            state["department_match"] = True
            state["assistant_message"] = "当前 AI 分析服务暂不可用，已完整保留您的原始描述与资料，交由医生人工查看。"
            state["soap"] = SoapDraft(
                subjective=[ClinicalLine(text=e.content, evidence_refs=[e.id]) for e in evidences if e.kind in {"patient_text", "followup_answer"}],
                objective=[ClinicalLine(text=e.content, evidence_refs=[e.id]) for e in evidences if e.kind in {"skin_photo", "lab_report"}],
                assessment_hints=[ClinicalLine(text="AI 服务降级，请医生结合原始记录人工评估。", missing=True)],
                plan="",
                missing_info=["AI 暂不可用，需人工补充审核"],
            ).model_dump()
            emit_trace(state, "synthesize_soap", "降级兜底", t0, f"调用失败：{type(exc).__name__}")
            return state

        if _check_l3_urgency(data, evidences, state, t0):
            return self._node_escalate(state)

        return self._apply_synthesis_payload(state, data, evidences, t0, model_label=res.model)

    def _node_verify(self, state: IntakeState) -> IntakeState:
        t0 = time.perf_counter()
        soap = SoapDraft(**state.get("soap", {}))
        evidences = [EvidenceItem(**e) for e in state.get("evidences", [])]
        report = verify_soap_draft(soap, evidences, assistant_message=str(state.get("assistant_message") or ""))
        if not report.passed and state.get("revision_count", 0) >= 1:
            state["soap"] = sanitize_soap_draft(soap).model_dump()
            if any(t.startswith(("对话隐性诊断", "对话处方", "索要联系方式", "对话英文泄露")) for t in report.blocked_terms):
                state["assistant_message"] = "已为您整理当前陈述与相关资料，供接诊医生结合面诊查体进一步评估。"
            report.needs_manual_review = True
        elif not report.plan_cleared:
            soap.plan = ""
            state["soap"] = soap.model_dump()
        state["verification"] = report.model_dump()
        emit_trace(state, "verify_draft", "通过" if report.passed else "拦截修订", t0, "合规与证据引用检查通过。" if report.passed else f"发现 {len(report.issues)} 项问题。")
        return state

    def _node_revise_draft(self, state: IntakeState) -> IntakeState:
        """独立定向修订节点：绝不修改 followup_round 或 asked_slots。"""
        t0 = time.perf_counter()
        state["revision_count"] = int(state.get("revision_count", 0)) + 1
        evidences = [EvidenceItem(**e) for e in state.get("evidences", [])]
        issues = list((state.get("verification") or {}).get("issues") or [])
        sys_p, usr_p = build_revision_prompts(
            state=state,
            ev_block=_build_ev_block(evidences),
            draft_soap=state.get("soap") or {},
            assistant_message=str(state.get("assistant_message") or ""),
            issues=issues,
        )
        try:
            data, _ = self._call_json(state, sys_p, usr_p)
            raw_soap = data.get("soap") or {}
            if raw_soap:
                revised = SoapDraft(
                    chief_complaint=str(raw_soap.get("chief_complaint") or "").strip(),
                    subjective=[ClinicalLine(**x) for x in (raw_soap.get("subjective") or []) if isinstance(x, dict) and x.get("text")],
                    pertinent_negatives=[ClinicalLine(**x) for x in (raw_soap.get("pertinent_negatives") or []) if isinstance(x, dict) and x.get("text")],
                    treatment_history=[ClinicalLine(**x) for x in (raw_soap.get("treatment_history") or []) if isinstance(x, dict) and x.get("text")],
                    history_summary=[ClinicalLine(**x) for x in (raw_soap.get("history_summary") or []) if isinstance(x, dict) and x.get("text")],
                    ice_concern=str(raw_soap.get("ice_concern") or "").strip(),
                    objective=[ClinicalLine(**x) for x in (raw_soap.get("objective") or []) if isinstance(x, dict) and x.get("text")],
                    assessment_hints=[ClinicalLine(**x) for x in (raw_soap.get("assessment_hints") or []) if isinstance(x, dict) and x.get("text")],
                    plan="",
                    missing_info=[str(m) for m in (raw_soap.get("missing_info") or [])],
                )
                state["soap"] = revised.model_dump()
            if data.get("assistant_message"):
                state["assistant_message"] = clean_mechanical_opening(str(data["assistant_message"]), is_followup=False)
            emit_trace(state, "revise_draft", "已修订", t0, f"定向修订完成（第 {state['revision_count']} 次）。")
        except Exception as exc:  # noqa: BLE001
            emit_trace(state, "revise_draft", "修订失败降级", t0, f"修订异常：{type(exc).__name__}")
        return state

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
        max_followup_rounds: int | None = None,
        complexity_tier: str = "",
        reopen_turn: bool = False,
        switch_department_from: str = "",
        override_provider: ProviderConfig | None = None,
        event_cb: EventCallback | None = None,
    ) -> tuple[IntakeTurnResult, dict[str, Any]]:
        base = dict(prior_state or {})
        raw_guard_cfg = base.pop("_guard_config", None)
        guard_mode = "assist" if self.guard_provider is not None else "off"
        guard_runtime: ProviderConfig | None = self.guard_provider
        if isinstance(raw_guard_cfg, dict):
            req_mode = str(raw_guard_cfg.get("mode") or "off").strip()
            if req_mode == "off":
                guard_mode, guard_runtime = "off", None
            elif req_mode in {"shadow", "dept_only", "assist"} and str(raw_guard_cfg.get("base_url") or "").strip():
                guard_mode = req_mode
                disable_think = bool(raw_guard_cfg.get("disable_thinking", True))
                guard_runtime = ProviderConfig(
                    provider_id="guard", name="前置分诊守卫（MediGuard-Mini）",
                    base_url=str(raw_guard_cfg["base_url"]).strip(), api_key=str(raw_guard_cfg.get("api_key") or "EMPTY"),
                    model=str(raw_guard_cfg.get("model") or "ShaddockNH3/mediguard-mini-4b-grpo").strip(),
                    supports_vision=False, redact_pii=bool(raw_guard_cfg.get("redact_pii", False)), enabled=True,
                    timeout_s=float(raw_guard_cfg.get("timeout_s") or 5.0), allow_failover=False,
                    max_tokens=int(raw_guard_cfg.get("max_tokens") or 256),
                    extra_body={"chat_template_kwargs": {"enable_thinking": False}} if disable_think else {},
                )

        questionnaire = {str(k): str(v) for k, v in (base.get("questionnaire") or {}).items() if str(k).strip() and str(v).strip()}
        profile_snapshot = dict(base.get("profile_snapshot") or {})
        vitals = dict(base.get("vitals") or {})
        visit_type = str(base.get("visit_type") or "INITIAL").upper()
        explicit_max = max_followup_rounds if (max_followup_rounds is not None and max_followup_rounds > 0) else None
        sw_from = switch_department_from or str(base.pop("switch_department_from", "") or "")
        is_reopen = reopen_turn or bool(base.pop("reopen_turn", False))
        init_tier = complexity_tier or str(base.get("complexity_tier") or "")

        init: IntakeState = {
            "request_id": request_id, "session_id": session_id, "selected_department": selected_department,
            "switch_department_from": sw_from, "patient_text": patient_text,
            "evidences": base.get("evidences", []), "profile_snapshot": profile_snapshot, "vitals": vitals,
            "questionnaire": questionnaire, "visit_type": visit_type if visit_type in {"INITIAL", "FOLLOWUP"} else "INITIAL",
            "prior_meds": str(base.get("prior_meds") or ""), "prior_exams": str(base.get("prior_exams") or ""),
            "ice_concern": str(base.get("ice_concern") or ""), "force_complete": bool(base.get("force_complete", False)),
            "extracted_slots": dict(base.get("extracted_slots") or {}), "slot_sources": dict(base.get("slot_sources") or {}),
            "slot_history": list(base.get("slot_history") or []), "asked_slots": list(base.get("asked_slots") or []),
            "skill_required_slots": [], "skill_critical_slots": [],
            "attachments": attachments or [], "followup_round": followup_round,
            "explicit_max_rounds": explicit_max, "max_followup_rounds": explicit_max or 6, "adaptive_max_rounds": explicit_max or 6,
            "explicit_complexity_tier": init_tier if init_tier in {"SIMPLE", "STANDARD", "COMPLEX"} else "",
            "complexity_tier": init_tier if init_tier in {"SIMPLE", "STANDARD", "COMPLEX"} else "STANDARD",  # type: ignore[typeddict-item]
            "reopen_turn": is_reopen, "zero_gain_streak": int(base.get("zero_gain_streak", 0)),
            "redacted_count": 0, "revision_count": 0, "trace": [],
            "override_provider": override_provider, "guard_mode": guard_mode, "guard_provider_runtime": guard_runtime,
        }

        token = EVENT_CB_VAR.set(event_cb)
        try:
            final_state = self.graph.invoke(init)
        finally:
            EVENT_CB_VAR.reset(token)

        soap = SoapDraft(**final_state.get("soap", {}))
        soap.plan = ""
        ver_raw = final_state.get("verification")
        ver_obj = VerificationReport(**ver_raw) if ver_raw else VerificationReport(passed=True)
        req_slots = list(final_state.get("skill_required_slots") or [])
        if not req_slots:
            sk = self.skills.get(final_state.get("skill_dept") or selected_department)
            req_slots = list(sk.required_slots) if sk else []
        slot_coverage = compute_slot_coverage(req_slots, final_state.get("extracted_slots", {}), final_state.get("slot_sources", {}))
        cov_ratio = compute_coverage_ratio(req_slots, final_state.get("extracted_slots", {}), final_state.get("asked_slots", []), include_asked=True)

        result = IntakeTurnResult(
            status=final_state.get("status", "COMPLETED"),  # type: ignore[arg-type]
            triage_level=final_state.get("triage_level", "GREEN"),
            triage_sublevel=final_state.get("triage_sublevel", "GREEN_ROUTINE"),
            complexity_tier=final_state.get("complexity_tier") or "STANDARD",  # type: ignore[arg-type]
            adaptive_max_rounds=int(final_state.get("adaptive_max_rounds", 6)),
            slot_coverage_ratio=cov_ratio,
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
            "evidences": final_state.get("evidences", []), "profile_snapshot": profile_snapshot, "vitals": vitals,
            "questionnaire": questionnaire, "visit_type": final_state.get("visit_type", "INITIAL"),
            "prior_meds": final_state.get("prior_meds", ""), "prior_exams": final_state.get("prior_exams", ""),
            "ice_concern": final_state.get("ice_concern", ""),
            "extracted_slots": final_state.get("extracted_slots", {}), "slot_sources": final_state.get("slot_sources", {}),
            "slot_history": final_state.get("slot_history", []), "asked_slots": final_state.get("asked_slots", []),
            "complexity_tier": final_state.get("complexity_tier", "STANDARD"),
            "adaptive_max_rounds": int(final_state.get("adaptive_max_rounds", 6)),
            "zero_gain_streak": int(final_state.get("zero_gain_streak", 0)),
        }
        return result, persisted


__all__ = ["MedMindIntakeAgent", "RawAttachment", "IntakeState", "EventCallback"]
