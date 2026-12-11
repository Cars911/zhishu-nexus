"""二级密码（6 位 PIN）：只用于「已经完整登录过的这台设备」上的快速解锁。

设计取舍
--------
* **不替代主密码**：PIN 只在本机 localStorage 里有 device_id 时可用，换设备/清缓存就得重新用密码登录。
* **PBKDF2-HMAC-SHA256**（12 万次）加盐存储，库里看不到明文，也不能反推。
* **失败锁定**：连续错 5 次锁 15 分钟，锁定期内连正确 PIN 也拒绝（防止边试边猜）。
* 服务端只记录 fail_count / locked_until，不做无限滑动窗口——够用且实现简单。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

import user_store
from models import UserPin

PIN_LENGTH = 6
MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60
PBKDF2_ITERATIONS = 120_000
_ALGO = "pbkdf2_sha256"

_WEAK_PINS = {"000000", "111111", "222222", "333333", "444444", "555555",
              "666666", "777777", "888888", "999999", "123456", "654321",
              "121212", "112233"}


class PinError(ValueError):
    """PIN 不合法（格式/强度）。"""


class PinLocked(RuntimeError):
    """连续失败次数过多，暂时锁定。"""


def validate_pin(pin: str) -> str:
    """校验并归一化 PIN：必须是 6 位数字，且不能是明显的弱口令/顺子。"""
    raw = str(pin or "").strip().replace(" ", "")
    if not re.fullmatch(r"\d{%d}" % PIN_LENGTH, raw):
        raise PinError(f"PIN 必须是 {PIN_LENGTH} 位数字")
    if raw in _WEAK_PINS:
        raise PinError("别用 123456 / 生日 / 重复数字这类容易被猜到的 PIN")
    digits = [int(c) for c in raw]
    if all(digits[i] + 1 == digits[i + 1] for i in range(len(digits) - 1)):
        raise PinError("别用连续递增的数字")
    if all(digits[i] - 1 == digits[i + 1] for i in range(len(digits) - 1)):
        raise PinError("别用连续递减的数字")
    return raw


def _now() -> float:
    return time.time()


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash_pin(pin: str, salt: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode("utf-8"), iterations)
    return f"{_ALGO}${iterations}${digest.hex()}"


def _check_hash(pin: str, stored: str, salt: str) -> bool:
    try:
        algo, iterations, expected = stored.split("$", 2)
        if algo != _ALGO:
            return False
        candidate = _hash_pin(pin, salt, int(iterations))
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(candidate, stored)


def _engine(users_file: Path | None):
    return user_store._resolve_engine(users_file, None)


def _row(session, username: str) -> UserPin | None:
    return session.execute(select(UserPin).where(UserPin.username == username)).scalar_one_or_none()


def set_pin(username: str, pin: str, device_id: str, *, users_file: Path | None = None) -> dict:
    """设置或重置 PIN（调用方负责先验证主密码）。"""
    clean = validate_pin(pin)
    device = str(device_id or "").strip()[:64]
    if len(device) < 8:
        raise PinError("设备标识无效，请刷新页面后重试")
    salt = secrets.token_hex(16)
    target = _engine(users_file)
    with user_store.session_scope(target, write=True) as session:
        row = _row(session, username)
        if row is None:
            row = UserPin(username=username)
            session.add(row)
        row.pin_hash = _hash_pin(clean, salt)
        row.pin_salt = salt
        row.device_id = device
        row.fail_count = 0
        row.locked_until = 0.0
        row.updated_at = _stamp()
    return {"enabled": True, "device_id": device}


def clear_pin(username: str, *, users_file: Path | None = None) -> bool:
    target = _engine(users_file)
    with user_store.session_scope(target, write=True) as session:
        row = _row(session, username)
        if row is None:
            return False
        session.delete(row)
        return True


def pin_status(username: str, device_id: str | None = None, *, users_file: Path | None = None) -> dict:
    """给前端判断要不要显示 PIN 键盘；不泄露哈希，只回答「有没有 / 是不是这台设备」。"""
    target = _engine(users_file)
    with user_store.session_scope(target) as session:
        row = _row(session, username)
        if row is None or not row.pin_hash:
            return {"enabled": False, "locked_until": 0.0, "device_match": False}
        now = _now()
        device = str(device_id or "").strip()[:64]
        return {
            "enabled": True,
            "locked_until": float(row.locked_until or 0.0) if float(row.locked_until or 0.0) > now else 0.0,
            "device_match": bool(device) and hmac.compare_digest(str(row.device_id or ""), device),
        }


def verify_pin(
    username: str,
    pin: str,
    device_id: str,
    *,
    users_file: Path | None = None,
    allow_device_mismatch: bool = False,
    bind_device: bool = False,
) -> bool:
    """校验 PIN；失败会累计次数并可能抛 PinLocked。

    ``allow_device_mismatch`` 只给「已经通过 WebAuthn 指纹/面容」的二次验证使用：
    生物识别已经证明是本人，PIN 作为第二因子不再要求是旧设备；
    验证成功后可用 ``bind_device`` 把这台新设备登记为 PIN 设备。
    """
    target = _engine(users_file)
    device = str(device_id or "").strip()[:64]
    now = _now()
    with user_store.session_scope(target, write=True) as session:
        row = _row(session, username)
        if row is None or not row.pin_hash:
            raise PinError("这台设备还没有设置 PIN")
        if row.locked_until and float(row.locked_until) > now:
            raise PinLocked("尝试次数过多，请稍后再试或直接用密码登录")
        if not device or (
            not allow_device_mismatch
            and not hmac.compare_digest(str(row.device_id or ""), device)
        ):
            raise PinError("这台设备没有登记过 PIN，请用密码登录")

        if _check_hash(str(pin or "").strip(), row.pin_hash, row.pin_salt):
            row.fail_count = 0
            row.locked_until = 0.0
            if bind_device and device:
                row.device_id = device
            row.updated_at = _stamp()
            return True

        row.fail_count = int(row.fail_count or 0) + 1
        locked = row.fail_count >= MAX_FAILURES
        if locked:
            row.locked_until = now + LOCK_SECONDS
            row.fail_count = 0
        row.updated_at = _stamp()

    # 必须等 session_scope 正常退出（提交）后再抛，否则失败计数会被回滚，
    # 锁定就永远不生效——这是这版实现踩到的第一个真 bug。
    if locked:
        raise PinLocked("尝试次数过多，请稍后再试或直接用密码登录")
    raise PinError("PIN 不正确")
