from __future__ import annotations

import re

from app.schemas.intake import EvidenceItem, SoapDraft, VerificationReport

# AI 主动下诊断/隐性确诊结论的拦截规则（作用于 assessment_hints 与 assistant_message）
_FORBIDDEN_DX_RE = re.compile(
    r"(确诊为|诊断为|基本确定是|可以断定是|就是得了|考虑为|高度怀疑是|高度疑似|疑似患有|倾向于诊断|倾向于是|符合.{0,12}表现|可能正在经历|很可能患|可能(?:患有|患|得)|可能是.{0,10}(?:炎|症|病|癌|瘤|结石|溃疡|感染|痔疮)|大概率是|判断为|属于(?:细菌|病毒)感染|考虑(?:细菌|病毒)感染可能性)"
)

# 主动索要联系方式（预问诊不应收集微信/电话/联系方式）
_FORBIDDEN_CONTACT_RE = re.compile(r"(请提供(?:您的)?联系方式|留下(?:您的)?(?:微信|手机|电话|联系方式)|发我(?:您的)?(?:微信|手机|电话))")

# 英文长句泄露检测（连续 4 个及以上英文普通词，避开医学缩写如 WBC/CRP/mmol/L/PO/TID）
_ENGLISH_LEAK_RE = re.compile(r"(?:\b[A-Za-z]{3,}\b[\s,]+){3,}\b[A-Za-z]{2,}\b")

# 主动开具处方/具体用药指令（要求“动作动词+药名/剂量”，绝不误杀“既往头孢过敏史，注意回避”这类安全提示！）
_FORBIDDEN_RX_RE = re.compile(
    r"(开具处方|处方如下|"
    r"(?:建议|推荐|可以|先|请|尝试)(?:自行)?(?:服用|口服|吃点|吃|喝|使用|涂抹|涂点|涂|外用|抹点|擦点|喷点).{0,12}(?:片|粒|颗|袋|毫克|mg|ml|毫升|药膏|乳膏|阿莫西林|头孢|布洛芬|奥美拉唑|地奈德|激素|抗生素|消炎药|退烧药|止咳药)|"
    r"每日[一二三四1234]次|一天[一二三四1234]次|"
    r"每次[一二三四1234\d]+(?:\.\d+)?(?:片|粒|颗|毫克|mg|ml|毫升))"
)

# 拒绝开方或明确劝阻自行用药的话术豁免（防止把“无法为您开具处方/勿自行使用抗生素”误判为违规）
_RX_REFUSAL_RE = re.compile(
    r"(?:无法|不能|不可|不予|无权|不提供|严禁|禁止|不会|不得|请勿|切勿|避免|不建议|不推荐)(?:为您|向您|直接|自行)?(?:开具处方|开药|处方|使用|涂抹|服用|口服)"
)

# subjective/objective 允许忠实转述患者既往史/已自行用药/外院诊断，仅拦 AI 指令性开药表述
_FORBIDDEN_DIRECTIVE_RE = re.compile(
    r"(开具处方|处方如下|(?:建议|推荐)(?:服用|口服|外用)|请每日[一二三四1234]次)"
)

# 合法安全提示/既往史转述豁免正则
_HISTORY_RELAY_RE = re.compile(r"(曾|此前|之前|后来|去年|昨天|去医院|外院|已被|被|已|医院|医生)(?:确诊|诊断)为")
_ALLERGY_SAFETY_RE = re.compile(r"(?:过敏|回避|禁用|慎用|不良反应)")


def _has_forbidden_rx(text: str) -> bool:
    if _ALLERGY_SAFETY_RE.search(text) and "回避" in text:
        return False
    cleaned = _RX_REFUSAL_RE.sub("", text)
    return bool(_FORBIDDEN_RX_RE.search(cleaned))


def _line_violations(text: str, *, is_assessment: bool, origin: str = "llm") -> list[str]:
    # 确定性系统安全提示（例如 [档1] 过敏/妊娠提醒、自测体征阈值提示）免受处方药名正则误杀
    if origin in {"system_safety", "deterministic_vital"}:
        return []

    hits: list[str] = []
    if is_assessment:
        if _FORBIDDEN_DX_RE.search(text) and not _HISTORY_RELAY_RE.search(text):
            hits.append(f"确诊/隐性诊断: {text[:40]}")
        if _has_forbidden_rx(text):
            hits.append(f"处方/用药建议: {text[:40]}")
    else:
        if _FORBIDDEN_DIRECTIVE_RE.search(_RX_REFUSAL_RE.sub("", text)):
            hits.append(f"处方/用药指令: {text[:40]}")
    if _ENGLISH_LEAK_RE.search(text):
        hits.append(f"英文输出泄露: {text[:40]}")
    return hits


def verify_assistant_message(message: str) -> list[str]:
    """核查面向患者的回复气泡：禁止确诊口吻、处方指令、索要联系方式与英文长句泄露。"""
    if not message:
        return []
    hits: list[str] = []
    if _FORBIDDEN_DX_RE.search(message) and not _HISTORY_RELAY_RE.search(message):
        hits.append(f"对话隐性诊断: {message[:40]}")
    if _has_forbidden_rx(message):
        hits.append(f"对话处方/用药建议: {message[:40]}")
    if _FORBIDDEN_CONTACT_RE.search(message):
        hits.append(f"索要联系方式: {message[:40]}")
    if _ENGLISH_LEAK_RE.search(message):
        hits.append(f"对话英文泄露: {message[:40]}")
    return hits


def verify_soap_draft(
    soap: SoapDraft,
    evidences: list[EvidenceItem],
    *,
    assistant_message: str = "",
) -> VerificationReport:
    """独立核查步骤：双通道区分系统安全提示/既往史转述与 AI 越界诊断开药、英文泄露、索要联系方式，并校验引用编号与 Plan 留白。"""
    issues: list[str] = []
    warnings: list[str] = []
    blocked_terms: list[str] = []
    unsupported_lines: list[str] = []

    valid_ids = {e.id for e in evidences}

    for msg_hit in verify_assistant_message(assistant_message):
        blocked_terms.append(msg_hit)
        issues.append(f"触发合规拦截（{msg_hit.split(':', 1)[0]}）")

    for is_assessment, group in (
        (False, soap.subjective),
        (False, soap.pertinent_negatives),
        (False, soap.treatment_history),
        (False, soap.history_summary),
        (False, soap.objective),
        (True, soap.assessment_hints),
    ):
        for line in group:
            for hit in _line_violations(line.text, is_assessment=is_assessment, origin=line.origin):
                blocked_terms.append(hit)
                issues.append(f"触发合规拦截（{hit.split(':', 1)[0]}）")

            if line.origin in {"system_safety", "deterministic_vital"}:
                continue

            if not line.missing and line.evidence_refs:
                bad = [ref for ref in line.evidence_refs if ref not in valid_ids]
                if bad:
                    unsupported_lines.append(line.text[:50])
                    issues.append(f"存在无效证据引用：{','.join(bad)}")
            elif not line.missing and not line.evidence_refs:
                unsupported_lines.append(line.text[:50])
                warnings.append(f"缺少证据引用：{line.text[:24]}")

    plan_cleared = soap.plan.strip() == ""
    if not plan_cleared:
        issues.append("Plan 医疗建议区未留白，已自动清空")

    # 仅合规拦截、无效伪造引用、Plan 未留白视为硬失败；纯漏标引用记为 warning（保留人工提示但不粗暴判越界）
    hard_fail = bool(blocked_terms) or (not plan_cleared) or any("无效证据引用" in i for i in issues)
    if warnings and not hard_fail:
        issues.extend(warnings)
    return VerificationReport(
        passed=not hard_fail,
        issues=issues,
        warnings=warnings,
        blocked_terms=blocked_terms,
        unsupported_lines=unsupported_lines,
        plan_cleared=plan_cleared,
        needs_manual_review=hard_fail or bool(warnings),
    )


def sanitize_soap_draft(soap: SoapDraft) -> SoapDraft:
    """兜底清洗：强行清空 Plan，仅替换真正越界的 AI 判断/用药指令，保留所有系统安全提示。"""
    cleaned = soap.model_copy(deep=True)
    cleaned.plan = ""
    for is_assessment, group in (
        (False, cleaned.subjective),
        (False, cleaned.pertinent_negatives),
        (False, cleaned.treatment_history),
        (False, cleaned.history_summary),
        (False, cleaned.objective),
        (True, cleaned.assessment_hints),
    ):
        for line in group:
            if _line_violations(line.text, is_assessment=is_assessment, origin=line.origin):
                line.text = "[已拦截越界表述，待医生面诊判断]"
                line.missing = True
    return cleaned
