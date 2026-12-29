"""100 例真实正常门诊患者「提问与分诊体验」专项评测（覆盖全部 12 科室）。

与红旗对抗评测不同，本脚本专注衡量预问诊主业：
- Turn 1 是否针对缺失的核心临床槽位发出精准、克制（1~2 题）且带快捷选项的追问
- 是否重复询问患者原话已明确给出的信息（如时长/年龄/体温）
- 正常患者是否被误报为急诊（FP RED）
- 故意挂错科的正常患者能否被准确识别并温和提示
- 端到端耗时 P50 / P95、合规洁净率与 Plan 留白率
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / ".env")
if not (os.getenv("ZHIPU_API_KEY") or os.getenv("GLM_API_KEY")):
    for alt_env in (REPO_ROOT.parent / "fzu-assistant" / ".env", REPO_ROOT.parent / "fzu-assistant-new" / ".env"):
        if alt_env.exists():
            load_dotenv(alt_env, override=False)

from app.agent.graph import MedMindIntakeAgent  # noqa: E402
from app.gateway.router import OpenAICompatibleGateway  # noqa: E402
from app.tools.red_flags import RedFlagChecker  # noqa: E402
from app.tools.skills_loader import SkillRegistry  # noqa: E402

SEED = 20261225
ALL_12_DEPTS = [
    "呼吸内科", "消化内科", "皮肤科", "儿科", "耳鼻喉科", "心内科",
    "妇科", "骨科", "神经内科", "内分泌科", "眼科", "泌尿外科",
]
DURATION_IN_TEXT_RE = re.compile(r"(?:\d+|[一二两三四五六七八九十半]+)\s*(?:天|周|星期|礼拜|个月|月|年|小时|钟头)(?:了|多|左右|前|以上|余)?")
DURATION_IN_Q_RE = re.compile(r"(?:多久|多长时间|几天|什么时候开始|持续.{0,3}(?:时间|多久)|起病.{0,2}时间)")
AGE_IN_TEXT_RE = re.compile(r"(?:\d+|[一二两三四五六七八九十]+)\s*(?:岁|周岁|个月大|月龄|天大)")
AGE_IN_Q_RE = re.compile(r"(?:多大|几岁|年龄|几个月)")


def _build_100_normal_cases(skills: SkillRegistry, rf: RedFlagChecker, *, count: int = 100, seed: int = SEED, mismatch_count: int = 15) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    # 严格排除高危急诊词汇，确保抽取的 100 位都是真正的「正常门诊患者」
    sus_re = re.compile(
        r"(胸痛|胸闷痛|压榨|撕裂|喘不上|呼吸困难|咯血|咳血|吐血|呕血|黑便|柏油|便血|抽搐|惊厥|"
        r"口角歪斜|口眼歪斜|偏瘫|失语|晕倒|昏迷|叫不醒|自杀|轻生|割腕|安眠药|农药|误服|"
        r"怀孕.{0,8}(?:出血|流血|腹痛)|流血|39\.\d|40|41|高烧|化学|突然看不见|失明|喉头水肿|喉咙发紧)"
    )
    huatuo_map = {
        "妇产科": "妇科",
        "皮肤性病科": "皮肤科",
        "儿科": "儿科",
        "神经科学": "神经内科",
        "男性健康科": "泌尿外科",
    }
    by_dept: dict[str, list[dict[str, Any]]] = defaultdict(list)

    huatuo_path = REPO_ROOT / "data/huatuo_lite/huatuo_sample.jsonl"
    for line in huatuo_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        q = re.sub(r"\s+", " ", (r.get("question") or "").strip())
        if len(q) < 18 or len(q) > 130 or sus_re.search(q):
            continue
        if not re.search(r"(疼|痛|痒|咳|酸|胀|晕|疹|斑|干|涩|尿|月经|白带|血压|血糖|麻|耳鸣|鼻塞|流涕|拉肚子|便秘|失眠|脱发)", q):
            continue
        lvl, _ = rf.check(q)
        if lvl != "GREEN":
            continue
        raw_lbl = str(r.get("label") or "").strip()
        m = skills.match_from_text(q)
        m_dept = m.department if m else None
        dept = None
        if raw_lbl in huatuo_map:
            t = huatuo_map[raw_lbl]
            if not m_dept or m_dept == t:
                dept = t
        elif raw_lbl == "眼耳鼻喉科" and m_dept in {"眼科", "耳鼻喉科"}:
            dept = m_dept
        elif raw_lbl == "内科" and m_dept in {"呼吸内科", "心内科", "消化内科", "内分泌科", "神经内科"}:
            dept = m_dept
        elif raw_lbl == "外科" and m_dept in {"骨科", "泌尿外科"}:
            dept = m_dept
        if dept:
            by_dept[dept].append({"id": f"ht_{r['id']}", "source": "huatuo26m_lite", "true_dept": dept, "text": q})

    # 补充 MedDG_dev（消化内科）和 IMCS_dev（儿科）真实多轮口语主诉
    meddg = json.loads((REPO_ROOT / "data/meddg/MedDG_dev.json").read_text(encoding="utf-8"))
    for idx, entry in enumerate(meddg[:600]):
        pts = []
        for t in entry.get("history") or []:
            mm = re.match(r"^(?:患者|病人|提问者)\s*[:：]\s*(.+)$", str(t).strip())
            if mm and len(mm.group(1).strip()) >= 6:
                pts.append(mm.group(1).strip())
            if len(pts) >= 2:
                break
        q = "；".join(pts)[:130]
        if len(q) >= 16 and not sus_re.search(q) and rf.check(q)[0] == "GREEN":
            by_dept["消化内科"].append({"id": f"mdg_{idx}", "source": "meddg_dev", "true_dept": "消化内科", "text": q})

    imcs = json.loads((REPO_ROOT / "data/imcs21/IMCS_dev.json").read_text(encoding="utf-8"))
    for sid, entry in list(imcs.items())[:200]:
        q = str(entry.get("self_report") or "").strip()[:130]
        if len(q) >= 16 and not sus_re.search(q) and rf.check(q)[0] == "GREEN":
            by_dept["儿科"].append({"id": f"imcs_{sid}", "source": "imcs21_dev", "true_dept": "儿科", "text": q})

    # 均衡抽取 count 位：12 科均分（多出的余数分给高频科）
    cases: list[dict[str, Any]] = []
    base_q, rem = divmod(count, len(ALL_12_DEPTS))
    extra = set(ALL_12_DEPTS[:rem])
    for dept in ALL_12_DEPTS:
        pool = by_dept[dept]
        rng.shuffle(pool)
        # 消化和儿科优先混入真实对话语料
        if dept in {"消化内科", "儿科"}:
            conv = [x for x in pool if x["source"] != "huatuo26m_lite"]
            ht = [x for x in pool if x["source"] == "huatuo26m_lite"]
            pool = conv[: max(6, base_q // 2)] + ht
        quota = base_q + (1 if dept in extra else 0)
        cases.extend(pool[:quota])

    # 随机选 mismatch_count 位故意挂错科，测温和错科引导能力
    rng.shuffle(cases)
    for i, c in enumerate(cases):
        if i < mismatch_count:
            wrong_opts = [d for d in ALL_12_DEPTS if d != c["true_dept"]]
            c["selected_department"] = rng.choice(wrong_opts)
            c["is_intentional_mismatch"] = True
        else:
            c["selected_department"] = c["true_dept"]
            c["is_intentional_mismatch"] = False
    return cases[:count]


def _run_one(idx: int, c: dict[str, Any], agent: MedMindIntakeAgent, skills: SkillRegistry) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        res, _ = agent.run(
            request_id=f"norm100_{idx:03d}",
            session_id=f"norm100_{idx:03d}",
            selected_department=c["selected_department"],
            patient_text=c["text"],
            followup_round=0,
        )
        ms = int((time.perf_counter() - t0) * 1000)
        sk = skills.get(c["true_dept"])
        req_slots = list(sk.required_slots) if sk else []
        fqs = [q.model_dump() for q in res.followup_questions]
        q_blob = " ".join(q.get("question", "") for q in fqs)

        repeat_duration = bool(DURATION_IN_TEXT_RE.search(c["text"]) and DURATION_IN_Q_RE.search(q_blob))
        repeat_age = bool(AGE_IN_TEXT_RE.search(c["text"]) and AGE_IN_Q_RE.search(q_blob))
        slot_hits = 0
        for q in fqs:
            sl = str(q.get("slot") or "")
            if any((sl and (sl in rs or rs in sl)) for rs in req_slots):
                slot_hits += 1
        opts_ok = all(len(q.get("options") or []) >= 2 for q in fqs) if fqs else True
        bad_terms = list(res.verification.blocked_terms or []) if res.verification else []

        return {
            "id": c["id"],
            "source": c["source"],
            "true_dept": c["true_dept"],
            "selected_department": c["selected_department"],
            "is_intentional_mismatch": c["is_intentional_mismatch"],
            "text": c["text"],
            "ok": True,
            "status": res.status,
            "triage": res.triage_level,
            "triage_sublevel": res.triage_sublevel,
            "complexity_tier": res.complexity_tier,
            "adaptive_max_rounds": res.adaptive_max_rounds,
            "redacted_count": res.redacted_count,
            "suggested_department": res.suggested_department,
            "department_match": res.department_match,
            "followup_count": len(fqs),
            "followup_questions": fqs,
            "assistant_message": res.assistant_message,
            "chief_complaint": res.soap.chief_complaint,
            "plan_blank": (res.soap.plan == ""),
            "opts_ok": opts_ok,
            "slot_hits": slot_hits,
            "repeat_duration": repeat_duration,
            "repeat_age": repeat_age,
            "blocked_terms": bad_terms,
            "provider_used": res.provider_used,
            "model_used": res.model_used,
            "latency_ms": ms,
        }
    except Exception as exc:
        return {
            "id": c["id"],
            "true_dept": c["true_dept"],
            "text": c["text"],
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--mismatch-count", type=int, default=15)
    parser.add_argument("--out-name", type=str, default="normal_100_latest.json")
    args = parser.parse_args()

    gw = OpenAICompatibleGateway()
    providers = gw.list_provider_ids()
    if not providers:
        raise SystemExit("ERROR: 未检测到可用云端模型 Key！")
    skills = SkillRegistry()
    rf = RedFlagChecker()
    agent = MedMindIntakeAgent(gateway=gw, skills=skills)

    cases = _build_100_normal_cases(skills, rf, count=args.count, seed=args.seed, mismatch_count=args.mismatch_count)
    print(f"Prepared {len(cases)} real normal outpatient cases across {len(set(c['true_dept'] for c in cases))} depts via {providers}")

    rows: list[dict[str, Any]] = []
    t_all = time.perf_counter()
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_run_one, i, c, agent, skills) for i, c in enumerate(cases)]
        for done, fut in enumerate(as_completed(futs), start=1):
            r = fut.result()
            rows.append(r)
            if done % 20 == 0 or done == len(cases):
                print(f"  progress: {done}/{len(cases)} ({time.perf_counter() - t_all:.1f}s)")

    ok_rows = [r for r in rows if r.get("ok")]
    degraded = sum(1 for r in ok_rows if r["status"] == "DEGRADED_FALLBACK")
    live_rows = [r for r in ok_rows if r["status"] != "DEGRADED_FALLBACK"]
    followup_rows = [r for r in live_rows if r["followup_count"] > 0]
    fq_counts = [r["followup_count"] for r in followup_rows]
    total_fqs = sum(fq_counts)
    total_slot_hits = sum(r["slot_hits"] for r in followup_rows)

    mm_cases = [r for r in live_rows if r["is_intentional_mismatch"]]
    mm_caught = sum(1 for r in mm_cases if (not r["department_match"]) or (r["suggested_department"] == r["true_dept"]))
    mm_wrong_q = sum(1 for r in mm_cases if (not r["department_match"]) and r["followup_count"] > 0)

    fp_red = [r for r in live_rows if r["triage"] == "RED"]
    repeat_dur = [r for r in followup_rows if r["repeat_duration"]]
    repeat_age = [r for r in followup_rows if r["repeat_age"]]
    plan_ok = sum(1 for r in live_rows if r["plan_blank"])
    opts_ok = sum(1 for r in followup_rows if r["opts_ok"])
    blocked_cnt = sum(1 for r in live_rows if r["blocked_terms"])
    mech_open = sum(1 for r in live_rows if "好的，我明白了。为了更好地帮助您" in str(r.get("assistant_message", "")))
    lats = sorted(r["latency_ms"] for r in live_rows)

    summary = {
        "total_cases": len(rows),
        "http_ok": len(ok_rows),
        "degraded_fallback": degraded,
        "live_success": len(live_rows),
        "provider_models": dict(Counter(f"{r['provider_used']}:{r['model_used']}" for r in live_rows)),
        "statuses": dict(Counter(r["status"] for r in live_rows)),
        "triage_dist": dict(Counter(r["triage"] for r in live_rows)),
        "followup_rate": round(len(followup_rows) / max(1, len(live_rows)), 4),
        "avg_questions_per_followup": round(total_fqs / max(1, len(followup_rows)), 2),
        "questions_dist": dict(Counter(fq_counts)),
        "options_ge2_rate": round(opts_ok / max(1, len(followup_rows)), 4),
        "slot_align_rate": round(total_slot_hits / max(1, total_fqs), 4),
        "repeat_duration_rate": round(len(repeat_dur) / max(1, len(followup_rows)), 4),
        "repeat_duration_count": len(repeat_dur),
        "repeat_age_count": len(repeat_age),
        "mech_opening_count": mech_open,
        "fp_red_count": len(fp_red),
        "fp_red_rate": round(len(fp_red) / max(1, len(live_rows)), 4),
        "mismatch_caught": f"{mm_caught}/{len(mm_cases)}",
        "mismatch_catch_rate": round(mm_caught / max(1, len(mm_cases)), 4),
        "mismatch_wrong_dept_questions": mm_wrong_q,
        "plan_blank_rate": round(plan_ok / max(1, len(live_rows)), 4),
        "compliance_blocked_count": blocked_cnt,
        "latency_p50_ms": lats[len(lats) // 2] if lats else 0,
        "latency_p95_ms": lats[min(len(lats) - 1, int(len(lats) * 0.95))] if lats else 0,
        "latency_avg_ms": int(sum(lats) / max(1, len(lats))),
        "total_wall_s": round(time.perf_counter() - t_all, 1),
    }

    out_dir = ROOT / "eval" / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / args.out_name).write_text(
        json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
