# ============================================================
#  tests/test_events_auto.py — 自动生成的 events.py 单元测试
#  仅覆盖，绝不修改业务代码。
# ============================================================
import sys
import asyncio

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))

import events


def test_module_event_bus_is_singleton():
    assert isinstance(events.event_bus, events.EventBus)


def test_publish_delivered_to_subscriber():
    async def run():
        bus = events.EventBus()
        q = bus.subscribe()
        await bus.publish("chat", "hello", "info")
        evt = await asyncio.wait_for(q.get(), 1)
        return evt

    evt = asyncio.run(run())
    assert evt["type"] == "chat"
    assert evt["detail"] == "hello"
    assert evt["level"] == "info"
    assert "time" in evt and "ts" in evt


def test_history_replayed_on_subscribe():
    async def run():
        bus = events.EventBus()
        await bus.publish("a", "1")
        await bus.publish("b", "2")
        q = bus.subscribe()  # 新订阅者应收到历史回放
        e1 = await asyncio.wait_for(q.get(), 1)
        e2 = await asyncio.wait_for(q.get(), 1)
        return e1, e2

    e1, e2 = asyncio.run(run())
    assert e1["type"] == "a" and e1["detail"] == "1"
    assert e2["type"] == "b" and e2["detail"] == "2"


def test_history_capped_at_200():
    async def run():
        bus = events.EventBus()
        for i in range(250):
            await bus.publish("t", str(i))
        return len(bus.history)

    assert asyncio.run(run()) == 200


def test_unsubscribe_stops_delivery():
    async def run():
        bus = events.EventBus()
        q = bus.subscribe()
        bus.unsubscribe(q)
        await bus.publish("x", "y")
        try:
            q.get_nowait()
            return False  # 不应收到
        except asyncio.QueueEmpty:
            return True

    assert asyncio.run(run()) is True


def test_full_queue_does_not_block_publish():
    async def run():
        bus = events.EventBus()
        q = bus.subscribe()
        # 填满队列（maxsize=500），不消费
        for _ in range(500):
            q.put_nowait({"type": "fill"})
        # publish 不应抛出（满则丢弃）
        await bus.publish("new", "z")
        return True

    assert asyncio.run(run()) is True
