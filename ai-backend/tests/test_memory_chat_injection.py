"""聊天主链路的 Memory / 历史 RAG 注入与抽取（灰度开关）。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.chat as chat
from dependencies import get_current_user

UID = "NX_AAAAAAAAAAAAAAAA"


@pytest.fixture(autouse=True)
def flags_off(monkeypatch):
    monkeypatch.delenv("PAST_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("USER_MEMORY_ENABLED", raising=False)


def _req(mode="work", message="你好"):
    return chat.ChatRequest(message=message, mode=mode)


def test_flags_off_keeps_messages_untouched():
    messages, meta = asyncio.run(chat._build_stream_messages(_req(), "tester", UID))
    assert messages == [{"role": "user", "content": "你好"}]
    assert meta == {"web_results": None}


def test_no_uid_never_triggers_context_collection(monkeypatch):
    monkeypatch.setenv("PAST_MEMORY_ENABLED", "1")
    monkeypatch.setenv("USER_MEMORY_ENABLED", "1")

    def forbidden(*_a, **_k):
        raise AssertionError("缺 uid 时不应读取任何记忆")

    monkeypatch.setattr(chat.user_memory_svc, "build_memory_prompt", forbidden)
    monkeypatch.setattr(chat.past_memory_svc, "build_context_block", forbidden)
    messages, _ = asyncio.run(chat._build_stream_messages(_req(), "tester"))
    assert messages == [{"role": "user", "content": "你好"}]


def test_flags_on_injects_both_contexts(monkeypatch):
    monkeypatch.setenv("PAST_MEMORY_ENABLED", "1")
    monkeypatch.setenv("USER_MEMORY_ENABLED", "1")
    monkeypatch.setattr(chat.user_memory_svc, "build_memory_prompt",
                        lambda uid: "【长期记忆】甲喜欢绿茶")
    monkeypatch.setattr(chat.past_memory_svc, "build_context_block",
                        lambda message, uid: "【历史片段】以前聊过绿茶")

    messages, _ = asyncio.run(chat._build_stream_messages(_req(), "tester", UID))
    assert messages[0]["role"] == "system"
    assert "【长期记忆】甲喜欢绿茶" in messages[0]["content"]
    assert "【历史片段】以前聊过绿茶" in messages[0]["content"]
    assert messages[-1] == {"role": "user", "content": "你好"}


def test_role_mode_merges_into_existing_system(monkeypatch):
    monkeypatch.setenv("USER_MEMORY_ENABLED", "1")
    monkeypatch.setattr(chat.user_memory_svc, "build_memory_prompt",
                        lambda uid: "【长期记忆】甲喜欢绿茶")
    messages, _ = asyncio.run(chat._build_stream_messages(
        _req(mode="role"), "tester", UID
    ))
    assert len(messages) == 2
    assert "你是智枢" in messages[0]["content"]
    assert "【长期记忆】甲喜欢绿茶" in messages[0]["content"]


def test_deep_thinking_still_prepends_its_instruction(monkeypatch):
    monkeypatch.setenv("USER_MEMORY_ENABLED", "1")
    monkeypatch.setattr(chat.user_memory_svc, "build_memory_prompt",
                        lambda uid: "【长期记忆】甲喜欢绿茶")
    req = chat.ChatRequest(message="你好", mode="work", deep_thinking=True)
    messages, _ = asyncio.run(chat._build_stream_messages(req, "tester", UID))
    assert messages[0]["content"] == chat._THINKING_INSTRUCTION
    assert "【长期记忆】" in messages[1]["content"]


def test_context_failure_degrades_without_breaking_chat(monkeypatch):
    monkeypatch.setenv("USER_MEMORY_ENABLED", "1")

    def boom(*_a, **_k):
        raise RuntimeError("memory service down")

    monkeypatch.setattr(chat.user_memory_svc, "build_memory_prompt", boom)
    messages, _ = asyncio.run(chat._build_stream_messages(_req(), "tester", UID))
    assert messages == [{"role": "user", "content": "你好"}]


def test_inject_system_creates_and_merges():
    assert chat._inject_system([], []) == []
    assert chat._inject_system([{"role": "user", "content": "x"}], []) == [
        {"role": "user", "content": "x"}
    ]
    merged = chat._inject_system(
        [{"role": "system", "content": "base"}, {"role": "user", "content": "x"}],
        ["extra"],
    )
    assert merged[0]["content"] == "base\n\nextra" and len(merged) == 2


def test_unified_chat_injects_and_extracts_after_reply(monkeypatch):
    monkeypatch.setenv("USER_MEMORY_ENABLED", "1")
    monkeypatch.setenv("PAST_MEMORY_ENABLED", "1")
    monkeypatch.setattr(chat.user_memory_svc, "build_memory_prompt",
                        lambda uid: "MEMBLOCK")
    monkeypatch.setattr(chat.past_memory_svc, "build_context_block",
                        lambda message, uid: "RAGBLOCK")

    captured = {}

    def fake_deep(messages, deep_thinking):
        captured["messages"] = messages
        return {"reply": "好的，已回答", "thought": ""}

    monkeypatch.setattr(chat, "_deepseek_chat", fake_deep)
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    remembered = []
    monkeypatch.setattr(chat, "_remember", lambda uid, u, a: remembered.append((uid, u, a)))

    result = asyncio.run(chat.unified_chat(_req(), {"username": "tester", "uid": UID}))
    assert result.reply == "好的，已回答"
    assert "MEMBLOCK" in captured["messages"][0]["content"]
    assert "RAGBLOCK" in captured["messages"][0]["content"]
    assert remembered == [(UID, "你好", "好的，已回答")]


def test_unified_chat_without_uid_does_not_remember(monkeypatch):
    monkeypatch.setenv("USER_MEMORY_ENABLED", "1")
    monkeypatch.setattr(chat, "_deepseek_chat",
                        lambda messages, deep: {"reply": "好的", "thought": ""})
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    monkeypatch.setattr(chat, "_remember",
                        lambda *a: pytest.fail("缺 uid 时不应触发记忆抽取"))
    asyncio.run(chat.unified_chat(_req(), {"username": "tester"}))


def test_chat_stream_passes_uid_to_event_generator(monkeypatch):
    captured = {}

    async def fake_events(req, username, uid=None):
        captured.update(username=username, uid=uid)
        yield 'data: {"type":"done"}\n\n'

    monkeypatch.setattr(chat, "_chat_events", fake_events)
    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester", "uid": UID, "role": "user",
    }
    r = TestClient(app).post("/v1/chat/stream", json={"message": "x"})
    assert r.status_code == 200
    assert captured == {"username": "tester", "uid": UID}


def test_remember_is_noop_when_disabled(monkeypatch):
    called = []
    monkeypatch.setattr(chat.user_memory_svc, "extract_and_store",
                        lambda *a, **k: called.append(a))
    chat._remember(UID, "我喜欢绿茶", "好的")
    assert called == []


def test_remember_swallows_storage_failure(monkeypatch):
    monkeypatch.setenv("USER_MEMORY_ENABLED", "1")

    def boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(chat.user_memory_svc, "extract_and_store", boom)
    chat._remember(UID, "我喜欢绿茶", "好的")  # 不抛异常
