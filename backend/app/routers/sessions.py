from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.config import MAX_UPLOAD_BYTES, UPLOAD_DIR
from app.core.redact_bridge import redact_summary_text
from app.db import (
    AttachmentRecord,
    GuardConfigRow,
    IntakeSession,
    PatientProfile,
    SessionLocal,
    TraceRecord,
    get_db,
)
from app.security import get_current_user
from app.services.session_helpers import get_active_provider_override, serialize_profile, serialize_session

router = APIRouter(tags=["sessions"])


def _get_grpc_client(request: Request):
    return request.app.state.grpc_client


class CreateSessionRequest(BaseModel):
    selected_department: str = "皮肤科"


class SwitchDepartmentRequest(BaseModel):
    target_department: str = Field(min_length=1, max_length=40)


class SendMessageRequest(BaseModel):
    text: str = Field(default="", max_length=4000)
    questionnaire: dict[str, Any] = Field(default_factory=dict)
    vitals: dict[str, Any] = Field(default_factory=dict)
    visit_type: str = Field(default="INITIAL")
    prior_meds: str = Field(default="", max_length=500)
    prior_exams: str = Field(default="", max_length=500)
    ice_concern: str = Field(default="", max_length=300)
    profile_id: str | None = None
    force_complete: bool = False
    attachment_ids: list[str] = Field(default_factory=list)
    selected_department: str | None = None
    provider_id: str | None = None


@router.get("/api/sessions")
def list_my_sessions(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = db.query(IntakeSession).filter_by(patient_id=user["sub"]).order_by(desc(IntakeSession.updated_at)).all()
    return {"items": [serialize_session(r) for r in rows]}


@router.post("/api/sessions")
def create_session(body: CreateSessionRequest, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    code = f"YM-{uuid.uuid4().hex[:4].upper()}"
    sess = IntakeSession(
        code=code, patient_id=user["sub"], patient_label=user.get("name", "患者（脱敏）"),
        selected_department=body.selected_department, status="IN_PROGRESS", triage_level="GREEN",
        summary=f"{body.selected_department} · 待描述症状",
    )
    db.add(sess)
    db.commit()
    db.refresh(sess)
    return serialize_session(sess, include_detail=True)


@router.get("/api/sessions/{session_id}")
def get_session(session_id: str, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="会话不存在")
    if user.get("role") != "doctor" and sess.patient_id != user["sub"]:
        raise HTTPException(status_code=403, detail="无权查看该会话")
    atts = db.query(AttachmentRecord).filter_by(session_id=session_id).all()
    data = serialize_session(sess, include_detail=True)
    data["attachments"] = [{"id": a.id, "ev_id": a.ev_id, "filename": a.filename, "kind": a.kind, "url": f"/api/attachments/{a.id}"} for a in atts]
    return data


@router.delete("/api/sessions/{session_id}")
def delete_session(session_id: str, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="会话不存在")
    if sess.patient_id != user["sub"]:
        raise HTTPException(status_code=403, detail="无权删除该会话")
    if sess.status == "SIGNED":
        raise HTTPException(status_code=409, detail="医生已签署的记录不可删除")
    for a in db.query(AttachmentRecord).filter_by(session_id=session_id).all():
        p = Path(a.file_path)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
        db.delete(a)
    db.query(TraceRecord).filter_by(session_id=session_id).delete()
    db.delete(sess)
    db.commit()
    return {"ok": True, "id": session_id}


@router.post("/api/sessions/{session_id}/switch-department")
def switch_department(
    session_id: str,
    body: SwitchDepartmentRequest,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """v3 错科一键转科续聊：保留全部证据/档案/体征/原话，重置旧科室已问槽位。"""
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess or sess.patient_id != user["sub"]:
        raise HTTPException(status_code=404, detail="会话不存在")
    if sess.status == "SIGNED":
        raise HTTPException(status_code=409, detail="医生已签署的记录不可转科")
    target = body.target_department.strip()
    if not target:
        raise HTTPException(status_code=400, detail="请指定目标科室")
    old_dept = sess.selected_department
    state = dict(sess.agent_state or {})
    state["switch_department_from"] = old_dept
    state["asked_slots"] = []
    state["zero_gain_streak"] = 0
    sess.agent_state = state
    sess.selected_department = target
    sess.suggested_department = target
    sess.status = "IN_PROGRESS"
    msgs = list(sess.messages or [])
    msgs.append(
        {
            "id": f"m_{uuid.uuid4().hex[:8]}",
            "role": "assistant",
            "content": f"已为您从「{old_dept}」切换至「{target}」，此前填写的档案、体征与描述均已保留。您可以继续补充症状或直接发送「继续预问诊」。",
            "followup_questions": [],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    sess.messages = msgs
    db.commit()
    db.refresh(sess)
    return serialize_session(sess, include_detail=True)


@router.post("/api/sessions/{session_id}/reopen")
def reopen_session(session_id: str, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    """v3 完成后受控追加补充（最多 2 次 Re-open）。"""
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess or sess.patient_id != user["sub"]:
        raise HTTPException(status_code=404, detail="会话不存在")
    if sess.status == "SIGNED":
        raise HTTPException(status_code=409, detail="医生已签署的记录不可重新打开")
    state = dict(sess.agent_state or {})
    reopen_count = int(state.get("reopen_count") or 0)
    if reopen_count >= 2:
        raise HTTPException(status_code=409, detail="已达到最多 2 次补充上限，如有新变化请现场告知医生")
    state["reopen_count"] = reopen_count + 1
    state["reopen_turn"] = True
    state["zero_gain_streak"] = 0
    sess.agent_state = state
    sess.status = "NEED_FOLLOWUP"
    db.commit()
    db.refresh(sess)
    return serialize_session(sess, include_detail=True)


@router.post("/api/sessions/{session_id}/attachments")
async def upload_attachment(
    session_id: str,
    file: UploadFile = File(...),
    kind: str = Form("skin_photo"),
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess or sess.patient_id != user["sub"]:
        raise HTTPException(status_code=404, detail="会话不存在")
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="图片大小超过 10MB 限制")
    norm_kind = kind if kind in {"skin_photo", "lab_report"} else "skin_photo"
    prefix = "单" if norm_kind == "lab_report" else "图"
    ev_id = f"{prefix}{db.query(AttachmentRecord).filter_by(session_id=session_id, kind=norm_kind).count() + 1}"
    ext = Path(file.filename or "upload.jpg").suffix.lower() or ".jpg"
    att_id = str(uuid.uuid4())
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dst = UPLOAD_DIR / f"{att_id}{ext}"
    dst.write_bytes(content)
    rec = AttachmentRecord(
        id=att_id, session_id=session_id, ev_id=ev_id, filename=file.filename or f"upload{ext}",
        kind=norm_kind, mime_type=file.content_type or "image/jpeg", file_path=str(dst), size_bytes=len(content),
    )
    db.add(rec)
    db.commit()
    return {"id": rec.id, "ev_id": rec.ev_id, "filename": rec.filename, "kind": rec.kind, "url": f"/api/attachments/{rec.id}"}


@router.get("/api/attachments/{attachment_id}")
def serve_attachment(attachment_id: str, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    rec = db.query(AttachmentRecord).filter_by(id=attachment_id).first()
    if not rec or not Path(rec.file_path).exists():
        raise HTTPException(status_code=404, detail="附件不存在")
    sess = db.query(IntakeSession).filter_by(id=rec.session_id).first()
    if user.get("role") != "doctor" and (not sess or sess.patient_id != user["sub"]):
        raise HTTPException(status_code=403, detail="无权访问该附件")
    return FileResponse(rec.file_path, media_type=rec.mime_type)


@router.post("/api/sessions/{session_id}/messages")
def send_message_sse(
    session_id: str,
    body: SendMessageRequest,
    request: Request,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess or sess.patient_id != user["sub"]:
        raise HTTPException(status_code=404, detail="会话不存在")
    if body.selected_department:
        sess.selected_department = body.selected_department

    clean_q: dict[str, str] = {}
    for k, v in (body.questionnaire or {}).items():
        ks = str(k).strip()
        vs = "、".join(str(x).strip() for x in v if str(x).strip()) if isinstance(v, list) else str(v).strip()
        if ks and vs:
            clean_q[ks] = vs

    clean_vitals: dict[str, Any] = {}
    for k in ("temperature_c", "systolic_bp", "diastolic_bp", "heart_rate", "spo2", "respiratory_rate", "glucose_mmol", "weight_kg", "measured_at"):
        val = (body.vitals or {}).get(k)
        if val is not None and str(val).strip() != "":
            clean_vitals[k] = str(val).strip() if k == "measured_at" else val

    prior_state = dict(sess.agent_state or {})
    profile_snapshot = dict(prior_state.get("profile_snapshot") or {})
    if body.profile_id:
        pr = db.query(PatientProfile).filter_by(id=body.profile_id, user_id=user["sub"]).first()
        if pr:
            profile_snapshot = serialize_profile(pr)
    elif not profile_snapshot:
        pr = db.query(PatientProfile).filter_by(user_id=user["sub"]).order_by(desc(PatientProfile.is_default), desc(PatientProfile.updated_at)).first()
        if pr:
            profile_snapshot = serialize_profile(pr)

    user_text = body.text.strip()
    if not user_text and not clean_q and not clean_vitals and not body.attachment_ids and not body.force_complete:
        raise HTTPException(status_code=400, detail="请至少选择一项问卷、填写自测体征或输入症状描述")

    att_payloads = []
    if body.attachment_ids:
        for r in db.query(AttachmentRecord).filter(AttachmentRecord.session_id == session_id, AttachmentRecord.id.in_(body.attachment_ids)).all():
            if Path(r.file_path).exists():
                att_payloads.append({"ev_id": r.ev_id, "filename": r.filename, "kind": r.kind, "mime_type": r.mime_type, "content": Path(r.file_path).read_bytes()})

    prov_override = get_active_provider_override(db, body.provider_id)
    req_id = getattr(request.state, "request_id", f"req_{uuid.uuid4().hex[:8]}")

    display_text = user_text
    if (clean_q or clean_vitals) and not user_text:
        segs = []
        if clean_q:
            segs.append("；".join(f"{k}：{v}" for k, v in clean_q.items()))
        if clean_vitals:
            v_labels = {"temperature_c": ("体温", "℃"), "systolic_bp": ("收缩压", "mmHg"), "diastolic_bp": ("舒张压", "mmHg"), "heart_rate": ("心率", "次/分"), "spo2": ("血氧", "%"), "respiratory_rate": ("呼吸频率", "次/分"), "glucose_mmol": ("血糖", "mmol/L"), "weight_kg": ("当次体重", "kg")}
            v_parts = [f"{v_labels[k][0]} {clean_vitals[k]}{v_labels[k][1]}" for k in v_labels if k in clean_vitals]
            if v_parts:
                segs.append("自测体征：" + "、".join(v_parts))
        display_text = "已提交当次预填资料：" + " | ".join(segs)
    elif body.force_complete and not user_text:
        display_text = "跳过后续追问，直接生成准备清单"

    safe_display = redact_summary_text(display_text)
    msgs = list(sess.messages or [])
    msgs.append({"id": f"m_{uuid.uuid4().hex[:8]}", "role": "patient", "content": safe_display, "questionnaire": clean_q or None, "vitals": clean_vitals or None, "attachment_ids": body.attachment_ids, "created_at": datetime.now(timezone.utc).isoformat()})
    sess.messages = msgs
    if len(msgs) == 1:
        summary_src = user_text or ("；".join(f"{k}：{v}" for k, v in list(clean_q.items())[:3])) or f"{sess.selected_department} · 已上传资料"
        sess.summary = redact_summary_text(re.sub(r"\s+", " ", summary_src))[:60]
    db.commit()

    if clean_q:
        prior_state["questionnaire"] = clean_q
    if clean_vitals:
        prior_state["vitals"] = clean_vitals
    if profile_snapshot:
        prior_state["profile_snapshot"] = profile_snapshot
    if body.visit_type and body.visit_type.upper() in {"INITIAL", "FOLLOWUP"}:
        prior_state["visit_type"] = body.visit_type.upper()
    if body.prior_meds.strip():
        prior_state["prior_meds"] = body.prior_meds.strip()
    if body.prior_exams.strip():
        prior_state["prior_exams"] = body.prior_exams.strip()
    if body.ice_concern.strip():
        prior_state["ice_concern"] = body.ice_concern.strip()
    if body.force_complete:
        prior_state["force_complete"] = True

    guard_row = db.query(GuardConfigRow).filter_by(id="default").first()
    if guard_row and guard_row.mode in {"shadow", "dept_only", "assist"}:
        prior_state["_guard_config"] = {
            "mode": guard_row.mode, "base_url": guard_row.base_url, "api_key": guard_row.api_key or "EMPTY",
            "model": guard_row.model, "timeout_s": float(guard_row.timeout_s or 5.0),
            "max_tokens": int(guard_row.max_tokens or 256), "disable_thinking": bool(guard_row.disable_thinking), "redact_pii": bool(guard_row.redact_pii),
        }
    elif guard_row and guard_row.mode == "off":
        prior_state["_guard_config"] = {"mode": "off"}

    reopen_flag = bool(prior_state.pop("reopen_turn", False))
    switch_from = str(prior_state.pop("switch_department_from", "") or "")
    cur_round, dept = sess.followup_round, sess.selected_department
    grpc_client = _get_grpc_client(request)

    def event_stream():
        trace_steps: list[dict[str, Any]] = []
        total_ms = 0
        try:
            for evt in grpc_client.stream_intake(
                request_id=req_id, session_id=session_id, selected_department=dept,
                patient_text=user_text, attachments=att_payloads, prior_state=prior_state,
                followup_round=cur_round, max_followup_rounds=0, reopen_turn=reopen_flag,
                switch_department_from=switch_from, provider_override=prov_override,
            ):
                if evt["event_type"] == "trace":
                    trace_steps.append(evt["payload"])
                    total_ms += int(evt.get("elapsed_ms", 0))
                    yield f"event: trace\ndata: {json.dumps(evt['payload'], ensure_ascii=False)}\n\n"
                elif evt["event_type"] == "result":
                    payload = evt["payload"]
                    result, new_state = payload["result"], payload["state"]
                    wdb = SessionLocal()
                    try:
                        ws = wdb.query(IntakeSession).filter_by(id=session_id).first()
                        if ws:
                            # 保留 reopen_count 等后端会话元数据
                            if "reopen_count" in prior_state:
                                new_state["reopen_count"] = prior_state["reopen_count"]
                            ws.agent_state = new_state
                            ws.latest_result = result
                            ws.status = result.get("status", "COMPLETED")
                            ws.triage_level = result.get("triage_level", "GREEN")
                            ws.suggested_department = result.get("suggested_department", ws.selected_department)
                            ws.followup_round = int(result.get("followup_round", ws.followup_round))
                            ws.flagged_review = bool(result.get("needs_manual_review", False))
                            wmsgs = list(ws.messages or [])
                            wmsgs.append({"id": f"m_{uuid.uuid4().hex[:8]}", "role": "assistant", "content": result.get("assistant_message", ""), "followup_questions": result.get("followup_questions", []), "created_at": datetime.now(timezone.utc).isoformat()})
                            ws.messages = wmsgs
                            wdb.add(TraceRecord(request_id=req_id, session_id=session_id, status=ws.status, triage_level=ws.triage_level, provider_used=result.get("provider_used", ""), model_used=result.get("model_used", ""), total_ms=total_ms, steps=trace_steps or result.get("trace", [])))
                            wdb.commit()
                    finally:
                        wdb.close()
                    yield f"event: result\ndata: {json.dumps(result, ensure_ascii=False)}\n\n"
                elif evt["event_type"] == "error":
                    yield f"event: error\ndata: {json.dumps(evt['payload'], ensure_ascii=False)}\n\n"
        except Exception as exc:  # noqa: BLE001
            fallback = {"status": "DEGRADED_FALLBACK", "triage_level": "GREEN", "assistant_message": f"AI 服务暂不可用（{type(exc).__name__}），原始描述已保存供医生人工查看。", "error_note": str(exc)[:180]}
            yield f"event: result\ndata: {json.dumps(fallback, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")
