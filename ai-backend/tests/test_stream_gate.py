"""流式回答的槽位闸门：同时太多条流会把 anyio 线程池吃光。"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import HTTPException

from routers import chat
from services import upstream_gate


class FakeResp:
    """够用的假上游响应：iter_lines 吐一行内容 + [DONE]。"""

    status_code = 200
    encoding = "utf-8"

    def __init__(self, delay: float = 0.02, blocks: int = 1):
        self.delay = delay
        self.blocks = blocks
        self.closed = False

    def iter_lines(self, decode_unicode: bool = False):
        for i in range(self.blocks):
            yield 'data: {"choices":[{"delta":{"content":"块%d"}}]}' % i
        yield "data: [DONE]"

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _reset_gate():
    upstream_gate.reset()
    yield
    upstream_gate.reset()


def test_stream_limit_defaults_and_env(monkeypatch):
    monkeypatch.delenv("CHAT_MAX_CONCURRENT_STREAM", raising=False)
    assert upstream_gate.stream_limit() == upstream_gate.STREAM_DEFAULT_LIMIT
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_STREAM", "7")
    assert upstream_gate.stream_limit() == 7
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_STREAM", "abc")
    assert upstream_gate.stream_limit() == upstream_gate.STREAM_DEFAULT_LIMIT
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_STREAM", "0")
    assert upstream_gate.stream_limit() == upstream_gate.STREAM_DEFAULT_LIMIT


def test_stream_queue_timeout_defaults_and_env(monkeypatch):
    monkeypatch.delenv("CHAT_STREAM_QUEUE_TIMEOUT", raising=False)
    assert upstream_gate.stream_queue_timeout() == upstream_gate.STREAM_DEFAULT_QUEUE_TIMEOUT
    monkeypatch.setenv("CHAT_STREAM_QUEUE_TIMEOUT", "2.5")
    assert upstream_gate.stream_queue_timeout() == 2.5
    monkeypatch.setenv("CHAT_STREAM_QUEUE_TIMEOUT", "-1")
    assert upstream_gate.stream_queue_timeout() == upstream_gate.STREAM_DEFAULT_QUEUE_TIMEOUT


def test_concurrent_streams_are_capped(monkeypatch):
    """上限 2 时，6 条并发流在「上游」侧的同时数量不能超过 2。"""
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_STREAM", "2")
    state = {"now": 0, "peak": 0}

    def fake_open(messages, tools):
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        try:
            import time

            time.sleep(0.12)
            return FakeResp()
        finally:
            state["now"] -= 1

    monkeypatch.setattr(chat, "_open_upstream", fake_open)

    async def consume_one():
        sink = {}
        chunks = []
        async for evt in chat._stream_upstream([{"role": "user", "content": "hi"}], None, sink):
            chunks.append(evt)
        return chunks

    async def scenario():
        return await asyncio.gather(*[consume_one() for _ in range(6)])

    results = asyncio.run(scenario())
    assert state["peak"] <= 2, f"并发峰值超限: {state['peak']}"
    assert all(r for r in results)
    assert all(evt["type"] == "content" for r in results for evt in r)


def test_slot_timeout_returns_503(monkeypatch):
    """槽位被占满且排队超时 → 503，而不是无限挂着。"""
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_STREAM", "1")
    monkeypatch.setenv("CHAT_STREAM_QUEUE_TIMEOUT", "0.05")

    async def scenario():
        sem = upstream_gate.stream_gate()
        await sem.acquire()  # 手动占掉唯一一格
        try:
            with pytest.raises(HTTPException) as excinfo:
                async with upstream_gate.stream_slot():
                    pass
            return excinfo.value
        finally:
            sem.release()

    exc = asyncio.run(scenario())
    assert exc.status_code == 503
    assert "稍后" in exc.detail


def test_slot_released_on_error(monkeypatch):
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_STREAM", "1")
    monkeypatch.delenv("CHAT_STREAM_QUEUE_TIMEOUT", raising=False)

    async def scenario():
        with pytest.raises(RuntimeError):
            async with upstream_gate.stream_slot():
                raise RuntimeError("boom")
        # 抛异常后槽位必须还回来，否则后续请求全被卡死
        async with upstream_gate.stream_slot():
            return True

    assert asyncio.run(scenario()) is True


def test_reset_clears_stream_gate(monkeypatch):
    monkeypatch.setenv("CHAT_MAX_CONCURRENT_STREAM", "3")
    first = upstream_gate.stream_gate()
    upstream_gate.reset()
    second = upstream_gate.stream_gate()
    assert first is not second


def test_stream_path_really_goes_through_gate():
    """静态检查：流式入口必须真的把整条流包在 stream_slot() 里。

    （用静态检查而不是打真接口：TestClient 每次调用会新建事件循环，
    asyncio.Semaphore 绑定的是创建它的事件循环，跨循环断言会变成假测试。）
    """
    src = (Path(__file__).resolve().parent.parent / "routers" / "chat.py").read_text(encoding="utf-8")
    wrapper_start = src.index("async def _stream_upstream(")
    wrapper_end = src.index("async def _stream_upstream_locked(")
    wrapper = src[wrapper_start:wrapper_end]
    assert "async with upstream_gate.stream_slot():" in wrapper
    assert "_stream_upstream_locked(" in wrapper

    # 真正的实现不能再自己套一层（否则永远拿不到槽位之外的路径）
    import re as _re

    nxt = _re.search(r"\n(?:async )?def ", src[wrapper_end:])
    impl_end = wrapper_end + (nxt.start() if nxt else len(src) - wrapper_end)
    impl = src[wrapper_end:impl_end]
    assert "stream_slot()" not in impl
