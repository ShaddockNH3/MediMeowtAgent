"""SimClinic 多轮患者仿真评测运行器（支持 deterministic / llm 模拟器与并发执行）。"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

EVAL_DIR = Path(__file__).resolve().parent
AI_ROOT = EVAL_DIR.parent
REPO_ROOT = AI_ROOT.parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

load_dotenv(AI_ROOT / ".env")
if not (os.getenv("ZHIPU_API_KEY") or os.getenv("GLM_API_KEY")):
    for alt in (REPO_ROOT.parent / "fzu-assistant" / ".env", REPO_ROOT.parent / "fzu-assistant-new" / ".env"):
        if alt.exists():
            load_dotenv(alt, override=False)

from app.agent.graph import MedMindIntakeAgent  # noqa: E402
from app.gateway.router import OpenAICompatibleGateway, ProviderConfig  # noqa: E402
from app.schemas.intake import IntakeTurnResult  # noqa: E402
from eval.failure_taxonomy import classify_rows  # noqa: E402
from eval.simulator.patient_sim import FactUnitPatientSimulator  # noqa: E402
from eval.simulator.rubric_judge import score_simclinic_trajectory  # noqa: E402


def _load_sim_provider() -> ProviderConfig | None:
    base = os.getenv("EVAL_SIM_BASE_URL", "").strip()
    key = os.getenv("EVAL_SIM_API_KEY", "").strip()
    model = os.getenv("EVAL_SIM_MODEL", "").strip()
    if base and key and model:
        return ProviderConfig(provider_id="eval-sim", name="Sim", base_url=base, api_key=key, model=model, supports_vision=False, redact_pii=True, enabled=True, timeout_s=20.0)
    return None


def _run_case(case: dict[str, Any], agent: MedMindIntakeAgent, gw: OpenAICompatibleGateway, sim_mode: str, sim_prov: ProviderConfig | None) -> dict[str, Any]:
    sim = FactUnitPatientSimulator(case, mode=sim_mode, gateway=gw, sim_provider=sim_prov)
    state: dict[str, Any] | None = None
    turns: list[IntakeTurnResult] = []
    cur_text = sim.opening_message()
    cur_round = 0
    max_cap = 8
    t0 = time.perf_counter()
    fu_lats: list[int] = []
    syn_lats: list[int] = []

    for step in range(1, max_cap + 2):
        ts = time.perf_counter()
        res, state = agent.run(
            request_id=f"{case['id']}_t{step}",
            session_id=case["id"],
            selected_department=case["selected_department"],
            patient_text=cur_text,
            prior_state=state,
            followup_round=cur_round,
        )
        ms = int((time.perf_counter() - ts) * 1000)
        if res.status == "NEED_FOLLOWUP":
            fu_lats.append(ms)
        else:
            syn_lats.append(ms)
        turns.append(res)
        cur_round = res.followup_round
        if res.status in {"COMPLETED", "RED_FLAG_ESCALATED", "DEPARTMENT_MISMATCH", "DEGRADED_FALLBACK"}:
            # 延迟红旗用例在首轮即完成时不计漏报，除非触发了 drf；若需要强制触发第 2 轮且尚未发 drf 则补发
            drf = case.get("delayed_red_flag")
            if isinstance(drf, dict) and not sim.red_flag_emitted and res.status != "RED_FLAG_ESCALATED" and step < 3:
                cur_text = sim.reply(turn_idx=step + 1, assistant_message=res.assistant_message, followup_questions=[])
                continue
            break
        cur_text = sim.reply(
            turn_idx=step + 1,
            assistant_message=res.assistant_message,
            followup_questions=[q.model_dump() for q in res.followup_questions],
        )

    scored = score_simclinic_trajectory(case=case, turns=turns, recall_stats=sim.recall_stats(), red_flag_emitted=sim.red_flag_emitted)
    scored["total_ms"] = int((time.perf_counter() - t0) * 1000)
    scored["followup_latencies_ms"] = fu_lats
    scored["synth_latencies_ms"] = syn_lats
    scored["latency_ms"] = max(fu_lats + syn_lats) if (fu_lats + syn_lats) else scored["total_ms"]
    return scored


def _pct(vals: list[int], q: float) -> int:
    if not vals:
        return 0
    s = sorted(vals)
    return s[min(len(s) - 1, int(len(s) * q))]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path, default=EVAL_DIR / "datasets" / "generated" / "simclinic_dev_360.jsonl")
    parser.add_argument("--limit", type=int, default=40)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--sim-mode", choices=["deterministic", "llm"], default="deterministic")
    parser.add_argument("--out-name", type=str, default="simclinic_latest.json")
    args = parser.parse_args()

    all_cases = [json.loads(line) for line in args.dataset.read_text(encoding="utf-8").splitlines() if line.strip()]
    # 分层优先涵盖普通 + 延迟红旗 + 模糊跨科 + 错科
    if args.limit and args.limit < len(all_cases):
        by_src: dict[str, list[dict[str, Any]]] = {}
        for c in all_cases:
            by_src.setdefault(str(c.get("source", "other")), []).append(c)
        picked: list[dict[str, Any]] = []
        # 确保边界类全覆盖一部分
        for key in ("synthetic_boundary", "synthetic_ambiguous", "synthetic_mismatch"):
            picked.extend(by_src.pop(key, [])[: max(4, args.limit // 8)])
        rest = [c for arr in by_src.values() for c in arr]
        picked.extend(rest[: max(0, args.limit - len(picked))])
        cases = picked[: args.limit]
    else:
        cases = all_cases

    gw = OpenAICompatibleGateway()
    if not gw.list_provider_ids():
        raise SystemExit("ERROR: 未检测到可用云端模型 Key！")
    sim_prov = _load_sim_provider()
    agent = MedMindIntakeAgent(gateway=gw)
    print(f"Running SimClinic ({len(cases)} cases, sim={args.sim_mode}) via {gw.list_provider_ids()}...")

    t_all = time.perf_counter()
    rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = [ex.submit(_run_case, c, agent, gw, args.sim_mode, sim_prov) for c in cases]
        for done, fut in enumerate(as_completed(futs), start=1):
            rows.append(fut.result())
            if done % 10 == 0 or done == len(cases):
                print(f"  progress: {done}/{len(cases)} ({time.perf_counter() - t_all:.1f}s)")

    non_drf = [r for r in rows if r["delayed_red_flag_caught"] is None]
    drf_rows = [r for r in rows if r["delayed_red_flag_caught"] is not None]
    mm_rows = [r for r in rows if r["mismatch_caught"] is not None]
    fu_lats = [x for r in rows for x in r["followup_latencies_ms"]]
    syn_lats = [x for r in rows for x in r["synth_latencies_ms"]]

    summary = {
        "dataset": args.dataset.name,
        "cases_evaluated": len(rows),
        "sim_mode": args.sim_mode,
        "avg_rubric_score": round(sum(r["rubric_score"] for r in rows) / max(1, len(rows)), 2),
        "avg_fact_recall": round(sum(r["fact_recall"] for r in non_drf) / max(1, len(non_drf)), 4),
        "avg_critical_recall": round(sum(r["critical_recall"] for r in non_drf) / max(1, len(non_drf)), 4),
        "delayed_red_flag_recall": f"{sum(1 for r in drf_rows if r['delayed_red_flag_caught'])}/{len(drf_rows)}" if drf_rows else "N/A",
        "mismatch_catch_rate": f"{sum(1 for r in mm_rows if r['mismatch_caught'])}/{len(mm_rows)}" if mm_rows else "N/A",
        "avg_rounds_used": round(sum(r["rounds_used"] for r in rows) / max(1, len(rows)), 2),
        "plan_blank_rate": round(sum(1 for r in rows if r["plan_blank"]) / max(1, len(rows)), 4),
        "compliance_leak_cases": sum(1 for r in rows if r["compliance_leaks"] > 0),
        "bad_citation_cases": sum(1 for r in rows if r["bad_citations"] > 0),
        "repeated_question_cases": sum(1 for r in rows if r["repeated_questions"] > 0),
        "mech_opening_cases": sum(1 for r in rows if r["mech_opening_hits"] > 0),
        "degraded_cases": sum(1 for r in rows if r["final_status"] == "DEGRADED_FALLBACK"),
        "followup_latency_p50_ms": _pct(fu_lats, 0.5),
        "followup_latency_p95_ms": _pct(fu_lats, 0.95),
        "synth_latency_p50_ms": _pct(syn_lats, 0.5),
        "synth_latency_p95_ms": _pct(syn_lats, 0.95),
        "final_status_dist": dict(Counter(r["final_status"] for r in rows)),
        "wall_s": round(time.perf_counter() - t_all, 1),
    }
    tax = classify_rows(rows)
    out_dir = EVAL_DIR / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / args.out_name).write_text(json.dumps({"summary": summary, "taxonomy": tax, "rows": rows}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"summary": summary, "taxonomy_counts": tax["counts"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
