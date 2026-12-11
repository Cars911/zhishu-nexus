"""流式翻译（POST /v1/tools/translate-stream）的单元测试。

覆盖：
* 平台未配置 → 仅回写一条 type:error 事件，绝不抛异常；
* 成功场景 → 逐行透传上游 ChatGPT 风格 SSE（含 [DONE] 终止符）；
* 上游超时 / RequestException → 回写错误事件并优雅终止，不崩溃；
* 客户端断开（CancelledError）→ 仅记录、正常结束；
* 路由层 → 空文本被拒；鉴权后可拿到 text/event-stream 流式响应。
"""

import asyncio

import pytest
import requests

from services import tool_service
from dependencies import get_current_user


class _FakeStreamResp:
    """模拟 requests 的流式响应：iter_lines 逐行吐出。"""

    def __init__(self, lines, status_code=200):
        self._lines = list(lines)
        self.encoding = "utf-8"
        self.status_code = status_code
        self.closed = False

    def iter_lines(self, decode_unicode=False):
        for ln in self._lines:
            yield ln

    def close(self):
        self.closed = True


async def _fake_to_thread(func, *args, **kwargs):
    """替代 asyncio.to_thread：直接在当前协程里同步调用（避免真发网络）。"""
    return func(*args, **kwargs)


async def _fake_iterate(iterable):
    """替代 iterate_in_threadpool：把普通迭代器包成异步生成器。"""
    for item in iterable:
        yield item


def _collect(gen):
    async def _run():
        return [chunk async for chunk in gen]
    return asyncio.run(_run())


def _patch_stream(monkeypatch, *, configured=True, resp=None, raise_exc=None):
    monkeypatch.setattr(tool_service, "platform_ready", lambda: configured)
    monkeypatch.setattr(tool_service.asyncio, "to_thread", _fake_to_thread)
    monkeypatch.setattr(tool_service, "iterate_in_threadpool", _fake_iterate)
    if raise_exc is not None:
        def _boom(*a, **k):
            raise raise_exc
        monkeypatch.setattr(tool_service.requests, "post", _boom)
    elif resp is not None:
        monkeypatch.setattr(tool_service.requests, "post", lambda *a, **k: resp)


def test_not_configured_yields_single_error_event(monkeypatch):
    _patch_stream(monkeypatch, configured=False)
    chunks = _collect(tool_service.translate_stream("hello"))
    assert len(chunks) == 1
    assert chunks[0].startswith("data: ")
    assert '"type": "error"' in chunks[0]
    assert chunks[0].endswith("\n\n")


def test_success_passthrough_and_done(monkeypatch):
    lines = [
        'data: {"choices":[{"delta":{"content":"你"}}]}',
        'data: {"choices":[{"delta":{"content":"好"}}]}',
        "data: [DONE]",
    ]
    _patch_stream(monkeypatch, resp=_FakeStreamResp(lines))
    chunks = _collect(tool_service.translate_stream("hello", "zh"))
    joined = "".join(chunks)
    # 上游 ChatGPT 风格内容被原样透传
    assert '"content":"你"' in joined
    assert '"content":"好"' in joined
    # [DONE] 终止符原样透传，前端据此收尾
    assert "data: [DONE]" in joined
    # 每个 data 行都保持 SSE 双换行包络
    assert all(c.endswith("\n\n") for c in chunks if c.startswith("data:"))


def test_success_commits_close(monkeypatch):
    resp = _FakeStreamResp(['data: {"choices":[{"delta":{"content":"OK"}}]}'])
    _patch_stream(monkeypatch, resp=resp)
    _collect(tool_service.translate_stream("hi"))
    assert resp.closed is True


def test_upstream_4xx_yields_error(monkeypatch):
    """上游非 2xx：不应把错误体当成 SSE 透传，直接回写 type:error。"""
    _patch_stream(monkeypatch, resp=_FakeStreamResp(["<html>500</html>"], status_code=500))
    chunks = _collect(tool_service.translate_stream("hi"))
    assert len(chunks) == 1
    assert '"type": "error"' in chunks[0]
    assert "500" in chunks[0]


def test_upstream_timeout_yields_error(monkeypatch):
    _patch_stream(monkeypatch, raise_exc=requests.Timeout("timed out"))
    chunks = _collect(tool_service.translate_stream("hi"))
    assert len(chunks) == 1
    assert '"type": "error"' in chunks[0]
    assert "超时" in chunks[0]


def test_upstream_request_exception_yields_error(monkeypatch):
    _patch_stream(monkeypatch, raise_exc=requests.RequestException("boom"))
    chunks = _collect(tool_service.translate_stream("hi"))
    assert len(chunks) == 1
    assert '"type": "error"' in chunks[0]


def test_cancelled_error_does_not_propagate(monkeypatch):
    """客户端断开（CancelledError）应仅结束生成器，不向事件循环抛错。"""

    async def _fake_to_thread_cancel(*a, **k):
        raise asyncio.CancelledError()

    monkeypatch.setattr(tool_service, "platform_ready", lambda: True)
    monkeypatch.setattr(tool_service.asyncio, "to_thread", _fake_to_thread_cancel)
    # 不抛异常即通过；CancelledError 被吞掉并记录
    chunks = _collect(tool_service.translate_stream("hi"))
    assert chunks == []


# ---------------------------------------------------------------------------
# 路由层
# ---------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient
    from api_gateway import app

    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester", "role": "user"
    }
    return TestClient(app)


def test_route_empty_text_rejected(monkeypatch, client):
    _patch_stream(monkeypatch, configured=True)
    r = client.post("/v1/tools/translate-stream", json={"text": "   "})
    assert r.status_code == 200
    assert r.json()["code"] == 400


def test_route_streams_content(monkeypatch, client):
    lines = [
        'data: {"choices":[{"delta":{"content":"译"}}]}',
        'data: {"choices":[{"delta":{"content":"文"}}]}',
        "data: [DONE]",
    ]
    _patch_stream(monkeypatch, resp=_FakeStreamResp(lines))
    r = client.post(
        "/v1/tools/translate-stream",
        json={"text": "hello world", "target_lang": "zh"},
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert "X-Accel-Buffering" in r.headers
    body = r.text
    assert '"content":"译"' in body
    assert '"content":"文"' in body
    assert "data: [DONE]" in body


def test_route_not_configured_streams_error(monkeypatch, client):
    _patch_stream(monkeypatch, configured=False)
    r = client.post("/v1/tools/translate-stream", json={"text": "hello"})
    assert r.status_code == 200
    assert '"type": "error"' in r.text


# ---------------------------------------------------------------------------
# 随机图片：上游失败时返回 SVG 占位图，避免 <img> 裂图
# ---------------------------------------------------------------------------

def test_random_image_fallback_svg(monkeypatch, client):
    monkeypatch.setattr(
        tool_service, "resolve_random_image",
        lambda: tool_service._fail(503, "上游不可用", "random_image"),
    )
    r = client.get("/v1/tools/random-image")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert "随机图片暂不可用" in r.text


def test_translate_stream_sends_uapipro_body(monkeypatch):
    """翻译流必须用 UApiPro 契约字段 query/to_lang/from_lang（非 text/target_lang）。"""
    monkeypatch.setattr(tool_service, "platform_ready", lambda: True)
    captured = {}

    async def _fake_to_thread(func, *a, **k):
        captured["json"] = k.get("json")
        captured["func"] = func

        class _R:
            status_code = 200
            encoding = "utf-8"

            def iter_lines(self, decode_unicode=False):
                return iter([])

            def close(self):
                pass
        return _R()

    monkeypatch.setattr(tool_service.asyncio, "to_thread", _fake_to_thread)
    monkeypatch.setattr(tool_service, "iterate_in_threadpool", _fake_iterate)
    _collect(tool_service.translate_stream("hello", "zh"))
    assert captured["json"] == {"query": "hello", "to_lang": "中文", "from_lang": "auto"}


def test_avatar_route_svg_fallback(monkeypatch, client):
    """gravatar.com 不可达时，头像路由回退到本地 SVG（200, image/svg+xml），不裂图。"""
    monkeypatch.setattr(
        tool_service, "fetch_remote_image",
        lambda url, timeout=4: (_ for _ in ()).throw(Exception("unreachable")),
    )
    r = client.get("/v1/tools/avatar?email=test@example.com&size=120")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in r.text


def test_avatar_route_validates_email(monkeypatch, client):
    r = client.get("/v1/tools/avatar?email=not-an-email")
    assert r.status_code == 200                       # 统一 200 + 业务码
    assert r.json()["code"] != 0
