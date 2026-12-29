from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.db import PatientProfile, get_db
from app.security import get_current_user
from app.services.session_helpers import serialize_profile

router = APIRouter(prefix="/api/profiles", tags=["profiles"])


class ProfileUpsertRequest(BaseModel):
    relation: str = Field(default="本人", max_length=20)
    label: str = Field(default="本人", max_length=60)
    sex: str = Field(default="", max_length=16)
    birth_date: str = Field(default="", max_length=16)
    height_cm: str = Field(default="", max_length=16)
    weight_kg: str = Field(default="", max_length=16)
    pregnancy_status: str = Field(default="不适用", max_length=24)
    allergy_status: str = Field(default="UNKNOWN", max_length=16)
    allergies: list[dict[str, Any]] = Field(default_factory=list)
    pmh: list[str] = Field(default_factory=list)
    medications: list[dict[str, Any]] = Field(default_factory=list)
    family_history: str = Field(default="", max_length=500)
    smoking_alcohol: str = Field(default="", max_length=120)
    is_default: bool = True


def _apply_profile_fields(p: PatientProfile, body: ProfileUpsertRequest) -> None:
    p.relation = body.relation.strip() or "本人"
    p.label = body.label.strip() or p.relation
    p.sex = body.sex.strip()
    p.birth_date = body.birth_date.strip()
    p.height_cm = str(body.height_cm).strip()
    p.weight_kg = str(body.weight_kg).strip()
    p.pregnancy_status = body.pregnancy_status.strip() or "不适用"
    p.allergy_status = body.allergy_status if body.allergy_status in {"UNKNOWN", "DENIED", "PRESENT"} else "UNKNOWN"
    p.allergies = [
        {"substance": str(a.get("substance", "")).strip(), "reaction": str(a.get("reaction", "")).strip(), "severity": str(a.get("severity", "中度")).strip()}
        for a in (body.allergies or [])
        if isinstance(a, dict) and str(a.get("substance", "")).strip()
    ]
    if p.allergy_status == "DENIED":
        p.allergies = []
    elif p.allergies and p.allergy_status == "UNKNOWN":
        p.allergy_status = "PRESENT"
    p.pmh = [str(x).strip() for x in (body.pmh or []) if str(x).strip()]
    p.medications = [
        {"name": str(m.get("name", "")).strip(), "dose_note": str(m.get("dose_note", "")).strip()}
        for m in (body.medications or [])
        if isinstance(m, dict) and str(m.get("name", "")).strip()
    ]
    p.family_history = body.family_history.strip()
    p.smoking_alcohol = body.smoking_alcohol.strip()
    p.is_default = bool(body.is_default)


@router.get("")
def list_profiles(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(PatientProfile).filter_by(user_id=user["sub"]).order_by(desc(PatientProfile.is_default), desc(PatientProfile.updated_at)).all()
    return {"items": [serialize_profile(r) for r in rows]}


@router.post("")
def create_profile(body: ProfileUpsertRequest, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    if body.is_default:
        db.query(PatientProfile).filter_by(user_id=user["sub"]).update({"is_default": False})
    p = PatientProfile(user_id=user["sub"])
    _apply_profile_fields(p, body)
    db.add(p)
    db.commit()
    db.refresh(p)
    return serialize_profile(p)


@router.put("/{profile_id}")
def update_profile(profile_id: str, body: ProfileUpsertRequest, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    p = db.query(PatientProfile).filter_by(id=profile_id, user_id=user["sub"]).first()
    if not p:
        raise HTTPException(status_code=404, detail="健康档案不存在")
    if body.is_default:
        db.query(PatientProfile).filter_by(user_id=user["sub"]).update({"is_default": False})
    _apply_profile_fields(p, body)
    db.commit()
    db.refresh(p)
    return serialize_profile(p)


@router.delete("/{profile_id}")
def delete_profile(profile_id: str, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    p = db.query(PatientProfile).filter_by(id=profile_id, user_id=user["sub"]).first()
    if not p:
        raise HTTPException(status_code=404, detail="健康档案不存在")
    db.delete(p)
    db.commit()
    return {"ok": True, "id": profile_id}
