"""SSE 背压：客户端读得慢时，不能把上游吐出的整段回答攒在内存里。

`_iter_with_heartbeat` 用「后台 pump 灌队列 + 消费者带超时取」实现心跳，
多出来的队列如果无界，pump 会一路把上游 token 全搬进内存：
上游 5000 token、客户端只读到第 10 个，剩下 4990 个就卡在队列里。

有界队列让 `put` 阻塞 → pump 停止读上游 socket → TCP 窗口把压力传回模型服务。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from routers.chat import _STREAM_QUEUE_MAX, _iter_with_heartbeat


def test_queue_max_is_bounded():
    assert isinstance(_STREAM_QUEUE_MAX, int)
    assert 1 <= _STREAM_QUEUE_MAX <= 4096


def test_slow_consumer_blocks_pump():
    """消费者只取一帧就停住，上游不该被抽干。"""
    produced = []

    async def source():
        for i in range(500):
            produced.append(i)
            yield {"type": "content", "content": str(i)}
            await asyncio.sleep(0)

    async def scenario():
        gen = _iter_with_heartbeat(source(), interval=5.0, maxsize=4)
        first = await gen.__anext__()
        assert first[0] == "event"
        # 消费者「卡住」：给 pump 一点时间去继续搬
        await asyncio.sleep(0.05)
        snapshot = len(produced)
        await gen.aclose()
        return snapshot

    snapshot = asyncio.run(scenario())
    # 上限 4，加上消费者手里那一帧，允许一点调度抖动，但绝不可能是 500
    assert snapshot <= 4 + 2, f"pump 把上游抽干了：{snapshot}"


def test_all_events_still_delivered_with_small_queue():
    """有界队列不能把数据吃掉：小上限下仍要一帧不少、并以 done 收尾。"""
    async def source():
        for i in range(20):
            yield {"type": "content", "content": str(i)}

    async def scenario():
        seen = []
        async for kind, payload in _iter_with_heartbeat(source(), interval=5.0, maxsize=2):
            if kind == "heartbeat":
                continue
            seen.append(payload["content"])
        return seen

    seen = asyncio.run(scenario())
    assert seen == [str(i) for i in range(20)]


def test_maxsize_argument_is_clamped():
    """maxsize 传 0/负数时要被夹到 1，不能抛异常。"""
    async def source():
        yield {"type": "content", "content": "只有一帧"}

    async def scenario():
        out = []
        async for kind, payload in _iter_with_heartbeat(source(), interval=5.0, maxsize=0):
            if kind == "heartbeat":
                continue
            out.append(payload["content"])
        return out

    assert asyncio.run(scenario()) == ["只有一帧"]
