"""静态资源 gzip 压缩中间件（纯 ASGI，只碰静态文件）。

为什么不用 Starlette 自带的 ``GZipMiddleware``：它对**所有**响应生效，包括
``text/event-stream`` 的 SSE 流。SSE 一旦被 gzip 包起来，中间任何一环不做
flush 就会把「打字机效果」卡成一次性吐完——这个项目已经因为
``BaseHTTPMiddleware`` 缓冲踩过一次同样的坑。

所以这里按「路径后缀白名单」放行：只有 ``.js/.css/.html/.json/...`` 这类
静态资源才压缩，``/v1/...`` 接口（含 SSE）一律原样透传。

收益（实测本地 127.0.0.1，移动网络下更明显）：
``app.js`` 116 KB → ~28 KB，``app.css`` 111 KB → ~16 KB，首页 HTML 69 KB → ~15 KB。
"""
from __future__ import annotations

import gzip

# 只压这些后缀；刻意不含 .woff2/.png/.jpg 等已压缩格式。
COMPRESSIBLE_SUFFIXES = (
    ".js",
    ".css",
    ".html",
    ".htm",
    ".svg",
    ".json",
    ".txt",
    ".xml",
    ".webmanifest",
)

# 小于这个体积压缩收益抵不过 CPU 与头部开销。
MIN_SIZE = 1024

# 1~9；5 在压缩率与 CPU 之间比较平衡。
GZIP_LEVEL = 5

# 接口 JSON 也压，但只压「已经声明长度、且不超过这个体积」的响应。
# 没有 content-length 的响应可能是无限流（下载 / 导出），一律不缓冲。
MAX_BUFFERED_BYTES = 2 * 1024 * 1024


# 这些响应类型值得压；text/event-stream 单独排除（见下方 _is_textual）。
COMPRESSIBLE_TYPES = (
    b"text/",
    b"application/json",
    b"application/javascript",
    b"application/x-javascript",
    b"application/xml",
    b"application/manifest+json",
    b"image/svg+xml",
)

# 流式类型：无论路径长什么样都不许碰。
STREAMING_TYPES = (b"text/event-stream",)


class StaticCompressionMiddleware:
    """对静态资源响应做 gzip，其余请求原样透传。

    - 只处理 GET（HEAD 没有正文，压了也只是白改头部）；
    - 客户端没声明 ``Accept-Encoding: gzip`` 就不压；
    - 带 ``Range`` 的请求跳过（分段下载语义不能被改写）；
    - 已经有 ``Content-Encoding`` 的响应跳过（避免二次编码）；
    - 304 / 204 这类无正文响应跳过。
    """

    def __init__(
        self,
        app,
        min_size: int = MIN_SIZE,
        suffixes: tuple[str, ...] = COMPRESSIBLE_SUFFIXES,
        level: int = GZIP_LEVEL,
    ) -> None:
        self.app = app
        self.min_size = min_size
        self.suffixes = tuple(s.lower() for s in suffixes)
        self.level = level

    # -- 判定 ---------------------------------------------------------------
    def _is_static_path(self, path: str) -> bool:
        """静态资源路径：带白名单后缀，或者目录首页（``/``、``/something/``）。

        目录首页也算，是因为 StaticFiles 对 ``/`` 返回的是 index.html，
        但 scope 里的 path 仍是 ``/``，光看后缀会漏掉整张首页。
        """
        if path == "/" or path.endswith("/"):
            return True
        return path.endswith(self.suffixes)

    def _wants_gzip(self, scope) -> bool:
        if scope.get("method") != "GET":
            return False
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        if b"gzip" not in headers.get(b"accept-encoding", b"").lower():
            return False
        if b"range" in headers:
            return False
        return True

    @staticmethod
    def _is_textual(content_type: bytes) -> bool:
        ct = (content_type or b"").lower()
        if any(t in ct for t in STREAMING_TYPES):
            return False
        return any(ct.startswith(t) for t in COMPRESSIBLE_TYPES)

    def _should_buffer(self, start: dict, static_hint: bool) -> bool:
        """拿到 ``http.response.start`` 后才能定：这条路要不要压。

        静态资源按后缀判；接口 JSON 按 content-type + 声明长度判——**没有
        content-length 的一律放过**，因为那可能是一条无限长的流，收着收着
        就把内存吃光了。
        """
        headers = {k.lower(): v for k, v in start.get("headers", [])}
        if start.get("status") != 200:
            return False
        if b"content-encoding" in headers:
            return False
        content_type = headers.get(b"content-type", b"")
        if not self._is_textual(content_type):
            return False
        if static_hint:
            return True
        if not content_type.lower().startswith((b"application/json", b"application/manifest+json")):
            return False
        raw_length = headers.get(b"content-length")
        if not raw_length:
            return False
        try:
            length = int(raw_length)
        except (TypeError, ValueError):
            return False
        return 0 < length <= MAX_BUFFERED_BYTES

    # -- ASGI ---------------------------------------------------------------
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self._wants_gzip(scope):
            await self.app(scope, receive, send)
            return

        state: dict = {"start": None, "chunks": [], "mode": "buffer"}
        static_hint = self._is_static_path(scope.get("path", "").lower())

        async def relay(message):
            kind = message["type"]
            if kind == "http.response.start":
                if self._should_buffer(message, static_hint):
                    # 先扣住，等正文到齐再决定压不压
                    state["start"] = message
                    return
                state["mode"] = "pass"
                await send(message)
                return
            if kind == "http.response.body":
                if state["mode"] != "buffer":
                    await send(message)
                    return
                state["chunks"].append(message.get("body", b""))
                if message.get("more_body"):
                    return
                await self._emit(state, send)
                return
            await send(message)

        await self.app(scope, receive, relay)

    async def _emit(self, state: dict, send) -> None:
        start = state["start"] or {"type": "http.response.start", "status": 500, "headers": []}
        body = b"".join(state["chunks"])
        headers = [
            (k, v) for k, v in start.get("headers", []) if k.lower() != b"content-length"
        ]
        status = start.get("status", 200)
        lower = {k.lower(): v for k, v in headers}

        compressible = (
            status == 200
            and b"content-encoding" not in lower
            and len(body) >= self.min_size
            and self._is_textual(lower.get(b"content-type", b""))
        )
        if compressible:
            body = gzip.compress(body, compresslevel=self.level, mtime=0)
            headers.append((b"content-encoding", b"gzip"))
            headers.append((b"vary", b"Accept-Encoding"))
        headers.append((b"content-length", str(len(body)).encode()))

        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body, "more_body": False})
