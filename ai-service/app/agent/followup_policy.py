from __future__ import annotations

import re
from typing import Any

from app.schemas.intake import SlotCoverageItem

_CORRECTION_PREFIX_RE = re.compile(r"(不对|说错了|写错了|更正|其实是|应该是|改成|不是.{1,8}而是|准确说是)")

_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("部位", "位置", "受累"),
    ("持续时间", "时间", "时长", "多久", "起病"),
    ("过敏", "过敏史"),
    ("外观", "形态", "表现", "特征"),
    ("诱因", "接触", "场景", "饮食"),
    ("发热", "体温"),
    ("伴随", "严重", "其他症状"),
    ("既往", "慢病", "病史", "手术"),
    ("年龄", "月龄", "体重", "就诊对象"),
    ("精神", "进食", "饮水", "尿量"),
    ("排便", "呕吐", "反酸"),
    ("痰", "咳嗽"),
    ("已用药", "用药或检查", "已做检查", "退烧药", "药膏"),
    ("末次月经", "LMP", "停经"),
    ("排尿", "尿频", "尿急", "尿痛", "血尿"),
    ("受伤", "起病", "外伤"),
    ("放射", "麻木", "无力"),
    ("体重", "血糖", "饮食变化"),
    ("视力", "眼红", "眼痛"),
)

_UNKNOWN_ANSWER_RE = re.compile(r"^(不知道|不清楚|记不清|没注意|没测过|不确定|忘了|暂无|没有测|说不上来)[。！!.]*$")


def is_correction_text(text: str) -> bool:
    return bool(_CORRECTION_PREFIX_RE.search(text or ""))


def slot_matches(required: str, key: str, value: str = "") -> bool:
    req = required.strip()
    k = key.strip()
    v = value.strip()
    if not req or not k:
        return False
    if req == k or req in k or k in req:
        return True
    if ("痒" in req or "渗出" in req) and v and any(w in v for w in ("痒", "痛", "渗出", "水疱")):
        return True
    for grp in _SYNONYM_GROUPS:
        if any(tok in req for tok in grp) and any(tok in k for tok in grp):
            return True
    return False


def merge_slot_value(
    slots: dict[str, str],
    sources: dict[str, str],
    history: list[dict[str, Any]],
    key: str,
    new_val: str,
    ev_id: str,
    *,
    allow_override: bool = False,
) -> bool:
    """合并槽位值；支持后续轮次显式纠错覆盖并记录 slot_history。返回是否产生有效信息增益。"""
    ks = str(key or "").strip()
    vs = str(new_val or "").strip()
    if not ks or not vs or vs in {"未知", "未提及", "无信息", "待补充", "值"} or "槽位名" in ks:
        return False
    old_val = str(slots.get(ks, "")).strip()
    if not old_val:
        slots[ks] = vs
        sources[ks] = ev_id
        return not bool(_UNKNOWN_ANSWER_RE.match(vs))
    if old_val == vs:
        return False
    if allow_override or (sources.get(ks) not in {"表1", "档1"} and len(vs) > 0):
        # 当患者明确纠错或新陈述给出不同有效值时覆盖并留痕
        if allow_override and not _UNKNOWN_ANSWER_RE.match(vs):
            history.append({"slot": ks, "old_value": old_val, "new_value": vs, "ev_id": ev_id})
            slots[ks] = vs
            sources[ks] = ev_id
            return True
    return False


def compute_slot_coverage(
    required_slots: list[str],
    extracted_slots: dict[str, str],
    slot_sources: dict[str, str],
) -> list[SlotCoverageItem]:
    items: list[SlotCoverageItem] = []
    for req in required_slots:
        matched_key = next(
            (k for k, v in extracted_slots.items() if str(v).strip() and slot_matches(req, k, str(v))),
            None,
        )
        if matched_key:
            items.append(
                SlotCoverageItem(
                    slot=req,
                    filled=True,
                    value=str(extracted_slots[matched_key])[:60],
                    source=str(slot_sources.get(matched_key, "")),
                )
            )
        else:
            items.append(SlotCoverageItem(slot=req, filled=False))
    return items


def compute_coverage_ratio(
    required_slots: list[str],
    extracted_slots: dict[str, str],
    asked_slots: list[str] | None = None,
    *,
    include_asked: bool = False,
) -> float:
    if not required_slots:
        return 1.0
    asked = asked_slots or []
    hit = 0
    for req in required_slots:
        filled = any(slot_matches(req, k, str(v)) and str(v).strip() for k, v in extracted_slots.items())
        was_asked = include_asked and any(slot_matches(req, a) for a in asked)
        if filled or was_asked:
            hit += 1
    return round(hit / len(required_slots), 4)


def get_missing_slots(
    slots_to_check: list[str],
    extracted_slots: dict[str, str],
    asked_slots: list[str],
) -> list[str]:
    return [
        req
        for req in slots_to_check
        if not any(slot_matches(req, k, str(v)) and str(v).strip() for k, v in extracted_slots.items())
        and not any(slot_matches(req, a) for a in asked_slots)
    ]


def should_stop_followup(
    *,
    followup_round: int,
    max_rounds: int,
    force_complete: bool,
    required_slots: list[str],
    critical_slots: list[str],
    extracted_slots: dict[str, str],
    asked_slots: list[str],
    zero_gain_streak: int,
    reopen_turn: bool = False,
) -> tuple[bool, str]:
    """四条件自适应收敛判定，返回 (是否停止追问, 停止原因)。"""
    if force_complete:
        return True, "patient_skip"
    if followup_round >= max_rounds:
        return True, "max_rounds_reached"
    if not reopen_turn and zero_gain_streak >= 2:
        return True, "zero_information_gain"

    crit_list = critical_slots or required_slots[:3]
    missing_crit = get_missing_slots(crit_list, extracted_slots, asked_slots)
    missing_req = get_missing_slots(required_slots, extracted_slots, asked_slots)
    total_cov = compute_coverage_ratio(required_slots, extracted_slots, asked_slots, include_asked=True)

    if required_slots and not missing_req:
        return True, "all_required_covered"
    if not reopen_turn and not missing_crit and total_cov >= 0.85:
        return True, "critical_and_coverage_met"
    return False, ""


def filter_redundant_followups(
    questions: list[dict[str, Any]],
    patient_text: str,
    asked_slots: list[str],
    extracted_slots: dict[str, str],
) -> list[dict[str, Any]]:
    """硬性去重与语境过滤：拦掉已填充/已追问槽位、已答事实的同义重复提问及明显离题模板问。"""
    out: list[dict[str, Any]] = []
    txt = patient_text or ""
    has_fever_info = bool(re.search(r"(发烧|发热|体温|没发烧|无发热|不发烧|3[789]\.\d|40)", txt))
    has_sputum_info = bool(re.search(r"(白痰|黄痰|黄绿痰|透明痰|无痰|没痰|干咳|有痰|痰中带血)", txt))
    has_discharge_info = bool(re.search(r"(白带|分泌物).{0,8}(黄|绿|白|豆腐渣|泡沫|异味|有味|臭|正常)", txt))
    has_duration_info = bool(
        re.search(r"(?:\d+|[一二两三四五六七八九十半]+)\s*(?:天|周|星期|礼拜|个月|月|年|小时|钟头)(?:了|多|左右|前|以上|余)?", txt)
    )
    has_age_info = bool(re.search(r"(?:\d+|[一二两三四五六七八九十]+)\s*(?:岁|周岁|个月大|月龄|天大|零\d+个月)", txt))
    is_fishbone = bool(re.search(r"(鱼刺|骨头卡|卡喉|卡嗓子)", txt))

    for q in questions:
        q_slot = str(q.get("slot", "")).strip()
        q_text = str(q.get("question", "")).strip()
        already_filled = any(slot_matches(q_slot, k, str(v)) and str(v).strip() for k, v in extracted_slots.items())
        already_asked = any(slot_matches(q_slot, a) for a in asked_slots)
        if already_filled or already_asked:
            continue
        if has_fever_info and re.search(r"(是否发热|有没有发烧|是否有发热|发热吗)", q_text):
            continue
        if has_sputum_info and re.search(r"(有没有痰|是否有痰|有无痰|痰.{0,4}颜色|什么痰)", q_text):
            continue
        if has_discharge_info and re.search(r"(?:分泌物|白带).{0,8}(?:颜色|气味|异味)", q_text):
            continue
        if (
            has_duration_info
            and re.search(r"(?:持续.{0,3}(?:多久|多长时间)|多久了|多长时间了|大约持续多长)", q_text)
            and not re.search(r"(每次|发作|频率)", q_text)
        ):
            continue
        if has_age_info and re.search(r"(?:年龄|多大|几岁)", q_text) and "体重" not in q_text:
            continue
        if is_fishbone and "听力" in q_text:
            continue
        if len(txt.strip()) >= 12 and re.search(r"请?(?:详细)?描述.*主要症状", q_text):
            continue
        out.append(q)
    return out


def infer_followup_options(slot: str, question: str) -> list[str]:
    """当模型漏填 options 时，基于槽位与问句语义确定性补全 3~4 个可点击快捷选项。"""
    blob = f"{slot} {question}"
    if any(k in blob for k in ("持续", "多久", "时长", "时间", "几天")):
        return ["1~3 天", "4~7 天", "1 周~1 个月", "1 个月以上/反复"]
    if any(k in blob for k in ("发热", "发烧", "体温")):
        return ["无发热", "低热 (37.3~38℃)", "中度发热 (38.1~39℃)", "高热 (>39℃)"]
    if "痰" in blob:
        return ["无痰/干咳", "白痰", "黄/绿痰", "痰中带血丝"]
    if any(k in blob for k in ("大便", "排便", "腹泻", "便血", "便秘")):
        return ["大便正常", "稀便/水样", "干结/便秘", "带黏液或血"]
    if any(k in blob for k in ("排尿", "血尿", "尿液")):
        return ["无明显异常", "尿频/尿急/尿痛", "夜尿增多", "尿色异常/疑似血尿"]
    if any(k in blob for k in ("部位", "位置", "哪里")):
        return ["局部固定", "左侧为主", "右侧为主", "多处或放射痛"]
    if any(k in blob for k in ("进食", "吃饭", "饭前", "饭后")):
        return ["饭前加重", "饭后加重", "空腹/夜间明显", "与进食无明显关系"]
    if any(k in blob for k in ("程度", "严重", "评分", "加重")):
        return ["轻度可忍", "中度影响生活", "明显加重", "时轻时重"]
    if any(k in blob for k in ("已用药", "用药", "检查", "治疗")):
        return ["暂未用药/检查", "已自行用药未缓解", "已就诊并检查", "用药后有所好转"]
    if "过敏" in blob:
        return ["否认过敏史", "药物过敏", "食物/接触过敏", "不确定"]
    if any(k in blob for k in ("月经", "末次", "停经")):
        return ["月经规律未推迟", "已推迟", "不规律/经量异常", "不适用/不确定"]
    if any(k in blob for k in ("体重", "年龄")):
        return ["请补充具体数值", "近期体重稳定", "不确定"]
    if any(k in blob for k in ("伴随", "其他症状")):
        return ["无其他不适", "伴发热/乏力", "伴恶心/头晕", "伴其他症状（请补充）"]
    if re.search(r"(是否|有没有|有无|吗[？?]?$)", question):
        return ["有", "没有", "偶尔/轻微", "不确定"]
    return ["轻微/偶尔", "较明显/持续", "已加重", "不确定（请补充）"]
