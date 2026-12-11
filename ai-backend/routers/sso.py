"""Central SSO authorization-code and device-code flows."""
import asyncio
import base64
import hashlib
import os
import secrets
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response

import auth
import database
from auth import create_token, get_user, is_admin, login_user, register_user
from dependencies import _client_ip
from slide_captcha import verify_slide_token
from events import event_bus
from routers.auth import _allow_login_attempt
from services import biometric_ticket, pin_auth
from schemas import (
    RegisterRequest,
    SsoAuthorizeRequest,
    SsoBiometricAuthorizeRequest,
    SsoDeviceApproveRequest,
    SsoDeviceStartRequest,
    SsoDeviceTokenRequest,
    SsoTokenRequest,
)

router = APIRouter(tags=["sso"])

_WEB_CLIENTS = {"main-web", "admin-console", "campus-forum"}
_DEVICE_CLIENTS = {"electron", "android", "ios"}
_DEVICE_CODE_LIFETIME = 600
_AUTH_CODE_LIFETIME = 120
_BROWSER_SESSION_LIFETIME = 30 * 24 * 60 * 60
_SESSION_COOKIE = "login_gateway_session"
_DEVICE_USER_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_DEFAULT_ALLOWED_ORIGINS = {
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
}


def _origin(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        return ""
    return f"{parsed.scheme}://{parsed.netloc}".lower()


def _allowed_origins(request: Request) -> set[str]:
    configured = {
        origin
        for item in os.getenv("SSO_ALLOWED_ORIGINS", "").split(",")
        if (origin := _origin(item.strip()))
    }
    gateway_origin = _origin(str(request.base_url))
    return _DEFAULT_ALLOWED_ORIGINS | configured | ({gateway_origin} if gateway_origin else set())


def _validate_web_request(client_id: str, client_origin: str, request: Request) -> str:
    if client_id not in _WEB_CLIENTS:
        raise HTTPException(status_code=400, detail="不支持的网页登录客户端")
    normalized_origin = _origin(client_origin)
    if not normalized_origin or normalized_origin != client_origin.lower().rstrip("/"):
        raise HTTPException(status_code=400, detail="客户端来源格式错误")
    if normalized_origin not in _allowed_origins(request):
        raise HTTPException(status_code=400, detail="客户端来源未加入 SSO_ALLOWED_ORIGINS")
    return normalized_origin


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _new_user_code() -> str:
    return "".join(secrets.choice(_DEVICE_USER_CODE_ALPHABET) for _ in range(8))


async def _get_browser_session(request: Request) -> dict | None:
    session_id = request.cookies.get(_SESSION_COOKIE, "")
    if not session_id:
        return None
    session = await asyncio.to_thread(
        database.get_sso_session, _sha256_hex(session_id)
    )
    if not session:
        return None
    user = await asyncio.to_thread(get_user, session["username"])
    if not user:
        await asyncio.to_thread(database.delete_sso_session, _sha256_hex(session_id))
        return None
    return {**session, "role": user.get("role", "user")}


async def _establish_browser_session(
    username: str,
    response: Response,
    request: Request,
) -> None:
    user = await asyncio.to_thread(get_user, username)
    if not user:
        raise HTTPException(status_code=401, detail="用户不存在")
    session_id = secrets.token_urlsafe(32)
    expires_at = int(time.time()) + _BROWSER_SESSION_LIFETIME
    await asyncio.to_thread(
        database.create_sso_session,
        _sha256_hex(session_id),
        username,
        user.get("role") == "admin",
        expires_at,
    )
    response.set_cookie(
        _SESSION_COOKIE,
        session_id,
        max_age=_BROWSER_SESSION_LIFETIME,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/v1/sso",
    )


@router.post("/v1/sso/register")
async def sso_register(req: RegisterRequest, request: Request):
    if not verify_slide_token(req.slide_token, _client_ip(request)):
        return {"ok": False, "message": "人机验证失败或已过期，请重新验证"}
    return await asyncio.to_thread(register_user, req.username, req.password, req.email)


@router.get("/v1/sso/session")
async def get_browser_session(request: Request):
    session = await _get_browser_session(request)
    if not session:
        return {"ok": True, "authenticated": False}
    return {
        "ok": True,
        "authenticated": True,
        "username": session["username"],
        "role": session["role"],
        "admin_authenticated": bool(
            session["is_admin"] and session["role"] == "admin"
        ),
    }


@router.post("/v1/sso/session-token", include_in_schema=False)
async def token_from_browser_session(request: Request):
    """主站静默恢复登录：用 HttpOnly 会话 Cookie 换一张短时 JWT。

    Cookie 不出浏览器；主站不碰密码，也不把会话 ID 暴露给前端。
    """
    session = await _get_browser_session(request)
    if not session:
        raise HTTPException(status_code=401, detail="没有可恢复的登录会话")
    username = session["username"]
    record = await asyncio.to_thread(get_user, username)
    if not record:
        raise HTTPException(status_code=401, detail="账号不存在或已删除")
    nickname = (record.get("nickname") or "").strip()
    return {
        "ok": True,
        "token": create_token(username),
        "username": username,
        "uid": record.get("uid", ""),
        "nickname": nickname,
        "display_name": nickname or username,
        "avatar_url": record.get("avatar_url") or "",
        "role": record.get("role", "user"),
    }


@router.post("/v1/sso/logout")
async def logout_browser_session(request: Request, response: Response):
    session_id = request.cookies.get(_SESSION_COOKIE, "")
    if session_id:
        await asyncio.to_thread(
            database.delete_sso_session, _sha256_hex(session_id)
        )
    response.delete_cookie(
        _SESSION_COOKIE,
        path="/v1/sso",
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
    )
    return {"ok": True}


@router.post("/v1/sso/authorize")
async def authorize(req: SsoAuthorizeRequest, request: Request, response: Response):
    client_origin = _validate_web_request(req.client_id, req.client_origin, request)
    client_ip = _client_ip(request)
    if not _allow_login_attempt(client_ip):
        raise HTTPException(
            status_code=429,
            detail="登录尝试过于频繁，请稍后再试",
            headers={"Retry-After": "60"},
        )
    if not req.slide_token or not verify_slide_token(req.slide_token, client_ip):
        return {"ok": False, "message": "人机验证失败或已过期，请重新验证"}
    session = await _get_browser_session(request)
    session_is_admin = bool(session and session["role"] == "admin" and session["is_admin"])
    if session and (req.client_id != "admin-console" or session_is_admin):
        username = session["username"]
    else:
        if not req.username or not req.password or not req.slide_token:
            return {"ok": False, "message": "请填写账号信息并完成人机验证"}
        result = await asyncio.to_thread(
            login_user, req.username, req.password, req.admin_code or ""
        )
        if not result.get("ok"):
            return result
        username = req.username
        if req.client_id == "admin-console" and not await asyncio.to_thread(
            is_admin, username
        ):
            return {"ok": False, "message": "用户名或密码错误"}
        await _establish_browser_session(username, response, request)

    code = secrets.token_urlsafe(32)
    saved = await asyncio.to_thread(
        database.create_sso_auth_code,
        _sha256_hex(code),
        username,
        req.client_id,
        client_origin,
        req.code_challenge,
        int(time.time()) + _AUTH_CODE_LIFETIME,
    )
    if not saved:
        raise HTTPException(status_code=503, detail="登录授权暂不可用，请重试")

    asyncio.create_task(
        event_bus.publish("auth", f"用户={username} 通过统一登录网关", "success")
    )
    return {"ok": True, "code": code, "state": req.state}


@router.post("/v1/sso/biometric/authorize", include_in_schema=False)
async def authorize_biometric(
    req: SsoBiometricAuthorizeRequest,
    request: Request,
    response: Response,
):
    """指纹/面容识别出账号后，用 PIN 或账号密码完成第二因子并发放授权码。"""
    client_origin = _validate_web_request(req.client_id, req.client_origin, request)
    if not _allow_login_attempt(_client_ip(request)):
        raise HTTPException(
            status_code=429,
            detail="登录尝试过于频繁，请稍后再试",
            headers={"Retry-After": "60"},
        )

    username = biometric_ticket.consume(req.ticket)
    if not username:
        raise HTTPException(status_code=401, detail="指纹/面容验证已过期，请重新验证")
    record = await asyncio.to_thread(get_user, username)
    if not record:
        raise HTTPException(status_code=401, detail="账号不存在或已删除")
    if req.client_id == "admin-console" and not await asyncio.to_thread(is_admin, username):
        return {"ok": False, "message": "用户名或密码错误"}

    if req.second_factor == "pin":
        if not req.pin:
            return {"ok": False, "message": "请输入 6 位 PIN"}
        try:
            await asyncio.to_thread(
                pin_auth.verify_pin,
                username,
                req.pin,
                req.device_id,
                users_file=getattr(auth, "USERS_FILE", None),
                allow_device_mismatch=True,
                bind_device=True,
            )
        except pin_auth.PinLocked as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except pin_auth.PinError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        if not req.password:
            return {"ok": False, "message": "请输入账号密码"}
        result = await asyncio.to_thread(
            login_user, username, req.password, req.admin_code or ""
        )
        if not result.get("ok"):
            return result

    await _establish_browser_session(username, response, request)
    code = secrets.token_urlsafe(32)
    saved = await asyncio.to_thread(
        database.create_sso_auth_code,
        _sha256_hex(code),
        username,
        req.client_id,
        client_origin,
        req.code_challenge,
        int(time.time()) + _AUTH_CODE_LIFETIME,
    )
    if not saved:
        raise HTTPException(status_code=503, detail="登录授权暂不可用，请重试")
    asyncio.create_task(
        event_bus.publish("auth", f"用户={username} 通过指纹/面容 + 第二因子登录", "success")
    )
    return {"ok": True, "code": code, "state": req.state}


@router.post("/v1/sso/token")
async def exchange_token(req: SsoTokenRequest, request: Request):
    client_origin = _validate_web_request(req.client_id, req.client_origin, request)
    try:
        code_challenge = _pkce_challenge(req.code_verifier)
    except UnicodeEncodeError:
        raise HTTPException(status_code=400, detail="PKCE verifier 格式错误")
    username = await asyncio.to_thread(
        database.consume_sso_auth_code,
        _sha256_hex(req.code),
        req.client_id,
        client_origin,
        code_challenge,
    )
    if not username:
        raise HTTPException(status_code=400, detail="登录授权码无效、已过期或已使用")
    return {
        "ok": True,
        "token": create_token(username),
        "username": username,
    }


@router.post("/v1/sso/device/start")
async def start_device_login(req: SsoDeviceStartRequest, request: Request):
    if req.client_id not in _DEVICE_CLIENTS:
        raise HTTPException(status_code=400, detail="不支持的设备登录客户端")
    if not _allow_login_attempt(_client_ip(request)):
        raise HTTPException(
            status_code=429,
            detail="设备登录请求过于频繁，请稍后再试",
            headers={"Retry-After": "60"},
        )

    for _ in range(3):
        device_code = secrets.token_urlsafe(32)
        user_code = _new_user_code()
        created = await asyncio.to_thread(
            database.create_sso_device_code,
            _sha256_hex(device_code),
            user_code,
            req.client_id,
            int(time.time()) + _DEVICE_CODE_LIFETIME,
        )
        if created:
            return {
                "ok": True,
                "device_code": device_code,
                "user_code": user_code,
                "verification_uri": str(request.base_url).rstrip("/") + "/login-gateway/",
                "expires_in": _DEVICE_CODE_LIFETIME,
                "interval": 5,
            }
    raise HTTPException(status_code=503, detail="设备登录暂不可用，请重试")


@router.post("/v1/sso/device/authorize")
async def authorize_device(
    req: SsoDeviceApproveRequest,
    request: Request,
    response: Response,
):
    client_ip = _client_ip(request)
    if not _allow_login_attempt(client_ip):
        raise HTTPException(
            status_code=429,
            detail="登录尝试过于频繁，请稍后再试",
            headers={"Retry-After": "60"},
        )
    if not req.slide_token or not verify_slide_token(req.slide_token, client_ip):
        return {"ok": False, "message": "人机验证失败或已过期，请重新验证"}
    session = await _get_browser_session(request)
    if session:
        username = session["username"]
    else:
        if not req.username or not req.password or not req.slide_token:
            return {"ok": False, "message": "请填写账号信息并完成人机验证"}
        result = await asyncio.to_thread(
            login_user, req.username, req.password, req.admin_code or ""
        )
        if not result.get("ok"):
            return result
        username = req.username
        await _establish_browser_session(username, response, request)
    approved = await asyncio.to_thread(
        database.approve_sso_device_code,
        req.user_code.upper().replace("-", "").strip(),
        req.client_id,
        username,
    )
    if not approved:
        return {"ok": False, "message": "设备码无效、已过期或已授权"}
    asyncio.create_task(
        event_bus.publish("auth", f"用户={username} 授权设备登录", "success")
    )
    return {"ok": True, "message": "授权成功，请返回设备"}


@router.post("/v1/sso/device/token")
async def poll_device_token(req: SsoDeviceTokenRequest):
    status, username = await asyncio.to_thread(
        database.poll_sso_device_code,
        _sha256_hex(req.device_code),
        req.client_id,
    )
    if status == "pending":
        return {"ok": False, "status": "authorization_pending"}
    if status == "slow_down":
        return {"ok": False, "status": "slow_down", "interval": 5}
    if status != "approved" or not username:
        return {"ok": False, "status": "expired_token"}
    return {
        "ok": True,
        "status": "approved",
        "token": create_token(username),
        "username": username,
    }
