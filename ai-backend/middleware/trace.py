"""全链路 Trace ID 中间件（纯 ASGI，零业务侵入）。

为什么用纯 ASGI 而不是 ``BaseHTTPMiddleware``
------------------------------------------------
网关有 SSE 流式端点（``/v1/chat/stream`` 等）。``BaseHTTPMiddleware`` 会用
内存缓冲重写响应体，容易让流式响应退化、并改变 ``StreamingResponse`` 的
生命周期。这里只在 ``http.response.start`` 上改一次 header，body 帧原样透传。

行为
----
* 每个 HTTP 请求生成 ``uuid4().hex``（32 位十六进制短码）。
* 写入 ``request.state.trace_id``（即 ``scope["state"]["trace_id"]``）。
* 写入响应头 ``X-Trace-ID``，覆盖 2xx / 4xx / 5xx(业务异常) / SSE / 静态资源。
* 绑定 ``ContextVar``，使结构化日志自动带上同一个 trace_id。
* 带 ``Origin`` 的请求追加 ``Access-Control-Expose-Headers``，否则浏览器 JS
  读不到自定义响应头。
* 可选信任入站 ``X-Trace-ID`` / W3C ``traceparent``（默认关闭），用于多跳串联。

挂载方式见文件末尾 ``install_trace_middleware``，或：
``app.add_middleware(TraceIDMiddleware)``

环境变量
--------
* ``TRACE_ID_HEADER``：默认 ``X-Trace-ID``。
* ``TRACE_PROPAGATE_INBOUND``：默认 0；置 1 后复用合规的入站 trace id。
* ``TRACE_LOG_REQUESTS``：默认 1，每个请求输出一条 JSON 访问日志。
"""
from __future__ import annotations

import os
import re
import time
import uuid
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from services.structured_logger import (
    StructuredLogger,
    get_trace_id,
    reset_trace_id,
    set_trace_id,
)

__all__ = [
    "TraceIDMiddleware",
    "install_trace_middleware",
    "new_trace_id",
    "sanitize_trace_id",
    "trace_headers",
    "get_trace_id",
]

TRACE_ID_HEADER = "X-Trace-ID"
#: 只接受 URL/header 安全字符，且限长 —— 防止响应头注入与日志污染
_INBOUND_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def new_trace_id() -> str:
    """UUID4 短码：32 位小写十六进制，无连字符。"""
    return uuid.uuid4().hex


def sanitize_trace_id(value: str | None) -> str | None:
    """校验入站 trace id；非法值返回 None（一律另生成，绝不回显）。"""
    if not value:
        return None
    candidate = value.strip()
    return candidate if _INBOUND_PATTERN.fullmatch(candidate) else None


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


class TraceIDMiddleware:
    """为所有 HTTP 响应注入 X-Trace-ID 的 ASGI 中间件。"""

    def __init__(
        self,
        app: ASGIApp,
        *,
        header_name: str | None = None,
        propagate_inbound: bool | None = None,
        log_requests: bool | None = None,
        logger: StructuredLogger | Any | None = None,
    ) -> None:
        self.app = app
        self.header_name = header_name or os.getenv("TRACE_ID_HEADER", TRACE_ID_HEADER)
        self.propagate_inbound = (
            _env_flag("TRACE_PROPAGATE_INBOUND", False)
            if propagate_inbound is None
            else propagate_inbound
        )
        self.log_requests = (
            _env_flag("TRACE_LOG_REQUESTS", True) if log_requests is None else log_requests
        )
        self.logger = logger or StructuredLogger("observability.trace")

    def _inbound_trace_id(self, headers: Headers) -> str | None:
        if not self.propagate_inbound:
            return None
        candidate = sanitize_trace_id(headers.get(self.header_name, ""))
        if candidate:
            return candidate
        # W3C Trace Context: 00-<32hex trace-id>-<16hex span-id>-<2hex flags>
        parts = headers.get("traceparent", "").strip().split("-")
        if len(parts) >= 2:
            candidate = sanitize_trace_id(parts[1])
            if candidate and len(candidate) == 32:
                return candidate
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # lifespan / websocket 原样透传，只给 HTTP 请求分配 trace id
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        trace_id = self._inbound_trace_id(headers) or new_trace_id()

        state = scope.get("state")
        if not isinstance(state, dict):
            state = {}
            scope["state"] = state
        state["trace_id"] = trace_id

        token = set_trace_id(trace_id)
        started = time.perf_counter()
        status_code = 0
        expose_to_browser = headers.get("origin") is not None

        async def send_with_trace(message: Message) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                message["headers"] = raw_headers
                outgoing = MutableHeaders(raw=raw_headers)
                outgoing[self.header_name] = trace_id
                if expose_to_browser:
                    key = "access-control-expose-headers"
                    current = outgoing.get(key, "")
                    if self.header_name.lower() not in current.lower():
                        outgoing[key] = (
                            f"{current}, {self.header_name}" if current else self.header_name
                        )
                status_code = int(message.get("status", 0))
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace)
        finally:
            if self.log_requests:
                self.logger.info(
                    "request completed",
                    method=scope.get("method", ""),
                    path=scope.get("path", ""),
                    status_code=status_code,
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                )
            # 必须复位：ASGI 服务器复用线程/任务时避免 trace_id 串号
            reset_trace_id(token)


def trace_headers(request: Any, headers: dict[str, str] | None = None) -> dict[str, str]:
    """补齐「未处理异常 500」的 X-Trace-ID。

    Starlette 的 ``ServerErrorMiddleware`` 位于用户中间件**外层**，
    ``@app.exception_handler(Exception)`` 生成的 500 不经过本中间件，
    因此必须在那个处理器里显式调用本函数。已挂中间件且响应由内层产生的
    路径（2xx / 4xx / HTTPException / SSE）无需调用。

    用法（api_gateway.py 的全局异常处理器）::

        return JSONResponse(
            status_code=500,
            content={"detail": "项目有错误，请联系管理员", "error_id": report_id},
            headers=trace_headers(request, {"X-Error-Id": report_id}),
        )
    """
    scope = getattr(request, "scope", None)
    if not isinstance(scope, dict):
        scope = request if isinstance(request, dict) else {}
    state = scope.get("state") or {}
    trace_id = (state.get("trace_id") if isinstance(state, dict) else None) or get_trace_id()
    merged = dict(headers or {})
    if trace_id and trace_id != "-":
        merged[TRACE_ID_HEADER] = trace_id
    return merged


def install_trace_middleware(app: Any, **kwargs: Any) -> Any:
    """一行挂载：``install_trace_middleware(app)``，返回 app 便于链式调用。"""
    app.add_middleware(TraceIDMiddleware, **kwargs)
    return app
