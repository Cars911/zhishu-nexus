"""客户端断开时，必须把上游那条请求也关掉。

线上证据（`.run/probe_disconnect_cancel.py`）：客户端读完第一帧就退出，
假上游在 0.59s 后就写失败、只发出 3/60 个 token —— 说明 `_stream_upstream`
的 `finally: resp.close()` 真的把上游连接掐了，没有让模型继续吐完。

这条链路很容易在重构时丢掉（比如把 `finally` 挪错位置、或改成异步客户端却不 close），
所以用单测钉住：关掉生成器 → `resp.close()` 必须被调用。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import routers.chat as chat


class _FakeResp:
    def __init__(self):
        self.closed = False
        self.encoding = "utf-8"
        self.status_code = 200

    def iter_lines(self, decode_unicode=False):
        # 无限长的 token 流：只有 close() 能让它停下
        while not self.closed:
            yield 'data: {"choices":[{"delta":{"content":"x"}}]}'
            yield ""

    def close(self):
        self.closed = True


def test_closing_stream_generator_closes_upstream(monkeypatch):
    resp = _FakeResp()
    monkeypatch.setenv("USE_ROBUST_ADAPTER", "0")
    monkeypatch.setattr(chat, "_open_upstream", lambda *_a, **_kw: resp)

    async def scenario():
        gen = chat._stream_upstream(
            [{"role": "user", "content": "hi"}], None, sink={}
        )
        first = await gen.__anext__()
        assert first["type"] == "content"
        await gen.aclose()

    asyncio.run(asyncio.wait_for(scenario(), timeout=10))
    assert resp.closed, "生成器结束了但上游连接没关，模型会继续白烧 token"


def test_upstream_close_is_never_blocked_by_generator_cleanup(monkeypatch):
    """取消路径也要关上游：这里模拟「取消发生在上游读取中」。"""
    resp = _FakeResp()
    monkeypatch.setenv("USE_ROBUST_ADAPTER", "0")
    monkeypatch.setattr(chat, "_open_upstream", lambda *_a, **_kw: resp)

    async def scenario():
        gen = chat._stream_upstream(
            [{"role": "user", "content": "hi"}], None, sink={}
        )
        task = asyncio.ensure_future(gen.__anext__())
        await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await gen.aclose()

    asyncio.run(asyncio.wait_for(scenario(), timeout=10))
    assert resp.closed
