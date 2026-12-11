"""tool_service 的线程级 Session 复用（省掉每次调用重新握手 TLS 的 200~300ms）。

注意这里断言的是 ``_CompatSession``：它包着真正的 ``requests.Session`` 做连接池复用，
同时在对 ``requests.post`` / ``requests.get`` 被打补丁时让位给补丁（见模块内说明）。
"""
import threading

import pytest
import requests

from services import tool_service as ts


def test_session_is_reused_within_thread():
    ts.reset_sessions()
    first = ts._session()
    second = ts._session()
    assert first is second
    assert isinstance(first, ts._CompatSession)
    assert isinstance(first._sess, requests.Session)
    assert first._sess.trust_env is False
    ts.reset_sessions()


def test_each_thread_gets_its_own_session():
    ts.reset_sessions()
    main_session = ts._session()
    seen = {}

    def worker():
        seen["session"] = ts._session()
        seen["reused"] = ts._session() is seen["session"]
        ts.reset_sessions()

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    assert seen["session"] is not main_session
    assert seen["reused"] is True
    ts.reset_sessions()


def test_reset_sessions_closes_and_rebuilds(monkeypatch):
    ts.reset_sessions()
    old = ts._session()
    closed = {"called": False}

    class Spy:
        def close(self):
            closed["called"] = True

    old._sess = Spy()  # type: ignore[assignment]
    ts.reset_sessions()
    assert closed["called"] is True
    new = ts._session()
    assert new is not old
    ts.reset_sessions()


def test_reset_sessions_without_session_is_noop():
    ts.reset_sessions()
    ts.reset_sessions()  # 第二次没有会话也不该抛
    assert ts._session() is not None
    ts.reset_sessions()


def test_streaming_post_uses_thread_session(monkeypatch):
    class FakeSession:
        def __init__(self):
            self.calls = []

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return "resp"

    fake = FakeSession()
    monkeypatch.setattr(ts, "_session", lambda: fake)
    assert ts._streaming_post("https://example.test/x", stream=True) == "resp"
    assert fake.calls == [("https://example.test/x", {"stream": True})]


def test_profanity_remote_goes_through_session(monkeypatch):
    """敏感词检测必须走会话复用；顺手确认请求体与超时没被改动。"""
    calls = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"data": {"hit": False, "words": []}}

    class FakeSession:
        def post(self, url, **kwargs):
            calls["url"] = url
            calls["kwargs"] = kwargs
            return FakeResponse()

    monkeypatch.setattr(ts, "_session", lambda: FakeSession())
    monkeypatch.setattr(ts, "platform_ready", lambda: True)
    monkeypatch.setattr(ts, "_auth", lambda: ({}, {}))
    monkeypatch.setattr(ts, "_parse_profanity_hit", lambda payload: (False, []))

    hit, words = ts._profanity_remote("测试内容")
    assert (hit, words) == (False, [])
    assert calls["url"].endswith("/api/v1/text/profanitycheck")
    assert calls["kwargs"]["json"] == {"text": "测试内容"}
    assert isinstance(calls["kwargs"]["timeout"], int)


def test_patched_module_level_post_wins_over_pool(monkeypatch):
    """测试垫片：仓库里 6 个测试文件直接 monkeypatch requests.post，必须仍然生效。"""
    ts.reset_sessions()
    sent = {}

    def fake_post(url, **kwargs):
        sent["url"] = url
        return "patched"

    monkeypatch.setattr(requests, "post", fake_post)
    assert ts._session().post("https://example.test/y", json={}) == "patched"
    assert sent["url"] == "https://example.test/y"
    ts.reset_sessions()


@pytest.fixture(autouse=True)
def _clean_sessions():
    yield
    ts.reset_sessions()
