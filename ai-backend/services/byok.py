"""用户自带 API Key（BYOK）的请求头解析与安全校验。

浏览器只把 API Key 放在 ``X-User-Api-Key`` 请求头里，平台不落库、不写日志。
后端拿到后直接用它请求用户指定的 OpenAI 兼容上游；这条路不检查、不扣减
平台每日 Token 配额。

安全边界：
* 只允许 HTTPS 公网地址，拒绝 localhost / 私网 / 链路本地 / 保留地址，
  避免用户把服务端当 SSRF 跳板；
* Key 不进入 dataclass 的 repr，异常信息也不回显 Key；
* Base URL 只接受 OpenAI 兼容的 ``/chat/completions`` 路径。
"""
from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass, field
from typing import Any, Mapping
from urllib.parse import urlparse

from config import Config

MAX_KEY_LENGTH = 4096
MAX_BASE_URL_LENGTH = 2048
MAX_MODEL_LENGTH = 100
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class ByokError(ValueError):
    """请求头里的 BYOK 配置不合法（返回 400，不触发平台计费）。"""


@dataclass(frozen=True)
class ByokConfig:
    api_key: str = field(repr=False)
    endpoint: str
    model: str
    base_url: str = ""


def _header(headers: Mapping[str, Any] | Any, name: str) -> str:
    """大小写无关地取请求头；兼容 Starlette Headers 与普通 dict。"""
    try:
        value = headers.get(name)
    except Exception:  # noqa: BLE001 - 极端自定义 Mapping 也不该把请求打挂
        value = None
    if value is not None:
        return str(value)
    try:
        for key, item in headers.items():
            if str(key).lower() == name:
                return str(item)
    except Exception:  # noqa: BLE001
        pass
    return ""


def _validate_text(value: str, *, field_name: str, limit: int) -> str:
    value = (value or "").strip()
    if len(value) > limit:
        raise ByokError(f"{field_name} 过长")
    if _CONTROL_CHARS.search(value):
        raise ByokError(f"{field_name} 含有非法控制字符")
    return value


def _is_forbidden_ip(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(
        (
            ip.is_private,
            ip.is_loopback,
            ip.is_link_local,
            ip.is_reserved,
            ip.is_multicast,
            ip.is_unspecified,
        )
    )


def _assert_public_dns(host: str) -> None:
    """域名解析后再核一遍：拒绝解析到内网/回环/链路本地/保留地址的域名。

    字面 IP 黑名单挡不住被污染或恶意配置的 DNS；发请求前先解析一次，
    任何一条解析结果不是公网地址就整体拒绝。
    """
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ByokError("API Base URL 域名无法解析，已拒绝") from exc

    ips: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        try:
            ips.add(ipaddress.ip_address(str(sockaddr[0])))
        except ValueError:
            raise ByokError("API Base URL 解析结果非法，已拒绝")
    if not ips:
        raise ByokError("API Base URL 没有可用的公网解析地址，已拒绝")
    for ip in ips:
        if not ip.is_global:
            raise ByokError(f"API Base URL 解析到非公网地址 {ip}，已拒绝")


def _validate_endpoint(endpoint: str, *, source: str) -> str:
    endpoint = _validate_text(endpoint, field_name=source, limit=MAX_BASE_URL_LENGTH)
    if not endpoint:
        raise ByokError(f"{source} 不能为空")
    parsed = urlparse(endpoint)
    if parsed.scheme.lower() != "https":
        raise ByokError(f"{source} 必须是 https:// 公网地址")
    if parsed.username or parsed.password:
        raise ByokError(f"{source} 不能包含用户名或密码")
    if parsed.query or parsed.fragment:
        raise ByokError(f"{source} 不能带查询参数或锚点")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ByokError(f"{source} 缺少域名")
    if host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
        raise ByokError(f"{source} 不能指向本机或内网域名")
    if _is_forbidden_ip(host):
        raise ByokError(f"{source} 不能指向私网、回环或保留地址")
    # 字面 IP 已在上一步拦下；域名再做一次 DNS 解析核验，防 DNS 污染/重绑定。
    if not _is_ip_literal(host):
        _assert_public_dns(host)
    if not parsed.path or parsed.path == "/":
        raise ByokError(f"{source} 需要包含接口路径，例如 /v1")
    return endpoint


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _normalize_endpoint(base_url: str) -> str:
    """把用户填的 Base URL 归一成 /chat/completions 完整地址。"""
    base = base_url.strip().rstrip("/")
    lowered = base.lower()
    if lowered.endswith("/chat/completions"):
        return base
    if lowered.endswith("/v1"):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def from_headers(headers: Mapping[str, Any] | Any) -> ByokConfig | None:
    """解析 BYOK 头；没有 X-User-Api-Key 时返回 None（走平台免费通道）。"""
    raw_key = _header(headers, "x-user-api-key")
    if not raw_key.strip():
        return None

    api_key = _validate_text(raw_key, field_name="API Key", limit=MAX_KEY_LENGTH)
    # 兼容两套头名：新规范 X-User-Base-Url，旧版 X-User-Api-Base。
    base_url = _header(headers, "x-user-base-url") or _header(headers, "x-user-api-base")
    model_header = _header(headers, "x-user-api-model")

    if base_url:
        base_url = _validate_text(
            base_url, field_name="API Base URL", limit=MAX_BASE_URL_LENGTH
        )
        endpoint = _validate_endpoint(
            _normalize_endpoint(base_url), source="API Base URL"
        )
    else:
        # 只带 Key、不带 Base：沿用平台配置的上游地址，适合同一上游的
        # 用户 Key；地址由运维配置，不接受用户输入。
        endpoint = Config.DEEPSEEK_ENDPOINT

    model = _validate_text(
        model_header if model_header else Config.DEEPSEEK_MODEL,
        field_name="模型名称",
        limit=MAX_MODEL_LENGTH,
    )
    if not model:
        raise ByokError("模型名称不能为空")

    return ByokConfig(
        api_key=api_key,
        endpoint=endpoint,
        model=model,
        base_url=base_url.strip(),
    )


def has_header(headers: Mapping[str, Any] | Any) -> bool:
    """只判断是否带了 Key，不校验内容；中间件用它决定是否旁路配额。"""
    return bool(_header(headers, "x-user-api-key").strip())
