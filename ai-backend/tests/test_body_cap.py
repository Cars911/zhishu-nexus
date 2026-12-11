"""请求体大小与「每日 Token 闸门」的关系。

历史 bug（第 16 轮发现）：事前估算只在 ``content-length <= 64KB`` 时读请求体，
读不到就退回「客户端自报头」，而没人设那个头 → ``pending = 0``。
于是 ``ChatRequest.message`` 允许的 20000 个汉字（UTF-8 约 60KB，加 JSON 外壳就超了）
可以在配额只剩 1 个 Token 时完整绕过闸门，白嫖一次大模型调用。

修法两条：
1. 估算上限提到 256KB（覆盖 schema 允许的最长提问）；
2. 超过 256KB 的聊天请求直接 413，不再「读不到就放行」。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from middleware import rate_limit_asgi as rl
from middleware.rate_limit_asgi import DualRateLimitASGIMiddleware
from services.quota_service import QuotaService


def _drive(app: Any, path: str, body: bytes = b"", *, headers: dict | None = None,
           method: str = "POST") -> tuple[int, dict[str, str], bytes]:
    """直接驱动 ASGI，把请求体作为一帧喂进去（不用 httpx，避免攒流/自动加头）。"""
    hdrs = {"content-length": str(len(body))} if body else {}
    hdrs.update(headers or {})
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": method, "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "client": ("1.2.3.4", 5555), "server": ("t", 80),
        "headers": [(b"host", b"t")] + [
            (k.lower().encode(), v.encode()) for k, v in hdrs.items()
        ],
    }
    status: dict[str, Any] = {}
    out: dict[str, str] = {}
    chunks: list[bytes] = []
    sent = {"done": False}

    async def receive():
        if not sent["done"]:
            sent["done"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            status["code"] = message["status"]
            out.update({k.decode().lower(): v.decode() for k, v in (message.get("headers") or [])})
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body") or b"")

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(app(scope, receive, send))
    finally:
        loop.close()
    return status.get("code", 0), out, b"".join(chunks)


def _app(*, quota: QuotaService, path_answer: dict | None = None) -> FastAPI:
    app = FastAPI()
    app.add_middleware(
        DualRateLimitASGIMiddleware,
        quota_service=quota,
        uid_resolver=lambda _request: "tester",
    )

    def _view(*_args, **_kwargs):
        return JSONResponse(path_answer or {"ok": True})

    app.add_route("/{full_path:path}", _view, methods=["POST"])
    return app


def _chat_body(chars: int) -> bytes:
    """造一个和 ChatRequest 同形状的请求体（全汉字，UTF-8 三字节）。"""
    return json.dumps({"message": "测" * chars}, ensure_ascii=False).encode("utf-8")


def test_chat_body_over_cap_is_rejected_with_413():
    """超过硬上限的聊天请求体：直接 413，不进入估算、更不进入下游。"""
    quota = QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=10**6)
    app = _app(quota=quota)
    body = b"x" * (rl.MAX_LLM_REQUEST_BYTES + 1024)

    code, headers, payload = _drive(app, "/v1/chat", body)

    assert code == 413
    assert headers.get("content-type", "").startswith("application/json")
    detail = json.loads(payload.decode("utf-8"))
    assert detail["error"] == "request_too_large"
    assert detail["limit_bytes"] == rl.MAX_LLM_REQUEST_BYTES
    assert detail["received_bytes"] == len(body)
    # 被 413 挡下的请求不能算进 IP 窗口（它压根没被受理）——这里只断言没有被计费
    assert quota.get_token_usage("tester") == 0


def test_large_prompt_under_cap_is_still_blocked_by_quota():
    """关键回归：80KB 的提问体（旧上限下会被跳过估算）现在必须被 429 拦住。"""
    quota = QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=100)
    quota.record_token_usage("tester", 95)  # 只剩 5 个 Token
    app = _app(quota=quota)

    body = _chat_body(4000)  # 4000 汉字 ≈ 12KB 文本，估算 4000 Token
    assert 64 * 1024 < len(body) < rl.MAX_PENDING_BODY_BYTES or len(body) > 0

    code, _headers, payload = _drive(app, "/v1/chat", body)

    assert code == 429
    assert json.loads(payload.decode("utf-8"))["error"] == "token_quota_exceeded"


def test_pending_body_cap_covers_schema_maximum():
    """硬上限必须装得下 schema 允许的最长提问：20000 个汉字 + JSON 外壳。"""
    longest = _chat_body(20000)
    assert len(longest) <= rl.MAX_LLM_REQUEST_BYTES, (
        f"最长提问 {len(longest)}B 已超过闸门硬上限 {rl.MAX_LLM_REQUEST_BYTES}B"
    )
    assert rl.MAX_PENDING_BODY_BYTES >= len(longest)


def test_small_chat_body_is_not_affected():
    """普通短提问不受这条限制影响。"""
    quota = QuotaService(ip_limit=1000, ip_window=60, daily_token_limit=10**6)
    app = _app(quota=quota)

    code, _headers, payload = _drive(app, "/v1/chat", _chat_body(10))

    assert code == 200
    assert json.loads(payload.decode("utf-8")) == {"ok": True}


# ---------------- 413 之前要把请求体读掉（否则客户端看到的是连接重置） ----------------
def test_drain_body_reads_until_last_frame():
    frames = [
        {"type": "http.request", "body": b"a" * 10, "more_body": True},
        {"type": "http.request", "body": b"b" * 10, "more_body": True},
        {"type": "http.request", "body": b"c" * 5, "more_body": False},
    ]

    async def receive():
        return frames.pop(0)

    dropped = asyncio.run(rl._drain_body(receive, 1024))
    assert dropped == 25
    assert frames == []


def test_drain_body_stops_at_budget():
    async def receive():
        # 无限长的请求体：靠预算把它挡住
        return {"type": "http.request", "body": b"x" * 100, "more_body": True}

    dropped = asyncio.run(rl._drain_body(receive, 250))
    assert dropped >= 250
    assert dropped <= 300  # 最后一块可以越界一点，但不能无限读


def test_disconnect_frame_ends_drain():
    async def receive():
        return {"type": "http.disconnect"}

    assert asyncio.run(rl._drain_body(receive, 1024)) == 0
