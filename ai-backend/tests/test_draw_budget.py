"""画图链路的时间预算：四个 provider 串行重试，不能把线程池占死。

背景（真实风险）：`/v1/draw` 依次尝试 pollinations → qwen → agnes → hf，
每个 provider 内部有自己的 requests 超时。最坏情况一个请求要等 4 × 超时；
这些调用都走 `asyncio.to_thread`，而 anyio 默认线程池是 40 —— 四十个这样的
请求就能把整个应用的同步端点一起拖住（登录、论坛、监控全都排队）。

现在的策略：单次尝试 ≤ `_DRAW_ATTEMPT_TIMEOUT`，整请求 ≤ `_DRAW_TOTAL_BUDGET`，
预算用完不再重试，并返回 504（上游慢）而不是 500（内部错误）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routers.ai_tools as ai_tools
from dependencies import get_current_user

UID = "u-draw"


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(ai_tools.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester",
        "uid": UID,
        "role": "user",
    }
    return TestClient(app)


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(ai_tools.database, "add_user_log", lambda *a, **k: None)
    monkeypatch.setattr(ai_tools.call_quota, "charge", lambda *a, **k: 0)


def test_first_provider_timeout_falls_back_to_second(monkeypatch, client):
    monkeypatch.setattr(ai_tools, "_DRAW_ATTEMPT_TIMEOUT", 2.0)
    monkeypatch.setattr(ai_tools, "_DRAW_TOTAL_BUDGET", 5.0)

    def boom(*args, **kwargs):
        raise requests.Timeout("upstream slow")

    def ok(*args, **kwargs):
        return b"\xff\xd8fakejpeg"

    monkeypatch.setattr(ai_tools, "_draw_with_pollinations", boom)
    monkeypatch.setattr(ai_tools, "_draw_with_qwen", ok)
    monkeypatch.setattr(ai_tools, "DASHSCOPE_API_KEY", "x")

    resp = client.post("/v1/draw", json={"prompt": "一只猫", "provider": "auto"})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"


def test_deadline_stops_retrying(monkeypatch, client):
    """假时钟：每个 provider 花掉 1 秒，预算 0.9 秒 → 第二个之前就该放弃。"""
    monkeypatch.setattr(ai_tools, "_DRAW_ATTEMPT_TIMEOUT", 30.0)
    monkeypatch.setattr(ai_tools, "_DRAW_TOTAL_BUDGET", 0.9)
    monkeypatch.setattr(ai_tools, "DASHSCOPE_API_KEY", "x")
    monkeypatch.setattr(ai_tools, "AGNES_API_KEY", "")
    monkeypatch.setattr(ai_tools, "HF_TOKEN", "")

    clock = {"now": 0.0}
    monkeypatch.setattr(ai_tools, "_now", lambda: clock["now"])
    calls = []

    def slow_but_not_blocking(*args, **kwargs):
        calls.append(1)
        clock["now"] += 1.0  # 模拟这次调用花掉 1 秒
        raise requests.Timeout("slow")

    monkeypatch.setattr(ai_tools, "_draw_with_pollinations", slow_but_not_blocking)
    monkeypatch.setattr(ai_tools, "_draw_with_qwen", slow_but_not_blocking)

    resp = client.post("/v1/draw", json={"prompt": "一只猫", "provider": "auto"})
    assert resp.status_code == 504
    assert "超时" in resp.json()["detail"]
    assert len(calls) == 1, "预算已用完，不应再试第二个 provider"


def test_attempt_timeout_is_enforced(monkeypatch, client):
    """真实阻塞的 provider 必须被单次尝试上限切断（不等到它自己返回）。"""
    monkeypatch.setattr(ai_tools, "_DRAW_ATTEMPT_TIMEOUT", 0.1)
    monkeypatch.setattr(ai_tools, "_DRAW_TOTAL_BUDGET", 1.0)
    monkeypatch.setattr(ai_tools, "DASHSCOPE_API_KEY", "")
    monkeypatch.setattr(ai_tools, "AGNES_API_KEY", "")
    monkeypatch.setattr(ai_tools, "HF_TOKEN", "")

    finished = {"done": False}

    def slow(*args, **kwargs):
        # 用 Event 而不是 sleep：能确认 handler 没等它，同时测试结束能立刻放行
        import threading

        threading.Event().wait(0.8)
        finished["done"] = True
        return b"late"

    monkeypatch.setattr(ai_tools, "_draw_with_pollinations", slow)

    resp = client.post("/v1/draw", json={"prompt": "一只猫", "provider": "auto"})
    assert resp.status_code == 504
    assert "超时" in resp.json()["detail"]


def test_internal_error_still_reports_500(monkeypatch, client):
    monkeypatch.setattr(ai_tools, "_DRAW_ATTEMPT_TIMEOUT", 1.0)
    monkeypatch.setattr(ai_tools, "_DRAW_TOTAL_BUDGET", 3.0)
    monkeypatch.setattr(ai_tools, "DASHSCOPE_API_KEY", "")
    monkeypatch.setattr(ai_tools, "AGNES_API_KEY", "")
    monkeypatch.setattr(ai_tools, "HF_TOKEN", "")

    def broken(*args, **kwargs):
        raise ValueError("bad payload from upstream")

    monkeypatch.setattr(ai_tools, "_draw_with_pollinations", broken)
    resp = client.post("/v1/draw", json={"prompt": "一只猫", "provider": "auto"})
    assert resp.status_code == 500
    assert "生图失败" in resp.json()["detail"]
