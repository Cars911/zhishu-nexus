"""services/robust_ai_adapter.py 的容灾行为测试（全程离线，MockTransport）。

重点验证三条硬约束：
1. 零输出失败 → 切换备用，并注入 system_notice；
2. 已输出失败 → 只发 error，绝不切换；
3. 重试只发生在首个有效 token 之前，且次数受 max_attempts 约束。
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import pytest

from services.robust_ai_adapter import (
    FAILOVER_STATUS,
    SYSTEM_NOTICE_TEXT,
    ProviderConfig,
    RobustAIAdapter,
)

PRIMARY = ProviderConfig(
    "longcat", "https://longcat.test/v1/chat/completions", "k1", "LongCat-Flash-Chat"
)
FALLBACK = ProviderConfig(
    "deepseek", "https://deepseek.test/v1/chat/completions", "k2", "deepseek-chat"
)
MESSAGES = [{"role": "user", "content": "你好"}]


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def sse(*deltas, done=True) -> str:
    body = ""
    for delta in deltas:
        body += "data: " + json.dumps({"choices": [{"delta": delta}]}, ensure_ascii=False) + "\n\n"
    if done:
        body += "data: [DONE]\n\n"
    return body


class _BrokenStream(httpx.AsyncByteStream):
    """先吐一段数据，再抛读错误（模拟「已输出后断流」）。"""

    def __init__(self, text: str):
        self._text = text

    async def __aiter__(self):
        yield self._text.encode("utf-8")
        raise httpx.ReadError("connection reset")


def make_handler(primary, fallback, calls):
    """按 host 分流；每个线路的行为列表按调用次序消费，最后一个会重复使用。"""

    def handler(request: httpx.Request) -> httpx.Response:
        is_primary = request.url.host.startswith("longcat")
        key = "longcat" if is_primary else "deepseek"
        calls[key] += 1
        seq = primary if is_primary else fallback
        item = seq[min(calls[key] - 1, len(seq) - 1)]
        if isinstance(item, BaseException):
            raise item
        return item

    return handler


def build(calls, primary, fallback, max_attempts=2) -> RobustAIAdapter:
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        make_handler(primary, fallback, calls)
    ))
    return RobustAIAdapter(PRIMARY, FALLBACK, max_attempts=max_attempts, client=client)


def collect(adapter) -> list[dict]:
    async def run():
        return [delta async for delta in adapter.chat_stream(MESSAGES)]

    return asyncio.run(run())


@pytest.fixture
def calls():
    return {"longcat": 0, "deepseek": 0}


# ---------------------------------------------------------------------------
# 正常路径
# ---------------------------------------------------------------------------
def test_primary_success_without_notice(calls):
    events = collect(build(
        calls,
        [httpx.Response(200, text=sse({"content": "主线路回答"}))],
        [],
    ))
    assert [e["type"] for e in events] == ["content"]
    assert events[0]["content"] == "主线路回答"
    assert calls == {"longcat": 1, "deepseek": 0}


def test_reasoning_and_tool_calls_are_normalised(calls):
    body = sse(
        {"reasoning_content": "先想一想"},
        {"content": "答案"},
        {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "web_search", "arguments": '{"q"'}}]},
    )
    events = collect(build(calls, [httpx.Response(200, text=body)], []))
    assert [e["type"] for e in events] == ["thinking", "content", "tool_call"]
    tool = events[2]
    assert (tool["index"], tool["id"], tool["name"], tool["arguments"]) == (0, "c1", "web_search", '{"q"')


def test_request_payload_and_auth_header(calls):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("authorization")
        seen["accept"] = request.headers.get("accept")
        return httpx.Response(200, text=sse({"content": "ok"}))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = RobustAIAdapter(PRIMARY, FALLBACK, client=client)
    collect(adapter)

    assert seen["body"]["stream"] is True
    assert seen["body"]["model"] == "LongCat-Flash-Chat"
    assert seen["body"]["messages"] == MESSAGES
    assert seen["auth"] == "Bearer k1"
    assert seen["accept"] == "text/event-stream"


# ---------------------------------------------------------------------------
# 零输出失败 → 切换备用
# ---------------------------------------------------------------------------
def test_failover_on_503_injects_notice(calls):
    events = collect(build(
        calls,
        [httpx.Response(503, text="busy")],
        [httpx.Response(200, text=sse({"content": "备用回答"}))],
    ))
    assert [e["type"] for e in events] == ["system_notice", "content"]
    assert events[0]["content"] == SYSTEM_NOTICE_TEXT
    assert events[1]["content"] == "备用回答"
    # 503 属于可重试状态码：主线路被 tenacity 重试到 max_attempts 次
    assert calls == {"longcat": 2, "deepseek": 1}


@pytest.mark.parametrize("status", sorted(FAILOVER_STATUS))
def test_all_failover_status_codes_trigger_switch(calls, status):
    events = collect(build(
        calls,
        [httpx.Response(status, text="upstream error")],
        [httpx.Response(200, text=sse({"content": "ok"}))],
    ))
    assert events[0]["type"] == "system_notice"
    assert events[-1]["content"] == "ok"


def test_non_retryable_status_switches_immediately(calls):
    events = collect(build(
        calls,
        [httpx.Response(400, text="bad request")],
        [httpx.Response(200, text=sse({"content": "ok"}))],
    ))
    assert events[0]["type"] == "system_notice"
    # 400 不在 FAILOVER_STATUS 中：不重试，直接切换
    assert calls == {"longcat": 1, "deepseek": 1}


def test_connect_error_retried_then_fallback(calls):
    events = collect(build(
        calls,
        [httpx.ConnectError("dns fail")],
        [httpx.Response(200, text=sse({"content": "ok"}))],
    ))
    assert events[0]["type"] == "system_notice"
    assert calls["longcat"] == 2
    assert calls["deepseek"] == 1


def test_timeout_retried_then_fallback(calls):
    events = collect(build(
        calls,
        [httpx.ReadTimeout("slow")],
        [httpx.Response(200, text=sse({"content": "ok"}))],
    ))
    assert events[0]["type"] == "system_notice"
    assert calls["longcat"] == 2


def test_retry_succeeds_within_primary_without_notice(calls):
    events = collect(build(
        calls,
        [
            httpx.Response(429, text="rate limited"),
            httpx.Response(200, text=sse({"content": "重试成功"})),
        ],
        [],
    ))
    assert [e["type"] for e in events] == ["content"]
    assert events[0]["content"] == "重试成功"
    assert calls == {"longcat": 2, "deepseek": 0}


def test_empty_primary_stream_falls_back(calls):
    # 只有角色帧、没有任何有效 token → 视为空流，可安全切换
    events = collect(build(
        calls,
        [httpx.Response(200, text=sse({"role": "assistant"}))],
        [httpx.Response(200, text=sse({"content": "备用"}))],
    ))
    assert events[0]["type"] == "system_notice"
    assert events[-1]["content"] == "备用"


# ---------------------------------------------------------------------------
# 已输出后失败 → 禁止切换
# ---------------------------------------------------------------------------
def test_error_after_first_token_does_not_failover(calls):
    broken = httpx.Response(
        200, stream=_BrokenStream(sse({"content": "已经输出的内容"}, done=False))
    )
    events = collect(build(calls, [broken], [httpx.Response(200, text=sse({"content": "备用"}))]))

    types = [e["type"] for e in events]
    assert types[0] == "content"
    assert types[-1] == "error"
    assert "不自动切换" in events[-1]["message"]
    assert "system_notice" not in types, "已输出后不得再切换线路"
    assert calls["deepseek"] == 0, "备用线路不应被调用"


# ---------------------------------------------------------------------------
# 双线路失败 / 未配置 / 生命周期
# ---------------------------------------------------------------------------
def test_both_providers_fail_reports_all_down(calls):
    events = collect(build(
        calls,
        [httpx.Response(503, text="down")],
        [httpx.Response(503, text="down")],
    ))
    assert events[0]["type"] == "system_notice"
    assert events[-1]["type"] == "error"
    assert "全部线路不可用" in events[-1]["message"]


def test_unconfigured_primary_skips_notice(calls):
    unconfigured = ProviderConfig("longcat", "https://longcat.test", "", "")
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        make_handler([], [httpx.Response(200, text=sse({"content": "备用"}))], calls)
    ))
    adapter = RobustAIAdapter(unconfigured, FALLBACK, client=client)

    events = collect(adapter)
    assert [e["type"] for e in events] == ["content"], "未启用不是故障，不应提示拥堵"
    assert calls["longcat"] == 0


def test_aclose_leaves_injected_client_open(calls):
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        make_handler([httpx.Response(200, text=sse({"content": "ok"}))], [], calls)
    ))
    adapter = RobustAIAdapter(PRIMARY, FALLBACK, client=client)
    asyncio.run(adapter.aclose())
    assert client.is_closed is False


def test_aclose_closes_owned_client():
    adapter = RobustAIAdapter(PRIMARY, FALLBACK)
    asyncio.run(adapter.aclose())
    assert adapter._client.is_closed is True


def test_max_attempts_is_at_least_one(calls):
    adapter = build(calls, [httpx.Response(200, text=sse({"content": "ok"}))], [], max_attempts=0)
    assert adapter.max_attempts == 1
    assert collect(adapter)[0]["content"] == "ok"


# ---------------------------------------------------------------------------
# 解析与边界
# ---------------------------------------------------------------------------
def test_parser_skips_bad_json_and_empty_choices(calls):
    body = (
        "data: {not-json\n\n"
        'data: {"choices": []}\n\n'
        ": keep-alive\n\n"
        + sse({"content": "正文"})
    )
    events = collect(build(calls, [httpx.Response(200, text=body)], []))
    assert [e["type"] for e in events] == ["content"]
    assert events[0]["content"] == "正文"


def test_fallback_interrupted_after_output_reports_error(calls):
    broken = httpx.Response(
        200, stream=_BrokenStream(sse({"content": "备"}, done=False))
    )
    events = collect(build(calls, [httpx.Response(503, text="down")], [broken]))
    types = [e["type"] for e in events]
    assert types[0] == "system_notice"
    assert types[1] == "content"
    assert types[-1] == "error"
    assert "备用线路" in events[-1]["message"]


def test_unexpected_error_before_output_is_wrapped(calls):
    """非 httpx 异常（如解析器崩溃）在零输出阶段也要归一化为 ProviderError。"""
    client = httpx.AsyncClient(transport=httpx.MockTransport(
        make_handler([httpx.Response(200, text=sse({"content": "x"}))], [], calls)
    ))
    adapter = RobustAIAdapter(PRIMARY, FALLBACK, client=client)

    async def boom(*args, **kwargs):
        raise RuntimeError("parser exploded")
        yield  # pragma: no cover - 让函数成为异步生成器

    adapter._iter_deltas = boom  # type: ignore[method-assign]
    events = collect(adapter)
    assert events[0]["type"] == "system_notice"
    assert "全部线路不可用" in events[-1]["message"]


def test_async_context_manager_keeps_injected_client(calls):
    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            make_handler([httpx.Response(200, text=sse({"content": "ok"}))], [], calls)
        ))
        async with RobustAIAdapter(PRIMARY, FALLBACK, client=client) as adapter:
            assert adapter.primary is PRIMARY
        return client.is_closed

    assert asyncio.run(scenario()) is False


def test_default_adapter_reads_config(monkeypatch):
    from config import Config
    from services.robust_ai_adapter import default_adapter

    monkeypatch.setattr(Config, "LONGCAT_ENDPOINT", "https://lc.test/v1/chat/completions")
    monkeypatch.setattr(Config, "LONGCAT_API_KEY", "lc-key")
    monkeypatch.setattr(Config, "LONGCAT_MODEL", "LongCat-Flash-Chat")
    monkeypatch.setattr(Config, "DEEPSEEK_ENDPOINT", "https://ds.test/v1/chat/completions")
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "ds-key")
    monkeypatch.setattr(Config, "DEEPSEEK_MODEL", "deepseek-chat")

    adapter = default_adapter()
    try:
        assert adapter.primary.name == "longcat"
        assert adapter.primary.configured is True
        assert adapter.primary.api_key == "lc-key"
        assert adapter.fallback.name == "deepseek"
        assert adapter.fallback.model == "deepseek-chat"
    finally:
        asyncio.run(adapter.aclose())
