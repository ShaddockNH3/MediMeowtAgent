from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.core.ssrf import validate_provider_url
from app.db import GuardConfigRow, ProviderConfigRow, TraceRecord, get_db
from app.security import require_doctor
from app.services.session_helpers import mask_key

router = APIRouter(tags=["settings"])

_VALID_GUARD_MODES = {"off", "shadow", "dept_only", "assist"}


@router.get("/api/providers")
def list_providers(doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    rows = db.query(ProviderConfigRow).all()
    return {
        "items": [
            {
                "provider_id": r.provider_id, "name": r.name, "base_url": r.base_url,
                "api_key_masked": mask_key(r.api_key), "has_key": bool(r.api_key),
                "model": r.model, "enabled": r.enabled, "redact_pii": r.redact_pii, "note": r.note,
            }
            for r in rows
        ]
    }


class UpdateProviderRequest(BaseModel):
    base_url: str
    api_key: str | None = None
    model: str
    enabled: bool = False
    redact_pii: bool = True


@router.put("/api/providers/{provider_id}")
def update_provider(provider_id: str, body: UpdateProviderRequest, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    validate_provider_url(body.base_url)
    row = db.query(ProviderConfigRow).filter_by(provider_id=provider_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="服务商不存在")
    row.base_url = body.base_url.strip()
    if body.api_key is not None and body.api_key != "" and not body.api_key.startswith("•"):
        row.api_key = body.api_key.strip()
    row.model = body.model.strip()
    row.enabled = body.enabled
    row.redact_pii = body.redact_pii
    db.commit()
    return {"ok": True, "provider_id": provider_id}


class TestProviderBody(BaseModel):
    provider_id: str
    base_url: str
    api_key: str = ""
    model: str
    redact_pii: bool = True


@router.post("/api/providers/test")
def test_provider(body: TestProviderBody, request: Request, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    validate_provider_url(body.base_url)
    key = body.api_key.strip()
    if not key or key.startswith("•"):
        row = db.query(ProviderConfigRow).filter_by(provider_id=body.provider_id).first()
        key = row.api_key if row else ""
    return request.app.state.grpc_client.test_provider(
        {"provider_id": body.provider_id, "base_url": body.base_url, "api_key": key, "model": body.model, "redact_pii": body.redact_pii}
    )


@router.get("/api/guard/config")
def get_guard_config(doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    row = db.query(GuardConfigRow).filter_by(id="default").first()
    if not row:
        return {"mode": "off", "base_url": "http://localhost:8001/v1", "api_key_masked": "", "has_key": False, "model": "ShaddockNH3/mediguard-mini-4b-grpo", "timeout_s": 5.0, "max_tokens": 256, "disable_thinking": True, "redact_pii": False}
    return {
        "mode": row.mode if row.mode in _VALID_GUARD_MODES else "off",
        "base_url": row.base_url, "api_key_masked": mask_key(row.api_key), "has_key": bool(row.api_key),
        "model": row.model, "timeout_s": float(row.timeout_s), "max_tokens": int(row.max_tokens),
        "disable_thinking": bool(row.disable_thinking), "redact_pii": bool(row.redact_pii),
    }


class UpdateGuardConfigRequest(BaseModel):
    mode: str = "off"
    base_url: str = "http://localhost:8001/v1"
    api_key: str | None = None
    model: str = "ShaddockNH3/mediguard-mini-4b-grpo"
    timeout_s: float = Field(default=5.0, ge=0.5, le=30.0)
    max_tokens: int = Field(default=256, ge=64, le=1024)
    disable_thinking: bool = True
    redact_pii: bool = False


@router.put("/api/guard/config")
def update_guard_config(body: UpdateGuardConfigRequest, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    if body.mode not in _VALID_GUARD_MODES:
        raise HTTPException(status_code=400, detail="无效的守卫运行模式")
    validate_provider_url(body.base_url)
    row = db.query(GuardConfigRow).filter_by(id="default").first()
    if not row:
        row = GuardConfigRow(id="default")
        db.add(row)
    row.mode = body.mode
    row.base_url = body.base_url.strip()
    if body.api_key is not None and not body.api_key.startswith("•"):
        row.api_key = body.api_key.strip()
    row.model = body.model.strip() or "ShaddockNH3/mediguard-mini-4b-grpo"
    row.timeout_s = float(body.timeout_s)
    row.max_tokens = int(body.max_tokens)
    row.disable_thinking = bool(body.disable_thinking)
    row.redact_pii = bool(body.redact_pii)
    db.commit()
    return {"ok": True, "mode": row.mode, "model": row.model}


class TestGuardRequest(BaseModel):
    base_url: str = "http://localhost:8001/v1"
    api_key: str = ""
    model: str = "ShaddockNH3/mediguard-mini-4b-grpo"
    redact_pii: bool = False


@router.post("/api/guard/test")
def test_guard_contract(body: TestGuardRequest, request: Request, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    validate_provider_url(body.base_url)
    key = body.api_key.strip()
    if not key or key.startswith("•"):
        row = db.query(GuardConfigRow).filter_by(id="default").first()
        key = row.api_key if row else ""
    return request.app.state.grpc_client.test_provider(
        {"provider_id": "guard", "base_url": body.base_url, "api_key": key or "EMPTY", "model": body.model.strip() or "ShaddockNH3/mediguard-mini-4b-grpo", "redact_pii": body.redact_pii}
    )


@router.get("/api/traces")
def list_traces(limit: int = Query(20, le=100), doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    rows = db.query(TraceRecord).order_by(desc(TraceRecord.created_at)).limit(limit).all()
    return {
        "items": [
            {
                "id": r.id, "request_id": r.request_id, "session_id": r.session_id,
                "status": r.status, "triage_level": r.triage_level, "provider_used": r.provider_used,
                "model_used": r.model_used, "total_ms": r.total_ms, "steps": r.steps or [],
                "created_at": r.created_at.isoformat() if r.created_at else "",
            }
            for r in rows
        ]
    }
