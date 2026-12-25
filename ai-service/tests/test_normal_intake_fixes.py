from __future__ import annotations

import json
from typing import Any

from app.agent.graph import MedMindIntakeAgent
from app.agent.verifier import verify_assistant_message
from app.gateway.router import GatewayResult, ProviderConfig


class StaticFakeGateway:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        require_vision: bool = False,
        json_mode: bool = False,
        temperature: float = 0.0,
        override: ProviderConfig | None = None,
    ) -> GatewayResult:
        return GatewayResult(
            content=json.dumps(self.payload, ensure_ascii=False),
            provider_id="mock",
            model="mock-v1",
            latency_ms=10,
        )

    def test_provider(self, config: ProviderConfig) -> tuple[bool, int, str]:
        return True, 5, "ok"

    def list_provider_ids(self) -> list[str]:
        return ["mock"]


def test_verifier_catches_implicit_diagnosis_possible_disease() -> None:
    hits = verify_assistant_message("您的同事可能患有结肠炎，建议前往消化内科就诊。")
    assert hits, "应拦截“可能患有结肠炎”隐性诊断表述"
    hits2 = verify_assistant_message("这可能是胃炎引起的，建议面诊。")
    assert hits2, "应拦截“可能是胃炎”隐性诊断表述"
    clean = verify_assistant_message("您的描述更贴近消化系统不适，建议改挂消化内科供接诊医生结合面诊进一步评估。")
    assert clean == []


def test_followup_options_backfilled_and_redundant_duration_filtered() -> None:
    gw = StaticFakeGateway(
        {
            "suggested_department": "消化内科",
            "department_match": True,
            "extracted_slots": {},
            "action": "followup",
            "assistant_message": "已记录您的胃胀情况，麻烦再补充一点细节：",
            "followup_questions": [
                {"slot": "持续时间", "question": "您的胃胀大约持续多长时间了？", "options": []},
                {"slot": "与进食关系", "question": "这种不适通常在饭前还是饭后加重？", "options": []},
            ],
            "soap": {"chief_complaint": "胃胀半月", "plan": ""},
            "prep_checklist": {},
        }
    )
    agent = MedMindIntakeAgent(gateway=gw)
    res, _ = agent.run(
        request_id="fix_opt_01",
        session_id="fix_opt_01",
        selected_department="消化内科",
        patient_text="饭后胃胀难受，这样有半月了。",
        followup_round=0,
    )
    assert res.status == "NEED_FOLLOWUP"
    assert len(res.followup_questions) == 1
    assert res.followup_questions[0].slot == "与进食关系"
    assert len(res.followup_questions[0].options) >= 2
    assert "饭后加重" in res.followup_questions[0].options


def test_mismatch_clears_wrong_department_questions_and_fixes_message() -> None:
    gw = StaticFakeGateway(
        {
            "suggested_department": "皮肤科",
            "department_match": False,
            "extracted_slots": {},
            "action": "followup",
            "assistant_message": "请问您的眼睛是否有不适？",
            "followup_questions": [
                {"slot": "受累眼别", "question": "是左眼、右眼还是双眼不适？", "options": []},
            ],
            "soap": {"chief_complaint": "脚部瘙痒起水泡", "plan": ""},
            "prep_checklist": {},
        }
    )
    agent = MedMindIntakeAgent(gateway=gw)
    res, _ = agent.run(
        request_id="fix_mm_01",
        session_id="fix_mm_01",
        selected_department="眼科",
        patient_text="最近脚部瘙痒还起了很多小水泡，越抓越痒",
        followup_round=0,
    )
    assert res.status == "DEPARTMENT_MISMATCH"
    assert res.department_match is False
    assert res.suggested_department == "皮肤科"
    assert res.followup_questions == []
    assert "皮肤科" in res.assistant_message
    assert "眼睛" not in res.assistant_message
