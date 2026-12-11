"""全局限流真的挂上线了吗？——这一层曾经「代码在、单测过、但没注册」。

历史 bug：``DualRateLimitMiddleware`` 从没出现在 ``api_gateway`` 的 add_middleware 里，
于是 ``RATE_LIMIT_*`` 环境变量改了毫无反应，任何脚本都能无成本刷大模型接口。
本文件既测中间件行为，也钉住「它确实被注册了」。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.responses import Response
from starlette.requests import Request

from middleware.rate_limit_asgi import DualRateLimitASGIMiddleware
from services.quota_service import QuotaService


def _drive(app: Any, path: str = "/x", method: str = "GET", headers: dict | None = None,
           query: bytes = b"") -> tuple[int, dict[str, str], bytes, list[float]]:
    """直接驱动 ASGI，返回 (状态码, 响应头, 响应体, 每个 body 分片的时间点)。

    不用 httpx：``ASGITransport`` 会把流攒成一坨，量不出流式。
    """
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": method, "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": query,
        "root_path": "", "client": ("1.2.3.4", 5555), "server": ("t", 80),
        "headers": [(b"host", b"t")] + [
            (k.lower().encode(), v.encode()) for k, v in (headers or {}).items()
        ],
    }
    status: dict[str, Any] = {}
    hdrs: dict[str, str] = {}
    chunks: list[bytes] = []
    stamps: list[float] = []
    loop = asyncio.new_event_loop()
    start = loop.time()

    async def receive():
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            status["code"] = message["status"]
            hdrs.update({
                k.decode().lower(): v.decode() for k, v in (message.get("headers") or [])
            })
        elif message["type"] == "http.response.body":
            stamps.append(loop.time() - start)
            chunks.append(message.get("body") or b"")

    try:
        loop.run_until_complete(app(scope, receive, send))
    finally:
        loop.close()
    return status.get("code", 0), hdrs, b"".join(chunks), stamps


def _app(handler, *, quota: QuotaService | None = None, **kwargs) -> FastAPI:
    app = FastAPI()
    app.add_middleware(
        DualRateLimitASGIMiddleware,
        quota_service=quota or QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=10**6),
        **kwargs,
    )
    # 兜底路由：任何路径都回 200，方便测 /health、/app.js、/v1/chat 这类路径规则
    def _view(*_args, **_kwargs):
        result = handler()
        return result if isinstance(result, Response) else JSONResponse(result)

    app.add_route("/{full_path:path}", _view, methods=["GET", "POST", "OPTIONS"])
    return app


# ----------------------------------------------------------------------
# 1. 行为：限流本身
# ----------------------------------------------------------------------
def test_ip_limit_returns_json_429_with_retry_after():
    quota = QuotaService(ip_limit=2, ip_window=60, daily_token_limit=10**6)
    app = _app(lambda: {"ok": True}, quota=quota)

    assert [_drive(app)[0] for _ in range(2)] == [200, 200]
    code, headers, body, _ = _drive(app)
    assert code == 429
    assert headers["content-type"].startswith("application/json")
    assert headers["retry-after"].isdigit()
    payload = json.loads(body)
    assert payload["error"] == "rate_limit_exceeded"
    assert payload["scope"] == "ip"
    assert payload["remaining"] == 0


def test_exempt_paths_do_not_consume_slots():
    quota = QuotaService(ip_limit=1, ip_window=60, daily_token_limit=10**6)
    app = _app(lambda: {"ok": True}, quota=quota, exempt_paths=("/health",))

    for _ in range(5):
        assert _drive(app, "/health")[0] == 200
    # 业务路径仍然只有 1 个槽位
    assert _drive(app)[0] == 200
    assert _drive(app)[0] == 429


def test_static_suffixes_bypass_the_limiter():
    quota = QuotaService(ip_limit=1, ip_window=60, daily_token_limit=10**6)
    app = _app(lambda: {"ok": True}, quota=quota, bypass_suffixes=(".js",))

    for _ in range(4):
        assert _drive(app, "/app.js")[0] == 200
    assert _drive(app)[0] == 200
    assert _drive(app)[0] == 429


def test_options_preflight_is_skipped():
    quota = QuotaService(ip_limit=1, ip_window=60, daily_token_limit=10**6)
    app = _app(lambda: {"ok": True}, quota=quota)

    for _ in range(3):
        assert _drive(app, method="OPTIONS")[0] == 200
    assert _drive(app)[0] == 200
    assert _drive(app)[0] == 429


def test_llm_path_hits_token_quota_before_streaming():
    quota = QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=10)
    app = _app(lambda: {"ok": True}, quota=quota, llm_paths=("/v1/chat",))

    code, _, body, _ = _drive(app, "/v1/chat", headers={"x-estimated-tokens": "999"})
    assert code == 429
    payload = json.loads(body)
    assert payload["error"] == "token_quota_exceeded"
    assert payload["scope"] == "token"


# ----------------------------------------------------------------------
# 2. 响应头与计费
# ----------------------------------------------------------------------
def test_headers_are_stamped_on_success():
    app = _app(lambda: {"ok": True})
    code, headers, _, _ = _drive(app)
    assert code == 200
    assert headers["x-ratelimit-limit"] == "1000"
    assert int(headers["x-ratelimit-remaining"]) == 999


def test_token_usage_header_is_recorded():
    quota = QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=10**6)

    def handler():
        return JSONResponse({"ok": True}, headers={"X-Total-Tokens": "321"})

    app = _app(handler, quota=quota, llm_paths=("/v1/chat",))
    assert _drive(app, "/v1/chat")[0] == 200
    assert quota.get_token_usage("anon:1.2.3.4") == 321


def test_token_usage_falls_back_to_json_body():
    quota = QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=10**6)
    app = _app(lambda: {"usage": {"total_tokens": 88}}, quota=quota, llm_paths=("/v1/chat",))
    assert _drive(app, "/v1/chat")[0] == 200
    assert quota.get_token_usage("anon:1.2.3.4") == 88


def test_sse_is_not_parsed_as_json_usage():
    quota = QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=10**6)

    def handler():
        async def gen():
            for _ in range(3):
                yield b"data: {'usage':{'total_tokens':500}}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    app = _app(handler, quota=quota, llm_paths=("/v1/chat",))
    assert _drive(app, "/v1/chat")[0] == 200
    assert quota.get_token_usage("anon:1.2.3.4") == 0


# ----------------------------------------------------------------------
# 3. 流式：必须逐块下发（直接驱动 ASGI，不用 httpx）
# ----------------------------------------------------------------------
def test_streaming_is_incremental():
    async def _fake_body():
        for _ in range(4):
            yield b"data: x\n\n"
            await asyncio.sleep(0.05)

    def handler():
        return StreamingResponse(_fake_body(), media_type="text/event-stream")

    app = _app(handler)
    code, headers, body, stamps = _drive(app)
    assert code == 200
    assert headers["content-type"].startswith("text/event-stream")
    assert len(stamps) >= 3, "响应被缓冲成了一块"
    assert stamps[-1] - stamps[0] > 0.1
    assert body.count(b"data: x") == 4


# ----------------------------------------------------------------------
# 4. 非 http scope / 关闭开关
# ----------------------------------------------------------------------
def test_lifespan_scope_passes_through():
    seen: list[str] = []

    async def app(scope, receive, send):
        seen.append(scope["type"])

    mw = DualRateLimitASGIMiddleware(app)
    asyncio.run(mw({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]


def test_disabled_middleware_does_not_count():
    quota = QuotaService(ip_limit=1, ip_window=60, daily_token_limit=10**6)
    app = _app(lambda: {"ok": True}, quota=quota, enabled=False)
    # ip_limit=1：只要开始计数，第二次就该 429
    for _ in range(3):
        assert _drive(app)[0] == 200


# ----------------------------------------------------------------------
# 5. 回归闸门：真的挂在 api_gateway 上
# ----------------------------------------------------------------------
def test_429_keeps_cors_headers():
    """429 由限流中间件直接吐出，必须仍带 CORS 头，否则跨源前端读不到错误体。

    ``api_gateway`` 里的顺序因此是「先挂限流、再挂 CORS」（后挂的更靠外）。
    """
    from starlette.middleware.cors import CORSMiddleware

    quota = QuotaService(ip_limit=1, ip_window=60, daily_token_limit=10**6)
    app = FastAPI()
    app.add_middleware(
        DualRateLimitASGIMiddleware,
        quota_service=quota,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173"],
        allow_methods=["GET"],
        allow_headers=["*"],
    )

    def _view(*_args, **_kwargs):
        return JSONResponse({"ok": True})

    app.add_route("/{full_path:path}", _view, methods=["GET"])

    origin = {"Origin": "http://localhost:5173"}
    assert _drive(app, "/x", headers=origin)[0] == 200
    code, headers, _, _ = _drive(app, "/x", headers=origin)
    assert code == 429
    assert headers.get("access-control-allow-origin") == "http://localhost:5173"


def test_rate_limiter_is_registered_on_gateway():
    import api_gateway

    classes = [mw.cls for mw in api_gateway.app.user_middleware]
    assert DualRateLimitASGIMiddleware in classes, (
        "限流中间件没注册：RATE_LIMIT_* 环境变量会静默失效（历史 bug 复现）"
    )
    # 且必须比 CORS 更靠内（列表越靠后越外层），否则 429 会丢 CORS 头
    assert classes.index(DualRateLimitASGIMiddleware) > classes.index(
        __import__("starlette.middleware.cors", fromlist=["CORSMiddleware"]).CORSMiddleware
    )


# ----------------------------------------------------------------------
# 事前配额：不能只信客户端自报的 x-estimated-tokens
# ----------------------------------------------------------------------
def _drive_with_body(app, path, body: bytes, headers: dict | None = None, method="POST"):
    """带请求体的驱动：模拟真实客户端（有 content-length，body 一次给全）。"""
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": method, "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "client": ("1.2.3.4", 5555), "server": ("t", 80),
        "headers": [(b"host", b"t"), (b"content-length", str(len(body)).encode())] + [
            (k.lower().encode(), v.encode()) for k, v in (headers or {}).items()
        ],
    }
    state: dict[str, Any] = {"handler_calls": 0}

    async def receive():
        if state.get("body_sent"):
            return {"type": "http.disconnect"}
        state["body_sent"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    chunks: list[bytes] = []
    hdrs: dict[str, str] = {}

    async def send(message):
        if message["type"] == "http.response.start":
            state["code"] = message["status"]
            hdrs.update({k.decode().lower(): v.decode() for k, v in (message.get("headers") or [])})
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body") or b"")

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(app(scope, receive, send))
    finally:
        loop.close()
    return state.get("code", 0), hdrs, b"".join(chunks), state


def _app_recording_seen(app: FastAPI, seen: dict):
    """把兜底路由换成「记录自己收到的 body」的版本。"""

    @app.middleware("http")
    async def _record(request: Request, call_next):  # noqa: ANN001
        seen["body"] = await request.body()
        return await call_next(request)


def test_estimate_text_tokens_matches_chat_rule():
    from middleware.rate_limit_asgi import estimate_text_tokens

    assert estimate_text_tokens("你好世界") == 4
    assert estimate_text_tokens("abcd") == 1
    assert estimate_text_tokens("") == 0


def test_estimate_request_tokens_reads_message_and_messages():
    from middleware.rate_limit_asgi import estimate_request_tokens

    assert estimate_request_tokens(json.dumps({"message": "你好世界"}).encode()) == 4
    payload = {"messages": [{"role": "user", "content": "你好"}, {"role": "user", "content": "abcd"}]}
    assert estimate_request_tokens(json.dumps(payload).encode()) == 3
    assert estimate_request_tokens(b"not-json") == 0
    assert estimate_request_tokens(b"") == 0


def test_long_body_is_gated_before_handler_runs():
    """配额只剩一点时，长请求要在进 handler 之前就被挡下（不能靠客户端自报）。"""
    seen: list[str] = []

    def handler():
        seen.append("called")
        return {"ok": True}

    app = _app(handler, quota=QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=5))
    body = json.dumps({"message": "很长的问题" * 50}, ensure_ascii=False).encode()
    code, headers, payload, _ = _drive_with_body(app, "/v1/chat", body)
    assert code == 429
    assert headers.get("retry-after")
    assert seen == []  # handler 根本没跑
    assert "token_quota_exceeded" in payload.decode()


def test_short_request_still_passes_and_body_reaches_handler():
    seen: dict = {}
    app = _app(lambda: {"ok": True}, quota=QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=10**6))
    _app_recording_seen(app, seen)
    body = json.dumps({"message": "你好"}, ensure_ascii=False).encode()
    code, _headers, _payload, _ = _drive_with_body(app, "/v1/chat", body)
    assert code != 429
    assert seen.get("body") == body  # 中间件读过之后要原样喂回去


def test_declared_header_still_counts():
    """老字段 x-estimated-tokens 仍然有效（有调用方在用它）。"""
    app = _app(lambda: {"ok": True}, quota=QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=5))
    code, _headers, _payload, _ = _drive_with_body(
        app, "/v1/chat", b"", headers={"x-estimated-tokens": "999"}
    )
    assert code == 429


def test_byok_header_skips_token_quota_but_keeps_ip_limit():
    """带 X-User-Api-Key 的 /v1/chat 不检查、不扣平台额度。"""
    quota = QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=1)

    def handler():
        return JSONResponse({"ok": True}, headers={"X-Total-Tokens": "1"})

    app = _app(handler, quota=quota, llm_paths=("/v1/chat",))
    assert _drive(app, "/v1/chat")[0] == 200
    assert quota.get_token_usage("anon:1.2.3.4") == 1

    # 免费通道已超每日额度
    assert _drive(app, "/v1/chat")[0] == 429

    # BYOK 直接旁路额度检查，且不增加平台用量
    code, headers, _body, _ = _drive(
        app, "/v1/chat", headers={"x-user-api-key": "sk-user"}
    )
    assert code == 200
    assert quota.get_token_usage("anon:1.2.3.4") == 1
    assert headers.get("x-free-channel-busy") == "0"
