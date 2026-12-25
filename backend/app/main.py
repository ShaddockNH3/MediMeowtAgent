from __future__ import annotations

import ipaddress
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.config import CORS_ORIGINS, MAX_UPLOAD_BYTES, SKILLS_DIR, UPLOAD_DIR
from app.db import (
    AttachmentRecord,
    Base,
    GuardConfigRow,
    IntakeSession,
    PatientProfile,
    ProviderConfigRow,
    SessionLocal,
    TraceRecord,
    User,
    engine,
    get_db,
)
from app.grpc_client import AIGrpcClient
from app.questionnaires import get_questionnaire_schema
from app.security import create_token, get_current_user, hash_password, require_doctor, verify_password

grpc_client = AIGrpcClient()


def _seed_defaults() -> None:
    Base.metadata.create_all(bind=engine)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    db = SessionLocal()
    try:
        # 种子演示账号（仅用于本地演示）
        if not db.query(User).filter_by(account="D-1001").first():
            db.add(
                User(
                    account="D-1001",
                    display_name="值班医师",
                    role="doctor",
                    department="皮肤科",
                    password_hash=hash_password("medmind123"),
                )
            )
        demo_patient = db.query(User).filter_by(account="13800000001").first()
        if not demo_patient:
            demo_patient = User(
                account="13800000001",
                display_name="林女士（演示）",
                role="patient",
                password_hash=hash_password("medmind123"),
            )
            db.add(demo_patient)
            db.flush()
        if not db.query(PatientProfile).filter_by(user_id=demo_patient.id).first():
            db.add(
                PatientProfile(
                    user_id=demo_patient.id,
                    relation="本人",
                    label="本人",
                    sex="女",
                    birth_date="1997-04-12",
                    height_cm="163",
                    weight_kg="52",
                    pregnancy_status="无妊娠/哺乳",
                    allergy_status="PRESENT",
                    allergies=[{"substance": "青霉素", "reaction": "全身皮疹", "severity": "中度"}],
                    pmh=["过敏性鼻炎"],
                    medications=[{"name": "氯雷他定片", "dose_note": "季节性按需"}],
                    family_history="否认直系亲属高血压、糖尿病史",
                    smoking_alcohol="不吸烟，偶饮酒",
                    is_default=True,
                )
            )

        # 默认模型服务商配置（密钥留空时由 ai-service 回落环境变量）
        defaults = [
            ("glm", "智谱 GLM", "https://open.bigmodel.cn/api/paas/v4", "glm-4v-flash", True, True, "默认主模型（视觉 + 文本），留空密钥回落环境变量。"),
            ("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat", False, True, "备用文本路由，主模型异常时自动切换。"),
            ("ollama", "本地 Ollama", "http://localhost:11434/v1", "qwen2.5:7b", False, False, "本地离线兜底服务。"),
            ("vllm", "本地 vLLM", "http://localhost:8001/v1", "ShaddockNH3/mediguard-mini-4b-grpo", False, False, "预留用于 MediGuard-Mini（默认 ShaddockNH3/mediguard-mini-4b-grpo；备选 Qwen/Qwen3.5-4B 或超轻量 ShaddockNH3/mediguard-mini-2b-sft）。"),
            ("custom", "自定义 OpenAI 兼容", "https://api.example.com/v1", "custom-model", False, True, "任意兼容 Chat Completions 接口的服务商。"),
        ]
        for pid, name, base, model, en, rd, note in defaults:
            if not db.query(ProviderConfigRow).filter_by(provider_id=pid).first():
                db.add(
                    ProviderConfigRow(
                        provider_id=pid,
                        name=name,
                        base_url=base,
                        api_key="",
                        model=model,
                        enabled=en,
                        redact_pii=rd,
                        note=note,
                    )
                )

        if not db.query(GuardConfigRow).filter_by(id="default").first():
            db.add(
                GuardConfigRow(
                    id="default",
                    mode="off",
                    base_url="http://localhost:8001/v1",
                    api_key="",
                    model="ShaddockNH3/mediguard-mini-4b-grpo",
                    timeout_s=5.0,
                    max_tokens=256,
                    disable_thinking=True,
                    redact_pii=False,
                )
            )

        # 幂等清洗历史存量 summary 与患者气泡中的明文隐私（对齐最新脱敏规则）
        for sess in db.query(IntakeSession).all():
            changed = False
            if sess.summary:
                redacted_sum = _redact_summary_text(sess.summary)
                if redacted_sum != sess.summary:
                    sess.summary = redacted_sum
                    changed = True
            msgs = sess.messages or []
            if msgs:
                new_msgs = []
                msg_changed = False
                for m in msgs:
                    if isinstance(m, dict) and m.get("role") == "patient" and isinstance(m.get("content"), str):
                        rc = _redact_summary_text(m["content"])
                        if rc != m["content"]:
                            m = {**m, "content": rc}
                            msg_changed = True
                    new_msgs.append(m)
                if msg_changed:
                    sess.messages = new_msgs
                    changed = True
            if changed:
                db.add(sess)

        db.commit()
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    _seed_defaults()
    yield


app = FastAPI(title="MedMind API", version="2.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_request_id(request: Request, call_next):
    rid = request.headers.get("X-Request-Id") or f"req_{uuid.uuid4().hex[:10]}"
    request.state.request_id = rid
    resp = await call_next(request)
    resp.headers["X-Request-Id"] = rid
    return resp


# -------------------- Health --------------------
@app.get("/health")
def health():
    return {"ok": True, "version": "2.0.0"}


@app.get("/health/ready")
def health_ready(db: Session = Depends(get_db)):
    db_ok = True
    try:
        db.query(User).limit(1).all()
    except Exception:  # noqa: BLE001
        db_ok = False
    ai = grpc_client.health()
    return {"ok": db_ok and ai.get("ok", False), "db": db_ok, "ai_service": ai}


# -------------------- Auth --------------------
class LoginRequest(BaseModel):
    account: str
    password: str
    role: str = "patient"


class RegisterRequest(BaseModel):
    account: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=6)
    display_name: str = Field(default="", max_length=40)


@app.post("/api/auth/register")
def register(body: RegisterRequest, db: Session = Depends(get_db)):
    account = body.account.strip()
    if not account:
        raise HTTPException(status_code=400, detail="请填写手机号或账号")
    if db.query(User).filter_by(account=account).first():
        raise HTTPException(status_code=409, detail="该账号已注册")
    label = body.display_name.strip()
    if not label:
        suffix = account[-4:] if len(account) >= 4 else account
        label = f"用户 {suffix}"
    user = User(
        account=account,
        display_name=label,
        role="patient",
        password_hash=hash_password(body.password),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = create_token(user.id, user.role, user.display_name)
    return {"token": token, "user": {"id": user.id, "account": user.account, "name": user.display_name, "role": user.role}}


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


def _normalize_ascii_width(text: str) -> str:
    """将全角数字/字母/常见符号与全角空格转为半角，保留中文标点。"""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if code == 0x3000:
            out.append(" ")
        elif (
            0xFF10 <= code <= 0xFF19  # ０-９
            or 0xFF21 <= code <= 0xFF3A  # Ａ-Ｚ
            or 0xFF41 <= code <= 0xFF5A  # ａ-ｚ
            or ch in "（）＋－．＠＿"
        ):
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def _redact_summary_text(text: str) -> str:
    """落库摘要/医生队列/患者气泡统一脱敏（与 ai-service/app/gateway/redact.py 保持一致）。"""
    if not text:
        return text
    out = _normalize_ascii_width(text)

    def _mask_id_card(m: re.Match[str]) -> str:
        compact = re.sub(r"[\s\-]", "", m.group(0))
        return "[身份证号已脱敏]" if len(compact) == 18 else m.group(0)

    out = re.sub(r"(?<!\d)\d[\d\s\-]{15,24}[\dXx](?!\d)", _mask_id_card, out)
    out = re.sub(r"(?<!\d)(?:\+?86[\s\-]?)?(?:\(?1[3-9]\d\)?[\s\-]?\d{4}[\s\-]?\d{4})(?!\d)", "[手机号已脱敏]", out)
    out = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[邮箱已脱敏]", out)
    out = re.sub(r"((?:住院号|病历号|就诊卡号|门诊号|医保卡号|诊疗卡号)[：:\s#号]*)[A-Za-z0-9\-]{5,20}", r"\1[编号已脱敏]", out)
    out = re.sub(r"([\u4e00-\u9fa5]{2,12}(?:省|市|区|县)?[\u4e00-\u9fa5]{2,8}(?:路|街|巷|弄|小区|花园|大厦)\s*\d+[号栋幢单元室楼层\-—\d]*)", "[住址已脱敏]", out)
    out = re.sub(
        r"(我住在?|住在?|地址[：:\s]*)([\u4e00-\u9fa5A-Za-z0-9]{2,16}?\d+(?:期|栋|幢|号|单元|室|楼)[\dA-Za-z\-—期栋幢号单元室楼层]*)",
        r"\1[住址已脱敏]",
        out,
    )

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

    def _mask_explicit(m: re.Match[str]) -> str:
        prefix, name = m.group(1), m.group(2)
        clean = re.sub(r"\s+", "", name)
        if not _is_plausible_name(clean, strict_surname=False):
            return m.group(0)
        return f"{prefix}{clean[0]}**"

    def _mask_intro(m: re.Match[str]) -> str:
        prefix, name = m.group(1), m.group(2)
        clean = re.sub(r"\s+", "", name)
        if not _is_plausible_name(clean, strict_surname=True):
            return m.group(0)
        return f"{prefix}{clean[0]}**"

    out = re.sub(r"(患者姓名[：:\s]*|姓名[：:\s]*|大名[：:\s]*)([\u4e00-\u9fa5](?:\s?[\u4e00-\u9fa5]){1,3})", _mask_explicit, out)
    out = re.sub(
        r"(我叫|我是|她叫|他叫|名叫|患者)\s*([\u4e00-\u9fa5](?:\s?[\u4e00-\u9fa5]){1,3})(?=[，,。.;；\s]|$|今年|的|手|身|电|住|昨|最|男|女|\d|在|是|有|从|因|来)",
        _mask_intro,
        out,
    )
    return out


def _parse_normalized_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """将标准 IP、IPv4-mapped IPv6、十进制/十六进制/八进制整数地址规范化为 IP 对象。"""
    cleaned = host.strip("[]")
    try:
        ip = ipaddress.ip_address(cleaned)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        return ip
    except ValueError:
        pass
    # 处理 2852039166 / 0xA9FEA9FE / 0251.0376.0251.0376 等变体
    try:
        if re.fullmatch(r"0x[0-9a-fA-F]+", cleaned):
            return ipaddress.IPv4Address(int(cleaned, 16))
        if re.fullmatch(r"\d+", cleaned):
            return ipaddress.IPv4Address(int(cleaned, 10))
        if re.fullmatch(r"0\d+", cleaned):
            return ipaddress.IPv4Address(int(cleaned, 8))
    except (ValueError, OverflowError):
        return None
    parts = cleaned.split(".")
    if 2 <= len(parts) <= 4 and all(re.fullmatch(r"(?:0x[0-9a-fA-F]+|\d+)", p) for p in parts):
        try:
            vals = [int(p, 0) for p in parts]
            if len(vals) == 4 and all(0 <= v <= 255 for v in vals):
                return ipaddress.IPv4Address(".".join(str(v) for v in vals))
        except ValueError:
            return None
    return None


def _validate_provider_url(raw_url: str) -> None:
    """防御 SSRF：规范化 IP 后拒绝云元数据、link-local、私有/保留/未指定地址（本地 Ollama/vLLM loopback 显式放行）。"""
    u = urlparse(raw_url.strip())
    if u.scheme not in {"http", "https"} or not u.hostname:
        raise HTTPException(status_code=400, detail="接口地址必须是有效的 http(s) URL")
    host = u.hostname.lower().rstrip(".")
    if host in {"169.254.169.254", "metadata.google.internal", "metadata.goog"}:
        raise HTTPException(status_code=400, detail="不允许访问元数据地址")
    if host in {"localhost", "127.0.0.1", "::1"}:
        return
    ip = _parse_normalized_ip(host)
    if ip is not None:
        if ip.is_loopback:
            # 仅显式字面量 localhost/127.0.0.1/::1 放行，避免 2130706433 / [::ffff:127.0.0.1] 绕过
            raise HTTPException(status_code=400, detail="不允许使用非标准回环地址格式")
        if ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified or ip.is_private:
            raise HTTPException(status_code=400, detail="不允许访问内网或元数据地址")


@app.post("/api/auth/login")
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter_by(account=body.account.strip()).first()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="账号或密码错误")
    if body.role and body.role in {"patient", "doctor"} and user.role != body.role:
        raise HTTPException(status_code=403, detail=f"该账号不是{'医生' if body.role == 'doctor' else '患者'}账号，请切换角色后登录")
    token = create_token(user.id, user.role, user.display_name, user.department)
    return {
        "token": token,
        "user": {
            "id": user.id,
            "account": user.account,
            "name": user.display_name,
            "role": user.role,
            "department": user.department,
        },
    }


@app.get("/api/auth/me")
def me(user: dict = Depends(get_current_user)):
    return {
        "id": user["sub"],
        "account": user.get("account", ""),
        "name": user.get("name", ""),
        "role": user.get("role", "patient"),
        "department": user.get("dept", ""),
    }


# -------------------- Patient Profiles (L1 Persistent Health Record) --------------------
def _calc_age_info(birth_date: str) -> tuple[int | None, int | None, str]:
    raw = (birth_date or "").strip()
    if not raw:
        return None, None, ""
    now = datetime.now(timezone.utc)
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            dob = datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        elif re.fullmatch(r"\d{4}", raw):
            dob = datetime(int(raw), 1, 1, tzinfo=timezone.utc)
        else:
            return None, None, raw
        months = (now.year - dob.year) * 12 + (now.month - dob.month)
        if now.day < dob.day:
            months -= 1
        months = max(0, months)
        years = months // 12
        if years < 2:
            return years, months, f"{months} 个月"
        return years, months, f"{years} 岁"
    except ValueError:
        return None, None, ""


def _calc_bmi(height_cm: str, weight_kg: str) -> float | None:
    try:
        h = float(height_cm)
        w = float(weight_kg)
        if h <= 30 or h > 250 or w <= 0 or w > 350:
            return None
        return round(w / ((h / 100.0) ** 2), 1)
    except (TypeError, ValueError):
        return None


def _serialize_profile(p: PatientProfile) -> dict[str, Any]:
    age_years, age_months, age_label = _calc_age_info(p.birth_date)
    bmi = _calc_bmi(p.height_cm, p.weight_kg)
    completeness_fields = [p.sex, p.birth_date, p.height_cm, p.weight_kg, p.allergy_status != "UNKNOWN"]
    filled = sum(1 for x in completeness_fields if x)
    return {
        "id": p.id,
        "relation": p.relation,
        "label": p.label,
        "sex": p.sex,
        "birth_date": p.birth_date,
        "age_years": age_years,
        "age_months": age_months,
        "age_label": age_label,
        "height_cm": p.height_cm,
        "weight_kg": p.weight_kg,
        "bmi": bmi,
        "pregnancy_status": p.pregnancy_status,
        "allergy_status": p.allergy_status,
        "allergies": p.allergies or [],
        "pmh": p.pmh or [],
        "medications": p.medications or [],
        "family_history": p.family_history or "",
        "smoking_alcohol": p.smoking_alcohol or "",
        "is_default": p.is_default,
        "complete_basic": bool(p.sex and p.birth_date and p.allergy_status != "UNKNOWN"),
        "completion_pct": int(round(filled / len(completeness_fields) * 100)),
        "updated_at": p.updated_at.isoformat() if p.updated_at else "",
    }


class ProfileUpsertRequest(BaseModel):
    relation: str = Field(default="本人", max_length=20)
    label: str = Field(default="本人", max_length=60)
    sex: str = Field(default="", max_length=16)
    birth_date: str = Field(default="", max_length=16)
    height_cm: str = Field(default="", max_length=16)
    weight_kg: str = Field(default="", max_length=16)
    pregnancy_status: str = Field(default="不适用", max_length=24)
    allergy_status: str = Field(default="UNKNOWN", max_length=16)
    allergies: list[dict[str, Any]] = Field(default_factory=list)
    pmh: list[str] = Field(default_factory=list)
    medications: list[dict[str, Any]] = Field(default_factory=list)
    family_history: str = Field(default="", max_length=500)
    smoking_alcohol: str = Field(default="", max_length=120)
    is_default: bool = True


def _apply_profile_fields(p: PatientProfile, body: ProfileUpsertRequest) -> None:
    p.relation = body.relation.strip() or "本人"
    p.label = body.label.strip() or p.relation
    p.sex = body.sex.strip()
    p.birth_date = body.birth_date.strip()
    p.height_cm = str(body.height_cm).strip()
    p.weight_kg = str(body.weight_kg).strip()
    p.pregnancy_status = body.pregnancy_status.strip() or "不适用"
    p.allergy_status = body.allergy_status if body.allergy_status in {"UNKNOWN", "DENIED", "PRESENT"} else "UNKNOWN"
    p.allergies = [
        {
            "substance": str(a.get("substance", "")).strip(),
            "reaction": str(a.get("reaction", "")).strip(),
            "severity": str(a.get("severity", "中度")).strip(),
        }
        for a in (body.allergies or [])
        if isinstance(a, dict) and str(a.get("substance", "")).strip()
    ]
    if p.allergy_status == "DENIED":
        p.allergies = []
    elif p.allergies and p.allergy_status == "UNKNOWN":
        p.allergy_status = "PRESENT"
    p.pmh = [str(x).strip() for x in (body.pmh or []) if str(x).strip()]
    p.medications = [
        {
            "name": str(m.get("name", "")).strip(),
            "dose_note": str(m.get("dose_note", "")).strip(),
        }
        for m in (body.medications or [])
        if isinstance(m, dict) and str(m.get("name", "")).strip()
    ]
    p.family_history = body.family_history.strip()
    p.smoking_alcohol = body.smoking_alcohol.strip()
    p.is_default = bool(body.is_default)


@app.get("/api/profiles")
def list_profiles(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(PatientProfile)
        .filter_by(user_id=user["sub"])
        .order_by(desc(PatientProfile.is_default), desc(PatientProfile.updated_at))
        .all()
    )
    return {"items": [_serialize_profile(r) for r in rows]}


@app.post("/api/profiles")
def create_profile(body: ProfileUpsertRequest, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    if body.is_default:
        db.query(PatientProfile).filter_by(user_id=user["sub"]).update({"is_default": False})
    p = PatientProfile(user_id=user["sub"])
    _apply_profile_fields(p, body)
    db.add(p)
    db.commit()
    db.refresh(p)
    return _serialize_profile(p)


@app.put("/api/profiles/{profile_id}")
def update_profile(profile_id: str, body: ProfileUpsertRequest, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    p = db.query(PatientProfile).filter_by(id=profile_id, user_id=user["sub"]).first()
    if not p:
        raise HTTPException(status_code=404, detail="健康档案不存在")
    if body.is_default:
        db.query(PatientProfile).filter_by(user_id=user["sub"]).update({"is_default": False})
    _apply_profile_fields(p, body)
    db.commit()
    db.refresh(p)
    return _serialize_profile(p)


@app.delete("/api/profiles/{profile_id}")
def delete_profile(profile_id: str, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    p = db.query(PatientProfile).filter_by(id=profile_id, user_id=user["sub"]).first()
    if not p:
        raise HTTPException(status_code=404, detail="健康档案不存在")
    db.delete(p)
    db.commit()
    return {"ok": True, "id": profile_id}


# -------------------- Skills / Departments --------------------
def _parse_skills() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not SKILLS_DIR.exists():
        return items
    for path in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        raw = path.read_text(encoding="utf-8")
        meta: dict[str, Any] = {}
        body = raw
        if raw.startswith("---"):
            parts = raw.split("---", 2)
            if len(parts) >= 3:
                meta = yaml.safe_load(parts[1]) or {}
                body = parts[2].strip()
        items.append(
            {
                "department": str(meta.get("department", path.parent.name)),
                "slug": str(meta.get("slug", path.parent.name)),
                "aliases": meta.get("aliases", []),
                "required_slots": meta.get("required_slots", []),
                "file": f"skills/{path.parent.name}/SKILL.md",
                "body": body,
                "is_fallback": str(meta.get("slug", path.parent.name)) == "general",
            }
        )
    return items


@app.get("/api/skills")
def list_skills():
    return {"items": _parse_skills()}


@app.get("/api/intake/questionnaires")
def list_questionnaires():
    return get_questionnaire_schema()


# -------------------- Sessions --------------------
class CreateSessionRequest(BaseModel):
    selected_department: str = "皮肤科"


def _serialize_session(s: IntakeSession, include_detail: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": s.id,
        "code": s.code,
        "patient_label": s.patient_label,
        "selected_department": s.selected_department,
        "suggested_department": s.suggested_department,
        "status": s.status,
        "triage_level": s.triage_level,
        "summary": s.summary,
        "followup_round": s.followup_round,
        "flagged_review": s.flagged_review,
        "signed_by": s.signed_by,
        "created_at": s.created_at.isoformat() if s.created_at else "",
        "updated_at": s.updated_at.isoformat() if s.updated_at else "",
    }
    if include_detail:
        state = s.agent_state or {}
        data["messages"] = s.messages or []
        data["latest_result"] = s.latest_result or {}
        data["questionnaire"] = state.get("questionnaire") or {}
        data["vitals"] = state.get("vitals") or {}
        data["visit_type"] = state.get("visit_type") or "INITIAL"
        data["prior_meds"] = state.get("prior_meds") or ""
        data["prior_exams"] = state.get("prior_exams") or ""
        data["ice_concern"] = state.get("ice_concern") or ""
        data["profile_snapshot"] = state.get("profile_snapshot") or {}
        data["doctor_plan"] = s.doctor_plan or ""
        data["signed_at"] = s.signed_at.isoformat() if s.signed_at else None
    return data


@app.get("/api/sessions")
def list_my_sessions(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(IntakeSession)
        .filter_by(patient_id=user["sub"])
        .order_by(desc(IntakeSession.updated_at))
        .all()
    )
    return {"items": [_serialize_session(r) for r in rows]}


@app.post("/api/sessions")
def create_session(body: CreateSessionRequest, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    code = f"YM-{uuid.uuid4().hex[:4].upper()}"
    sess = IntakeSession(
        code=code,
        patient_id=user["sub"],
        patient_label=user.get("name", "患者（脱敏）"),
        selected_department=body.selected_department,
        status="IN_PROGRESS",
        triage_level="GREEN",
        summary=f"{body.selected_department} · 待描述症状",
    )
    db.add(sess)
    db.commit()
    db.refresh(sess)
    return _serialize_session(sess, include_detail=True)


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="会话不存在")
    if user.get("role") != "doctor" and sess.patient_id != user["sub"]:
        raise HTTPException(status_code=403, detail="无权查看该会话")
    atts = db.query(AttachmentRecord).filter_by(session_id=session_id).all()
    data = _serialize_session(sess, include_detail=True)
    data["attachments"] = [
        {"id": a.id, "ev_id": a.ev_id, "filename": a.filename, "kind": a.kind, "url": f"/api/attachments/{a.id}"}
        for a in atts
    ]
    return data


@app.delete("/api/sessions/{session_id}")
def delete_session(session_id: str, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="会话不存在")
    if sess.patient_id != user["sub"]:
        raise HTTPException(status_code=403, detail="无权删除该会话")
    if sess.status == "SIGNED":
        raise HTTPException(status_code=409, detail="医生已签署的记录不可删除")
    atts = db.query(AttachmentRecord).filter_by(session_id=session_id).all()
    for a in atts:
        p = Path(a.file_path)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
        db.delete(a)
    db.query(TraceRecord).filter_by(session_id=session_id).delete()
    db.delete(sess)
    db.commit()
    return {"ok": True, "id": session_id}


@app.post("/api/sessions/{session_id}/attachments")
async def upload_attachment(
    session_id: str,
    file: UploadFile = File(...),
    kind: str = Form("skin_photo"),
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess or sess.patient_id != user["sub"]:
        raise HTTPException(status_code=404, detail="会话不存在")
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="图片大小超过 10MB 限制")
    norm_kind = kind if kind in {"skin_photo", "lab_report"} else "skin_photo"
    existing_same_kind = db.query(AttachmentRecord).filter_by(session_id=session_id, kind=norm_kind).count()
    prefix = "单" if norm_kind == "lab_report" else "图"
    ev_id = f"{prefix}{existing_same_kind + 1}"
    ext = Path(file.filename or "upload.jpg").suffix.lower() or ".jpg"
    att_id = str(uuid.uuid4())
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dst = UPLOAD_DIR / f"{att_id}{ext}"
    dst.write_bytes(content)

    rec = AttachmentRecord(
        id=att_id,
        session_id=session_id,
        ev_id=ev_id,
        filename=file.filename or f"upload{ext}",
        kind=norm_kind,
        mime_type=file.content_type or "image/jpeg",
        file_path=str(dst),
        size_bytes=len(content),
    )
    db.add(rec)
    db.commit()
    return {"id": rec.id, "ev_id": rec.ev_id, "filename": rec.filename, "kind": rec.kind, "url": f"/api/attachments/{rec.id}"}


@app.get("/api/attachments/{attachment_id}")
def serve_attachment(
    attachment_id: str,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rec = db.query(AttachmentRecord).filter_by(id=attachment_id).first()
    if not rec or not Path(rec.file_path).exists():
        raise HTTPException(status_code=404, detail="附件不存在")
    sess = db.query(IntakeSession).filter_by(id=rec.session_id).first()
    if user.get("role") != "doctor" and (not sess or sess.patient_id != user["sub"]):
        raise HTTPException(status_code=403, detail="无权访问该附件")
    return FileResponse(rec.file_path, media_type=rec.mime_type)


class SendMessageRequest(BaseModel):
    text: str = Field(default="", max_length=4000)
    questionnaire: dict[str, Any] = Field(default_factory=dict)
    vitals: dict[str, Any] = Field(default_factory=dict)
    visit_type: str = Field(default="INITIAL")
    prior_meds: str = Field(default="", max_length=500)
    prior_exams: str = Field(default="", max_length=500)
    ice_concern: str = Field(default="", max_length=300)
    profile_id: str | None = None
    force_complete: bool = False
    attachment_ids: list[str] = Field(default_factory=list)
    selected_department: str | None = None
    provider_id: str | None = None


def _get_active_provider_override(db: Session, provider_id: str | None) -> dict[str, Any] | None:
    row = None
    if provider_id:
        row = db.query(ProviderConfigRow).filter_by(provider_id=provider_id).first()
    if row is None:
        row = db.query(ProviderConfigRow).filter_by(enabled=True).first()
    if row is None:
        return None
    return {
        "provider_id": row.provider_id,
        "base_url": row.base_url,
        "api_key": row.api_key,
        "model": row.model,
        "redact_pii": row.redact_pii,
    }


@app.post("/api/sessions/{session_id}/messages")
def send_message_sse(
    session_id: str,
    body: SendMessageRequest,
    request: Request,
    user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess or sess.patient_id != user["sub"]:
        raise HTTPException(status_code=404, detail="会话不存在")

    if body.selected_department:
        sess.selected_department = body.selected_department

    clean_q: dict[str, str] = {}
    for k, v in (body.questionnaire or {}).items():
        ks = str(k).strip()
        if isinstance(v, list):
            vs = "、".join(str(x).strip() for x in v if str(x).strip())
        else:
            vs = str(v).strip()
        if ks and vs:
            clean_q[ks] = vs

    clean_vitals: dict[str, Any] = {}
    for k in ("temperature_c", "systolic_bp", "diastolic_bp", "heart_rate", "spo2", "respiratory_rate", "glucose_mmol", "weight_kg", "measured_at"):
        val = (body.vitals or {}).get(k)
        if val is not None and str(val).strip() != "":
            clean_vitals[k] = str(val).strip() if k == "measured_at" else val

    # 锁定并快照当次关联的健康档案 [档1]（防止未来档案修改导致历史病历失真）
    prior_state = dict(sess.agent_state or {})
    profile_snapshot = dict(prior_state.get("profile_snapshot") or {})
    if body.profile_id:
        pr = db.query(PatientProfile).filter_by(id=body.profile_id, user_id=user["sub"]).first()
        if pr:
            profile_snapshot = _serialize_profile(pr)
    elif not profile_snapshot:
        pr = (
            db.query(PatientProfile)
            .filter_by(user_id=user["sub"])
            .order_by(desc(PatientProfile.is_default), desc(PatientProfile.updated_at))
            .first()
        )
        if pr:
            profile_snapshot = _serialize_profile(pr)

    user_text = body.text.strip()
    if not user_text and not clean_q and not clean_vitals and not body.attachment_ids and not body.force_complete:
        raise HTTPException(status_code=400, detail="请至少选择一项问卷、填写自测体征或输入症状描述")

    att_payloads: list[dict[str, Any]] = []
    if body.attachment_ids:
        rows = db.query(AttachmentRecord).filter(
            AttachmentRecord.session_id == session_id,
            AttachmentRecord.id.in_(body.attachment_ids),
        ).all()
        for r in rows:
            if Path(r.file_path).exists():
                att_payloads.append(
                    {
                        "ev_id": r.ev_id,
                        "filename": r.filename,
                        "kind": r.kind,
                        "mime_type": r.mime_type,
                        "content": Path(r.file_path).read_bytes(),
                    }
                )

    prov_override = _get_active_provider_override(db, body.provider_id)
    req_id = getattr(request.state, "request_id", f"req_{uuid.uuid4().hex[:8]}")

    # 构造展示气泡内容（问卷提交 / 跳过追问 / 自由口述）
    display_text = user_text
    if (clean_q or clean_vitals) and not user_text:
        segs: list[str] = []
        if clean_q:
            segs.append("；".join(f"{k}：{v}" for k, v in clean_q.items()))
        if clean_vitals:
            v_labels = {
                "temperature_c": ("体温", "℃"),
                "systolic_bp": ("收缩压", "mmHg"),
                "diastolic_bp": ("舒张压", "mmHg"),
                "heart_rate": ("心率", "次/分"),
                "spo2": ("血氧", "%"),
                "respiratory_rate": ("呼吸频率", "次/分"),
                "glucose_mmol": ("血糖", "mmol/L"),
                "weight_kg": ("当次体重", "kg"),
            }
            v_parts = [f"{v_labels[k][0]} {clean_vitals[k]}{v_labels[k][1]}" for k in v_labels if k in clean_vitals]
            if v_parts:
                segs.append("自测体征：" + "、".join(v_parts))
        display_text = "已提交当次预填资料：" + " | ".join(segs)
    elif body.force_complete and not user_text:
        display_text = "跳过后续追问，直接生成准备清单"

    # 立刻追加患者消息（落库 summary 强制脱敏）
    safe_display_text = _redact_summary_text(display_text)
    msgs = list(sess.messages or [])
    msgs.append(
        {
            "id": f"m_{uuid.uuid4().hex[:8]}",
            "role": "patient",
            "content": safe_display_text,
            "questionnaire": clean_q or None,
            "vitals": clean_vitals or None,
            "attachment_ids": body.attachment_ids,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    sess.messages = msgs
    if len(msgs) == 1:
        summary_src = user_text or ("；".join(f"{k}：{v}" for k, v in list(clean_q.items())[:3])) or f"{sess.selected_department} · 已上传资料"
        sess.summary = _redact_summary_text(re.sub(r"\s+", " ", summary_src))[:60]
    db.commit()

    if clean_q:
        prior_state["questionnaire"] = clean_q
    if clean_vitals:
        prior_state["vitals"] = clean_vitals
    if profile_snapshot:
        prior_state["profile_snapshot"] = profile_snapshot
    if body.visit_type and body.visit_type.upper() in {"INITIAL", "FOLLOWUP"}:
        prior_state["visit_type"] = body.visit_type.upper()
    if body.prior_meds.strip():
        prior_state["prior_meds"] = body.prior_meds.strip()
    if body.prior_exams.strip():
        prior_state["prior_exams"] = body.prior_exams.strip()
    if body.ice_concern.strip():
        prior_state["ice_concern"] = body.ice_concern.strip()
    if body.force_complete:
        prior_state["force_complete"] = True

    # 读取 L2 前置安全守卫热配置（下划线临时字段，ai-service 消费后剥离不落库）
    guard_row = db.query(GuardConfigRow).filter_by(id="default").first()
    if guard_row and guard_row.mode in {"shadow", "dept_only", "assist"}:
        prior_state["_guard_config"] = {
            "mode": guard_row.mode,
            "base_url": guard_row.base_url,
            "api_key": guard_row.api_key or "EMPTY",
            "model": guard_row.model,
            "timeout_s": float(guard_row.timeout_s or 5.0),
            "max_tokens": int(guard_row.max_tokens or 256),
            "disable_thinking": bool(guard_row.disable_thinking),
            "redact_pii": bool(guard_row.redact_pii),
        }
    elif guard_row and guard_row.mode == "off":
        prior_state["_guard_config"] = {"mode": "off"}

    cur_round = sess.followup_round
    dept = sess.selected_department

    def event_stream():
        trace_steps: list[dict[str, Any]] = []
        total_ms = 0
        try:
            for evt in grpc_client.stream_intake(
                request_id=req_id,
                session_id=session_id,
                selected_department=dept,
                patient_text=user_text,
                attachments=att_payloads,
                prior_state=prior_state,
                followup_round=cur_round,
                provider_override=prov_override,
            ):
                if evt["event_type"] == "trace":
                    trace_steps.append(evt["payload"])
                    total_ms += int(evt.get("elapsed_ms", 0))
                    yield f"event: trace\ndata: {json.dumps(evt['payload'], ensure_ascii=False)}\n\n"
                elif evt["event_type"] == "result":
                    payload = evt["payload"]
                    result = payload["result"]
                    new_state = payload["state"]

                    # 独立 session 持久化最终结果
                    wdb = SessionLocal()
                    try:
                        ws = wdb.query(IntakeSession).filter_by(id=session_id).first()
                        if ws:
                            ws.agent_state = new_state
                            ws.latest_result = result
                            ws.status = result.get("status", "COMPLETED")
                            ws.triage_level = result.get("triage_level", "GREEN")
                            ws.suggested_department = result.get("suggested_department", ws.selected_department)
                            ws.followup_round = int(result.get("followup_round", ws.followup_round))
                            ws.flagged_review = bool(result.get("needs_manual_review", False))
                            wmsgs = list(ws.messages or [])
                            wmsgs.append(
                                {
                                    "id": f"m_{uuid.uuid4().hex[:8]}",
                                    "role": "assistant",
                                    "content": result.get("assistant_message", ""),
                                    "followup_questions": result.get("followup_questions", []),
                                    "created_at": datetime.now(timezone.utc).isoformat(),
                                }
                            )
                            ws.messages = wmsgs
                            wdb.add(
                                TraceRecord(
                                    request_id=req_id,
                                    session_id=session_id,
                                    status=ws.status,
                                    triage_level=ws.triage_level,
                                    provider_used=result.get("provider_used", ""),
                                    model_used=result.get("model_used", ""),
                                    total_ms=total_ms,
                                    steps=trace_steps or result.get("trace", []),
                                )
                            )
                            wdb.commit()
                    finally:
                        wdb.close()
                    yield f"event: result\ndata: {json.dumps(result, ensure_ascii=False)}\n\n"
                elif evt["event_type"] == "error":
                    yield f"event: error\ndata: {json.dumps(evt['payload'], ensure_ascii=False)}\n\n"
        except Exception as exc:  # noqa: BLE001
            fallback = {
                "status": "DEGRADED_FALLBACK",
                "triage_level": "GREEN",
                "assistant_message": f"AI 服务暂不可用（{type(exc).__name__}），原始描述已保存供医生人工查看。",
                "error_note": str(exc)[:180],
            }
            yield f"event: result\ndata: {json.dumps(fallback, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# -------------------- Doctor Queue & Sign --------------------
_TRIAGE_ORDER = {"RED": 0, "YELLOW": 1, "GREEN": 2}


@app.get("/api/doctor/queue")
def doctor_queue(
    level: str | None = Query(None),
    department: str | None = Query(None),
    flagged_only: bool = Query(False),
    doctor: dict = Depends(require_doctor),
    db: Session = Depends(get_db),
):
    rows = db.query(IntakeSession).order_by(desc(IntakeSession.updated_at)).all()
    if level and level in {"RED", "YELLOW", "GREEN"}:
        rows = [r for r in rows if r.triage_level == level]
    if department and department.strip():
        rows = [r for r in rows if r.selected_department == department.strip() or r.suggested_department == department.strip()]
    if flagged_only:
        rows = [r for r in rows if r.flagged_review]
    rows.sort(key=lambda r: (_TRIAGE_ORDER.get(r.triage_level, 9), -(r.updated_at.timestamp() if r.updated_at else 0)))

    all_rows = db.query(IntakeSession).all()
    stats = {
        "pending": sum(1 for r in all_rows if r.status != "SIGNED"),
        "red_flag": sum(1 for r in all_rows if r.triage_level == "RED" and r.status != "SIGNED"),
        "flagged": sum(1 for r in all_rows if r.flagged_review and r.status != "SIGNED"),
        "signed": sum(1 for r in all_rows if r.status == "SIGNED"),
    }
    return {"stats": stats, "items": [_serialize_session(r) for r in rows]}


class SignRequest(BaseModel):
    plan: str = Field(min_length=1, max_length=4000)

    @field_validator("plan")
    @classmethod
    def _plan_not_blank(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Plan 医疗建议不能为空")
        return s


@app.post("/api/doctor/sessions/{session_id}/sign")
def doctor_sign(session_id: str, body: SignRequest, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="记录不存在")
    if sess.status == "IN_PROGRESS" and not (sess.messages or []):
        raise HTTPException(status_code=409, detail="该会话尚无患者陈述，不可提前签署")
    sess.doctor_plan = body.plan.strip()
    sess.status = "SIGNED"
    sess.signed_by = doctor.get("name", "值班医师")
    sess.signed_at = datetime.now(timezone.utc)
    db.commit()
    return _serialize_session(sess, include_detail=True)


@app.post("/api/doctor/sessions/{session_id}/flag")
def doctor_flag(session_id: str, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    sess = db.query(IntakeSession).filter_by(id=session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="记录不存在")
    sess.flagged_review = not sess.flagged_review
    db.commit()
    return {"flagged_review": sess.flagged_review}


# -------------------- Providers (Cherry Studio skeleton) --------------------
def _mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 6:
        return "••••••"
    return "•" * 12 + key[-4:]


@app.get("/api/providers")
def list_providers(doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    rows = db.query(ProviderConfigRow).all()
    return {
        "items": [
            {
                "provider_id": r.provider_id,
                "name": r.name,
                "base_url": r.base_url,
                "api_key_masked": _mask_key(r.api_key),
                "has_key": bool(r.api_key),
                "model": r.model,
                "enabled": r.enabled,
                "redact_pii": r.redact_pii,
                "note": r.note,
            }
            for r in rows
        ]
    }


class UpdateProviderRequest(BaseModel):
    base_url: str
    api_key: str | None = None
    model: str
    enabled: bool = False
    redact_pii: bool = True


@app.put("/api/providers/{provider_id}")
def update_provider(provider_id: str, body: UpdateProviderRequest, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    _validate_provider_url(body.base_url)
    row = db.query(ProviderConfigRow).filter_by(provider_id=provider_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="服务商不存在")
    row.base_url = body.base_url.strip()
    if body.api_key is not None and body.api_key != "" and not body.api_key.startswith("•"):
        row.api_key = body.api_key.strip()
    row.model = body.model.strip()
    row.enabled = body.enabled
    row.redact_pii = body.redact_pii
    db.commit()
    return {"ok": True, "provider_id": provider_id}


class TestProviderBody(BaseModel):
    provider_id: str
    base_url: str
    api_key: str = ""
    model: str
    redact_pii: bool = True


@app.post("/api/providers/test")
def test_provider(body: TestProviderBody, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    _validate_provider_url(body.base_url)
    key = body.api_key.strip()
    if not key or key.startswith("•"):
        row = db.query(ProviderConfigRow).filter_by(provider_id=body.provider_id).first()
        key = row.api_key if row else ""
    return grpc_client.test_provider(
        {
            "provider_id": body.provider_id,
            "base_url": body.base_url,
            "api_key": key,
            "model": body.model,
            "redact_pii": body.redact_pii,
        }
    )


# -------------------- Guard Sidecar Hot Config --------------------
_VALID_GUARD_MODES = {"off", "shadow", "dept_only", "assist"}


@app.get("/api/guard/config")
def get_guard_config(doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    row = db.query(GuardConfigRow).filter_by(id="default").first()
    if not row:
        return {
            "mode": "off",
            "base_url": "http://localhost:8001/v1",
            "api_key_masked": "",
            "has_key": False,
            "model": "ShaddockNH3/mediguard-mini-4b-grpo",
            "timeout_s": 5.0,
            "max_tokens": 256,
            "disable_thinking": True,
            "redact_pii": False,
        }
    return {
        "mode": row.mode if row.mode in _VALID_GUARD_MODES else "off",
        "base_url": row.base_url,
        "api_key_masked": _mask_key(row.api_key),
        "has_key": bool(row.api_key),
        "model": row.model,
        "timeout_s": float(row.timeout_s),
        "max_tokens": int(row.max_tokens),
        "disable_thinking": bool(row.disable_thinking),
        "redact_pii": bool(row.redact_pii),
    }


class UpdateGuardConfigRequest(BaseModel):
    mode: str = "off"
    base_url: str = "http://localhost:8001/v1"
    api_key: str | None = None
    model: str = "ShaddockNH3/mediguard-mini-4b-grpo"
    timeout_s: float = Field(default=5.0, ge=0.5, le=30.0)
    max_tokens: int = Field(default=256, ge=64, le=1024)
    disable_thinking: bool = True
    redact_pii: bool = False


@app.put("/api/guard/config")
def update_guard_config(body: UpdateGuardConfigRequest, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    if body.mode not in _VALID_GUARD_MODES:
        raise HTTPException(status_code=400, detail="无效的守卫运行模式")
    _validate_provider_url(body.base_url)
    row = db.query(GuardConfigRow).filter_by(id="default").first()
    if not row:
        row = GuardConfigRow(id="default")
        db.add(row)
    row.mode = body.mode
    row.base_url = body.base_url.strip()
    if body.api_key is not None and not body.api_key.startswith("•"):
        row.api_key = body.api_key.strip()
    row.model = body.model.strip() or "ShaddockNH3/mediguard-mini-4b-grpo"
    row.timeout_s = float(body.timeout_s)
    row.max_tokens = int(body.max_tokens)
    row.disable_thinking = bool(body.disable_thinking)
    row.redact_pii = bool(body.redact_pii)
    db.commit()
    return {"ok": True, "mode": row.mode, "model": row.model}


class TestGuardRequest(BaseModel):
    base_url: str = "http://localhost:8001/v1"
    api_key: str = ""
    model: str = "ShaddockNH3/mediguard-mini-4b-grpo"
    redact_pii: bool = False


@app.post("/api/guard/test")
def test_guard_contract(body: TestGuardRequest, doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    _validate_provider_url(body.base_url)
    key = body.api_key.strip()
    if not key or key.startswith("•"):
        row = db.query(GuardConfigRow).filter_by(id="default").first()
        key = row.api_key if row else ""
    return grpc_client.test_provider(
        {
            "provider_id": "guard",
            "base_url": body.base_url,
            "api_key": key or "EMPTY",
            "model": body.model.strip() or "ShaddockNH3/mediguard-mini-4b-grpo",
            "redact_pii": body.redact_pii,
        }
    )


# -------------------- Traces --------------------
@app.get("/api/traces")
def list_traces(limit: int = Query(20, le=100), doctor: dict = Depends(require_doctor), db: Session = Depends(get_db)):
    rows = db.query(TraceRecord).order_by(desc(TraceRecord.created_at)).limit(limit).all()
    return {
        "items": [
            {
                "id": r.id,
                "request_id": r.request_id,
                "session_id": r.session_id,
                "status": r.status,
                "triage_level": r.triage_level,
                "provider_used": r.provider_used,
                "model_used": r.model_used,
                "total_ms": r.total_ms,
                "steps": r.steps or [],
                "created_at": r.created_at.isoformat() if r.created_at else "",
            }
            for r in rows
        ]
    }
