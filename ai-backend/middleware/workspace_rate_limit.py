"""工作区运行接口的路径级频率限制中间件（防疯狂提交 / DDoS）。

只拦 ``/api/workspace/run`` 与 ``/v1/workspace/run``，其余路由零影响；
按 Bearer token 指纹或客户端 IP 分桶，超限直接 429 + Retry-After。
"""
from __future__ import annotations

from starlette.responses import JSONResponse

from services.workspace_sandbox import (
    WorkspaceRateLimiter,
    default_run_limiter,
    identity_from_token,
)

_GUARDED_PATHS = frozenset({"/api/workspace/run", "/v1/workspace/run"})


def identity_from_scope(scope: dict) -> str:
    """优先按 token 指纹分桶；无凭证时回落到客户端 IP。"""
    headers = dict(scope.get("headers") or [])
    raw = headers.get(b"authorization", b"")
    auth = raw.decode("latin-1", "ignore") if isinstance(raw, bytes) else str(raw)
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else auth.strip()
    if token:
        return identity_from_token(token)
    client = scope.get("client") or ("unknown", 0)
    return f"ip:{client[0]}"


class WorkspaceRateLimitMiddleware:
    """纯 ASGI 中间件（不用 BaseHTTPMiddleware，避免流式响应被缓冲）。"""

    def __init__(self, app, *, limit=None, window_seconds=None, limiter=None):
        self.app = app
        if limiter is not None:
            self.limiter = limiter
        elif limit is not None:
            self.limiter = WorkspaceRateLimiter(
                limit=limit, window_seconds=window_seconds or 60
            )
        else:
            self.limiter = default_run_limiter()

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("path") not in _GUARDED_PATHS:
            await self.app(scope, receive, send)
            return

        allowed, retry_after = self.limiter.check(identity_from_scope(scope))
        if not allowed:
            response = JSONResponse(
                status_code=429,
                content={"ok": False, "detail": "工作区运行请求过于频繁，请稍后再试"},
                headers={"Retry-After": str(max(1, int(retry_after) + 1))},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
