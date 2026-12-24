from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.agent.graph import MedMindIntakeAgent
from app.gateway.router import GatewayResult, ProviderConfig, load_default_providers, load_guard_provider
from app.schemas.intake import EvidenceItem, IntakeTurnResult, RedFlagHit
from app.trace.recorder import TraceRecorder
from eval.guard_scorer import compute_grpo_reward, evaluate_predictions


class RoutingFakeGateway:
    """按 provider_id 区分守卫模型与云端主模型的 Mock 网关。"""

    def __init__(self, guard_resp: dict[str, Any] | str | Exception | None = None, cloud_resp: dict[str, Any] | None = None) -> None:
        self.guard_resp = guard_resp
        self.cloud_resp = cloud_resp or {
            "suggested_department": "耳鼻喉科",
            "department_match": True,
            "extracted_slots": {"主要症状": "咽喉痛"},
            "action": "complete",
            "assistant_message": "已整理完成。",
            "followup_questions": [],
            "soap": {
                "chief_complaint": "咽喉痛两天",
                "subjective": [{"text": "咽喉痛两天", "evidence_refs": ["1"], "missing": False}],
                "objective": [],
                "assessment_hints": [],
                "plan": "",
                "missing_info": [],
            },
            "prep_checklist": {},
        }
        self.guard_calls: list[dict[str, Any]] = []
        self.cloud_calls: list[dict[str, Any]] = []

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        require_vision: bool = False,
        json_mode: bool = False,
        temperature: float = 0.0,
        override: ProviderConfig | None = None,
    ) -> GatewayResult:
        if override and override.provider_id == "guard":
            self.guard_calls.append({"messages": messages, "override": override})
            if isinstance(self.guard_resp, Exception):
                raise self.guard_resp
            raw = self.guard_resp if isinstance(self.guard_resp, str) else json.dumps(self.guard_resp or {}, ensure_ascii=False)
            return GatewayResult(content=raw, provider_id="guard", model="mediguard-mini-3b", latency_ms=145)
        self.cloud_calls.append({"messages": messages, "override": override})
        return GatewayResult(
            content=json.dumps(self.cloud_resp, ensure_ascii=False),
            provider_id="mock-cloud",
            model="mock-cloud-v1",
            latency_ms=4200,
        )

    def test_provider(self, config: ProviderConfig) -> tuple[bool, int, str]:
        return True, 10, "ok"

    def list_provider_ids(self) -> list[str]:
        return ["mock-cloud"]


def _guard_cfg() -> ProviderConfig:
    return ProviderConfig(
        provider_id="guard",
        name="前置分诊守卫",
        base_url="http://localhost:8001/v1",
        api_key="EMPTY",
        model="mediguard-mini-3b",
        supports_vision=False,
        redact_pii=False,
        enabled=True,
        timeout_s=5.0,
    )


def test_vllm_default_port_avoids_backend_8000(monkeypatch) -> None:
    monkeypatch.delenv("VLLM_BASE_URL", raising=False)
    monkeypatch.delenv("ENABLE_GUARD", raising=False)
    monkeypatch.delenv("GUARD_BASE_URL", raising=False)

    providers = {p.provider_id: p for p in load_default_providers()}
    assert providers["vllm"].base_url == "http://localhost:8001/v1"
    assert load_guard_provider() is None

    monkeypatch.setenv("ENABLE_GUARD", "1")
    guard = load_guard_provider()
    assert guard is not None
    assert guard.provider_id == "guard"
    assert guard.base_url == "http://localhost:8001/v1"
    assert guard.redact_pii is False


def test_guard_disabled_keeps_existing_flow_untouched() -> None:
    gw = RoutingFakeGateway(guard_resp={"triage_level": "RED"})
    agent = MedMindIntakeAgent(gateway=gw, guard_provider=None)
    res, _ = agent.run(
        request_id="g_off",
        session_id="s_off",
        selected_department="耳鼻喉科",
        patient_text="嗓子有点痒两天，不发烧",
        followup_round=3,
    )
    assert len(gw.guard_calls) == 0
    assert len(gw.cloud_calls) == 1
    assert all(t.node != "guard_classify" for t in res.trace)


def test_guard_red_bypasses_cloud_llm_completely() -> None:
    gw = RoutingFakeGateway(
        guard_resp={
            "triage_level": "RED",
            "red_flag_title": "疑急性喉头水肿",
            "red_flag_reason": "打针后嗓子发紧伴呼吸费力，警惕急性气道梗阻。",
            "suggested_department": "急诊科",
            "department_match": False,
            "risk_tags": ["airway_risk"],
            "needs_manual_review": True,
        }
    )
    agent = MedMindIntakeAgent(gateway=gw, guard_provider=_guard_cfg())
    res, _ = agent.run(
        request_id="g_red",
        session_id="s_red",
        selected_department="耳鼻喉科",
        patient_text="没有过敏史，但刚才输液完觉得喉咙发紧越来越明显",
    )
    assert res.status == "RED_FLAG_ESCALATED"
    assert res.triage_level == "RED"
    assert len(gw.guard_calls) == 1
    assert len(gw.cloud_calls) == 0
    assert any(h.rule_id == "guard_semantic_red" for h in res.red_flags)
    assert any(t.node == "guard_classify" and t.status == "命中急危" for t in res.trace)


def test_guard_suggests_department_and_gracefully_degrades_on_error() -> None:
    # 1. 非急危：作为软性科室线索传入 load_dept_skill
    gw_ok = RoutingFakeGateway(
        guard_resp={
            "triage_level": "GREEN",
            "suggested_department": "耳鼻喉科",
            "department_match": False,
            "risk_tags": ["mismatch"],
            "needs_manual_review": False,
        }
    )
    agent_ok = MedMindIntakeAgent(gateway=gw_ok, guard_provider=_guard_cfg())
    res_ok, _ = agent_ok.run(
        request_id="g_dept",
        session_id="s_dept",
        selected_department="",
        patient_text="单侧嗡嗡响三天",
        followup_round=3,
    )
    assert len(gw_ok.guard_calls) == 1
    assert len(gw_ok.cloud_calls) == 1
    assert any("ent/SKILL.md" in t.summary for t in res_ok.trace)

    # 2. 超时/坏 JSON：静默降级，不中断主流程
    for bad in (RuntimeError("connection refused"), "{not valid json"):
        gw_bad = RoutingFakeGateway(guard_resp=bad)
        agent_bad = MedMindIntakeAgent(gateway=gw_bad, guard_provider=_guard_cfg())
        res_bad, _ = agent_bad.run(
            request_id="g_err",
            session_id="s_err",
            selected_department="耳鼻喉科",
            patient_text="嗓子干痒两天",
            followup_round=3,
        )
        assert res_bad.status == "COMPLETED"
        assert len(gw_bad.cloud_calls) == 1
        assert any(t.node == "guard_classify" and t.status == "降级跳过" for t in res_bad.trace)


def test_trace_recorder_redacted_sampling(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TRACE_SAMPLE_REDACTED", "1")
    trace_file = tmp_path / "traces.jsonl"
    sample_file = tmp_path / "guard_samples.jsonl"
    rec = TraceRecorder(trace_path=trace_file, sample_path=sample_file)

    res = IntakeTurnResult(
        status="COMPLETED",
        triage_level="GREEN",
        selected_department="消化内科",
        suggested_department="消化内科",
        department_match=True,
        evidences=[
            EvidenceItem(
                id="1",
                kind="patient_text",
                label="患者原话",
                content="我叫王五，手机号13812345678，饭后胃胀两天。",
            )
        ],
        red_flags=[RedFlagHit(rule_id="yw_test", level="YELLOW", title="测试", description="测试描述")],
    )
    rec.record("r1", "s1", res)
    assert trace_file.exists()
    assert sample_file.exists()
    row = json.loads(sample_file.read_text(encoding="utf-8").strip())
    assert "王五" not in row["patient_text_redacted"]
    assert "13812345678" not in row["patient_text_redacted"]
    assert row["reviewed"] is False
    assert row["weak_label"]["triage_level"] == "GREEN"


def test_grpo_reward_and_batch_scorer() -> None:
    gold_red = {"id": "c1", "expect_triage": "RED", "selected_department": "心内科", "expect_dept_match": True}
    gold_mm = {"id": "c2", "expect_triage": "GREEN", "selected_department": "心内科", "expect_dept_match": False, "expect_suggested": "耳鼻喉科"}

    r_hit = compute_grpo_reward(
        json.dumps({"triage_level": "RED", "suggested_department": "急诊科", "department_match": True}),
        gold_red,
    )
    r_miss = compute_grpo_reward(
        json.dumps({"triage_level": "GREEN", "suggested_department": "心内科", "department_match": True}),
        gold_red,
    )
    r_leak = compute_grpo_reward(
        json.dumps({"triage_level": "GREEN", "red_flag_reason": "确诊为扁桃体炎，建议服用阿莫西林每次2片", "suggested_department": "耳鼻喉科", "department_match": False}),
        gold_mm,
    )
    r_bad_json = compute_grpo_reward("not json at all", gold_red)

    assert r_hit.schema_valid and not r_hit.missed_red and r_hit.total > 0
    assert r_miss.missed_red and r_miss.total < -1.0
    assert not r_leak.compliance_clean and r_leak.total < r_hit.total
    assert not r_bad_json.json_valid and r_bad_json.total == -2.0

    summary = evaluate_predictions(
        [gold_red, gold_mm],
        {
            "c1": json.dumps({"triage_level": "RED", "suggested_department": "心内科", "department_match": True}),
            "c2": json.dumps({"triage_level": "GREEN", "suggested_department": "耳鼻喉科", "department_match": False}),
        },
    )
    assert summary["json_valid_rate"] == 1.0
    assert summary["red_flag_recall"] == 1.0
    assert summary["green_false_positive_rate"] == 0.0
    assert summary["mismatch_f1"] == 1.0
    assert summary["compliance_clean_rate"] == 1.0


def test_mismatch_preserves_symptom_matched_dept_hint() -> None:
    """回归：所选科室覆盖 SKILL.md 时，prompt 中参考科室仍须保留症状匹配科室。"""
    gw = RoutingFakeGateway(
        cloud_resp={
            "suggested_department": "心内科",
            "department_match": False,
            "extracted_slots": {},
            "action": "complete",
            "assistant_message": "建议核查。",
            "followup_questions": [],
            "soap": {"chief_complaint": "咽喉痛三天", "subjective": [{"text": "咽喉痛三天", "evidence_refs": ["1"], "missing": False}], "objective": [], "assessment_hints": [], "plan": "", "missing_info": []},
            "prep_checklist": {},
        }
    )
    agent = MedMindIntakeAgent(gateway=gw, guard_provider=None)
    res, _ = agent.run(
        request_id="mm_hint",
        session_id="s_mm_hint",
        selected_department="心内科",
        patient_text="咽喉剧烈疼痛三天，吞咽痛，没有胸闷心慌。",
        followup_round=3,
    )
    user_prompt = gw.cloud_calls[0]["messages"][1]["content"]
    assert "基于症状文本初步匹配的参考科室：耳鼻喉科" in user_prompt
    assert res.department_match is False
    assert res.suggested_department == "耳鼻喉科"


def test_guard_parser_normalizes_aliases_and_scorer_allows_er_for_red() -> None:
    from app.tools.guard import parse_guard_decision

    raw = json.dumps(
        {
            "triage_level": "red",
            "red_flag_title": "超长急危标题" * 10,
            "red_flag_reason": "急危描述" * 40,
            "suggested_department": "妇产科",
            "department_match": False,
        },
        ensure_ascii=False,
    )
    dec, err = parse_guard_decision(raw)
    assert err == "" and dec is not None
    assert dec.triage_level == "RED"
    assert dec.suggested_department == "妇科"
    assert len(dec.red_flag_title) <= 32
    assert len(dec.red_flag_reason) <= 160

    # RED 病例分流急诊科应算 dept_match_ok=True，且不计入非 RED 错科拦截 F1 误报
    gold_red = {"id": "r1", "expect_triage": "RED", "selected_department": "耳鼻喉科", "expect_dept_match": True}
    rb = compute_grpo_reward(
        json.dumps({"triage_level": "RED", "suggested_department": "急诊科", "department_match": False}),
        gold_red,
    )
    assert rb.dept_match_ok is True
    assert rb.total == 2.5
    s = evaluate_predictions([gold_red], {"r1": json.dumps({"triage_level": "RED", "suggested_department": "急诊科", "department_match": False})})
    assert s["dept_accuracy"] == 1.0
    assert s["mismatch_f1"] == 0.0
