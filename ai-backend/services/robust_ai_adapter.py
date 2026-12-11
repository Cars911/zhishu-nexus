"""多线路 AI 流式适配器：主线路（美团 LongCat）→ 备用（DeepSeek）。

两家都兼容 OpenAI ``/chat/completions`` 协议，差异只在 base_url / model / key。

故障转移的三条硬约束
--------------------
1. **零输出才可切换**：只有在尚未产出「第一个有效 token」之前，才允许重试或
   切换线路。一旦向前端 yield 过内容，再出错只能发 ``error`` 事件，否则前端
   会看到两条线路的内容拼接在一起。
2. **重试不跨输出**：``tenacity`` 只包住「拿到第一个有效 token」之前的动作，
   已输出的流不参与重试，避免重复吐字。
3. **切换要告知用户**：切到备用线路前注入
   ``{"type": "system_notice", "content": "主线路拥堵，已自动为您切换备用线路"}``。

事件协议（与主站 SSE 对齐）
--------------------------
* ``{"type": "thinking", "content": str}``    reasoning_content 增量
* ``{"type": "content", "content": str}``     正文增量
* ``{"type": "tool_call", "index": int, "id": str, "name": str, "arguments": str}``
* ``{"type": "system_notice", "content": str}`` / ``{"type": "error", "message": str}``
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Mapping, Sequence

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from upstream_transport import httpx_transport_kwargs

logger = logging.getLogger(__name__)

#: 触发「重试 / 切换」的 HTTP 状态码
FAILOVER_STATUS = frozenset({429, 500, 502, 503, 504})

SYSTEM_NOTICE_TEXT = "主线路拥堵，已自动为您切换备用线路"

DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=120.0, write=30.0, pool=5.0)


@dataclass(frozen=True)
class ProviderConfig:
    """单条线路的连接信息。"""

    name: str
    url: str
    api_key: str = ""
    model: str = ""
    extra_headers: Mapping[str, str] = field(default_factory=dict)

    @property
    def configured(self) -> bool:
        """url / api_key / model 齐全才算可用；缺任意一项视为未启用。"""
        return bool(self.url and self.api_key and self.model)


class ProviderError(Exception):
    """线路在「零输出」阶段失败 —— 可安全重试或切换。"""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(f"[{provider}] {message}")
        self.provider = provider
        self.message = message
        self.status = status
        self.retryable = retryable


class StreamInterrupted(Exception):
    """线路在「已输出」之后失败 —— 禁止切换，只能告知中断。"""

    def __init__(self, provider: str, message: str) -> None:
        super().__init__(f"[{provider}] {message}")
        self.provider = provider
        self.message = message


class _EmptyStream(Exception):
    """上游正常结束但没有任何有效内容。"""


class _StatusError(Exception):
    """上游返回 4xx/5xx；retryable 由状态码决定。"""

    def __init__(self, provider: str, status: int, body: str = "") -> None:
        super().__init__(f"[{provider}] HTTP {status}: {body[:200]}")
        self.provider = provider
        self.status = status
        self.body = body
        self.retryable = status in FAILOVER_STATUS


_DONE = object()


def _should_retry(exc: BaseException) -> bool:
    """tenacity 的重试判定：仅超时 / 连接错误 / 可重试状态码。"""
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError)):
        return True
    return isinstance(exc, _StatusError) and exc.retryable


def _is_effective(delta: Mapping[str, Any]) -> bool:
    """是否算「有效 token」：角色帧、空 delta、finish 帧都不算。"""
    return delta.get("type") in {"thinking", "content", "tool_call"}


def _parse_sse_line(line: str):
    """把一行 SSE 解析成增量事件列表；``[DONE]`` 返回哨兵，忽略注释/坏帧。"""
    text = line.strip()
    if not text or not text.startswith("data:"):
        return None
    payload = text[5:].strip()
    if payload == "[DONE]":
        return _DONE
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return None
    choices = data.get("choices") or []
    if not choices:
        return None
    delta = choices[0].get("delta") or {}

    events: list[dict] = []
    reasoning = delta.get("reasoning_content")
    if reasoning:
        events.append({"type": "thinking", "content": reasoning})
    content = delta.get("content")
    if content:
        events.append({"type": "content", "content": content})
    for fragment in delta.get("tool_calls") or []:
        function = fragment.get("function") or {}
        events.append({
            "type": "tool_call",
            "index": fragment.get("index") if isinstance(fragment.get("index"), int) else 0,
            "id": fragment.get("id") or "",
            "name": function.get("name") or "",
            "arguments": function.get("arguments") or "",
        })
    return events or None


async def _take_until_effective(agen):
    """从流里取出「首个有效 delta 之前的全部帧 + 仍然存活的迭代器」。

    这是故障转移的分界线：函数返回前不向调用方吐任何数据，因此失败可以安全重试；
    返回后即视为「已开始输出」，后续错误不得切换线路。
    """
    buffered: list[dict] = []
    async for delta in agen:
        buffered.append(delta)
        if _is_effective(delta):
            return buffered, agen
    raise _EmptyStream()


class RobustAIAdapter:
    """带故障转移的异步流式适配器。"""

    def __init__(
        self,
        primary: ProviderConfig,
        fallback: ProviderConfig,
        *,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        max_attempts: int = 2,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.max_attempts = max(1, int(max_attempts))
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=timeout, follow_redirects=True, **httpx_transport_kwargs()
        )

    # ------------------------------------------------------------------ #
    #  生命周期
    # ------------------------------------------------------------------ #
    async def aclose(self) -> None:
        """只关闭自己创建的 client；外部注入的连接池由调用方负责。"""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> "RobustAIAdapter":
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ #
    #  对外主入口
    # ------------------------------------------------------------------ #
    async def chat_stream(
        self,
        messages: Sequence[Mapping[str, Any]],
        **params: Any,
    ) -> AsyncGenerator[dict, None]:
        """流式生成；主线路零输出失败时自动切换备用线路。"""
        switched = False

        if self.primary.configured:
            try:
                async for delta in self._guarded_stream(self.primary, messages, params):
                    yield delta
                return
            except ProviderError as exc:
                logger.warning(
                    "主线路不可用，切换备用 provider=%s status=%s reason=%s",
                    exc.provider, exc.status, exc.message,
                )
                switched = True
            except StreamInterrupted:
                # 已经输出过内容：绝不能切换，否则前端会看到两段拼接
                yield self._error_event("生成中断：主线路在输出过程中异常，已停止（不自动切换）")
                return
        else:
            # 未配置不等于故障：直接走备用，但不发「拥堵」提示，避免误导
            logger.info("主线路未配置，直接使用备用线路 provider=%s", self.primary.name)

        if switched:
            yield {"type": "system_notice", "content": SYSTEM_NOTICE_TEXT}

        try:
            async for delta in self._guarded_stream(self.fallback, messages, params):
                yield delta
        except ProviderError as exc:
            yield self._error_event(f"全部线路不可用：{exc.message}")
        except StreamInterrupted:
            yield self._error_event("生成中断：备用线路在输出过程中异常")

    # ------------------------------------------------------------------ #
    #  单线路：重试 + 首 token 闸门
    # ------------------------------------------------------------------ #
    async def _guarded_stream(
        self,
        provider: ProviderConfig,
        messages: Sequence[Mapping[str, Any]],
        params: Mapping[str, Any],
    ) -> AsyncGenerator[dict, None]:
        """把「零输出失败」与「已输出失败」翻译成两种不同异常。"""
        emitted = False
        try:
            async for delta in self._stream_with_retry(provider, messages, params):
                emitted = True
                yield delta
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001 - 统一归类
            if not emitted:
                raise ProviderError(
                    provider.name,
                    f"网络异常: {type(exc).__name__}",
                    retryable=isinstance(exc, (httpx.TimeoutException, httpx.ConnectError)),
                ) from exc
            raise StreamInterrupted(provider.name, f"{type(exc).__name__}: {exc}") from exc

    async def _stream_with_retry(
        self,
        provider: ProviderConfig,
        messages: Sequence[Mapping[str, Any]],
        params: Mapping[str, Any],
    ) -> AsyncGenerator[dict, None]:
        """tenacity 只包住「首个有效 token 之前」；之后转为直通，不参与重试。"""
        retryer = AsyncRetrying(
            retry=retry_if_exception(_should_retry),
            stop=stop_after_attempt(self.max_attempts),
            wait=wait_exponential_jitter(multiplier=0.25, max=2.0),
            reraise=True,
        )

        async def open_until_first_token():
            agen = self._iter_deltas(provider, messages, params)
            try:
                return await _take_until_effective(agen)
            except BaseException:
                await agen.aclose()
                raise

        try:
            buffered, live = await retryer(open_until_first_token)
        except _EmptyStream as exc:
            raise ProviderError(provider.name, "上游未返回任何有效内容") from exc
        except _StatusError as exc:
            raise ProviderError(
                provider.name, f"HTTP {exc.status}", status=exc.status,
                retryable=exc.retryable,
            ) from exc
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            raise ProviderError(
                provider.name, f"连接失败: {type(exc).__name__}", retryable=True
            ) from exc

        # 已拿到首个有效 token：先补发缓冲帧，再直通剩余流（不再重试）
        for delta in buffered:
            yield delta
        try:
            async for delta in live:
                yield delta
        finally:
            await live.aclose()

    # ------------------------------------------------------------------ #
    #  底层：一次 HTTP 流
    # ------------------------------------------------------------------ #
    async def _iter_deltas(
        self,
        provider: ProviderConfig,
        messages: Sequence[Mapping[str, Any]],
        params: Mapping[str, Any],
    ) -> AsyncGenerator[dict, None]:
        body = {"model": provider.model, "messages": list(messages), "stream": True, **params}
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            **provider.extra_headers,
        }
        if provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"

        request = self._client.build_request("POST", provider.url, json=body, headers=headers)
        response = await self._client.send(request, stream=True)
        try:
            if response.status_code >= 400:
                raw = await response.aread()
                raise _StatusError(
                    provider.name, response.status_code, raw.decode("utf-8", "replace")
                )
            async for line in response.aiter_lines():
                parsed = _parse_sse_line(line)
                if parsed is _DONE:
                    break
                for delta in parsed or ():
                    yield delta
        finally:
            await response.aclose()

    @staticmethod
    def _error_event(message: str) -> dict:
        return {"type": "error", "message": message}


def default_adapter() -> RobustAIAdapter:
    """按当前配置装配：主线路 LongCat（未配置则自动跳过），备用 DeepSeek。"""
    from config import Config

    primary = ProviderConfig(
        name="longcat",
        url=getattr(Config, "LONGCAT_ENDPOINT", "") or "",
        api_key=getattr(Config, "LONGCAT_API_KEY", "") or "",
        model=getattr(Config, "LONGCAT_MODEL", "") or "",
    )
    fallback = ProviderConfig(
        name="deepseek",
        url=Config.DEEPSEEK_ENDPOINT,
        api_key=Config.DEEPSEEK_API_KEY,
        model=Config.DEEPSEEK_MODEL,
    )
    return RobustAIAdapter(primary, fallback)
