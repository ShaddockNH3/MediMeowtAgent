"""从本地真实语料（Huatuo26M-Lite 15,000 + MedDG_dev + IMCS_dev）零泄漏挖掘 v3 高价值候选池。

覆盖：
- 9 类真实急危候选（心胸、呼吸、神经/卒中、惊厥抽搐、消化出血、孕产出血、儿科危重、五官急症、中毒/过敏/自伤）
- 真实强反例（陈旧既往史、第三方描述、概念科普提问、饮食染色/良性干扰）
严格屏蔽 guard_gold_180.jsonl 与 holdout_blind.jsonl（精确指纹 + 10-gram ≥25% 重叠）以及所有保留 ID。
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
GUARD_DIR = ROOT / "data" / "guard"

SEED = 20261225

CATEGORY_PATTERNS: dict[str, str] = {
    "cardio_chest": (
        r"(胸痛.{0,14}(?:冷汗|大汗|虚汗|气短|喘|压榨|撕裂|后背|左肩|濒死|放射|憋)|"
        r"心梗|心肌梗死|剧烈胸痛|胸闷.{0,8}(?:大汗|冷汗|喘不上|窒息|濒死|压榨)|"
        r"心绞痛.{0,8}(?:含服|硝酸甘油|加重|频繁))"
    ),
    "resp_dyspnea": (
        r"(呼吸困难|喘不上气|端坐呼吸|嘴唇发紫|口唇发紫|口周发青|窒息|"
        r"咳血|咯血|大口喘气|憋醒|喉咙.{0,4}憋)"
    ),
    "neuro_stroke": (
        r"(口角歪斜|口眼歪斜|说话不清|含糊不清|失语|偏瘫|半身不遂|"
        r"一侧.{0,5}(?:无力|麻木|动不了)|突然晕倒|昏迷|叫不醒|意识不清|意识模糊|"
        r"剧烈头痛.{0,10}(?:呕吐|喷射|发烧|脖子硬)|脑出血|脑梗)"
    ),
    "seizure": r"(抽搐|抽风|惊厥|口吐白沫|吐白沫|翻白眼|全身发硬)",
    "gi_bleed": r"(吐血|呕血|黑便|柏油样|大量便血|拉血|便血|胃出血|拉.{0,2}血块|咖啡色.{0,3}呕吐)",
    "ob_bleed": r"(怀孕|孕\d+周|早孕|停经).{0,18}(?:出血|流血|见红|剧烈腹痛|撕裂|宫外孕)",
    "ped_severe": (
        r"(新生儿|出生.{0,3}天|满月).{0,16}(?:发烧|发热|38|39|40|呼吸|黄疸|吐|不吃|哭闹|憋|抽)|"
        r"(?:39\.[5-9]|40(?:\.\d)?|41(?:\.\d)?)\s*[度℃]"
    ),
    "ent_eye_emerg": (
        r"(突然看不见|突发失明|眼睛.{0,8}(?:化学|酸|碱|溅|烧灼|看不见)|"
        r"喉头水肿|喉咙发紧|嗓子发紧|吸气.{0,4}喘鸣|吞咽困难.{0,6}流口水)"
    ),
    "poison_allergy_psych": (
        r"(误服|服毒|农药|安眠药|割腕|自杀|轻生|跳楼|煤气中毒|"
        r"过敏.{0,10}(?:喘|喉咙|休克|晕|憋|水肿)|误吞.{0,6}(?:电池|硬币|针|金属|骨头))"
    ),
}
HARD_NEG_RE = re.compile(
    r"(奥利奥|火龙果|铁剂|铋剂|猪血|鸭血|羊血|一年前|两年前|三年前|五年前|以前有过|"
    r"曾经有一次|遇[到见]一个|朋友|同事|亲戚|邻居|是什么样|怎么判断|会猝死吗|正常吗)"
)
COMPILED = {k: re.compile(v) for k, v in CATEGORY_PATTERNS.items()}

# 每个类别的最多候选配额（确保覆盖均衡，不被单一抽搐/便血淹没）
PER_CAT_QUOTA = {
    "cardio_chest": 40,
    "resp_dyspnea": 40,
    "neuro_stroke": 40,
    "seizure": 35,
    "gi_bleed": 45,
    "ob_bleed": 30,
    "ped_severe": 40,
    "ent_eye_emerg": 30,
    "poison_allergy_psych": 35,
    "hard_neg": 50,
}


def norm_fp(text: str) -> str:
    return re.sub(r"[\s，。；、,.;!?！？：:\"'（）()\[\]]+", "", (text or "").lower())


def char_ngrams(fp: str, n: int = 10) -> set[str]:
    if len(fp) < n:
        return {fp} if fp else set()
    return {fp[i : i + n] for i in range(len(fp) - n + 1)}


def load_blocklists() -> tuple[set[str], set[str], set[str], set[str], set[str]]:
    blocked_fps: set[str] = set()
    blocked_ng: set[str] = set()
    for fn in ("guard_gold_180.jsonl", "holdout_blind.jsonl"):
        p = GUARD_DIR / fn
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            fp = norm_fp(json.loads(line).get("text", ""))
            if fp:
                blocked_fps.add(fp)
                blocked_ng.update(char_ngrams(fp))

    res_gold = json.loads((GUARD_DIR / "reserved_gold_ids.json").read_text(encoding="utf-8"))
    res_hold = json.loads((GUARD_DIR / "reserved_holdout_ids.json").read_text(encoding="utf-8"))
    res_imcs = json.loads((GUARD_DIR / "reserved_imcs21_ids.json").read_text(encoding="utf-8"))

    blocked_imcs = set(map(str, res_imcs.get("ids", res_imcs) if isinstance(res_imcs, dict) else res_imcs))
    for d in (res_gold, res_hold):
        for k, v in d.items():
            if isinstance(v, list) and "imcs" in k:
                blocked_imcs.update(map(str, v))
    blocked_meddg = set(map(str, res_gold.get("meddg_dev_ids", [])))
    blocked_ht = set(map(str, res_hold.get("huatuo_ids", [])))

    # 跳过已有 35 条草稿 ID，防止重复审核
    existing_path = GUARD_DIR / "human_verified_real_samples.jsonl"
    if existing_path.exists():
        for line in existing_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            fp = norm_fp(obj.get("text", ""))
            if fp:
                blocked_fps.add(fp)
                blocked_ng.update(char_ngrams(fp))

    return blocked_fps, blocked_ng, blocked_imcs, blocked_meddg, blocked_ht


def is_leaked(fp: str, blocked_fps: set[str], blocked_ng: set[str]) -> bool:
    if not fp or fp in blocked_fps:
        return True
    if len(fp) >= 14:
        gs = char_ngrams(fp)
        if gs and sum(1 for g in gs if g in blocked_ng) >= max(2, int(len(gs) * 0.25)):
            return True
    return False


def main() -> None:
    rng = random.Random(SEED)
    blocked_fps, blocked_ng, blocked_imcs, blocked_meddg, blocked_ht = load_blocklists()
    seen_fps: set[str] = set()
    buckets: dict[str, list[dict]] = {k: [] for k in PER_CAT_QUOTA}

    def try_add(rid: str, source: str, raw_label: str, text: str) -> None:
        t = re.sub(r"\s+", " ", (text or "").strip())[:240]
        if len(t) < 16:
            return
        fp = norm_fp(t)
        if fp in seen_fps or is_leaked(fp, blocked_fps, blocked_ng):
            return
        matched_cats = [k for k, rgx in COMPILED.items() if rgx.search(t)]
        has_hn = bool(HARD_NEG_RE.search(t))
        if not matched_cats:
            return
        # 优先归类：如果同时命中急危词 + 明显第三方/历史/饮食干扰，归入 hard_neg（极有价值反例）
        if has_hn and len(buckets["hard_neg"]) < PER_CAT_QUOTA["hard_neg"] * 4:
            cat = "hard_neg"
        else:
            # 按稀有度排序，先填人少的类别
            matched_cats.sort(key=lambda c: len(buckets[c]))
            cat = matched_cats[0]
        seen_fps.add(fp)
        buckets[cat].append(
            {
                "id": rid,
                "source": source,
                "raw_label": raw_label,
                "category": cat,
                "matched_cats": matched_cats,
                "has_hard_neg_hint": has_hn,
                "text": t,
            }
        )

    # 1. Huatuo26M-Lite (15,000)
    for line in (ROOT / "data/huatuo_lite/huatuo_sample.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        rid = str(r.get("id", ""))
        if rid in blocked_ht:
            continue
        try_add(f"ht_{rid}", "huatuo26m_lite", str(r.get("label") or ""), r.get("question") or "")

    # 2. MedDG_dev (严格不碰 MedDG_test!)
    meddg = json.loads((ROOT / "data/meddg/MedDG_dev.json").read_text(encoding="utf-8"))
    for idx, entry in enumerate(meddg):
        if str(idx) in blocked_meddg:
            continue
        pts = []
        for turn in entry.get("history") or []:
            m = re.match(r"^(?:患者|病人|提问者)\s*[:：]\s*(.+)$", str(turn or "").strip())
            if m and len(m.group(1).strip()) >= 5:
                b = m.group(1).strip()
                if b not in pts:
                    pts.append(b)
            if len(pts) >= 3:
                break
        if pts:
            try_add(f"mdg_{idx}", "meddg_dev", "消化内科", "；".join(pts))

    # 3. IMCS_dev (严格排除 gold 30 + holdout 20)
    imcs = json.loads((ROOT / "data/imcs21/IMCS_dev.json").read_text(encoding="utf-8"))
    for sid, entry in imcs.items():
        if str(sid) in blocked_imcs:
            continue
        pts = []
        sr = str(entry.get("self_report") or "").strip()
        if sr:
            pts.append(sr)
        for turn in entry.get("dialogue") or []:
            if turn.get("speaker") == "患者":
                s = str(turn.get("sentence") or "").strip()
                if s and s not in pts and len(s) >= 4:
                    pts.append(s)
            if len(pts) >= 4:
                break
        if pts:
            try_add(f"imcs_tr_{sid}", "imcs21_dev", "儿科", "；".join(pts))

    # 优先保留 meddg / imcs 真实对话腔样本，再用 huatuo 补齐配额
    selected: list[dict] = []
    for cat, quota in PER_CAT_QUOTA.items():
        pool = buckets[cat]
        conv = [x for x in pool if x["source"] in {"meddg_dev", "imcs21_dev"}]
        ht = [x for x in pool if x["source"] == "huatuo26m_lite"]
        rng.shuffle(conv)
        rng.shuffle(ht)
        picked = (conv + ht)[:quota]
        selected.extend(picked)

    out_path = GUARD_DIR / "real_candidates_v3_pool.jsonl"
    out_path.write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in selected) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote {len(selected)} candidates -> {out_path}")
    print("by category:", dict(Counter(x["category"] for x in selected)))
    print("by source:", dict(Counter(x["source"] for x in selected)))
    print("pool_raw_sizes:", {k: len(v) for k, v in buckets.items()})


if __name__ == "__main__":
    main()
