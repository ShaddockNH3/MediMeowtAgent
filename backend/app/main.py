from __future__ import annotations

import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session

from app.config import CORS_ORIGINS, UPLOAD_DIR
from app.core.redact_bridge import redact_summary_text
from app.db import Base, GuardConfigRow, IntakeSession, PatientProfile, ProviderConfigRow, SessionLocal, User, engine, get_db
from app.grpc_client import AIGrpcClient
from app.questionnaires import get_questionnaire_schema
from app.routers import auth, doctor, profiles, sessions, settings
from app.security import hash_password
from app.services.session_helpers import parse_skills

grpc_client = AIGrpcClient()


def _seed_defaults() -> None:
    Base.metadata.create_all(bind=engine)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    db = SessionLocal()
    try:
        if not db.query(User).filter_by(account="D-1001").first():
            db.add(User(account="D-1001", display_name="值班医师", role="doctor", department="皮肤科", password_hash=hash_password("medmind123")))
        demo_patient = db.query(User).filter_by(account="13800000001").first()
        if not demo_patient:
            demo_patient = User(account="13800000001", display_name="林女士（演示）", role="patient", password_hash=hash_password("medmind123"))
            db.add(demo_patient)
            db.flush()
        if not db.query(PatientProfile).filter_by(user_id=demo_patient.id).first():
            db.add(
                PatientProfile(
                    user_id=demo_patient.id, relation="本人", label="本人", sex="女", birth_date="1997-04-12",
                    height_cm="163", weight_kg="52", pregnancy_status="无妊娠/哺乳", allergy_status="PRESENT",
                    allergies=[{"substance": "青霉素", "reaction": "全身皮疹", "severity": "中度"}],
                    pmh=["过敏性鼻炎"], medications=[{"name": "氯雷他定片", "dose_note": "季节性按需"}],
                    family_history="否认直系亲属高血压、糖尿病史", smoking_alcohol="不吸烟，偶饮酒", is_default=True,
                )
            )
        defaults = [
            ("glm", "智谱 GLM", "https://open.bigmodel.cn/api/paas/v4", "glm-4v-flash", True, True, "默认主模型（视觉 + 文本），留空密钥回落环境变量。"),
            ("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat", False, True, "备用文本路由，主模型异常时自动切换。"),
            ("ollama", "本地 Ollama", "http://localhost:11434/v1", "qwen2.5:7b", False, False, "本地离线兜底服务。"),
            ("vllm", "本地 vLLM", "http://localhost:8001/v1", "ShaddockNH3/mediguard-mini-4b-grpo", False, False, "预留用于 MediGuard-Mini 前置分诊守卫。"),
            ("custom", "自定义 OpenAI 兼容", "https://api.example.com/v1", "custom-model", False, True, "任意兼容 Chat Completions 接口的服务商。"),
        ]
        for pid, name, base, model, en, rd, note in defaults:
            if not db.query(ProviderConfigRow).filter_by(provider_id=pid).first():
                db.add(ProviderConfigRow(provider_id=pid, name=name, base_url=base, api_key="", model=model, enabled=en, redact_pii=rd, note=note))
        if not db.query(GuardConfigRow).filter_by(id="default").first():
            db.add(GuardConfigRow(id="default", mode="off", base_url="http://localhost:8001/v1", api_key="", model="ShaddockNH3/mediguard-mini-4b-grpo", timeout_s=5.0, max_tokens=256, disable_thinking=True, redact_pii=False))

        for sess in db.query(IntakeSession).all():
            changed = False
            if sess.summary:
                redacted_sum = redact_summary_text(sess.summary)
                if redacted_sum != sess.summary:
                    sess.summary = redacted_sum
                    changed = True
            msgs = sess.messages or []
            if msgs:
                new_msgs, msg_changed = [], False
                for m in msgs:
                    if isinstance(m, dict) and m.get("role") == "patient" and isinstance(m.get("content"), str):
                        rc = redact_summary_text(m["content"])
                        if rc != m["content"]:
                            m = {**m, "content": rc}
                            msg_changed = True
                    new_msgs.append(m)
                if msg_changed:
                    sess.messages = new_msgs
                    changed = True
            if changed:
                db.add(sess)
        db.commit()
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.grpc_client = grpc_client
    _seed_defaults()
    try:
        yield
    finally:
        grpc_client.close()


app = FastAPI(title="MedMind API", version="3.0.0", lifespan=lifespan)
app.state.grpc_client = grpc_client
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def add_request_id(request: Request, call_next):
    rid = request.headers.get("X-Request-Id") or f"req_{uuid.uuid4().hex[:10]}"
    request.state.request_id = rid
    resp = await call_next(request)
    resp.headers["X-Request-Id"] = rid
    return resp


@app.get("/health")
def health():
    return {"ok": True, "version": "3.0.0"}


@app.get("/health/ready")
def health_ready(db: Session = Depends(get_db)):
    db_ok = True
    try:
        db.query(User).limit(1).all()
    except Exception:  # noqa: BLE001
        db_ok = False
    ai = grpc_client.health()
    return {"ok": db_ok and ai.get("ok", False), "db": db_ok, "ai_service": ai}


@app.get("/api/skills")
def list_skills():
    return {"items": parse_skills()}


@app.get("/api/intake/questionnaires")
def list_questionnaires():
    return get_questionnaire_schema()


app.include_router(auth.router)
app.include_router(profiles.router)
app.include_router(sessions.router)
app.include_router(doctor.router)
app.include_router(settings.router)
