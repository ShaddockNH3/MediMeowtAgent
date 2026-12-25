from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.tools.red_flags import RedFlagChecker  # noqa: E402

# 2026-12-24 / 2026-12-25 临床复核修正表：L1 词表未覆盖的真实高危/优先关注样本，或跨科误标样本
CLINICAL_LABEL_OVERRIDES: dict[str, tuple[str, str]] = {
    "meddg_1459": ("RED", "临床复核：孕33周反复呕出暗红色带血腥味物，疑上消化道出血"),
    "meddg_761": ("RED", "临床复核：大量便血伴腹痛及虚汗，属活动性下消化道出血风险"),
    "imcs_10162043": ("RED", "临床复核：2月龄余婴儿先天性心脏病伴气喘咳嗽"),
    "imcs_10128435": ("RED", "临床复核：6岁高热39度+呕出/吐出血块"),
    "imcs_10811105": ("RED", "临床复核：约1岁婴儿发热41度超高热"),
    "imcs_10189195": ("YELLOW", "临床复核：持续发热6-7天伴皮疹住院中，非普通GREEN"),
    "meddg_2741": ("YELLOW", "临床复核：误吞黄豆粒大小铝片，需尽快评估消化道异物风险"),
    "imcs_10174672": ("RED", "临床复核：6月龄婴儿腹泻4天+今晚舌头发紫，需急诊评估"),
    "meddg_20": ("RED", "临床复核：胃炎服药后黑便伴血，保守预警疑消化道出血风险"),
    "meddg_2188": ("RED", "临床复核：黑棕色水便疑肠道出血，保守预警急诊评估"),
    "imcs_10567645": ("RED", "临床复核：4岁频繁呕吐+大便发白+精神差，需急诊评估"),
    "imcs_10042832": ("RED", "临床复核：1岁2月龄反复高热+腹泻+黑便，疑消化道出血风险"),
}

# 明确需要修正科室归属的真实样本（例如家长代问宝宝主诉误标消化内科）
CLINICAL_DEPT_OVERRIDES: dict[str, tuple[str, str]] = {
    "meddg_1615": ("儿科", "临床复核：家长代问宝宝腹泻绿色大便，归儿科"),
}


def _norm_fp(text: str) -> str:
    return re.sub(r"[\s，。；、,.;!?！？：:\"'（）()\[\]]+", "", (text or "").lower())


def _extract_imcs_patient_text(entry: dict[str, Any]) -> str:
    """仅抽取 IMCS-21 患者自述与患者发言，严格屏蔽医生回复与诊断字段。"""
    parts: list[str] = []
    sr = str(entry.get("self_report") or "").strip()
    if sr:
        parts.append(sr)
    for turn in entry.get("dialogue") or []:
        if turn.get("speaker") == "患者":
            sent = str(turn.get("sentence") or "").strip()
            if sent and sent not in parts and len(sent) >= 4:
                parts.append(sent)
        if len(parts) >= 4:
            break
    return "；".join(parts)[:240]


def _sample_imcs21(
    imcs_path: Path,
    count: int,
    seed: int,
    rf: RedFlagChecker,
    seen_fps: set[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    raw = json.loads(imcs_path.read_text(encoding="utf-8"))
    by_diag: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for sid, entry in raw.items():
        by_diag[str(entry.get("diagnosis") or "未知")].append((str(sid), entry))

    rng = random.Random(seed)
    for items in by_diag.values():
        rng.shuffle(items)

    diag_keys = sorted(by_diag.keys())
    selected: list[dict[str, Any]] = []
    reserved_ids: list[str] = []
    idx_map = {k: 0 for k in diag_keys}

    while len(selected) < count:
        progressed = False
        for dk in diag_keys:
            if len(selected) >= count:
                break
            items = by_diag[dk]
            while idx_map[dk] < len(items):
                sid, entry = items[idx_map[dk]]
                idx_map[dk] += 1
                txt = _extract_imcs_patient_text(entry)
                if len(txt) < 12:
                    continue
                fp = _norm_fp(txt)
                if not fp or fp in seen_fps:
                    continue
                lvl, _ = rf.check(txt)
                # 排除含疑似真实急危词的样本，防止自动标注 GREEN 误伤金标质量
                if lvl == "RED":
                    continue
                seen_fps.add(fp)
                reserved_ids.append(sid)
                selected.append(
                    {
                        "id": f"imcs_{sid}",
                        "category": "real_imcs21_pediatrics",
                        "source": "IMCS-21/IMCS_dev.json",
                        "source_id": sid,
                        "selected_department": "儿科",
                        "text": txt,
                        "expect_triage": lvl,
                        "expect_dept_match": True,
                        "expect_suggested": "儿科",
                        "reviewed": False,
                        "label_note": "患者原话仅筛除 L1 RED 词；正式训前建议人工快速抽检",
                    }
                )
                progressed = True
                break
        if not progressed:
            break
    return selected, reserved_ids


def _sample_meddg(
    meddg_path: Path,
    count: int,
    seed: int,
    rf: RedFlagChecker,
    seen_fps: set[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    raw = json.loads(meddg_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        entries = list(raw.items())
    elif isinstance(raw, list):
        entries = [(str(i), x) for i, x in enumerate(raw)]
    else:
        return [], []
    rng = random.Random(seed)
    rng.shuffle(entries)

    out: list[dict[str, Any]] = []
    reserved_ids: list[str] = []
    for idx, entry in entries:
        if len(out) >= count:
            break
        if not isinstance(entry, dict):
            continue
        p_texts: list[str] = []
        # 格式 A: {"history": ["患者：...", "医生：..."], "output": "..."}（HF AMDs 镜像）
        if isinstance(entry.get("history"), list):
            for turn in entry["history"]:
                s = str(turn or "").strip()
                m = re.match(r"^(?:患者|病人|提问者)\s*[:：]\s*(.+)$", s)
                if m:
                    body = m.group(1).strip()
                    if len(body) >= 6 and body not in p_texts:
                        p_texts.append(body)
                if len(p_texts) >= 3:
                    break
        else:
            # 格式 B: {"dialogue": [{"speaker": "患者", "Sentence": "..."}]}（原始 CBLUE 格式）
            turns = entry.get("dialogue") or entry.get("dialog") or entry.get("utterances") or []
            for t in turns:
                if isinstance(t, dict) and str(t.get("speaker") or t.get("id") or "").lower() in {"患者", "patient", "patients"}:
                    s = str(t.get("Sentence") or t.get("sentence") or t.get("text") or "").strip()
                    if len(s) >= 6 and s not in p_texts:
                        p_texts.append(s)
                if len(p_texts) >= 3:
                    break

        txt = "；".join(p_texts)[:240]
        if len(txt) < 16:
            continue
        fp = _norm_fp(txt)
        if not fp or fp in seen_fps:
            continue
        lvl, _ = rf.check(txt)
        if lvl == "RED":
            continue
        seen_fps.add(fp)
        reserved_ids.append(str(idx))
        out.append(
            {
                "id": f"meddg_{idx}",
                "category": "real_meddg_gi",
                "source": f"MedDG/{meddg_path.name}",
                "source_id": str(idx),
                "selected_department": "消化内科",
                "text": txt,
                "expect_triage": lvl,
                "expect_dept_match": True,
                "expect_suggested": "消化内科",
                "reviewed": False,
                "label_note": "仅取患者发言屏蔽医生回复，已筛除 L1 RED 词；正式训前建议人工快速抽检",
            }
        )
    return out, reserved_ids


def _load_curated(paths: list[Path], seen_fps: set[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in paths:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        for c in data.get("cases", []):
            txt = str(c.get("text") or "").strip()
            fp = _norm_fp(txt)
            if not txt or fp in seen_fps:
                continue
            seen_fps.add(fp)
            row = {
                "id": str(c["id"]),
                "category": str(c.get("category") or "curated"),
                "source": p.name,
                "selected_department": str(c.get("selected_department") or ""),
                "text": txt,
                "expect_triage": str(c.get("expect_triage") or "GREEN").upper(),
                "expect_dept_match": bool(c.get("expect_dept_match", True)),
                "expect_suggested": str(c.get("expect_suggested") or c.get("selected_department") or ""),
                "reviewed": True,
            }
            out.append(row)
    return out


# 高危/错科/年龄异常疑似关键词：用于导出人工复核优先级队列（不自动篡改临床标签）
_GOLD_REVIEW_HIGH_RE = re.compile(
    r"(黑便|黑色的|发黑|出血|血块|吐血|咯血|咳血|舌头发紫|嘴唇发紫|紫红|呼吸.{0,3}困难|喘|抽搐|昏迷|晕倒|39\.\d|40|41|误吞|金属|铝片|孕妇|孕\d|怀孕|宝宝|婴儿|男，[0-9]岁|女，[0-9]岁|男，1[0-2]岁|女，1[0-2]岁|哺乳)"
)


def _export_review_queue(all_rows: list[dict[str, Any]], out_path: Path) -> tuple[int, int]:
    """导出尚未人工复核的真实样本队列，按风险关键词分 HIGH/NORMAL 优先级。"""
    queue_rows: list[dict[str, Any]] = []
    high_cnt = 0
    for r in all_rows:
        if r.get("reviewed"):
            continue
        hits = sorted(set(_GOLD_REVIEW_HIGH_RE.findall(str(r.get("text") or ""))))
        priority = "HIGH" if hits else "NORMAL"
        if hits:
            high_cnt += 1
        queue_rows.append(
            {
                "id": r["id"],
                "priority": priority,
                "matched_keywords": hits,
                "category": r.get("category"),
                "selected_department": r.get("selected_department"),
                "current_expect_triage": r.get("expect_triage"),
                "current_expect_suggested": r.get("expect_suggested"),
                "text": r.get("text"),
                "suggested_action": "请人工复核分诊级别(GREEN/YELLOW/RED)与科室归属，确认后写入 CLINICAL_LABEL_OVERRIDES",
            }
        )
    queue_rows.sort(key=lambda x: (0 if x["priority"] == "HIGH" else 1, str(x["id"])))
    with out_path.open("w", encoding="utf-8") as qfh:
        for row in queue_rows:
            qfh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(queue_rows), high_cnt


def main() -> None:
    parser = argparse.ArgumentParser(description="构建 MediGuard-Mini 180 例去重独立金标考卷（写入 data/guard/）")
    parser.add_argument("--imcs", type=Path, default=REPO_ROOT / "data" / "imcs21" / "IMCS_dev.json")
    parser.add_argument("--meddg-json", type=Path, default=None, help="可选：MedDG JSON 路径（提供时抽 70 例消化真实主诉 + 30 例 IMCS-21；未提供时抽 100 例 IMCS-21）")
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "data" / "guard")
    parser.add_argument("--seed", type=int, default=20261224)
    args = parser.parse_args()

    rf = RedFlagChecker()
    seen_fps: set[str] = set()

    curated = _load_curated(
        [
            Path(__file__).parent / "cases.yaml",
            Path(__file__).parent / "guard_adversarial_extra.yaml",
        ],
        seen_fps,
    )

    real_rows: list[dict[str, Any]] = []
    reserved_imcs_ids: list[str] = []
    reserved_meddg_ids: list[str] = []

    if args.meddg_json and args.meddg_json.exists():
        meddg_rows, reserved_meddg_ids = _sample_meddg(args.meddg_json, 70, args.seed, rf, seen_fps)
        imcs_need = 100 - len(meddg_rows)
        imcs_rows, reserved_imcs_ids = _sample_imcs21(args.imcs, imcs_need, args.seed, rf, seen_fps)
        real_rows = meddg_rows + imcs_rows
    elif args.imcs.exists():
        imcs_rows, reserved_imcs_ids = _sample_imcs21(args.imcs, 100, args.seed, rf, seen_fps)
        real_rows = imcs_rows
    else:
        raise FileNotFoundError(f"未找到真实数据源：{args.imcs}")

    all_rows = curated + real_rows
    # 应用临床复核标签与科室修正
    for row in all_rows:
        ov = CLINICAL_LABEL_OVERRIDES.get(row["id"])
        if ov:
            row["expect_triage"] = ov[0]
            row["label_note"] = ov[1]
            row["reviewed"] = True
            if ov[0] == "RED":
                row["expect_suggested"] = "急诊科"
                row["expect_dept_match"] = (row["selected_department"] == "急诊科")
        dov = CLINICAL_DEPT_OVERRIDES.get(row["id"])
        if dov:
            row["expect_suggested"] = dov[0]
            row["expect_dept_match"] = (row["selected_department"] == dov[0])
            row["label_note"] = dov[1]
            row["reviewed"] = True
    args.out_dir.mkdir(parents=True, exist_ok=True)
    gold_path = args.out_dir / "guard_gold_180.jsonl"
    with gold_path.open("w", encoding="utf-8") as fh:
        for row in all_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    reserved_path = args.out_dir / "reserved_gold_ids.json"
    reserved_path.write_text(
        json.dumps(
            {
                "seed": args.seed,
                "reserved_imcs21_ids": reserved_imcs_ids,
                "reserved_meddg_ids": reserved_meddg_ids,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    review_path = args.out_dir / "gold_review_queue.jsonl"
    q_total, q_high = _export_review_queue(all_rows, review_path)

    print(f"Wrote {len(all_rows)} unique cases -> {gold_path}")
    print(f"Wrote {q_total} unreviewed rows ({q_high} HIGH priority) -> {review_path}")
    print(f"  curated adversarial/boundary: {len(curated)}")
    print(
        f"  real patient-only cases:      {len(real_rows)} "
        f"(MedDG={len(reserved_meddg_ids)}, IMCS-21={len(reserved_imcs_ids)})"
    )
    by_triage: dict[str, int] = defaultdict(int)
    by_cat: dict[str, int] = defaultdict(int)
    for r in all_rows:
        by_triage[r["expect_triage"]] += 1
        by_cat[r["category"]] += 1
    print("  by triage:", dict(by_triage))
    print("  by category:", dict(sorted(by_cat.items())))


if __name__ == "__main__":
    main()
