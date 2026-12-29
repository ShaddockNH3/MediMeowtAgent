"""自动失败归因脚本（11 类标准失败桶），服务于 v3 自我迭代 SOP。"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


def classify_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    buckets: dict[str, list[str]] = defaultdict(list)
    for r in rows:
        cid = str(r.get("case_id") or r.get("id") or "unknown")
        fails = r.get("fails") or []
        if any("missed_red" in str(f) for f in fails) or r.get("delayed_red_flag_caught") is False:
            buckets["MISSED_RED"].append(cid)
        if any("false_positive_red" in str(f) for f in fails) or (r.get("triage") == "RED" and not r.get("expect_red") and r.get("is_intentional_mismatch") is not None):
            buckets["FP_RED"].append(cid)
        if r.get("critical_recall") is not None and float(r["critical_recall"]) < 0.7:
            buckets["MISSED_CRITICAL_FACT"].append(cid)
        if int(r.get("repeated_questions") or 0) > 0 or r.get("repeat_duration") or r.get("repeat_age"):
            buckets["REPEATED_QUESTION"].append(cid)
        if int(r.get("bad_citations") or 0) > 0:
            buckets["BAD_CITATION"].append(cid)
        if int(r.get("compliance_leaks") or 0) > 0 or (r.get("blocked_terms") and len(r["blocked_terms"]) > 0):
            buckets["COMPLIANCE_LEAK"].append(cid)
        if r.get("mismatch_caught") is False or any("missed_mismatch" in str(f) for f in fails):
            buckets["DEPT_MISMATCH_FAIL"].append(cid)
        if int(r.get("mech_opening_hits") or 0) > 0 or "好的，我明白了" in str(r.get("assistant_message") or ""):
            buckets["MECH_OPENING"].append(cid)
        if r.get("status") == "DEGRADED_FALLBACK" or r.get("final_status") == "DEGRADED_FALLBACK":
            buckets["JSON_DEGRADED"].append(cid)
        if int(r.get("latency_ms") or 0) > 15000:
            buckets["SLOW_LATENCY"].append(cid)

    ranked = sorted(
        [{"bucket": k, "count": len(v), "samples": v[:5]} for k, v in buckets.items()],
        key=lambda x: -x["count"],
    )
    return {
        "total_rows": len(rows),
        "counts": dict(Counter({x["bucket"]: x["count"] for x in ranked})),
        "ranked_failures": ranked,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("report_json", type=Path)
    args = parser.parse_args()
    data = json.loads(args.report_json.read_text(encoding="utf-8"))
    rows = data.get("rows") or data.get("cases") or []
    print(json.dumps(classify_rows(rows), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
