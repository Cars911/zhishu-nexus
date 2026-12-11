"""非流式聊天对上游的并发闸门。

`_deepseek_chat` 是阻塞调用（requests，超时 120s），走 `asyncio.to_thread` 会占
anyio 线程池（默认 40 个）。没有上限时，几十个并发聊天就能把线程池吃光，
论坛/登录/日志这些同步端点会一起卡住。实测（`.run/probe_chat_concurrency.py`）：
改之前 16 个并发真的同时打 16 个上游请求，改之后峰值 8。
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import HTTPException

import routers.chat as chat


def test_limit_env_parsing(monkeypatch):
    monkeypatch.delenv("CHAT_MAX_CONCURRENT_UPSTREAM", raising=False)
    assert chat._upstream_limit() == chat._CHAT_UPSTREAM_DEFAULT_LIMIT
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_UPSTREAM", "3")
    assert chat._upstream_limit() == 3
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_UPSTREAM", "abc")
    assert chat._upstream_limit() == chat._CHAT_UPSTREAM_DEFAULT_LIMIT
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_UPSTREAM", "0")
    assert chat._upstream_limit() == chat._CHAT_UPSTREAM_DEFAULT_LIMIT


def test_queue_timeout_env_parsing(monkeypatch):
    monkeypatch.delenv("CHAT_UPSTREAM_QUEUE_TIMEOUT", raising=False)
    assert chat._upstream_queue_timeout() == chat._CHAT_UPSTREAM_DEFAULT_QUEUE_TIMEOUT
    monkeypatch.setenv("CHAT_UPSTREAM_QUEUE_TIMEOUT", "-1")
    assert chat._upstream_queue_timeout() == chat._CHAT_UPSTREAM_DEFAULT_QUEUE_TIMEOUT


def test_peak_concurrency_is_capped(monkeypatch):
    """6 个并发、上限 2：上游最多同时 2 个，但 6 个最终都要成功。"""
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_UPSTREAM", "2")
    monkeypatch.setenv("CHAT_UPSTREAM_QUEUE_TIMEOUT", "10")
    state = {"now": 0, "peak": 0, "done": 0}

    def fake_upstream(messages, deep_thinking=False):
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        try:
            time.sleep(0.15)
        finally:
            state["now"] -= 1
        state["done"] += 1
        return {"reply": "ok", "thought": "", "usage": {}}

    async def scenario():
        return await asyncio.gather(
            *[chat._call_upstream(fake_upstream, [{"role": "user", "content": str(i)}]) for i in range(6)]
        )

    results = asyncio.run(asyncio.wait_for(scenario(), timeout=30))

    assert len(results) == 6 and state["done"] == 6
    assert state["peak"] <= 2, f"闸门没生效，峰值 {state['peak']}"


def test_saturated_gate_returns_503(monkeypatch):
    """排队超时直接 503，而不是无限挂着把线程池占满。"""
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_UPSTREAM", "1")
    monkeypatch.setenv("CHAT_UPSTREAM_QUEUE_TIMEOUT", "0.05")

    def slow(messages, deep_thinking=False):
        time.sleep(0.5)
        return {"reply": "slow", "thought": "", "usage": {}}

    async def scenario():
        first = asyncio.ensure_future(chat._call_upstream(slow, []))
        await asyncio.sleep(0.05)  # 让它先把唯一的槽占住
        with pytest.raises(HTTPException) as excinfo:
            await chat._call_upstream(slow, [])
        await first
        return excinfo.value

    err = asyncio.run(asyncio.wait_for(scenario(), timeout=20))
    assert err.status_code == 503
    assert "繁忙" in err.detail


def test_gate_releases_after_failure(monkeypatch):
    """上游抛异常时槽位必须还回来，否则一次失败就永久少一格。"""
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_UPSTREAM", "1")
    monkeypatch.setenv("CHAT_UPSTREAM_QUEUE_TIMEOUT", "5")

    def boom(messages, deep_thinking=False):
        raise RuntimeError("上游炸了")

    async def scenario():
        with pytest.raises(RuntimeError):
            await chat._call_upstream(boom, [])
        # 槽位若没释放，这里会超时
        return await asyncio.wait_for(chat._call_upstream(lambda m, d=False: {"reply": "ok"}, []), timeout=2)

    assert asyncio.run(scenario())["reply"] == "ok"
