"""敏感词拦截：check_profanity 的 fail-open 与本地兜底，以及 forum 网关 helper。

核心契约
--------
* 远端命中 -> 拦截（source="remote"）；
* 远端超时 / 网络异常 / 非 2xx / 格式异常 -> 不阻塞，本地兜底 -> 仍不可用则放行；
* 总开关关闭 -> 永远放行。
"""

import pytest

from services import tool_service


def _patch(monkeypatch, *, enabled=True, timeout=3, local_words="", remote=None):
    monkeypatch.setattr(tool_service.Config, "PROFANITY_ENABLED", enabled)
    monkeypatch.setattr(tool_service.Config, "PROFANITY_TIMEOUT", timeout)
    monkeypatch.setattr(tool_service.Config, "PROFANITY_LOCAL_FALLBACK_ENABLED", True)
    monkeypatch.setattr(tool_service.Config, "PROFANITY_LOCAL_WORDS", local_words)
    monkeypatch.setattr(tool_service, "platform_ready", lambda: True)
    if remote is not None:
        monkeypatch.setattr(tool_service, "_profanity_remote", lambda text: remote)


def test_remote_hit_blocks(monkeypatch):
    _patch(monkeypatch, remote=(True, ["脏话x"]))
    r = tool_service.check_profanity("这是一段含脏话x的内容")
    assert r.hit is True and r.source == "remote" and r.words == ["脏话x"]


def test_remote_clean_passes(monkeypatch):
    _patch(monkeypatch, remote=(False, []))
    r = tool_service.check_profanity("这是正常内容")
    assert r.hit is False and r.source == "remote"


def test_remote_timeout_falls_back_to_local(monkeypatch):
    _patch(monkeypatch, local_words="违禁词abc")
    monkeypatch.setattr(
        tool_service.requests, "post",
        lambda *a, **k: (_ for _ in ()).throw(tool_service.requests.Timeout("t")),
    )
    r = tool_service.check_profanity("这里包含违禁词abc")
    assert r.hit is True and r.source == "local_fallback"


def test_remote_500_passes_when_no_local_words(monkeypatch):
    _patch(monkeypatch, local_words="")

    class _Resp:
        status_code = 500

    monkeypatch.setattr(tool_service.requests, "post", lambda *a, **k: _Resp())
    r = tool_service.check_profanity("这里没有任何命中")
    assert r.hit is False and r.source == "open"


def test_remote_failure_without_local_words_passes(monkeypatch):
    _patch(monkeypatch, local_words="")
    monkeypatch.setattr(
        tool_service, "_profanity_remote",
        lambda text: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    r = tool_service.check_profanity("这里没有任何命中")
    assert r.hit is False and r.source == "open"


def test_disabled_switch_always_passes(monkeypatch):
    _patch(monkeypatch, enabled=False, remote=(True, ["x"]))
    r = tool_service.check_profanity("任何内容")
    assert r.hit is False and r.source == "open"


def test_empty_text_passes(monkeypatch):
    _patch(monkeypatch, remote=(True, ["x"]))
    r = tool_service.check_profanity("   ")
    assert r.hit is False and r.source == "open"


def test_parse_profanity_hit_variants():
    assert tool_service._parse_profanity_hit({"hit": True})[0] is True
    assert tool_service._parse_profanity_hit({"data": {"blocked": True}})[0] is True
    assert tool_service._parse_profanity_hit({"words": ["a", "b"]})[0] is True
    assert tool_service._parse_profanity_hit({"hit": False})[0] is False
    assert tool_service._parse_profanity_hit({"code": 0})[0] is False


def test_derive_profanity_base_strips_api_suffix():
    tool_service.Config.TOOLS_API_BASE_URL = "https://example.com/api"
    assert tool_service._derive_profanity_base() == "https://example.com"


def test_forum_helper_raises_400_on_hit(monkeypatch):
    from fastapi import HTTPException

    import routers.forum as forum

    monkeypatch.setattr(
        tool_service, "check_profanity",
        lambda text: tool_service.ProfanityResult(True, ["x"], "remote", None),
    )
    with pytest.raises(HTTPException) as exc:
        forum._require_no_profanity("测试内容", "帖子")
    assert exc.value.status_code == 400
    assert "敏感词" in exc.value.detail


def test_forum_helper_passes_when_clean(monkeypatch):
    import routers.forum as forum

    monkeypatch.setattr(
        tool_service, "check_profanity",
        lambda text: tool_service.ProfanityResult(False, [], "remote", None),
    )
    # 不应抛出任何异常
    forum._require_no_profanity("正常内容", "评论")
