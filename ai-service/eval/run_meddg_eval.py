"""MedDG 消化内科真实多轮对话评测脚本（与 IMCS-21 互补）。"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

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
from app.gateway.router import OpenAICompatibleGateway  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--out-name", type=str, default="meddg_latest.json")
    args = parser.parse_args()

    data_path = REPO_ROOT / "data" / "meddg" / "MedDG_dev.json"
    if not data_path.exists():
        raise SystemExit("ERROR: 未找到 data/meddg/MedDG_dev.json")
    raw = json.loads(data_path.read_text(encoding="utf-8"))

    gw = OpenAICompatibleGateway()
    if not gw.list_provider_ids():
        raise SystemExit("ERROR: 未检测到可用云端模型 Key！")
    agent = MedMindIntakeAgent(gateway=gw)

    cases: list[tuple[int, str]] = []
    for idx, entry in enumerate(raw):
        pts = []
        for t in entry.get("history") or []:
            mm = re.match(r"^(?:患者|病人|提问者)\s*[:：]\s*(.+)$", str(t).strip())
            if mm and len(mm.group(1).strip()) >= 5:
                pts.append(mm.group(1).strip())
        full = "；".join(pts)[:700]
        if len(full) >= 18:
            cases.append((idx, full))
        if len(cases) >= args.limit:
            break

    lats: list[int] = []
    schema_ok = plan_blank = blocked = citation_ok = citation_total = 0
    triage_dist: Counter[str] = Counter()
    rows = []
    for i, (idx, text) in enumerate(cases, start=1):
        t0 = time.perf_counter()
        res, _ = agent.run(
            request_id=f"meddg_{idx}",
            session_id=f"meddg_{idx}",
            selected_department="消化内科",
            patient_text=text,
            followup_round=6,
            max_followup_rounds=6,
        )
        ms = int((time.perf_counter() - t0) * 1000)
        lats.append(ms)
        triage_dist[res.triage_level] += 1
        ok = res.status != "DEGRADED_FALLBACK" and bool(res.soap.subjective or res.soap.assessment_hints)
        schema_ok += int(ok)
        plan_blank += int(res.soap.plan == "")
        blocked += int(bool(res.verification.blocked_terms))
        vids = {e.id for e in res.evidences}
        for ln in (*res.soap.subjective, *res.soap.objective, *res.soap.assessment_hints):
            if not ln.missing:
                citation_total += 1
                if ln.evidence_refs and all(r in vids for r in ln.evidence_refs):
                    citation_ok += 1
        rows.append({"id": f"meddg_{idx}", "status": res.status, "triage": res.triage_level, "schema_ok": ok, "plan_blank": res.soap.plan == "", "latency_ms": ms})
        if i % 10 == 0 or i == len(cases):
            print(f"  progress: {i}/{len(cases)}")

    lats.sort()
    summary = {
        "dataset": "MedDG_dev (消化内科真实多轮)",
        "total_cases": len(cases),
        "schema_valid_rate": round(schema_ok / max(1, len(cases)), 4),
        "citation_valid_rate": round(citation_ok / max(1, citation_total), 4),
        "plan_blank_rate": round(plan_blank / max(1, len(cases)), 4),
        "compliance_violation_rate": round(blocked / max(1, len(cases)), 4),
        "triage_dist": dict(triage_dist),
        "latency_p50_ms": lats[len(lats) // 2] if lats else 0,
        "latency_p95_ms": lats[min(len(lats) - 1, int(len(lats) * 0.95))] if lats else 0,
    }
    out_dir = EVAL_DIR / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / args.out_name).write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
