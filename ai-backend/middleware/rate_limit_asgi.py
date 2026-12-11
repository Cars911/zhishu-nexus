"""纯 ASGI 版限流：真正挂上线的那一份。

**真问题不是「BaseHTTPMiddleware 会缓冲 SSE」**——那是测试假象：
``httpx.ASGITransport`` 自己就会把流攒成一坨（不加任何中间件也是 1.065s 一次性到齐）。
直接驱动 ASGI、给每个 ``http.response.body`` 打时间戳后，无中间件 / BaseHTTPMiddleware /
纯 ASGI 三者的散度都是 ~1.04s，流式都在。教训：**别用 ASGITransport 判断流式**。

真正的问题是这套配置**从来没被注册进** ``api_gateway``：``DualRateLimitMiddleware`` 只在自己
的 docstring 和单测里出现过，于是「IP 60 次/分 + 每日 Token 配额」在生产里形同虚设，
任何脚本都能无成本刷大模型接口——这也是 ``RATE_LIMIT_*`` 环境变量改了却没反应的根因。

这里用纯 ASGI 重写同一套策略（IP 滑窗 + LLM 路由 Token 配额），复用
``services.quota_service`` 的计数后端，行为与测试过的老实现保持一致：

* 豁免路径（/health、/openapi.json…）与静态后缀直接放行，不占 IP 槽位；
* 非 LLM 路由只做 IP 限流；
* LLM 路由叠加 uid 每日配额，事前按**请求体估算**（有 content-length 才读，64KB 上限、50ms 超时）
  与 ``x-estimated-tokens`` 取大者做闸门，事后按响应头 / 上游 usage 计费；
* 拒绝时返回 429 + ``Retry-After``，响应体仍是 JSON（前端能解析）；
* 校验通过的响应补 ``X-RateLimit-*`` / ``X-Quota-*`` 头。

选纯 ASGI 而不是直接挂老版本，是为了少一层 ``BaseHTTPMiddleware`` 的包装开销，
也避开它对客户端断开、后台任务的已知怪癖；不缓冲 body 的约束同样保留：
只有「非 SSE 的 JSON 响应」才会顺带拷贝分片解析 usage，且 2MB 封顶。
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import threading
from typing import Any, Callable, Iterable, Optional, Sequence, Tuple

from starlette.requests import Request

from middleware.rate_limiter import (
    DEFAULT_EXEMPT_PATHS,
    DEFAULT_LLM_PATHS,
    DEFAULT_TOKEN_USAGE_HEADERS,
    _env_flag,
    _env_list,
    _extract_tokens_from_json,
    _normalize_paths,
    default_ip_resolver,
    default_uid_resolver,
)
from services.quota_service import QuotaService

MAX_USAGE_BUFFER_BYTES = 2 * 1024 * 1024
# 事前估算要读请求体，设个上限：大上传不参与估算，避免为了限流反而吃掉内存。
# 256KB 覆盖 schema 允许的最长提问（message 上限 20000 字符，中文 UTF-8 约 60KB）
# 再留一倍余量；超过这个长度的请求体对聊天接口本身就不合法，见 MAX_LLM_REQUEST_BYTES。
MAX_PENDING_BODY_BYTES = 256 * 1024
# 聊天接口的硬上限：超过就不再往下走。
# 以前超过 MAX_PENDING_BODY_BYTES 的请求体会被直接跳过估算，pending 归零 →
# 一个 200KB 的提问可以绕过每日 Token 闸门白嫖一次大模型调用。
MAX_LLM_REQUEST_BYTES = MAX_PENDING_BODY_BYTES
# 读请求体只为估算，读不到就放弃：不能让限流层自己成为卡死点。
PEEK_BODY_TIMEOUT_SECONDS = 0.05
# 回 413 之前先把请求体读完丢掉：服务端如果没读完就关连接，客户端往往看到的是
# 「连接被重置」而不是那句「请求体过大」——实测 300KB 的提问体在本地就是
# ConnectionResetError。2MB 以内的超限请求体流式丢弃（不攒内存），更离谱的直接断。
DRAIN_BEFORE_413_BYTES = 2 * 1024 * 1024
DRAIN_BODY_TIMEOUT_SECONDS = 2.0
async def _drain_body(receive: Callable, budget_bytes: int) -> int:
    """把还在路上的请求体读掉丢弃，返回丢弃的字节数。

    只用来让客户端能读到 413 响应，不做任何缓存；调用方自己决定预算上限。
    """
    dropped = 0
    while dropped < budget_bytes:
        message = await receive()
        if not isinstance(message, dict) or message.get("type") != "http.request":
            break
        chunk = message.get("body", b"") or b""
        dropped += len(chunk)
        if not message.get("more_body", False):
            break
    return dropped


def _replay_receive(body: bytes, receive: Callable) -> Callable:
    """把已经读掉的请求体重新喂给下游：先吐一个合成帧，再转发原始 receive。"""
    sent = {"done": False}

    async def _receive() -> dict:
        if not sent["done"]:
            sent["done"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return _receive


_CJK_CHAR = __import__("re").compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")


def estimate_text_tokens(text: str) -> int:
    """与 ``routers.chat.estimate_tokens`` 同一套口径（汉字 1 字 1 个、其余 4 字符 1 个）。"""
    if not text:
        return 0
    cjk = len(_CJK_CHAR.findall(text))
    return max(0, int(round(cjk + max(0, len(text) - cjk) / 4.0)))


def estimate_request_tokens(body: bytes) -> int:
    """从 JSON 请求体里挑出最可能代表「这一问有多长」的字段。"""
    if not body:
        return 0
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return 0
    if not isinstance(payload, dict):
        return 0
    total = 0
    for key in ("message", "prompt", "content", "question", "text"):
        value = payload.get(key)
        if isinstance(value, str):
            total += estimate_text_tokens(value)
    messages = payload.get("messages")
    if isinstance(messages, list):
        for item in messages:
            if isinstance(item, dict) and isinstance(item.get("content"), str):
                total += estimate_text_tokens(item["content"])
    return total

Scope = dict

# ------------------------------------------------------------------
# 进程级单例：中间件按响应头计费，业务侧（routers/chat.py）在流结束时
# 自己计费。两边必须是**同一个** QuotaService 实例，否则内存后端下各记
# 各的；SQLite 后端虽然共享文件，但共用实例还能省掉重复连接与重复解析
# 环境变量。
# ------------------------------------------------------------------
_shared_quota: Optional[QuotaService] = None
_shared_quota_lock = threading.Lock()


def shared_quota_service() -> QuotaService:
    """返回全进程共用的配额服务（首次调用时按环境变量构造）。"""
    global _shared_quota
    if _shared_quota is None:
        with _shared_quota_lock:
            if _shared_quota is None:
                _shared_quota = QuotaService.from_env()
    return _shared_quota


def set_shared_quota_service(service: Optional[QuotaService]) -> None:
    """测试/运维用：替换或清空共享实例（传 None 表示下次重新按环境变量构造）。"""
    global _shared_quota
    with _shared_quota_lock:
        _shared_quota = service


class DualRateLimitASGIMiddleware:
    """IP 滑动窗口 + LLM Token 配额，纯 ASGI，SSE 友好。"""

    def __init__(
        self,
        app: Any,
        *,
        quota_service: Optional[QuotaService] = None,
        llm_paths: Optional[Sequence[str]] = None,
        exempt_paths: Optional[Sequence[str]] = None,
        ip_resolver: Optional[Callable[[Request], str]] = None,
        uid_resolver: Optional[Callable[[Request], Optional[str]]] = None,
        enabled: Optional[bool] = None,
        token_usage_headers: Optional[Sequence[str]] = None,
        parse_json_usage: bool = True,
        add_headers: bool = True,
        bypass_suffixes: Optional[Sequence[str]] = None,
        skip_options: bool = True,
        anonymous_prefix: str = "anon",
    ) -> None:
        self.app = app
        self.quota = quota_service or shared_quota_service()
        self.llm_paths = _normalize_paths(
            llm_paths if llm_paths is not None
            else _env_list("RATE_LIMIT_LLM_PATHS", DEFAULT_LLM_PATHS)
        )
        self.exempt_paths = _normalize_paths(
            exempt_paths if exempt_paths is not None
            else _env_list("RATE_LIMIT_EXEMPT_PATHS", DEFAULT_EXEMPT_PATHS)
        )
        self.bypass_suffixes = tuple(
            s.strip().lower()
            for s in (bypass_suffixes if bypass_suffixes is not None
                      else _env_list("RATE_LIMIT_BYPASS_SUFFIXES", ()))
            if s.strip()
        )
        self.token_usage_headers = tuple(
            h.strip().lower() for h in (token_usage_headers or DEFAULT_TOKEN_USAGE_HEADERS) if h.strip()
        )
        self.ip_resolver = ip_resolver or default_ip_resolver
        self.uid_resolver = uid_resolver or default_uid_resolver
        self.enabled = _env_flag("RATE_LIMIT_ENABLED", True) if enabled is None else bool(enabled)
        self.parse_json_usage = bool(parse_json_usage)
        self.add_headers = bool(add_headers)
        self.skip_options = bool(skip_options)
        self.anonymous_prefix = anonymous_prefix or "anon"
        # 免费聊天通道的当前并发数：只用于给前端一个“人多拥挤”的提示，
        # 不参与计费，也不会误伤 BYOK 请求。进程内统计对单进程 uvicorn
        # 足够；多 worker 部署时每个 worker 各自看到自己那一份。
        self._free_active = 0
        self._free_active_lock = threading.Lock()
        try:
            self._free_busy_threshold = max(
                1, int(os.getenv("FREE_CHANNEL_BUSY_CONCURRENCY", "8"))
            )
        except (TypeError, ValueError):
            self._free_busy_threshold = 8

    # ---------------- 路径判定（与老实现同语义） ----------------
    @staticmethod
    def _matches(path: str, prefixes: Sequence[str]) -> bool:
        normalized = path.rstrip("/") if len(path) > 1 else path
        return any(
            normalized == prefix or normalized.startswith(prefix + "/") for prefix in prefixes
        )

    def _is_exempt(self, path: str) -> bool:
        return self._matches(path, self.exempt_paths)

    def _is_llm(self, path: str) -> bool:
        return self._matches(path, self.llm_paths)

    def _has_bypass_suffix(self, path: str) -> bool:
        return bool(self.bypass_suffixes) and path.lower().endswith(self.bypass_suffixes)

    def _enter_free_channel(self) -> None:
        with self._free_active_lock:
            self._free_active += 1

    def _leave_free_channel(self) -> None:
        with self._free_active_lock:
            if self._free_active > 0:
                self._free_active -= 1

    def free_channel_state(self) -> tuple[int, int, bool]:
        """(当前免费聊天并发, 阈值, 是否拥挤)，供响应头和测试使用。"""
        with self._free_active_lock:
            active = self._free_active
        return active, self._free_busy_threshold, active >= self._free_busy_threshold

    # ---------------- ASGI 入口 ----------------
    async def __call__(self, scope: Scope, receive: Callable, send: Callable) -> None:
        if scope.get("type") != "http" or not self.enabled:
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or "/"
        method = (scope.get("method") or "GET").upper()
        if self._is_exempt(path) or self._has_bypass_suffix(path):
            await self.app(scope, receive, send)
            return
        if self.skip_options and method == "OPTIONS":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        ip = self._resolve_ip(request)
        hit = self.quota.hit_ip(ip)
        if not hit.allowed:
            await self._reject(
                send,
                "rate_limit_exceeded",
                "请求过于频繁，请稍后重试",
                retry_after=hit.retry_after,
                hit=hit,
            )
            return

        is_llm = self._is_llm(path)
        # 只有聊天接口的 X-User-Api-Key 才是 BYOK；讲题/作文等接口即使
        # 带同名头也不能借此绕开平台配额（它们不会把 Key 透传给上游）。
        is_byok = bool(
            is_llm
            and self._matches(path, ("/v1/chat",))
            and (request.headers.get("x-user-api-key") or "").strip()
        )
        uid: Optional[str] = None
        status = None
        body = b""
        counted_free = False
        if is_llm:
            length = self._content_length(request)
            if length > MAX_LLM_REQUEST_BYTES:
                if length <= DRAIN_BEFORE_413_BYTES:
                    try:
                        await asyncio.wait_for(
                            _drain_body(receive, DRAIN_BEFORE_413_BYTES),
                            timeout=DRAIN_BODY_TIMEOUT_SECONDS,
                        )
                    except Exception:  # 排空失败不影响「已经决定要拒绝」这件事
                        pass
                await self._reject_too_large(send, length)
                return
            if not is_byok:
                body = await self._peek_body(request)
                if body:
                    receive = _replay_receive(body, receive)
                uid = self._resolve_uid(request) or f"{self.anonymous_prefix}:{ip}"
                status = self.quota.check_token_quota(uid, pending=self._pending_tokens(request, body))
                if not status.allowed:
                    await self._reject(
                        send,
                        "token_quota_exceeded",
                        "今日大模型 Token 配额已用尽，请明日再试",
                        retry_after=max(1.0, status.reset_at - self.quota.now()),
                        hit=hit,
                        status=status,
                    )
                    return
                self._enter_free_channel()
                counted_free = True

        usage = _UsageCollector() if (is_llm and uid is not None) else None
        tracker = self

        async def send_wrapper(message: dict) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                if usage is not None:
                    usage.read_start_headers(headers)
                if tracker.add_headers:
                    headers = tracker._stamped_headers(headers, hit, status)
                message = {**message, "headers": headers}
            elif message["type"] == "http.response.body" and usage is not None:
                usage.feed(message.get("body", b""), message.get("more_body", False))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            if counted_free:
                self._leave_free_channel()

        if usage is not None:
            tokens = usage.tokens
            if tokens <= 0 and self.parse_json_usage:
                tokens = _extract_tokens_from_json(usage.json_body())
            if tokens > 0:
                self.quota.record_token_usage(uid, tokens)

    # ---------------- 辅助 ----------------
    @staticmethod
    def _content_length(request: Request) -> int:
        try:
            return int(request.headers.get("content-length") or 0)
        except (TypeError, ValueError):
            return 0

    async def _reject_too_large(self, send: Callable, length: int) -> None:
        """聊天请求体过大：先拒，不要交给下游解析/调用。"""
        payload = {
            "detail": "请求体过大",
            "error": "request_too_large",
            "limit_bytes": MAX_LLM_REQUEST_BYTES,
            "received_bytes": length,
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def _peek_body(self, request: Request) -> bytes:
        """读一眼请求体用于估算。

        只在「有 content-length 且不大」时读：没有长度说明是 chunked 上传，
        读下去可能等不到头（也可能是一直流），不值得为了估算冒这个险。
        读的时候再套一层超时，绝不让限流层自己变成卡死点。
        """
        try:
            length = int(request.headers.get("content-length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length <= 0 or length > MAX_PENDING_BODY_BYTES:
            return b""
        try:
            return await asyncio.wait_for(request.body(), timeout=PEEK_BODY_TIMEOUT_SECONDS)
        except Exception:  # noqa: BLE001 - 超时/断开都按「没有请求体」处理
            return b""

    def _pending_tokens(self, request: Request, body: bytes) -> int:
        """事前要预留的 Token：客户端自报（老字段）与本地估算取大者。"""
        declared = self._estimated_tokens(request)
        try:
            estimated = estimate_request_tokens(body)
        except Exception:  # noqa: BLE001 - 估算失败绝不能挡住请求
            estimated = 0
        pending = max(declared, estimated)
        return max(0, min(pending, self.quota.daily_token_limit))

    def _resolve_ip(self, request: Request) -> str:
        try:
            return self.ip_resolver(request) or "unknown"
        except Exception:  # noqa: BLE001 - 解析失败也要限流，绝不放行
            client = request.scope.get("client")
            return client[0] if client else "unknown"

    def _resolve_uid(self, request: Request) -> Optional[str]:
        try:
            return self.uid_resolver(request)
        except Exception:  # noqa: BLE001
            return None

    def _estimated_tokens(self, request: Request) -> int:
        raw = request.headers.get("x-estimated-tokens", "")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return 0
        return max(0, min(value, self.quota.daily_token_limit))

    def _stamped_headers(
        self, headers: list[tuple[bytes, bytes]], hit, status
    ) -> list[tuple[bytes, bytes]]:
        stamped = [
            h for h in headers
            if not h[0].lower().startswith(b"x-ratelimit-")
            and not h[0].lower().startswith(b"x-free-channel-")
        ]
        if status is not None:
            stamped = [h for h in stamped if not h[0].lower().startswith(b"x-quota-")]
        stamped.extend(
            [
                (b"x-ratelimit-limit", str(hit.limit).encode()),
                (b"x-ratelimit-remaining", str(hit.remaining).encode()),
                (b"x-ratelimit-reset", str(int(hit.reset_at)).encode()),
            ]
        )
        if status is not None:
            stamped.extend(
                [
                    (b"x-quota-limit", str(status.limit).encode()),
                    (b"x-quota-used", str(status.used).encode()),
                    (b"x-quota-reset", str(int(status.reset_at)).encode()),
                ]
            )
        active, threshold, busy = self.free_channel_state()
        stamped.extend(
            [
                (b"x-free-channel-active", str(active).encode()),
                (b"x-free-channel-threshold", str(threshold).encode()),
                (b"x-free-channel-busy", b"1" if busy else b"0"),
            ]
        )
        return stamped

    async def _reject(
        self,
        send: Callable,
        error: str,
        detail: str,
        *,
        retry_after: float,
        hit,
        status=None,
    ) -> None:
        retry = max(1, math.ceil(retry_after))
        payload: dict = {
            "detail": detail,
            "error": error,
            "scope": "token" if status is not None else "ip",
            "retry_after": retry,
        }
        if status is None:
            payload.update({"limit": hit.limit, "remaining": 0})
        else:
            payload.update(
                {
                    "limit": status.limit,
                    "used": status.used,
                    "remaining": status.remaining,
                    "reset_at": int(status.reset_at),
                }
            )
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers: list[tuple[bytes, bytes]] = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"retry-after", str(retry).encode()),
        ]
        if self.add_headers:
            headers = self._stamped_headers(headers, hit, status)
        await send({"type": "http.response.start", "status": 429, "headers": headers})
        await send({"type": "http.response.body", "body": body, "more_body": False})


class _UsageCollector:
    """按响应头优先、JSON body 兜底的顺序反推本次消耗的 Token。"""

    def __init__(self) -> None:
        self.tokens = 0
        self.content_type = ""
        self._chunks: list[bytes] = []
        self._collected = 0
        self._overflow = False

    def read_start_headers(self, headers: list[tuple[bytes, bytes]]) -> None:
        for name, value in headers:
            key = name.decode("latin-1").lower()
            if key == "content-type":
                self.content_type = value.decode("latin-1").lower()
            elif key in DEFAULT_TOKEN_USAGE_HEADERS:
                try:
                    parsed = int(value.decode("latin-1").strip())
                except (TypeError, ValueError):
                    continue
                if parsed > self.tokens:
                    self.tokens = parsed

    def feed(self, chunk: bytes, more_body: bool) -> None:
        if self.tokens > 0 or self._overflow or not chunk:
            return
        if "text/event-stream" in self.content_type:
            self._overflow = True
            return
        if not ("application/json" in self.content_type or self.content_type.endswith("+json")):
            self._overflow = True
            return
        self._collected += len(chunk)
        if self._collected > MAX_USAGE_BUFFER_BYTES:
            self._overflow = True
            self._chunks = []
            return
        self._chunks.append(chunk)

    def json_body(self) -> bytes:
        return b"".join(self._chunks)


def install_rate_limiter(app: Any, **kwargs: Any) -> Any:
    """与 ``install_trace_middleware`` 同风格的一行挂载。"""
    app.add_middleware(DualRateLimitASGIMiddleware, **kwargs)
    return app


__all__ = ["DualRateLimitASGIMiddleware", "install_rate_limiter", "MAX_USAGE_BUFFER_BYTES"]
