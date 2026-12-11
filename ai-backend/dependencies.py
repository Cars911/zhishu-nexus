import hmac
import ipaddress
import os
from typing import List, Optional, Tuple

from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from auth import credential_version, get_user, get_user_by_uid, verify_token
from services.security_advanced import admin_guard, default_blocklist

# 可信反向代理列表：仅当 TCP 对端（直连方）落在此列表内才采信转发头。
# 默认只信任本机反代（cloudflared / nginx 与 Uvicorn 同机）。
# 若反代在其它主机/网段，必须显式配置 TRUSTED_PROXY_IPS（支持 CIDR），例如：
#   TRUSTED_PROXY_IPS=127.0.0.1,::1,10.0.0.0/8
_DEFAULT_TRUSTED_PROXIES = "127.0.0.1,::1"
_TRUSTED_NETS_CACHE: dict[str, Tuple[object, ...]] = {}

# 文档里的 Bearer 方案：auto_error=False，缺头时由 get_current_user 自己报 401，
# 保持与旧实现完全一致的错误语义。
_bearer_scheme = HTTPBearer(auto_error=False, description="登录后拿到的 JWT，放在 Authorization: Bearer <token>")


def _trusted_proxy_networks() -> Tuple[object, ...]:
    raw = os.getenv("TRUSTED_PROXY_IPS", _DEFAULT_TRUSTED_PROXIES)
    cached = _TRUSTED_NETS_CACHE.get(raw)
    if cached is not None:
        return cached
    nets: List = []
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        try:
            nets.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            # 配置错字忽略该条，但不把整张列表降为「全不信任」（那样反而会破坏限流）。
            continue
    result = tuple(nets)
    _TRUSTED_NETS_CACHE[raw] = result
    return result


def _is_trusted(ip: "ipaddress.IPv4Address | ipaddress.IPv6Address") -> bool:
    return any(ip in net for net in _trusted_proxy_networks())


def _parse_ip_hop(token: str) -> "Optional[ipaddress.IPv4Address | ipaddress.IPv6Address]":
    """清洗 XFF 单跳：剥离端口 / 中括号，校验为合法 IP；非法返回 None。"""
    host = token.strip()
    if not host:
        return None
    if host.startswith("[") and "]" in host:
        host = host[1 : host.index("]")]
    elif host.count(":") == 1:
        host = host.rsplit(":", 1)[0]
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _client_ip(request: Request) -> str:
    """解析客户端 IP。

    安全模型：
    - 仅当 TCP 对端（直连方）落在 TRUSTED_PROXY_IPS 内才采信转发头；
      否则一律用 TCP 对端地址，避免伪造 X-Forwarded-For 绕过限流。
    - 可信代理场景：先看 cf-connecting-ip（cloudflared 单值头），
      再用 x-forwarded-for 整链清洗，从右往左跳过可信代理追加的跳，
      取第一个非可信地址——客户端自带的 XFF 会被追加在最左，取最左即等于允许伪造。
    - 链中任意一跳非法，整条不采信，回退 TCP 对端。
    """
    direct = request.client.host if request.client else "unknown"
    try:
        peer = ipaddress.ip_address(direct)
    except ValueError:
        # 对端不是合法 IP：绝不采信任何转发头
        return direct

    if not _is_trusted(peer):
        return direct

    # 可信反代：先看 cloudflared 的 cf-connecting-ip
    cf = request.headers.get("cf-connecting-ip")
    if cf:
        parsed = _parse_ip_hop(cf.split(",")[0])
        return str(parsed) if parsed is not None else direct

    xff = request.headers.get("x-forwarded-for", "")
    if not xff.strip():
        return direct

    chain: List = []
    for token in xff.split(","):
        hop = _parse_ip_hop(token)
        if hop is None:
            # 链里出现脏值：整条不信任，回退 TCP 对端
            return direct
        chain.append(hop)
    if not chain:
        return direct

    # 从右往左：跳过可信代理自身（它把观察到的对端 IP 追加到最右），
    # 取第一个非可信地址；若整条都是可信代理，退而取最左。
    for hop in reversed(chain):
        if not _is_trusted(hop):
            return str(hop)
    return str(chain[0])


def _assert_credential_version(payload: dict, user: dict) -> None:
    """凭证纪元校验：改密码 / 封禁 / 改角色后，旧 token 立即失效。

    双方都为空时跳过（历史用户 + 历史 token 完全兼容）；任一侧非空就必须
    常量时间一致，否则 401。
    """
    claimed = str(payload.get("cv") or "")
    current = credential_version(user)
    if not claimed and not current:
        return
    if not hmac.compare_digest(claimed, current):
        raise HTTPException(status_code=401, detail="凭证已变更，请重新登录")


async def get_current_user(
    authorization: Optional[str] = Header(None),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> dict:
    """Resolve the current user from a bearer token.

    这里用 ``HTTPBearer(auto_error=False)`` 而不是裸 ``Header``：两者取的都是
    ``Authorization`` 头，但只有前者会被 FastAPI 记进 OpenAPI 的
    ``securitySchemes``。此前用裸 Header，文档上所有需要登录的接口都长得像
    公开接口（运行时 401、文档说不需要令牌），前端照着文档接就会踩坑。

    参数顺序保持 ``authorization`` 在前、默认值都是 None，这样用例里直接
    ``get_current_user(authorization="Bearer x")`` 调用仍然成立（此时
    ``credentials`` 还是 ``Depends`` 占位对象，下面用 isinstance 挡掉）。
    """
    token = credentials.credentials if isinstance(credentials, HTTPAuthorizationCredentials) else None
    if not token and not authorization:
        raise HTTPException(status_code=401, detail="未提供认证令牌")

    # 有 HTTPBearer 解析结果时以它为准；历史上直接塞头里的调用方仍然兼容。
    raw = authorization or f"Bearer {token}"
    parts = raw.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="认证令牌格式错误")

    payload = verify_token(parts[1])
    if not payload:
        raise HTTPException(status_code=401, detail="认证令牌无效或已过期")
    if default_blocklist().is_blocked(parts[1], payload):
        raise HTTPException(status_code=401, detail="认证令牌已注销或失效")

    # 业务主键优先：token 携带 uid 时直接按 uid 查库（对外身份只认 uid）
    uid = payload.get("uid")
    if uid:
        user = get_user_by_uid(uid)
        if not user:
            raise HTTPException(status_code=401, detail="用户不存在")
        _assert_credential_version(payload, user)
        return {**user, "uid": uid}

    # 兼容历史 token（无 uid）：回落到 username，并把补发后的 uid 一并返回
    uname = payload.get("username")
    if not uname:
        raise HTTPException(status_code=401, detail="认证令牌无效或已过期")

    user = get_user(uname)
    if not user:
        raise HTTPException(status_code=401, detail="用户不存在")

    _assert_credential_version(payload, user)
    return {"username": uname, **user}


async def require_admin(current_user: dict = Depends(get_current_user)) -> dict:
    """Require the current user to have the administrator role（统一钩子）。"""
    return admin_guard(current_user)