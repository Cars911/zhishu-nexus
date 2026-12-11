"""OCR / 联网搜索 的整请求时间预算。

背景：两家都是「串行 fallback」的多 provider 结构，单个 provider 的 httpx 超时
就有 15~60s，全串起来最坏能按分钟算。搜索还跑在 ``asyncio.to_thread`` 里，
会把 anyio 的线程池占住（默认 40 个），跟画图是同一类风险。
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ocr_provider
import routers.ai_tools as ai_tools
from dependencies import get_current_user
from middleware import rate_limit_asgi
from services import call_quota
from services.quota_service import InMemoryBackend, QuotaService

UID = "u-budget"


@pytest.fixture()
def quota():
    service = QuotaService(
        backend=InMemoryBackend(), daily_token_limit=1_000_000, ip_limit=1_000_000
    )
    previous = rate_limit_asgi.shared_quota_service()
    rate_limit_asgi.set_shared_quota_service(service)
    try:
        yield service
    finally:
        rate_limit_asgi.set_shared_quota_service(previous)


def _client(router) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester",
        "uid": UID,
        "role": "user",
    }
    return TestClient(app)


# ---------------- OCR：总预算 ----------------
def test_total_budget_reads_env_with_fallback(monkeypatch):
    monkeypatch.setenv("OCR_TOTAL_BUDGET", "12.5")
    assert ocr_provider.total_budget_seconds() == 12.5
    monkeypatch.setenv("OCR_TOTAL_BUDGET", "abc")
    assert ocr_provider.total_budget_seconds() == ocr_provider.DEFAULT_TOTAL_BUDGET_SECONDS
    monkeypatch.setenv("OCR_TOTAL_BUDGET", "0")
    assert ocr_provider.total_budget_seconds() == ocr_provider.DEFAULT_TOTAL_BUDGET_SECONDS


def test_slow_provider_is_cut_by_budget(monkeypatch):
    class _Slow:
        name = "slow"

        def is_configured(self):
            return True

        async def recognize(self, image_bytes, mime_type):
            await asyncio.sleep(5)
            return ocr_provider._ok("不该到这里", "slow")

    monkeypatch.setenv("OCR_TOTAL_BUDGET", "0.3")
    monkeypatch.setattr(ocr_provider, "_PROVIDERS", {"slow": _Slow})
    monkeypatch.setattr(ocr_provider.Config, "OCR_PROVIDER_PRIORITY", ["slow"])

    started = time.monotonic()
    result = asyncio.run(ocr_provider.recognize_image(b"img", "image/png"))
    elapsed = time.monotonic() - started

    assert result["ok"] is False
    assert "预算" in result["error"] or "超时" in result["error"]
    assert elapsed < 2.0  # 远小于 provider 自己的 5s


def test_fast_provider_succeeds_inside_budget(monkeypatch):
    class _Fast:
        name = "fast"

        def is_configured(self):
            return True

        async def recognize(self, image_bytes, mime_type):
            return ocr_provider._ok("识别成功", "fast")

    monkeypatch.setenv("OCR_TOTAL_BUDGET", "5")
    monkeypatch.setattr(ocr_provider, "_PROVIDERS", {"fast": _Fast})
    monkeypatch.setattr(ocr_provider.Config, "OCR_PROVIDER_PRIORITY", ["fast"])

    result = asyncio.run(ocr_provider.recognize_image(b"img", "image/png"))
    assert result["ok"] is True and result["text"] == "识别成功"


# ---------------- 搜索：总预算 + 失败退额度 ----------------
def test_search_timeout_returns_504_and_refunds(monkeypatch, quota):
    monkeypatch.setenv("SEARCH_TOTAL_BUDGET", "0.2")
    monkeypatch.setenv("SEARCH_DAILY_CALL_LIMIT", "5")
    monkeypatch.setattr(ai_tools, "SEARCH_API_KEY", "fake-key")
    monkeypatch.setattr(ai_tools, "_web_search", lambda *_a, **_kw: time.sleep(3) or [])

    client = _client(ai_tools.router)
    resp = client.post("/v1/search", json={"query": "慢搜索"})

    assert resp.status_code == 504
    assert call_quota.used(UID, "search") == 0  # 超时不能扣用户额度


def test_search_success_still_fast(monkeypatch, quota):
    monkeypatch.setenv("SEARCH_TOTAL_BUDGET", "10")
    monkeypatch.setenv("SEARCH_DAILY_CALL_LIMIT", "5")
    monkeypatch.setattr(ai_tools, "SEARCH_API_KEY", "fake-key")
    monkeypatch.setattr(ai_tools, "_web_search", lambda *_a, **_kw: [{"title": "t", "url": "u", "content": "c"}])

    client = _client(ai_tools.router)
    resp = client.post("/v1/search", json={"query": "正常搜索"})

    assert resp.status_code == 200
    assert resp.headers["X-Call-Quota-Used"] == "1"
