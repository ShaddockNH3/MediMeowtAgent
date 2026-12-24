from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path

# 隔离测试数据库：必须在 import app.main 之前设置 DATABASE_URL，绝不污染运行中的 runtime/medmind.db
_TMP_DIR = Path(tempfile.mkdtemp(prefix="medmind_test_"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP_DIR / 'test.db').as_posix()}"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.security import create_token  # noqa: E402


def test_health_and_skills_endpoints() -> None:
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["ok"] is True

        sk = client.get("/api/skills")
        assert sk.status_code == 200
        items = sk.json()["items"]
        clinical = [item["department"] for item in items if not item.get("is_fallback")]
        assert len(clinical) == 12
        for dept in ("皮肤科", "妇科", "骨科", "神经内科", "内分泌科", "眼科", "泌尿外科"):
            assert dept in clinical
        assert any(item.get("is_fallback") for item in items)


def test_patient_and_doctor_auth_and_session_lifecycle() -> None:
    with TestClient(app) as client:
        # 访客免登录接口已移除
        assert client.post("/api/auth/guest").status_code == 404

        # 角色校验：医生账号不得用 role="patient" 登录
        wrong_role = client.post("/api/auth/login", json={"account": "D-1001", "password": "medmind123", "role": "patient"})
        assert wrong_role.status_code == 403

        pl = client.post("/api/auth/login", json={"account": "13800000001", "password": "medmind123", "role": "patient"})
        assert pl.status_code == 200
        pt_headers = {"Authorization": f"Bearer {pl.json()['token']}"}

        s = client.post("/api/sessions", json={"selected_department": "皮肤科"}, headers=pt_headers)
        assert s.status_code == 200
        sid = s.json()["id"]

        listed = client.get("/api/sessions", headers=pt_headers)
        assert listed.status_code == 200
        assert any(item["id"] == sid for item in listed.json()["items"])

        # 上传附件并验证严格鉴权（未登录 401，本人/医生 200）
        up = client.post(
            f"/api/sessions/{sid}/attachments",
            files={"file": ("rash.png", b"\x89PNG\r\n\x1a\n" + b"0" * 32, "image/png")},
            data={"kind": "skin_photo"},
            headers=pt_headers,
        )
        assert up.status_code == 200
        att_id = up.json()["id"]
        assert client.get(f"/api/attachments/{att_id}").status_code == 401
        assert client.get(f"/api/attachments/{att_id}", headers=pt_headers).status_code == 200

        # 患者不能访问医生队列/模型服务商/执行轨迹
        assert client.get("/api/doctor/queue", headers=pt_headers).status_code == 403
        assert client.get("/api/providers", headers=pt_headers).status_code == 403
        assert client.get("/api/traces", headers=pt_headers).status_code == 403

        # 医生登录并测试空 IN_PROGRESS 不可签署
        dl = client.post("/api/auth/login", json={"account": "D-1001", "password": "medmind123", "role": "doctor"})
        assert dl.status_code == 200
        doc_headers = {"Authorization": f"Bearer {dl.json()['token']}"}

        assert client.get(f"/api/attachments/{att_id}", headers=doc_headers).status_code == 200
        assert client.post(f"/api/doctor/sessions/{sid}/sign", json={"plan": "面诊"}, headers=doc_headers).status_code == 409

        # 模拟已有患者消息后再允许签署
        from app.db import IntakeSession, SessionLocal
        db = SessionLocal()
        try:
            ws = db.query(IntakeSession).filter_by(id=sid).first()
            ws.messages = [{"id": "m1", "role": "patient", "content": "前臂红疹两天"}]
            ws.status = "COMPLETED"
            db.commit()
        finally:
            db.close()

        q = client.get("/api/doctor/queue?department=皮肤科", headers=doc_headers)
        assert q.status_code == 200
        assert any(item["id"] == sid for item in q.json()["items"])

        sign = client.post(f"/api/doctor/sessions/{sid}/sign", json={"plan": "面诊查体后评估"}, headers=doc_headers)
        assert sign.status_code == 200
        assert sign.json()["status"] == "SIGNED"

        # 已签署记录不可删除
        assert client.delete(f"/api/sessions/{sid}", headers=pt_headers).status_code == 409

        # 未签署记录患者可自行删除
        s2 = client.post("/api/sessions", json={"selected_department": "儿科"}, headers=pt_headers)
        assert s2.status_code == 200
        sid2 = s2.json()["id"]
        assert client.delete(f"/api/sessions/{sid2}", headers=pt_headers).status_code == 200
        assert client.get(f"/api/sessions/{sid2}", headers=pt_headers).status_code == 404

        # 已移除账号旧令牌必须返回 401
        stale_token = create_token("deleted-guest-id", "patient", "访客（脱敏）")
        stale_headers = {"Authorization": f"Bearer {stale_token}"}
        assert client.get("/api/auth/me", headers=stale_headers).status_code == 401
        assert client.get("/api/sessions", headers=stale_headers).status_code == 401


def test_providers_and_traces_require_doctor_auth_and_block_ssrf() -> None:
    with TestClient(app) as client:
        assert client.get("/api/providers").status_code == 401
        assert client.get("/api/traces").status_code == 401
        assert client.put("/api/providers/glm", json={"base_url": "https://example.com", "model": "x"}).status_code == 401
        assert client.post("/api/providers/test", json={"provider_id": "glm", "base_url": "http://169.254.169.254", "model": "x"}).status_code == 401

        dl = client.post("/api/auth/login", json={"account": "D-1001", "password": "medmind123", "role": "doctor"})
        doc_headers = {"Authorization": f"Bearer {dl.json()['token']}"}

        r = client.get("/api/providers", headers=doc_headers)
        assert r.status_code == 200
        ids = {p["provider_id"] for p in r.json()["items"]}
        assert {"glm", "deepseek", "ollama", "vllm"}.issubset(ids)

        ssrf = client.post(
            "/api/providers/test",
            json={"provider_id": "custom", "base_url": "http://169.254.169.254/latest/meta-data", "model": "x"},
            headers=doc_headers,
        )
        assert ssrf.status_code == 400


def test_questionnaires_and_register_fallback_name() -> None:
    with TestClient(app) as client:
        qs = client.get("/api/intake/questionnaires")
        assert qs.status_code == 200
        body = qs.json()
        assert len(body["visit_types"]) == 2
        assert len(body["prior_med_chips"]) >= 4
        assert len(body["ice_concern_chips"]) >= 4
        assert len(body["universal"]) >= 4
        assert len(body["by_department"]) == 12
        assert "妇科" in body["by_department"] and "骨科" in body["by_department"]

        acct = f"199{uuid.uuid4().hex[:8]}"
        reg = client.post("/api/auth/register", json={"account": acct, "password": "password123", "display_name": ""})
        assert reg.status_code == 200
        user = reg.json()["user"]
        assert user["name"] == f"用户 {acct[-4:]}"
        assert "林女士" not in user["name"]


def test_patient_profile_crud_and_bmi() -> None:
    with TestClient(app) as client:
        pl = client.post("/api/auth/login", json={"account": "13800000001", "password": "medmind123", "role": "patient"})
        assert pl.status_code == 200
        headers = {"Authorization": f"Bearer {pl.json()['token']}"}

        listed = client.get("/api/profiles", headers=headers)
        assert listed.status_code == 200
        assert len(listed.json()["items"]) >= 1
        assert listed.json()["items"][0]["bmi"] is not None

        created = client.post(
            "/api/profiles",
            headers=headers,
            json={
                "relation": "儿童",
                "label": "乐乐（演示测试）",
                "sex": "男",
                "birth_date": "2026-09-01",
                "height_cm": "62",
                "weight_kg": "6.5",
                "pregnancy_status": "不适用",
                "allergy_status": "DENIED",
                "pmh": [],
                "medications": [],
                "is_default": False,
            },
        )
        assert created.status_code == 200
        pid = created.json()["id"]

        updated = client.put(
            f"/api/profiles/{pid}",
            headers=headers,
            json={
                "relation": "儿童",
                "label": "乐乐（已更新）",
                "sex": "男",
                "birth_date": "2026-09-01",
                "height_cm": "63",
                "weight_kg": "6.8",
                "pregnancy_status": "不适用",
                "allergy_status": "DENIED",
                "is_default": False,
            },
        )
        assert updated.status_code == 200
        assert updated.json()["weight_kg"] == "6.8"

        assert client.delete(f"/api/profiles/{pid}", headers=headers).status_code == 200
