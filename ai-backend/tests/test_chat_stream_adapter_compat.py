"""新旧流式链路并行兼容性测试（灰度开关 USE_ROBUST_ADAPTER）。

目标不是重复测适配器本身，而是验证**接口契约**：
1. 开关关闭时走原 requests + to_thread 链路，开关打开时走 RobustAIAdapter；
2. 两条链路对同一份上游数据产出**相同的事件序列**；
3. 所有事件都落在前端已实现的类型/字段集合内（含新增 system_notice）。

全部离线：旧链路 mock `requests.post`，新链路用 `httpx.MockTransport`。
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.chat as chat
from dependencies import get_current_user
from services.robust_ai_adapter import ProviderConfig, RobustAIAdapter

PRIMARY = ProviderConfig(
    "longcat", "https://longcat.test/v1/chat/completions", "k1", "LongCat-Flash-Chat"
)
FALLBACK = ProviderConfig(
    "deepseek", "https://deepseek.test/v1/chat/completions", "k2", "deepseek-chat"
)

#: 前端 app.js 已实现的 SSE 事件类型与它读取的字段（契约真源）
FRONTEND_CONTRACT = {
    "thinking": {"content"},
    "thinking_start": set(),
    "thinking_end": set(),
    "content": {"content"},
    "answer": {"content"},
    "action": {"content"},
    "system_notice": {"content"},
    "web_results": {"results"},
    "error": {"message"},
    "done": set(),
}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    monkeypatch.setattr(database, "get_user_state", lambda user: {})
    monkeypatch.delenv("USE_ROBUST_ADAPTER", raising=False)
    monkeypatch.setattr(chat, "_adapter", None)
    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "tester", "role": "user"}
    return TestClient(app)


# ---------------------------------------------------------------------------
# 两条链路的假上游
# ---------------------------------------------------------------------------
def sse(*deltas, done=True) -> str:
    body = ""
    for delta in deltas:
        body += "data: " + json.dumps({"choices": [{"delta": delta}]}, ensure_ascii=False) + "\n\n"
    if done:
        body += "data: [DONE]\n\n"
    return body


def _chat_frames(body: str) -> list[str]:
    """把 SSE body 拆成旧链路需要的「单行」形式（不含空行）。"""
    return [line for line in body.split("\n") if line.strip()]


class _LegacyResp:
    def __init__(self, body: str, status_code: int = 200):
        self.status_code = status_code
        self.encoding = ""
        self._lines = _chat_frames(body)

    def iter_lines(self, decode_unicode=False):
        yield from self._lines

    def close(self):
        pass


class _AdapterServer:
    """按轮次返回预设 SSE body；记录每个线路被调用的次数。"""

    def __init__(self, primary, fallback):
        self.primary = list(primary)
        self.fallback = list(fallback)
        self.calls = {"longcat": 0, "deepseek": 0}

    def handler(self, request: httpx.Request) -> httpx.Response:
        is_primary = request.url.host.startswith("longcat")
        key = "longcat" if is_primary else "deepseek"
        self.calls[key] += 1
        seq = self.primary if is_primary else self.fallback
        item = seq[min(self.calls[key] - 1, len(seq) - 1)]
        if isinstance(item, BaseException):
            raise item
        return item

    def adapter(self) -> RobustAIAdapter:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return RobustAIAdapter(PRIMARY, FALLBACK, max_attempts=1, client=client)


def _use_adapter(monkeypatch, server: _AdapterServer):
    """打开灰度开关，并让 _get_adapter 返回由 MockTransport 驱动的真实适配器。"""
    monkeypatch.setenv("USE_ROBUST_ADAPTER", "true")
    adapter = server.adapter()
    monkeypatch.setattr(chat, "_get_adapter", lambda: adapter)
    return adapter


def _collect(client, payload):
    events = []
    with client.stream("POST", "/v1/chat/stream", json=payload) as response:
        assert response.status_code == 200
        for line in response.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def _types(events):
    return [e.get("type") for e in events]


def _assert_frontend_contract(events):
    for event in events:
        event_type = event.get("type")
        assert event_type in FRONTEND_CONTRACT, f"前端未实现的事件类型: {event_type}"
        for field in FRONTEND_CONTRACT[event_type]:
            assert field in event, f"{event_type} 缺少前端读取的字段 {field}"
        if "content" in FRONTEND_CONTRACT[event_type]:
            assert isinstance(event["content"], str)


# ---------------------------------------------------------------------------
# 1) 开关行为
# ---------------------------------------------------------------------------
def test_switch_off_keeps_legacy_pipeline(client, monkeypatch):
    monkeypatch.setattr(
        chat.requests, "post",
        lambda *a, **k: _LegacyResp(sse({"content": "旧链路"})),
    )
    monkeypatch.setattr(
        chat, "_get_adapter",
        lambda: pytest.fail("开关关闭时不应创建适配器"),
    )
    events = _collect(client, {"message": "hi", "mode": "direct"})
    assert events[0]["content"] == "旧链路"
    assert _types(events)[-1] == "done"


def test_switch_on_uses_adapter_only(client, monkeypatch):
    server = _AdapterServer([httpx.Response(200, text=sse({"content": "新链路"}))], [])
    _use_adapter(monkeypatch, server)
    monkeypatch.setattr(
        chat.requests, "post",
        lambda *a, **k: pytest.fail("开关打开时不应走 requests 旧链路"),
    )
    events = _collect(client, {"message": "hi", "mode": "direct"})
    assert events[0]["content"] == "新链路"
    assert server.calls == {"longcat": 1, "deepseek": 0}


def test_switch_accepts_various_truthy_values(client, monkeypatch):
    server = _AdapterServer([httpx.Response(200, text=sse({"content": "x"}))], [])
    _use_adapter(monkeypatch, server)
    for value in ("1", "true", "TRUE", "yes", "on"):
        monkeypatch.setenv("USE_ROBUST_ADAPTER", value)
        assert chat._use_robust_adapter() is True
    for value in ("0", "false", "", "off", "no"):
        monkeypatch.setenv("USE_ROBUST_ADAPTER", value)
        assert chat._use_robust_adapter() is False


# ---------------------------------------------------------------------------
# 2) 两条链路产出同样的事件序列（前端无需区分）
# ---------------------------------------------------------------------------
def test_both_pipelines_emit_identical_event_sequence(client, monkeypatch):
    body = sse({"reasoning_content": "想一想"}, {"content": "答案"}, done=True)

    monkeypatch.setattr(chat.requests, "post", lambda *a, **k: _LegacyResp(body))
    legacy = _collect(client, {"message": "hi", "mode": "direct", "deep_thinking": True})

    server = _AdapterServer([httpx.Response(200, text=body)], [])
    _use_adapter(monkeypatch, server)
    modern = _collect(client, {"message": "hi", "mode": "direct", "deep_thinking": True})

    assert _types(legacy) == _types(modern) == ["thinking", "content", "done"]
    assert [e.get("content") for e in legacy] == [e.get("content") for e in modern]


def test_adapter_events_all_match_frontend_contract(client, monkeypatch):
    body = sse(
        {"reasoning_content": "推理"},
        {"content": "正文"},
        {"tool_calls": [{"index": 0, "id": "c1",
                         "function": {"name": "web_search", "arguments": '{"q":"x"}'}}]},
        done=True,
    )
    # 第一轮返回工具调用，第二轮返回正文
    server = _AdapterServer(
        [httpx.Response(200, text=body), httpx.Response(200, text=sse({"content": "完成"}))],
        [],
    )
    _use_adapter(monkeypatch, server)
    monkeypatch.setattr(chat.chat_tools, "run_tool", lambda name, args: '{"ok": true}')

    events = _collect(client, {"message": "hi", "mode": "direct", "enable_tools": True})
    _assert_frontend_contract(events)
    assert "action" in _types(events)
    assert events[-1]["type"] == "done"


# ---------------------------------------------------------------------------
# 3) 降级提示：system_notice 必须在正文之前到达
# ---------------------------------------------------------------------------
def test_failover_notice_arrives_before_content(client, monkeypatch):
    server = _AdapterServer(
        [httpx.Response(503, text="upstream busy")],
        [httpx.Response(200, text=sse({"content": "备用线路的答案"}))],
    )
    _use_adapter(monkeypatch, server)

    events = _collect(client, {"message": "hi", "mode": "direct"})
    types = _types(events)

    _assert_frontend_contract(events)
    assert types[0] == "system_notice"
    assert "主线路拥堵" in events[0]["content"]
    assert types.index("system_notice") < types.index("content")
    assert events[-1]["type"] == "done"


def test_both_lines_down_emits_error_without_done(client, monkeypatch):
    server = _AdapterServer(
        [httpx.Response(503, text="down")],
        [httpx.Response(503, text="down")],
    )
    _use_adapter(monkeypatch, server)

    events = _collect(client, {"message": "hi", "mode": "direct"})
    _assert_frontend_contract(events)
    assert events[-1]["type"] == "error"
    assert "done" not in _types(events), "错误收尾不应再补 done"


def test_interrupted_after_output_maps_to_error(client, monkeypatch):
    class _BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield sse({"content": "已经输出的半句"}, done=False).encode()
            raise httpx.ReadError("connection reset")

    broken = httpx.Response(200, stream=_BrokenStream())
    server = _AdapterServer([broken], [httpx.Response(200, text=sse({"content": "备用"}))])
    _use_adapter(monkeypatch, server)

    events = _collect(client, {"message": "hi", "mode": "direct"})
    types = _types(events)
    _assert_frontend_contract(events)
    assert types[0] == "content"
    assert types[-1] == "error"
    assert "system_notice" not in types
    assert server.calls["deepseek"] == 0, "已输出后不得切换备用"


# ---------------------------------------------------------------------------
# 4) 适配器路径下的工具调用仍然能拼装并执行
# ---------------------------------------------------------------------------
def test_tool_call_fragments_from_adapter_are_merged(client, monkeypatch):
    round_one = sse(
        {"tool_calls": [{"index": 0, "id": "c1",
                         "function": {"name": "web_", "arguments": '{"city"'}}]},
        {"tool_calls": [{"index": 0, "function": {"name": "search", "arguments": ': "深圳"}'}}]},
        done=True,
    )
    server = _AdapterServer(
        [httpx.Response(200, text=round_one),
         httpx.Response(200, text=sse({"content": "深圳多云"}))],
        [],
    )
    _use_adapter(monkeypatch, server)

    executed = {}
    monkeypatch.setattr(
        chat.chat_tools, "run_tool",
        lambda name, args: executed.update({"name": name, "args": args}) or '{"ok": true}',
    )

    events = _collect(client, {"message": "天气", "mode": "direct", "enable_tools": True})
    assert executed["name"] == "web_search"
    assert json.loads(executed["args"]) == {"city": "深圳"}

    actions = [e for e in events if e["type"] == "action"]
    assert actions == [{"type": "action", "content": "调用工具 web_search"}]
    assert [e["content"] for e in events if e["type"] == "content"] == ["深圳多云"]


# ---------------------------------------------------------------------------
# 5) 生命周期
# ---------------------------------------------------------------------------
def test_close_adapter_releases_singleton():
    closed = {}

    class _Fake:
        async def aclose(self):
            closed["done"] = True

    chat._adapter = _Fake()
    asyncio.run(chat.close_adapter())
    assert closed.get("done") is True
    assert chat._adapter is None


def test_close_adapter_is_noop_when_unset():
    chat._adapter = None
    asyncio.run(chat.close_adapter())
    assert chat._adapter is None


def test_get_adapter_builds_singleton_once(monkeypatch):
    built = []

    class _Fake:
        async def aclose(self):
            pass

    def fake_default():
        built.append(1)
        return _Fake()

    chat._adapter = None
    monkeypatch.setattr(chat, "default_adapter", fake_default)

    first = chat._get_adapter()
    second = chat._get_adapter()
    assert first is second, "同一进程内必须复用同一个连接池"
    assert len(built) == 1

    chat.reset_adapter()
    assert chat._adapter is None
    third = chat._get_adapter()
    assert third is not first, "reset 之后应重建"
    assert len(built) == 2

    chat.reset_adapter()
