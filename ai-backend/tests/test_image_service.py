"""生图服务的主备容灾测试（httpx.MockTransport，不碰真实网络、不花钱）。

覆盖用户要求的三个核心场景：
1. 主通道成功 → 不触发降级；
2. 主通道超时 → 静默切到备用通道；
3. 主备全挂 → 抛用户能看懂的异常。
另补：限流(429)降级、只配备用通道、参数校验、取字节与 MIME 猜测、/v1/draw 接线。
"""

from __future__ import annotations

import asyncio
import base64
import functools
import json

import httpx
import pytest

import services.image_service as image_service


def sync_test(fn):
    """把 async 用例包成同步用例（项目没装 pytest-asyncio，别为这个加依赖）。"""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(asyncio.wait_for(fn(*args, **kwargs), timeout=15))

    return wrapper


# ---------------------------------------------------------------- 工具函数


def _use_transport(monkeypatch, handler):
    """把 image_service 的 HTTP 客户端换成走 MockTransport 的版本。"""

    def _factory(timeout: float):
        return httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            timeout=timeout,
            trust_env=False,
            follow_redirects=True,
        )

    monkeypatch.setattr(image_service, "_make_client", _factory)


def _set_both(monkeypatch):
    monkeypatch.setenv("NEXA_API_KEY", "test-nexa-key")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test-cf-token")


PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PNG_B64 = base64.b64encode(PNG_BYTES).decode()


# ---------------------------------------------------------------- 1. 主通道成功


@sync_test
async def test_main_channel_success_does_not_fall_back(monkeypatch):
    _set_both(monkeypatch)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        assert request.method == "POST"
        assert request.headers["authorization"] == "Bearer test-nexa-key"
        body = json.loads(request.content)
        assert body["model"] == image_service.NEXA_MODEL
        return httpx.Response(200, json={"id": "job-1", "status": "completed", "url": "https://cdn.nexa-api.com/output/abc.png"})

    _use_transport(monkeypatch, handler)

    url = await image_service.generate_image("一只戴宇航头盔的猫", 1024, 768)

    assert url == "https://cdn.nexa-api.com/output/abc.png"
    assert len(calls) == 1, "主通道成功时不应调用备用通道"
    assert "nexa-api.com" in calls[0]


# ---------------------------------------------------------------- 2. 主通道超时 → 备用


@sync_test
async def test_main_timeout_falls_back_to_cloudflare(monkeypatch):
    _set_both(monkeypatch)
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "nexa-api.com" in str(request.url):
            hits.append("nexa")
            raise httpx.ReadTimeout("main channel timeout", request=request)
        hits.append("cloudflare")
        assert request.headers["authorization"] == "Bearer test-cf-token"
        body = json.loads(request.content)
        assert body["prompt"].startswith("一只戴宇航头盔的猫")
        return httpx.Response(200, json={"result": {"image": PNG_B64}, "success": True})

    _use_transport(monkeypatch, handler)

    result = await image_service.generate_image("一只戴宇航头盔的猫")

    assert hits == ["nexa", "cloudflare"], "主通道超时必须落到备用通道"
    assert result.startswith("data:image/jpeg;base64,")
    payload = image_service.decode_data_uri(result)
    assert payload == PNG_BYTES


# ---------------------------------------------------------------- 3. 主备全挂


@sync_test
async def test_both_channels_failing_raises_friendly_error(monkeypatch):
    _set_both(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="upstream unavailable")

    _use_transport(monkeypatch, handler)

    with pytest.raises(image_service.ImageServiceError) as excinfo:
        await image_service.generate_image("任意提示词")

    assert str(excinfo.value) == image_service.FRIENDLY_ERROR
    assert "生图服务暂时繁忙" in str(excinfo.value)


# ---------------------------------------------------------------- 4. 429 也要降级


@sync_test
async def test_rate_limited_main_still_tries_backup(monkeypatch):
    _set_both(monkeypatch)
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "nexa-api.com" in str(request.url):
            hits.append("nexa")
            return httpx.Response(429, json={"error": "rate limit"})
        hits.append("cloudflare")
        return httpx.Response(200, json={"result": {"image": "data:image/png;base64," + PNG_B64}})

    _use_transport(monkeypatch, handler)

    result = await image_service.generate_image("校园夜景")

    assert hits == ["nexa", "cloudflare"]
    assert result.startswith("data:image/png;base64,")


# ---------------------------------------------------------------- 5. 只配了备用通道


@sync_test
async def test_only_cloudflare_configured_skips_nexa(monkeypatch):
    monkeypatch.delenv("NEXA_API_KEY", raising=False)
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acc-only")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok-only")

    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(str(request.url))
        assert "acc-only" in str(request.url), "account id 必须拼进 URL"
        return httpx.Response(200, json={"result": {"image": PNG_B64}})

    _use_transport(monkeypatch, handler)

    result = await image_service.generate_image("极简海报")

    assert len(hits) == 1
    assert result.startswith("data:image/jpeg;base64,")


# ---------------------------------------------------------------- 6. 没配任何 key


@sync_test
async def test_not_configured_raises_dedicated_error(monkeypatch):
    for name in ("NEXA_API_KEY", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    assert image_service.configured_channels() == ()

    with pytest.raises(image_service.ImageServiceNotConfigured):
        await image_service.generate_image("随便画点什么")


# ---------------------------------------------------------------- 7. 参数校验


@sync_test
async def test_invalid_arguments_are_rejected_before_any_request(monkeypatch):
    _set_both(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - 不该被调用
        raise AssertionError("参数非法时不应该发请求")

    _use_transport(monkeypatch, handler)

    with pytest.raises(image_service.ImageServiceError):
        await image_service.generate_image("   ")

    with pytest.raises(image_service.ImageServiceError):
        await image_service.generate_image("x", width=10, height=10)


# ---------------------------------------------------------------- 8. 超时配置


def test_timeouts_are_configurable_and_clamped(monkeypatch):
    monkeypatch.delenv("IMAGE_MAIN_TIMEOUT", raising=False)
    monkeypatch.delenv("IMAGE_BACKUP_TIMEOUT", raising=False)
    assert image_service.main_timeout() == 20.0
    assert image_service.backup_timeout() == 10.0

    monkeypatch.setenv("IMAGE_MAIN_TIMEOUT", "35")
    monkeypatch.setenv("IMAGE_BACKUP_TIMEOUT", "3.5")
    assert image_service.main_timeout() == 35.0
    assert image_service.backup_timeout() == 3.5

    monkeypatch.setenv("IMAGE_MAIN_TIMEOUT", "not-a-number")
    monkeypatch.setenv("IMAGE_BACKUP_TIMEOUT", "0")
    assert image_service.main_timeout() == 20.0
    assert image_service.backup_timeout() == 0.5  # 下限夹到 0.5s，0 等于没设


# ---------------------------------------------------------------- 9. 取字节 / MIME


@sync_test
async def test_fetch_image_bytes_decodes_data_uri(monkeypatch):
    _set_both(monkeypatch)
    data_uri = "data:image/png;base64," + PNG_B64
    data = await image_service.fetch_image_bytes(data_uri)
    assert data == PNG_BYTES
    assert image_service.guess_media_type(data_uri, data) == "image/png"


@sync_test
async def test_fetch_image_bytes_downloads_remote_url(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        return httpx.Response(200, content=PNG_BYTES, headers={"content-type": "image/png"})

    _use_transport(monkeypatch, handler)
    data = await image_service.fetch_image_bytes("https://cdn.nexa-api.com/output/abc.png")
    assert data == PNG_BYTES
    assert image_service.guess_media_type("https://cdn.nexa-api.com/output/abc.png", data) == "image/png"


@sync_test
async def test_fetch_image_bytes_failure_is_friendly(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="gone")

    _use_transport(monkeypatch, handler)
    with pytest.raises(image_service.ImageServiceError) as excinfo:
        await image_service.fetch_image_bytes("https://cdn.nexa-api.com/output/missing.png")
    assert str(excinfo.value) == image_service.FRIENDLY_ERROR


# ---------------------------------------------------------------- 10. /v1/draw 接线


@pytest.fixture()
def draw_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import routers.ai_tools as ai_tools
    from dependencies import get_current_user

    app = FastAPI()
    app.include_router(ai_tools.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester",
        "uid": "NX_" + "abcd1234" * 2,
        "role": "user",
    }
    return TestClient(app)


def test_draw_returns_bytes_from_new_service(monkeypatch, draw_client):
    import routers.ai_tools as ai_tools

    monkeypatch.setenv("NEXA_API_KEY", "test-key")  # 让 configured_channels() 非空
    monkeypatch.setattr(ai_tools.database, "add_user_log", lambda *a, **k: None)
    monkeypatch.setattr(ai_tools.call_quota, "charge", lambda *a, **k: 0)
    monkeypatch.setattr(ai_tools.call_quota, "attach_headers", lambda *a, **k: None)
    monkeypatch.setattr(ai_tools.call_quota, "refund", lambda *a, **k: 0)

    async def fake_generate(prompt, width=1024, height=1024):
        return "data:image/png;base64," + PNG_B64

    async def fake_fetch(uri):
        return PNG_BYTES

    monkeypatch.setattr(ai_tools.image_service, "generate_image", fake_generate)
    monkeypatch.setattr(ai_tools.image_service, "fetch_image_bytes", fake_fetch)

    resp = draw_client.post("/v1/draw", json={"prompt": "极简海报", "provider": "auto"})

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/png")
    assert resp.content == PNG_BYTES


def test_draw_refunds_and_returns_503_when_both_channels_down(monkeypatch, draw_client):
    import routers.ai_tools as ai_tools

    monkeypatch.setenv("NEXA_API_KEY", "test-key")
    monkeypatch.setattr(ai_tools.database, "add_user_log", lambda *a, **k: None)
    monkeypatch.setattr(ai_tools.call_quota, "charge", lambda *a, **k: 0)
    monkeypatch.setattr(ai_tools.call_quota, "attach_headers", lambda *a, **k: None)

    refunds = []

    def fake_refund(uid, kind):
        refunds.append((uid, kind))
        return 0

    monkeypatch.setattr(ai_tools.call_quota, "refund", fake_refund)

    async def boom(prompt, width=1024, height=1024):
        raise image_service.ImageServiceError(image_service.FRIENDLY_ERROR)

    monkeypatch.setattr(ai_tools.image_service, "generate_image", boom)

    resp = draw_client.post("/v1/draw", json={"prompt": "极简海报"})

    assert resp.status_code == 503
    assert resp.json()["detail"] == image_service.FRIENDLY_ERROR
    assert refunds and refunds[0][1] == "draw", "双通道全挂必须把预扣的额度还回去"
