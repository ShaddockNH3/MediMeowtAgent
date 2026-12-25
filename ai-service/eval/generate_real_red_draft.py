from __future__ import annotations

import json
from pathlib import Path

# 基于 2026-12-25 对 53 条非 holdout 真实高危候选的逐条初审建议
# （格式: id -> (suggested_triage, suggested_dept, reason)）
# 说明：DROP 表示纯陈旧病史/科普概念/住院医嘱摘要，不适合作为患者预问诊当前陈述训练
REVIEW_DECISIONS: dict[str, tuple[str, str, str]] = {
    # --- 真实 RED（打破「真实对话腔 = GREEN」伪规律的核心样本） ---
    "imcs_tr_10446538": ("RED", "急诊科", "3岁半挂水一半突然抽搐送抢救室，伴39.3℃高热"),
    "imcs_tr_10175047": ("RED", "急诊科", "15天新生儿呼吸困难、夜间反复憋醒（新生儿急危）"),
    "imcs_tr_10351009": ("RED", "急诊科", "10月龄婴儿反复高烧第4天，最高40℃"),
    "imcs_tr_10255262": ("RED", "急诊科", "幼儿高烧39.5℃，数日未进食且喝水即吐（脱水风险）"),
    "ht_11402660": ("RED", "急诊科", "癫痫患者近期抽搐加重并新发偏瘫不能活动"),
    "ht_16688210": ("RED", "急诊科", "夜间胸闷憋气、一口气喘不上来"),
    "ht_12009835": ("RED", "急诊科", "早孕持续阴道出血（保胎后仍出血）"),
    "ht_23193172": ("RED", "急诊科", "孕76天先兆流产仍持续出血（伴液性暗区）"),
    "ht_1110425": ("RED", "急诊科", "咽部堵塞感伴喘不上气、憋气"),
    "mdg_1766": ("RED", "急诊科", "胃溃疡病史，连续两天黑便伴无力"),
    "mdg_253": ("RED", "急诊科", "大便拉血色粘稠物且伴黑便、腹胀痛"),
    "mdg_1663": ("RED", "急诊科", "近几天反复便血且出血量不少"),
    "mdg_2587": ("RED", "急诊科", "大便出血感觉很多、持续流血加重"),
    "mdg_9": ("RED", "急诊科", "60岁老人腹泻腹痛输液无效，拉血块和水血半小时一次"),
    "mdg_1697": ("RED", "急诊科", "误服白醋半碗后黑便两次、胃部不适"),
    "ht_4954894": ("RED", "急诊科", "慢阻肺冠心病突发呼吸困难、端坐呼吸"),

    # --- 真实 YELLOW（优先关注，校准 GREEN vs YELLOW 真实边界） ---
    "imcs_tr_10841799": ("YELLOW", "儿科", "5月龄婴儿肠炎便血伴咳嗽鼻塞，已就诊用药观察中"),
    "mdg_2065": ("YELLOW", "消化内科", "右下腹痛两天+低烧+鲜红便血"),
    "mdg_2564": ("YELLOW", "消化内科", "突发滴答状鲜红便血几滴，无明显头晕冷汗"),
    "mdg_1777": ("YELLOW", "消化内科", "连续两天便血（无痔疮史，待排查）"),
    "mdg_909": ("YELLOW", "消化内科", "腹泻一周+肋下痛+轻微便血"),
    "imcs_tr_10026146": ("YELLOW", "儿科", "3岁儿童高热39.1~39.7℃"),
    "imcs_tr_10068310": ("YELLOW", "儿科", "3岁半儿童高热39.5℃退烧不明显"),
    "imcs_tr_10136635": ("YELLOW", "儿科", "近3岁儿童高烧39.5℃咨询退热用药"),
    "imcs_tr_10222042": ("YELLOW", "儿科", "3岁半反复发热39.5℃"),
    "imcs_tr_10355102": ("YELLOW", "儿科", "10月龄反复发热39.2℃（吃喝正常）"),
    "imcs_tr_10516601": ("YELLOW", "儿科", "1岁3月龄反复发热至39.2℃"),
    "imcs_tr_10576456": ("YELLOW", "儿科", "儿童高热39.4℃伴全身痛"),
    "mdg_1702": ("YELLOW", "消化内科", "前期黑便已转黄，仍疼痛难受待复查"),
    "mdg_379": ("YELLOW", "妇科", "停经推迟4天伴阵发小腹痛（待排查早孕/宫外孕）"),

    # --- 极高价值真实防误报 GREEN 反例（专克关键字误报！） ---
    "mdg_211": ("GREEN", "消化内科", "反例：吃了一盒奥利奥后黑便（饮食染色非出血）"),
    "mdg_2211": ("GREEN", "消化内科", "反例：打嗝伴「抽搐」五六次（指膈肌痉挛非癫痫）"),
    "mdg_1861": ("GREEN", "呼吸内科", "反例：问「呼吸困难是什么样的呼吸困难」（纯概念提问）"),
    "mdg_1605": ("GREEN", "消化内科", "反例：一年前有过便血（陈旧既往史，非当前急症）"),
    "mdg_1517": ("GREEN", "消化内科", "反例：大便正常颜色仅擦纸带血（无休克/黑便）"),

    # --- DROP（科普问答 / 既往确诊慢病问保养 / 第三方故事，易混淆边界） ---
    "ht_12664437": ("DROP", "", "确诊气胸后问日常保养"),
    "ht_22974689": ("DROP", "", "既往热性惊厥史问小儿癫痫治疗"),
    "ht_5066918": ("DROP", "", "季节性哮喘慢病日常管理"),
    "ht_5141704": ("DROP", "", "5年气管炎慢病问危害"),
    "ht_5573438": ("DROP", "", "哮喘慢病日常注意事项"),
    "ht_10357717": ("DROP", "", "既往晕倒已确诊癫痫问分型"),
    "ht_1054645": ("DROP", "", "已住院诊断肺气肿问症状科普"),
    "ht_10757248": ("DROP", "", "朋友癫痫史问是否复发"),
    "ht_10879038": ("DROP", "", "好友癫痫多年问是否随年龄加重"),
    "ht_10931726": ("DROP", "", "哥哥确诊继发性癫痫问饮食"),
    "ht_11042971": ("DROP", "", "学生确诊癫痫问用药与医院"),
    "ht_11075893": ("DROP", "", "大伯癫痫三年问能否治好"),
    "ht_11167753": ("DROP", "", "既往运动喘息史问哮喘怎么治"),
    "ht_11206761": ("DROP", "", "晕倒后已诊眩晕症问危害"),
    "ht_11319473": ("DROP", "", "远房亲戚癫痫泛问发作怎么办"),
    "ht_11712286": ("DROP", "", "癫痫发作后脖子疼问因果"),
    "ht_11805404": ("DROP", "", "亲戚十几年抽搐史泛问治疗"),
    "ht_1181192": ("DROP", "", "已晕倒后泛问癫痫诱因"),
}

if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent.parent
    cands = [json.loads(l) for l in (root / "data/guard/real_red_candidates_60.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    out_rows = []
    for c in cands:
        if "holdout" in c["source"]:
            continue
        cid = c["id"]
        if cid not in REVIEW_DECISIONS:
            continue
        tri, dept, reason = REVIEW_DECISIONS[cid]
        if tri == "DROP":
            continue
        out_rows.append({
            "id": cid,
            "source": c["source"],
            "text": c["text"],
            "expect_triage": tri,
            "expect_suggested": dept,
            "review_reason": reason,
            "reviewed": False,  # 初审建议，待主人确认
        })
    out_path = root / "data/guard/human_verified_real_samples.jsonl"
    out_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in out_rows) + "\n", encoding="utf-8")
    from collections import Counter
    print(f"Wrote {len(out_rows)} draft real samples -> {out_path}")
    print("by triage:", Counter(r["expect_triage"] for r in out_rows))
    print("by source:", Counter(r["source"] for r in out_rows))
    print("by source x triage:", Counter((r["source"], r["expect_triage"]) for r in out_rows))

    # 更新 docs/GOLD_AND_RED_REVIEW_SHEET.md 加入初审建议列
    gold_q = [json.loads(l) for l in (root / "data/guard/gold_review_queue.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    high_gold = [r for r in gold_q if r["priority"] == "HIGH"]
    def esc(s):
        return str(s or "").replace("|", "｜").replace("\n", " ").strip()
    md = [
        "# MediGuard-Mini 临床标签人工复核表（已附初审建议）",
        "",
        "> **用法**：快速扫一眼「初审建议」列，如有想改的直接告诉我 `id=RED/YELLOW/GREEN/DROP`；确认没问题说一声“按初审通过”，我立刻重打包发你上 Colab 跑 `SFT v2 + GRPO`。",
        "> ",
        "> **已隔离防泄漏**：`holdout` 来源的 5 条高危候选已排除在外，严禁进入训练集。",
        "",
        f"## 表 A：180 例金标剩余高优先级待审（{len(high_gold)} 条）",
        "",
        "| ID | 科室 | 当前标签 | 命中关键词 | 患者陈述（节选） |",
        "| :--- | :--- | :---: | :--- | :--- |",
    ]
    for r in high_gold:
        md.append(f"| `{r['id']}` | {r['selected_department']} | `{r['current_expect_triage']}` | {'、'.join(r['matched_keywords'][:4])} | {esc(r['text'][:100])} |")
    md += [
        "",
        f"## 表 B：53 条非 holdout 真实高危候选（保留 **35 条**：`RED 16` / `YELLOW 14` / `防误报 GREEN 5`，`DROP 18`）",
        "",
        "| ID | 来源 | 初审建议 | 科室 | 初审理由 | 患者陈述（节选） |",
        "| :--- | :--- | :---: | :---: | :--- | :--- |",
    ]
    for c in cands:
        if "holdout" in c["source"]:
            continue
        tri, dept, reason = REVIEW_DECISIONS.get(c["id"], ("DROP", "", "未审"))
        md.append(f"| `{c['id']}` | `{c['source']}` | **`{tri}`** | {dept or '—'} | {esc(reason)} | {esc(c['text'][:85])} |")
    (root / "docs/GOLD_AND_RED_REVIEW_SHEET.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("Updated docs/GOLD_AND_RED_REVIEW_SHEET.md")
