from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TMP_DIR = Path(tempfile.mkdtemp(prefix="medmind_v3_test_"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP_DIR / 'test_v3.db').as_posix()}"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.core.redact_bridge import redact_pii, redact_summary_text  # noqa: E402
from app.core.ssrf import validate_provider_url  # noqa: E402
from app.db import IntakeSession, SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from fastapi import HTTPException  # noqa: E402


def _login(client: TestClient, account: str, role: str) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"account": account, "password": "medmind123", "role": role})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_switch_department_preserves_evidences_and_resets_asked() -> None:
    with TestClient(app) as client:
        pt = _login(client, "13800000001", "patient")
        created = client.post("/api/sessions", json={"selected_department": "心内科"}, headers=pt)
        sid = created.json()["id"]

        db = SessionLocal()
        try:
            s = db.query(IntakeSession).filter_by(id=sid).first()
            s.status = "DEPARTMENT_MISMATCH"
            s.suggested_department = "耳鼻喉科"
            s.agent_state = {"evidences": [{"id": "1", "kind": "patient_text", "label": "原话", "content": "咽痛三天"}], "asked_slots": ["胸痛性质"], "zero_gain_streak": 2}
            db.commit()
        finally:
            db.close()

        sw = client.post(f"/api/sessions/{sid}/switch-department", json={"target_department": "耳鼻喉科"}, headers=pt)
        assert sw.status_code == 200
        body = sw.json()
        assert body["selected_department"] == "耳鼻喉科"
        assert body["status"] == "IN_PROGRESS"
        assert any("耳鼻喉科" in m["content"] for m in body["messages"])

        db = SessionLocal()
        try:
            s = db.query(IntakeSession).filter_by(id=sid).first()
            assert s.agent_state["asked_slots"] == []
            assert s.agent_state["zero_gain_streak"] == 0
            assert s.agent_state["switch_department_from"] == "心内科"
            assert len(s.agent_state["evidences"]) == 1
        finally:
            db.close()


def test_reopen_session_limit_and_signed_guard() -> None:
    with TestClient(app) as client:
        pt = _login(client, "13800000001", "patient")
        doc = _login(client, "D-1001", "doctor")
        sid = client.post("/api/sessions", json={"selected_department": "皮肤科"}, headers=pt).json()["id"]

        db = SessionLocal()
        try:
            s = db.query(IntakeSession).filter_by(id=sid).first()
            s.status = "COMPLETED"
            s.messages = [{"id": "m1", "role": "patient", "content": "红疹"}]
            db.commit()
        finally:
            db.close()

        assert client.post(f"/api/sessions/{sid}/reopen", headers=pt).json()["reopen_count"] == 1
        assert client.post(f"/api/sessions/{sid}/reopen", headers=pt).json()["reopen_count"] == 2
        assert client.post(f"/api/sessions/{sid}/reopen", headers=pt).status_code == 409

        assert client.post(f"/api/doctor/sessions/{sid}/sign", json={"plan": "面诊"}, headers=doc).status_code == 200
        assert client.post(f"/api/sessions/{sid}/reopen", headers=pt).status_code == 409
        assert client.post(f"/api/sessions/{sid}/switch-department", json={"target_department": "内科"}, headers=pt).status_code == 409


def test_doctor_feedback_submit_export_and_rbac() -> None:
    with TestClient(app) as client:
        pt = _login(client, "13800000001", "patient")
        doc = _login(client, "D-1001", "doctor")
        sid = client.post("/api/sessions", json={"selected_department": "呼吸内科"}, headers=pt).json()["id"]

        # 患者禁止提交或导出医生反馈
        assert client.post(f"/api/doctor/sessions/{sid}/feedback", json={"category": "good_draft"}, headers=pt).status_code == 403
        assert client.get("/api/doctor/feedback/export", headers=pt).status_code == 403

        # 非法类别返回 400
        assert client.post(f"/api/doctor/sessions/{sid}/feedback", json={"category": "invalid"}, headers=doc).status_code == 400

        fb = client.post(
            f"/api/doctor/sessions/{sid}/feedback",
            json={"category": "missed_question", "note": "漏问手机13800009999吸烟史"},
            headers=doc,
        )
        assert fb.status_code == 200
        assert "13800009999" not in fb.json()["note"]

        exp = client.get("/api/doctor/feedback/export", headers=doc)
        assert exp.status_code == 200
        assert any(item["session_id"] == sid and item["category"] == "missed_question" for item in exp.json()["items"])


def test_doctor_flag_and_queue_filters() -> None:
    with TestClient(app) as client:
        pt = _login(client, "13800000001", "patient")
        doc = _login(client, "D-1001", "doctor")
        sid = client.post("/api/sessions", json={"selected_department": "眼科"}, headers=pt).json()["id"]
        assert client.post(f"/api/doctor/sessions/{sid}/flag", headers=doc).json()["flagged_review"] is True
        q = client.get("/api/doctor/queue?flagged_only=true&department=眼科", headers=doc)
        assert q.status_code == 200
        assert any(item["id"] == sid for item in q.json()["items"])


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.1:8000/v1",
        "http://192.168.1.5/v1",
        "http://172.16.0.2/v1",
        "http://2130706433/v1",
        "http://0x7f000001/v1",
        "http://[::ffff:127.0.0.1]/v1",
        "http://metadata.google.internal/",
        "ftp://example.com/v1",
    ],
)
def test_ssrf_blocks_private_and_encoded_addresses(bad_url: str) -> None:
    with pytest.raises(HTTPException) as exc:
        validate_provider_url(bad_url)
    assert exc.value.status_code == 400


@pytest.mark.parametrize(
    "ok_url",
    [
        "http://localhost:8001/v1",
        "http://127.0.0.1:11434/v1",
        "https://open.bigmodel.cn/api/paas/v4",
        "https://api.deepseek.com/v1",
    ],
)
def test_ssrf_allows_local_loopback_and_public_https(ok_url: str) -> None:
    validate_provider_url(ok_url)


def test_redact_bridge_matches_canonical_rules() -> None:
    masked, cnt = redact_pii("我叫王小明，电话139-1234-5678，住院号88765432")
    assert "王小明" not in masked and "139-1234-5678" not in masked and "88765432" not in masked and cnt >= 3
    assert redact_summary_text("干咳三天无发热") == "干咳三天无发热"


def test_guard_config_lifecycle_and_validation() -> None:
    with TestClient(app) as client:
        doc = _login(client, "D-1001", "doctor")
        pt = _login(client, "13800000001", "patient")
        assert client.get("/api/guard/config", headers=pt).status_code == 403
        g = client.get("/api/guard/config", headers=doc)
        assert g.status_code == 200 and g.json()["mode"] in {"off", "shadow", "dept_only", "assist"}
        assert client.put("/api/guard/config", json={"mode": "bogus"}, headers=doc).status_code == 400
        upd = client.put("/api/guard/config", json={"mode": "shadow", "base_url": "http://localhost:8001/v1", "model": "test-m"}, headers=doc)
        assert upd.status_code == 200 and upd.json()["mode"] == "shadow"
        client.put("/api/guard/config", json={"mode": "off", "base_url": "http://localhost:8001/v1", "model": "ShaddockNH3/mediguard-mini-4b-grpo"}, headers=doc)
        assert client.get("/api/sessions", headers=pt).status_code == 200
        assert client.get("/api/auth/me", headers=doc).json()["role"] == "doctor"
        assert client.get("/health").json()["version"] == "3.0.0"
        assert client.get("/api/traces", headers=doc).status_code == 200
        assert client.get("/api/providers", headers=doc).status_code == 200
        assert client.get("/api/doctor/queue", headers=doc).status_code == 200
        assert client.get("/api/skills").status_code == 200
