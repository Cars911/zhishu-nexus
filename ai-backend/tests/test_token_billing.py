"""Token 计费链路测试。

背景（真 bug）：配额中间件只在「响应头带 X-Total-Tokens」或「JSON body 带 usage」
时计费，而项目里既没人设这个头、SSE 也不会被当 JSON 解析 —— 于是走
``/v1/chat/stream`` 的请求在每日配额里**永远是 0**，成本闸门形同虚设。

修复思路：流结束时由业务侧按字符构成粗估 Token 并写入共享的 ``QuotaService``。
这里锁死三件事：估算规则、记账旁路的健壮性、两条聊天链路确实记上了。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.chat as chat
from dependencies import get_current_user
from middleware import rate_limit_asgi
from services.quota_service import InMemoryBackend, QuotaService


@pytest.fixture()
def quota():
    """干净的共享配额服务，并把用例跑完后的全局状态还原。"""
    service = QuotaService(
        backend=InMemoryBackend(), daily_token_limit=1_000_000, ip_limit=1_000_000
    )
    previous = rate_limit_asgi.shared_quota_service()
    rate_limit_asgi.set_shared_quota_service(service)
    try:
        yield service
    finally:
        rate_limit_asgi.set_shared_quota_service(previous)


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    monkeypatch.setattr(database, "get_user_state", lambda user: {})
    app = FastAPI()
    app.include_router(chat.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester",
        "uid": "u-tester",
        "role": "user",
    }
    return TestClient(app)


# ---------------- 估算规则 ----------------
def test_estimate_pure_chinese_counts_one_per_char():
    assert chat.estimate_tokens("你好世界") == 4


def test_estimate_ascii_counts_one_per_four_chars():
    assert chat.estimate_tokens("abcd") == 1
    assert chat.estimate_tokens("abcdefgh") == 2


def test_estimate_is_additive_and_empty_safe():
    assert chat.estimate_tokens("", None) == 0
    assert chat.estimate_tokens("你好", "abcd") == 3


def test_estimate_mixed_text():
    # 4 个汉字 + 8 个 ASCII = 4 + 2 = 6
    assert chat.estimate_tokens("历史记忆 abcd efgh") == 6


# ---------------- 记账旁路 ----------------
def test_bill_tokens_records_usage(quota):
    assert chat._bill_tokens("u1", "你好世界", "abcd") == 5
    assert quota.get_token_usage("u1") == 5


def test_bill_tokens_without_uid_is_noop(quota):
    assert chat._bill_tokens(None, "你好") == 0
    assert quota.get_token_usage("") == 0


def test_bill_tokens_swallows_backend_errors(monkeypatch, quota):
    def boom(*_args, **_kwargs):
        raise RuntimeError("数据库挂了")

    monkeypatch.setattr(quota, "record_token_usage", boom)
    assert chat._bill_tokens("u2", "你好") == 0  # 计费失败不影响调用方


# ---------------- 两条聊天链路 ----------------
async def _fake_stream(messages, tools, sink):
    yield {"type": "content", "content": "你好"}
    yield {"type": "content", "content": "，世界"}
    sink["finish_reason"] = "stop"


def test_stream_chat_records_tokens(client, monkeypatch, quota):
    monkeypatch.setattr(chat, "_stream_upstream", _fake_stream)
    with client.stream("POST", "/v1/chat/stream", json={"message": "最近怎么样"}) as resp:
        body = "".join(resp.iter_text())
    assert "你好" in body
    assert '"type": "done"' in body.replace("'", '"') or "done" in body

    used = quota.get_token_usage("u-tester")
    # 输入 5 字 ≈ 5，输出 5 字 ≈ 5
    assert used >= 8


def test_non_stream_chat_records_tokens(client, monkeypatch, quota):
    monkeypatch.setattr(
        chat, "_deepseek_chat", lambda messages, deep_thinking=False: {"reply": "好的", "thought": ""}
    )
    resp = client.post("/v1/chat", json={"message": "你好", "mode": "direct"})
    assert resp.status_code == 200
    assert quota.get_token_usage("u-tester") >= 3


def test_shared_quota_service_is_cached():
    first = rate_limit_asgi.shared_quota_service()
    assert rate_limit_asgi.shared_quota_service() is first

import asyncio


# ---------------- 上游 usage 优先（本次补的） ----------------
def test_upstream_total_tokens_reads_total_tokens():
    assert chat._upstream_total_tokens({"total_tokens": 1234}) == 1234
    assert chat._upstream_total_tokens({"totalTokens": 88}) == 88


def test_upstream_total_tokens_sums_prompt_and_completion():
    assert chat._upstream_total_tokens({"prompt_tokens": 30, "completion_tokens": 12}) == 42


def test_upstream_total_tokens_rejects_junk():
    for junk in (None, {}, [], "abc", 3.5, {"total_tokens": "abc"}, {"total_tokens": -5},
                 {"total_tokens": True}, {"prompt_tokens": None, "completion_tokens": None}):
        assert chat._upstream_total_tokens(junk) == 0, junk


def test_bill_tokens_prefers_upstream_usage(quota):
    """上游给的数字是权威计量，比本地估算更该被记账。"""
    assert chat._bill_tokens("u-up", "你好", upstream_tokens=999) == 999
    assert quota.get_token_usage("u-up") == 999


def test_bill_tokens_falls_back_when_upstream_missing(quota):
    assert chat._bill_tokens("u-fb", "你好", upstream_tokens=0) == 2
    assert quota.get_token_usage("u-fb") == 2


def test_non_stream_billing_uses_upstream_usage(client, monkeypatch, quota):
    monkeypatch.setattr(
        chat,
        "_deepseek_chat",
        lambda messages, deep_thinking=False: {"reply": "好的", "thought": "", "usage": {"total_tokens": 500}},
    )
    resp = client.post("/v1/chat", json={"message": "你好", "mode": "direct"})
    assert resp.status_code == 200
    assert quota.get_token_usage("u-tester") == 500


async def _fake_stream_with_usage(messages, tools, sink):
    yield {"type": "content", "content": "你好"}
    sink["usage"] = {"total_tokens": 777}


def test_stream_billing_uses_upstream_usage(client, monkeypatch, quota):
    monkeypatch.setattr(chat, "_stream_upstream", _fake_stream_with_usage)
    with client.stream("POST", "/v1/chat/stream", json={"message": "最近怎么样"}) as resp:
        "".join(resp.iter_text())
    assert quota.get_token_usage("u-tester") == 777


class _FakeResp:
    status_code = 200
    encoding = "utf-8"

    def __init__(self, lines):
        self._lines = lines

    def iter_lines(self, decode_unicode=True):
        return iter(self._lines)

    def close(self):
        pass


def test_stream_upstream_captures_usage_frame(monkeypatch):
    """上游把 usage 塞在 choices 为空的尾帧里时，要能捡出来（不能因为没 choices 就丢）。"""
    frames = [
        'data: {"choices":[{"delta":{"content":"你好"},"finish_reason":null}]}',
        'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}',
        "data: [DONE]",
    ]
    monkeypatch.setattr(chat, "_use_robust_adapter", lambda: False)
    monkeypatch.setattr(chat, "_open_upstream", lambda messages, tools: _FakeResp(frames))

    async def run():
        sink = {}
        events = [e async for e in chat._stream_upstream([{"role": "user", "content": "hi"}], None, sink)]
        return sink, events

    sink, events = asyncio.run(run())
    assert sink["usage"]["total_tokens"] == 15
    assert [e["type"] for e in events] == ["content"]


def test_bill_tokens_logs_drift_when_upstream_differs(quota, caplog):
    """上游数字和本地估算不同时要留痕，方便日后调估算系数。"""
    import logging

    with caplog.at_level(logging.INFO, logger=chat.logger.name):
        chat._bill_tokens("u-drift", "你好", upstream_tokens=9)
    assert any("token 计量" in r.getMessage() for r in caplog.records)


def test_cancel_mid_stream_still_bills(monkeypatch, quota):
    """开了流立刻断开，也不能白嫖额度：已经吐出去的字照样记账。"""
    import asyncio

    import schemas

    async def slow_stream(messages, tools, sink):
        yield {"type": "content", "content": "这段已经发出去了"}
        await asyncio.sleep(30)  # 模拟上游还在慢慢吐

    monkeypatch.setattr(chat, "_stream_upstream", slow_stream)
    monkeypatch.setattr(chat, "_build_stream_messages", _fake_build)
    monkeypatch.setattr(chat.past_memory_svc, "enqueue_turn", lambda *a, **k: True)

    req = schemas.ChatRequest(message="随便问问", mode="direct")

    async def consume():
        async for _ in chat._chat_events(req, "tester", "u-cancel"):
            pass

    async def scenario():
        task = asyncio.create_task(consume())
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(scenario())
    assert quota.get_token_usage("u-cancel") > 0


async def _fake_build(req, username, uid=None):
    return [{"role": "user", "content": req.message}], {"web_results": None}
