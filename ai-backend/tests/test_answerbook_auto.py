"""答案之书代理：ask_answerbook 的契约与 fail-safe。"""

import pytest

from services import tool_service


def _fake_resp(status_code=200, payload=None):
    class _R:
        def __init__(self, sc, p):
            self.status_code = sc
            self._p = p or {}

        def json(self):
            return self._p

    return _R(status_code, payload)


def _patch(monkeypatch, *, configured=True, resp=None):
    monkeypatch.setattr(tool_service, "platform_ready", lambda: configured)
    if resp is not None:
        monkeypatch.setattr(tool_service.requests, "get", lambda *a, **k: resp)


def test_empty_question_rejected():
    r = tool_service.ask_answerbook("   ")
    assert r["code"] == 400 and "问题" in r["msg"]


def test_success_returns_unified_format(monkeypatch):
    _patch(monkeypatch, resp=_fake_resp(200, {"question": "会发财吗", "answer": "时机未到"}))
    r = tool_service.ask_answerbook("会发财吗")
    assert r["code"] == 0
    assert r["data"]["question"] == "会发财吗"
    assert r["data"]["answer"] == "时机未到"


def test_answer_fallback_to_content(monkeypatch):
    _patch(monkeypatch, resp=_fake_resp(200, {"data": {"content": "保持冷静"}}))
    r = tool_service.ask_answerbook("怎么办")
    assert r["code"] == 0
    assert r["data"]["answer"] == "保持冷静"


def test_remote_500_fails_open(monkeypatch):
    _patch(monkeypatch, resp=_fake_resp(500, {}))
    r = tool_service.ask_answerbook("问题")
    assert r["code"] != 0


def test_remote_timeout_fails_open(monkeypatch):
    _patch(monkeypatch)

    def boom(*a, **k):
        raise tool_service.requests.Timeout("t")

    monkeypatch.setattr(tool_service.requests, "get", boom)
    r = tool_service.ask_answerbook("问题")
    assert r["code"] != 0


def test_not_configured_fails(monkeypatch):
    _patch(monkeypatch, configured=False)
    r = tool_service.ask_answerbook("问题")
    assert r["code"] == 503
