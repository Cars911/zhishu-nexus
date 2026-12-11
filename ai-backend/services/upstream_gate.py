"""打上游大模型之前的并发闸门（全站共用一套）。

`deepseek_chat` 是阻塞调用（requests，超时 120s），通过 ``asyncio.to_thread``
执行时会占 anyio 线程池的一格（默认 40 格）。登录、论坛、日志、记忆这些同步
端点用的也是同一个池，所以「同时打上游的请求数」必须有个上限，否则几十个并发
就能把整站拖死。

原来只有 `/v1/chat` 与 `/v1/chat/stream` 走闸门，另外六个同样花钱的接口
（讲题/作文/编程引导/摘要/翻译/知识库问答）是裸 `to_thread`，等于绕过了闸门。
这里把闸门抽成服务，所有调上游的地方共用同一个信号量。
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Callable

from fastapi import HTTPException

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 8
DEFAULT_QUEUE_TIMEOUT = 5.0

_gate: asyncio.Semaphore | None = None
_gate_limit: int | None = None


def limit() -> int:
    """同时打上游的请求数上限（``CHAT_MAX_CONCURRENT_UPSTREAM``）。"""
    raw = os.getenv("CHAT_MAX_CONCURRENT_UPSTREAM")
    if raw is None or not raw.strip():
        return DEFAULT_LIMIT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    return value if value > 0 else DEFAULT_LIMIT


def queue_timeout() -> float:
    """排队等槽位的上限（秒），超了直接 503（``CHAT_UPSTREAM_QUEUE_TIMEOUT``）。"""
    raw = os.getenv("CHAT_UPSTREAM_QUEUE_TIMEOUT")
    if raw is None or not raw.strip():
        return DEFAULT_QUEUE_TIMEOUT
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_QUEUE_TIMEOUT
    return value if value > 0 else DEFAULT_QUEUE_TIMEOUT


def gate() -> asyncio.Semaphore:
    """懒建信号量；上限变了就重建（配置热更新、测试都能生效）。"""
    global _gate, _gate_limit
    want = limit()
    if _gate is None or _gate_limit != want:
        _gate = asyncio.Semaphore(want)
        _gate_limit = want
    return _gate



STREAM_DEFAULT_LIMIT = 24
STREAM_DEFAULT_QUEUE_TIMEOUT = 10.0

_stream_gate: asyncio.Semaphore | None = None
_stream_gate_limit: int | None = None


def stream_limit() -> int:
    """同时在跑的流式回答上限（``CHAT_MAX_CONCURRENT_STREAM``，默认 24）。

    流式请求在整个回答期间都占着 one anyio 线程（``iterate_in_threadpool`` 读上游），
    所以它需要单独的、比非流式更宽松的额度：8 会让正常用户排队，40 就等于没有闸门。
    """
    raw = os.getenv("CHAT_MAX_CONCURRENT_STREAM")
    if raw is None or not raw.strip():
        return STREAM_DEFAULT_LIMIT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return STREAM_DEFAULT_LIMIT
    return value if value > 0 else STREAM_DEFAULT_LIMIT


def stream_queue_timeout() -> float:
    """等待流式槽位的上限（秒），超了 503（``CHAT_STREAM_QUEUE_TIMEOUT``）。"""
    raw = os.getenv("CHAT_STREAM_QUEUE_TIMEOUT")
    if raw is None or not raw.strip():
        return STREAM_DEFAULT_QUEUE_TIMEOUT
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return STREAM_DEFAULT_QUEUE_TIMEOUT
    return value if value > 0 else STREAM_DEFAULT_QUEUE_TIMEOUT


def stream_gate() -> asyncio.Semaphore:
    global _stream_gate, _stream_gate_limit
    want = stream_limit()
    if _stream_gate is None or _stream_gate_limit != want:
        _stream_gate = asyncio.Semaphore(want)
        _stream_gate_limit = want
    return _stream_gate


class _StreamSlot:
    """``async with upstream_gate.stream_slot():`` —— 进出各一次，异常也释放。"""

    __slots__ = ("_sem",)

    def __init__(self, sem: asyncio.Semaphore) -> None:
        self._sem = sem

    async def __aenter__(self):
        try:
            await asyncio.wait_for(self._sem.acquire(), timeout=stream_queue_timeout())
        except asyncio.TimeoutError:
            raise HTTPException(
                status_code=503, detail="当前回答人数较多，请稍后重试"
            ) from None
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self._sem.release()
        return False


def stream_slot() -> _StreamSlot:
    return _StreamSlot(stream_gate())

def reset() -> None:
    """测试用：丢掉信号量（流式与非流式都清）。"""
    global _gate, _gate_limit, _stream_gate, _stream_gate_limit
    _gate = None
    _gate_limit = None
    _stream_gate = None
    _stream_gate_limit = None


async def call_upstream(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """在闸门内执行阻塞的上游调用；排不上队就 503，而不是无限挂着。"""
    sem = gate()
    try:
        await asyncio.wait_for(sem.acquire(), timeout=queue_timeout())
    except asyncio.TimeoutError:
        raise HTTPException(status_code=503, detail="模型服务繁忙，请稍后重试") from None
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    finally:
        sem.release()
