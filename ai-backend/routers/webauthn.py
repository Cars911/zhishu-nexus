"""WebAuthn（Passkey）接口：注册、登录、状态、删除。

- 注册要登录态（JWT）：避免别人替你绑指纹；
- 登录是公开接口（本来就还没登录），靠签名校验 + 挑战一次一用；
- 全部 include_in_schema=False，保持既有 OpenAPI 契约（94 paths / 100 ops）。
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

import auth
import user_store
from dependencies import get_current_user
from models import WebAuthnCredential
from services import security_audit, webauthn_service as wa
from services import biometric_ticket, pin_auth

router = APIRouter()

MAX_CREDENTIALS_PER_USER = 5


class RegisterVerifyRequest(BaseModel):
    client_data_json: str = Field(..., min_length=10, max_length=10_000)
    attestation_object: str = Field(..., min_length=10, max_length=20_000)
    label: str = Field("", max_length=48)


class LoginOptionsRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)


class DiscoverVerifyRequest(BaseModel):
    challenge: str = Field(..., min_length=20, max_length=200)
    credential_id: str = Field(..., min_length=8, max_length=255)
    client_data_json: str = Field(..., min_length=10, max_length=10_000)
    authenticator_data: str = Field(..., min_length=20, max_length=20_000)
    signature: str = Field(..., min_length=20, max_length=10_000)


class LoginVerifyRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    credential_id: str = Field(..., min_length=8, max_length=255)
    client_data_json: str = Field(..., min_length=10, max_length=10_000)
    authenticator_data: str = Field(..., min_length=20, max_length=20_000)
    signature: str = Field(..., min_length=20, max_length=10_000)


def _users_file():
    return getattr(auth, "USERS_FILE", None)


def _engine():
    return user_store._resolve_engine(_users_file(), None)


def _host(request: Request) -> tuple[str, str]:
    """返回 (rp_id, origin)。

    默认取请求自身的 host：正式域名 `zhishu.owo.lat` 注册的指纹只能在它上面用，
    本地 `127.0.0.1` 注册的只能在本地用——这是 WebAuthn 的固有约束，不是 bug。
    需要固定值时用 `WEBAUTHN_RP_ID` / `WEBAUTHN_ORIGIN` 覆盖。
    """
    host = (request.headers.get("host") or request.url.netloc or "").split(":")[0]
    scheme = "https" if request.url.scheme in ("https", "wss") else "http"
    rp_id = os.getenv("WEBAUTHN_RP_ID", "").strip() or host
    origin = os.getenv("WEBAUTHN_ORIGIN", "").strip() or f"{scheme}://{request.headers.get('host') or host}"
    return rp_id, origin


def _load(username: str, rp_id: str | None = None) -> list[WebAuthnCredential]:
    with user_store.session_scope(_engine()) as session:
        stmt = select(WebAuthnCredential).where(WebAuthnCredential.username == username)
        if rp_id:
            stmt = stmt.where(WebAuthnCredential.rp_id == rp_id)
        return list(session.execute(stmt).scalars())


def _find_by_credential(credential_id: str, rp_id: str) -> WebAuthnCredential | None:
    """无用户名登录：只用认证器返回的 credential_id 反查账号。"""
    with user_store.session_scope(_engine()) as session:
        stmt = select(WebAuthnCredential).where(
            WebAuthnCredential.credential_id == credential_id,
            WebAuthnCredential.rp_id == rp_id,
        )
        return session.execute(stmt).scalar_one_or_none()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@router.get("/v1/auth/webauthn/status", include_in_schema=False)
async def status(username: str):
    """登录页用：这个账号有没有可用的指纹/面容凭据。"""
    if not username.strip():
        raise HTTPException(status_code=422, detail="缺少用户名")
    rows = await asyncio.to_thread(_load, username.strip())
    return {"enabled": bool(rows), "count": len(rows)}


@router.post("/v1/auth/webauthn/register/options", include_in_schema=False)
async def register_options(request: Request, current_user: dict = Depends(get_current_user)):
    username = str(current_user.get("username") or "")
    uid = str(current_user.get("uid") or "")
    rp_id, _origin = _host(request)
    rows = await asyncio.to_thread(_load, username, rp_id)
    if len(rows) >= MAX_CREDENTIALS_PER_USER:
        raise HTTPException(status_code=409, detail="这台账号的认证器数量已达上限")
    return wa.registration_options(username, uid, rp_id,
                                   exclude_ids=[row.credential_id for row in rows])


@router.post("/v1/auth/webauthn/register/verify", include_in_schema=False)
async def register_verify(payload: RegisterVerifyRequest, request: Request,
                          current_user: dict = Depends(get_current_user)):
    username = str(current_user.get("username") or "")
    rp_id, origin = _host(request)
    with user_store.session_scope(_engine()) as session:
        existing = session.execute(
            select(WebAuthnCredential).where(WebAuthnCredential.username == username)
        ).scalars().all()
    challenge_scope = f"reg:{username}"
    # 挑战必须一次性消费：先取出来再校验，失败也不复用
    with wa._challenge_lock:  # noqa: SLF001 - 同模块协作，避免额外 API
        entry = wa._challenges.pop(challenge_scope, None)  # noqa: SLF001
    if not entry:
        raise HTTPException(status_code=400, detail="注册会话已过期，请重新点击注册")
    challenge, expires_at = entry
    if expires_at <= __import__("time").time():
        raise HTTPException(status_code=400, detail="注册会话已过期，请重新点击注册")

    try:
        result = await asyncio.to_thread(
            wa.verify_registration,
            username=username,
            rp_id=rp_id,
            origin=origin,
            challenge=challenge,
            client_data_json=wa.b64url_decode(payload.client_data_json),
            attestation_object=wa.b64url_decode(payload.attestation_object),
        )
    except Exception as exc:  # noqa: BLE001 - 统一转成 400，别把内部细节抛给前端
        security_audit.record_event("auth", "webauthn_register_failed",
                                    username=username, severity="warning")
        raise HTTPException(status_code=400, detail=f"注册校验失败：{exc}") from exc

    if any(row.credential_id == result["credential_id"] for row in existing):
        raise HTTPException(status_code=400, detail="这个认证器已经注册过了")

    row = WebAuthnCredential(
        credential_id=result["credential_id"],
        username=username,
        x_hex=result["x"],
        y_hex=result["y"],
        sign_count=int(result["sign_count"] or 0),
        rp_id=result["rp_id"],
        label=(payload.label or "指纹/面容").strip()[:48],
        created_at=_now(),
    )
    with user_store.session_scope(_engine(), write=True) as session:
        session.add(row)
    security_audit.record_event("auth", "webauthn_registered", username=username, severity="notice")
    return {"ok": True, "credential_id": row.credential_id, "label": row.label}


@router.post("/v1/auth/webauthn/login/options", include_in_schema=False)
async def login_options(payload: LoginOptionsRequest, request: Request):
    username = payload.username.strip()
    rp_id, _origin = _host(request)
    rows = await asyncio.to_thread(_load, username, rp_id)
    if not rows:
        # 不区分「没这个用户」与「没注册指纹」，避免枚举
        return {"enabled": False}
    options = wa.authentication_options(username, [row.credential_id for row in rows])
    options["rpId"] = rp_id
    return {"enabled": True, "options": options}


@router.post("/v1/auth/webauthn/discover/options", include_in_schema=False)
async def discover_options(request: Request):
    """登录页用：不输入用户名，直接让平台认证器列出可用指纹/面容。"""
    rp_id, _origin = _host(request)
    return {"enabled": True, "options": wa.discoverable_authentication_options(rp_id)}


@router.post("/v1/auth/webauthn/discover/verify", include_in_schema=False)
async def discover_verify(payload: DiscoverVerifyRequest, request: Request):
    """校验无用户名断言，返回账号信息 + 短时二次验证票据（不是 JWT）。"""
    rp_id, origin = _host(request)
    row = await asyncio.to_thread(_find_by_credential, payload.credential_id, rp_id)
    if not row:
        raise HTTPException(status_code=400, detail="这台设备没有可用的指纹/面容账号")

    scope = f"auth:discover:{payload.challenge}"
    with wa._challenge_lock:  # noqa: SLF001
        entry = wa._challenges.pop(scope, None)  # noqa: SLF001
    if not entry:
        raise HTTPException(status_code=400, detail="登录会话已过期，请重新点击指纹/面容登录")
    challenge, expires_at = entry
    if expires_at <= __import__("time").time():
        raise HTTPException(status_code=400, detail="登录会话已过期，请重新点击指纹/面容登录")

    try:
        sign_count = await asyncio.to_thread(
            wa.verify_authentication,
            rp_id=rp_id,
            origin=origin,
            challenge=challenge,
            client_data_json=wa.b64url_decode(payload.client_data_json),
            authenticator_data=wa.b64url_decode(payload.authenticator_data),
            signature=wa.b64url_decode(payload.signature),
            x_hex=row.x_hex,
            y_hex=row.y_hex,
            stored_sign_count=int(row.sign_count or 0),
            require_user_verification=True,
        )
    except Exception as exc:  # noqa: BLE001
        security_audit.record_event("auth", "webauthn_discover_failed",
                                    username=row.username, severity="warning")
        raise HTTPException(status_code=400, detail=f"指纹/面容校验失败：{exc}") from exc

    with user_store.session_scope(_engine(), write=True) as session:
        fresh = session.get(WebAuthnCredential, row.credential_id)
        if fresh is not None:
            fresh.sign_count = int(sign_count or 0)
            fresh.last_used_at = _now()

    record = await asyncio.to_thread(auth.get_user, row.username)
    if not record:
        raise HTTPException(status_code=400, detail="账号不存在或已删除")
    pin_info = await asyncio.to_thread(
        pin_auth.pin_status, row.username, users_file=_users_file()
    )
    ticket = biometric_ticket.issue(row.username)
    security_audit.record_event("auth", "webauthn_discover", username=row.username,
                                severity="notice")
    nickname = (record.get("nickname") or "").strip()
    return {
        "ok": True,
        "ticket": ticket,
        "username": row.username,
        "uid": record.get("uid", ""),
        "display_name": nickname or row.username,
        "avatar_url": record.get("avatar_url") or "",
        "role": record.get("role", "user"),
        "has_pin": bool(pin_info.get("enabled")),
    }


@router.post("/v1/auth/webauthn/login/verify", include_in_schema=False)
async def login_verify(payload: LoginVerifyRequest, request: Request):
    username = payload.username.strip()
    rp_id, origin = _host(request)
    rows = await asyncio.to_thread(_load, username, rp_id)
    row = next((item for item in rows if item.credential_id == payload.credential_id), None)
    if not row:
        raise HTTPException(status_code=400, detail="凭据不存在，请用密码登录")

    with wa._challenge_lock:  # noqa: SLF001
        entry = wa._challenges.pop(f"auth:{username}", None)  # noqa: SLF001
    if not entry:
        raise HTTPException(status_code=400, detail="登录会话已过期，请重试")
    challenge, expires_at = entry
    if expires_at <= __import__("time").time():
        raise HTTPException(status_code=400, detail="登录会话已过期，请重试")

    try:
        sign_count = await asyncio.to_thread(
            wa.verify_authentication,
            rp_id=rp_id,
            origin=origin,
            challenge=challenge,
            client_data_json=wa.b64url_decode(payload.client_data_json),
            authenticator_data=wa.b64url_decode(payload.authenticator_data),
            signature=wa.b64url_decode(payload.signature),
            x_hex=row.x_hex,
            y_hex=row.y_hex,
            stored_sign_count=int(row.sign_count or 0),
        )
    except Exception as exc:  # noqa: BLE001
        security_audit.record_event("auth", "webauthn_login_failed",
                                    username=username, severity="warning")
        raise HTTPException(status_code=400, detail=f"指纹/面容校验失败：{exc}") from exc

    with user_store.session_scope(_engine(), write=True) as session:
        fresh = session.get(WebAuthnCredential, row.credential_id)
        if fresh is not None:
            fresh.sign_count = int(sign_count or 0)
            fresh.last_used_at = _now()

    record = await asyncio.to_thread(auth.get_user, username)
    if not record:
        raise HTTPException(status_code=400, detail="用户名或凭据不正确")
    token = await asyncio.to_thread(auth.create_token, username)
    security_audit.record_event("auth", "webauthn_login", username=username, severity="notice")
    return {"token": token, "username": username, "uid": record.get("uid"),
            "nickname": record.get("nickname") or ""}


@router.delete("/v1/auth/webauthn/credentials/{credential_id}", include_in_schema=False)
async def delete_credential(credential_id: str, current_user: dict = Depends(get_current_user)):
    username = str(current_user.get("username") or "")
    with user_store.session_scope(_engine(), write=True) as session:
        row = session.get(WebAuthnCredential, credential_id)
        if row is None or row.username != username:
            raise HTTPException(status_code=404, detail="凭据不存在")
        session.execute(
            delete(WebAuthnCredential).where(WebAuthnCredential.credential_id == credential_id)
        )
    security_audit.record_event("auth", "webauthn_deleted", username=username, severity="notice")
    return {"ok": True}


@router.get("/v1/auth/webauthn/credentials", include_in_schema=False)
async def list_credentials(current_user: dict = Depends(get_current_user)):
    username = str(current_user.get("username") or "")
    rows = await asyncio.to_thread(_load, username)
    return {
        "items": [
            {"credential_id": row.credential_id, "label": row.label, "rp_id": row.rp_id,
             "created_at": row.created_at, "last_used_at": row.last_used_at}
            for row in rows
        ]
    }
