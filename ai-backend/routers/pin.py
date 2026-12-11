"""二级密码（PIN）接口：设置 / 查询 / 解锁 / 关闭。

- 设置与关闭都要 JWT + 主密码确认（PIN 不能自己「越权」改自己）；
- 解锁接口是「免登录」的，所以固定走 IP 全局限流 + 账号级失败锁定（见 services/pin_auth.py）；
- 所有端点 include_in_schema=False，保持 OpenAPI 契约不漂移。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import auth
from dependencies import get_current_user
from services import pin_auth
from services import security_audit

router = APIRouter()


def _users_file():
    """跟随 auth.USERS_FILE（测试会把它重定向到临时库）。

    学习点：资料接口当初也栽在这——直接调 user_store 默认参数会写生产库。
    """
    return getattr(auth, "USERS_FILE", None)


class PinSetRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=200)
    pin: str = Field(..., min_length=4, max_length=12)
    device_id: str = Field(..., min_length=8, max_length=64)


class PinVerifyRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    pin: str = Field(..., min_length=4, max_length=12)
    device_id: str = Field(..., min_length=8, max_length=64)


class PinPasswordRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=200)


def _ensure_password(username: str, password: str) -> dict:
    record = auth.get_user(username)
    if not record or not auth.verify_password(password, record.get("password", "")):
        raise HTTPException(status_code=400, detail="主密码不正确")
    return record


@router.post("/v1/auth/pin", include_in_schema=False)
async def set_pin(payload: PinSetRequest, current_user: dict = Depends(get_current_user)):
    """给当前登录账号在这台设备上设置/重置 6 位 PIN。"""
    username = str(current_user.get("username") or "")
    await asyncio.to_thread(_ensure_password, username, payload.password)
    try:
        result = await asyncio.to_thread(pin_auth.set_pin, username, payload.pin, payload.device_id, users_file=_users_file())
    except pin_auth.PinError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    security_audit.record_event("auth", "pin_set", username=username, severity="notice")
    return {"ok": True, "message": "PIN 已设置，下次可以用它快速解锁", "enabled": result["enabled"]}


@router.delete("/v1/auth/pin", include_in_schema=False)
async def delete_pin(payload: PinPasswordRequest, current_user: dict = Depends(get_current_user)):
    username = str(current_user.get("username") or "")
    await asyncio.to_thread(_ensure_password, username, payload.password)
    removed = await asyncio.to_thread(pin_auth.clear_pin, username, users_file=_users_file())
    security_audit.record_event("auth", "pin_cleared", username=username, severity="notice")
    return {"ok": True, "message": "PIN 已关闭" if removed else "本来就没有设置 PIN", "enabled": False}


@router.get("/v1/auth/pin/status", include_in_schema=False)
async def status(username: str, device_id: str = ""):
    """登录页用：判断这台设备要不要显示 PIN 键盘。不泄露哈希与失败次数细节。"""
    if not username.strip():
        raise HTTPException(status_code=422, detail="缺少用户名")
    info = await asyncio.to_thread(pin_auth.pin_status, username.strip(), device_id, users_file=_users_file())
    return {
        "enabled": bool(info.get("enabled")),
        # 只有设备匹配时才告诉前端「可以用」，避免暴露某账号是否设了 PIN 之外的更多信息
        "usable": bool(info.get("enabled")) and bool(info.get("device_match")),
        "locked_until": float(info.get("locked_until") or 0.0),
    }


@router.post("/v1/auth/pin/verify", include_in_schema=False)
async def verify(payload: PinVerifyRequest):
    """用 PIN 换令牌（仅限已登记的设备）。"""
    username = payload.username.strip()
    record = await asyncio.to_thread(auth.get_user, username)
    if not record:
        # 统一文案，避免「用户不存在」这种枚举
        raise HTTPException(status_code=400, detail="用户名或 PIN 不正确")
    try:
        await asyncio.to_thread(pin_auth.verify_pin, username, payload.pin, payload.device_id, users_file=_users_file())
    except pin_auth.PinLocked as exc:
        security_audit.record_event("auth", "pin_locked", username=username, severity="warning")
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except pin_auth.PinError as exc:
        security_audit.record_event("auth", "pin_failed", username=username, severity="warning")
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    token = await asyncio.to_thread(auth.create_token, username)
    if not auth.verify_token(token):
        raise HTTPException(status_code=500, detail="无法签发令牌")
    security_audit.record_event("auth", "pin_unlock", username=username, severity="notice")
    return {
        "token": token,
        "username": username,
        "uid": record.get("uid"),
        "nickname": record.get("nickname") or "",
    }
