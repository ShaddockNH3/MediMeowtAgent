from __future__ import annotations

from typing import Any

# 全选填结构化轻问卷配置（参考临床 OLDCARTS、IMCS-21 实证高频项与 12 科室 SKILL.md）
# 单一真理源：前端动态拉取展示，提交后作为结构化证据 [表1] / [疗1] 进入 ai-service Agent Loop。

VISIT_TYPES: list[dict[str, str]] = [
    {"value": "INITIAL", "label": "初诊（首次就诊 / 新发症状）"},
    {"value": "FOLLOWUP", "label": "复诊或慢病随访"},
]

PRIOR_MED_CHIPS: list[str] = [
    "暂未用药",
    "退烧药（布洛芬/对乙酰氨基酚）",
    "止痛药",
    "抗生素（阿莫西林/头孢等）",
    "外用药膏/激素药膏",
    "中成药/感冒药",
]

ICE_CONCERN_CHIPS: list[str] = [
    "想知道严不严重",
    "想确认要不要做检查",
    "复查指标或调药",
    "担心用药安全/过敏",
    "影响睡眠或日常工作",
]

UNIVERSAL_QUESTIONS: list[dict[str, Any]] = [
    {
        "key": "就诊对象",
        "label": "就诊对象",
        "multi": False,
        "options": ["本人", "儿童（宝宝）", "家人"],
    },
    {
        "key": "持续时间",
        "label": "大概持续多久",
        "multi": False,
        "options": ["今天刚出现", "1–3 天", "4–7 天", "1–4 周", "1–3 个月", "超过 3 个月"],
    },
    {
        "key": "难受程度",
        "label": "影响日常程度",
        "multi": False,
        "options": ["轻微", "中度（影响日常）", "严重（明显影响休息）"],
    },
    {
        "key": "体温情况",
        "label": "是否发热",
        "multi": False,
        "options": ["无发热", "低热（37.3–38℃）", "高热（≥38.1℃）", "没量过"],
    },
    {
        "key": "过敏史",
        "label": "药物或食物过敏史",
        "multi": False,
        "options": ["无已知过敏", "青霉素 / 头孢类", "海鲜 / 花粉等", "不确定"],
    },
]

DEPARTMENT_QUESTIONS: dict[str, list[dict[str, Any]]] = {
    "皮肤科": [
        {"key": "部位", "label": "主要部位", "multi": True, "options": ["头面部", "颈部/躯干", "四肢/手足", "其他部位"]},
        {"key": "外观特征", "label": "看起来或感觉像", "multi": True, "options": ["红斑/小红疹", "发痒", "风团/鼓包", "水疱或渗出", "脱屑/干裂"]},
        {"key": "诱因或接触史", "label": "近期新接触", "multi": True, "options": ["新洗衣液/护肤品", "海鲜/新食物", "1–4周内新服药", "植物/金属/蚊虫", "无明显新接触"]},
        {"key": "就诊前外用药", "label": "是否已涂药膏", "multi": False, "options": ["未涂任何药膏", "已涂激素药膏（如皮炎平）", "已涂其他药膏/偏方"]},
    ],
    "呼吸内科": [
        {"key": "主要症状", "label": "主要表现", "multi": True, "options": ["干咳", "咳嗽有痰", "鼻塞/流涕", "咽喉不适", "轻微气短", "夜间/晨起加重"]},
        {"key": "痰色", "label": "痰液情况", "multi": False, "options": ["无痰", "白色/透明痰", "黄绿色痰", "带血丝", "不确定"]},
        {"key": "既往呼吸病史", "label": "既往相关病史", "multi": True, "options": ["无", "过敏性鼻炎", "哮喘", "慢阻肺/支气管炎", "正在吃普利类降压药"]},
    ],
    "消化内科": [
        {"key": "部位", "label": "不适位置", "multi": True, "options": ["上腹部/胃部", "右上腹", "脐周", "下腹部", "位置不固定"]},
        {"key": "与进食关系", "label": "与进食关系", "multi": False, "options": ["空腹时加重", "饭后加重", "和进食无关", "不确定"]},
        {"key": "排便与伴随", "label": "伴随情况", "multi": True, "options": ["反酸/烧心", "恶心/呕吐", "腹泻", "便秘", "黑便/柏油样便", "近期明显消瘦"]},
    ],
    "儿科": [
        {"key": "年龄段", "label": "宝宝年龄段", "multi": False, "options": ["3 个月内", "3–12 个月", "1–3 岁", "3–6 岁", "6 岁以上"]},
        {"key": "精神状态", "label": "精神与反应", "multi": False, "options": ["和平常一样", "略倦/爱哭闹", "明显嗜睡难唤醒"]},
        {"key": "进食与尿量", "label": "喝水进食与24h尿量", "multi": False, "options": ["基本正常", "略微减少", "明显减少/半天没尿"]},
    ],
    "耳鼻喉科": [
        {"key": "侧别", "label": "受累侧别", "multi": False, "options": ["左侧", "右侧", "双侧"]},
        {"key": "主要症状", "label": "主要表现", "multi": True, "options": ["咽喉疼痛", "声音嘶哑", "鼻塞/流涕", "耳痛/耳闷", "耳鸣/听力下降", "吞咽费力", "转头眩晕"]},
        {"key": "诱因", "label": "近期诱因", "multi": True, "options": ["受凉/感冒", "用声过度", "花粉/尘螨接触", "鱼刺/掏耳史", "无明显诱因"]},
    ],
    "心内科": [
        {"key": "发作场景", "label": "什么时候更容易出现", "multi": False, "options": ["活动或激动时", "安静休息时", "饭后", "不确定"]},
        {"key": "持续分级", "label": "每次持续多久", "multi": False, "options": ["几秒钟", "数分钟（休息可缓解）", "超过 15 分钟", "持续不缓解"]},
        {"key": "伴随症状", "label": "是否伴随", "multi": True, "options": ["无明显伴随", "轻微头晕", "气短/乏力", "下肢水肿", "出冷汗", "压榨性胸痛持续不缓解"]},
        {"key": "既往慢病史", "label": "既往慢病史", "multi": True, "options": ["无", "高血压", "糖尿病", "血脂异常", "既往心脏病"]},
    ],
    "妇科": [
        {"key": "末次月经(LMP)", "label": "月经与停经情况", "multi": False, "options": ["月经规律未推迟", "推迟 7 天内", "推迟/停经超过 7 天", "绝经后", "不确定"]},
        {"key": "主要症状", "label": "主要表现", "multi": True, "options": ["下腹坠痛/痛经", "分泌物异味/变色", "外阴瘙痒", "非经期出血", "同房后出血"]},
        {"key": "婚育与避孕", "label": "近期妊娠可能", "multi": False, "options": ["无妊娠可能", "有可能（需排查）", "已确认怀孕"]},
    ],
    "骨科": [
        {"key": "受伤或起病方式", "label": "起病方式", "multi": False, "options": ["外伤/扭伤/摔倒", "搬重物后突发", "慢性劳损慢慢加重", "无明显诱因"]},
        {"key": "疼痛部位与放射", "label": "受累部位与放射", "multi": True, "options": ["颈肩部", "腰背部", "膝/踝/其他关节", "向手脚放射", "伴麻木或无力"]},
        {"key": "排便与鞍区", "label": "是否伴排尿/麻木异常", "multi": False, "options": ["无上述异常", "会阴麻木或排尿异常"]},
    ],
    "神经内科": [
        {"key": "起病速度", "label": "症状怎么出现", "multi": False, "options": ["几秒/几分钟内突然", "数小时到几天", "几周以上逐渐加重"]},
        {"key": "主要表现", "label": "主要感受", "multi": True, "options": ["搏动性头痛", "头晕天旋地转", "头昏迷糊", "手脚麻木", "失眠/睡眠差", "记忆力下降"]},
        {"key": "伴随警示", "label": "是否伴随", "multi": False, "options": ["无明显伴随", "畏光/恶心", "口角歪斜/说话不清/单侧无力"]},
    ],
    "内分泌科": [
        {"key": "主要表现", "label": "主要表现", "multi": True, "options": ["口渴多饮多尿", "近期明显消瘦", "怕热多汗/手抖", "畏寒乏力/浮肿", "体检血糖/甲功异常"]},
        {"key": "近期监测", "label": "是否有近期指标", "multi": False, "options": ["暂无", "有血糖记录", "有糖化/甲功报告可拍照"]},
    ],
    "眼科": [
        {"key": "受累侧别", "label": "哪只眼睛", "multi": False, "options": ["左眼", "右眼", "双眼"]},
        {"key": "主要症状", "label": "主要表现", "multi": True, "options": ["眼红/分泌物", "眼痛/眼胀", "畏光/流泪", "视力逐渐模糊", "突发视力骤降", "飞蚊/闪光感", "重影"]},
        {"key": "佩戴史", "label": "隐形眼镜/高度近视", "multi": False, "options": ["无", "佩戴隐形眼镜", "高度近视", "有糖尿病史"]},
    ],
    "泌尿外科": [
        {"key": "排尿症状", "label": "排尿情况", "multi": True, "options": ["尿频", "尿急", "尿痛", "尿线细/尿不尽", "夜尿增多", "排尿困难"]},
        {"key": "血尿情况", "label": "是否有血尿", "multi": False, "options": ["无", "体检隐血", "肉眼可见发红/血尿"]},
        {"key": "疼痛位置", "label": "是否伴疼痛", "multi": True, "options": ["无明显疼痛", "下腹部不适", "腰部酸痛/绞痛", "放射至腹股沟/会阴"]},
    ],
}


def get_questionnaire_schema() -> dict[str, Any]:
    return {
        "visit_types": VISIT_TYPES,
        "prior_med_chips": PRIOR_MED_CHIPS,
        "ice_concern_chips": ICE_CONCERN_CHIPS,
        "universal": UNIVERSAL_QUESTIONS,
        "by_department": DEPARTMENT_QUESTIONS,
    }
