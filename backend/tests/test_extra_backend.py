from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path

_TMP_DIR = Path(tempfile.mkdtemp(prefix="medmind_extra_be_"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP_DIR / 'extra.db').as_posix()}"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.services.session_helpers import calc_age_info, calc_bmi, mask_key  # noqa: E402


def test_age_and_bmi_helpers() -> None:
    yrs, months, label = calc_age_info("2026-10-01")
    assert yrs == 0 and months is not None and "个月" in label
    yrs2, _, label2 = calc_age_info("1995-01-01")
    assert yrs2 is not None and yrs2 >= 30 and "岁" in label2
    assert calc_age_info("") == (None, None, "")
    assert calc_bmi("170", "68") == 23.5
    assert calc_bmi("0", "60") is None
    assert calc_bmi("bad", "60") is None


def test_mask_key_helper() -> None:
    assert mask_key("") == ""
    assert mask_key("12345") == "••••••"
    assert mask_key("sk-1234567890abcd").endswith("abcd")


def test_cross_user_session_and_profile_isolation() -> None:
    with TestClient(app) as client:
        acct1 = f"198{uuid.uuid4().hex[:8]}"
        acct2 = f"197{uuid.uuid4().hex[:8]}"
        t1 = client.post("/api/auth/register", json={"account": acct1, "password": "password123"}).json()["token"]
        t2 = client.post("/api/auth/register", json={"account": acct2, "password": "password123"}).json()["token"]
        h1 = {"Authorization": f"Bearer {t1}"}
        h2 = {"Authorization": f"Bearer {t2}"}

        sid = client.post("/api/sessions", json={"selected_department": "皮肤科"}, headers=h1).json()["id"]
        assert client.get(f"/api/sessions/{sid}", headers=h2).status_code == 403
        assert client.delete(f"/api/sessions/{sid}", headers=h2).status_code == 403
        assert client.post(f"/api/sessions/{sid}/switch-department", json={"target_department": "内科"}, headers=h2).status_code == 404
        assert client.post(f"/api/sessions/{sid}/reopen", headers=h2).status_code == 404

        pid = client.post("/api/profiles", json={"label": "私密档案", "sex": "女", "birth_date": "1998-01-01"}, headers=h1).json()["id"]
        assert client.put(f"/api/profiles/{pid}", json={"label": "越权修改"}, headers=h2).status_code == 404
        assert client.delete(f"/api/profiles/{pid}", headers=h2).status_code == 404


def test_send_message_rejects_empty_payload() -> None:
    with TestClient(app) as client:
        acct = f"196{uuid.uuid4().hex[:8]}"
        t = client.post("/api/auth/register", json={"account": acct, "password": "password123"}).json()["token"]
        h = {"Authorization": f"Bearer {t}"}
        sid = client.post("/api/sessions", json={"selected_department": "皮肤科"}, headers=h).json()["id"]
        r = client.post(f"/api/sessions/{sid}/messages", json={}, headers=h)
        assert r.status_code == 400


def test_register_duplicate_and_bad_login() -> None:
    with TestClient(app) as client:
        acct = f"195{uuid.uuid4().hex[:8]}"
        assert client.post("/api/auth/register", json={"account": acct, "password": "password123"}).status_code == 200
        assert client.post("/api/auth/register", json={"account": acct, "password": "password123"}).status_code == 409
        assert client.post("/api/auth/login", json={"account": acct, "password": "wrong"}).status_code == 401


@pytest.mark.parametrize("bad_plan", ["", "   ", "\n\t"])
def test_sign_rejects_blank_plan(bad_plan: str) -> None:
    with TestClient(app) as client:
        doc = client.post("/api/auth/login", json={"account": "D-1001", "password": "medmind123", "role": "doctor"}).json()["token"]
        pt = client.post("/api/auth/login", json={"account": "13800000001", "password": "medmind123", "role": "patient"}).json()["token"]
        sid = client.post("/api/sessions", json={"selected_department": "皮肤科"}, headers={"Authorization": f"Bearer {pt}"}).json()["id"]
        r = client.post(f"/api/doctor/sessions/{sid}/sign", json={"plan": bad_plan}, headers={"Authorization": f"Bearer {doc}"})
        assert r.status_code == 422


def test_upload_oversize_rejected() -> None:
    with TestClient(app) as client:
        pt = client.post("/api/auth/login", json={"account": "13800000001", "password": "medmind123", "role": "patient"}).json()["token"]
        h = {"Authorization": f"Bearer {pt}"}
        sid = client.post("/api/sessions", json={"selected_department": "皮肤科"}, headers=h).json()["id"]
        big = b"0" * (10 * 1024 * 1024 + 1)
        r = client.post(f"/api/sessions/{sid}/attachments", files={"file": ("big.png", big, "image/png")}, data={"kind": "skin_photo"}, headers=h)
        assert r.status_code == 400


def test_health_ready_and_doctor_queue_sorting() -> None:
    with TestClient(app) as client:
        r = client.get("/health/ready")
        assert r.status_code == 200
        assert r.json()["db"] is True

        doc = client.post("/api/auth/login", json={"account": "D-1001", "password": "medmind123", "role": "doctor"}).json()["token"]
        pt = client.post("/api/auth/login", json={"account": "13800000001", "password": "medmind123", "role": "patient"}).json()["token"]
        h_pt = {"Authorization": f"Bearer {pt}"}
        h_doc = {"Authorization": f"Bearer {doc}"}

        s_green = client.post("/api/sessions", json={"selected_department": "皮肤科"}, headers=h_pt).json()["id"]
        s_red = client.post("/api/sessions", json={"selected_department": "心内科"}, headers=h_pt).json()["id"]
        from app.db import IntakeSession, SessionLocal
        db = SessionLocal()
        try:
            db.query(IntakeSession).filter_by(id=s_green).first().triage_level = "GREEN"
            db.query(IntakeSession).filter_by(id=s_red).first().triage_level = "RED"
            db.commit()
        finally:
            db.close()

        q = client.get("/api/doctor/queue", headers=h_doc).json()
        ids = [i["id"] for i in q["items"]]
        assert ids.index(s_red) < ids.index(s_green)
        assert q["stats"]["red_flag"] >= 1


def test_provider_update_validation_and_masking() -> None:
    with TestClient(app) as client:
        doc = client.post("/api/auth/login", json={"account": "D-1001", "password": "medmind123", "role": "doctor"}).json()["token"]
        h = {"Authorization": f"Bearer {doc}"}
        assert client.put("/api/providers/nonexistent", json={"base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"}, headers=h).status_code == 404
        assert client.put("/api/providers/deepseek", json={"base_url": "http://192.168.0.1/v1", "model": "deepseek-chat"}, headers=h).status_code == 400
        ok = client.put("/api/providers/deepseek", json={"base_url": "https://api.deepseek.com/v1", "api_key": "sk-test-123456", "model": "deepseek-chat", "enabled": False, "redact_pii": True}, headers=h)
        assert ok.status_code == 200
        listed = client.get("/api/providers", headers=h).json()["items"]
        ds = next(x for x in listed if x["provider_id"] == "deepseek")
        assert ds["has_key"] is True and ds["api_key_masked"].endswith("3456") and "sk-test" not in ds["api_key_masked"]
        # 还原为空密钥
        client.put("/api/providers/deepseek", json={"base_url": "https://api.deepseek.com/v1", "api_key": "", "model": "deepseek-chat", "enabled": False, "redact_pii": True}, headers=h)
