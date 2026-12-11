"""历史记忆预热（PAST_MEMORY_PREWARM）的开关与降级行为。

预热的价值在启动期：把 chroma 冷加载（254 MB 索引，5~9 秒）挪到服务启动后
的后台线程，别让「重启后第一条对话」替这段延迟买单。这里只测开关与降级，
不真的去加载向量库（测试环境不该依赖 254 MB 的语料）。
"""
from __future__ import annotations

import threading

import pytest

from services import past_memory


class _FakeCollection:
    pass


def test_warm_up_returns_true_on_success(monkeypatch):
    calls = {}

    def fake_get_collection(name, persist_dir=None, create=True):
        calls["name"] = name
        return _FakeCollection()

    monkeypatch.setattr(past_memory.ks, "_get_collection", fake_get_collection)
    assert past_memory.warm_up() is True
    assert calls["name"] == past_memory.COLLECTION


def test_warm_up_swallows_errors(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("向量库坏了")

    monkeypatch.setattr(past_memory.ks, "_get_collection", boom)
    # 预热失败必须返回 False 而不是抛异常，否则会拖垮服务启动
    assert past_memory.warm_up() is False


def test_prewarm_disabled_by_default_does_not_spawn_thread(monkeypatch):
    import api_gateway

    monkeypatch.delenv("PAST_MEMORY_PREWARM", raising=False)
    before = {t.name for t in threading.enumerate()}
    import asyncio

    asyncio.run(api_gateway._prewarm_past_memory())
    after = {t.name for t in threading.enumerate()}
    assert "past-memory-prewarm" not in (after - before)


def test_prewarm_enabled_spawns_daemon_thread(monkeypatch):
    import api_gateway

    started = {}

    def fake_warm_up(persist_dir=None):
        started["called"] = True
        return True

    monkeypatch.setenv("PAST_MEMORY_PREWARM", "1")
    monkeypatch.setattr(past_memory, "warm_up", fake_warm_up)
    import asyncio

    asyncio.run(api_gateway._prewarm_past_memory())

    deadline = 5.0
    waited = 0.0
    while not started.get("called") and waited < deadline:
        import time

        time.sleep(0.02)
        waited += 0.02
    assert started.get("called") is True


@pytest.mark.parametrize("value", ["0", "false", "no", "off", ""])
def test_prewarm_flag_truthiness(monkeypatch, value):
    import api_gateway

    monkeypatch.setenv("PAST_MEMORY_PREWARM", value)
    calls = []
    monkeypatch.setattr(past_memory, "warm_up", lambda persist_dir=None: calls.append(1) or True)
    import asyncio

    asyncio.run(api_gateway._prewarm_past_memory())
    import time

    time.sleep(0.1)
    assert calls == []


def test_prewarm_is_skipped_when_memory_disabled(monkeypatch):
    """记忆整体关掉时不该预热：chroma 索引 254 MB，白占 ~380 MB 常驻内存。"""
    import asyncio

    import api_gateway

    called = {}

    def fake_warm_up(persist_dir=None):
        called["yes"] = True
        return True

    monkeypatch.setenv("PAST_MEMORY_PREWARM", "1")
    monkeypatch.setenv("PAST_MEMORY_ENABLED", "0")
    monkeypatch.setattr(past_memory, "warm_up", fake_warm_up)
    monkeypatch.setattr(past_memory, "enabled", lambda: False)

    asyncio.run(api_gateway._prewarm_past_memory())
    # 给线程调度一点时间，如果真起了线程这里就会看到 called
    import time

    time.sleep(0.3)
    assert not called, "PAST_MEMORY_ENABLED=0 时仍然预热了"


def test_prewarm_runs_when_memory_enabled(monkeypatch):
    import asyncio
    import time

    import api_gateway

    called = {}

    def fake_warm_up(persist_dir=None):
        called["yes"] = True
        return True

    monkeypatch.setenv("PAST_MEMORY_PREWARM", "1")
    monkeypatch.setattr(past_memory, "warm_up", fake_warm_up)
    monkeypatch.setattr(past_memory, "enabled", lambda: True)

    asyncio.run(api_gateway._prewarm_past_memory())
    deadline = time.monotonic() + 5.0
    while not called.get("yes") and time.monotonic() < deadline:
        time.sleep(0.02)
    assert called.get("yes"), "记忆开启时预热没有跑"
