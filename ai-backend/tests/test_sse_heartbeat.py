"""SSE 心跳：上游长时间不出 token 时补注释帧，别让隧道把连接判死。

关键约束（踩过才写的）：
* 心跳不能**取消**上游生成器——``wait_for(anext(...))`` 会把异步生成器关掉，
  后面的 token 全丢，所以实现是「后台任务灌队列 + 带超时取队列」；
* 心跳帧是 ``": ping"`` 注释，前端 ``flushEvent`` 对没有 data 行的事件直接返回，
  不会被当成一条空消息；
* 上游抛异常时，消费端要能原样收到（语义与直接 async for 一致）。
"""
from __future__ import annotations

import asyncio

import pytest

from routers.chat import _iter_with_heartbeat


async def _collect(agen):
    return [item async for item in agen]


def test_events_pass_through_without_heartbeat():
    async def source():
        for i in range(3):
            yield {"type": "content", "content": str(i)}

    async def main():
        return await _collect(_iter_with_heartbeat(source(), interval=5.0))

    items = asyncio.run(main())
    assert [kind for kind, _ in items] == ["event", "event", "event"]
    assert [payload["content"] for _, payload in items] == ["0", "1", "2"]


def test_heartbeat_is_emitted_on_idle():
    async def slow_source():
        await asyncio.sleep(0.15)
        yield {"type": "content", "content": "late"}

    async def main():
        return await _collect(_iter_with_heartbeat(slow_source(), interval=0.05))

    items = asyncio.run(main())
    kinds = [kind for kind, _ in items]
    assert kinds.count("heartbeat") >= 1
    # 关键：心跳之后迟到的 token 必须还在
    assert any(payload == {"type": "content", "content": "late"} for _, payload in items)


def test_no_event_is_lost_between_heartbeats():
    async def source():
        for i in range(5):
            await asyncio.sleep(0.06)
            yield {"type": "content", "content": str(i)}

    async def main():
        return await _collect(_iter_with_heartbeat(source(), interval=0.04))

    items = asyncio.run(main())
    contents = [payload["content"] for kind, payload in items if kind == "event"]
    assert contents == ["0", "1", "2", "3", "4"]


def test_upstream_exception_is_raised_to_consumer():
    async def boom():
        yield {"type": "content", "content": "a"}
        raise RuntimeError("上游炸了")

    async def main():
        collected = []
        with pytest.raises(RuntimeError, match="上游炸了"):
            async for kind, payload in _iter_with_heartbeat(boom(), interval=5.0):
                collected.append((kind, payload))
        return collected

    collected = asyncio.run(main())
    assert collected[0][0] == "event"


def test_upstream_cancellation_propagates():
    """上游被取消（客户端断开）不能让消费端误以为「正常结束」。"""

    async def cancelled():
        yield {"type": "content", "content": "a"}
        raise asyncio.CancelledError()

    async def main():
        with pytest.raises(asyncio.CancelledError):
            async for _kind, _payload in _iter_with_heartbeat(cancelled(), interval=5.0):
                pass

    asyncio.run(main())
