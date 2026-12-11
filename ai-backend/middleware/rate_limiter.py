# ============================================================
#  middleware/rate_limiter.py — 双重限流中间件（防刷 + 控成本）
# ============================================================
"""IP 滑动窗口限流 + 用户每日 Token 配额校验，一个 ``BaseHTTPMiddleware`` 搞定。

分流规则
--------
===========================  ==================  ====================
请求类型                      IP 滑动窗口限流     Token 配额校验
===========================  ==================  ====================
普通 / 静态请求               ✅                  ❌
大模型路由（LLM_PATHS）       ✅                  ✅（事前闸门 + 事后计费）
豁免路径 / OPTIONS 预检       ❌                  ❌
===========================  ==================  ====================

* 超限一律返回 ``429``，带 ``Retry-After`` 与 ``X-RateLimit-*`` / ``X-Quota-*`` 头。
* IP 判定用 **滑动窗口**（见 ``services.quota_service.QuotaService.hit_ip``），
  不是固定窗口，不存在整点交界处的 2 倍突发。
* uid 默认从 ``request.state.uid`` 或 Bearer JWT 惰性解析（``auth.verify_token``）。
  **绝不信任客户端自带的 ``X-User-Id`` 之类请求头**——那等于把配额绕过漏洞写进代码。
  解析不出身份时归入 ``anon:<ip>`` 桶，同样受限，不存在匿名绕过。

Token 计费的接入契约（本模块不改任何 router，由调用方二选一）
------------------------------------------------------------
1. **推荐**：下游在响应上设置 ``X-Total-Tokens: <int>``（或 ``X-Token-Usage``）。
   中间件读取该头计费，**完全不碰响应体**，SSE 流式响应天然安全。
2. 兼容：非流式 ``application/json`` 响应里带 ``usage.total_tokens``
   （或 ``prompt_tokens + completion_tokens``）时自动解析并计费。
3. 也可在业务代码里直接调 ``quota.record_token_usage(uid, tokens)``。

.. warning::
   SSE / ``text/event-stream`` 响应**永不**读取响应体。本项目已有开发者在
   ``middleware/trace.py`` 指出 ``BaseHTTPMiddleware`` 的 body 消费陷阱；
   本实现按用户要求使用 BaseHTTPMiddleware，但把 body 读取严格限制在
   「非流式 JSON 且未携带 Token 用量响应头」这一条窄路径上，并原样重建响应
   （status / headers / media_type / background 全部保留）。

环境变量
--------
``RATE_LIMIT_ENABLED``            总开关，默认 1
``RATE_LIMIT_IP_PER_MINUTE``      单 IP 窗口内上限，默认 60
``RATE_LIMIT_IP_WINDOW_SECONDS``  滑动窗口长度（秒），默认 60
``QUOTA_DAILY_TOKEN_LIMIT``       每 uid 每日 Token 上限，默认 100000
``QUOTA_BACKEND``                 memory（默认）/ redis
``QUOTA_REDIS_URL``               Redis 连接串（含凭据时只放 .env）
``QUOTA_DAY_UTC``                 1 = 按 UTC 换日，默认按本地时区
``RATE_LIMIT_LLM_PATHS``          逗号分隔的大模型路径前缀
``RATE_LIMIT_EXEMPT_PATHS``       逗号分隔的完全豁免路径
``RATE_LIMIT_BYPASS_SUFFIXES``    逗号分隔的静态资源后缀（默认空）
``TRUSTED_PROXY_IPS``             可信反代 CIDR，与 dependencies.py 共用同一变量

接入示例（**不需要修改 main.py 的既有逻辑**，在 app 创建后追加一行）::

    from middleware.rate_limiter import DualRateLimitMiddleware
    app.add_middleware(DualRateLimitMiddleware)          # 全默认：60/分 + 100000/天

    # 或显式注入（测试 / 多进程共享单例时推荐）
    from services.quota_service import QuotaService
    quota = QuotaService.from_env()
    app.add_middleware(
        DualRateLimitMiddleware,
        quota_service=quota,
        llm_paths=("/v1/chat/completions", "/v1/chat", "/v1/chat/stream"),
    )
"""
from __future__ import annotations

import ipaddress
import json
import math
import os
from typing import Any, Callable, Iterable, Optional, Sequence, Tuple

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from services.quota_service import QuotaService

# 需求举例的 OpenAI 兼容端点 + 本项目真实存在的两个对话端点
DEFAULT_LLM_PATHS: Tuple[str, ...] = (
    "/v1/chat/completions",
    "/v1/chat",
    "/v1/chat/stream",
    # 下面这些接口同样直接调大模型（摘要 / 翻译 / 作文 / 讲题 / 知识库问答 / 编程引导）：
    # 事前闸门必须一起管，否则每日配额打满后从这里照样能无限问。
    "/v1/homework/solve",
    "/v1/essay/generate",
    "/v1/python/onboard",
    "/v1/tools/summary",
    "/v1/tools/translate",
    "/v1/knowledge/chat",
)
# 健康检查 / 文档 / 探针：完全豁免（连 IP 槽位都不消耗）
DEFAULT_EXEMPT_PATHS: Tuple[str, ...] = (
    "/health",
    "/healthz",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/favicon.ico",
)
DEFAULT_TOKEN_USAGE_HEADERS: Tuple[str, ...] = (
    "x-total-tokens",
    "x-token-usage",
)

_TRUSTED_NETS_CACHE: dict = {}


# ------------------------------------------------------------------
# 环境变量小工具（与 services/security_headers.py 的风格保持一致）
# ------------------------------------------------------------------
def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    return default


def _env_list(name: str, default: Iterable[str]) -> Tuple[str, ...]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return tuple(default)
    items = [t.strip() for t in raw.split(",") if t.strip()]
    return tuple(items) or tuple(default)


def _normalize_paths(paths: Iterable[str]) -> Tuple[str, ...]:
    out = []
    for raw in paths:
        p = (raw or "").strip()
        if not p:
            continue
        if not p.startswith("/"):
            p = "/" + p
        if len(p) > 1:
            p = p.rstrip("/")
        out.append(p)
    return tuple(dict.fromkeys(out))


# ------------------------------------------------------------------
# 客户端 IP：与 dependencies._client_ip 同一套安全模型，但自包含，
# 保证 middleware/ 不依赖任何核心业务模块。生产可注入网关版本覆盖。
# ------------------------------------------------------------------
def _trusted_networks() -> Tuple[object, ...]:
    raw = os.getenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1")
    cached = _TRUSTED_NETS_CACHE.get(raw)
    if cached is not None:
        return cached
    nets = []
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        try:
            nets.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            continue
    result = tuple(nets)
    _TRUSTED_NETS_CACHE[raw] = result
    return result


def _parse_ip_hop(token: str):
    host = (token or "").strip()
    if not host:
        return None
    if host.startswith("[") and "]" in host:
        host = host[1 : host.index("]")]
    elif host.count(":") == 1:
        host = host.rsplit(":", 1)[0]
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def default_ip_resolver(request: Request) -> str:
    """解析真实客户端 IP。

    只有当 TCP 直连方落在 ``TRUSTED_PROXY_IPS`` 内才采信转发头，否则一律用
    TCP 对端地址——防止伪造 ``X-Forwarded-For`` 绕过 IP 限流。可信代理下先看
    ``cf-connecting-ip``，再从 XFF 链右往左取第一个非可信跳。
    """
    direct = request.client.host if request.client else "unknown"
    try:
        peer = ipaddress.ip_address(direct)
    except ValueError:
        return direct

    nets = _trusted_networks()
    if not any(peer in net for net in nets):
        return direct

    cf = request.headers.get("cf-connecting-ip")
    if cf:
        parsed = _parse_ip_hop(cf.split(",")[0])
        return str(parsed) if parsed is not None else direct

    xff = request.headers.get("x-forwarded-for", "")
    if not xff.strip():
        return direct
    chain = [_parse_ip_hop(t) for t in xff.split(",")]
    if any(hop is None for hop in chain):
        return direct
    for hop in reversed(chain):
        if not any(hop in net for net in nets):
            return str(hop)
    return str(chain[0])


def default_uid_resolver(request: Request) -> Optional[str]:
    """解析业务 uid，失败返回 ``None``（由中间件归入匿名 IP 桶）。

    优先级：``request.state.uid``（上游鉴权已解析） → Bearer JWT 的
    ``uid`` / ``username`` / ``sub``。``auth`` 采用惰性导入，模块加载期
    完全不触碰核心业务模块；导入或验签失败一律降级为匿名，绝不抛错打断请求。
    """
    state_uid = getattr(request.state, "uid", None) or getattr(
        request.state, "user_id", None
    )
    if state_uid:
        return str(state_uid)

    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer "):
        return None
    token = authorization[7:].strip()
    if not token:
        return None
    try:
        from auth import verify_token  # 惰性：避免模块级依赖业务层

        payload = verify_token(token) or {}
    except Exception:
        return None
    for key in ("uid", "username", "sub"):
        value = payload.get(key)
        if value:
            return str(value)
    return None


# ------------------------------------------------------------------
# 响应体 Token 用量提取
# ------------------------------------------------------------------
def _extract_tokens_from_json(body: bytes) -> int:
    """从非流式 JSON 响应里提取本次消耗的 Token 数，取不到返回 0。"""
    if not body or len(body) > 2 * 1024 * 1024:  # 不解析超大响应体
        return 0
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return 0
    if not isinstance(payload, dict):
        return 0

    usage = payload.get("usage")
    if isinstance(usage, dict):
        for key in ("total_tokens", "totalTokens", "total"):
            value = usage.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                return int(value)
        prompt = usage.get("prompt_tokens", 0)
        completion = usage.get("completion_tokens", 0)
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (prompt, completion)):
            total = int(prompt) + int(completion)
            if total > 0:
                return total
    for key in ("total_tokens", "token_usage", "tokens"):
        value = payload.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return int(value)
    return 0


# ------------------------------------------------------------------
# 中间件主体
# ------------------------------------------------------------------
class DualRateLimitMiddleware(BaseHTTPMiddleware):
    """防 DDoS 刷接口（IP 滑动窗口）+ 控大模型成本（uid 每日 Token 配额）。"""

    def __init__(
        self,
        app,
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
        super().__init__(app)
        # 全进程共享一个 QuotaService；多进程部署请换 RedisBackend
        self.quota = quota_service or QuotaService.from_env()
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
            h.strip().lower()
            for h in (token_usage_headers or DEFAULT_TOKEN_USAGE_HEADERS)
            if h.strip()
        )
        self.ip_resolver = ip_resolver or default_ip_resolver
        self.uid_resolver = uid_resolver or default_uid_resolver
        self.enabled = _env_flag("RATE_LIMIT_ENABLED", True) if enabled is None else bool(enabled)
        self.parse_json_usage = bool(parse_json_usage)
        self.add_headers = bool(add_headers)
        self.skip_options = bool(skip_options)
        self.anonymous_prefix = anonymous_prefix or "anon"

    # ---------------- 路径判定 ----------------
    @staticmethod
    def _matches(path: str, prefixes: Sequence[str]) -> bool:
        """精确匹配或子路径匹配；``/v1/chat`` 不会误命中 ``/v1/chatroom``。"""
        normalized = path.rstrip("/") if len(path) > 1 else path
        return any(
            normalized == prefix or normalized.startswith(prefix + "/")
            for prefix in prefixes
        )

    def _is_exempt(self, path: str) -> bool:
        return self._matches(path, self.exempt_paths)

    def _is_llm(self, path: str) -> bool:
        return self._matches(path, self.llm_paths)

    def _has_bypass_suffix(self, path: str) -> bool:
        return bool(self.bypass_suffixes) and path.lower().endswith(self.bypass_suffixes)

    # ---------------- 主流程 ----------------
    async def dispatch(self, request: Request, call_next) -> Response:
        if not self.enabled:
            return await call_next(request)

        path = request.url.path
        if self._is_exempt(path) or self._has_bypass_suffix(path):
            return await call_next(request)
        if self.skip_options and request.method == "OPTIONS":
            return await call_next(request)

        # ① IP 滑动窗口：所有非豁免请求都过，普通/静态请求到此为止
        ip = self._safe_resolve_ip(request)
        hit = self.quota.hit_ip(ip)
        if not hit.allowed:
            return self._reject(
                "rate_limit_exceeded",
                "请求过于频繁，请稍后重试",
                retry_after=hit.retry_after,
                hit=hit,
            )

        # ② 仅大模型路由追加 Token 配额校验
        is_llm = self._is_llm(path)
        uid: Optional[str] = None
        status = None
        if is_llm:
            uid = self._safe_resolve_uid(request) or f"{self.anonymous_prefix}:{ip}"
            status = self.quota.check_token_quota(
                uid, pending=self._estimated_tokens(request)
            )
            if not status.allowed:
                return self._reject(
                    "token_quota_exceeded",
                    "今日大模型 Token 配额已用尽，请明日再试",
                    retry_after=max(1.0, status.reset_at - self.quota.now()),
                    hit=hit,
                    status=status,
                )

        response = await call_next(request)

        # ③ 事后计费：响应头优先（流式安全），非流式 JSON 兜底
        if is_llm and uid is not None:
            tokens = self._tokens_from_headers(response)
            if tokens <= 0 and self.parse_json_usage and self._is_json_response(response):
                response, body = await self._buffer_response(response)
                tokens = _extract_tokens_from_json(body)
            if tokens > 0:
                self.quota.record_token_usage(uid, tokens)
                if self.add_headers:
                    response.headers["X-Token-Usage-Recorded"] = str(tokens)

        if self.add_headers:
            self._apply_headers(response, hit, status)
        return response

    # ---------------- 辅助 ----------------
    def _safe_resolve_ip(self, request: Request) -> str:
        try:
            return self.ip_resolver(request) or "unknown"
        except Exception:
            # 解析失败也要限流，绝不能因为异常就放开
            return request.client.host if request.client else "unknown"

    def _safe_resolve_uid(self, request: Request) -> Optional[str]:
        try:
            return self.uid_resolver(request)
        except Exception:
            return None

    def _estimated_tokens(self, request: Request) -> int:
        raw = request.headers.get("x-estimated-tokens", "")
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return 0
        return max(0, min(value, self.quota.daily_token_limit))

    def _tokens_from_headers(self, response: Response) -> int:
        for name in self.token_usage_headers:
            raw = response.headers.get(name)
            if raw is None:
                continue
            try:
                value = int(raw.strip())
            except (TypeError, ValueError, AttributeError):
                continue
            if value > 0:
                return value
        return 0

    @staticmethod
    def _is_json_response(response: Response) -> bool:
        content_type = response.headers.get("content-type", "").lower()
        if "text/event-stream" in content_type:
            return False
        return content_type.startswith("application/json") or content_type.endswith("+json")

    @staticmethod
    async def _buffer_response(response: Response) -> Tuple[Response, bytes]:
        """读取并原样重建非流式响应，供 usage 解析；SSE 永不走这里。"""
        chunks = []
        async for chunk in response.body_iterator:
            chunks.append(chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8"))
        body = b"".join(chunks)
        rebuilt = Response(
            content=body,
            status_code=response.status_code,
            headers=dict(response.headers),
            media_type=response.media_type,
            background=getattr(response, "background", None),
        )
        return rebuilt, body

    def _apply_headers(self, response: Response, hit, status) -> None:
        response.headers["X-RateLimit-Limit"] = str(hit.limit)
        response.headers["X-RateLimit-Remaining"] = str(hit.remaining)
        response.headers["X-RateLimit-Reset"] = str(int(hit.reset_at))
        if status is not None:
            response.headers["X-Quota-Limit"] = str(status.limit)
            response.headers["X-Quota-Used"] = str(status.used)
            response.headers["X-Quota-Reset"] = str(int(status.reset_at))

    def _reject(self, error: str, detail: str, *, retry_after: float, hit, status=None) -> JSONResponse:
        retry = max(1, math.ceil(retry_after))
        scope = "token" if status is not None else "ip"
        content: dict = {
            "detail": detail,
            "error": error,
            "scope": scope,
            "retry_after": retry,
        }
        if status is None:
            content.update({"limit": hit.limit, "remaining": 0})
        else:
            content.update(
                {
                    "limit": status.limit,
                    "used": status.used,
                    "remaining": status.remaining,
                    "reset_at": int(status.reset_at),
                }
            )
        response = JSONResponse(
            status_code=429,
            content=content,
            headers={"Retry-After": str(retry)},
        )
        if self.add_headers:
            self._apply_headers(response, hit, status)
        return response


def install_rate_limiter(app: Any, **kwargs: Any) -> Any:
    """一行挂载（与 ``install_trace_middleware`` / ``install_input_security`` 同风格）。

    ``app.add_middleware(DualRateLimitMiddleware)`` 的等价快捷方式，返回 app 便于链式调用。
    """
    app.add_middleware(DualRateLimitMiddleware, **kwargs)
    return app


__all__ = [
    "DualRateLimitMiddleware",
    "install_rate_limiter",
    "default_ip_resolver",
    "default_uid_resolver",
    "DEFAULT_LLM_PATHS",
    "DEFAULT_EXEMPT_PATHS",
]
