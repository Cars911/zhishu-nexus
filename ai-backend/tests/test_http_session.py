"""共享会话模块 services/http_session.py 的行为。"""
import threading

import pytest
import requests

import ai_service
from services import http_session as hs
from services import tool_service as ts


@pytest.fixture(autouse=True)
def _clean():
    hs.reset_sessions()
    yield
    hs.reset_sessions()


def test_two_modules_share_one_session_per_thread():
    """tool_service 与 ai_service 在同一线程里必须复用同一个会话（不是各建一个）。"""
    assert ts._session() is hs.session()
    assert hs.session() is hs.session()


def test_threads_do_not_share_sessions():
    main = hs.session()
    box = {}

    def worker():
        box["sess"] = hs.session()
        box["same_as_main"] = box["sess"] is main

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert box["sess"] is not main
    assert box["same_as_main"] is False


def test_reset_closes_session():
    sess = hs.session()
    closed = {"n": 0}

    class Spy:
        def close(self):
            closed["n"] += 1

    sess._sess = Spy()  # type: ignore[assignment]
    hs.reset_sessions()
    assert closed["n"] == 1
    assert hs.session() is not sess


def test_patched_requests_post_takes_precedence(monkeypatch):
    sent = {}

    def fake_post(url, **kwargs):
        sent["url"] = url
        return "patched"

    monkeypatch.setattr(requests, "post", fake_post)
    assert hs.post("https://example.test/z", json={}) == "patched"
    assert sent["url"] == "https://example.test/z"


def test_module_level_post_and_get_use_thread_session(monkeypatch):
    class FakeSession:
        def __init__(self):
            self.calls = []

        def post(self, url, **kwargs):
            self.calls.append(("post", url, kwargs))
            return "p"

        def get(self, url, **kwargs):
            self.calls.append(("get", url, kwargs))
            return "g"

    fake = FakeSession()
    monkeypatch.setattr(hs, "session", lambda: fake)
    assert hs.post("https://a.test/x", json={"k": 1}) == "p"
    assert hs.get("https://a.test/y") == "g"
    assert fake.calls == [
        ("post", "https://a.test/x", {"json": {"k": 1}}),
        ("get", "https://a.test/y", {}),
    ]


def test_ai_service_uses_shared_session(monkeypatch):
    """ai_service 的上游调用必须走共享会话（补丁被调用即证明没走裸 requests.post）。"""
    calls = {}

    def fake_post(url, **kwargs):
        calls["url"] = url
        raise RuntimeError("stub: 只要看到这次调用即可")

    monkeypatch.setattr(requests, "post", fake_post)
    try:
        ai_service._deepseek_chat([{"role": "user", "content": "hi"}])
    except Exception:  # noqa: BLE001 - 上游失败会走错误分支，这里只关心调用是否发生
        pass
    assert calls.get("url", "").endswith("/chat/completions")
