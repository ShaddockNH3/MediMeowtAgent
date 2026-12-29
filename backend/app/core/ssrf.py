from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlparse

from fastapi import HTTPException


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


def validate_provider_url(raw_url: str) -> None:
    """防御 SSRF：规范化 IP 后拒绝云元数据、link-local、私有/保留/未指定地址。"""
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
            raise HTTPException(status_code=400, detail="不允许使用非标准回环地址格式")
        if ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified or ip.is_private:
            raise HTTPException(status_code=400, detail="不允许访问内网或元数据地址")
