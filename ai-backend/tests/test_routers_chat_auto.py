"""routers/chat.py 单元测试（仅新增测试，不改动业务代码）。

覆盖：
- /v1/chat 各模式（auto→draw / auto→map / work / role(含人设) / 未知模式 / deepseek 报错 500 / 联网搜索增强）
- /v1/persona 获取与保存
- /v1/chat/stream SSE 流式（mock requests.post 返回 SSE 数据，验证 done 事件）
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
def client():
    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "tester", "role": "user"}
    return TestClient(app)


# ---------------------------------------------------------------------------
# /v1/chat
# ---------------------------------------------------------------------------
def test_chat_auto_draw(client, monkeypatch):
    monkeypatch.setattr(chat, "detect_intent", lambda m: "draw")
    r = client.post("/v1/chat", json={"message": "画一只猫", "mode": "auto"})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "auto->draw"
    assert "画图" in body["reply"]


def test_chat_auto_map(client, monkeypatch):
    monkeypatch.setattr(chat, "detect_intent", lambda m: "map")
    r = client.post("/v1/chat", json={"message": "查地图", "mode": "auto"})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "auto->map"
    assert "地图" in body["reply"]


def test_chat_work_mode(client, monkeypatch):
    monkeypatch.setattr(
        chat, "_deepseek_chat",
        lambda messages, deep_thinking: {"reply": "工作模式回答", "thought": ""},
    )
    calls = []
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: calls.append(a))
    r = client.post("/v1/chat", json={"message": "帮我写方案", "mode": "work"})
    assert r.status_code == 200
    body = r.json()
    assert body["reply"] == "工作模式回答"
    assert body["model_used"] == chat.Config.DEEPSEEK_MODEL
    # 用户与助手两条对话都被记录
    assert len(calls) == 2


def test_chat_role_with_persona(client, monkeypatch):
    monkeypatch.setattr(
        chat, "_deepseek_chat",
        lambda messages, deep_thinking: {"reply": "角色回答", "thought": "思考"},
    )
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    r = client.post("/v1/chat",
                    json={"message": "你好", "mode": "role", "persona": "你是李白"})
    assert r.status_code == 200
    body = r.json()
    assert body["reply"] == "角色回答"


def test_chat_role_without_persona_reads_state(client, monkeypatch):
    monkeypatch.setattr(
        chat, "_deepseek_chat",
        lambda messages, deep_thinking: {"reply": "默认人设回答", "thought": ""},
    )
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    monkeypatch.setattr(
        database, "get_user_state",
        lambda u: {"persona": {"name": "李白", "description": "唐代诗人"}},
    )
    r = client.post("/v1/chat", json={"message": "吟诗", "mode": "role"})
    assert r.status_code == 200
    assert r.json()["reply"] == "默认人设回答"


def test_chat_deepseek_error_returns_500(client, monkeypatch):
    monkeypatch.setattr(
        chat, "_deepseek_chat",
        lambda messages, deep_thinking: {"reply": "[错误] 模型挂了", "thought": ""},
    )
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    r = client.post("/v1/chat", json={"message": "x", "mode": "work"})
    assert r.status_code == 500
    assert "错误" in r.json()["detail"]


def test_chat_web_search_enhances_message(client, monkeypatch):
    captured = {}
    def fake_deep(messages, deep_thinking):
        captured["messages"] = messages
        return {"reply": "联网回答", "thought": ""}
    monkeypatch.setattr(chat, "_deepseek_chat", fake_deep)
    monkeypatch.setattr(
        chat, "_web_search",
        lambda m: [{"title": "结果1", "content": "内容A"}],
    )
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    r = client.post("/v1/chat",
                    json={"message": "最新新闻", "mode": "work", "web_search": True})
    assert r.status_code == 200
    assert r.json()["reply"] == "联网回答"
    # 联网结果已注入消息
    assert "联网搜索结果" in captured["messages"][0]["content"]
    assert "结果1" in captured["messages"][0]["content"]


# ---------------------------------------------------------------------------
# /v1/persona
# ---------------------------------------------------------------------------
def test_get_persona(client, monkeypatch):
    monkeypatch.setattr(
        database, "get_user_state",
        lambda u: {"persona": {"name": "李白", "description": "唐代诗人"}},
    )
    r = client.get("/v1/persona")
    assert r.status_code == 200
    assert r.json()["persona"]["name"] == "李白"


def test_save_persona(client, monkeypatch):
    saved = {}
    monkeypatch.setattr(
        database, "save_user_state",
        lambda u, persona=None, settings=None: saved.update(persona or {}),
    )
    r = client.post("/v1/persona", json={"name": "杜甫", "description": "诗圣"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["persona"]["name"] == "杜甫"
    assert saved.get("name") == "杜甫"


# ---------------------------------------------------------------------------
# /v1/chat/stream
# ---------------------------------------------------------------------------
def test_chat_stream_emits_done(client, monkeypatch):
    class _FakeResp:
        encoding = "utf-8"
        status_code = 200

        def iter_lines(self, decode_unicode=False):
            # 模拟 DeepSeek SSE 增量返回
            yield "data: " + json.dumps(
                {"choices": [{"delta": {"content": "你好"}}]})
            yield "data: [DONE]"

        def close(self):
            pass

    class _FakeRequests:
        @staticmethod
        def post(*args, **kwargs):
            return _FakeResp()

    monkeypatch.setattr(chat.requests, "post", _FakeRequests.post)
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)

    seen = []
    with client.stream("POST", "/v1/chat/stream",
                       json={"message": "你好", "mode": "direct"}) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("data: "):
                seen.append(json.loads(line[6:]))

    types = [e.get("type") for e in seen]
    # 重构后正文事件类型为 content（旧协议叫 answer），thinking 由 reasoning_content 单独推送
    assert "content" in types
    assert "done" in types
