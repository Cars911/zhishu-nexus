"""按用户计费的「每日调用次数」闸门（图像 / 搜索 / OCR / 向量化）。

这三类接口不是按 Token 计费，而是按**次**计费（图像生成、联网搜索、外部 OCR
都是花钱或有配额的第三方服务）。全局限流只按 IP 算，同一台 NAT 后面的人
共用 600/分，对单个人来说等于没有上限。

这里复用 ``QuotaService`` 的计数器后端（内存 / Redis / SQLite 都支持），
做「先原子预扣、再判是否超额」——不做 check-then-act，避免并发下超发。
"""
from __future__ import annotations

import math
import os
import time
from typing import Dict, Optional, Tuple

from fastapi import HTTPException

from middleware.rate_limit_asgi import shared_quota_service

# kind -> (环境变量前缀, 默认每日次数)
KINDS: Dict[str, Tuple[str, int]] = {
    "draw": ("DRAW", 30),
    "search": ("SEARCH", 100),
    "ocr": ("OCR", 50),
    # 向量化是纯 CPU 成本：一次上传/一次「记住这段」要跑几十到几百次嵌入，
    # 不限次就等着被人用 1KB 的 txt 把 CPU 打满。
    "index": ("INDEX", 50),
}

KEY_PREFIX = "calls:"


def _int_env(name: str, default: int, *, minimum: int = 0, maximum: int = 1_000_000) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def daily_limit(kind: str) -> int:
    """某类调用的每日上限；``0`` 表示关闭该类调用的闸门。"""
    prefix, default = KINDS[kind]
    return _int_env(f"{prefix}_DAILY_CALL_LIMIT", default)


def _day_key(now: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now))


def _next_day_reset(now: float) -> float:
    lt = time.localtime(now)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + 1, 0, 0, 0, 0, 0, -1))


def refund(uid: Optional[str], kind: str) -> int:
    """退回一次预扣（上游失败时用）。

    只回调自己刚占的那一格，不会让计数变成负数：
    ``charge`` 是「先自增再判超额」，失败路径把这次还回去才公平，
    否则一次第三方超时就让用户白丢一格额度。
    """
    if kind not in KINDS or not uid:
        return 0
    limit = daily_limit(kind)
    if limit <= 0:
        return 0
    now = time.time()
    ttl = max(60.0, _next_day_reset(now) - now + 60.0)
    key = f"{KEY_PREFIX}{kind}:{_day_key(now)}:{uid}"
    service = shared_quota_service()
    current = service.backend.incr_counter(key, -1, ttl)
    if current < 0:  # 兜底：并发下可能已经被别处退过，别让计数变负
        service.backend.incr_counter(key, -current, ttl)
        return 0
    return current


def used(uid: str, kind: str) -> int:
    if not uid:
        return 0
    service = shared_quota_service()
    return service.backend.get_counter(f"{KEY_PREFIX}{kind}:{_day_key(time.time())}:{uid}")


def charge(uid: Optional[str], kind: str) -> int:
    """原子预扣一次调用；超额抛 429。返回预扣后的已用次数。

    - ``uid`` 为空时不计（这些接口都要求登录，空 uid 只可能出现在内部调用）；
    - 限额为 0 时视为「该类调用的闸门关闭」，不计数、不拦截。
    """
    if kind not in KINDS:
        raise ValueError(f"未知的计费类别: {kind}")
    limit = daily_limit(kind)
    if limit <= 0 or not uid:
        return 0

    now = time.time()
    ttl = max(60.0, _next_day_reset(now) - now + 60.0)
    key = f"{KEY_PREFIX}{kind}:{_day_key(now)}:{uid}"
    service = shared_quota_service()
    current = service.backend.incr_counter(key, 1, ttl)
    if current > limit:
        reset_at = math.ceil(_next_day_reset(now))
        raise HTTPException(
            status_code=429,
            detail=f"今日{_label(kind)}调用次数已用尽（上限 {limit} 次），请明天再试",
            headers={
                "Retry-After": str(max(1, int(reset_at - now))),
                "X-Call-Quota-Limit": str(limit),
                "X-Call-Quota-Used": str(current - 1),
                "X-Call-Quota-Reset": str(reset_at),
            },
        )
    return current


def _label(kind: str) -> str:
    return {
        "draw": "画图",
        "search": "联网搜索",
        "ocr": "图像识别",
        "index": "向量化",
    }.get(kind, kind)


def attach_headers(response, kind: str, uid: Optional[str]) -> None:
    """给成功响应补上剩余额度，方便前端提示（失败也不影响业务）。"""
    try:
        limit = daily_limit(kind)
        if limit <= 0 or not uid:
            return
        response.headers["X-Call-Quota-Limit"] = str(limit)
        response.headers["X-Call-Quota-Used"] = str(used(uid, kind))
    except Exception:  # pragma: no cover - 纯展示，绝不影响业务
        return
