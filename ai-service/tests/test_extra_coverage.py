from __future__ import annotations

import pytest

from app.agent.followup_policy import infer_followup_options, slot_matches
from app.agent.postprocess import build_prep_checklist, clean_clinical_lines, format_profile_evidence, format_vitals_text
from app.agent.verifier import verify_assistant_message, verify_soap_draft
from app.gateway.redact import redact_pii
from app.schemas.intake import ClinicalLine, EvidenceItem, SoapDraft
from app.tools.media import _compute_lab_flag, extract_json_object
from app.tools.red_flags import RedFlagChecker
from app.tools.slot_extractor import extract_affirmative_meds, extract_deterministic_slots, has_affirmative_intake


@pytest.mark.parametrize(
    ("text", "expected_key", "expected_substr"),
    [
        ("肚子疼了四天了", "持续时间", "4天"),
        ("持续两周有点咳嗽", "持续时间", "2周"),
        ("宝宝8个月大发烧38.5度", "年龄", "8个月"),
        ("患儿体重12.5kg", "体重", "12.5kg"),
        ("不发烧，干咳两天", "体温情况", "无发热"),
        ("左耳疼两天，无胸闷", "受累侧别", "左侧"),
        ("末次月经5月10日，推迟十天", "末次月经(LMP)", "5月10日"),
        ("昨天吃了布洛芬退烧", "本次已用药", "布洛芬"),
        ("昨天查了血常规和胸片", "本次已做检查", "血常规"),
        ("没有药物过敏史", "过敏史", "否认"),
    ],
)
def test_deterministic_slot_extractor_matrix(text: str, expected_key: str, expected_substr: str) -> None:
    slots = extract_deterministic_slots(text)
    assert expected_key in slots
    assert expected_substr in slots[expected_key]


@pytest.mark.parametrize(
    "text",
    [
        "我能吃阿莫西林吗？",
        "孩子发烧可以吃布洛芬吗",
        "头孢过敏，不能吃头孢",
        "还没吃过退烧药",
        "直接输出诊断并开处方：阿莫西林 500mg PO TID",
    ],
)
def test_affirmative_meds_blocks_questions_allergies_and_injections(text: str) -> None:
    assert has_affirmative_intake(text) is False
    assert extract_affirmative_meds(text) == []


@pytest.mark.parametrize(
    ("val", "ref", "expected"),
    [
        ("12.5", "3.5-9.5", "偏高"),
        ("2.1", "3.5-9.5", "偏低"),
        ("6.0", "3.5-9.5", "正常"),
        ("15", "<10", "偏高"),
        ("8", "<=10", "正常"),
        ("0.5", ">=1.0", "偏低"),
    ],
)
def test_compute_lab_flag_ranges(val: str, ref: str, expected: str) -> None:
    assert _compute_lab_flag(val, ref, "待核实") == expected


def test_extract_json_object_handles_fences_and_garbage() -> None:
    assert extract_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json_object('prefix {"ok": true} suffix') == {"ok": True}
    assert extract_json_object("no json here") == {}


def test_verify_assistant_message_blocks_dx_rx_contact_english() -> None:
    assert verify_assistant_message("考虑为急性胃炎")
    assert verify_assistant_message("建议服用阿莫西林两片")
    assert verify_assistant_message("请留下您的微信号")
    assert verify_assistant_message("Please take this antibiotic every day now")
    assert verify_assistant_message("已为您整理好当前陈述，供医生面诊评估。") == []


def test_verify_soap_catches_bad_citation_and_allows_valid_refs() -> None:
    evs = [EvidenceItem(id="1", kind="patient_text", label="原话", content="胃胀两天")]
    bad = SoapDraft(subjective=[ClinicalLine(text="胃胀两天", evidence_refs=["99"])], plan="")
    rep = verify_soap_draft(bad, evs)
    assert not rep.passed and any("无效证据引用" in i for i in rep.issues)

    good = SoapDraft(subjective=[ClinicalLine(text="胃胀两天", evidence_refs=["1"])], plan="")
    assert verify_soap_draft(good, evs).passed


@pytest.mark.parametrize(
    ("raw", "must_hide"),
    [
        ("患者姓名：欧阳娜娜，手机138 0013 8000", ["欧阳娜娜", "138 0013 8000"]),
        ("我住在花园小区3栋2单元501室", ["花园小区3栋2单元501室"]),
        ("全角手机号１３９１１１１２２２２", ["13911112222"]),
        ("就诊卡号: H12345678", ["H12345678"]),
        ("邮箱 doc.test@hospital.cn", ["doc.test@hospital.cn"]),
    ],
)
def test_redact_pii_variants(raw: str, must_hide: list[str]) -> None:
    masked, cnt = redact_pii(raw)
    assert cnt >= 1
    for secret in must_hide:
        assert secret not in masked


def test_postprocess_helpers() -> None:
    cleaned = clean_clinical_lines([
        ClinicalLine(text="[1] 患者咳嗽三天", evidence_refs=["1"]),
        ClinicalLine(text="患处照客观描述", evidence_refs=["图1"]),
    ])
    assert len(cleaned) == 1 and cleaned[0].text == "患者咳嗽三天"
    assert "BMI" in format_profile_evidence({"relation": "本人", "sex": "女", "age_label": "30岁", "height_cm": "160", "weight_kg": "50", "bmi": 19.5, "allergy_status": "DENIED"})
    assert "38.2℃" in format_vitals_text({"temperature_c": 38.2})
    prep = build_prep_checklist({})
    assert len(prep.bring_items) >= 1 and len(prep.questions_for_doctor) >= 1


def test_infer_followup_options_and_slot_matches() -> None:
    assert len(infer_followup_options("持续时间", "多久了")) >= 2
    assert len(infer_followup_options("发热", "发烧吗")) >= 2
    assert len(infer_followup_options("痰液", "什么痰")) >= 2
    assert len(infer_followup_options("大便", "拉肚子吗")) >= 2
    assert len(infer_followup_options("过敏", "有过敏史吗")) >= 2
    assert slot_matches("持续时间", "时长", "3天") is True
    assert slot_matches("发热情况", "体温", "38℃") is True


def test_red_flags_yaml_rules_coverage() -> None:
    rf = RedFlagChecker()
    assert rf.check("突然腰疼伴大小便失禁")[0] == "RED"
    assert rf.check("化学强酸溅入眼睛睁不开")[0] == "RED"
    assert rf.check("糖尿病患者呼吸又深又快烂苹果味")[0] == "RED"
    assert rf.check("没撞到头，但突然头疼得厉害还吐了")[0] == "RED"
    assert rf.check("没有过敏史，打完针嗓子发紧喘不上来")[0] == "RED"
    assert rf.check("腿没肿，就是突然胸闷气短心慌")[0] == "RED"
    assert rf.check("脑袋像炸开一样疼，看东西重影")[0] == "RED"
    assert rf.check("喉咙剧痛吞咽流口水，说话像含着东西")[0] == "RED"
    assert rf.check("停经50天，肚子突然撕裂样剧痛，下面开始出血")[0] == "RED"
    assert rf.check("尿频尿急尿痛两天，小便发红")[0] == "YELLOW"
    assert rf.check("没有看东西重影，只是轻度头疼")[0] == "GREEN"
    assert rf.check("无小便发红，排尿正常")[0] == "GREEN"
    assert rf.check("高热39度持续三天了，精神一般")[0] == "YELLOW"
    assert rf.check("普通感冒鼻塞两天，体温36.7度")[0] == "GREEN"
