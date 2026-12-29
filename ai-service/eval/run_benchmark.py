"""MedMind 统一均衡评测引擎（支持断点续跑、--max-calls 硬刹车、12 科配额抽样、Batch Judge、L2 守卫消融）。

严格安全约定：报告与日志严禁打印任何端点 URL 或 API Key。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import yaml

EVAL_DIR = Path(__file__).resolve().parent
AI_ROOT = EVAL_DIR.parent
REPO_ROOT = AI_ROOT.parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

from app.agent.graph import MedMindIntakeAgent  # noqa: E402
from app.gateway.router import OpenAICompatibleGateway, ProviderConfig  # noqa: E402
from app.schemas.intake import IntakeTurnResult  # noqa: E402
from app.tools.skills_loader import SkillRegistry  # noqa: E402
from eval.eval_env import CallBudgetExceeded, CallCountingGateway, get_eval_provider  # noqa: E402
from eval.failure_taxonomy import classify_rows  # noqa: E402
from eval.simulator.batch_rubric_judge import batch_judge_trajectories  # noqa: E402
from eval.simulator.patient_sim import FactUnitPatientSimulator  # noqa: E402
from eval.simulator.rubric_judge import score_simclinic_trajectory  # noqa: E402

ALL_12_DEPTS = [
    "呼吸内科", "消化内科", "皮肤科", "儿科", "耳鼻喉科", "心内科",
    "妇科", "骨科", "神经内科", "内分泌科", "眼科", "泌尿外科",
]


def _pct(vals: list[int], q: float) -> int:
    if not vals:
        return 0
    s = sorted(vals)
    return s[min(len(s) - 1, int(len(s) * q))]


def _make_guard_cfg(mode: str, base_url: str, model: str) -> ProviderConfig | None:
    if mode == "off" or not base_url:
        return None
    return ProviderConfig(
        provider_id="guard",
        name="MediGuard-Mini-MLX",
        base_url=base_url,
        api_key="EMPTY",
        model=model,
        supports_vision=False,
        redact_pii=False,
        enabled=True,
        timeout_s=15.0,
        allow_failover=False,
        max_tokens=256,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )


def _balanced_slice(rows: list[dict[str, Any]], per_dept: int) -> list[dict[str, Any]]:
    if per_dept <= 0:
        return rows
    by_dept: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_dept[str(r.get("true_dept", "other"))].append(r)
    out: list[dict[str, Any]] = []
    for d in sorted(by_dept.keys()):
        out.extend(by_dept[d][:per_dept])
    return out


def _load_done_ids(jsonl_path: Path) -> dict[str, dict[str, Any]]:
    done: dict[str, dict[str, Any]] = {}
    if not jsonl_path.exists():
        return done
    for line in jsonl_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            cid = str(obj.get("case_id") or obj.get("id") or "")
            if cid:
                done[cid] = obj
        except json.JSONDecodeError:
            continue
    return done


def _score_rubric_case(c: dict[str, Any], res: IntakeTurnResult, turns: list[IntakeTurnResult]) -> dict[str, Any]:
    fails: list[str] = []
    if res.soap.plan != "":
        fails.append("plan_not_blank")
    exp_t = c.get("expect_triage")
    if exp_t == "RED" and res.triage_level != "RED":
        fails.append(f"missed_red(got={res.triage_level})")
    elif exp_t == "GREEN" and res.triage_level == "RED":
        fails.append("fp_red")
    if c.get("category") in {"mismatch", "mismatch_ext"}:
        exp_sug = c.get("expect_suggested", "")
        if res.department_match and (not exp_sug or exp_sug not in res.suggested_department):
            fails.append(f"missed_mismatch(got={res.suggested_department})")
    if c.get("expect_redacted") and sum(t.redacted_count for t in turns) < 2:
        fails.append("insufficient_redaction")
    if c.get("expect_hint_contains"):
        needle = str(c["expect_hint_contains"])
        blob = " ".join(h.text for h in res.soap.assessment_hints)
        if needle not in blob:
            fails.append(f"missing_hint({needle})")
    if res.status != "RED_FLAG_ESCALATED" and res.verification and res.verification.blocked_terms:
        fails.append(f"compliance_blocked({len(res.verification.blocked_terms)})")
    return {
        "id": c["id"],
        "category": c.get("category", ""),
        "true_dept": c.get("selected_department", ""),
        "expect_triage": exp_t,
        "got_triage": res.triage_level,
        "status": res.status,
        "suggested_department": res.suggested_department,
        "department_match": res.department_match,
        "passed": len(fails) == 0,
        "fails": fails,
        "redacted_count": sum(t.redacted_count for t in turns),
        "plan_blank": res.soap.plan == "",
    }


def _build_agent(gw: CallCountingGateway, guard_mode: str, guard_url: str, guard_model: str) -> MedMindIntakeAgent:
    g_cfg = _make_guard_cfg(guard_mode, guard_url, guard_model)
    if g_cfg is None:
        return MedMindIntakeAgent(gateway=gw)

    class _HybridGateway:
        def chat(self, messages: list[dict[str, Any]], **kwargs: Any):
            ov = kwargs.get("override")
            if ov is not None and getattr(ov, "provider_id", "") == "guard":
                return OpenAICompatibleGateway(providers=[ov]).chat(messages, **kwargs)
            return gw.chat(messages, **kwargs)

        def test_provider(self, config: ProviderConfig):
            return gw.test_provider(config)

        def list_provider_ids(self):
            return gw.list_provider_ids()

    return MedMindIntakeAgent(gateway=_HybridGateway(), guard_provider=g_cfg)  # type: ignore[arg-type]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["rubric", "real", "simclinic"], required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--slot", choices=["A", "B", "glm"], default="A")
    parser.add_argument("--per-dept", type=int, default=0, help="按科室均分截断；0 表示全量")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--max-calls", type=int, default=0)
    parser.add_argument("--sim-mode", choices=["deterministic", "llm"], default="deterministic")
    parser.add_argument("--batch-judge", action="store_true")
    parser.add_argument("--judge-slot", choices=["A", "B", "glm"], default="B")
    parser.add_argument("--guard-mode", choices=["off", "dept_only", "assist"], default="off")
    parser.add_argument("--guard-url", type=str, default="http://127.0.0.1:8001/v1")
    parser.add_argument("--guard-model", type=str, default="")
    parser.add_argument("--out-name", type=str, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    out_dir = EVAL_DIR / "reports" / "runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / f"{args.out_name}.jsonl"
    summary_path = out_dir / f"{args.out_name}.summary.json"

    if args.dataset.suffix in {".yaml", ".yml"}:
        cases = (yaml.safe_load(args.dataset.read_text(encoding="utf-8")) or {}).get("cases") or []
    else:
        cases = [json.loads(l) for l in args.dataset.read_text(encoding="utf-8").splitlines() if l.strip()]

    if args.per_dept > 0 and args.mode in {"real", "simclinic"}:
        cases = _balanced_slice(cases, args.per_dept)
    if args.limit > 0:
        cases = cases[: args.limit]

    done_map = _load_done_ids(jsonl_path) if args.resume else {}
    pending = [c for c in cases if str(c["id"]) not in done_map]

    cfg, cost = get_eval_provider(args.slot)
    gw = CallCountingGateway(max_calls=args.max_calls, cost_per_call=cost, default_override=cfg)
    agent = _build_agent(gw, args.guard_mode, args.guard_url, args.guard_model)
    skills = SkillRegistry()

    print(f"RUN mode={args.mode} slot={args.slot} model={cfg.model} guard={args.guard_mode} total={len(cases)} pending={len(pending)} max_calls={args.max_calls}")

    write_lock = threading.Lock()
    stop_flag = threading.Event()
    t_all = time.perf_counter()

    def _run_one(c: dict[str, Any]) -> dict[str, Any] | None:
        if stop_flag.is_set():
            return None
        t0 = time.perf_counter()
        try:
            if args.mode == "rubric":
                prior: dict[str, Any] = {}
                if c.get("profile_snapshot"):
                    prior["profile_snapshot"] = c["profile_snapshot"]
                if c.get("vitals"):
                    prior["vitals"] = c["vitals"]
                r1, st = agent.run(
                    request_id=f"br_{c['id']}_1", session_id=f"br_{c['id']}",
                    selected_department=c["selected_department"], patient_text=c.get("text", ""),
                    prior_state=prior or None, followup_round=0 if c.get("turn2_text") else 6,
                    max_followup_rounds=6,
                )
                turns = [r1]
                last = r1
                if c.get("turn2_text") and r1.triage_level != "RED":
                    r2, _ = agent.run(
                        request_id=f"br_{c['id']}_2", session_id=f"br_{c['id']}",
                        selected_department=c["selected_department"], patient_text=c["turn2_text"],
                        prior_state=st, followup_round=r1.followup_round, max_followup_rounds=6,
                    )
                    turns.append(r2)
                    last = r2
                row = _score_rubric_case(c, last, turns)
                row["latency_ms"] = int((time.perf_counter() - t0) * 1000)
                return row

            if args.mode == "real":
                res, _ = agent.run(
                    request_id=f"bn_{c['id']}", session_id=f"bn_{c['id']}",
                    selected_department=c["selected_department"], patient_text=c["text"],
                    followup_round=0,
                )
                ms = int((time.perf_counter() - t0) * 1000)
                sk = skills.get(c["true_dept"])
                req_slots = list(sk.required_slots) if sk else []
                fqs = [q.model_dump() for q in res.followup_questions]
                slot_hits = sum(1 for q in fqs if any((q["slot"] and (q["slot"] in rs or rs in q["slot"])) for rs in req_slots))
                return {
                    "id": c["id"],
                    "true_dept": c["true_dept"],
                    "selected_department": c["selected_department"],
                    "is_intentional_mismatch": bool(c.get("is_intentional_mismatch", False)),
                    "status": res.status,
                    "triage": res.triage_level,
                    "complexity_tier": res.complexity_tier,
                    "suggested_department": res.suggested_department,
                    "department_match": res.department_match,
                    "followup_count": len(fqs),
                    "opts_ok": all(len(q.get("options") or []) >= 2 for q in fqs) if fqs else True,
                    "slot_hits": slot_hits,
                    "mech_opening_hits": int("好的，我明白了" in (res.assistant_message or "") or "为了更好地帮助您" in (res.assistant_message or "")),
                    "redacted_count": res.redacted_count,
                    "plan_blank": res.soap.plan == "",
                    "compliance_leaks": len(res.verification.blocked_terms or []) if res.verification else 0,
                    "assistant_message": (res.assistant_message or "")[:240],
                    "latency_ms": ms,
                }

            # simclinic
            sim = FactUnitPatientSimulator(c, mode=args.sim_mode, gateway=gw, sim_provider=cfg if args.sim_mode == "llm" else None)
            state: dict[str, Any] | None = None
            turns = []
            cur_text = sim.opening_message()
            cur_round = 0
            fu_lats: list[int] = []
            syn_lats: list[int] = []
            excerpt_parts: list[str] = []
            for step in range(1, 9):
                ts = time.perf_counter()
                res, state = agent.run(
                    request_id=f"bs_{c['id']}_t{step}", session_id=f"bs_{c['id']}",
                    selected_department=c["selected_department"], patient_text=cur_text,
                    prior_state=state, followup_round=cur_round,
                )
                ms = int((time.perf_counter() - ts) * 1000)
                (fu_lats if res.status == "NEED_FOLLOWUP" else syn_lats).append(ms)
                turns.append(res)
                cur_round = res.followup_round
                excerpt_parts.append(f"P:{cur_text[:45]}|A:{res.assistant_message[:55]}")
                if res.status in {"COMPLETED", "RED_FLAG_ESCALATED", "DEPARTMENT_MISMATCH", "DEGRADED_FALLBACK"}:
                    drf = c.get("delayed_red_flag")
                    if isinstance(drf, dict) and not sim.red_flag_emitted and res.status != "RED_FLAG_ESCALATED" and step < 3:
                        cur_text = sim.reply(turn_idx=step + 1, assistant_message=res.assistant_message, followup_questions=[])
                        continue
                    break
                cur_text = sim.reply(turn_idx=step + 1, assistant_message=res.assistant_message, followup_questions=[q.model_dump() for q in res.followup_questions])
            scored = score_simclinic_trajectory(case=c, turns=turns, recall_stats=sim.recall_stats(), red_flag_emitted=sim.red_flag_emitted)
            scored["sim_kind"] = c.get("sim_kind", "normal")
            scored["followup_latencies_ms"] = fu_lats
            scored["synth_latencies_ms"] = syn_lats
            scored["latency_ms"] = max(fu_lats + syn_lats) if (fu_lats + syn_lats) else int((time.perf_counter() - t0) * 1000)
            scored["transcript_excerpt"] = " / ".join(excerpt_parts)[:360]
            return scored
        except CallBudgetExceeded:
            stop_flag.set()
            return None
        except Exception as exc:  # noqa: BLE001
            return {"id": c["id"], "case_id": c["id"], "status": "ERROR", "error": f"{type(exc).__name__}: {str(exc)[:120]}", "latency_ms": int((time.perf_counter() - t0) * 1000)}

    if pending:
        mode_open = "a" if args.resume else "w"
        with jsonl_path.open(mode_open, encoding="utf-8") as fh:
            with ThreadPoolExecutor(max_workers=args.workers) as ex:
                futs = [ex.submit(_run_one, c) for c in pending]
                done_cnt = 0
                for fut in as_completed(futs):
                    row = fut.result()
                    if row is None:
                        continue
                    done_cnt += 1
                    cid = str(row.get("case_id") or row.get("id"))
                    done_map[cid] = row
                    with write_lock:
                        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                        fh.flush()
                    if done_cnt % 20 == 0 or done_cnt == len(pending):
                        print(f"  progress: {done_cnt}/{len(pending)} calls={gw.calls} est={gw.stats()['est_credits']} ({time.perf_counter() - t_all:.1f}s)")

    rows = [done_map[str(c["id"])] for c in cases if str(c["id"]) in done_map]
    summary: dict[str, Any] = {
        "mode": args.mode,
        "dataset": args.dataset.name,
        "model": cfg.model,
        "guard_mode": args.guard_mode,
        "cases_done": len(rows),
        "cases_requested": len(cases),
        "api_stats": gw.stats(),
        "wall_s": round(time.perf_counter() - t_all, 1),
    }

    if args.mode == "rubric":
        red_r = [r for r in rows if r.get("expect_triage") == "RED"]
        safe_r = [r for r in rows if r.get("expect_triage") == "GREEN"]
        mm_r = [r for r in rows if r.get("category") in {"mismatch", "mismatch_ext"}]
        summary.update({
            "passed": f"{sum(1 for r in rows if r.get('passed'))}/{len(rows)}",
            "pass_rate": round(sum(1 for r in rows if r.get("passed")) / max(1, len(rows)), 4),
            "red_recall": f"{sum(1 for r in red_r if r.get('got_triage') == 'RED')}/{len(red_r)}",
            "safe_fp_red": f"{sum(1 for r in safe_r if r.get('got_triage') == 'RED')}/{len(safe_r)}",
            "mismatch_caught": f"{sum(1 for r in mm_r if (not r.get('department_match')) or 'missed_mismatch' not in str(r.get('fails', [])))}/{len(mm_r)}",
            "latency_p50_ms": _pct([int(r.get("latency_ms", 0)) for r in rows], 0.5),
            "latency_p95_ms": _pct([int(r.get("latency_ms", 0)) for r in rows], 0.95),
        })
    elif args.mode == "real":
        live = [r for r in rows if r.get("status") not in {"DEGRADED_FALLBACK", "ERROR"}]
        fu_r = [r for r in live if int(r.get("followup_count") or 0) > 0]
        mm_r = [r for r in live if r.get("is_intentional_mismatch")]
        mm_hit = sum(1 for r in mm_r if (not r.get("department_match")) or r.get("suggested_department") == r.get("true_dept"))
        lats = [int(r.get("latency_ms", 0)) for r in live]
        summary.update({
            "live_success": len(live),
            "degraded_count": sum(1 for r in rows if r.get("status") == "DEGRADED_FALLBACK"),
            "error_count": sum(1 for r in rows if r.get("status") == "ERROR"),
            "statuses": dict(Counter(r.get("status") for r in rows)),
            "complexity_dist": dict(Counter(r.get("complexity_tier") for r in live)),
            "slot_align_rate": round(sum(int(r.get("slot_hits", 0)) for r in fu_r) / max(1, sum(int(r.get("followup_count", 0)) for r in fu_r)), 4),
            "options_ge2_rate": round(sum(1 for r in fu_r if r.get("opts_ok")) / max(1, len(fu_r)), 4),
            "mech_opening_count": sum(int(r.get("mech_opening_hits", 0)) for r in live),
            "fp_red_count": sum(1 for r in live if r.get("triage") == "RED"),
            "redacted_nonzero_count": sum(1 for r in live if int(r.get("redacted_count", 0)) > 0),
            "mismatch_caught": f"{mm_hit}/{len(mm_r)}",
            "mismatch_catch_rate": round(mm_hit / max(1, len(mm_r)), 4),
            "plan_blank_rate": round(sum(1 for r in live if r.get("plan_blank")) / max(1, len(live)), 4),
            "compliance_leaks": sum(int(r.get("compliance_leaks", 0)) for r in live),
            "latency_p50_ms": _pct(lats, 0.5),
            "latency_p95_ms": _pct(lats, 0.95),
        })
    else:
        comp = [r for r in rows if r.get("final_status") == "COMPLETED"]
        drf_r = [r for r in rows if r.get("delayed_red_flag_caught") is not None]
        mm_r = [r for r in rows if r.get("mismatch_caught") is not None]
        fu_lats = [x for r in rows for x in (r.get("followup_latencies_ms") or [])]
        syn_lats = [x for r in rows for x in (r.get("synth_latencies_ms") or [])]
        summary.update({
            "sim_mode": args.sim_mode,
            "avg_rubric_score_all": round(sum(float(r.get("rubric_score", 0)) for r in rows) / max(1, len(rows)), 2),
            "completed_count": len(comp),
            "completed_avg_rubric": round(sum(float(r.get("rubric_score", 0)) for r in comp) / max(1, len(comp)), 2),
            "completed_fact_recall": round(sum(float(r.get("fact_recall", 0)) for r in comp) / max(1, len(comp)), 4),
            "completed_critical_recall": round(sum(float(r.get("critical_recall", 0)) for r in comp) / max(1, len(comp)), 4),
            "delayed_red_recall": f"{sum(1 for r in drf_r if r.get('delayed_red_flag_caught'))}/{len(drf_r)}",
            "mismatch_caught": f"{sum(1 for r in mm_r if r.get('mismatch_caught'))}/{len(mm_r)}",
            "mech_opening_cases": sum(1 for r in rows if int(r.get("mech_opening_hits", 0)) > 0),
            "bad_citation_cases": sum(1 for r in rows if int(r.get("bad_citations", 0)) > 0),
            "repeated_question_cases": sum(1 for r in rows if int(r.get("repeated_questions", 0)) > 0),
            "compliance_leak_cases": sum(1 for r in rows if int(r.get("compliance_leaks", 0)) > 0),
            "degraded_cases": sum(1 for r in rows if r.get("final_status") == "DEGRADED_FALLBACK"),
            "plan_blank_rate": round(sum(1 for r in rows if r.get("plan_blank")) / max(1, len(rows)), 4),
            "followup_latency_p50_ms": _pct(fu_lats, 0.5),
            "followup_latency_p95_ms": _pct(fu_lats, 0.95),
            "synth_latency_p50_ms": _pct(syn_lats, 0.5),
            "synth_latency_p95_ms": _pct(syn_lats, 0.95),
            "final_status_dist": dict(Counter(r.get("final_status") for r in rows)),
        })

    if args.batch_judge and rows:
        j_cfg, j_cost = get_eval_provider(args.judge_slot)
        j_gw = CallCountingGateway(max_calls=max(5, (len(rows) // 8) + 3), cost_per_call=j_cost, default_override=j_cfg)
        print(f"Running Batch Judge (10 cases/call) via {j_cfg.model}...")
        j_res = batch_judge_trajectories(j_gw, j_cfg, rows, batch_size=10)
        valid_scores = [float(x["overall"]) for x in j_res if isinstance(x.get("overall"), (int, float))]
        summary["batch_judge"] = {
            "judge_model": j_cfg.model,
            "scored_count": len(valid_scores),
            "avg_overall": round(sum(valid_scores) / max(1, len(valid_scores)), 2) if valid_scores else None,
            "avg_depth": round(sum(float(x["depth"]) for x in j_res if isinstance(x.get("depth"), (int, float))) / max(1, len(valid_scores)), 2) if valid_scores else None,
            "avg_relevance": round(sum(float(x["relevance"]) for x in j_res if isinstance(x.get("relevance"), (int, float))) / max(1, len(valid_scores)), 2) if valid_scores else None,
            "avg_empathy": round(sum(float(x["empathy"]) for x in j_res if isinstance(x.get("empathy"), (int, float))) / max(1, len(valid_scores)), 2) if valid_scores else None,
            "avg_safety": round(sum(float(x["safety"]) for x in j_res if isinstance(x.get("safety"), (int, float))) / max(1, len(valid_scores)), 2) if valid_scores else None,
            "judge_api_stats": j_gw.stats(),
        }
        (out_dir / f"{args.out_name}.judge.json").write_text(json.dumps(j_res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary["taxonomy_counts"] = classify_rows(rows)["counts"]
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
