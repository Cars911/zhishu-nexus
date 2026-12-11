"""services/chat_tools.py 的单元测试。

工具返回值最终会作为 ``role=tool`` 的消息回灌给模型，因此这里重点保证：
未知工具 / 非法参数 / 上游失败 / 超长结果都不会让流中断或污染上下文。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import ai_service
from services import chat_tools, tool_service


def _payload(text: str) -> dict:
    return json.loads(text)


def test_run_tool_rejects_unknown_name():
    out = _payload(chat_tools.run_tool("rm_rf", "{}"))
    assert out["ok"] is False
    assert "未知工具" in out["error"]


def test_run_tool_tolerates_invalid_arguments_json(monkeypatch):
    def fake_web_search(query, limit):
        fake_web_search.seen = (query, limit)
        return []

    monkeypatch.setattr(ai_service, "web_search", fake_web_search)
    out = _payload(chat_tools.run_tool("web_search", "not-json"))
    # 参数解析失败退化为空字典 → query 为空 → 结构化错误，而不是抛异常
    assert out["ok"] is False
    assert "query" in out["error"]


def test_web_search_success(monkeypatch):
    monkeypatch.setattr(
        ai_service, "web_search",
        lambda query, limit: [{"title": "t", "url": "u", "content": "c"}],
    )
    out = _payload(chat_tools.run_tool("web_search", '{"query": "深圳天气", "limit": 3}'))
    assert out["ok"] is True
    assert out["query"] == "深圳天气"
    assert len(out["results"]) == 1


def test_web_search_clamps_limit(monkeypatch):
    seen = {}

    def fake(query, limit):
        seen["limit"] = limit
        return []

    monkeypatch.setattr(ai_service, "web_search", fake)
    chat_tools.run_tool("web_search", '{"query": "x", "limit": 999}')
    assert seen["limit"] == 8

    chat_tools.run_tool("web_search", '{"query": "x", "limit": "abc"}')
    assert seen["limit"] == 5


def test_get_weather_success(monkeypatch):
    monkeypatch.setattr(
        tool_service, "fetch_tool",
        lambda name, params: {
            "code": 0, "msg": "ok",
            "data": {"city": params["city"], "temperature": "26"},
        },
    )
    out = _payload(chat_tools.run_tool("get_weather", '{"city": "深圳"}'))
    assert out["ok"] is True
    assert out["city"] == "深圳"
    assert out["data"]["temperature"] == "26"


def test_get_weather_upstream_failure(monkeypatch):
    monkeypatch.setattr(
        tool_service, "fetch_tool",
        lambda name, params: {"code": 502, "msg": "上游挂了", "data": None},
    )
    out = _payload(chat_tools.run_tool("get_weather", '{"city": "深圳"}'))
    assert out["ok"] is False
    assert out["message"] == "上游挂了"


def test_get_weather_requires_city():
    out = _payload(chat_tools.run_tool("get_weather", "{}"))
    assert out["ok"] is False
    assert "city" in out["error"]


def test_result_is_truncated(monkeypatch):
    huge = "x" * (chat_tools.MAX_RESULT_CHARS * 2)
    monkeypatch.setitem(chat_tools._HANDLERS, "web_search", lambda args: {"ok": True, "data": huge})
    text = chat_tools.run_tool("web_search", '{"query": "x"}')
    assert len(text) == chat_tools.MAX_RESULT_CHARS


def test_handler_exception_is_contained(monkeypatch):
    def boom(args):
        raise RuntimeError("tool crashed")

    monkeypatch.setitem(chat_tools._HANDLERS, "get_weather", boom)
    out = _payload(chat_tools.run_tool("get_weather", '{"city": "深圳"}'))
    assert out["ok"] is False
    assert "RuntimeError" in out["error"]
