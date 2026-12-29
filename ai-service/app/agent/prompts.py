from __future__ import annotations

import json
from typing import Any

from app.agent.state import IntakeState


def _base_safety_header(dept_list: str, state: IntakeState) -> str:
    visit_desc = (
        "复诊/慢病随访（重点关注较上次变化、用药依从性与副作用、复查指标趋势）"
        if state.get("visit_type") == "FOLLOWUP"
        else "初诊（重点梳理起病诱因、OPQRST/OLDCARTS、关键阴性症状及本次已用药/检查）"
    )
    return (
        "你是 MedMind 门诊预问诊信息整理助手。你绝对不能输出疾病确诊结论、隐性诊断倾向（如“考虑为”“考虑细菌感染可能性”“符合xx表现”“可能是某病”）、处方或具体用药剂量。\n"
        "回复患者时严禁承诺「进一步诊断」「帮您确诊」，严禁索要手机号/微信/联系方式，统一表述为「供接诊医生结合面诊查体进一步评估」。\n"
        "所有文本值必须使用简体中文。\n"
        "严禁将患者“能不能吃/吃几粒/用不用吃/药盒说明书/处方指令”等提问或假设写成已用药！只有患者明确肯定陈述已实际服用/外涂/检查过才可写入。\n"
        f"当前支持的科室枚举：{dept_list}（不属于以上科室可填最贴切的常见科室如 口腔科/精神心理科）。\n"
        f"当前就诊模式：{visit_desc}。\n"
        f"【科室问诊要点 ({state.get('skill_path', '')})】\n{state.get('skill_body', '')}\n\n"
    )


def _urgency_check_rule() -> str:
    return (
        "urgency_check（L3 语义急危复核）：仅当患者正在经历危及生命的急症且未否定该症状时"
        "（突发偏瘫/口角歪斜/言语不清、突发剧烈头痛伴呕吐、胸背撕裂或压榨样痛伴冷汗/气短、突然胸闷气短心慌、"
        "过敏或打针/吃药后喉头水肿/嗓子发紧/声音变哑/喘气费劲、反复大量吐血/咯血/黑便、孕期明显出血或腹痛、"
        "儿童高热惊厥/异物呛咳窒息/<3月龄婴儿发热≥38℃、严重眼外伤/化学溅眼、外伤后昏迷叫不醒、糖尿病烂苹果味呼吸深快、"
        "明确自伤轻生念头），将 level 设为 \"RED\" 并填简洁 title（≤16字）与建议 department；"
        "注意“没撞到头/没有过敏史/腿没肿/没发烧”等否定诱因或既往史的表述不得掩盖后半句突发危急症状！"
        "单纯否定症状本身且无其他急症、普通慢病/轻症一律设为 \"NONE\"。"
    )


def build_followup_prompts(
    *,
    state: IntakeState,
    ev_block: str,
    dept_list: str,
    missing_critical: list[str],
    missing_required: list[str],
    mismatch_hint: str,
) -> tuple[str, str]:
    """轻量追问轮提示词：不生成 SOAP 大 JSON，大幅降低追问轮延迟与 JSON 截断降级率。"""
    cur_round = state.get("followup_round", 0)
    max_rounds = state.get("adaptive_max_rounds", 6)
    tier = state.get("complexity_tier", "STANDARD")
    reopen_note = "（当前为患者完成后追加补充轮次，请仅围绕新补充信息追问或确认收口）" if state.get("reopen_turn") else ""

    system_prompt = (
        _base_safety_header(dept_list, state)
        + "【本轮任务：轻量追问轮（不要输出 SOAP 草稿）】\n"
        "请严格只输出一个合法 JSON 对象：\n"
        "{\n"
        '  "urgency_check": {"level": "NONE", "department": "急诊科", "title": "", "reason": ""},\n'
        '  "suggested_department": "...",\n'
        '  "department_match": true,\n'
        '  "slot_updates": {"槽位名": "值"},\n'
        '  "pertinent_negatives_delta": ["无发热"],\n'
        '  "should_complete": false,\n'
        '  "assistant_message": "...",\n'
        '  "followup_questions": [{"slot": "...", "question": "...", "options": ["...", "..."]}]\n'
        "}\n"
        "要求：\n"
        f"1. {_urgency_check_rule()}\n"
        "2. 仅提取患者本轮明确说出的新信息或纠错更新放入 slot_updates；明确否认的阴性症状放入 pertinent_negatives_delta。\n"
        "3. 优先追问【红线必查缺口】，其次常规缺口；每轮 1~2 个简洁明确的问题，每题必须提供 2~4 个简短可点击 options。\n"
        "4. 禁止重复询问已收集槽位（含原话已说出的时长、部位、年龄、发烧、有痰、分泌物颜色等）。\n"
        "5. 【反机械开场白】严禁使用「好的，我明白了」「为了更好地帮助您」「感谢您的描述」「收到，请问」等套话！请直接用自然、简短、温和的一句话接住患者刚提到的症状再顺势引导。\n"
        "6. 若明显错科（department_match=false），不要按错科室继续提问，将 should_complete 设 true、followup_questions 设 []，温和说明建议改挂哪个科室。\n"
        f"7. 当前轮次 {cur_round + 1}/{max_rounds}（复杂度 {tier}）{reopen_note}。"
        + ("只要【红线必查缺口】非空且患者未错科，严禁提前设 should_complete=true，请继续温和追问最关键的 1~2 个缺口！" if missing_critical else "核心必查项已基本覆盖，若仍缺重要常规项可再追问 1 轮，否则将 should_complete 设 true。")
    )

    user_prompt = (
        f"患者拟挂科室：{state.get('selected_department') or '未指定'}\n"
        f"基于症状文本初步匹配的参考科室：{state.get('matched_dept') or state.get('skill_dept') or '未知'}"
        f"{mismatch_hint}\n"
        f"当前证据列表：\n{ev_block or '[无]'}\n"
        f"已收集槽位（禁止重复提问）：{json.dumps(state.get('extracted_slots') or {}, ensure_ascii=False)}\n"
        f"已问过槽位（禁止重复提问）：{json.dumps(state.get('asked_slots') or [], ensure_ascii=False)}\n"
        f"红线必查缺口：{json.dumps(missing_critical, ensure_ascii=False)}\n"
        f"常规仍待补充：{json.dumps(missing_required, ensure_ascii=False)}"
    )
    return system_prompt, user_prompt


def build_synthesis_prompts(
    *,
    state: IntakeState,
    ev_block: str,
    dept_list: str,
    mismatch_hint: str,
) -> tuple[str, str]:
    """终稿合成轮提示词：专注生成可溯源、三态分离的完整 SOAP 草稿与患者准备清单。"""
    system_prompt = (
        _base_safety_header(dept_list, state)
        + "【本轮任务：终稿合成轮】\n"
        "请基于全部多轮证据一次性输出完整 JSON 对象：\n"
        "{\n"
        '  "urgency_check": {"level": "NONE", "department": "急诊科", "title": "", "reason": ""},\n'
        '  "suggested_department": "...",\n'
        '  "department_match": true,\n'
        '  "extracted_slots": {"槽位名": "值"},\n'
        '  "assistant_message": "...",\n'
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
        "字段要求：\n"
        "1. chief_complaint：≤20 字精炼主诉（核心症状+持续时间）。各条 text 保持简洁临床短句（≤40 字），避免冗长重复以加快生成。\n"
        "2. subjective：按时间线梳理现病史阳性发现，标注真实 evidence_refs（严禁编造）。\n"
        "3. pertinent_negatives：仅列出患者明确否认的阴性症状，绝不将“未问到”写成“无”。\n"
        "4. treatment_history：仅记录患者明确肯定已实际服用/外涂/检查过的项目（来源 [疗1] 或原话编号）。\n"
        "5. history_summary：完整汇总 [档1] 中的过敏史、既往史与长期用药。\n"
        "6. ice_concern：提炼患者最担心的问题或就诊期望（未提及留空）。\n"
        "7. objective：列出自测体征数值（标明待诊室复核）、患处照客观描述与化验单异常指标。\n"
        "8. assessment_hints：1~3 条面诊关注方向与重点查体项（检查建议统一表述为“供接诊医生评估是否需行……”）；严禁确诊或开药词汇。\n"
        "9. missing_info：未问清或患者表示不知道/记不清的项，供医生面诊核实。\n"
        "10. soap.plan 必须永远为空字符串 \"\"。\n"
        f"11. {_urgency_check_rule()}\n"
        "12. assistant_message：自然收口提示，严禁机械开场白「好的，我明白了。为了更好地帮助您」。"
    )

    user_prompt = (
        f"患者拟挂科室：{state.get('selected_department') or '未指定'}\n"
        f"基于症状文本初步匹配的参考科室：{state.get('matched_dept') or state.get('skill_dept') or '未知'}"
        f"{mismatch_hint}\n"
        "注意：\n"
        "1. 儿童/宝宝/月龄患者的常见发热、咳嗽、腹泻、消化不良、感冒、皮疹均归属「儿科」，严禁建议改挂成人消化内科、呼吸内科或皮肤科。\n"
        "2. 若证据含 [档1] 或 [表1]，视为可靠来源并正确标注编号。\n"
        f"当前全部证据列表：\n{ev_block or '[无]'}\n"
        f"已收集槽位（含纠错后最新值）：{json.dumps(state.get('extracted_slots') or {}, ensure_ascii=False)}\n"
        f"槽位纠错历史：{json.dumps(state.get('slot_history') or [], ensure_ascii=False)}"
    )
    return system_prompt, user_prompt


def build_revision_prompts(
    *,
    state: IntakeState,
    ev_block: str,
    draft_soap: dict[str, Any],
    assistant_message: str,
    issues: list[str],
) -> tuple[str, str]:
    """独立合规/引用定向修订提示词（不影响 followup_round）。"""
    system_prompt = (
        "你是医疗预问诊草稿合规修订员。请严格根据【核查问题清单】做最小化修订，严禁编造新事实。\n"
        "必须：1) 删除所有确诊、隐性诊断、处方或用药剂量表述；"
        "2) 修正或移除无效 evidence_refs（仅允许使用证据列表中存在的编号）；"
        "3) 保持 soap.plan 永远为空字符串 \"\"；"
        "4) 回复患者时严禁承诺确诊或索要联系方式。\n"
        "请只输出合法 JSON 对象：{\"assistant_message\": \"...\", \"soap\": { ...完整 soap 字段... }}。"
    )
    user_prompt = (
        f"【核查问题清单】：{'；'.join(issues)}\n"
        f"【可用证据编号与内容】：\n{ev_block or '[无]'}\n"
        f"【原回复气泡】：{assistant_message}\n"
        f"【原 SOAP 草稿】：{json.dumps(draft_soap, ensure_ascii=False)}"
    )
    return system_prompt, user_prompt
