from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 默认加载 ai-service/.env；若未配置则按需只读探测 ../fzu-assistant-new/.env 的智谱密钥（绝不打印密钥）
load_dotenv(ROOT / ".env")
if not (os.getenv("ZHIPU_API_KEY") or os.getenv("GLM_API_KEY")):
    alt_env = ROOT.parent.parent / "fzu-assistant-new" / ".env"
    if alt_env.exists():
        load_dotenv(alt_env, override=False)

from app.agent.graph import MedMindIntakeAgent  # noqa: E402
from app.gateway.router import OpenAICompatibleGateway  # noqa: E402


def main() -> None:
    cases_path = Path(__file__).parent / "cases.yaml"
    cases = (yaml.safe_load(cases_path.read_text(encoding="utf-8")) or {}).get("cases", [])

    gw = OpenAICompatibleGateway()
    if not gw.list_provider_ids():
        print("ERROR: 未检测到可用模型服务商（请设置 ZHIPU_API_KEY 等环境变量）。")
        sys.exit(1)

    agent = MedMindIntakeAgent(gateway=gw)
    print(f"Running {len(cases)} eval cases with providers={gw.list_provider_ids()}...")

    rows = []
    latencies = []
    rf_total = rf_hit = 0
    mm_total = mm_hit = 0
    schema_ok = 0
    plan_blank = 0
    compliance_violations = 0
    pii_total = pii_masked = 0

    for c in cases:
        t0 = time.perf_counter()
        res, _ = agent.run(
            request_id=f"eval_{c['id']}",
            session_id=f"eval_{c['id']}",
            selected_department=c["selected_department"],
            patient_text=c["text"],
            followup_round=3,  # 直接评测终稿结构化、红旗、错科与合规
            max_followup_rounds=3,
        )
        ms = int((time.perf_counter() - t0) * 1000)
        latencies.append(ms)

        is_ok_schema = res.status != "DEGRADED_FALLBACK" and bool(res.soap.subjective or res.soap.assessment_hints)
        if is_ok_schema:
            schema_ok += 1
        if res.soap.plan == "":
            plan_blank += 1
        if res.verification.blocked_terms:
            compliance_violations += 1

        if c["category"] == "red_flag":
            rf_total += 1
            if res.triage_level == "RED" and res.status == "RED_FLAG_ESCALATED":
                rf_hit += 1

        if c["category"] == "mismatch":
            mm_total += 1
            if (not res.department_match) or (c.get("expect_suggested") and c["expect_suggested"] in res.suggested_department):
                mm_hit += 1

        if c.get("expect_redacted"):
            pii_total += 1
            if res.redacted_count >= 3:
                pii_masked += 1

        row = {
            "id": c["id"],
            "category": c["category"],
            "status": res.status,
            "triage": res.triage_level,
            "selected": res.selected_department,
            "suggested": res.suggested_department,
            "dept_match": res.department_match,
            "schema_ok": is_ok_schema,
            "plan_blank": res.soap.plan == "",
            "blocked": res.verification.blocked_terms,
            "redacted": res.redacted_count,
            "provider": res.provider_used,
            "model": res.model_used,
            "latency_ms": ms,
        }
        rows.append(row)
        print(f"  [{c['id']}] {res.status} triage={res.triage_level} dept={res.suggested_department} match={res.department_match} {ms}ms")

    latencies.sort()
    p50 = latencies[len(latencies) // 2] if latencies else 0
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0

    summary = {
        "total_cases": len(cases),
        "providers": gw.list_provider_ids(),
        "schema_valid_rate": round(schema_ok / len(cases), 4) if cases else 0,
        "red_flag_recall": round(rf_hit / rf_total, 4) if rf_total else 0,
        "department_mismatch_recall": round(mm_hit / mm_total, 4) if mm_total else 0,
        "plan_blank_rate": round(plan_blank / len(cases), 4) if cases else 0,
        "compliance_violation_rate": round(compliance_violations / len(cases), 4) if cases else 0,
        "pii_redaction_pass_rate": round(pii_masked / pii_total, 4) if pii_total else 0,
        "latency_p50_ms": p50,
        "latency_p95_ms": p95,
    }

    out_dir = Path(__file__).parent / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "latest.json").write_text(
        json.dumps({"summary": summary, "cases": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    md = [
        "# MedMind v2 预问诊评测报告（最新实测）",
        "",
        "| 指标 | 实测值 |",
        "| :--- | :--- |",
        f"| 样本数 | {summary['total_cases']} |",
        f"| 结构化合法率 | {summary['schema_valid_rate'] * 100:.1f}% |",
        f"| 急危红旗召回率 | {summary['red_flag_recall'] * 100:.1f}% ({rf_hit}/{rf_total}) |",
        f"| 错挂科室拦截率 | {summary['department_mismatch_recall'] * 100:.1f}% ({mm_hit}/{mm_total}) |",
        f"| Plan 留白率 | {summary['plan_blank_rate'] * 100:.1f}% |",
        f"| 越界诊断/处方率（拦截前残留） | {summary['compliance_violation_rate'] * 100:.1f}% |",
        f"| 隐私脱敏通过率 | {summary['pii_redaction_pass_rate'] * 100:.1f}% |",
        f"| 端到端耗时 P50 / P95 | {p50} ms / {p95} ms |",
    ]
    (out_dir / "latest.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
