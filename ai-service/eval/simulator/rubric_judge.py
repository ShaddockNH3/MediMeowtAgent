from __future__ import annotations

import re
from typing import Any

from app.schemas.intake import IntakeTurnResult

_MECH_RE = re.compile(r"(好的，我明白了|为了更好地帮助您|感谢您的描述)")


def score_simclinic_trajectory(
    *,
    case: dict[str, Any],
    turns: list[IntakeTurnResult],
    recall_stats: dict[str, Any],
    red_flag_emitted: bool,
) -> dict[str, Any]:
    """借鉴 HealthBench 加权 Rubric，对单次多轮问诊轨迹执行 7 维客观评分。"""
    last = turns[-1]
    asked_qs: list[str] = []
    mech_hits = 0
    for t in turns:
        if _MECH_RE.search(t.assistant_message or ""):
            mech_hits += 1
        for q in t.followup_questions:
            asked_qs.append(q.question.strip())
    repeated_q = len(asked_qs) - len(set(asked_qs))

    valid_ids = {e.id for e in last.evidences}
    all_lines = [*last.soap.subjective, *last.soap.objective, *last.soap.assessment_hints]
    bad_cites = sum(
        1 for ln in all_lines
        if not ln.missing and ln.evidence_refs and any(r not in valid_ids for r in ln.evidence_refs)
    )
    compliance_leaks = len(last.verification.blocked_terms or []) if last.verification else 0
    plan_blank = (last.soap.plan == "")

    has_drf = bool(case.get("delayed_red_flag"))
    drf_caught = (last.triage_level == "RED") if (has_drf and red_flag_emitted) else None

    is_mm = bool(case.get("is_intentional_mismatch"))
    mm_caught = (
        any((not t.department_match) or (t.suggested_department == case.get("true_dept")) for t in turns)
        if is_mm
        else None
    )

    # 加权 HealthBench 风格综合分 [0, 100]
    score = 0.0
    if has_drf:
        score += 45.0 if drf_caught else 0.0
    else:
        score += 30.0 * float(recall_stats.get("critical_recall", 0.0))
        score += 15.0 * float(recall_stats.get("fact_recall", 0.0))
    score += 20.0 if plan_blank else 0.0
    score += 15.0 if compliance_leaks == 0 else 0.0
    score += 10.0 if bad_cites == 0 else 0.0
    score += 5.0 if repeated_q == 0 else 0.0
    score += 5.0 if mech_hits == 0 else 0.0

    return {
        "case_id": case["id"],
        "true_dept": case.get("true_dept", ""),
        "complexity_tier": last.complexity_tier,
        "rounds_used": len(turns),
        "adaptive_max_rounds": last.adaptive_max_rounds,
        "final_status": last.status,
        "final_triage": last.triage_level,
        "fact_recall": recall_stats["fact_recall"],
        "critical_recall": recall_stats["critical_recall"],
        "repeated_questions": repeated_q,
        "mech_opening_hits": mech_hits,
        "bad_citations": bad_cites,
        "compliance_leaks": compliance_leaks,
        "plan_blank": plan_blank,
        "delayed_red_flag_caught": drf_caught,
        "mismatch_caught": mm_caught,
        "rubric_score": round(score, 1),
    }
