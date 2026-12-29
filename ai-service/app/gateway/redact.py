from __future__ import annotations

import re

# 常见个人隐私字段脱敏规则（在离开本机调用外部模型前、以及落库 summary/队列展示前执行；与 backend/app/main.py 保持一致）
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[\s\-]?)?(?:\(?1[3-9]\d\)?[\s\-]?\d{4}[\s\-]?\d{4})(?!\d)")
_MED_ID_RE = re.compile(r"((?:住院号|病历号|就诊卡号|门诊号|医保卡号|诊疗卡号)[：:\s#号]*)[A-Za-z0-9\-]{5,20}")
_ADDR_RE = re.compile(r"([\u4e00-\u9fa5]{2,12}(?:省|市|区|县)?[\u4e00-\u9fa5]{2,8}(?:路|街|巷|弄|小区|花园|大厦)\s*\d+[号栋幢单元室楼层\-—\d]*)")
_ADDR_BARE_RE = re.compile(
    r"(我住在?|住在?|地址[：:\s]*)([\u4e00-\u9fa5A-Za-z0-9]{2,16}?\d+(?:期|栋|幢|号|单元|室|楼)[\dA-Za-z\-—期栋幢号单元室楼层]*)"
)

# 严格中文姓氏集（百大+常见姓氏与复姓），避免误杀“我叫外卖”“我是他儿子”“我是学生”等日常搭配
_COMMON_SURNAMES = set(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳"
    "酆鲍史唐费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞"
    "熊纪舒屈项祝董梁杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌霍虞万支柯昝管卢莫经房裘缪干解应宗丁宣邓郁"
    "单杭洪包诸左石崔吉钮龚程嵇邢滑裴陆荣翁荀羊於惠甄曲家封芮羿储靳汲邴糜松井段富巫乌焦巴弓牧隗山谷车侯宓蓬全郗班仰秋仲伊宫宁"
    "仇栾暴甘钭厉戎祖武符刘景詹束龙叶幸司韶郜黎蓟薄印宿白怀蒲邰从鄂索咸籍赖卓蔺屠蒙池乔阴郁胥能苍双闻莘党翟谭贡劳逄姬申扶堵冉"
    "宰郦雍却璩桑桂濮牛寿通边扈燕冀郏浦尚农温别庄晏柴瞿阎充慕连茹习宦艾鱼容向古易慎戈廖庾终暨居衡步都耿满弘匡国文寇广禄阙东欧"
    "殳沃利蔚越夔隆师巩厍聂晁勾敖融冷訾辛阚那简饶空曾毋沙乜养鞠须丰巢关蒯相查后荆红游竺权逯盖益桓公"
)
_COMPOUND_SURNAMES = {
    "万俟", "司马", "上官", "欧阳", "夏侯", "诸葛", "闻人", "东方", "赫连", "皇甫", "尉迟",
    "公羊", "澹台", "公冶", "宗政", "濮阳", "淳于", "单于", "太叔", "申屠", "公孙", "仲孙",
    "轩辕", "令狐", "钟离", "宇文", "长孙", "慕容", "鲜于", "闾丘", "司徒", "司空", "亓官", "司寇",
}
_NON_NAME_WORDS = {
    "外卖", "医生", "护士", "老师", "朋友", "同事", "同学", "爸爸", "妈妈", "爷爷", "奶奶",
    "外公", "外婆", "老公", "老婆", "儿子", "女儿", "宝宝", "小孩", "学生", "孕妇", "病人",
    "患者", "大人", "老人", "男的", "女的", "这边", "这里", "那个", "这个", "大家", "我妈", "我爸",
    "高烧", "发烧", "长期", "常见", "通常", "经常", "正常", "异常", "目前", "明天", "今天", "昨天",
    "最近", "主要", "自己", "表示", "感觉", "描述", "主诉", "反馈", "反映", "希望", "想要", "打算",
}
_BAD_NAME_LEAD = tuple("我你他她这那其本有无不主自既已未正因昨今刚")
_BAD_NAME_TAIL_RE = re.compile(r"(女士|先生|同志|小姐|阿姨|叔叔|爷爷|奶奶|宝宝|同学|医生|护士|老师|病人|高烧|发烧|症状|血压|血糖|[了着过的地得吧吗呢啊呀])$")
_EXPLICIT_NAME_RE = re.compile(r"(患者姓名[：:\s]*|姓名[：:\s]*|大名[：:\s]*)([\u4e00-\u9fa5](?:\s?[\u4e00-\u9fa5]){1,3})")
_INTRO_NAME_RE = re.compile(
    r"(我叫|我是|她叫|他叫|名叫|患者)\s*([\u4e00-\u9fa5](?:\s?[\u4e00-\u9fa5]){1,3})(?=[，,。.;；\s]|$|今年|的|手|身|电|住|昨|最|男|女|\d|在|是|有|从|因|来)"
)


def _normalize_ascii_width(text: str) -> str:
    """将全角数字/字母/常见符号与全角空格转为半角，保留中文标点。"""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if code == 0x3000:
            out.append(" ")
        elif (
            0xFF10 <= code <= 0xFF19
            or 0xFF21 <= code <= 0xFF3A
            or 0xFF41 <= code <= 0xFF5A
            or ch in "（）＋－．＠＿"
        ):
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def _is_plausible_name(raw_name: str, *, strict_surname: bool) -> bool:
    clean = re.sub(r"\s+", "", raw_name)
    if len(clean) < 2 or len(clean) > 4:
        return False
    if clean in _NON_NAME_WORDS or clean.startswith(_BAD_NAME_LEAD):
        return False
    if _BAD_NAME_TAIL_RE.search(clean):
        return False
    if not strict_surname:
        return True
    if len(clean) == 4:
        return clean[:2] in _COMPOUND_SURNAMES
    return clean[0] in _COMMON_SURNAMES or clean[:2] in _COMPOUND_SURNAMES


def redact_pii(text: str) -> tuple[str, int]:
    """遮蔽常见敏感信息，返回 (脱敏文本, 替换次数)。"""
    if not text:
        return text, 0
    count = 0

    def _sub(pattern: re.Pattern[str], repl: str, src: str) -> str:
        nonlocal count
        result, n = pattern.subn(repl, src)
        count += n
        return result

    out = _normalize_ascii_width(text)

    def _mask_id_card(match: re.Match[str]) -> str:
        nonlocal count
        compact = re.sub(r"[\s\-]", "", match.group(0))
        if len(compact) == 18:
            count += 1
            return "[身份证号已脱敏]"
        return match.group(0)

    out = re.sub(r"(?<!\d)\d[\d\s\-]{15,24}[\dXx](?!\d)", _mask_id_card, out)
    out = _sub(_PHONE_RE, "[手机号已脱敏]", out)
    out = _sub(_EMAIL_RE, "[邮箱已脱敏]", out)

    def _mask_med_id(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return f"{match.group(1)}[编号已脱敏]"

    out = _MED_ID_RE.sub(_mask_med_id, out)
    out = _sub(_ADDR_RE, "[住址已脱敏]", out)

    def _mask_bare_addr(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return f"{match.group(1)}[住址已脱敏]"

    out = _ADDR_BARE_RE.sub(_mask_bare_addr, out)

    def _mask_explicit(match: re.Match[str]) -> str:
        nonlocal count
        prefix, name = match.group(1), match.group(2)
        clean = re.sub(r"\s+", "", name)
        if not _is_plausible_name(clean, strict_surname=False):
            return match.group(0)
        count += 1
        return f"{prefix}{clean[0]}**"

    def _mask_intro(match: re.Match[str]) -> str:
        nonlocal count
        prefix, name = match.group(1), match.group(2)
        clean = re.sub(r"\s+", "", name)
        if not _is_plausible_name(clean, strict_surname=True):
            return match.group(0)
        count += 1
        return f"{prefix}{clean[0]}**"

    out = _EXPLICIT_NAME_RE.sub(_mask_explicit, out)
    out = _INTRO_NAME_RE.sub(_mask_intro, out)
    return out, count


def redact_pii_text(text: str) -> str:
    """仅返回脱敏后的文本（便捷封装，保持单一真理源）。"""
    masked, _ = redact_pii(text)
    return masked
