"""认证：滑动拼图人机验证、注册、登录、当前用户、微信网页授权。"""
import asyncio
import html
import json as _json
import re
import secrets
import threading
import time
from urllib.parse import quote, urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

import auth as _auth
import user_store
from auth import (
    is_admin,
    login_user,
    register_user,
)
from config import Config
from dependencies import _client_ip, get_current_user
from events import event_bus
from schemas import AdminConsoleLoginRequest, LoginRequest, RegisterRequest
from services import security_audit
from services.security_advanced import (
    OAUTH_STATE_COOKIE,
    consume_oauth_state,
    issue_oauth_state,
    oauth_cookie_kwargs,
    verify_oauth_state,
)
from slide_captcha import create_challenge, verify_attempt, verify_slide_token

router = APIRouter(tags=["auth"])

# ---- 登录限流（同一 IP 60 秒内最多 10 次）----
_LOGIN_WINDOW_SECONDS = 60.0
_LOGIN_MAX_ATTEMPTS = 10
_LOGIN_MAX_BUCKETS = 4096
_login_attempts: dict[str, list[float]] = {}


def _allow_login_attempt(ip: str) -> bool:
    now = time.monotonic()
    # 桶数量上限：防止伪造来源撑爆内存
    if len(_login_attempts) > _LOGIN_MAX_BUCKETS:
        for key in [k for k, v in _login_attempts.items() if not v or now - v[-1] > _LOGIN_WINDOW_SECONDS]:
            _login_attempts.pop(key, None)
        if len(_login_attempts) > _LOGIN_MAX_BUCKETS:
            _login_attempts.clear()
    attempts = [t for t in _login_attempts.get(ip, []) if now - t < _LOGIN_WINDOW_SECONDS]
    if len(attempts) >= _LOGIN_MAX_ATTEMPTS:
        _login_attempts[ip] = attempts
        return False
    attempts.append(now)
    _login_attempts[ip] = attempts
    return True


# ---- 账户级暴力破解防护：同一用户名连续失败达到阈值后临时锁定 ----
# 与上面的「按 IP 限流」互补：按 IP 防单一来源高频，按账户防分布式慢速撞库。
_LOCKOUT_MAX_FAILS = 5          # 窗口内允许的最大失败次数
_LOCKOUT_WINDOW_SECONDS = 15 * 60   # 失败计数滑动窗口（15 分钟）
_LOCKOUT_DURATION_SECONDS = 15 * 60  # 触发锁定后的冷静期（15 分钟）
# 桶数量上限：登录接口对任何人开放，随机用户名会把 dict 撑成内存泄漏
_LOCKOUT_MAX_BUCKETS = 4096
_failed_logins: dict[str, list[float]] = {}


def _prune_failed_logins(now: float) -> None:
    """桶快满时清掉窗口已过期的用户名（与 IP 限流的做法一致）。"""
    if len(_failed_logins) < _LOCKOUT_MAX_BUCKETS:
        return
    for key in [k for k, v in _failed_logins.items() if not v or now - v[-1] > _LOCKOUT_WINDOW_SECONDS]:
        _failed_logins.pop(key, None)
    if len(_failed_logins) > _LOCKOUT_MAX_BUCKETS:
        _failed_logins.clear()


def check_account_lockout(username: str) -> tuple[bool, int]:
    """返回 (是否已锁定, 剩余秒数)。"""
    now = time.monotonic()
    fails = [t for t in _failed_logins.get(username, []) if now - t < _LOCKOUT_WINDOW_SECONDS]
    # 没失败过的用户名不占桶：否则「随手输个用户名登录一次」也会留下一条空记录
    if fails:
        _failed_logins[username] = fails
    else:
        _failed_logins.pop(username, None)
    if len(fails) >= _LOCKOUT_MAX_FAILS:
        # 以最早一次失败为锚点计算冷静期；若已过期则放行并清空
        oldest = fails[0]
        remaining = int(_LOCKOUT_DURATION_SECONDS - (now - oldest))
        if remaining > 0:
            return True, remaining
        _failed_logins.pop(username, None)
        return False, 0
    return False, 0


def register_failed_login(username: str) -> bool:
    """记录一次失败；返回触发锁定后是否应拒绝（True=已锁定）。"""
    now = time.monotonic()
    _prune_failed_logins(now)
    fails = [t for t in _failed_logins.get(username, []) if now - t < _LOCKOUT_WINDOW_SECONDS]
    fails.append(now)
    _failed_logins[username] = fails
    if len(fails) >= _LOCKOUT_MAX_FAILS:
        security_audit.record_event(
            "auth", "lockout",
            detail=f"账户 {username} 在 {_LOCKOUT_WINDOW_SECONDS // 60} 分钟内失败 {len(fails)} 次，已临时锁定",
            username=username, severity="warning",
        )
        return True
    return False


def clear_failed_login(username: str) -> None:
    _failed_logins.pop(username, None)


# ============================================================
#  滑动拼图人机验证（全站统一的人机校验方式）
# ============================================================
class SlideVerifyRequest(BaseModel):
    challenge_id: str = Field(..., min_length=8, max_length=64)
    x: int = Field(..., ge=0, le=4000)


@router.get("/v1/auth/slide-config")
def get_slide_config():
    """返回一个滑动拼图挑战，供登录网关前端渲染。"""
    return {"ok": True, **create_challenge()}


@router.post("/v1/auth/slide-verify")
def post_slide_verify(req: SlideVerifyRequest, request: Request):
    """校验滑动落点，成功则签发短时有效的 slide_token。"""
    token = verify_attempt(req.challenge_id, req.x, _client_ip(request))
    if not token:
        return {"ok": False, "message": "滑动验证失败或已过期，请重试"}
    return {"ok": True, "slide_token": token}

# ============================================================
#  路由：用户注册
# ============================================================
@router.post("/v1/auth/register")
def register(req: RegisterRequest, request: Request):
    """Register after server-side slide-captcha token verification."""
    client_ip = _client_ip(request)
    if not verify_slide_token(req.slide_token, client_ip):
        security_audit.record_event(
            "auth", "register_blocked", detail="注册人机验证失败", ip=client_ip, severity="warning",
        )
        return {"ok": False, "message": "人机验证失败或已过期，请重新验证"}

    result = register_user(req.username, req.password, req.email)
    if result.get("ok"):
        security_audit.record_event(
            "auth", "register", detail="新用户注册成功", username=req.username, ip=client_ip, severity="info",
        )
    else:
        security_audit.record_event(
            "auth", "register_fail", detail=result.get("message", "注册失败"), username=req.username, ip=client_ip, severity="warning",
        )
    return result

# ============================================================
#  路由：用户登录
# ============================================================
@router.post("/v1/auth/login")
async def login(req: LoginRequest, request: Request):
    """用户登录。

    普通登录必须通过滑动拼图验证；管理员账号仍需额外 16 位验证码。
    叠加两层防护：按 IP 限流 + 按账户失败锁定（防撞库）。
    """
    client_ip = _client_ip(request)
    if not _allow_login_attempt(client_ip):
        security_audit.record_event(
            "rate_limit", "login_throttled",
            detail="同一 IP 登录频率超过阈值", ip=client_ip, username=req.username, severity="warning",
        )
        raise HTTPException(
            status_code=429,
            detail="登录尝试过于频繁，请稍后再试",
            headers={"Retry-After": "60"},
        )

    locked, retry_after = check_account_lockout(req.username)
    if locked:
        raise HTTPException(
            status_code=429,
            detail="该账户因多次登录失败已被临时锁定，请稍后再试",
            headers={"Retry-After": str(retry_after)},
        )

    if not await asyncio.to_thread(verify_slide_token, req.slide_token, client_ip):
        return {"ok": False, "message": "人机验证失败或已过期，请重新验证"}

    result = await asyncio.to_thread(login_user, req.username, req.password, req.admin_code)
    if not result.get("ok"):
        # 失败：累计账户失败次数，达到阈值触发临时锁定
        if register_failed_login(req.username):
            retry_after = _LOCKOUT_DURATION_SECONDS
        else:
            retry_after = 0
        security_audit.record_event(
            "auth", "login_fail",
            detail="登录失败（用户名或密码错误）",
            username=req.username, ip=client_ip, severity="warning",
        )
        if retry_after:
            raise HTTPException(
                status_code=429,
                detail="该账户因多次登录失败已被临时锁定，请稍后再试",
                headers={"Retry-After": str(retry_after)},
            )
        return result

    # 成功：清空失败计数并记录审计
    clear_failed_login(req.username)
    security_audit.record_event(
        "auth", "login_success", detail="登录成功", username=req.username, ip=client_ip, severity="info",
    )
    asyncio.create_task(event_bus.publish("auth", f"用户={req.username} 登录成功", "success"))
    return result


@router.post("/v1/admin/auth/login")
async def admin_console_login(req: AdminConsoleLoginRequest, request: Request):
    """Allow the admin console to authenticate admins without a captcha widget."""
    client_ip = _client_ip(request)
    if not _allow_login_attempt(client_ip):
        security_audit.record_event(
            "rate_limit", "login_throttled",
            detail="同一 IP 管理台登录频率超过阈值", ip=client_ip, username=req.username, severity="warning",
        )
        raise HTTPException(
            status_code=429,
            detail="登录尝试过于频繁，请稍后再试",
            headers={"Retry-After": "60"},
        )

    locked, retry_after = check_account_lockout(req.username)
    if locked:
        raise HTTPException(
            status_code=429,
            detail="该账户因多次登录失败已被临时锁定，请稍后再试",
            headers={"Retry-After": str(retry_after)},
        )

    result = await asyncio.to_thread(login_user, req.username, req.password, req.admin_code)
    if not result.get("ok"):
        if register_failed_login(req.username):
            retry_after = _LOCKOUT_DURATION_SECONDS
        else:
            retry_after = 0
        security_audit.record_event(
            "auth", "login_fail",
            detail="管理台登录失败（用户名或密码错误）",
            username=req.username, ip=client_ip, severity="warning",
        )
        if retry_after:
            raise HTTPException(
                status_code=429,
                detail="该账户因多次登录失败已被临时锁定，请稍后再试",
                headers={"Retry-After": str(retry_after)},
            )
        return result

    clear_failed_login(req.username)
    security_audit.record_event(
        "auth", "login_success", detail="管理台登录成功", username=req.username, ip=client_ip, severity="info",
    )
    if not await asyncio.to_thread(is_admin, req.username):
        return {"ok": False, "message": "用户名或密码错误"}
    asyncio.create_task(event_bus.publish("auth", f"管理员={req.username} 登录成功", "success"))
    return result


# ============================================================
#  路由：获取当前用户信息
# ============================================================
@router.get("/v1/auth/me")
def get_me(current_user: dict = Depends(get_current_user)):
    """获取当前登录用户信息（含展示昵称与头像，供主站/论坛顶栏同步）。"""
    username = current_user["username"]
    nickname = (current_user.get("nickname") or "").strip()
    avatar_url = current_user.get("avatar_url") or ""
    return {
        "ok": True,
        "username": username,
        # 对外业务主键：前端与第三方集成一律使用 uid，不暴露内部存储键
        "uid": current_user.get("uid", ""),
        "email": current_user.get("email", ""),
        "role": current_user.get("role", "user"),
        "created_at": current_user.get("created_at", ""),
        "nickname": nickname,
        "display_name": nickname or username,
        "avatar_url": avatar_url,
        "has_avatar": bool(avatar_url),
    }


# ============================================================
#  微信网页授权登录（公众号测试号 · snsapi_base）
# ============================================================
# 设计要点：
# * 微信回调是浏览器整页跳转（不是 XHR），所以返回 HTML 而非 JSON；
# * token 写入同源 localStorage 的 ``ai_gateway_token``，与 login-gateway
#   移动端换票写的是同一个 key，主站无需改动即可识别登录态；
# * 出站请求固定 ``trust_env=False``：不读 HTTP(S)_PROXY 与注册表 WinINET 代理，
#   既避免企业 MITM 代理导致的证书校验失败，也避免 AppSecret 经第三方代理转发；
# * 两个路由 ``include_in_schema=False``，保持 api_contract.json 的快照不变
#   （与 knowledge / tools / security 路由的既有做法一致）。
_WECHAT_AUTHORIZE_ENDPOINT = "https://open.weixin.qq.com/connect/oauth2/authorize"
_WECHAT_ACCESS_TOKEN_ENDPOINT = "https://api.weixin.qq.com/sns/oauth2/access_token"
_WECHAT_TIMEOUT = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)
_WECHAT_USERNAME_SANITIZER = re.compile(r"[^0-9A-Za-z_]")


class WechatOAuthError(RuntimeError):
    """微信授权链路上可预期的失败（code 无效、返回 errcode 等）。"""


def build_wechat_authorize_url(state: str = "") -> str:
    """拼接微信网页授权 URL（redirect_uri 会被百分号编码）。

    ``state`` 由 :func:`issue_oauth_state` 签发，回调时与 Cookie 常量时间比对，
    防止登录 CSRF / 会话固定。
    """
    params = {
        "appid": Config.WECHAT_APP_ID,
        "redirect_uri": Config.WECHAT_OAUTH_REDIRECT_URI,
        "response_type": "code",
        "scope": Config.WECHAT_OAUTH_SCOPE,
    }
    if state:
        params["state"] = state
    query = urlencode(params)
    return f"{_WECHAT_AUTHORIZE_ENDPOINT}?{query}#wechat_redirect"


async def _exchange_wechat_code(code: str) -> str:
    """用一次性 code 换 openid；失败一律抛 ``WechatOAuthError``。"""
    if not Config.WECHAT_APP_SECRET:
        raise WechatOAuthError("服务端未配置 WECHAT_APP_SECRET，微信登录暂不可用")

    params = {
        "appid": Config.WECHAT_APP_ID,
        "secret": Config.WECHAT_APP_SECRET,
        "code": code,
        "grant_type": "authorization_code",
    }
    try:
        # trust_env=False：不继承任何代理配置，直连微信官方接口。
        async with httpx.AsyncClient(timeout=_WECHAT_TIMEOUT, trust_env=False) as client:
            response = await client.get(_WECHAT_ACCESS_TOKEN_ENDPOINT, params=params)
    except httpx.HTTPError as exc:
        # 不把异常原文传出去：httpx 的错误串可能包含完整 URL（带 secret）。
        raise WechatOAuthError("微信接口暂时不可达，请稍后重试") from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise WechatOAuthError("微信返回了无法解析的响应") from exc
    # 网关劫持 / 微信侧异常时可能返回 list 或裸字符串，直接 .get 会抛
    # AttributeError 冒成 500 栈；统一收敛成可展示的 WechatOAuthError。
    if not isinstance(payload, dict):
        raise WechatOAuthError("微信返回了无法解析的响应")

    errcode = payload.get("errcode")
    if errcode:
        # errmsg 是微信侧文案，不含本地密钥，可以安全展示。
        raise WechatOAuthError(
            f"微信授权失败（{errcode}）：{payload.get('errmsg') or '未知错误'}"
        )

    openid = str(payload.get("openid") or "").strip()
    if not openid:
        raise WechatOAuthError("微信未返回 openid")
    return openid


def _wechat_username(users: dict, openid: str) -> str:
    """由 openid 派生合法且唯一的本地用户名（3-24 位，符合注册规则）。"""
    body = _WECHAT_USERNAME_SANITIZER.sub("", openid)[:12] or secrets.token_hex(4)
    candidate = f"wx_{body}"
    if candidate not in users:
        return candidate
    for index in range(1, 1000):
        if f"{candidate}{index}" not in users:
            return f"{candidate}{index}"
    return f"wx_{secrets.token_hex(8)}"


def _find_or_create_wechat_user(openid: str) -> dict:
    """按 openid 查用户；不存在则建号并分配 NX_ uid。

    返回 ``{username, token, is_new}``。
    """
    with user_store.WRITE_LOCK:  # RLock：create_token 内部再读库不会自锁
        users = _auth._load_users()
        for username, record in users.items():
            if isinstance(record, dict) and record.get("openid") == openid:
                return {
                    "username": username,
                    "token": _auth.create_token(username),
                    "is_new": False,
                }

        username = _wechat_username(users, openid)
        users[username] = {
            "uid": _auth._new_uid(),
            # 微信用户没有本地密码：空 hash 让 verify_password 恒为 False，
            # 即无法走账号密码登录，只能走微信授权。
            "password": "",
            "email": "",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "role": "user",
            "openid": openid,
            "auth_provider": "wechat",
        }
        _auth._save_users(users)
        return {
            "username": username,
            "token": _auth.create_token(username),
            "is_new": True,
        }


_WECHAT_PAGE_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#F8FAFC">
<title>{{TITLE}}</title>
<style>
  :root { color-scheme: light; }
  * { box-sizing: border-box; }
  body {
    margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
    padding: 32px; background: #f8fafc; color: #1e293b;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  }
  .card { width: min(420px, 100%); text-align: center; }
  .badge {
    width: 88px; height: 88px; margin: 0 auto 18px; border-radius: 50%;
    display: grid; place-items: center;
    background: linear-gradient(135deg, #3b82f6, #8b5cf6); color: #fff;
    box-shadow: 0 18px 50px -22px rgba(59, 130, 246, .55);
  }
  .badge svg { width: 42px; height: 42px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
  .badge.error { background: linear-gradient(135deg, #ef4444, #f97316); }
  h1 { margin: 6px 0 0; font-size: 20px; font-weight: 600; }
  .count {
    margin: 10px 0 0; font-size: 44px; font-weight: 700; line-height: 1.1;
    color: #3b82f6; font-variant-numeric: tabular-nums;
  }
  p { margin: 10px 0 0; font-size: 14px; line-height: 1.8; color: #64748b; }
  .bar {
    width: min(220px, 62vw); height: 4px; margin: 18px auto 0; border-radius: 999px;
    overflow: hidden; background: rgba(15, 23, 42, .1);
  }
  .bar i {
    display: block; height: 100%; width: 0;
    background: linear-gradient(135deg, #3b82f6, #8b5cf6); transition: width 1s linear;
  }
  a.button {
    display: inline-block; margin-top: 22px; padding: 12px 24px; font-size: 15px;
    font-weight: 600; border-radius: 16px; border: 1px solid rgba(15, 23, 42, .12);
    background: #fff; color: #1e293b; text-decoration: none;
  }
</style>
</head>
<body>
<main class="card">{{BODY}}</main>
{{SCRIPT}}
</body>
</html>"""


def _escape_js_literal(value: str) -> str:
    """安全嵌入 <script>：JSON 编码后转义 ``</``，防止提前闭合标签。"""
    return _json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def _wechat_page(title: str, body: str, script: str = "") -> str:
    return (
        _WECHAT_PAGE_TEMPLATE.replace("{{TITLE}}", html.escape(title))
        .replace("{{BODY}}", body)
        .replace("{{SCRIPT}}", script)
    )


def _wechat_success_page(token: str, username: str) -> str:
    """登录成功页：写同源 localStorage → 3 秒倒计时 → 回主站。"""
    body = (
        '<div class="badge" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg></div>'
        "<h1>登录成功</h1>"
        '<div class="count"><span id="sso-countdown">3</span>s</div>'
        "<p>登录成功，3 秒后自动跳转回主站…<br>若长时间未跳转，请点击下方按钮</p>"
        '<div class="bar"><i id="sso-progress"></i></div>'
        '<a class="button" href="/" id="sso-return-now">立即返回</a>'
    )
    script = (
        "<script>\n(function () {\n"
        f"  var TOKEN = {_escape_js_literal(token)};\n"
        f"  var USER = {_escape_js_literal(username)};\n"
        "  var RETURN_SECONDS = 3;\n"
        "  try {\n"
        "    localStorage.setItem('ai_gateway_token', TOKEN);\n"
        "    localStorage.setItem('ai_gateway_user', USER);\n"
        "  } catch (error) {\n"
        "    console.warn('[wechat] 写入 localStorage 失败：', error);\n"
        "  }\n"
        "  var countdown = document.getElementById('sso-countdown');\n"
        "  var progress = document.getElementById('sso-progress');\n"
        "  if (progress) { requestAnimationFrame(function () { progress.style.width = '100%'; }); }\n"
        "  var remaining = RETURN_SECONDS;\n"
        "  var timer = setInterval(function () {\n"
        "    remaining -= 1;\n"
        "    if (countdown) { countdown.textContent = String(Math.max(0, remaining)); }\n"
        "    if (remaining <= 0) {\n"
        "      clearInterval(timer);\n"
        "      window.location.replace('/');\n"
        "    }\n"
        "  }, 1000);\n"
        "})();\n"
        "</script>"
    )
    return _wechat_page("登录成功 · 智枢", body, script)


def _wechat_error_page(message: str) -> str:
    body = (
        '<div class="badge error" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg></div>'
        "<h1>微信登录失败</h1>"
        f"<p>{html.escape(message)}</p>"
        '<a class="button" href="/">返回主站</a>'
    )
    return _wechat_page("登录失败 · 智枢", body)


class PasswordChangeRequest(BaseModel):
    """改密码请求体：只收旧密码与新密码，用户名一律取自令牌。"""

    old_password: str = Field(..., min_length=1, max_length=200)
    new_password: str = Field(..., min_length=1, max_length=200)


@router.post("/v1/auth/password")
async def change_password_endpoint(
    payload: PasswordChangeRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    """改自己的密码。

    成功后旧 token 立刻失效（前端应清本地 token 并跳回登录页），所以响应里带
    ``relogin_required``。这里不接受 username 参数——身份只认令牌，避免越权改
    别人的密码。
    """
    username = str(current_user.get("username") or "")
    if not username:
        raise HTTPException(status_code=401, detail="未提供认证令牌")

    result = await asyncio.to_thread(
        _auth.change_password, username, payload.old_password, payload.new_password
    )
    if not result.get("ok"):
        security_audit.record_event(
            "auth",
            "password_change_failed",
            str(result.get("message") or ""),
            username=username,
            ip=_client_ip(request),
            severity="warning",
        )
        raise HTTPException(status_code=400, detail=str(result.get("message") or "密码修改失败"))

    security_audit.record_event(
        "auth",
        "password_changed",
        "用户自助修改密码，旧 token 已作废",
        username=username,
        ip=_client_ip(request),
        severity="notice",
    )
    return {
        "ok": True,
        "message": result.get("message") or "密码已更新",
        "relogin_required": True,
    }


@router.get("/v1/auth/wechat/authorize", include_in_schema=False)
def wechat_authorize(request: Request):
    """跳转到微信网页授权页，并签发一次性 state（HttpOnly Cookie 承载）。"""
    if not Config.WECHAT_APP_SECRET:
        return HTMLResponse(
            _wechat_error_page("服务端未配置 WECHAT_APP_SECRET，微信登录暂不可用"),
            status_code=500,
        )
    state = issue_oauth_state()
    response = RedirectResponse(build_wechat_authorize_url(state), status_code=302)
    cookie = oauth_cookie_kwargs()
    # 生产是 https；本地 TestClient / 内网 http 下必须去掉 Secure，否则 Cookie 不发。
    if request.url.scheme != "https":
        cookie["secure"] = False
    response.set_cookie(OAUTH_STATE_COOKIE, state, **cookie)
    return response


@router.get(
    "/v1/auth/wechat/callback",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def wechat_callback(request: Request, code: str = "", state: str = ""):
    """微信网页授权回调：state 校验 → code → openid → 查/建用户 → JWT。

    CSRF 防护：``/authorize`` 用 ``secrets`` 签发一次性 state 写入 HttpOnly
    Cookie（5 分钟有效）；此处与回传 state 常量时间比对，成功后立即销毁。
    """
    client_ip = _client_ip(request)
    if not code:
        return HTMLResponse(
            _wechat_error_page("缺少 code 参数，请重新发起微信登录"), status_code=400
        )

    cookie_state = request.cookies.get(OAUTH_STATE_COOKIE, "")
    if not verify_oauth_state(cookie_state, state):
        security_audit.record_event(
            "auth", "wechat_state_mismatch",
            detail="OAuth state 缺失、伪造或已过期", ip=client_ip, severity="warning",
        )
        return HTMLResponse(
            _wechat_error_page("state 校验失败，请重新发起微信登录"), status_code=403
        )

    # 扫码登录：/qr/enter 把票据挂到 state 上，回调时据此把 JWT 交给电脑端。
    qr_ticket = _qr_take_ticket(state)

    try:
        openid = await _exchange_wechat_code(code)
    except WechatOAuthError as exc:
        security_audit.record_event(
            "auth", "wechat_login_fail", detail=str(exc), ip=client_ip, severity="warning",
        )
        return HTMLResponse(_wechat_error_page(str(exc)), status_code=400)

    try:
        result = await asyncio.to_thread(_find_or_create_wechat_user, openid)
    except user_store.DuplicateUserError:
        # 并发首登：另一请求已经建号，重查一次即可命中已有用户。
        # 重试仍冲突说明是 uid 碰撞等异常状态，必须给出可读错误页，
        # 而不是把 DuplicateUserError 冒成 500 栈（用户会卡在 traceback 页）。
        try:
            result = await asyncio.to_thread(_find_or_create_wechat_user, openid)
        except user_store.DuplicateUserError:
            security_audit.record_event(
                "auth", "wechat_register_conflict",
                detail="微信首登建号连续冲突，疑似 uid 碰撞", ip=client_ip, severity="error",
            )
            return HTMLResponse(
                _wechat_error_page("账号创建冲突，请稍后重试"), status_code=503
            )

    if result.get("is_new"):
        security_audit.record_event(
            "auth", "wechat_register", detail="微信授权首次登录，已自动建号",
            username=result["username"], ip=client_ip, severity="info",
        )
    security_audit.record_event(
        "auth", "login_success", detail="微信授权登录成功",
        username=result["username"], ip=client_ip, severity="info",
    )
    asyncio.create_task(
        event_bus.publish("auth", f"用户={result['username']} 微信登录成功", "success")
    )
    consume_oauth_state(state)  # 用后即焚，防 state 重放
    if qr_ticket and _qr_deliver(qr_ticket, result["token"], result["username"]):
        # 手机扫码链路：不要把 token 吐给手机浏览器，交给电脑端轮询取走。
        done = HTMLResponse(_wechat_qr_done_page(result["username"]))
        done.delete_cookie(OAUTH_STATE_COOKIE, path="/v1/auth/wechat")
        return done
    response = HTMLResponse(_wechat_success_page(result["token"], result["username"]))
    response.delete_cookie(OAUTH_STATE_COOKIE, path="/v1/auth/wechat")
    return response


# ---------------------------------------------------------------------------
# 普通浏览器扫码登录（把「公众号网页授权」反过来用）
# ---------------------------------------------------------------------------
# 电脑浏览器没有微信身份，没法直接走网页授权。于是把「授权入口」做成二维码：
#   ① 电脑端 GET /qr/ticket 取票据，前端把它渲染成二维码（SVG 由 page 内的 JS 画）
#   ② 手机微信扫码打开 /qr/enter?ticket=… → 走正常网页授权（自动回跳）
#   ③ 回调把 JWT 挂到票据上，手机端只显示「电脑已登录」
#   ④ 电脑端轮询 /qr/poll 取票，拿到 token 直接进站
# 全程只用现成的公众号网页授权能力，不需要微信开放平台「网站应用」资质。
_QR_TICKET_TTL_SECONDS = 300
_QR_TICKET_MAX_ENTRIES = 2048
_QR_TICKET_MAX_STATES = 2048
_qr_lock = threading.RLock()
_qr_tickets: dict[str, dict] = {}
_qr_state_to_ticket: dict[str, str] = {}


def _qr_now() -> float:
    return time.time()


def _qr_purge_locked(now: float) -> None:
    """调用方必须持有 ``_qr_lock``。"""
    for ticket in [t for t, item in _qr_tickets.items() if item["expires_at"] <= now]:
        _qr_tickets.pop(ticket, None)
    for state in [s for s, t in _qr_state_to_ticket.items() if t not in _qr_tickets]:
        _qr_state_to_ticket.pop(state, None)


def _qr_issue() -> str:
    ticket = secrets.token_urlsafe(24)
    with _qr_lock:
        now = _qr_now()
        _qr_purge_locked(now)
        # 上限兜底：异常刷票时整表清空，避免无界增长撑爆内存。
        if len(_qr_tickets) >= _QR_TICKET_MAX_ENTRIES:
            _qr_tickets.clear()
            _qr_state_to_ticket.clear()
        _qr_tickets[ticket] = {
            "status": "pending",
            "expires_at": now + _QR_TICKET_TTL_SECONDS,
            "token": "",
            "username": "",
        }
    return ticket


def _qr_lookup(ticket: str) -> dict | None:
    with _qr_lock:
        _qr_purge_locked(_qr_now())
        return _qr_tickets.get(ticket) if ticket else None


def _qr_bind_state(state: str, ticket: str) -> None:
    with _qr_lock:
        if len(_qr_state_to_ticket) >= _QR_TICKET_MAX_STATES:
            _qr_state_to_ticket.clear()
        _qr_state_to_ticket[state] = ticket


def _qr_take_ticket(state: str) -> str:
    with _qr_lock:
        return _qr_state_to_ticket.pop(state, "") if state else ""


def _qr_deliver(ticket: str, token: str, username: str) -> bool:
    """把登录凭据挂到票据上；票据已过期 / 已被取走则返回 False。"""
    with _qr_lock:
        item = _qr_tickets.get(ticket)
        if not item or item["status"] != "pending":
            return False
        item.update(status="ok", token=token, username=username)
        return True


def _qr_scan_url(request: Request, ticket: str) -> str:
    base = str(request.base_url).rstrip("/")
    return f"{base}/v1/auth/wechat/qr/enter?ticket={quote(ticket)}"


def _wechat_qr_done_page(username: str) -> str:
    body = (
        '<div class="badge ok" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6 9 17l-5-5"/></svg></div>'
        "<h1>电脑端已登录</h1>"
        f"<p>当前微信账号 <strong>{html.escape(username)}</strong> 已在电脑上完成登录，"
        "可以关掉这个页面回到电脑继续使用。</p>"
        '<a class="button" href="/">打开手机版</a>'
    )
    return _wechat_page("登录成功 · 智枢", body)


@router.get("/v1/auth/wechat/qr/ticket", include_in_schema=False)
def wechat_qr_ticket(request: Request):
    """给电脑端浏览器发一张扫码票据（5 分钟、一次一票）。"""
    if not Config.WECHAT_APP_SECRET:
        return JSONResponse(
            {"ok": False, "message": "服务端未配置 WECHAT_APP_SECRET，微信登录暂不可用"},
            status_code=503,
        )
    ticket = _qr_issue()
    return JSONResponse(
        {
            "ok": True,
            "ticket": ticket,
            "scan_url": _qr_scan_url(request, ticket),
            "expires_in": _QR_TICKET_TTL_SECONDS,
            "poll_interval_ms": 2000,
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/v1/auth/wechat/qr/enter", include_in_schema=False)
def wechat_qr_enter(request: Request, ticket: str = ""):
    """手机微信扫码后落在这里：签发 state 并跳转微信授权页。"""
    if not Config.WECHAT_APP_SECRET:
        return HTMLResponse(
            _wechat_error_page("服务端未配置 WECHAT_APP_SECRET，微信登录暂不可用"),
            status_code=500,
        )
    if _qr_lookup(ticket) is None:
        return HTMLResponse(
            _wechat_error_page("二维码已过期，请在电脑上刷新页面后重新扫码"),
            status_code=410,
        )
    state = issue_oauth_state()
    _qr_bind_state(state, ticket)
    response = RedirectResponse(build_wechat_authorize_url(state), status_code=302)
    cookie = oauth_cookie_kwargs()
    if request.url.scheme != "https":
        cookie["secure"] = False
    response.set_cookie(OAUTH_STATE_COOKIE, state, **cookie)
    return response


@router.get("/v1/auth/wechat/qr/poll", include_in_schema=False)
def wechat_qr_poll(ticket: str = ""):
    """电脑端轮询：pending → ok（只发一次，取走即焚）。"""
    with _qr_lock:
        _qr_purge_locked(_qr_now())
        item = _qr_tickets.get(ticket) if ticket else None
        if item is None:
            return JSONResponse(
                {"ok": True, "status": "expired", "message": "二维码已过期，请刷新"},
                headers={"Cache-Control": "no-store"},
            )
        if item["status"] != "ok":
            return JSONResponse(
                {"ok": True, "status": "pending"},
                headers={"Cache-Control": "no-store"},
            )
        token = item["token"]
        username = item["username"]
        _qr_tickets.pop(ticket, None)  # 一次性：并发轮询只有一个能拿到
    return JSONResponse(
        {"ok": True, "status": "ok", "token": token, "username": username},
        headers={"Cache-Control": "no-store"},
    )
