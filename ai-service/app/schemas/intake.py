from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

TriageLevel = Literal["GREEN", "YELLOW", "RED"]
TriageSublevel = Literal["GREEN_ROUTINE", "YELLOW_PRIORITY", "YELLOW_SPECIALTY_URGENT", "RED_IMMEDIATE"]
ComplexityTier = Literal["SIMPLE", "STANDARD", "COMPLEX"]
TurnStatus = Literal[
    "NEED_FOLLOWUP",
    "COMPLETED",
    "RED_FLAG_ESCALATED",
    "DEPARTMENT_MISMATCH",
    "DEGRADED_FALLBACK",
]


class EvidenceItem(BaseModel):
    id: str = Field(description="证据编号，例如 档1 / 表1 / 疗1 / 1 / 2 / 图1 / 单1")
    kind: Literal["profile", "questionnaire", "treatment_history", "patient_text", "followup_answer", "skin_photo", "lab_report", "system_rule"]
    label: str = Field(description="展示标题")
    content: str = Field(description="脱敏后的原文或客观描述")
    quality_ok: bool = True
    rejected_reason: str | None = None
    lab_rows: list[LabRow] = Field(default_factory=list)


class SlotCoverageItem(BaseModel):
    slot: str
    filled: bool = False
    value: str = ""
    source: str = ""


class LabRow(BaseModel):
    name: str = Field(description="检验项目名称")
    value: str = Field(description="检测结果数值")
    unit: str = Field(default="", description="单位")
    reference: str = Field(default="", description="参考区间")
    flag: Literal["正常", "偏高", "偏低", "偏高临界", "偏低临界", "待核实"] = "待核实"


EvidenceItem.model_rebuild()


class ClinicalLine(BaseModel):
    text: str = Field(description="陈述内容，严禁包含确诊结论或处方剂量")
    evidence_refs: list[str] = Field(default_factory=list, description="支撑该条目的证据编号列表")
    missing: bool = False
    origin: Literal["llm", "system_safety", "deterministic_vital"] = "llm"


class SoapDraft(BaseModel):
    chief_complaint: str = Field(default="", description="精炼主诉（症状+持续时间）")
    subjective: list[ClinicalLine] = Field(default_factory=list)
    pertinent_negatives: list[ClinicalLine] = Field(default_factory=list, description="患者明确否认的阴性症状")
    treatment_history: list[ClinicalLine] = Field(default_factory=list, description="本次诊疗经过：已自行用药/涂药/已做检查及疗效")
    history_summary: list[ClinicalLine] = Field(default_factory=list, description="既往史/过敏史/长期用药摘要（源自档1或标待核实）")
    ice_concern: str = Field(default="", description="患者核心担忧与就诊期望（ICE）")
    objective: list[ClinicalLine] = Field(default_factory=list)
    assessment_hints: list[ClinicalLine] = Field(default_factory=list)
    plan: str = Field(default="", description="强制留白，仅由接诊医生填写")
    missing_info: list[str] = Field(default_factory=list)


class PrepChecklist(BaseModel):
    timeline: list[str] = Field(default_factory=list)
    bring_items: list[str] = Field(default_factory=list)
    questions_for_doctor: list[str] = Field(default_factory=list)


class FollowupQuestion(BaseModel):
    slot: str
    question: str
    options: list[str] = Field(default_factory=list)


class RedFlagHit(BaseModel):
    rule_id: str
    level: Literal["RED", "YELLOW"]
    department: str = ""
    title: str
    description: str


class VerificationReport(BaseModel):
    passed: bool
    issues: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    blocked_terms: list[str] = Field(default_factory=list)
    unsupported_lines: list[str] = Field(default_factory=list)
    plan_cleared: bool = True
    needs_manual_review: bool = False


class TraceEvent(BaseModel):
    step: str
    node: str
    status: str
    elapsed_ms: int
    summary: str
    detail: dict[str, object] = Field(default_factory=dict)


class IntakeTurnResult(BaseModel):
    status: TurnStatus
    triage_level: TriageLevel = "GREEN"
    triage_sublevel: str = "GREEN_ROUTINE"
    complexity_tier: ComplexityTier = "STANDARD"
    adaptive_max_rounds: int = 6
    slot_coverage_ratio: float = 0.0
    visit_type: Literal["INITIAL", "FOLLOWUP"] = "INITIAL"
    selected_department: str = ""
    suggested_department: str = ""
    department_match: bool = True
    red_flags: list[RedFlagHit] = Field(default_factory=list)
    assistant_message: str = ""
    followup_questions: list[FollowupQuestion] = Field(default_factory=list)
    extracted_slots: dict[str, str] = Field(default_factory=dict)
    slot_coverage: list[SlotCoverageItem] = Field(default_factory=list)
    evidences: list[EvidenceItem] = Field(default_factory=list)
    soap: SoapDraft = Field(default_factory=SoapDraft)
    prep_checklist: PrepChecklist = Field(default_factory=PrepChecklist)
    verification: VerificationReport = Field(default_factory=lambda: VerificationReport(passed=True))
    trace: list[TraceEvent] = Field(default_factory=list)
    provider_used: str = ""
    model_used: str = ""
    redacted_count: int = 0
    followup_round: int = 0
    needs_manual_review: bool = False
    error_note: str | None = None
