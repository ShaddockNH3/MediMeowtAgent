from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.core.redact_bridge import redact_summary_text
from app.db import DoctorFeedbackRecord, IntakeSession, get_db
from app.security import require_doctor
from app.services.session_helpers import serialize_session

router = APIRouter(prefix="/api/doctor", tags=["doctor"])

_TRIAGE_ORDER = {"RED": 0, "YELLOW": 1, "GREEN": 2}
_VALID_FEEDBACK_CATEGORIES = {"missed_question", "wrong_triage", "hallucination", "wrong_dept", "good_draft"}


@router.get("/queue")
def doctor_queue(
    level: str | None = Query(None),
    department: str | None = Query(None),
    flagged_only: bool = Query(False),
    doctor: dict = Depends(require_doctor),
    db: Session = Depends(get_db),
):
    rows = db.query(IntakeSession).order_by(desc(IntakeSession.updated_at)).all()
    if level and level in {"RED", "YELLOW", "GREEN"}:
        rows = [r for r in rows if r.triage_level == level]
    if department and department.strip():
        rows = [r for r in rows if r.selected_department == department.strip() or r.suggested_department == department.strip()]
    if flagged_only:
        rows = [r for r in rows if r.flagged_review]
    rows.sort(key=lambda r: (_TRIAGE_ORDER.get(r.triage_level, 9), -(r.updated_at.timestamp() if r.updated_at else 0)))

    all_rows = db.query(IntakeSession).all()
    stats = {
        "pending": sum(1 for r in all_rows if r.status != "SIGNED"),
        "red_flag": sum(1 for r in all_rows if r.triage_level == "RED" and r.status != "SIGNED"),
        "flagged": sum(1 for r in all_rows if r.flagged_review and r.status != "SIGNED"),
        "signed": sum(1 for r in all_rows if r.status == "SIGNED"),
    }
    return {"stats": stats, "items": [serialize_session(r) for r in rows]}


class SignRequest(BaseModel):
    plan: str = Field(min_length=1, max_length=4000)

    @field_validator("plan")
    @classmethod
    def _plan_not_blank(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Plan 医疗建议不能为空")
        return s


@router.post("/sessions/{session_id}/sign")
def doctor_sign(session_id: str, body: SignRequest, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="记录不存在")
    if sess.status == "IN_PROGRESS" and not (sess.messages or []):
        raise HTTPException(status_code=409, detail="该会话尚无患者陈述，不可提前签署")
    sess.doctor_plan = body.plan.strip()
    sess.status = "SIGNED"
    sess.signed_by = doctor.get("name", "值班医师")
    sess.signed_at = datetime.now(timezone.utc)
    db.commit()
    return serialize_session(sess, include_detail=True)


@router.post("/sessions/{session_id}/flag")
def doctor_flag(session_id: str, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="记录不存在")
    sess.flagged_review = not sess.flagged_review
    db.commit()
    return {"flagged_review": sess.flagged_review}


class FeedbackRequest(BaseModel):
    category: str
    note: str = Field(default="", max_length=1000)


@router.post("/sessions/{session_id}/feedback")
def submit_feedback(
    session_id: str,
    body: FeedbackRequest,
    doctor: dict = Depends(require_doctor),
    db: Session = Depends(get_db),
):
    """v3 医生质控反馈闭环：记录漏问/错分/幻觉/错科/优质样本，脱敏留存反哺评测集。"""
    cat = body.category.strip()
    if cat not in _VALID_FEEDBACK_CATEGORIES:
        raise HTTPException(status_code=400, detail=f"无效反馈类别：{cat}")
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="记录不存在")
    excerpt = redact_summary_text(sess.summary or "")
    rec = DoctorFeedbackRecord(
        session_id=session_id,
        doctor_id=doctor.get("sub", ""),
        doctor_name=doctor.get("name", "值班医师"),
        category=cat,
        note=redact_summary_text(body.note.strip()),
        department=sess.selected_department,
        triage_level=sess.triage_level,
        redacted_excerpt=excerpt[:240],
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return {
        "id": rec.id,
        "session_id": rec.session_id,
        "category": rec.category,
        "note": rec.note,
        "created_at": rec.created_at.isoformat() if rec.created_at else "",
    }


@router.get("/feedback/export")
def export_feedback(limit: int = Query(100, le=500), doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    """导出脱敏后的医生反馈候选集，供离线评测迭代消费。"""
    rows = db.query(DoctorFeedbackRecord).order_by(desc(DoctorFeedbackRecord.created_at)).limit(limit).all()
    return {
        "items": [
            {
                "id": r.id,
                "session_id": r.session_id,
                "category": r.category,
                "department": r.department,
                "triage_level": r.triage_level,
                "note": r.note,
                "redacted_excerpt": r.redacted_excerpt,
                "created_at": r.created_at.isoformat() if r.created_at else "",
            }
            for r in rows
        ]
    }
