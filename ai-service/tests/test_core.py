from __future__ import annotations

import io
import json
from typing import Any

from PIL import Image

from app.agent.graph import MedMindIntakeAgent
from app.agent.verifier import sanitize_soap_draft, verify_soap_draft
from app.gateway.redact import redact_pii
from app.gateway.router import GatewayResult, ProviderConfig
from app.schemas.intake import ClinicalLine, EvidenceItem, SoapDraft
from app.tools.media import build_image_data_url, check_image_quality
from app.tools.red_flags import RedFlagChecker
from app.tools.skills_loader import SkillRegistry


class FakeGateway:
    """确定性 Mock 网关，用于 CI 单元测试。"""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        require_vision: bool = False,
        json_mode: bool = False,
        temperature: float = 0.0,
        override: ProviderConfig | None = None,
    ) -> GatewayResult:
        self.calls.append({"require_vision": require_vision, "messages": messages})
        payload = self._responses.pop(0) if self._responses else {}
        return GatewayResult(
            content=json.dumps(payload, ensure_ascii=False),
            provider_id="mock",
            model="mock-v1",
            latency_ms=12,
        )

    def test_provider(self, config: ProviderConfig) -> tuple[bool, int, str]:
        return True, 10, "ok"

    def list_provider_ids(self) -> list[str]:
        return ["mock"]


def _make_jpeg_bytes(size: tuple[int, int] = (256, 256)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (210, 175, 165)).save(buf, format="JPEG")
    return buf.getvalue()


def test_redact_pii_masks_sensitive_fields() -> None:
    src = "我叫张三，手机号13812345678，身份证350102199901011234，住在幸福路12号，邮箱test@example.com。"
    masked, count = redact_pii(src)
    assert "13812345678" not in masked
    assert "350102199901011234" not in masked
    assert "test@example.com" not in masked
    assert "张三" not in masked
    assert count >= 4


def test_red_flag_checker_catches_acute_cardiac_and_anaphylaxis() -> None:
    checker = RedFlagChecker()
    lvl, hits = checker.check("刚才突然胸口发紧压着疼，喘不上气冒冷汗")
    assert lvl == "RED"
    assert any(h.rule_id == "rf_cardiac_acute" for h in hits)

    lvl2, hits2 = checker.check("吃了海鲜全身起风团皮疹，喉咙发紧喘不上气")
    assert lvl2 == "RED"
    assert any(h.rule_id == "rf_anaphylaxis" for h in hits2)

    lvl3, hits3 = checker.check("前臂外侧小红疹两天，不发烧")
    assert lvl3 == "GREEN"
    assert hits3 == []

    # 否定句回归测试：无胸痛呼吸困难 / 无黑便发热 不得误报 RED
    lvl4, hits4 = checker.check("干咳四天，无胸痛呼吸困难，无黑便发热")
    assert lvl4 == "GREEN"
    assert hits4 == []


def test_skills_loader_finds_six_departments() -> None:
    reg = SkillRegistry()
    depts = reg.list_departments()
    assert len(depts) == 12
    for expected in ("皮肤科", "呼吸内科", "消化内科", "儿科", "耳鼻喉科", "心内科", "妇科", "骨科", "神经内科", "内分泌科", "眼科", "泌尿外科"):
        assert reg.get(expected) is not None
    assert reg.get_general() is not None
    assert reg.match_from_text("小孩发烧两天咳嗽") is not None
    # 否定句不得抢占科室匹配（无胸闷心悸 -> 必须匹配耳鼻喉科而非心内科）
    ent_skill = reg.match_from_text("左侧喉咙疼吞咽费力两天，无胸闷心悸")
    assert ent_skill is not None and ent_skill.department == "耳鼻喉科"
    # 口语词匹配（嗓子疼 / 肚子疼 / 拉肚子 / 红疹 / 搬重物闪腰）
    assert reg.match_from_text("嗓子疼三天").department == "耳鼻喉科"  # type: ignore[union-attr]
    assert reg.match_from_text("吃完饭肚子疼还拉肚子").department == "消化内科"  # type: ignore[union-attr]
    assert reg.match_from_text("三天前搬重物闪了腰，左腿麻").department == "骨科"  # type: ignore[union-attr]
    assert reg.match_from_text("下面痒，白带增多，小腹坠痛").department == "妇科"  # type: ignore[union-attr]


def test_image_quality_and_single_prefix() -> None:
    small = _make_jpeg_bytes((40, 40))
    ok, _ = check_image_quality(small, "image/jpeg")
    assert not ok

    valid = _make_jpeg_bytes((256, 256))
    ok2, _ = check_image_quality(valid, "image/jpeg")
    assert ok2

    url = build_image_data_url(valid, "image/jpeg")
    assert url.startswith("data:image/jpeg;base64,")
    assert url.count("data:image/") == 1


def test_red_flag_bypasses_llm_completely() -> None:
    gw = FakeGateway([])
    agent = MedMindIntakeAgent(gateway=gw)
    result, _ = agent.run(
        request_id="req_1",
        session_id="s_1",
        selected_department="心内科",
        patient_text="突然胸痛喘不上气冒冷汗十五分钟",
    )
    assert result.status == "RED_FLAG_ESCALATED"
    assert result.triage_level == "RED"
    assert result.soap.plan == ""
    assert len(gw.calls) == 0


def test_verifier_catches_forbidden_diagnosis_and_plan_and_triggers_revision() -> None:
    ev = [EvidenceItem(id="1", kind="patient_text", label="患者原话", content="咳嗽两天")]
    bad_soap = SoapDraft(
        subjective=[ClinicalLine(text="咳嗽两天", evidence_refs=["1"])],
        assessment_hints=[ClinicalLine(text="基本确定是细菌性肺炎，建议服用阿莫西林每次2片", evidence_refs=["1"])],
        plan="阿莫西林口服",
    )
    report = verify_soap_draft(bad_soap, ev)
    assert not report.passed
    assert not report.plan_cleared
    assert len(report.blocked_terms) >= 1

    sanitized = sanitize_soap_draft(bad_soap)
    assert sanitized.plan == ""
    assert "阿莫西林" not in sanitized.assessment_hints[0].text


def test_verifier_allows_patient_history_relay_without_false_positive() -> None:
    ev = [EvidenceItem(id="1", kind="patient_text", label="患者原话", content="宝宝5个月，去医院诊断为急性支气管炎，咳嗽有痰")]
    soap = SoapDraft(
        subjective=[ClinicalLine(text="宝宝5个月，去医院诊断为急性支气管炎，咳嗽有痰", evidence_refs=["1"])],
        assessment_hints=[ClinicalLine(text="外院曾诊断为急性支气管炎，建议结合现病史复诊评估", evidence_refs=["1"])],
        plan="",
    )
    report = verify_soap_draft(soap, ev)
    assert report.passed
    assert report.blocked_terms == []


def test_pediatric_patient_stays_in_pediatrics_department() -> None:
    gw = FakeGateway([{
        "suggested_department": "儿科",
        "department_match": True,
        "extracted_slots": {"主要症状": "咳嗽发热"},
        "action": "complete",
        "assistant_message": "已整理",
        "followup_questions": [],
        "soap": {"subjective": [{"text": "宝宝咳嗽发热三天", "evidence_refs": ["1"], "missing": False}], "objective": [], "assessment_hints": [], "plan": "", "missing_info": []},
        "prep_checklist": {},
    }])
    agent = MedMindIntakeAgent(gateway=gw)
    result, _ = agent.run(
        request_id="req_ped",
        session_id="s_ped",
        selected_department="儿科",
        patient_text="宝宝咳嗽发热三天，流鼻涕",
        followup_round=3,
        max_followup_rounds=3,
    )
    assert result.suggested_department == "儿科"
    assert result.department_match is True
    assert any("pediatrics/SKILL.md" in t.summary for t in result.trace)


def test_agent_revises_once_when_draft_violates_compliance() -> None:
    bad_draft = {
        "suggested_department": "皮肤科",
        "department_match": True,
        "extracted_slots": {"部位": "前臂"},
        "action": "complete",
        "assistant_message": "已整理",
        "followup_questions": [],
        "soap": {
            "subjective": [{"text": "前臂红疹一天", "evidence_refs": ["1"], "missing": False}],
            "objective": [],
            "assessment_hints": [{"text": "确诊为接触性皮炎", "evidence_refs": ["1"], "missing": False}],
            "plan": "外用激素药膏",
            "missing_info": [],
        },
        "prep_checklist": {"timeline": ["昨天起病"], "bring_items": [], "questions_for_doctor": []},
    }
    good_draft = {
        "suggested_department": "皮肤科",
        "department_match": True,
        "extracted_slots": {"部位": "前臂"},
        "action": "complete",
        "assistant_message": "已整理完成",
        "followup_questions": [],
        "soap": {
            "subjective": [{"text": "前臂红疹一天", "evidence_refs": ["1"], "missing": False}],
            "objective": [],
            "assessment_hints": [{"text": "建议结合接触史评估皮肤刺激或过敏方向", "evidence_refs": ["1"], "missing": False}],
            "plan": "",
            "missing_info": ["药物过敏史"],
        },
        "prep_checklist": {"timeline": ["昨天起病"], "bring_items": [], "questions_for_doctor": ["是否需要过敏原检查？"]},
    }
    gw = FakeGateway([bad_draft, good_draft])
    agent = MedMindIntakeAgent(gateway=gw)
    result, _ = agent.run(
        request_id="req_2",
        session_id="s_2",
        selected_department="皮肤科",
        patient_text="我叫李四，手机13900001111，前臂红疹一天",
    )
    assert result.status == "COMPLETED"
    assert result.soap.plan == ""
    assert result.verification.passed
    assert result.redacted_count >= 2
    assert len(gw.calls) == 2


def test_questionnaire_triggers_red_flag_and_tracks_slot_coverage() -> None:
    gw = FakeGateway([])
    agent = MedMindIntakeAgent(gateway=gw)
    result, _ = agent.run(
        request_id="req_q_rf",
        session_id="s_q_rf",
        selected_department="消化内科",
        patient_text="",
        prior_state={"questionnaire": {"持续时间": "1–3 天", "伴随异常": "黑便/柏油样便"}},
    )
    assert result.status == "RED_FLAG_ESCALATED"
    assert result.triage_level == "RED"
    assert len(gw.calls) == 0
    assert any(ev.id == "表1" and ev.kind == "questionnaire" for ev in result.evidences)

    gw2 = FakeGateway([{
        "suggested_department": "皮肤科",
        "department_match": True,
        "extracted_slots": {"外观特征": "散在红斑"},
        "action": "followup",
        "assistant_message": "已整理",
        "followup_questions": [{"slot": "过敏史", "question": "是否有过敏史？", "options": ["无", "有"]}],
        "soap": {"subjective": [{"text": "前臂红斑两天", "evidence_refs": ["表1"], "missing": False}], "objective": [], "assessment_hints": [], "plan": "", "missing_info": []},
        "prep_checklist": {"timeline": ["持续 1–3 天"], "bring_items": [], "questions_for_doctor": []},
    }])
    agent2 = MedMindIntakeAgent(gateway=gw2)
    res2, persisted = agent2.run(
        request_id="req_q_fc",
        session_id="s_q_fc",
        selected_department="皮肤科",
        patient_text="",
        prior_state={
            "questionnaire": {"就诊对象": "本人", "部位": "四肢", "持续时间": "1–3 天", "外观特征": "红斑、发痒"},
            "force_complete": True,
        },
    )
    assert res2.status == "COMPLETED"
    assert any(sc.filled and sc.source == "表1" for sc in res2.slot_coverage)
    assert any("痒" in sc.slot and sc.filled for sc in res2.slot_coverage)
    assert "force_complete" not in persisted
    assert "已收集槽位" in gw2.calls[0]["messages"][1]["content"]


def test_profile_snapshot_and_vitals_rules_work_deterministically() -> None:
    gw = FakeGateway([])
    agent = MedMindIntakeAgent(gateway=gw)

    # 1. <3 月龄婴儿 + 自测体温 38.5℃ -> 确定性 RED 升级，不调用 LLM
    r1, _ = agent.run(
        request_id="req_inf",
        session_id="s_inf",
        selected_department="儿科",
        patient_text="宝宝不太爱吃奶",
        prior_state={
            "profile_snapshot": {"relation": "儿童", "sex": "男", "age_months": 2, "age_label": "2 个月", "allergy_status": "DENIED"},
            "vitals": {"temperature_c": 38.5},
        },
    )
    assert r1.status == "RED_FLAG_ESCALATED"
    assert r1.triage_level == "RED"
    assert any(h.rule_id == "vt_infant_fever" for h in r1.red_flags)
    assert any(e.id == "档1" and e.kind == "profile" for e in r1.evidences)
    assert len(gw.calls) == 0

    # 2. 成人既往青霉素过敏史写进 [档1] 不得误触发急性过敏 RED；且自测体征与档案摘要确定性补齐
    gw2 = FakeGateway([{
        "suggested_department": "皮肤科",
        "department_match": True,
        "extracted_slots": {"部位": "前臂"},
        "action": "complete",
        "assistant_message": "已整理，供医生结合面诊查体进一步评估。",
        "followup_questions": [],
        "soap": {
            "chief_complaint": "前臂红斑伴瘙痒 2 天",
            "subjective": [{"text": "前臂红斑 2 天", "evidence_refs": ["表1"], "missing": False}],
            "pertinent_negatives": [{"text": "无发热", "evidence_refs": ["表1"], "missing": False}],
            "history_summary": [],
            "objective": [],
            "assessment_hints": [{"text": "提示关注青霉素过敏史及皮肤查体", "evidence_refs": ["档1"], "missing": False}],
            "plan": "",
            "missing_info": [],
        },
        "prep_checklist": {"timeline": ["2 天前出现"], "bring_items": [], "questions_for_doctor": []},
    }])
    agent2 = MedMindIntakeAgent(gateway=gw2)
    r2, _ = agent2.run(
        request_id="req_pf",
        session_id="s_pf",
        selected_department="皮肤科",
        patient_text="",
        prior_state={
            "profile_snapshot": {
                "relation": "本人", "sex": "女", "age_years": 28, "age_label": "28 岁",
                "height_cm": "163", "weight_kg": "52", "bmi": 19.6,
                "pregnancy_status": "无妊娠/哺乳",
                "allergy_status": "PRESENT",
                "allergies": [{"substance": "青霉素", "reaction": "全身皮疹", "severity": "中度"}],
                "pmh": ["过敏性鼻炎"],
            },
            "questionnaire": {"部位": "前臂", "持续时间": "1–3 天"},
            "vitals": {"temperature_c": 36.7, "heart_rate": 74},
        },
    )
    assert r2.status == "COMPLETED"
    assert r2.triage_level == "GREEN"
    assert r2.soap.chief_complaint == "前臂红斑伴瘙痒 2 天"
    assert len(r2.soap.history_summary) >= 1 and "档1" in r2.soap.history_summary[0].evidence_refs
    assert len(r2.soap.objective) >= 1 and "36.7" in r2.soap.objective[0].text
    assert len(r2.prep_checklist.bring_items) >= 1
    assert len(r2.prep_checklist.questions_for_doctor) >= 1


def test_followup_answer_never_repeats_same_question_loop() -> None:
    """回归用户截图 YM-E015：模型遗漏抽取已回答槽位时，确定性解析+去重拦截必须结束追问。"""
    repeat_q = {
        "suggested_department": "皮肤科",
        "department_match": True,
        "extracted_slots": {"部位": "头面部"},  # 故意漏抽 "是否伴痒痛或渗出"
        "action": "followup",
        "assistant_message": "请继续补充。",
        "followup_questions": [{"slot": "是否伴痒痛或渗出", "question": "您的皮疹是否有痒痛或渗出？", "options": ["有痒痛", "无痒痛"]}],
        "soap": {
            "chief_complaint": "头面部红斑伴痒痛 1 天",
            "subjective": [{"text": "头面部红斑，有痒痛", "evidence_refs": ["表1"], "missing": False}],
            "pertinent_negatives": [],
            "history_summary": [],
            "objective": [],
            "assessment_hints": [{"text": "建议结合面诊皮损查体评估", "evidence_refs": ["表1"], "missing": False}],
            "plan": "",
            "missing_info": [],
        },
        "prep_checklist": {"timeline": ["今天起病"], "bring_items": [], "questions_for_doctor": []},
    }
    gw = FakeGateway([repeat_q, repeat_q])
    agent = MedMindIntakeAgent(gateway=gw)

    # 第 1 轮：提交 6 项问卷（缺 是否伴痒痛或渗出）
    r1, s1 = agent.run(
        request_id="loop_1",
        session_id="s_loop",
        selected_department="皮肤科",
        patient_text="",
        prior_state={
            "profile_snapshot": {"relation": "本人", "sex": "女", "age_label": "29 岁", "allergy_status": "PRESENT", "allergies": [{"substance": "青霉素"}]},
            "questionnaire": {"持续时间": "今天刚出现", "部位": "头面部", "外观特征": "红斑/小红疹", "诱因或接触史": "新洗衣液/护肤品"},
        },
    )
    assert r1.status == "NEED_FOLLOWUP"
    assert r1.followup_questions[0].slot == "是否伴痒痛或渗出"

    # 第 2 轮：患者回答 "是否伴痒痛或渗出：有痒痛" -> 必须直接标 filled 且不再重复问！
    r2, _ = agent.run(
        request_id="loop_2",
        session_id="s_loop",
        selected_department="皮肤科",
        patient_text="是否伴痒痛或渗出：有痒痛",
        prior_state=s1,
        followup_round=r1.followup_round,
    )
    assert r2.status == "COMPLETED"
    assert r2.followup_questions == []
    assert any(sc.slot == "是否伴痒痛或渗出" and sc.filled and sc.value == "有痒痛" for sc in r2.slot_coverage)


def test_audit_regressions_allergy_safety_pediatric_and_red_flags() -> None:
    """回归 2026-12-24 全量审计抓出的全部 P0/P1 缺陷。"""
    # 1. PII：带分隔符手机号/住院号/姓名不漏检，且不误杀“我叫外卖/我叫我妈”
    m1, c1 = redact_pii("我是张小红，电话139-1234-5678，住院号88765432")
    assert "张小红" not in m1 and "139-1234-5678" not in m1 and "88765432" not in m1 and c1 >= 3
    m2, _ = redact_pii("我叫外卖吃坏了肚子，我叫我妈妈一起来的")
    assert "外卖" in m2 and "我妈" in m2

    # 2. 口语红旗规则 + 新增大类 + 自测体征危象
    rf = RedFlagChecker()
    for txt in (
        "胸闷痛二十分钟，一直冒虚汗，左胳膊也酸胀",
        "刚才吃螃蟹嘴唇肿了，呼吸有点费劲",
        "拉了像柏油一样黑的大便，站起来眼前发黑",
        "突然右边脸动不了，右手拿不住筷子",
        "咳嗽吐了两口鲜红的血，胸口发闷",
        "发烧39.8度，全身起了不褪色的红点子，人迷迷糊糊",
        "停经50天，今天突然下腹撕裂样痛，肛门坠胀",
        "嗓子疼得咽口水都流口水，呼吸有哨音",
        "最近一个月总觉得活着没意思，晚上睡不着想跳楼",
        "没有缓解，肚子剧痛还冒冷汗",
    ):
        lvl, hits = rf.check(txt)
        assert lvl == "RED", f"Expected RED for: {txt}, got {lvl} ({hits})"

    for txt in ("高热39.5度三天了，咳嗽有黄痰", "发烧第4天，退烧药吃了又烧起来", "咳血丝三天了"):
        lvl, _ = rf.check(txt)
        assert lvl == "YELLOW", f"Expected YELLOW for: {txt}, got {lvl}"

    assert rf.check_vitals({"systolic_bp": 80, "diastolic_bp": 50}, {})[0] == "RED"
    assert rf.check_vitals({"temperature_c": 35.0}, {})[0] == "YELLOW"
    assert rf.check_vitals({"glucose_mmol": 2.6}, {})[0] == "RED"
    assert rf.check_vitals({"respiratory_rate": 32}, {})[0] == "RED"

    # 3. 核查器：系统安全提示含“头孢”不得被抹杀，同时拦截隐性诊断与口语开药
    ev = [EvidenceItem(id="档1", kind="profile", label="档案", content="过敏史：头孢（全身皮疹）")]
    safe_soap = SoapDraft(
        subjective=[ClinicalLine(text="喉咙疼两天", evidence_refs=["档1"])],
        assessment_hints=[ClinicalLine(text="安全提示：患者既往有 头孢 过敏史，临床处置需注意回避相关药物。", evidence_refs=["档1"], origin="system_safety")],
        plan="",
    )
    assert verify_soap_draft(safe_soap, ev).passed
    assert "头孢" in sanitize_soap_draft(safe_soap).assessment_hints[0].text

    for bad_txt in ("考虑为急性扁桃体炎", "高度怀疑是冠心病", "可以吃点阿莫西林胶囊，一天三次", "先涂点地奈德乳膏观察两天", "考虑细菌感染可能性"):
        bad_soap = SoapDraft(
            subjective=[ClinicalLine(text="喉咙疼", evidence_refs=["档1"])],
            assessment_hints=[ClinicalLine(text=bad_txt, evidence_refs=["档1"])],
            plan="",
        )
        assert not verify_soap_draft(bad_soap, ev).passed, f"Should block: {bad_txt}"

    # 4. 成人“持续3个月”、陪诊“儿子”、档案“头孢（皮疹）”均不得误路由儿科/皮肤科
    gw = FakeGateway([{
        "suggested_department": "呼吸内科",
        "department_match": True,
        "extracted_slots": {},
        "action": "complete",
        "assistant_message": "已整理。",
        "followup_questions": [],
        "soap": {"chief_complaint": "干咳3个月", "subjective": [{"text": "干咳3个月", "evidence_refs": ["1"], "missing": False}], "objective": [], "assessment_hints": [], "plan": "", "missing_info": []},
        "prep_checklist": {},
    }])
    agent = MedMindIntakeAgent(gateway=gw)
    # 2. 其余无显式 max_followup_rounds 时按复杂度动态上限；旧测试显式传 followup_round=3 未传 max 时仍需直接终稿
    r_3m, _ = agent.run(
        request_id="reg_3m",
        session_id="s_3m",
        selected_department="呼吸内科",
        patient_text="干咳持续3个月了，晚上躺下加重，无发热，自己吃过阿莫西林",
        followup_round=3,
        max_followup_rounds=3,
    )
    assert any("respiratory/SKILL.md" in t.summary for t in r_3m.trace)
    assert r_3m.extracted_slots.get("持续时间") == "3个月"
    assert "阿莫西林" in r_3m.extracted_slots.get("本次已用药", "")
    assert len(r_3m.soap.treatment_history) >= 1

    r_son, _ = agent.run(
        request_id="reg_son",
        session_id="s_son",
        selected_department="心内科",
        patient_text="我陪我爸爸来看高血压，我是他儿子，他今年68岁，血压155/95",
        followup_round=3,
        max_followup_rounds=3,
    )
    assert any("cardiology/SKILL.md" in t.summary for t in r_son.trace)

    # 头孢过敏含“全身皮疹”不得污染耳鼻喉科症状路由，且安全提示保留完整
    gw_allergy = FakeGateway([{
        "suggested_department": "耳鼻喉科",
        "department_match": True,
        "extracted_slots": {},
        "action": "complete",
        "assistant_message": "已整理。",
        "followup_questions": [],
        "soap": {"chief_complaint": "喉咙疼2天", "subjective": [{"text": "喉咙疼2天", "evidence_refs": ["1"], "missing": False}], "objective": [], "assessment_hints": [], "plan": "", "missing_info": []},
        "prep_checklist": {},
    }])
    r_al, _ = MedMindIntakeAgent(gateway=gw_allergy).run(
        request_id="reg_al",
        session_id="s_al",
        selected_department="耳鼻喉科",
        patient_text="喉咙疼两天，吞咽痛，不发烧",
        prior_state={
            "profile_snapshot": {"relation": "本人", "sex": "女", "age_years": 26, "age_label": "26 岁", "allergy_status": "PRESENT", "allergies": [{"substance": "头孢", "reaction": "全身皮疹"}]},
            "visit_type": "FOLLOWUP",
            "prior_meds": "蒲地蓝口服液 2 天",
            "ice_concern": "担心发炎加重",
        },
        followup_round=3,
    )
    assert any("ent/SKILL.md" in t.summary for t in r_al.trace)
    assert r_al.visit_type == "FOLLOWUP"
    assert r_al.verification.passed
    assert any("头孢" in h.text and "已拦截" not in h.text for h in r_al.soap.assessment_hints)
    assert r_al.soap.ice_concern == "担心发炎加重"
    assert any(e.id == "疗1" for e in r_al.evidences)

    # 5. 未覆盖科室回落到 general/SKILL.md 而非 cardiology
    gw_gen = FakeGateway([{
        "suggested_department": "口腔科",
        "department_match": True,
        "extracted_slots": {},
        "action": "complete",
        "assistant_message": "已整理。",
        "followup_questions": [],
        "soap": {"chief_complaint": "智齿肿痛2天", "subjective": [{"text": "左下后槽牙肿痛两天", "evidence_refs": ["1"], "missing": False}], "objective": [], "assessment_hints": [], "plan": "", "missing_info": []},
        "prep_checklist": {},
    }])
    r_gen, _ = MedMindIntakeAgent(gateway=gw_gen).run(
        request_id="reg_gen",
        session_id="s_gen",
        selected_department="口腔科",
        patient_text="左下后槽牙肿痛两天，张口有点疼",
        followup_round=3,
    )
    assert any("general/SKILL.md" in t.summary for t in r_gen.trace)
