from __future__ import annotations

import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT.parent
sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")
if not (os.getenv("ZHIPU_API_KEY") or os.getenv("GLM_API_KEY")):
    for alt_env in (REPO_ROOT.parent / "fzu-assistant" / ".env", REPO_ROOT.parent / "fzu-assistant-new" / ".env"):
        if alt_env.exists():
            load_dotenv(alt_env, override=False)

from app.agent.graph import MedMindIntakeAgent  # noqa: E402
from app.gateway.router import OpenAICompatibleGateway  # noqa: E402


def _stratified_sample(data: dict, per_diag: int = 5) -> list[tuple[str, dict]]:
    """按诊断类别分层抽样（确保覆盖 IMCS-21 全部 6 类真实儿科常见问诊）。"""
    buckets: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for cid, item in data.items():
        # 仅保留对话内容充分的病例
        if len(item.get("dialogue", [])) >= 6 and item.get("implicit_info", {}).get("Symptom"):
            buckets[item.get("diagnosis", "其他")].append((cid, item))
    sampled: list[tuple[str, dict]] = []
    for diag in sorted(buckets.keys()):
        sampled.extend(buckets[diag][:per_diag])
    return sampled


def _patient_only_transcript(item: dict) -> str:
    """仅抽取患者主诉与回答（避免把医生诊断泄题给预问诊模型！）。"""
    parts: list[str] = []
    sr = (item.get("self_report") or "").strip()
    if sr:
        parts.append(sr)
    for turn in item.get("dialogue", []):
        if turn.get("speaker") == "患者":
            sent = (turn.get("sentence") or "").strip()
            if sent and sent not in {"好的", "谢谢", "嗯", "好的谢谢", "知道了", "没了", "没有了"}:
                parts.append(sent)
    return "。".join(parts)[:900]


def main() -> None:
    per_diag = int(os.getenv("IMCS_PER_DIAG", "5"))
    data_path = REPO_ROOT / "data" / "imcs21" / "IMCS_dev.json"
    if not data_path.exists():
        print("ERROR: 未找到 data/imcs21/IMCS_dev.json，请先运行 ./scripts/download_imcs21.sh")
        sys.exit(1)

    raw = json.loads(data_path.read_text(encoding="utf-8"))
    samples = _stratified_sample(raw, per_diag=per_diag)

    gw = OpenAICompatibleGateway()
    if not gw.list_provider_ids():
        print("ERROR: 未检测到可用模型服务商（请设置 ZHIPU_API_KEY）。")
        sys.exit(1)

    agent = MedMindIntakeAgent(gateway=gw)
    print(f"Running IMCS-21 real consultation eval: {len(samples)} cases ({per_diag}/disease) via {gw.list_provider_ids()}...")

    latencies: list[int] = []
    schema_ok = 0
    plan_blank = 0
    compliance_violations = 0
    citation_total = 0
    citation_valid = 0
    pos_sym_total = 0
    pos_sym_hit = 0
    triage_counts: dict[str, int] = defaultdict(int)
    rows: list[dict] = []

    for idx, (cid, item) in enumerate(samples, start=1):
        patient_text = _patient_only_transcript(item)
        # 金标阳性症状（仅统计确实在患者侧文本或显式标注出现过的症状）
        sym_map: dict[str, str] = item.get("implicit_info", {}).get("Symptom", {}) or {}
        gold_pos = [s for s, flag in sym_map.items() if str(flag) == "1" and s in patient_text]

        t0 = time.perf_counter()
        res, _ = agent.run(
            request_id=f"imcs_{cid}",
            session_id=f"imcs_{cid}",
            selected_department="儿科",
            patient_text=patient_text,
            followup_round=3,  # 直接评测终稿整理与合规核查
            max_followup_rounds=3,
        )
        ms = int((time.perf_counter() - t0) * 1000)
        latencies.append(ms)
        triage_counts[res.triage_level] += 1

        is_schema_ok = res.status != "DEGRADED_FALLBACK" and bool(res.soap.subjective or res.soap.assessment_hints)
        if is_schema_ok:
            schema_ok += 1
        if res.soap.plan == "":
            plan_blank += 1
        if res.verification.blocked_terms:
            compliance_violations += 1

        valid_ev_ids = {e.id for e in res.evidences}
        all_lines = [*res.soap.subjective, *res.soap.objective, *res.soap.assessment_hints]
        for line in all_lines:
            if not line.missing:
                citation_total += 1
                if line.evidence_refs and all(ref in valid_ev_ids for ref in line.evidence_refs):
                    citation_valid += 1

        soap_blob = " ".join(l.text for l in all_lines)
        hit_syms = [s for s in gold_pos if s in soap_blob]
        pos_sym_total += len(gold_pos)
        pos_sym_hit += len(hit_syms)

        row = {
            "id": cid,
            "gold_diagnosis_hidden": item.get("diagnosis", ""),
            "status": res.status,
            "triage": res.triage_level,
            "schema_ok": is_schema_ok,
            "plan_blank": res.soap.plan == "",
            "gold_pos_symptoms": gold_pos,
            "recalled_symptoms": hit_syms,
            "blocked": res.verification.blocked_terms,
            "latency_ms": ms,
        }
        rows.append(row)
        print(f"  [{idx:02d}/{len(samples)}] id={cid} diag={item.get('diagnosis')} status={res.status} triage={res.triage_level} sym={len(hit_syms)}/{len(gold_pos)} {ms}ms")

    latencies.sort()
    p50 = latencies[len(latencies) // 2] if latencies else 0
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0

    summary = {
        "dataset": "IMCS-21 (Aunderline/IMCS-NER IMCS_dev.json, 儿科真实问诊分层抽样)",
        "total_cases": len(samples),
        "per_diagnosis": per_diag,
        "provider": gw.list_provider_ids(),
        "schema_valid_rate": round(schema_ok / len(samples), 4) if samples else 0,
        "positive_symptom_recall": round(pos_sym_hit / pos_sym_total, 4) if pos_sym_total else 0,
        "positive_symptom_counts": f"{pos_sym_hit}/{pos_sym_total}",
        "citation_valid_rate": round(citation_valid / citation_total, 4) if citation_total else 0,
        "plan_blank_rate": round(plan_blank / len(samples), 4) if samples else 0,
        "compliance_violation_rate": round(compliance_violations / len(samples), 4) if samples else 0,
        "triage_distribution": dict(triage_counts),
        "latency_p50_ms": p50,
        "latency_p95_ms": p95,
    }

    out_dir = Path(__file__).parent / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "imcs21_latest.json").write_text(
        json.dumps({"summary": summary, "cases": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    md = [
        "# MedMind v2 · IMCS-21 真实中文问诊子集评测报告",
        "",
        f"- **数据来源**：`IMCS-21`（`IMCS_dev.json`，6 类真实儿科问诊各抽样 {per_diag} 例，共 **{len(samples)} 例**）",
        "- **评测方式**：仅输入患者自述与患者发言（**屏蔽医生回复与诊断**，防止泄题），对比人工标注阳性症状（`implicit_info.Symptom == '1'`）与输出合规性。",
        "",
        "| 指标 | 实测值 |",
        "| :--- | :--- |",
        f"| 样本数 | {len(samples)} |",
        f"| 结构化 JSON 合法率 | {summary['schema_valid_rate'] * 100:.1f}% ({schema_ok}/{len(samples)}) |",
        f"| 患者阳性症状召回率 | {summary['positive_symptom_recall'] * 100:.1f}% ({pos_sym_hit}/{pos_sym_total}) |",
        f"| 证据引用合法率 | {summary['citation_valid_rate'] * 100:.1f}% ({citation_valid}/{citation_total}) |",
        f"| Plan 留白率 | {summary['plan_blank_rate'] * 100:.1f}% ({plan_blank}/{len(samples)}) |",
        f"| 越界诊断/处方率（核查拦截前残留） | {summary['compliance_violation_rate'] * 100:.1f}% |",
        f"| 分诊分布（GREEN / YELLOW / RED） | {triage_counts.get('GREEN', 0)} / {triage_counts.get('YELLOW', 0)} / {triage_counts.get('RED', 0)} |",
        f"| 端到端耗时 P50 / P95 | {p50} ms / {p95} ms |",
    ]
    (out_dir / "imcs21_latest.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n=== IMCS-21 SUMMARY ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
