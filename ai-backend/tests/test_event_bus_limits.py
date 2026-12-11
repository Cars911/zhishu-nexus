"""事件总线的订阅者上限，以及管理端 SSE 到顶时的 429。

背景：`/v1/broadcast/subscribe` 上一批加了全站连接上限，但 `/v1/admin/stream`
（管理端实时事件流）没有上限，`EventBus.subscribers` 是个无界 list。
一个反复重连的客户端就能把队列对象堆在进程里。
"""
import asyncio

import pytest
from fastapi import HTTPException

import events
from events import EventBus, TooManySubscribers
from routers import admin as admin_router


def test_subscribe_caps_subscribers(monkeypatch):
    monkeypatch.setattr(events, "MAX_SUBSCRIBERS", 2)
    bus = EventBus()
    q1 = bus.subscribe()
    q2 = bus.subscribe()
    assert bus.subscriber_count() == 2
    with pytest.raises(TooManySubscribers):
        bus.subscribe()
    bus.unsubscribe(q1)
    bus.unsubscribe(q2)
    assert bus.subscriber_count() == 0


def test_publish_drops_when_queue_full():
    bus = EventBus()
    q = bus.subscribe()
    for i in range(q.maxsize):
        q.put_nowait({"i": i})
    assert q.full()
    asyncio.run(bus.publish("x", "y"))  # 不应抛 QueueFull
    assert q.full()


def test_history_is_capped():
    bus = EventBus()

    async def feed():
        for i in range(250):
            await bus.publish("e", str(i))

    asyncio.run(feed())
    assert len(bus.history) == 200
    assert bus.history[-1]["detail"] == "249"


class _FakeRequest:
    def __init__(self, disconnected=False):
        self.headers = {"Authorization": "Bearer fake-token"}
        self._disconnected = disconnected

    async def is_disconnected(self):
        return self._disconnected


def _patch_auth(monkeypatch):
    import auth
    from services import security_advanced as sec

    monkeypatch.setattr(auth, "verify_token", lambda token: {"username": "admin"})
    monkeypatch.setattr(auth, "get_user", lambda name: {"username": "admin", "role": "admin"})
    monkeypatch.setattr(sec, "admin_guard", lambda user: None)


def test_admin_stream_returns_429_when_bus_saturated(monkeypatch):
    _patch_auth(monkeypatch)
    monkeypatch.setattr(events, "MAX_SUBSCRIBERS", 0)
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(admin_router.admin_stream(_FakeRequest()))
    assert excinfo.value.status_code == 429
    assert "上限" in excinfo.value.detail


def test_admin_stream_stops_when_client_disconnects(monkeypatch):
    _patch_auth(monkeypatch)
    resp = asyncio.run(admin_router.admin_stream(_FakeRequest(disconnected=True)))

    async def drain():
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk)
            if len(chunks) > 3:
                break
        return chunks

    chunks = asyncio.run(drain())
    assert chunks == []
    # 生成器 finally 里必须退订，否则每次断线都留一个空队列
    assert admin_router.event_bus.subscriber_count() == 0
