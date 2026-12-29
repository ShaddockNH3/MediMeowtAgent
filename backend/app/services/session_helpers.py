from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import yaml
from sqlalchemy.orm import Session

from app.config import SKILLS_DIR
from app.db import IntakeSession, PatientProfile, ProviderConfigRow


def calc_age_info(birth_date: str) -> tuple[int | None, int | None, str]:
    raw = (birth_date or "").strip()
    if not raw:
        return None, None, ""
    now = datetime.now(timezone.utc)
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            dob = datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        elif re.fullmatch(r"\d{4}", raw):
            dob = datetime(int(raw), 1, 1, tzinfo=timezone.utc)
        else:
            return None, None, raw
        months = (now.year - dob.year) * 12 + (now.month - dob.month)
        if now.day < dob.day:
            months -= 1
        months = max(0, months)
        years = months // 12
        return years, months, (f"{months} 个月" if years < 2 else f"{years} 岁")
    except ValueError:
        return None, None, ""


def calc_bmi(height_cm: str, weight_kg: str) -> float | None:
    try:
        h, w = float(height_cm), float(weight_kg)
        if h <= 30 or h > 250 or w <= 0 or w > 350:
            return None
        return round(w / ((h / 100.0) ** 2), 1)
    except (TypeError, ValueError):
        return None


def serialize_profile(p: PatientProfile) -> dict[str, Any]:
    age_years, age_months, age_label = calc_age_info(p.birth_date)
    bmi = calc_bmi(p.height_cm, p.weight_kg)
    completeness_fields = [p.sex, p.birth_date, p.height_cm, p.weight_kg, p.allergy_status != "UNKNOWN"]
    filled = sum(1 for x in completeness_fields if x)
    return {
        "id": p.id, "relation": p.relation, "label": p.label, "sex": p.sex,
        "birth_date": p.birth_date, "age_years": age_years, "age_months": age_months, "age_label": age_label,
        "height_cm": p.height_cm, "weight_kg": p.weight_kg, "bmi": bmi,
        "pregnancy_status": p.pregnancy_status, "allergy_status": p.allergy_status,
        "allergies": p.allergies or [], "pmh": p.pmh or [], "medications": p.medications or [],
        "family_history": p.family_history or "", "smoking_alcohol": p.smoking_alcohol or "",
        "is_default": p.is_default,
        "complete_basic": bool(p.sex and p.birth_date and p.allergy_status != "UNKNOWN"),
        "completion_pct": int(round(filled / len(completeness_fields) * 100)),
        "updated_at": p.updated_at.isoformat() if p.updated_at else "",
    }


def serialize_session(s: IntakeSession, include_detail: bool = False) -> dict[str, Any]:
    latest = s.latest_result or {}
    state = s.agent_state or {}
    data: dict[str, Any] = {
        "id": s.id,
        "code": s.code,
        "patient_label": s.patient_label,
        "selected_department": s.selected_department,
        "suggested_department": s.suggested_department,
        "status": s.status,
        "triage_level": s.triage_level,
        "triage_sublevel": latest.get("triage_sublevel") or ("RED_IMMEDIATE" if s.triage_level == "RED" else ("YELLOW_PRIORITY" if s.triage_level == "YELLOW" else "GREEN_ROUTINE")),
        "complexity_tier": latest.get("complexity_tier") or state.get("complexity_tier") or "STANDARD",
        "adaptive_max_rounds": int(latest.get("adaptive_max_rounds") or state.get("adaptive_max_rounds") or 6),
        "slot_coverage_ratio": float(latest.get("slot_coverage_ratio") or 0.0),
        "summary": s.summary,
        "followup_round": s.followup_round,
        "flagged_review": s.flagged_review,
        "signed_by": s.signed_by,
        "created_at": s.created_at.isoformat() if s.created_at else "",
        "updated_at": s.updated_at.isoformat() if s.updated_at else "",
    }
    if include_detail:
        data["messages"] = s.messages or []
        data["latest_result"] = latest
        data["questionnaire"] = state.get("questionnaire") or {}
        data["vitals"] = state.get("vitals") or {}
        data["visit_type"] = state.get("visit_type") or "INITIAL"
        data["prior_meds"] = state.get("prior_meds") or ""
        data["prior_exams"] = state.get("prior_exams") or ""
        data["ice_concern"] = state.get("ice_concern") or ""
        data["profile_snapshot"] = state.get("profile_snapshot") or {}
        data["reopen_count"] = int(state.get("reopen_count") or 0)
        data["doctor_plan"] = s.doctor_plan or ""
        data["signed_at"] = s.signed_at.isoformat() if s.signed_at else None
    return data


def parse_skills() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not SKILLS_DIR.exists():
        return items
    for path in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        raw = path.read_text(encoding="utf-8")
        meta: dict[str, Any] = {}
        body = raw
        if raw.startswith("---"):
            parts = raw.split("---", 2)
            if len(parts) >= 3:
                meta = yaml.safe_load(parts[1]) or {}
                body = parts[2].strip()
        items.append(
            {
                "department": str(meta.get("department", path.parent.name)),
                "slug": str(meta.get("slug", path.parent.name)),
                "aliases": meta.get("aliases", []),
                "required_slots": meta.get("required_slots", []),
                "critical_slots": meta.get("critical_slots", []),
                "file": f"skills/{path.parent.name}/SKILL.md",
                "body": body,
                "is_fallback": str(meta.get("slug", path.parent.name)) == "general",
            }
        )
    return items


def mask_key(key: str) -> str:
    if not key:
        return ""
    return "••••••" if len(key) <= 6 else "•" * 12 + key[-4:]


def get_active_provider_override(db: Session, provider_id: str | None) -> dict[str, Any] | None:
    row = db.query(ProviderConfigRow).filter_by(provider_id=provider_id).first() if provider_id else None
    if row is None:
        row = db.query(ProviderConfigRow).filter_by(enabled=True).first()
    if row is None:
        return None
    return {
        "provider_id": row.provider_id,
        "base_url": row.base_url,
        "api_key": row.api_key,
        "model": row.model,
        "redact_pii": row.redact_pii,
    }
