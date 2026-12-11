"""新增实用工具（date-diff / random-image / avatar）的契约与 fail-safe。"""

import pytest

from services import tool_service


def _fake_resp(status_code=200, payload=None, content=b"", content_type="application/json"):
    class _R:
        def __init__(self, sc, p, c, ct):
            self.status_code = sc
            self._p = p
            self.content = c
            self._ct = ct

        def json(self):
            return self._p

        @property
        def headers(self):
            return {"Content-Type": self._ct}

    return _R(status_code, payload, content, content_type)


def _patch(monkeypatch, *, configured=True, resp=None):
    monkeypatch.setattr(tool_service, "platform_ready", lambda: configured)
    if resp is not None:
        monkeypatch.setattr(tool_service.requests, "post", lambda *a, **k: resp)
        monkeypatch.setattr(tool_service.requests, "get", lambda *a, **k: resp)


# ---- date_diff ----
def test_date_diff_empty():
    r = tool_service.date_diff("   ", "2026-01-01")
    assert r["code"] == 400


def test_date_diff_success(monkeypatch):
    _patch(monkeypatch, resp=_fake_resp(200, {"days": 3, "hours": 12}))
    r = tool_service.date_diff("2026-01-01 00:00", "2026-01-04 12:00")
    assert r["code"] == 0
    assert r["data"]["days"] == 3


def test_date_diff_upstream_fail(monkeypatch):
    _patch(monkeypatch, resp=_fake_resp(500, {}))
    r = tool_service.date_diff("2026-01-01", "2026-01-02")
    assert r["code"] != 0


# ---- random_image ----
def test_random_image_not_configured(monkeypatch):
    _patch(monkeypatch, configured=False)
    r = tool_service.resolve_random_image()
    assert r["code"] == 503


def test_random_image_redirect(monkeypatch):
    _patch(monkeypatch, resp=_fake_resp(200, {"url": "https://cdn.example.com/x.jpg"}))
    r = tool_service.resolve_random_image()
    assert r["kind"] == "redirect" and r["url"].startswith("https://")


def test_random_image_bytes(monkeypatch):
    resp = _fake_resp(200, content=b"\xff\xd8\xff", content_type="image/jpeg")
    _patch(monkeypatch, resp=resp)
    r = tool_service.resolve_random_image()
    assert r["kind"] == "image" and r["content_type"] == "image/jpeg"


# ---- avatar ----
def test_avatar_invalid_email():
    r = tool_service.build_gravatar("not-an-email")
    assert r["code"] == 400


def test_avatar_valid():
    r = tool_service.build_gravatar("Alice.Example@Gmail.com")
    assert "url" in r and "gravatar.com/avatar/" in r["url"]


# ---- 基址推导修复（UApiPro 现状：TOOLS_API_BASE_URL 含 /api/v1）----
def test_strip_api_suffix_variants():
    from services.tool_service import _strip_api_suffix
    assert _strip_api_suffix("https://uapis.cn/api/v1") == "https://uapis.cn"
    assert _strip_api_suffix("https://host/api") == "https://host"
    assert _strip_api_suffix("https://host") == "https://host"
    assert _strip_api_suffix("https://host/") == "https://host"


def test_derive_profanity_base_strips_v1(monkeypatch):
    monkeypatch.setattr(tool_service.Config, "TOOLS_API_BASE_URL", "https://uapis.cn/api/v1")
    assert tool_service._derive_profanity_base() == "https://uapis.cn"


def test_answerbook_url_no_double_api_v1(monkeypatch):
    """答案之书等接口经 _derive_profanity_base 拼出的 URL 不得出现 /api/v1/api/v1。"""
    monkeypatch.setattr(tool_service.Config, "TOOLS_API_BASE_URL", "https://uapis.cn/api/v1")
    monkeypatch.setattr(tool_service, "platform_ready", lambda: True)
    captured = {}

    def _fake_get(url, **k):
        captured["url"] = url
        raise tool_service.requests.RequestException("captured url only")

    monkeypatch.setattr(tool_service.requests, "get", _fake_get)
    tool_service.ask_answerbook("test")
    assert captured["url"] == "https://uapis.cn/api/v1/answerbook/ask"


# ---- 请求体格式修复（UApiPro 真实契约）----
def test_normalize_datetime():
    assert tool_service._normalize_datetime("2026-01-01T00:00") == "2026-01-01 00:00:00"
    assert tool_service._normalize_datetime("2026-01-01T08:30") == "2026-01-01 08:30:00"
    assert tool_service._normalize_datetime("2026-01-01 08:30:00") == "2026-01-01 08:30:00"
    assert tool_service._normalize_datetime("2026-01-01") == "2026-01-01"


def test_map_uapipro_lang():
    assert tool_service._map_uapipro_lang("zh") == "中文"
    assert tool_service._map_uapipro_lang("zh-CN") == "中文"
    assert tool_service._map_uapipro_lang("中文") == "中文"
    assert tool_service._map_uapipro_lang("en") == "英文"
    assert tool_service._map_uapipro_lang("english") == "英文"
    assert tool_service._map_uapipro_lang("garbage") == "中文"   # 默认目标语言中文


def test_date_diff_sends_normalized_body(monkeypatch):
    """date-diff 必须把 datetime-local 的 'T' 格式规范为 UApiPro 接受的空格格式。"""
    monkeypatch.setattr(tool_service, "platform_ready", lambda: True)
    captured = {}

    def _fake_post(url, **k):
        captured["json"] = k.get("json")
        raise tool_service.requests.RequestException("captured")

    monkeypatch.setattr(tool_service.requests, "post", _fake_post)
    tool_service.date_diff("2026-01-01T00:00", "2026-02-01T12:00")
    assert captured["json"]["start_date"] == "2026-01-01 00:00:00"
    assert captured["json"]["end_date"] == "2026-02-01 12:00:00"
