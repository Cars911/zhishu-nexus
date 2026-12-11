"""静态资源缓存头（纯 ASGI，只碰静态文件）。

现状：`StaticFiles` 只发 `etag` / `last-modified`，没有 `Cache-Control`，
浏览器于是各自「猜」缓存时长（启发式缓存），结果两头都不讨好：
重复访问没有确定性收益，发版后又可能读到旧 HTML。

这里的策略很朴素，按「改一次就不用再改」的程度分三档：

* ``/vendor/``（带 ``?v=`` 版本号的第三方库）→ 30 天 + immutable
* 带 ``?v=`` / ``?version=`` 的静态资源 → 1 年 + immutable（版本号变了 URL 就变）
* 其余静态资源（``.js/.css/.svg/...``）→ 5 分钟，够压掉首屏的重复请求，
  又不至于让发版后刷新拿到旧文件
* HTML（含 ``/``）→ ``no-cache``，每次都要回源校验（有 etag，命中就 304）

非静态路径（``/v1/...``、SSE）一律不加头，避免影响接口与流式响应。
"""
from __future__ import annotations

from .compression import COMPRESSIBLE_SUFFIXES

VENDOR_PREFIX = "/vendor/"
IMMUTABLE_CACHE = "public, max-age=2592000, immutable"
VERSIONED_CACHE = "public, max-age=31536000, immutable"
STATIC_CACHE = "public, max-age=300"
HTML_CACHE = "no-cache"

_HTML_SUFFIXES = (".html", ".htm")
_VERSION_KEYS = {"v", "ver", "version"}


def _has_version(query: str) -> bool:
    """``?v=21`` / ``?version=...`` 代表内容已按版本号冻结，可长期缓存。"""
    for part in (query or "").split("&"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        if key.lower() in _VERSION_KEYS and value:
            return True
    return False

# 图片不在 gzip 名单里（压了也没用），但同样需要 Cache-Control：
# 否则浏览器每次进页面都会重新拉一遍 favicon / logo（实测 /favicon.ico 无头时会重发）。
_IMAGE_SUFFIXES = (".ico", ".png", ".webp", ".jpg", ".jpeg", ".gif", ".avif")


def _cache_policy(path: str, query: str = "") -> str | None:
    """返回该路径应有的 Cache-Control 值；不该管的路径返回 None。"""
    if not path:
        return None
    lower = path.lower()
    if lower == "/" or lower.endswith("/"):
        return HTML_CACHE
    cached = lower.endswith(COMPRESSIBLE_SUFFIXES) or lower.endswith(_IMAGE_SUFFIXES)
    if not cached:
        return None
    if lower.endswith(_HTML_SUFFIXES):
        return HTML_CACHE
    if lower.startswith(VENDOR_PREFIX):
        return IMMUTABLE_CACHE
    if _has_version(query):
        return VERSIONED_CACHE
    return STATIC_CACHE


class StaticCacheMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return

        policy = _cache_policy(scope.get("path", ""), scope.get("query_string", b"").decode("latin-1", "ignore"))
        if policy is None:
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status = message.get("status", 200)
                headers = list(message.get("headers", []))
                if status == 200 and not any(k.lower() == b"cache-control" for k, _ in headers):
                    headers.append((b"cache-control", policy.encode("latin-1")))
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)
