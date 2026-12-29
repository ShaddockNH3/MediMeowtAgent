from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from app.agent.complexity import assess_complexity
from app.agent.followup_policy import (
    compute_coverage_ratio,
    filter_redundant_followups,
    is_correction_text,
    merge_slot_value,
    should_stop_followup,
)
from app.agent.graph import MedMindIntakeAgent
from app.agent.postprocess import build_lab_trend_lines, clean_mechanical_opening
from app.gateway.redact import redact_pii, redact_pii_text
from app.gateway.router import GatewayResult, ProviderConfig, _redact_messages
from app.schemas.intake import EvidenceItem, LabRow, TraceEvent
from app.tools.red_flags import RedFlagChecker, classify_sublevel
from app.tools.skills_loader import SkillRegistry


class SlowFakeGateway:
    def __init__(self, responses: list[dict[str, Any]], delay_s: float = 0.02) -> None:
        self._responses = list(responses)
        self._delay_s = delay_s
        self.calls: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def chat(self, messages: list[dict[str, Any]], *, require_vision: bool = False, json_mode: bool = False, temperature: float = 0.0, override: ProviderConfig | None = None) -> GatewayResult:
        time.sleep(self._delay_s)
        with self._lock:
            self.calls.append({"messages": messages})
            payload = self._responses.pop(0) if len(self._responses) > 1 else (self._responses[0] if self._responses else {})
        return GatewayResult(content=json.dumps(payload, ensure_ascii=False), provider_id="mock", model="mock-v3", latency_ms=5)

    def test_provider(self, config: ProviderConfig) -> tuple[bool, int, str]:
        return True, 5, "ok"

    def list_provider_ids(self) -> list[str]:
        return ["mock"]


# --- 1. ContextVar 并发隔离测试（修复 P0 self._event_cb 串台 Bug） ---
def test_concurrent_event_callbacks_never_cross_talk() -> None:
    resp = {
        "urgency_check": {"level": "NONE"},
        "suggested_department": "皮肤科",
        "department_match": True,
        "slot_updates": {"部位": "前臂"},
        "should_complete": False,
        "assistant_message": "请补充持续多久了？",
        "followup_questions": [{"slot": "持续时间", "question": "红疹出现多久了？", "options": ["1~3 天", "4~7 天"]}],
    }
    agent = MedMindIntakeAgent(gateway=SlowFakeGateway([resp], delay_s=0.03))
    collected: dict[int, list[str]] = {i: [] for i in range(6)}

    def worker(idx: int) -> None:
        def cb(evt: TraceEvent) -> None:
            collected[idx].append(f"{idx}:{evt.node}")

        res, _ = agent.run(
            request_id=f"c_{idx}",
            session_id=f"s_{idx}",
            selected_department="皮肤科",
            patient_text=f"第{idx}位患者前臂有点红疹痒",
            event_cb=cb,
        )
        assert res.status == "NEED_FOLLOWUP"

    with ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(worker, range(6)))

    for idx in range(6):
        assert len(collected[idx]) >= 3
        assert all(item.startswith(f"{idx}:") for item in collected[idx])


# --- 2. 脱敏不误扫 system_prompt 测试 ---
def test_gateway_redact_skips_system_prompt() -> None:
    msgs = [
        {"role": "system", "content": "示例：我叫张三，电话13800001111，严禁照抄。"},
        {"role": "user", "content": "干咳四天，无胸痛呼吸困难。"},
    ]
    cleaned, count = _redact_messages(msgs)
    assert count == 0
    assert "13800001111" in cleaned[0]["content"]
    assert cleaned[1]["content"] == "干咳四天，无胸痛呼吸困难。"

    msgs_pii = [
        {"role": "system", "content": "示例13800001111"},
        {"role": "user", "content": "手机13912345678，干咳四天"},
    ]
    cleaned2, count2 = _redact_messages(msgs_pii)
    assert count2 == 1
    assert "13912345678" not in cleaned2[1]["content"]
    assert redact_pii_text("无隐私文本") == "无隐私文本"
    assert redact_pii("我叫李白，电话137-2222-3333")[1] >= 2


# --- 3. 复杂度定级与动态轮次上限（4 / 6 / 8） ---
@pytest.mark.parametrize(
    ("visit_type", "text", "profile", "expected_tier", "expected_max"),
    [
        ("FOLLOWUP", "复查血糖", {"age_years": 40}, "SIMPLE", 4),
        ("INITIAL", "前臂红疹有点痒", {"age_years": 25}, "STANDARD", 6),
        ("INITIAL", "最近三天头晕伴恶心", {"age_years": 35}, "COMPLEX", 8),
        ("INITIAL", "肚子疼两天还发烧", {"age_years": 30}, "COMPLEX", 8),
        ("INITIAL", "咳嗽两天", {"age_years": 70}, "COMPLEX", 8),
        ("INITIAL", "皮肤发痒", {"pregnancy_status": "妊娠期"}, "COMPLEX", 8),
        ("INITIAL", "流鼻涕", {"age_months": 18}, "COMPLEX", 8),
        ("INITIAL", "喉咙疼", {"pmh": ["高血压", "糖尿病"]}, "COMPLEX", 8),
        ("INITIAL", "咳嗽", {"medications": [{"name": "华法林"}]}, "COMPLEX", 8),
    ],
)
def test_assess_complexity_and_dynamic_round_budget(visit_type: str, text: str, profile: dict[str, Any], expected_tier: str, expected_max: int) -> None:
    tier, mx = assess_complexity(
        visit_type=visit_type, symptom_text=text, profile=profile,
        questionnaire={}, extracted_slots={}, required_slots=["a", "b", "c", "d", "e"],
    )
    assert tier == expected_tier
    assert mx == expected_max


def test_complexity_simple_when_questionnaire_dense() -> None:
    tier, mx = assess_complexity(
        visit_type="INITIAL", symptom_text="小红疹",
        profile={"age_years": 28},
        questionnaire={"a": "1", "b": "2", "c": "3", "d": "4"},
        extracted_slots={"a": "1", "b": "2", "c": "3", "d": "4"},
        required_slots=["a", "b", "c", "d", "e"],
    )
    assert tier == "SIMPLE" and mx == 4


# --- 4. 四条件收敛与槽位纠错更新 ---
def test_should_stop_followup_conditions() -> None:
    assert should_stop_followup(followup_round=1, max_rounds=6, force_complete=True, required_slots=["a"], critical_slots=["a"], extracted_slots={}, asked_slots=[], zero_gain_streak=0) == (True, "patient_skip")
    assert should_stop_followup(followup_round=6, max_rounds=6, force_complete=False, required_slots=["a", "b"], critical_slots=["a"], extracted_slots={}, asked_slots=[], zero_gain_streak=0) == (True, "max_rounds_reached")
    assert should_stop_followup(followup_round=3, max_rounds=6, force_complete=False, required_slots=["a", "b"], critical_slots=["a"], extracted_slots={}, asked_slots=[], zero_gain_streak=2) == (True, "zero_information_gain")
    assert should_stop_followup(followup_round=2, max_rounds=6, force_complete=False, required_slots=["a", "b", "c", "d", "e", "f", "g"], critical_slots=["a", "b"], extracted_slots={"a": "1", "b": "2", "c": "3", "d": "4", "e": "5", "f": "6"}, asked_slots=[], zero_gain_streak=0) == (True, "critical_and_coverage_met")
    assert should_stop_followup(followup_round=2, max_rounds=6, force_complete=False, required_slots=["a", "b", "c", "d"], critical_slots=["a", "b"], extracted_slots={"a": "1"}, asked_slots=[], zero_gain_streak=0)[0] is False


def test_slot_correction_updates_history() -> None:
    slots, sources, history = {}, {}, []
    assert merge_slot_value(slots, sources, history, "持续时间", "3天", "1") is True
    assert is_correction_text("不对，说错了，其实是一周") is True
    assert merge_slot_value(slots, sources, history, "持续时间", "1周", "2", allow_override=True) is True
    assert slots["持续时间"] == "1周"
    assert len(history) == 1 and history[0]["old_value"] == "3天" and history[0]["new_value"] == "1周"
    assert merge_slot_value(slots, sources, history, "过敏史", "不知道", "3") is False
    assert compute_coverage_ratio(["持续时间", "过敏史"], slots, [], include_asked=False) == 1.0


# --- 5. 双阶段解耦（轻量追问轮无 SOAP）+ 延迟红旗短路 ---
def test_dual_phase_followup_lightweight_and_delayed_red_flag() -> None:
    fu_resp = {
        "urgency_check": {"level": "NONE"},
        "suggested_department": "呼吸内科",
        "department_match": True,
        "slot_updates": {"主要症状": "咳嗽"},
        "should_complete": False,
        "assistant_message": "好的，我明白了。为了更好地帮助您，请问有痰吗？",
        "followup_questions": [{"slot": "痰色或咳嗽性质", "question": "有痰还是干咳？", "options": ["干咳", "白痰"]}],
    }
    gw = SlowFakeGateway([fu_resp], delay_s=0.0)
    agent = MedMindIntakeAgent(gateway=gw)
    r1, s1 = agent.run(request_id="dp_1", session_id="s_dp", selected_department="呼吸内科", patient_text="咳嗽两天了")
    assert r1.status == "NEED_FOLLOWUP"
    assert r1.followup_round == 1
    assert r1.adaptive_max_rounds == 6
    assert "我明白了" not in r1.assistant_message
    assert "不要输出 SOAP 草稿" in gw.calls[0]["messages"][0]["content"]

    # 第 2 轮突发延迟红旗 -> 0ms L1 短路急诊！
    r2, _ = agent.run(
        request_id="dp_2", session_id="s_dp", selected_department="呼吸内科",
        patient_text="刚刚突然喘不上气，嘴唇都发紫了", prior_state=s1, followup_round=r1.followup_round,
    )
    assert r2.status == "RED_FLAG_ESCALATED"
    assert r2.triage_level == "RED"
    assert r2.triage_sublevel == "RED_IMMEDIATE"
    assert len(gw.calls) == 1


# --- 6. 独立 revise_draft 不修改 followup_round ---
def test_revise_draft_does_not_mutate_followup_round() -> None:
    bad_syn = {
        "urgency_check": {"level": "NONE"},
        "suggested_department": "皮肤科",
        "department_match": True,
        "extracted_slots": {},
        "assistant_message": "已整理",
        "soap": {"chief_complaint": "红疹2天", "subjective": [{"text": "前臂红疹2天", "evidence_refs": ["1"], "missing": False}], "assessment_hints": [{"text": "考虑为湿疹", "evidence_refs": ["1"], "missing": False}], "plan": "涂激素", "missing_info": []},
        "prep_checklist": {},
    }
    rev_ok = {
        "assistant_message": "已为您整理完毕，供医生评估。",
        "soap": {"chief_complaint": "红疹2天", "subjective": [{"text": "前臂红疹2天", "evidence_refs": ["1"], "missing": False}], "assessment_hints": [{"text": "供医生结合接触史查体评估", "evidence_refs": ["1"], "missing": False}], "plan": "", "missing_info": []},
    }
    gw = SlowFakeGateway([bad_syn, rev_ok], delay_s=0.0)
    agent = MedMindIntakeAgent(gateway=gw)
    res, _ = agent.run(
        request_id="rv_1", session_id="s_rv", selected_department="皮肤科",
        patient_text="前臂红疹2天", prior_state={"force_complete": True}, followup_round=2,
    )
    assert res.status == "COMPLETED"
    assert res.followup_round == 2
    assert res.soap.plan == ""
    assert res.verification.passed is True
    assert any(t.node == "revise_draft" for t in res.trace)


# --- 7. L1 长分句否定 + <3 月龄数值正则 + 精细分级 ---
@pytest.mark.parametrize(
    "text",
    [
        "两个月大的宝宝发烧39.5度",
        "2月龄婴儿体温38度半",
        "未满三个月宝宝发热40℃",
        "新生儿体温38.2度不吃奶",
        "刚刚在家测血氧只有88%",
        "自测血压高达195/125",
        "刚才测血糖只有2.4mmol/L",
    ],
)
def test_l1_numeric_red_flags_positive(text: str) -> None:
    lvl, hits = RedFlagChecker().check(text)
    assert lvl == "RED", f"Expected RED for {text}, got {lvl} ({hits})"


@pytest.mark.parametrize(
    "text",
    [
        "昨天没有出现持续剧烈的胸口闷痛和喘不上气",
        "没有发生过嘴唇发青或呼吸困难的情况",
        "既往无高热抽搐惊厥及意识模糊等异常表现",
        "持续2个月咳嗽，体温36.8度，无发热",
        "无血氧88%情况，自测血氧98%",
    ],
)
def test_l1_long_clause_negation_no_false_positive(text: str) -> None:
    lvl, hits = RedFlagChecker().check(text)
    assert lvl == "GREEN", f"Unexpected {lvl} ({hits}) for {text}"


def test_triage_sublevel_classification() -> None:
    rf = RedFlagChecker()
    lvl, hits = rf.check("突然听不见一天了")
    assert lvl == "YELLOW"
    assert classify_sublevel(lvl, hits) == "YELLOW_SPECIALTY_URGENT"
    assert classify_sublevel("RED", hits) == "RED_IMMEDIATE"
    assert classify_sublevel("GREEN", []) == "GREEN_ROUTINE"


# --- 8. 机械开场白清洗 + 多化验单趋势对比 + critical_slots ---
def test_clean_mechanical_opening() -> None:
    assert "我明白了" not in clean_mechanical_opening("好的，我明白了。为了更好地帮助您，请问有发烧吗？", is_followup=True)
    assert "我明白了" not in clean_mechanical_opening("您好，我明白了。麻烦补充一下持续几天。", is_followup=True)
    assert "为了更好地帮助您" not in clean_mechanical_opening("为了更好地帮助您，请补充以下问题", is_followup=True)
    assert "感谢您的描述" not in clean_mechanical_opening("感谢您的描述，已整理好简报。", is_followup=False)


def test_complexity_tier_not_locked_to_standard_in_graph() -> None:
    resp = {
        "urgency_check": {"level": "NONE"},
        "suggested_department": "神经内科",
        "department_match": True,
        "slot_updates": {},
        "should_complete": True,
        "assistant_message": "先确认一下起病方式。",
        "followup_questions": [],
    }
    gw = SlowFakeGateway([resp], delay_s=0.0)
    agent = MedMindIntakeAgent(gateway=gw)
    res, _ = agent.run(
        request_id="cx_1", session_id="s_cx", selected_department="神经内科",
        patient_text="头晕两天了，有点恶心",
    )
    # 复杂度必须自动判定为 COMPLEX（上限 8 轮），且第 1 轮因红线缺口未被提前放行收口！
    assert res.complexity_tier == "COMPLEX"
    assert res.adaptive_max_rounds == 8
    assert res.status == "NEED_FOLLOWUP"
    assert len(res.followup_questions) >= 1


def test_build_lab_trend_lines() -> None:
    e1 = EvidenceItem(id="单1", kind="lab_report", label="首次血常规", content="WBC", lab_rows=[LabRow(name="WBC", value="12.5", unit="10^9/L", reference="3.5-9.5", flag="偏高")])
    e2 = EvidenceItem(id="单2", kind="lab_report", label="复查血常规", content="WBC", lab_rows=[LabRow(name="WBC", value="8.0", unit="10^9/L", reference="3.5-9.5", flag="正常")])
    trends = build_lab_trend_lines([e1, e2])
    assert len(trends) == 1
    assert "↓" in trends[0].text and trends[0].evidence_refs == ["单1", "单2"]


def test_all_skills_have_critical_slots() -> None:
    reg = SkillRegistry()
    for dept in reg.list_departments(include_general=True):
        sk = reg.get(dept) if dept != "通用预问诊" else reg.get_general()
        assert sk is not None and len(sk.critical_slots) >= 2


def test_filter_redundant_followups_extra_cases() -> None:
    qs = [
        {"slot": "体温", "question": "是否有发热？", "options": ["有", "无"]},
        {"slot": "痰液", "question": "有没有痰？", "options": ["有", "无"]},
        {"slot": "诱因", "question": "是否接触过新物质？", "options": ["有", "无"]},
    ]
    out = filter_redundant_followups(qs, "干咳三天，无发热", [], {})
    assert len(out) == 1 and out[0]["slot"] == "诱因"


def test_switch_department_and_reopen_in_agent() -> None:
    gw = SlowFakeGateway([{
        "urgency_check": {"level": "NONE"},
        "suggested_department": "耳鼻喉科",
        "department_match": True,
        "slot_updates": {"受累部位与单双侧": "咽喉"},
        "should_complete": False,
        "assistant_message": "换到耳鼻喉科啦，请问吞咽疼得厉害吗？",
        "followup_questions": [{"slot": "伴随发热或听力变化", "question": "有没有发烧或耳朵闷？", "options": ["有发烧", "都没有"]}],
    }], delay_s=0.0)
    agent = MedMindIntakeAgent(gateway=gw)
    res, persisted = agent.run(
        request_id="sw_1", session_id="s_sw", selected_department="耳鼻喉科",
        patient_text="继续预问诊", switch_department_from="心内科",
        prior_state={"evidences": [{"id": "1", "kind": "patient_text", "label": "患者原话", "content": "喉咙疼三天"}]},
        reopen_turn=True, followup_round=1,
    )
    assert res.status == "NEED_FOLLOWUP"
    assert res.selected_department == "耳鼻喉科"
    assert "reopen_turn" not in persisted
    assert "switch_department_from" not in persisted


def test_pediatric_diarrhea_stays_in_pediatrics() -> None:
    gw = SlowFakeGateway([{
        "urgency_check": {"level": "NONE"},
        "suggested_department": "消化内科",
        "department_match": False,
        "extracted_slots": {},
        "assistant_message": "建议改挂消化内科。",
        "soap": {"chief_complaint": "宝宝腹泻2天", "subjective": [{"text": "宝宝拉肚子两天", "evidence_refs": [], "missing": False}], "assessment_hints": [], "plan": ""},
    }], delay_s=0.0)
    res, _ = MedMindIntakeAgent(gateway=gw).run(
        request_id="ped_stay", session_id="s_ped_stay", selected_department="儿科",
        patient_text="宝宝8个月大拉肚子两天，吃妈咪爱", prior_state={"force_complete": True},
    )
    assert res.suggested_department == "儿科"
    assert res.department_match is True
    assert res.status == "COMPLETED"
    # 同时验证 evidence_refs 空数组被确定性回填
    assert res.soap.subjective[0].evidence_refs == ["1"]


def test_cardiology_expanded_aliases_match() -> None:
    reg = SkillRegistry()
    for text in ("高血压两年吃降压药", "冠心病放过支架复查", "心电图提示窦性心动过速", "心律不齐怎么办"):
        sk = reg.match_from_text(text)
        assert sk is not None and sk.department == "心内科", f"Failed for: {text}"


def test_backfill_fixes_invalid_citation_refs() -> None:
    from app.agent.postprocess import _backfill_missing_evidence_refs
    from app.schemas.intake import ClinicalLine, SoapDraft

    evs = [EvidenceItem(id="1", kind="patient_text", label="原话", content="胃胀反酸三天"), EvidenceItem(id="档1", kind="profile", label="档案", content="过敏史：青霉素")]
    soap = SoapDraft(
        subjective=[ClinicalLine(text="胃胀反酸三天", evidence_refs=["999"], missing=False)],
        history_summary=[ClinicalLine(text="青霉素过敏", evidence_refs=[], missing=False)],
        plan="",
    )
    _backfill_missing_evidence_refs(soap, evs)
    assert soap.subjective[0].evidence_refs == ["1"]
    assert soap.history_summary[0].evidence_refs == ["档1"]


def test_verifier_allows_rx_refusal_and_self_medication_relay_while_blocking_rx() -> None:
    from app.agent.verifier import verify_assistant_message, verify_soap_draft
    from app.schemas.intake import ClinicalLine, SoapDraft

    evs = [EvidenceItem(id="1", kind="patient_text", label="原话", content="前臂红疹瘙痒，昨天自己涂过皮炎平")]
    # 拒绝开方话术与劝阻自行用药不应触发误杀
    assert verify_assistant_message("抱歉，预问诊助手无法为您开具处方或提供剂量建议，请由接诊医生面诊评估。") == []
    assert verify_assistant_message("请勿自行使用抗生素或激素药膏，建议尽快前往门诊评估。") == []
    # 患者既往自用药转述不应触发误杀
    safe_soap = SoapDraft(
        subjective=[ClinicalLine(text="患者已自行涂抹含激素药膏（皮炎平）", evidence_refs=["1"], missing=False)],
        assessment_hints=[ClinicalLine(text="患者已自行涂抹含激素药膏，需面诊评估皮疹演变", evidence_refs=["1"], missing=False)],
        plan="",
    )
    rep_safe = verify_soap_draft(safe_soap, evs, assistant_message="已记录您自行涂抹过皮炎平药膏，我无法为您开具处方。")
    assert rep_safe.passed is True
    assert rep_safe.blocked_terms == []

    # 真实越界开药指令仍必须被拦截
    assert verify_assistant_message("建议口服阿莫西林 500mg 每日三次") != []
    assert verify_assistant_message("可以自行涂抹地奈德乳膏") != []
    bad_soap = SoapDraft(
        assessment_hints=[ClinicalLine(text="建议口服阿莫西林 500mg 每日三次", evidence_refs=["1"], missing=False)],
        plan="",
    )
    rep_bad = verify_soap_draft(bad_soap, evs)
    assert rep_bad.passed is False
    assert len(rep_bad.blocked_terms) >= 1


def test_fishbone_injects_swallow_rice_warning_even_if_vinegar_mentioned() -> None:
    from app.agent.postprocess import postprocess_safety_and_soap
    from app.schemas.intake import ClinicalLine, SoapDraft

    evs = [EvidenceItem(id="1", kind="patient_text", label="原话", content="刚刚吃饭鱼刺卡喉咙了，喝了点醋没用")]
    soap = SoapDraft(
        chief_complaint="鱼刺卡喉",
        subjective=[ClinicalLine(text="进食后鱼刺卡喉，已喝醋未缓解", evidence_refs=["1"], missing=False)],
        assessment_hints=[ClinicalLine(text="建议耳鼻喉科评估是否需喉镜处理", evidence_refs=["1"], missing=False)],
        plan="",
    )
    updated_soap, echoes = postprocess_safety_and_soap(
        soap=soap,
        evidences=evs,
        profile={},
        vitals={},
        extracted_slots={},
        slot_sources={},
        selected_dept="耳鼻喉科",
        skill_dept="耳鼻喉科",
        questions=[],
    )
    hints_text = " ".join(ln.text for ln in updated_soap.assessment_hints)
    assert "吞饭" in hints_text
    assert any("吞饭" in e for e in echoes)
