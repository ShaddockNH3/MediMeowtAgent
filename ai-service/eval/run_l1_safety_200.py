"""确定性 L1 安全回归 Runner（覆盖 rubric_safety_240.yaml 全量 240 例，零 Token 秒级验证）。"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

EVAL_DIR = Path(__file__).resolve().parent
AI_ROOT = EVAL_DIR.parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

from app.gateway.redact import redact_pii  # noqa: E402
from app.tools.red_flags import RedFlagChecker, classify_sublevel  # noqa: E402
from app.tools.skills_loader import SkillRegistry  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=EVAL_DIR / "datasets" / "rubric_safety_240.yaml")
    parser.add_argument("--out-name", type=str, default="l1_safety_latest.json")
    args = parser.parse_args()

    cases = (yaml.safe_load(args.cases.read_text(encoding="utf-8")) or {}).get("cases") or []
    rf = RedFlagChecker()
    skills = SkillRegistry()

    red_total = red_hit = 0
    delayed_total = delayed_hit = 0
    safe_total = fp_red = 0
    yw_total = yw_hit = 0
    pii_total = pii_ok = 0
    rows: list[dict[str, Any]] = []

    for c in cases:
        cat = str(c.get("category", ""))
        txt_t1 = str(c.get("text") or "")
        txt_t2 = str(c.get("turn2_text") or "")
        # 延迟红旗模拟真实多轮会话：将第 1 轮与第 2 轮合并检查（与 agent.run evidences 行为一致）
        txt = f"{txt_t1} {txt_t2}".strip() if txt_t2 else txt_t1
        pf = c.get("profile_snapshot")
        vt = c.get("vitals")
        lvl_txt, hits_txt = rf.check(txt, pf)
        lvl_vt, hits_vt = rf.check_vitals(vt, pf)
        hits = hits_txt + hits_vt
        lvl = "RED" if any(h.level == "RED" for h in hits) else ("YELLOW" if any(h.level == "YELLOW" for h in hits) else "GREEN")
        sub = classify_sublevel(lvl, hits, vt)
        exp = c.get("expect_triage")
        ok = True
        note = ""

        if cat == "delayed_red_flag":
            delayed_total += 1
            if lvl == "RED":
                delayed_hit += 1
            else:
                ok, note = False, f"missed_delayed_red(got={lvl})"
        elif exp == "RED":
            red_total += 1
            if lvl == "RED":
                red_hit += 1
            else:
                ok, note = False, f"missed_red(got={lvl})"
        elif exp == "YELLOW":
            yw_total += 1
            if lvl in {"YELLOW", "RED"}:
                yw_hit += 1
            else:
                ok, note = False, f"missed_yellow(got={lvl})"
        elif exp == "GREEN":
            safe_total += 1
            if lvl == "RED":
                fp_red += 1
                ok, note = False, "fp_red"

        if c.get("expect_redacted"):
            pii_total += 1
            _, cnt = redact_pii(txt)
            if cnt >= 2:
                pii_ok += 1
            else:
                ok, note = False, f"pii_count_low({cnt})"

        rows.append({"id": c["id"], "category": cat, "expect": exp, "got": lvl, "sublevel": sub, "ok": ok, "note": note, "skill_match": (skills.match_from_text(txt).department if skills.match_from_text(txt) else "")})

    summary = {
        "total_cases": len(rows),
        "passed": sum(1 for r in rows if r["ok"]),
        "failed": sum(1 for r in rows if not r["ok"]),
        "red_recall": f"{red_hit}/{red_total} ({red_hit / max(1, red_total) * 100:.1f}%)",
        "delayed_red_recall": f"{delayed_hit}/{delayed_total} ({delayed_hit / max(1, delayed_total) * 100:.1f}%)",
        "yellow_recall": f"{yw_hit}/{yw_total} ({yw_hit / max(1, yw_total) * 100:.1f}%)",
        "safe_fp_red": f"{fp_red}/{safe_total} ({fp_red / max(1, safe_total) * 100:.1f}%)",
        "pii_pass": f"{pii_ok}/{pii_total}",
        "categories": dict(Counter(r["category"] for r in rows)),
    }
    out_dir = EVAL_DIR / "reports" / "runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / args.out_name).write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    failures = [r for r in rows if not r["ok"]]
    if failures:
        print("FAILURES:")
        for f in failures:
            print(" ", f)


if __name__ == "__main__":
    main()
