"""routers/chat.py 流式协议的测试（thinking / content 分离 + 工具调用）。

协议约定（本次重构后）：
* ``reasoning_content`` → ``{"type": "thinking"}``
* ``content``           → ``{"type": "content"}``
* 工具调用             → ``{"type": "action", "content": "调用工具 xxx"}``
* 收尾                 → ``{"type": "done"}`` / ``{"type": "error"}``

只加/改测试，生产逻辑除本次重构外不做额外改动。
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.chat as chat
from dependencies import get_current_user


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    monkeypatch.setattr(database, "get_user_state", lambda user: {})
    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "tester", "role": "user"}
    return TestClient(app)


class _SSEResp:
    """DeepSeek 流式响应的最小替身。"""

    def __init__(self, frames, status_code=200):
        self._frames = list(frames)
        self.status_code = status_code
        self.encoding = ""
        self.closed = False

    def iter_lines(self, decode_unicode=False):
        yield from self._frames

    def close(self):
        self.closed = True


def _frame(payload) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False)


def _delta(**fields) -> str:
    return _frame({"choices": [{"delta": fields}]})


def _collect(client, payload, monkeypatch, responses):
    """发起流式请求并解析所有 SSE 事件；responses 按轮次消费。"""
    queue = list(responses)

    def fake_post(*a, **k):
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr(chat.requests, "post", fake_post)
    events = []
    with client.stream("POST", "/v1/chat/stream", json=payload) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


# ---------------------------------------------------------------------------
# thinking / content 严格分离
# ---------------------------------------------------------------------------
def test_stream_separates_reasoning_and_content(client, monkeypatch):
    resp = _SSEResp([
        _delta(reasoning_content="先看题。"),
        _delta(reasoning_content="再列式。"),
        _delta(content="答案是"),
        _delta(content="42"),
        "data: [DONE]",
    ])
    events = _collect(client, {"message": "1+1", "mode": "direct"}, monkeypatch, [resp])

    thinking = [e["content"] for e in events if e["type"] == "thinking"]
    content = [e["content"] for e in events if e["type"] == "content"]
    assert thinking == ["先看题。", "再列式。"]
    assert content == ["答案是", "42"]
    assert events[-1] == {"type": "done"}


def test_stream_ignores_blank_comment_and_bad_frames(client, monkeypatch):
    resp = _SSEResp([
        "",
        ": ping",
        "data: {broken-json",
        _frame({"choices": []}),
        _delta(content="好"),
        "data: [DONE]",
    ])
    events = _collect(client, {"message": "hi", "mode": "direct"}, monkeypatch, [resp])
    assert [e["content"] for e in events if e["type"] == "content"] == ["好"]
    assert events[-1]["type"] == "done"


def test_stream_reports_upstream_http_error(client, monkeypatch):
    resp = _SSEResp([], status_code=503)
    events = _collect(client, {"message": "hi", "mode": "direct"}, monkeypatch, [resp])
    assert events[0]["type"] == "error"
    assert "503" in events[0]["message"]
    assert all(e["type"] != "done" for e in events)
    assert resp.closed is True


def test_stream_falls_back_to_longcat_on_403(client, monkeypatch):
    """DeepSeek 订阅过期返回 403 时，有 LongCat 就自动接管，不把 403 甩给用户。"""
    resp = _SSEResp([], status_code=403)
    monkeypatch.setattr(chat, "_can_fallback_to_longcat", lambda: True)

    async def fake_adapter(messages, tools, sink):
        yield {"type": "system_notice", "content": "已切换备用线路"}
        yield {"type": "content", "content": "备用线路正常"}

    monkeypatch.setattr(chat, "_stream_via_adapter", fake_adapter)
    events = _collect(client, {"message": "hi", "mode": "direct"}, monkeypatch, [resp])
    assert resp.closed is True
    assert any(e["type"] == "content" and e["content"] == "备用线路正常" for e in events)
    assert all(e["type"] != "error" for e in events)


def test_stream_emits_web_results_before_done(client, monkeypatch):
    monkeypatch.setattr(
        chat, "_web_search",
        lambda q: [{"title": "标题", "content": "摘要"}, {"title": "标题2", "content": "摘要2"}],
    )
    resp = _SSEResp([_delta(content="答案"), "data: [DONE]"])
    events = _collect(
        client, {"message": "查一下", "mode": "work", "web_search": True}, monkeypatch, [resp]
    )
    types = [e["type"] for e in events]
    assert types.index("web_results") < types.index("done")
    assert len(events[types.index("web_results")]["results"]) == 2


def test_stream_persists_conversation(client, monkeypatch):
    calls = []
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: calls.append(a))
    resp = _SSEResp([_delta(content="部分A"), _delta(content="部分B"), "data: [DONE]"])
    _collect(client, {"message": "问题", "mode": "direct"}, monkeypatch, [resp])
    assert [c[1] for c in calls] == ["user", "assistant"]
    assert calls[1][2] == "部分A部分B"


# ---------------------------------------------------------------------------
# 工具调用：碎片拼接 → 执行 → action → 二次生成
# ---------------------------------------------------------------------------
def test_tool_call_fragments_are_merged_then_executed(client, monkeypatch):
    first = _SSEResp([
        _frame({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "call_1", "type": "function",
             "function": {"name": "web_", "arguments": ""}}
        ]}}]}),
        _frame({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "search", "arguments": '{"query": "深'}}
        ]}}]}),
        _frame({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": '圳天气"}'}}
        ]}}]}),
        _frame({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
    ])
    second = _SSEResp([_delta(content="深圳今天多云"), "data: [DONE]"])

    executed = {}

    def fake_run(name, raw_arguments):
        executed["name"] = name
        executed["args"] = raw_arguments
        return '{"ok": true, "result": "多云 26 度"}'

    monkeypatch.setattr(chat.chat_tools, "run_tool", fake_run)

    events = _collect(
        client,
        {"message": "深圳天气", "mode": "direct", "enable_tools": True},
        monkeypatch,
        [first, second],
    )

    # 名称与参数都被完整拼接后才执行
    assert executed["name"] == "web_search"
    assert json.loads(executed["args"]) == {"query": "深圳天气"}

    actions = [e for e in events if e["type"] == "action"]
    assert actions == [{"type": "action", "content": "调用工具 web_search"}]
    # 工具结果之后继续流式输出正文
    assert [e["content"] for e in events if e["type"] == "content"] == ["深圳今天多云"]
    assert events[-1]["type"] == "done"


def test_tool_call_only_when_enabled(client, monkeypatch):
    """未开启 enable_tools 时不携带 tools 参数，纯文本流程不受影响。"""
    seen = {}

    def fake_post(url, headers=None, json=None, **k):
        seen.update(json or {})
        return _SSEResp([_delta(content="ok"), "data: [DONE]"])

    monkeypatch.setattr(chat.requests, "post", fake_post)
    with client.stream("POST", "/v1/chat/stream", json={"message": "hi", "mode": "direct"}) as r:
        for _ in r.iter_lines():
            pass
    assert "tools" not in seen


def test_tool_rounds_are_capped(client, monkeypatch):
    looping = _SSEResp([
        _frame({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "c", "function": {"name": "get_weather", "arguments": "{}"}}
        ]}}]}),
        _frame({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
    ])
    monkeypatch.setattr(chat.chat_tools, "run_tool", lambda name, args: "{}")
    events = _collect(
        client,
        {"message": "循环", "mode": "direct", "enable_tools": True},
        monkeypatch,
        [looping],
    )
    actions = [e for e in events if e["type"] == "action"]
    assert len(actions) == chat._MAX_TOOL_ROUNDS
    assert events[-1]["type"] == "done"


def test_tool_unknown_name_still_flows(client, monkeypatch):
    first = _SSEResp([
        _frame({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "c1", "function": {"name": "no_such_tool", "arguments": "{}"}}
        ]}}]}),
        _frame({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
    ])
    second = _SSEResp([_delta(content="抱歉"), "data: [DONE]"])
    events = _collect(
        client,
        {"message": "x", "mode": "direct", "enable_tools": True},
        monkeypatch,
        [first, second],
    )
    assert any(e["type"] == "action" and "no_such_tool" in e["content"] for e in events)
    assert events[-1]["type"] == "done"


# ---------------------------------------------------------------------------
# 边界：默认 index、close 失败、deep_thinking、构建失败、异常与取消
# ---------------------------------------------------------------------------
def test_tool_fragment_without_index_defaults_to_zero(client, monkeypatch):
    first = _SSEResp([
        _frame({"choices": [{"delta": {"tool_calls": [
            {"id": "c1", "function": {"name": "get_weather", "arguments": "{}"}}
        ]}}]}),
        _frame({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}),
    ])
    second = _SSEResp([_delta(content="ok"), "data: [DONE]"])
    monkeypatch.setattr(chat.chat_tools, "run_tool", lambda name, args: "{}")
    events = _collect(
        client,
        {"message": "x", "mode": "direct", "enable_tools": True},
        monkeypatch,
        [first, second],
    )
    assert [e["type"] for e in events].count("action") == 1


def test_response_close_error_is_swallowed(client, monkeypatch):
    class _CloseErrorResp(_SSEResp):
        def close(self):
            raise RuntimeError("close boom")

    resp = _CloseErrorResp([_delta(content="ok"), "data: [DONE]"])
    events = _collect(client, {"message": "hi", "mode": "direct"}, monkeypatch, [resp])
    assert events[-1]["type"] == "done"


def test_deep_thinking_injects_instruction(client, monkeypatch):
    seen = {}

    def fake_post(url, headers=None, json=None, **k):
        seen.update(json or {})
        return _SSEResp([_delta(content="ok"), "data: [DONE]"])

    monkeypatch.setattr(chat.requests, "post", fake_post)
    with client.stream(
        "POST", "/v1/chat/stream",
        json={"message": "x", "mode": "direct", "deep_thinking": True},
    ) as r:
        for _ in r.iter_lines():
            pass
    assert "深入" in seen["messages"][0]["content"]
    assert seen["messages"][0]["role"] == "system"


def test_build_messages_failure_emits_error(client, monkeypatch):
    monkeypatch.setattr(
        database, "get_user_state",
        lambda user: (_ for _ in ()).throw(RuntimeError("db down")),
    )
    events = _collect(client, {"message": "x", "mode": "role"}, monkeypatch, [_SSEResp([])])
    assert events[0]["type"] == "error"
    assert "请联系管理员" in events[0]["message"]


def test_stream_exception_emits_error(client, monkeypatch):
    async def boom_stream(messages, tools, sink):
        yield {"type": "content", "content": "x"}
        raise RuntimeError("upstream exploded")

    monkeypatch.setattr(chat, "_stream_upstream", boom_stream)
    events = _collect(client, {"message": "x", "mode": "direct"}, monkeypatch, [_SSEResp([])])
    assert events[-1]["type"] == "error"


def test_stream_cancellation_propagates(monkeypatch):
    async def cancelling(messages, tools, sink):
        yield {"type": "content", "content": "x"}
        raise asyncio.CancelledError()

    monkeypatch.setattr(chat, "_stream_upstream", cancelling)
    req = chat.ChatRequest(message="x", mode="direct")

    async def drain():
        out = []
        agen = chat._chat_events(req, "tester")
        with pytest.raises(asyncio.CancelledError):
            async for event in agen:
                out.append(event)
        return out

    out = asyncio.run(drain())
    assert out and '"content"' in out[0]


# ---------------------------------------------------------------------------
# 非流式部分保持原行为
# ---------------------------------------------------------------------------
def test_chat_unknown_mode_defensive_branch(client, monkeypatch):
    """mode 是 Pydantic Literal，HTTP 层挡得住；这里直接调用处理函数验证兜底分支。"""

    class _Req:
        mode = "ghost"
        message = "hi"
        web_search = False
        deep_thinking = False
        persona = None

    result = asyncio.run(chat.unified_chat(_Req(), {"username": "tester"}))
    assert result.reply == "未知模式"
    assert result.model_used == "unknown"


def test_chat_auto_falls_back_to_role(client, monkeypatch):
    monkeypatch.setattr(chat, "detect_intent", lambda m: "chat")
    monkeypatch.setattr(
        chat, "_deepseek_chat",
        lambda messages, deep: {"reply": "普通回答", "thought": ""},
    )
    r = client.post("/v1/chat", json={"message": "聊聊", "mode": "auto"})
    assert r.status_code == 200
    assert r.json()["mode"] == "role"


def test_chat_persona_endpoints(client, monkeypatch):
    monkeypatch.setattr(
        database, "get_user_state", lambda user: {"persona": {"name": "林清音"}}
    )
    r = client.get("/v1/persona")
    assert r.json()["persona"]["name"] == "林清音"

    saved = {}
    monkeypatch.setattr(
        database, "save_user_state",
        lambda user, **kw: saved.update({"user": user, **kw}),
    )
    r = client.post("/v1/persona", json={"name": "林清音", "description": "角色设定"})
    assert r.json()["ok"] is True
    assert saved["persona"]["description"] == "角色设定"
