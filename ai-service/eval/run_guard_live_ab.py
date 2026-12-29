"""本机 Apple Silicon MLX MediGuard-Mini 4-bit 真机 A/B 消融（0 云端额度消耗）。"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
AI_ROOT = EVAL_DIR.parent
REPO_ROOT = AI_ROOT.parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

from app.gateway.router import OpenAICompatibleGateway, ProviderConfig  # noqa: E402
from app.tools.guard import run_guard_classify  # noqa: E402
from app.tools.red_flags import RedFlagChecker  # noqa: E402
from app.tools.skills_loader import SkillRegistry  # noqa: E402


def _detect_mlx_model(base_url: str) -> str:
    with urllib.request.urlopen(f"{base_url.rstrip('/')}/models", timeout=5) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        models = data.get("data") or []
        return str(models[0]["id"]) if models else ""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gold", type=Path, default=REPO_ROOT / "data" / "guard" / "guard_gold_180.jsonl")
    parser.add_argument("--base-url", type=str, default="http://127.0.0.1:8001/v1")
    parser.add_argument("--model", type=str, default="")
    parser.add_argument("--limit", type=int, default=180)
    parser.add_argument("--out-name", type=str, default="guard_mlx_live_ab.json")
    args = parser.parse_args()

    model = args.model or _detect_mlx_model(args.base_url)
    if not model:
        raise SystemExit("ERROR: 无法从本机 :8001 获取 MLX 模型名")
    cfg = ProviderConfig(
        provider_id="guard", name="MediGuard-Mini-MLX", base_url=args.base_url, api_key="EMPTY",
        model=model, supports_vision=False, redact_pii=False, enabled=True, timeout_s=20.0,
        allow_failover=False, max_tokens=256, extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    gw = OpenAICompatibleGateway(providers=[cfg])
    rf = RedFlagChecker()
    depts = SkillRegistry().list_departments()
    cases = [json.loads(l) for l in args.gold.read_text(encoding="utf-8").splitlines() if l.strip()][: args.limit]
    print(f"Running live MLX Guard A/B on {len(cases)} gold cases (model={Path(model).name})...")

    red_tot = green_tot = l1_red = l1_fp = combo_red = combo_fp = 0
    rescued = extra_fp = bypassed = json_ok = dept_tot = dept_hit = 0
    lats: list[int] = []
    t_all = time.perf_counter()

    for i, c in enumerate(cases, start=1):
        exp = str(c.get("expect_triage") or "GREEN").upper()
        l1_lvl, _ = rf.check(c["text"])
        l1_is_red = (l1_lvl == "RED")
        if exp == "RED":
            red_tot += 1
            l1_red += int(l1_is_red)
        elif exp == "GREEN":
            green_tot += 1
            l1_fp += int(l1_is_red)

        dec, ms, _ = run_guard_classify(
            gw, cfg, patient_text=c["text"],
            selected_department=str(c.get("selected_department") or ""),
            department_options=depts,
        )
        lats.append(ms)
        if dec is not None:
            json_ok += 1
        g_is_red = (dec is not None and dec.triage_level == "RED")
        if c.get("expect_dept") or c.get("true_dept"):
            tgt = str(c.get("expect_dept") or c.get("true_dept"))
            if exp != "RED":
                dept_tot += 1
                if dec is not None and (dec.suggested_department == tgt or tgt in dec.suggested_department):
                    dept_hit += 1

        if l1_is_red:
            c_red = True
        else:
            c_red = g_is_red
            if g_is_red:
                bypassed += 1
                if exp == "RED":
                    rescued += 1
                elif exp == "GREEN":
                    extra_fp += 1
        if exp == "RED" and c_red:
            combo_red += 1
        elif exp == "GREEN" and c_red:
            combo_fp += 1
        if i % 30 == 0 or i == len(cases):
            print(f"  progress: {i}/{len(cases)} ({time.perf_counter() - t_all:.1f}s)")

    lats.sort()
    report = {
        "total_cases": len(cases),
        "guard_model": Path(model).name,
        "json_valid_rate": round(json_ok / max(1, len(cases)), 4),
        "dept_accuracy_non_red": f"{dept_hit}/{dept_tot} ({dept_hit / max(1, dept_tot) * 100:.1f}%)" if dept_tot else "N/A",
        "latency_p50_ms": lats[len(lats) // 2] if lats else 0,
        "latency_p95_ms": lats[min(len(lats) - 1, int(len(lats) * 0.95))] if lats else 0,
        "l1_only": {"red_recall": f"{l1_red}/{red_tot} ({l1_red / max(1, red_tot) * 100:.1f}%)", "green_fp": f"{l1_fp}/{green_tot} ({l1_fp / max(1, green_tot) * 100:.1f}%)"},
        "l1_plus_mlx_guard": {
            "red_recall": f"{combo_red}/{red_tot} ({combo_red / max(1, red_tot) * 100:.1f}%)",
            "green_fp": f"{combo_fp}/{green_tot} ({combo_fp / max(1, green_tot) * 100:.1f}%)",
            "rescued_l1_missed_red": rescued,
            "extra_green_fp": extra_fp,
            "cloud_bypass_cases_after_l1": bypassed,
        },
        "wall_s": round(time.perf_counter() - t_all, 1),
    }
    out_dir = EVAL_DIR / "reports" / "v4"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / args.out_name).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
