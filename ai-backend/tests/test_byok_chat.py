"""BYOK：用户自带 Key 的解析、透传与平台配额旁路。"""
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
import routers.chat as chat
from dependencies import get_current_user
from services import byok as byok_svc
from services.byok import ByokError, from_headers


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "byok-tester",
        "uid": "u-byok",
        "role": "user",
    }
    return TestClient(app)


def _quiet_chat(monkeypatch):
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    monkeypatch.setattr(chat.past_memory_svc, "enqueue_turn", lambda *a, **k: True)
    monkeypatch.setattr(chat.user_memory_svc, "enabled", lambda: False)


def test_byok_headers_are_read_and_normalized():
    cfg = from_headers({
        "X-User-Api-Key": "sk-user",
        "X-User-Api-Base": "https://api.deepseek.com/v1/",
        "X-User-Api-Model": "deepseek-chat",
    })
    assert cfg is not None
    assert cfg.api_key == "sk-user"
    assert cfg.endpoint == "https://api.deepseek.com/v1/chat/completions"
    assert cfg.model == "deepseek-chat"
    # Key 不能出现在 repr / 日志里
    assert "sk-user" not in repr(cfg)


def test_byok_new_base_header_name_is_accepted():
    cfg = from_headers({
        "X-User-Api-Key": "sk-user",
        "X-User-Base-Url": "https://api.deepseek.com/v1",
    })
    assert cfg is not None
    assert cfg.endpoint == "https://api.deepseek.com/v1/chat/completions"


def test_byok_rejects_domain_resolving_to_private_ip(monkeypatch):
    def fake_getaddrinfo(host, port, type=0):
        return [(None, None, None, None, ("10.0.0.7", 443))]

    monkeypatch.setattr(byok_svc.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ByokError, match="非公网"):
        from_headers({
            "X-User-Api-Key": "sk-user",
            "X-User-Base-Url": "https://evil.example.com/v1",
        })


def test_byok_rejects_unresolvable_domain(monkeypatch):
    def fake_getaddrinfo(host, port, type=0):
        raise byok_svc.socket.gaierror("NXDOMAIN")

    monkeypatch.setattr(byok_svc.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ByokError, match="无法解析"):
        from_headers({
            "X-User-Api-Key": "sk-user",
            "X-User-Base-Url": "https://no-such-host.example/v1",
        })


def test_byok_headers_absent_means_platform_channel():
    assert from_headers({"X-Other": "1"}) is None
    assert from_headers({"X-User-Api-Key": "   "}) is None


@pytest.mark.parametrize("base", [
    "http://api.deepseek.com/v1",
    "https://127.0.0.1/v1",
    "https://localhost/v1",
    "https://10.0.0.1/v1",
])
def test_byok_rejects_non_public_or_insecure_base(base):
    with pytest.raises(ByokError):
        from_headers({
            "X-User-Api-Key": "sk-user",
            "X-User-Api-Base": base,
        })


def test_byok_non_stream_uses_user_key_and_skips_billing(client, monkeypatch):
    _quiet_chat(monkeypatch)
    captured = {}
    billed = []

    def fake_upstream(messages, deep_thinking=False, **kwargs):
        captured.update(kwargs)
        return {"reply": "BYOK 回答", "thought": "", "usage": {"total_tokens": 100}}

    monkeypatch.setattr(chat, "_deepseek_chat", fake_upstream)
    monkeypatch.setattr(chat, "_bill_tokens", lambda *a, **k: billed.append((a, k)))

    resp = client.post(
        "/v1/chat",
        headers={
            "X-User-Api-Key": "sk-user",
            "X-User-Api-Base": "https://api.deepseek.com/v1",
            "X-User-Api-Model": "deepseek-chat",
        },
        json={"message": "你好", "mode": "direct"},
    )

    assert resp.status_code == 200
    assert resp.json()["reply"] == "BYOK 回答"
    assert resp.json()["model_used"] == "deepseek-chat"
    assert captured == {
        "endpoint": "https://api.deepseek.com/v1/chat/completions",
        "api_key": "sk-user",
        "model": "deepseek-chat",
    }
    assert billed == []


def test_byok_invalid_base_returns_400_without_calling_upstream(client, monkeypatch):
    _quiet_chat(monkeypatch)
    called = []
    monkeypatch.setattr(
        chat, "_deepseek_chat",
        lambda *a, **k: called.append(True) or {"reply": "不应调用", "thought": ""},
    )

    resp = client.post(
        "/v1/chat",
        headers={
            "X-User-Api-Key": "sk-user",
            "X-User-Api-Base": "http://127.0.0.1/v1",
        },
        json={"message": "你好", "mode": "direct"},
    )

    assert resp.status_code == 400
    assert "https" in resp.json()["detail"]
    assert called == []


def test_byok_stream_uses_user_endpoint_key_and_skips_billing(client, monkeypatch):
    _quiet_chat(monkeypatch)
    monkeypatch.setattr(chat, "_use_robust_adapter", lambda: False)
    captured = {}
    billed = []

    class _FakeResp:
        status_code = 200
        encoding = "utf-8"

        def iter_lines(self, decode_unicode=False):
            yield "data: " + json.dumps({"choices": [{"delta": {"content": "流式 BYOK"}}]})
            yield "data: [DONE]"

        def close(self):
            pass

    def fake_post(url, headers=None, json=None, **kwargs):
        captured.update({"url": url, "headers": headers, "json": json, "kwargs": kwargs})
        return _FakeResp()

    monkeypatch.setattr(chat.requests, "post", fake_post)
    monkeypatch.setattr(chat, "_bill_tokens", lambda *a, **k: billed.append((a, k)))

    with client.stream(
        "POST",
        "/v1/chat/stream",
        headers={
            "X-User-Api-Key": "sk-stream",
            "X-User-Api-Base": "https://api.deepseek.com/v1",
            "X-User-Api-Model": "deepseek-chat",
        },
        json={"message": "你好", "mode": "direct"},
    ) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())

    assert "流式 BYOK" in body
    assert "done" in body
    assert captured["url"] == "https://api.deepseek.com/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer sk-stream"
    assert captured["json"]["model"] == "deepseek-chat"
    assert captured["json"]["stream"] is True
    assert billed == []


def test_non_byok_does_not_forward_user_key_kwargs(client, monkeypatch):
    _quiet_chat(monkeypatch)
    seen = []

    def fake_upstream(messages, deep_thinking=False):
        seen.append((messages, deep_thinking))
        return {"reply": "平台回答", "thought": ""}

    monkeypatch.setattr(chat, "_deepseek_chat", fake_upstream)
    monkeypatch.setattr(chat, "_bill_tokens", lambda *a, **k: 0)

    resp = client.post("/v1/chat", json={"message": "你好", "mode": "direct"})
    assert resp.status_code == 200
    assert resp.json()["model_used"] == chat.Config.DEEPSEEK_MODEL
    assert seen
