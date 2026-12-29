from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from app.config import DATABASE_URL


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_sqlite_dir(url: str) -> None:
    if url.startswith("sqlite:///"):
        path = Path(url.replace("sqlite:///", "", 1))
        path.parent.mkdir(parents=True, exist_ok=True)


_ensure_sqlite_dir(DATABASE_URL)

_connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=_connect_args, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    account: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(80))
    role: Mapped[str] = mapped_column(String(20), default="patient")  # "patient" | "doctor"
    department: Mapped[str] = mapped_column(String(40), default="")
    password_hash: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class PatientProfile(Base):
    __tablename__ = "patient_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    relation: Mapped[str] = mapped_column(String(20), default="本人")  # 本人 | 儿童 | 家属
    label: Mapped[str] = mapped_column(String(60), default="本人")
    sex: Mapped[str] = mapped_column(String(16), default="")  # 男 | 女 | 其他
    birth_date: Mapped[str] = mapped_column(String(16), default="")  # YYYY-MM-DD 或 YYYY
    height_cm: Mapped[str] = mapped_column(String(16), default="")
    weight_kg: Mapped[str] = mapped_column(String(16), default="")
    pregnancy_status: Mapped[str] = mapped_column(String(24), default="不适用")  # 不适用 | 无妊娠/哺乳 | 妊娠期 | 哺乳期 | 不确定
    allergy_status: Mapped[str] = mapped_column(String(16), default="UNKNOWN")  # UNKNOWN | DENIED | PRESENT
    allergies: Mapped[list] = mapped_column(JSON, default=list)  # [{substance, reaction, severity}]
    pmh: Mapped[list] = mapped_column(JSON, default=list)  # 既往慢病/手术外伤
    medications: Mapped[list] = mapped_column(JSON, default=list)  # [{name, dose_note}]
    family_history: Mapped[str] = mapped_column(Text, default="")
    smoking_alcohol: Mapped[str] = mapped_column(String(120), default="")
    is_default: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class IntakeSession(Base):
    __tablename__ = "intake_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    code: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    patient_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), index=True)
    patient_label: Mapped[str] = mapped_column(String(60), default="患者（脱敏）")
    selected_department: Mapped[str] = mapped_column(String(40), default="皮肤科")
    suggested_department: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(32), default="IN_PROGRESS")
    triage_level: Mapped[str] = mapped_column(String(16), default="GREEN")
    summary: Mapped[str] = mapped_column(String(240), default="新建预问诊会话")
    followup_round: Mapped[int] = mapped_column(Integer, default=0)
    messages: Mapped[list] = mapped_column(JSON, default=list)
    agent_state: Mapped[dict] = mapped_column(JSON, default=dict)
    latest_result: Mapped[dict] = mapped_column(JSON, default=dict)
    doctor_plan: Mapped[str] = mapped_column(Text, default="")
    signed_by: Mapped[str] = mapped_column(String(80), default="")
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    flagged_review: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class AttachmentRecord(Base):
    __tablename__ = "attachments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("intake_sessions.id"), index=True)
    ev_id: Mapped[str] = mapped_column(String(20))
    filename: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(32), default="skin_photo")
    mime_type: Mapped[str] = mapped_column(String(64), default="image/jpeg")
    file_path: Mapped[str] = mapped_column(String(500))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class ProviderConfigRow(Base):
    __tablename__ = "provider_configs"

    provider_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    base_url: Mapped[str] = mapped_column(String(255))
    api_key: Mapped[str] = mapped_column(String(255), default="")
    model: Mapped[str] = mapped_column(String(100))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    redact_pii: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class GuardConfigRow(Base):
    """L2 前置安全守卫（MediGuard-Mini）热配置（无需重启 ai-service 即可切换模式）。"""

    __tablename__ = "guard_configs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default="default")
    mode: Mapped[str] = mapped_column(String(20), default="off")  # off | shadow | dept_only | assist
    base_url: Mapped[str] = mapped_column(String(255), default="http://localhost:8001/v1")
    api_key: Mapped[str] = mapped_column(String(255), default="")
    model: Mapped[str] = mapped_column(String(100), default="ShaddockNH3/mediguard-mini-4b-grpo")
    timeout_s: Mapped[float] = mapped_column(Float, default=5.0)
    max_tokens: Mapped[int] = mapped_column(Integer, default=256)
    disable_thinking: Mapped[bool] = mapped_column(Boolean, default=True)
    redact_pii: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class TraceRecord(Base):
    __tablename__ = "trace_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    request_id: Mapped[str] = mapped_column(String(64), index=True)
    session_id: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(32))
    triage_level: Mapped[str] = mapped_column(String(16))
    provider_used: Mapped[str] = mapped_column(String(40), default="")
    model_used: Mapped[str] = mapped_column(String(80), default="")
    total_ms: Mapped[int] = mapped_column(Integer, default=0)
    steps: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class DoctorFeedbackRecord(Base):
    """医生端质控标注反馈记录（用于脱敏回流反哺评测集与自我迭代）。"""

    __tablename__ = "doctor_feedbacks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("intake_sessions.id"), index=True)
    doctor_id: Mapped[str] = mapped_column(String(36), default="")
    doctor_name: Mapped[str] = mapped_column(String(80), default="")
    category: Mapped[str] = mapped_column(String(40), index=True)  # missed_question | wrong_triage | hallucination | wrong_dept | good_draft
    note: Mapped[str] = mapped_column(Text, default="")
    department: Mapped[str] = mapped_column(String(40), default="")
    triage_level: Mapped[str] = mapped_column(String(16), default="GREEN")
    redacted_excerpt: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
