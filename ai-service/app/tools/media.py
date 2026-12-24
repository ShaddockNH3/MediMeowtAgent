from __future__ import annotations

import base64
import io
import json
import re
from typing import Any

from PIL import Image

from app.gateway.router import LLMGateway, ProviderConfig
from app.schemas.intake import EvidenceItem, LabRow

_VALID_MIMES = {"image/jpeg", "image/png", "image/webp"}
_MIN_DIM = 120
_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
_RANGE_RE = re.compile(r"([-+]?\d+(?:\.\d+)?)\s*(?:-|~|～|—|–|至|to)\s*([-+]?\d+(?:\.\d+)?)", re.IGNORECASE)


def _compute_lab_flag(value_raw: str, ref_raw: str, fallback_flag: str) -> str:
    """确定性按参考区间比较化验数值，避免小模型把正常值误标为偏高/偏低。"""
    v_str = (value_raw or "").strip()
    r_str = (ref_raw or "").strip()
    vm = _NUM_RE.search(v_str)
    if vm and r_str:
        val = float(vm.group(0))
        rm = _RANGE_RE.search(r_str)
        if rm:
            lo, hi = float(rm.group(1)), float(rm.group(2))
            if lo <= hi:
                if val < lo:
                    return "偏低"
                if val > hi:
                    return "偏高"
                return "正常"
        lt_m = re.match(r"^(?:<|＜|<=|≤)\s*([-+]?\d+(?:\.\d+)?)", r_str)
        if lt_m:
            hi = float(lt_m.group(1))
            if "<=" in r_str or "≤" in r_str:
                return "正常" if val <= hi else "偏高"
            return "正常" if val < hi else "偏高"
        gt_m = re.match(r"^(?:>|＞|>=|≥)\s*([-+]?\d+(?:\.\d+)?)", r_str)
        if gt_m:
            lo = float(gt_m.group(1))
            if ">=" in r_str or "≥" in r_str:
                return "正常" if val >= lo else "偏低"
            return "正常" if val > lo else "偏低"
    if fallback_flag in {"正常", "偏高", "偏低", "偏高临界", "偏低临界", "待核实"}:
        return fallback_flag
    return "待核实"


def extract_json_object(text: str) -> dict[str, Any]:
    """容错提取 JSON 对象（兼容 markdown 代码块包裹）。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}


def build_image_data_url(content: bytes, mime_type: str) -> str:
    """统一构造单层 data URL，彻底修复旧版双重 data:image prefix 问题。"""
    if not content:
        raise ValueError("空图片内容")
    mime = mime_type if mime_type in _VALID_MIMES else "image/jpeg"
    b64 = base64.b64encode(content).decode("ascii")
    return f"data:{mime};base64,{b64}"


def check_image_quality(content: bytes, mime_type: str) -> tuple[bool, str]:
    """基础图片格式与分辨率预检。"""
    if not content:
        return False, "图片内容为空"
    if len(content) > 10 * 1024 * 1024:
        return False, "图片超过 10MB 上限"
    if mime_type and mime_type not in _VALID_MIMES:
        return False, f"暂不支持的图片格式：{mime_type}"
    try:
        with Image.open(io.BytesIO(content)) as img:
            w, h = img.size
            if w < _MIN_DIM or h < _MIN_DIM:
                return False, f"图片分辨率过低（{w}×{h}），请重新清晰拍摄"
    except Exception:  # noqa: BLE001
        return False, "无法解码图片文件，请上传有效的 JPG/PNG/WebP 图片"
    return True, "清晰度合格"


def analyze_attachment(
    gateway: LLMGateway,
    *,
    ev_id: str,
    filename: str,
    kind: str,
    mime_type: str,
    content: bytes,
    override: ProviderConfig | None = None,
) -> tuple[EvidenceItem, int, str, str]:
    """多模态分流工具：区分体表照片客观观察与化验单 OCR 提取，拒绝无关/低质量图片。"""
    ok, quality_msg = check_image_quality(content, mime_type)
    if not ok:
        return (
            EvidenceItem(
                id=ev_id,
                kind="lab_report" if kind == "lab_report" else "skin_photo",
                label=f"{filename}（未通过预检）",
                content=quality_msg,
                quality_ok=False,
                rejected_reason=quality_msg,
            ),
            0,
            "",
            "",
        )

    data_url = build_image_data_url(content, mime_type)
    if kind == "lab_report":
        prompt = (
            "你是医疗化验单文字提取工具。请判断这张图片是否为化验单/检查报告；"
            "若不是或模糊无法辨认，返回 JSON：{\"is_valid\": false, \"reason\": \"原因\"}。"
            "若是，仅提取可见信息，严禁诊断或开药，返回 JSON：\n"
            "{\"is_valid\": true, \"summary\": \"一句话概括报告类型与主要异常项\", "
            "\"rows\": [{\"name\": \"项目名\", \"value\": \"结果\", \"unit\": \"单位\", "
            "\"reference\": \"参考区间\", \"flag\": \"正常|偏高|偏低|偏高临界|偏低临界|待核实\"}]}"
        )
    else:
        prompt = (
            "你是门诊预问诊图像客观描述工具。请判断图片是否为清晰的体表/皮肤/咽喉/患处照片；"
            "若为无关图片（风景、截图、食物等）或过于模糊，返回 JSON：{\"is_valid\": false, \"reason\": \"原因\"}。"
            "若是有效患处照片，严禁推断疾病名称，仅客观描述部位、颜色、形态、边界与渗出情况，返回 JSON：\n"
            "{\"is_valid\": true, \"description\": \"客观视觉特征描述\"}"
        )

    res = gateway.chat(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
        require_vision=True,
        json_mode=True,
        temperature=0.0,
        override=override,
    )
    data = extract_json_object(res.content)
    if data.get("is_valid") is False:
        reason = str(data.get("reason") or "图片不清晰或非相关医疗资料，请重新拍摄")
        return (
            EvidenceItem(
                id=ev_id,
                kind="lab_report" if kind == "lab_report" else "skin_photo",
                label=f"{filename}（已拒识）",
                content=reason,
                quality_ok=False,
                rejected_reason=reason,
            ),
            res.redacted_count,
            res.provider_id,
            res.model,
        )

    if kind == "lab_report":
        rows: list[LabRow] = []
        for raw_row in data.get("rows", []):
            if not isinstance(raw_row, dict) or not raw_row.get("name"):
                continue
            raw_flag = str(raw_row.get("flag", "待核实"))
            val_s = str(raw_row.get("value", ""))
            ref_s = str(raw_row.get("reference", ""))
            flag = _compute_lab_flag(val_s, ref_s, raw_flag)
            rows.append(
                LabRow(
                    name=str(raw_row.get("name", "")),
                    value=val_s,
                    unit=str(raw_row.get("unit", "")),
                    reference=ref_s,
                    flag=flag,  # type: ignore[arg-type]
                )
            )
        summary = str(data.get("summary") or f"已识别 {len(rows)} 项检查指标")
        return (
            EvidenceItem(
                id=ev_id,
                kind="lab_report",
                label=f"化验单提取 · {filename}",
                content=summary,
                quality_ok=True,
                lab_rows=rows,
            ),
            res.redacted_count,
            res.provider_id,
            res.model,
        )

    desc = str(data.get("description") or res.content)
    return (
        EvidenceItem(
            id=ev_id,
            kind="skin_photo",
            label=f"体表照片 · {filename}",
            content=desc,
            quality_ok=True,
        ),
        res.redacted_count,
        res.provider_id,
        res.model,
    )
