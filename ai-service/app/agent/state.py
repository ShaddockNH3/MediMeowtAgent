from __future__ import annotations

import time
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any, TypedDict

from app.gateway.router import ProviderConfig
from app.schemas.intake import ComplexityTier, TraceEvent, TriageLevel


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
    switch_department_from: str
    patient_text: str
    redacted_text: str
    redacted_count: int
    history_text: str
    attachments: list[RawAttachment]
    followup_round: int
    max_followup_rounds: int
    explicit_max_rounds: int | None
    explicit_complexity_tier: str
    complexity_tier: ComplexityTier
    adaptive_max_rounds: int
    reopen_turn: bool
    zero_gain_streak: int
    new_slot_count: int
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
    slot_history: list[dict[str, Any]]
    asked_slots: list[str]
    skill_required_slots: list[str]
    skill_critical_slots: list[str]
    triage_level: TriageLevel
    triage_sublevel: str
    red_flags: list[dict[str, Any]]
    skill_dept: str
    matched_dept: str
    skill_path: str
    skill_body: str
    suggested_department: str
    department_match: bool
    need_followup: bool
    should_synthesize: bool
    assistant_message: str
    followup_questions: list[dict[str, Any]]
    pertinent_negatives_delta: list[str]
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

# 线程/协程安全的每请求回调上下文，彻底杜绝单例 self._event_cb 并发串台
EVENT_CB_VAR: ContextVar[EventCallback | None] = ContextVar("medmind_event_cb", default=None)


def emit_trace(
    state: IntakeState,
    node: str,
    status: str,
    t0: float,
    summary: str,
    detail: dict[str, object] | None = None,
) -> None:
    """记录节点轨迹并通过 ContextVar 安全推送给当前请求的流式订阅者。"""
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
    cb = EVENT_CB_VAR.get()
    if cb is not None:
        cb(evt)
