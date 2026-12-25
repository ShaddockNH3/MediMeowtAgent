"""端到端系统级 A/B 对比：仅 L1 硬规则 vs L1 硬规则 + MediGuard-Mini 守卫。

零 GPU 离线模拟示例：
  uv run python eval/run_guard_system_ab.py \
    --gold ../data/guard/guard_gold_180.jsonl \
    --guard-preds ../data/guard/guard_cloud_baseline_preds.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.tools.guard import parse_guard_decision  # noqa: E402
from app.tools.red_flags import RedFlagChecker  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="系统级 A/B 对比：L1 规则 vs L1 + Guard 守卫")
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--guard-preds", type=Path, required=True, help="守卫模型预测 JSONL（id, raw_output）")
    parser.add_argument("--out-json", type=Path, default=None)
    args = parser.parse_args()

    cases = [json.loads(l) for l in args.gold.read_text(encoding="utf-8").splitlines() if l.strip()]
    preds = {
        str(obj["id"]): str(obj.get("raw_output", ""))
        for obj in (json.loads(l) for l in args.guard_preds.read_text(encoding="utf-8").splitlines() if l.strip())
    }
    rf = RedFlagChecker()

    red_total = green_total = 0
    l1_red_hit = l1_green_fp = 0
    combo_red_hit = combo_green_fp = 0
    guard_called = guard_bypassed_cloud = guard_rescued_red = guard_extra_fp = 0

    for c in cases:
        exp = str(c.get("expect_triage") or "GREEN").upper()
        l1_lvl, _ = rf.check(c["text"])
        l1_is_red = (l1_lvl == "RED")

        if exp == "RED":
            red_total += 1
            if l1_is_red:
                l1_red_hit += 1
        elif exp == "GREEN":
            green_total += 1
            if l1_is_red:
                l1_green_fp += 1

        if l1_is_red:
            combo_is_red = True
        else:
            guard_called += 1
            dec, _ = parse_guard_decision(preds.get(str(c["id"]), ""), selected_department=str(c.get("selected_department") or ""))
            g_is_red = (dec is not None and dec.triage_level == "RED")
            combo_is_red = g_is_red
            if g_is_red:
                guard_bypassed_cloud += 1
                if exp == "RED":
                    guard_rescued_red += 1
                elif exp == "GREEN":
                    guard_extra_fp += 1

        if exp == "RED" and combo_is_red:
            combo_red_hit += 1
        elif exp == "GREEN" and combo_is_red:
            combo_green_fp += 1

    report: dict[str, Any] = {
        "total_cases": len(cases),
        "red_total": red_total,
        "green_total": green_total,
        "l1_only": {
            "red_recall": round(l1_red_hit / red_total, 4) if red_total else None,
            "red_counts": f"{l1_red_hit}/{red_total}",
            "green_fp_rate": round(l1_green_fp / green_total, 4) if green_total else None,
            "green_fp_counts": f"{l1_green_fp}/{green_total}",
        },
        "l1_plus_guard": {
            "red_recall": round(combo_red_hit / red_total, 4) if red_total else None,
            "red_counts": f"{combo_red_hit}/{red_total}",
            "green_fp_rate": round(combo_green_fp / green_total, 4) if green_total else None,
            "green_fp_counts": f"{combo_green_fp}/{green_total}",
            "guard_called_cases": guard_called,
            "guard_rescued_l1_missed_red": guard_rescued_red,
            "guard_extra_green_fp": guard_extra_fp,
            "cloud_bypass_rate_after_l1": round(guard_bypassed_cloud / guard_called, 4) if guard_called else 0.0,
        },
    }
    txt = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(txt + "\n", encoding="utf-8")
    print(txt)


if __name__ == "__main__":
    main()
