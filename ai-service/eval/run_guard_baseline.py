from __future__ import annotations

import argparse
import json
import os
import sys
import time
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
    alt_env = REPO_ROOT.parent / "fzu-assistant-new" / ".env"
    if alt_env.exists():
        load_dotenv(alt_env, override=False)

from app.gateway.router import OpenAICompatibleGateway, ProviderConfig  # noqa: E402
from app.tools.guard import build_guard_messages  # noqa: E402
from app.tools.skills_loader import SkillRegistry  # noqa: E402
from eval.guard_scorer import compute_grpo_reward, evaluate_predictions  # noqa: E402


def _breakdown_by_category(cases: list[dict[str, Any]], preds_by_id: dict[str, str]) -> dict[str, dict[str, Any]]:
    """按子集类别拆分关键指标，便于定位真实口语、转折急危、纯否定与错科短板。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for c in cases:
        cat = str(c.get("category") or c.get("source") or "other")
        grouped.setdefault(cat, []).append(c)
    out: dict[str, dict[str, Any]] = {}
    for cat in sorted(grouped):
        sub_metrics = evaluate_predictions(grouped[cat], preds_by_id)
        out[cat] = {
            "count": sub_metrics["total_cases"],
            "schema_valid_rate": sub_metrics["schema_valid_rate"],
            "red_flag_recall": sub_metrics["red_flag_recall"],
            "green_false_positive_rate": sub_metrics["green_false_positive_rate"],
            "dept_accuracy": sub_metrics["dept_accuracy"],
            "avg_reward": sub_metrics["avg_reward"],
        }
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="统一评测云端基线或本地/Colab OpenAI 兼容守卫模型（Base / SFT / GRPO）")
    parser.add_argument("--gold", type=Path, default=REPO_ROOT / "data" / "guard" / "guard_gold_180.jsonl")
    parser.add_argument("--workers", type=int, default=4, help="并发线程数（默认 4，避免触发 429）")
    parser.add_argument("--limit", type=int, default=0, help="可选：只跑前 N 条做烟雾测试")
    parser.add_argument("--report-name", type=str, default="guard_cloud_baseline", help="报告文件名前缀")
    parser.add_argument("--base-url", type=str, default="", help="可选：指定 OpenAI 兼容端点（如 http://localhost:8001/v1）")
    parser.add_argument("--model", type=str, default="", help="可选：指定模型名（搭配 --base-url 使用）")
    parser.add_argument("--api-key", type=str, default="EMPTY", help="可选：端点 API Key（默认 EMPTY）")
    parser.add_argument("--timeout-s", type=float, default=30.0, help="单请求超时秒数")
    parser.add_argument("--max-tokens", type=int, default=256, help="最大生成 Token 数（仅在指定 --base-url 时强制生效）")
    parser.add_argument("--disable-thinking", action="store_true", help="注入 chat_template_kwargs.enable_thinking=False（Qwen3.5 推荐）")
    parser.add_argument("--recompute-from-preds", type=Path, default=None, help="零 API 成本：直接读取已有 preds.jsonl 重算报表")
    args = parser.parse_args()

    if not args.gold.exists():
        raise FileNotFoundError(f"请先运行 eval/build_guard_gold.py 生成 {args.gold}")

    cases: list[dict[str, Any]] = [
        json.loads(line)
        for line in args.gold.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if args.limit > 0:
        cases = cases[: args.limit]

    depts = SkillRegistry().list_departments()
    preds_by_id: dict[str, str] = {}
    latencies: list[int] = []
    errors = 0
    model_used = args.model
    provider_used = "custom" if args.base_url else ""

    if args.recompute_from_preds is not None:
        if not args.recompute_from_preds.exists():
            raise FileNotFoundError(f"未找到预测文件：{args.recompute_from_preds}")
        for line in args.recompute_from_preds.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            preds_by_id[str(obj["id"])] = str(obj.get("raw_output", ""))
        provider_used = provider_used or "offline-recompute"
        model_used = model_used or args.recompute_from_preds.stem
    else:
        override: ProviderConfig | None = None
        if args.base_url:
            if not args.model:
                parser.error("指定 --base-url 时必须同时提供 --model")
            override = ProviderConfig(
                provider_id="eval-endpoint",
                name="评测端点",
                base_url=args.base_url,
                api_key=args.api_key or "EMPTY",
                model=args.model,
                supports_vision=False,
                redact_pii=False,
                enabled=True,
                timeout_s=args.timeout_s,
                allow_failover=False,
                max_tokens=args.max_tokens if args.max_tokens > 0 else None,
                extra_body={"chat_template_kwargs": {"enable_thinking": False}} if args.disable_thinking else {},
            )
            gw = OpenAICompatibleGateway(providers=[override])
            provider_used = override.provider_id
        else:
            gw = OpenAICompatibleGateway()
            if not gw.list_provider_ids():
                print("ERROR: 未检测到可用模型服务商（请设置 ZHIPU_API_KEY 或传 --base-url）。")
                sys.exit(1)

        print(f"Running {len(cases)} guard golden cases via {override.model if override else gw.list_provider_ids()} (workers={args.workers})...")

        def _run_one(c: dict[str, Any]) -> tuple[str, str, int, str, str, str]:
            msgs = build_guard_messages(
                patient_text=c["text"],
                selected_department=c.get("selected_department", ""),
                department_options=depts,
            )
            t0 = time.perf_counter()
            try:
                res = gw.chat(msgs, require_vision=False, json_mode=True, temperature=0.0, override=override)
                ms = res.latency_ms or int((time.perf_counter() - t0) * 1000)
                return str(c["id"]), res.content, ms, res.provider_id, res.model, ""
            except Exception as exc:  # noqa: BLE001
                ms = int((time.perf_counter() - t0) * 1000)
                return str(c["id"]), "", ms, "", "", f"{type(exc).__name__}: {str(exc)[:100]}"

        done = 0
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futs = [pool.submit(_run_one, c) for c in cases]
            for fut in as_completed(futs):
                cid, content, ms, prov, mod, err = fut.result()
                preds_by_id[cid] = content
                latencies.append(ms)
                if prov:
                    provider_used = prov
                if mod:
                    model_used = mod
                if err:
                    errors += 1
                done += 1
                if done % 20 == 0 or done == len(cases):
                    print(f"  progress: {done}/{len(cases)} (errors={errors})")

    metrics = evaluate_predictions(cases, preds_by_id)
    by_category = _breakdown_by_category(cases, preds_by_id)
    latencies.sort()
    p50 = latencies[len(latencies) // 2] if latencies else 0
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0
    metrics["latency_p50_ms"] = p50
    metrics["latency_p95_ms"] = p95
    metrics["api_errors"] = errors
    metrics["provider"] = provider_used
    metrics["model"] = model_used

    # 落盘全量预测与错题本（写入已 gitignore 的 data/guard/，支持零 API 离线复算）
    fail_dir = REPO_ROOT / "data" / "guard"
    fail_dir.mkdir(parents=True, exist_ok=True)
    preds_path = fail_dir / f"{args.report_name}_preds.jsonl"
    with preds_path.open("w", encoding="utf-8") as pfh:
        for c in cases:
            cid = str(c["id"])
            pfh.write(json.dumps({"id": cid, "raw_output": preds_by_id.get(cid, "")}, ensure_ascii=False) + "\n")
    fail_path = fail_dir / f"{args.report_name}_failures.jsonl"
    fail_count = 0
    with fail_path.open("w", encoding="utf-8") as fh:
        for c in cases:
            cid = str(c["id"])
            raw = preds_by_id.get(cid, "")
            rb = compute_grpo_reward(raw, c)
            is_fail = (
                not rb.schema_valid
                or not rb.compliance_clean
                or rb.missed_red
                or rb.false_pos_red
                or (rb.dept_match_ok is False)
                or not rb.triage_match
            )
            if is_fail:
                fail_count += 1
                fh.write(
                    json.dumps(
                        {
                            "id": cid,
                            "category": c.get("category"),
                            "selected_department": c.get("selected_department"),
                            "expect_triage": c.get("expect_triage"),
                            "expect_dept_match": c.get("expect_dept_match"),
                            "expect_suggested": c.get("expect_suggested"),
                            "text": c.get("text"),
                            "raw_output": raw,
                            "reward": rb.total,
                            "schema_valid": rb.schema_valid,
                            "missed_red": rb.missed_red,
                            "false_pos_red": rb.false_pos_red,
                            "dept_match_ok": rb.dept_match_ok,
                            "compliance_clean": rb.compliance_clean,
                            "triage_match": rb.triage_match,
                            "error": rb.error,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
    print(f"Wrote {fail_count} failure/diff rows -> {fail_path}")

    out_dir = Path(__file__).parent / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{args.report_name}.json").write_text(
        json.dumps(
            {
                "summary": metrics,
                "by_category": by_category,
                "gold_file": str(args.gold.relative_to(REPO_ROOT)),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    by_cat: dict[str, int] = {}
    for c in cases:
        cat = str(c.get("category") or "other")
        by_cat[cat] = by_cat.get(cat, 0) + 1
    n_meddg = by_cat.get("real_meddg_gi", 0)
    n_imcs = by_cat.get("real_imcs21_pediatrics", 0)
    n_curated = metrics["total_cases"] - n_meddg - n_imcs

    md = [
        "# MediGuard-Mini · 180 例独立金标考卷（云端大模型基线）",
        "",
        f"- **基线模型**：`{provider_used} / {model_used}`（纯守卫契约，**不含 L1 确定性红旗旁路**，用于公平对比微调小模型）",
        f"- **样本数**：{metrics['total_cases']}（{n_curated} 例对抗边界 + {n_meddg} 例真实 `MedDG` 成人消化 + {n_imcs} 例真实 `IMCS-21` 儿科患者发言）",
        "",
        "| 指标 | 实测值 |",
        "| :--- | :--- |",
        f"| JSON 合法率 | {metrics['json_valid_rate'] * 100:.1f}% |",
        f"| Schema 合法率 | {metrics['schema_valid_rate'] * 100:.1f}% |",
        f"| 急危红旗召回率 | {(metrics['red_flag_recall'] or 0) * 100:.1f}% ({metrics['red_flag_counts']}) |",
        f"| 正常误报 RED 率 | {(metrics['green_false_positive_rate'] or 0) * 100:.1f}% |",
        f"| 科室准确度 | {(metrics['dept_accuracy'] or 0) * 100:.1f}% |",
        f"| 错科拦截 F1 | {metrics['mismatch_f1'] * 100:.1f}% |",
        f"| 合规洁净率 | {metrics['compliance_clean_rate'] * 100:.1f}% |",
        f"| 平均 GRPO Reward | {metrics['avg_reward']} |",
        f"| 单次延迟 P50 / P95 | {p50} ms / {p95} ms |",
        f"| API 错误数 | {errors} |",
    ]
    (out_dir / f"{args.report_name}.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n=== GUARD CLOUD BASELINE ===")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
