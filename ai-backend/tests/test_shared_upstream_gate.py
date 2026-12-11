"""上游闸门是**全站一套**：聊天、讲题、作文、摘要、翻译、知识库问答共用同一个信号量。

之前只有 `/v1/chat` 与 `/v1/chat/stream` 走闸门，另外六个同样调大模型的接口是裸
`asyncio.to_thread`，几十个并发照样能把 anyio 线程池吃光。
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import HTTPException

import routers.ai_tools as ai_tools
import routers.chat as chat
import routers.homework as homework
from services import upstream_gate


@pytest.fixture()
def fresh_gate(monkeypatch):
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_UPSTREAM", "1")
    monkeypatch.setenv("CHAT_UPSTREAM_QUEUE_TIMEOUT", "0.05")
    upstream_gate.reset()
    yield
    upstream_gate.reset()


def test_chat_and_gate_share_the_same_semaphore(fresh_gate):
    assert chat._upstream_gate() is upstream_gate.gate()


def test_all_llm_routers_use_the_shared_gate(fresh_gate):
    # 每个路由器各有一个 _call_llm 薄封装，底层必须是同一个 gate
    assert callable(getattr(homework, "_call_llm", None))
    assert callable(getattr(ai_tools, "_call_llm", None))
    for module in (homework, ai_tools):
        assert module.upstream_gate is upstream_gate


def test_second_caller_is_rejected_when_full(fresh_gate):
    """占住唯一的槽位后，讲题接口的调用必须 503，而不是绕过去。"""

    def slow(messages, deep_thinking=False):
        time.sleep(0.4)
        return {"reply": "slow", "usage": {}}

    async def scenario():
        first = asyncio.ensure_future(upstream_gate.call_upstream(slow, []))
        await asyncio.sleep(0.05)
        with pytest.raises(HTTPException) as excinfo:
            await homework._call_llm([{"role": "user", "content": "hi"}])
        await first
        return excinfo.value

    err = asyncio.run(asyncio.wait_for(scenario(), timeout=20))
    assert err.status_code == 503
    assert "繁忙" in err.detail


def test_gate_is_shared_not_per_module(fresh_gate):
    """两个模块各自的封装必须争同一个槽位（不是各有一把锁）。"""

    def slow(messages, deep_thinking=False):
        time.sleep(0.3)
        return {"reply": "ok"}

    async def scenario():
        first = asyncio.ensure_future(homework._call_llm([{"role": "user", "content": "a"}]))
        await asyncio.sleep(0.05)
        # 这时 ai_tools 的封装也该被挡住
        with pytest.raises(HTTPException):
            await ai_tools._call_llm([{"role": "user", "content": "b"}])
        return await first

    # homework._call_llm 调的是 homework 模块里的假函数，先替换掉
    homework._deepseek_chat = slow
    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=20))
    finally:
        homework._deepseek_chat = homework.__dict__["_deepseek_chat"]
