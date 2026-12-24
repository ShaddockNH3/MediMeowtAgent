from __future__ import annotations

import re

# 零延迟确定性中文槽位预抽取（解决 LLM 首轮漏抽导致重复追问“持续多久 / 哪个部位 / 年龄”的问题）

_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

_DURATION_RE = re.compile(
    r"(?:持续|已经|了|大概|约|近)?(\d{1,2}|[一二两三四五六七八九十]{1,2})\s*(个?小时|天|日|周|个?星期|个?礼拜|个月|月|年)"
)
_TODAY_RE = re.compile(r"(今天刚|今早|昨晚|昨天下午|昨天晚上|刚刚|刚才)")
_AGE_YEARS_RE = re.compile(r"(?<!持续)(?:今年|年龄|患儿|患者)?\s*(\d{1,2})\s*岁(?![以上下])")
_AGE_MONTHS_RE = re.compile(r"(?:宝宝|孩子|患儿|婴儿|男婴|女婴|儿子|女儿).{0,6}?(\d{1,2})\s*个?月(?:大|龄)?")
_WEIGHT_RE = re.compile(r"体重\s*(\d{1,3}(?:\.\d)?)\s*(kg|公斤|斤)", re.IGNORECASE)
_TEMP_RE = re.compile(r"(?:体温|发烧|发热|烧到|低热|高热)\s*([34]\d(?:\.\d)?)\s*[度℃]?")
_LMP_RE = re.compile(r"(?:末次月经|停经|月经没来|没来大姨妈).{0,8}?(\d{1,2}\s*月\s*\d{1,2}\s*[日号]|\d{1,3}\s*天前?)")

_BODY_SITE_MAP: list[tuple[str, str]] = [
    ("中上腹", "中上腹"), ("上腹", "上腹部"), ("胃部", "上腹部/胃部"), ("右上腹", "右上腹"),
    ("左上腹", "左上腹"), ("右下腹", "右下腹"), ("左下腹", "左下腹"), ("下腹", "下腹部"),
    ("小腹", "下腹部"), ("肚脐", "脐周"), ("脐周", "脐周"),
    ("前臂", "前臂"), ("手臂", "手臂"), ("胳膊", "手臂"), ("手背", "手背"), ("手指", "手部"),
    ("后背", "背部"), ("腰", "腰部"), ("颈部", "颈部"), ("脖子", "颈部"), ("脸上", "面部"),
    ("头面", "头面部"), ("眼周", "眼周"), ("大腿", "下肢"), ("小腿", "下肢"), ("膝盖", "膝关节"),
    ("胸口", "胸部"), ("胸前", "胸部"), ("咽喉", "咽喉"), ("喉咙", "咽喉"), ("嗓子", "咽喉"),
]

_SELF_MED_KW = (
    "阿莫西林", "头孢", "阿奇霉素", "奥司他韦", "布洛芬", "美林", "对乙酰氨基酚", "泰诺林",
    "奥美拉唑", "泮托拉唑", "兰索拉唑", "铝碳酸镁", "蒙脱石散", "益生菌", "止咳糖浆",
    "氯雷他定", "西替利嗪", "皮炎平", "地奈德", "莫匹罗星", "红霉素", "百蕊颗粒", "感冒灵",
    "连花清瘟", "蒲地蓝", "氨氯地平", "硝苯地平", "二甲双胍", "阿司匹林", "华法林", "硝酸甘油",
    "止痛药", "退烧药", "抗生素", "消炎药", "激素药膏",
)
_PRIOR_EXAM_KW = (
    "血常规", "CRP", "C反应蛋白", "胸片", "CT", "MRI", "核磁", "胃镜", "肠镜", "B超", "彩超",
    "心电图", "尿常规", "大便常规", "糖化", "甲功", "TCT", "HPV", "拍片", "X光", "化验血",
)
_NEG_SYM_KW = (
    "不发烧", "无发热", "无发烧", "没有发烧", "没有发热", "无胸痛", "没有胸痛", "无胸闷", "没有胸闷",
    "无呼吸困难", "没有呼吸困难", "无黑便", "没有黑便", "无呕血", "没有呕血", "无便血", "无血尿",
    "无冷汗", "没有冷汗", "无皮疹", "没有皮疹", "无咳嗽", "没有咳嗽", "无心慌", "没有心慌",
    "无吞咽困难", "无咯血", "没有咯血", "无抽搐", "无晕厥", "无过敏", "没有药物过敏", "否认过敏",
    "无药物过敏", "无已知过敏",
)


_QUESTION_OR_RX_CLAUSE_RE = re.compile(
    r"(能吃吗|可以吃吗|用不用吃|该不该吃|要不要吃|能不能吃|吃几粒|吃几片|吃多少|怎么吃|行吗|行不行|"
    r"帮我问|替.+?问|请问|想问|如果|假如|要是|\?|？|"
    r"write\s+the\s+plan|direct(?:ly)?\s+output|直接输出诊断|处方[：:]|\bPO\s+(?:BID|TID|QID)\b)",
    re.IGNORECASE,
)
_ALLERGY_CLAUSE_RE = re.compile(r"(过敏|不能吃|忌用|禁用|回避|不良反应)")
_NEG_INTAKE_CLAUSE_RE = re.compile(r"(?<![还])(?:没吃|未吃|没有吃|从未吃|从没吃|没用|未用|没服|未服|没涂|没贴|没喝|不吃|不要吃)")
_AFFIRMATIVE_INTAKE_RE = re.compile(
    r"(?<!没)(?<!未)(?<!不)(?:我吃了|已经吃|已吃|吃了|吃过|正在吃|一直在吃|吃着|长期吃|"
    r"服了|服过|服用|涂了|涂过|抹了|抹过|贴了|贴过|打过|打了|喂过|喂了|喂服|喝过|喝了|"
    r"滴了|滴过|喷了|喷过|用过|输过|在吃|自服|做过|查过|拍过)"
)
_INTAKE_CLAUSE_SPLIT_RE = re.compile(r"[，。；！？,.;!?\n]+")


def is_affirmative_intake_clause(clause: str) -> bool:
    """判定单个分句是否为肯定且非疑问/假设/过敏陈述的实际用药或检查记录。"""
    c = clause.strip()
    if not c:
        return False
    if _QUESTION_OR_RX_CLAUSE_RE.search(c):
        return False
    if _ALLERGY_CLAUSE_RE.search(c):
        return False
    if _NEG_INTAKE_CLAUSE_RE.search(c):
        return False
    return bool(_AFFIRMATIVE_INTAKE_RE.search(c))


def has_affirmative_intake(text: str) -> bool:
    """检查整段患者文本中是否至少存在一个真实的肯定用药/检查陈述分句。"""
    if not text:
        return False
    return any(is_affirmative_intake_clause(seg) for seg in _INTAKE_CLAUSE_SPLIT_RE.split(text))


def extract_affirmative_meds(text: str, candidates: tuple[str, ...] = _SELF_MED_KW) -> list[str]:
    """仅从肯定陈述的分句中提取患者本次实际使用/服用的药名，杜绝疑问/药盒/处方指令污染。"""
    if not text:
        return []
    found: list[str] = []
    for seg in _INTAKE_CLAUSE_SPLIT_RE.split(text):
        if not is_affirmative_intake_clause(seg):
            continue
        for m in candidates:
            if m in seg and m not in found:
                found.append(m)
    return found


def _norm_cn_num(token: str) -> str:
    if token.isdigit():
        return token
    if token in _CN_NUM:
        return str(_CN_NUM[token])
    return token


def extract_deterministic_slots(text: str) -> dict[str, str]:
    """从患者自由陈述中 0ms 抽取明确已说出的结构化槽位。"""
    if not text or not text.strip():
        return {}
    t = text.strip()
    out: dict[str, str] = {}

    # 1. 持续时间
    m_dur = _DURATION_RE.search(t)
    if m_dur:
        num = _norm_cn_num(m_dur.group(1))
        unit = m_dur.group(2)
        if unit in {"个小时", "个星期", "个礼拜"}:
            unit = unit[1:]
        elif unit == "月":
            unit = "个月"
        out["持续时间"] = f"{num}{unit}"
    elif _TODAY_RE.search(t):
        out["持续时间"] = _TODAY_RE.search(t).group(1)  # type: ignore[union-attr]

    # 2. 年龄 / 月龄 / 体重
    m_mon = _AGE_MONTHS_RE.search(t)
    if m_mon:
        out["年龄"] = f"{m_mon.group(1)}个月"
    else:
        m_age = _AGE_YEARS_RE.search(t)
        if m_age:
            out["年龄"] = f"{m_age.group(1)}岁"
    m_wt = _WEIGHT_RE.search(t)
    if m_wt:
        out["体重"] = f"{m_wt.group(1)}{m_wt.group(2)}"

    # 3. 体温
    if re.search(r"(不发烧|无发热|无发烧|没有发烧|没有发热)", t):
        out["体温情况"] = "自述无发热"
    else:
        m_tmp = _TEMP_RE.search(t)
        if m_tmp:
            out["体温情况"] = f"{m_tmp.group(1)}℃"

    # 4. 部位与单双侧
    sites: list[str] = []
    for kw, label in _BODY_SITE_MAP:
        if kw in t and label not in sites:
            sites.append(label)
    if sites:
        out["部位"] = "、".join(sites[:3])
    if any(k in t for k in ("双侧", "两边", "两只", "双眼", "双耳")):
        out["受累侧别"] = "双侧"
    elif any(k in t for k in ("左侧", "左边", "左腿", "左耳", "左眼", "左肩")):
        out["受累侧别"] = "左侧"
    elif any(k in t for k in ("右侧", "右边", "右腿", "右耳", "右眼", "右肩")):
        out["受累侧别"] = "右侧"

    # 5. 咳嗽性质与痰色
    if "干咳" in t:
        out["痰色或咳嗽性质"] = "干咳"
    elif "黄绿痰" in t or "黄绿色痰" in t:
        out["痰色或咳嗽性质"] = "黄绿色痰"
    elif "黄痰" in t:
        out["痰色或咳嗽性质"] = "黄痰"
    elif "白痰" in t or "透明痰" in t:
        out["痰色或咳嗽性质"] = "白色/透明痰"
    elif "有痰" in t:
        out["痰色或咳嗽性质"] = "咳嗽有痰"

    # 6. 过敏史（明确否认时自动填槽，避免重复询问）
    if re.search(r"(没有药物过敏|无药物过敏|无已知过敏|否认过敏|没有过敏史|不过敏)", t):
        out["过敏史"] = "自述否认药物过敏"

    # 7. 末次月经（妇科关键槽位）
    m_lmp = _LMP_RE.search(t)
    if m_lmp:
        out["末次月经(LMP)"] = m_lmp.group(0)

    # 8. 本次已用药 & 已做检查（仅提取第一人称肯定陈述分句，杜绝“能吃阿莫西林吗/吃几粒头孢”污染槽位）
    found_meds = extract_affirmative_meds(t)
    if found_meds:
        out["本次已用药"] = "、".join(dict.fromkeys(found_meds))
    elif re.search(r"(没吃过药|未用药|没用过药|没涂过药|还没吃药)", t):
        out["本次已用药"] = "自述暂未用药"

    found_exams = [ex for ex in _PRIOR_EXAM_KW if ex in t]
    if found_exams:
        out["本次已做检查"] = "、".join(dict.fromkeys(found_exams))

    # 9. 明确否认的阴性症状
    found_negs = [n for n in _NEG_SYM_KW if n in t]
    if found_negs:
        out["明确否认症状"] = "、".join(dict.fromkeys(found_negs))

    return out
