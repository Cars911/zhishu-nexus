"""services/tool_service.py 分支补充测试（只加测试，不改生产逻辑）。

覆盖点集中在三类此前没有真实用例触达的路径：
1. 启动自检 / 参数清洗 / 缓存 / 熔断 / 单飞锁的异常与边界；
2. 上游 HTTP 的 401 / 429 / 4xx / 超时 / 网络异常 / 非 JSON / 业务错误码；
3. 免费工具（答案之书、时间差、随机图、头像、流式翻译）的失败与降级分支。

全部离线：requests 一律用假实现替换，数据库指向 tmp_path。
"""
import asyncio
import json
import logging

import pytest
import requests

import database
from config import Config
from services import tool_service as ts


# ---------------------------------------------------------------------------
# 夹具：隔离 SQLite，并把平台配置改成"已就绪"的假地址
# ---------------------------------------------------------------------------
@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "tools.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(ts, "_TABLES_READY", set())
    monkeypatch.setattr(Config, "TOOLS_API_KEY", "unit-test-key")
    monkeypatch.setattr(Config, "TOOLS_API_BASE_URL", "https://api.fake.test/api")
    monkeypatch.setattr(Config, "TOOLS_AUTH_MODE", "x-api-key")
    monkeypatch.setattr(Config, "TOOLS_DAILY_CALL_LIMIT", 100)
    monkeypatch.setattr(ts, "platform_ready", lambda: True)
    return monkeypatch


class _Resp:
    """requests.Response 的最小替身。"""

    def __init__(self, status=200, payload=None, content=b"", ctype="application/json",
                 js_error=False):
        self.status_code = status
        self._payload = payload
        self._js_error = js_error
        self.content = content
        self.encoding = ""
        self.headers = {"Content-Type": ctype}

    def json(self):
        if self._js_error:
            raise ValueError("not json")
        return self._payload


# ---------------------------------------------------------------------------
# 启动自检：禁接能力之外的两种非法声明
# ---------------------------------------------------------------------------
def test_assert_specs_rejects_high_cost(monkeypatch):
    bad = dict(ts.TOOL_SPECS)
    bad["expensive"] = ts.ToolSpec("expensive", "/misc/expensive", 60, (), 11)
    monkeypatch.setattr(ts, "TOOL_SPECS", bad)
    with pytest.raises(RuntimeError, match="积分消耗过高"):
        ts._assert_specs_safe()


def test_assert_specs_rejects_relative_path(monkeypatch):
    bad = dict(ts.TOOL_SPECS)
    bad["relative"] = ts.ToolSpec("relative", "misc/relative", 60)
    monkeypatch.setattr(ts, "TOOL_SPECS", bad)
    with pytest.raises(RuntimeError, match="必须以 / 开头"):
        ts._assert_specs_safe()


# ---------------------------------------------------------------------------
# 缓存：陈旧过期与损坏 payload
# ---------------------------------------------------------------------------
def _seed_cache(key, payload_text, now, expires_at, stale_until):
    conn = ts._conn()
    try:
        conn.execute(
            "INSERT INTO tool_cache (cache_key, tool, params, payload, fetched_at,"
            " expires_at, stale_until, hit_count) VALUES (?, ?, '{}', ?, ?, ?, ?, 0)",
            (key, "weather", payload_text, now - 10, expires_at, stale_until),
        )
        conn.commit()
    finally:
        conn.close()


def test_cache_get_returns_none_when_stale_window_closed(env):
    import time

    now = int(time.time())
    _seed_cache("k:expired", '{"a":1}', now, now - 100, now - 50)
    assert ts._cache_get("k:expired", now) is None


def test_cache_get_returns_none_on_corrupt_payload(env):
    import time

    now = int(time.time())
    # 新鲜但 payload 不是合法 JSON（历史脏数据 / 手工改库）
    _seed_cache("k:corrupt", "{not-json", now, now + 600, now + 600)
    assert ts._cache_get("k:corrupt", now) is None


# ---------------------------------------------------------------------------
# 日熔断：数据库异常必须 fail-safe 返回 False
# ---------------------------------------------------------------------------
class _BrokenConn:
    def execute(self, *a, **k):
        raise RuntimeError("db down")

    def rollback(self):
        self.rolled_back = True

    def commit(self):
        pass

    def close(self):
        pass


def test_consume_quota_fail_safe_on_db_error(env, monkeypatch):
    conn = _BrokenConn()
    monkeypatch.setattr(ts, "_conn", lambda: conn)
    assert ts._consume_quota("weather") is False
    assert getattr(conn, "rolled_back", False) is True


# ---------------------------------------------------------------------------
# 单飞锁：字典超上限后清空重建
# ---------------------------------------------------------------------------
def test_lock_for_resets_oversized_registry(monkeypatch):
    oversized = {f"k{i}": __import__("threading").Lock() for i in range(513)}
    monkeypatch.setattr(ts, "_LOCKS", oversized)
    lock = ts._lock_for("fresh-key")
    assert lock is not None
    assert "fresh-key" in ts._LOCKS
    assert len(ts._LOCKS) < 513


# ---------------------------------------------------------------------------
# URL 拼接：越界必须拒绝
# ---------------------------------------------------------------------------
def test_build_url_rejects_out_of_scope_base():
    # userinfo 注入（base@evil）：拼接后 hostname 会变成 evil.test，
    # 正是该守卫要拦的越界形态。
    with pytest.raises(ValueError, match="越界"):
        ts._build_url("@evil.test/steal", "https://api.fake.test")


# ---------------------------------------------------------------------------
# 鉴权：自定义请求头名称
# ---------------------------------------------------------------------------
def test_auth_custom_header_name(monkeypatch):
    monkeypatch.setattr(Config, "TOOLS_API_KEY", "secret")
    monkeypatch.setattr(Config, "TOOLS_AUTH_MODE", "x-api-key")
    monkeypatch.setattr(Config, "TOOLS_AUTH_HEADER", "X-Custom-Key")
    headers, query = ts._auth()
    assert headers["X-Custom-Key"] == "secret"
    assert "Authorization" not in headers
    assert query == {}


# ---------------------------------------------------------------------------
# 包络解包 / 业务错误识别：非 dict 输入
# ---------------------------------------------------------------------------
def test_unwrap_passes_non_dict_through():
    assert ts._unwrap("plain") == "plain"
    assert ts._unwrap([1, 2]) == [1, 2]


def test_business_error_ignores_non_dict():
    assert ts._business_error("oops") == ""
    assert ts._business_error(None) == ""


# ---------------------------------------------------------------------------
# _request：白名单、地址非法、各种 HTTP 状态
# ---------------------------------------------------------------------------
def test_request_rejects_path_outside_whitelist(env):
    up = ts._request("/etc/passwd", tool="weather")
    assert up.code == ts.CODE_BAD_REQUEST


def test_request_rejects_illegal_base(env, monkeypatch):
    monkeypatch.setattr(ts, "_build_url", lambda path, base=None: (_ for _ in ()).throw(ValueError()))
    up = ts._request("/misc/weather", tool="weather")
    assert up.code == ts.CODE_BAD_REQUEST
    assert "配置非法" in up.msg


@pytest.mark.parametrize(
    "side_effect,expected",
    [
        (__import__("requests").Timeout("slow"), ts.CODE_UPSTREAM_TIMEOUT),
        (__import__("requests").ConnectionError("boom"), ts.CODE_UPSTREAM_ERROR),
    ],
)
def test_request_handles_transport_errors(env, monkeypatch, side_effect, expected):
    def boom(*a, **k):
        raise side_effect

    monkeypatch.setattr(ts.requests, "request", boom)
    up = ts._request("/misc/weather", tool="weather", params={"city": "北京"})
    assert up.code == expected


@pytest.mark.parametrize(
    "status,expected",
    [
        (401, ts.CODE_UPSTREAM_ERROR),
        (403, ts.CODE_UPSTREAM_ERROR),
        (429, ts.CODE_QUOTA_EXCEEDED),
        (500, ts.CODE_UPSTREAM_ERROR),
    ],
)
def test_request_maps_http_status(env, monkeypatch, status, expected):
    monkeypatch.setattr(ts.requests, "request", lambda *a, **k: _Resp(status=status, payload={}))
    up = ts._request("/misc/weather", tool="weather")
    assert up.code == expected


def test_request_rejects_non_json_body(env, monkeypatch):
    monkeypatch.setattr(
        ts.requests, "request", lambda *a, **k: _Resp(payload=None, js_error=True)
    )
    up = ts._request("/misc/weather", tool="weather")
    assert up.code == ts.CODE_UPSTREAM_ERROR
    assert "格式异常" in up.msg


# ---------------------------------------------------------------------------
# 字段归一化
# ---------------------------------------------------------------------------
def test_extract_word_from_plain_string():
    assert ts._extract_word("  apple  ") == "apple"


def test_extract_word_from_words_list_of_strings():
    assert ts._extract_word({"words": ["banana", "cherry"]}) == "banana"


def test_extract_word_from_words_list_of_dicts():
    assert ts._extract_word({"words": [{"word": "  durian "}]}) == "durian"
    assert ts._extract_word({"words": [{"name": "elderberry"}]}) == "elderberry"


def test_extract_word_returns_empty_for_unknown_shape():
    assert ts._extract_word({"foo": 1}) == ""
    assert ts._extract_word(123) == ""


def test_extract_text_handles_string_and_list():
    assert ts._extract_text("  hello  ") == "hello"
    assert ts._extract_text([{"text": "a"}, {"words": "b"}, {"content": "c"}, "skip"]) == "a\nb\nc"


def test_extract_text_returns_empty_for_empty_dict():
    assert ts._extract_text({}) == ""


def test_extract_text_recurses_into_words_result_list():
    assert ts._extract_text({"words_result": [{"words": "第一行"}]}) == "第一行"


def test_normalize_results_returns_empty_for_scalar():
    assert ts._normalize_results("nope") == []


def test_normalize_results_skips_non_dict_items():
    out = ts._normalize_results([{"title": "a", "url": "u"}, "bad", 42], limit=5)
    assert len(out) == 1
    assert out[0]["title"] == "a"


# ---------------------------------------------------------------------------
# 组合工具：每日一词的三种失败
# ---------------------------------------------------------------------------
def _up(code, msg="ok", payload=None):
    return ts._Upstream(code, msg, payload)


def test_fetch_daily_word_returns_first_failure(env, monkeypatch):
    monkeypatch.setattr(ts, "_request", lambda *a, **k: _up(ts.CODE_UPSTREAM_TIMEOUT, "超时"))
    up = ts._fetch_daily_word(ts.TOOL_SPECS["daily_word"], {})
    assert up.code == ts.CODE_UPSTREAM_TIMEOUT


def test_fetch_daily_word_rejects_empty_word(env, monkeypatch):
    monkeypatch.setattr(ts, "_request", lambda *a, **k: _up(ts.CODE_OK, payload={"foo": 1}))
    up = ts._fetch_daily_word(ts.TOOL_SPECS["daily_word"], {})
    assert up.code == ts.CODE_UPSTREAM_ERROR
    assert "结构异常" in up.msg


def test_fetch_daily_word_returns_lookup_failure(env, monkeypatch):
    calls = []

    def fake(path, **kwargs):
        calls.append(path)
        if path == ts.COMPOSE_LOOKUP_PATH:
            return _up(ts.CODE_UPSTREAM_ERROR, "释义失败")
        return _up(ts.CODE_OK, payload={"words": ["apple"]})

    monkeypatch.setattr(ts, "_request", fake)
    up = ts._fetch_daily_word(ts.TOOL_SPECS["daily_word"], {})
    assert calls == ["/daily/word", ts.COMPOSE_LOOKUP_PATH]
    assert up.code == ts.CODE_UPSTREAM_ERROR


# ---------------------------------------------------------------------------
# 智能搜索 / OCR：上游失败与空结果
# ---------------------------------------------------------------------------
def test_search_aggregate_returns_empty_on_upstream_error(env, monkeypatch):
    monkeypatch.setattr(ts, "_request", lambda *a, **k: _up(ts.CODE_UPSTREAM_ERROR, "down"))
    assert ts.search_aggregate("python") == []


def test_search_aggregate_blank_query_short_circuits(env):
    assert ts.search_aggregate("   ") == []


def test_ocr_image_success_png_naming(env, monkeypatch):
    seen = {}

    def fake(path, **kwargs):
        seen.update(kwargs.get("body") or {})
        return _up(ts.CODE_OK, payload={"text": "识别结果"})

    monkeypatch.setattr(ts, "_request", fake)
    out = ts.ocr_image(b"\x89PNG", mime_type="image/png")
    assert out == {"ok": True, "text": "识别结果", "error": None}
    assert seen["image_name"].endswith(".png")


def test_ocr_image_upstream_failure(env, monkeypatch):
    monkeypatch.setattr(ts, "_request", lambda *a, **k: _up(ts.CODE_UPSTREAM_ERROR, "down"))
    out = ts.ocr_image(b"img")
    assert out["ok"] is False and out["error"] == "down"


def test_ocr_image_reports_no_text(env, monkeypatch):
    monkeypatch.setattr(ts, "_request", lambda *a, **k: _up(ts.CODE_OK, payload={}))
    out = ts.ocr_image(b"img")
    assert out["ok"] is False
    assert out["error"] == "未识别到文本"


# ---------------------------------------------------------------------------
# 壁纸同域下载：全部失败分支
# ---------------------------------------------------------------------------
class _StreamResp:
    def __init__(self, status=200, ctype="image/jpeg", chunks=(b"abc",)):
        self.status_code = status
        self.headers = {"Content-Type": ctype}
        self._chunks = chunks

    def iter_content(self, size):
        yield from self._chunks

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_wallpaper_download_raises_when_tool_fails(monkeypatch):
    monkeypatch.setattr(ts, "fetch_tool", lambda name: {"code": 502, "msg": "上游挂了"})
    with pytest.raises(RuntimeError, match="上游挂了"):
        ts.wallpaper_download()


def test_wallpaper_download_rejects_untrusted_host(monkeypatch):
    monkeypatch.setattr(
        ts, "fetch_tool",
        lambda name: {"code": 0, "msg": "ok", "data": {"image_url": "https://evil.test/a.jpg"}},
    )
    with pytest.raises(RuntimeError, match="域名"):
        ts.wallpaper_download()


def test_wallpaper_download_rejects_non_200(monkeypatch):
    monkeypatch.setattr(
        ts, "fetch_tool",
        lambda name: {"code": 0, "msg": "ok", "data": {"image_url": "https://cn.bing.com/a.jpg"}},
    )
    monkeypatch.setattr(ts.requests, "get", lambda *a, **k: _StreamResp(status=503))
    with pytest.raises(RuntimeError, match="HTTP 503"):
        ts.wallpaper_download()


def test_wallpaper_download_rejects_non_image(monkeypatch):
    monkeypatch.setattr(
        ts, "fetch_tool",
        lambda name: {"code": 0, "msg": "ok", "data": {"image_url": "https://cn.bing.com/a.jpg"}},
    )
    monkeypatch.setattr(ts.requests, "get", lambda *a, **k: _StreamResp(ctype="text/html"))
    with pytest.raises(RuntimeError, match="不是图片"):
        ts.wallpaper_download()


def test_wallpaper_download_rejects_oversized(monkeypatch):
    monkeypatch.setattr(
        ts, "fetch_tool",
        lambda name: {"code": 0, "msg": "ok", "data": {"image_url": "https://cn.bing.com/a.jpg"}},
    )
    monkeypatch.setattr(ts, "_WALLPAPER_MAX_BYTES", 4)
    monkeypatch.setattr(ts.requests, "get", lambda *a, **k: _StreamResp(chunks=(b"123", b"456")))
    with pytest.raises(RuntimeError, match="过大"):
        ts.wallpaper_download()


def test_wallpaper_download_wraps_request_exception(monkeypatch):
    monkeypatch.setattr(
        ts, "fetch_tool",
        lambda name: {"code": 0, "msg": "ok", "data": {"image_url": "https://cn.bing.com/a.jpg"}},
    )

    def boom(*a, **k):
        raise ts.requests.RequestException("dns")

    monkeypatch.setattr(ts.requests, "get", boom)
    with pytest.raises(RuntimeError, match="CDN 不可用"):
        ts.wallpaper_download()


# ---------------------------------------------------------------------------
# 敏感词检测：解析与远端异常
# ---------------------------------------------------------------------------
def test_extract_profanity_words_ignores_non_dict():
    assert ts._extract_profanity_words(["bad"]) == []


def test_extract_profanity_words_reads_dict_items():
    payload = {"words": [{"text": " 坏词 "}, {"name": "脏词"}, {"nope": 1}, "直词"]}
    assert ts._extract_profanity_words(payload) == ["坏词", "脏词", "直词"]


def test_parse_profanity_hit_ignores_non_dict():
    assert ts._parse_profanity_hit("nope") == (False, [])


def test_profanity_remote_network_exception(env, monkeypatch):
    def boom(*a, **k):
        raise ts.requests.RequestException("conn reset")

    monkeypatch.setattr(ts.requests, "post", boom)
    with pytest.raises(RuntimeError, match="网络异常"):
        ts._profanity_remote("测试")


def test_profanity_remote_invalid_json(env, monkeypatch):
    monkeypatch.setattr(ts.requests, "post", lambda *a, **k: _Resp(payload=None, js_error=True))
    with pytest.raises(RuntimeError, match="格式异常"):
        ts._profanity_remote("测试")


# ---------------------------------------------------------------------------
# 答案之书
# ---------------------------------------------------------------------------
def test_answerbook_invalid_json(env, monkeypatch):
    monkeypatch.setattr(ts.requests, "get", lambda *a, **k: _Resp(payload=None, js_error=True))
    r = ts.ask_answerbook("问题")
    assert r["code"] == ts.CODE_UPSTREAM_ERROR
    assert "格式异常" in r["msg"]


def test_answerbook_non_dict_payload(env, monkeypatch):
    monkeypatch.setattr(ts.requests, "get", lambda *a, **k: _Resp(payload=["x"]))
    r = ts.ask_answerbook("问题")
    assert r["code"] == ts.CODE_UPSTREAM_ERROR
    assert "结构异常" in r["msg"]


def test_answerbook_missing_answer(env, monkeypatch):
    monkeypatch.setattr(ts.requests, "get", lambda *a, **k: _Resp(payload={"question": "问"}))
    r = ts.ask_answerbook("问题")
    assert r["code"] == ts.CODE_UPSTREAM_ERROR
    assert "有效答案" in r["msg"]


# ---------------------------------------------------------------------------
# 时间差
# ---------------------------------------------------------------------------
def test_normalize_datetime_keeps_empty():
    assert ts._normalize_datetime("") == ""
    assert ts._normalize_datetime(None) == ""


def test_date_diff_not_configured(monkeypatch):
    monkeypatch.setattr(ts, "platform_ready", lambda: False)
    r = ts.date_diff("2026-01-01", "2026-01-02")
    assert r["code"] == ts.CODE_NOT_CONFIGURED


def test_date_diff_timeout(env, monkeypatch):
    def boom(*a, **k):
        raise ts.requests.Timeout("slow")

    monkeypatch.setattr(ts.requests, "post", boom)
    r = ts.date_diff("2026-01-01", "2026-01-02")
    assert r["code"] == ts.CODE_UPSTREAM_TIMEOUT


def test_date_diff_invalid_json(env, monkeypatch):
    monkeypatch.setattr(ts.requests, "post", lambda *a, **k: _Resp(payload=None, js_error=True))
    r = ts.date_diff("2026-01-01", "2026-01-02")
    assert r["code"] == ts.CODE_UPSTREAM_ERROR
    assert "格式异常" in r["msg"]


def test_date_diff_non_dict_payload(env, monkeypatch):
    monkeypatch.setattr(ts.requests, "post", lambda *a, **k: _Resp(payload=["x"]))
    r = ts.date_diff("2026-01-01", "2026-01-02")
    assert r["code"] == ts.CODE_UPSTREAM_ERROR
    assert "结构异常" in r["msg"]


# ---------------------------------------------------------------------------
# 随机图片 / 图片地址递归提取
# ---------------------------------------------------------------------------
def test_extract_image_url_handles_invalid_url():
    assert ts._extract_image_url("http://[::1") == ""


def test_extract_image_url_empty_list_returns_empty():
    assert ts._extract_image_url([]) == ""


def test_extract_image_url_walks_list_and_nested_dict():
    assert ts._extract_image_url(["", {"a": {"b": "https://img.test/1.png"}}]) == "https://img.test/1.png"
    assert ts._extract_image_url({"url": "ftp://nope", "other": "https://img.test/2.png"}) == "https://img.test/2.png"


def test_random_image_timeout(env, monkeypatch):
    def boom(*a, **k):
        raise ts.requests.Timeout("slow")

    monkeypatch.setattr(ts.requests, "get", boom)
    r = ts.resolve_random_image()
    assert r["code"] == ts.CODE_UPSTREAM_TIMEOUT


def test_random_image_network_exception(env, monkeypatch):
    def boom(*a, **k):
        raise ts.requests.RequestException("down")

    monkeypatch.setattr(ts.requests, "get", boom)
    r = ts.resolve_random_image()
    assert r["code"] == ts.CODE_UPSTREAM_ERROR


def test_random_image_http_error(env, monkeypatch):
    monkeypatch.setattr(ts.requests, "get", lambda *a, **k: _Resp(status=500))
    r = ts.resolve_random_image()
    assert r["code"] == ts.CODE_UPSTREAM_ERROR
    assert "500" in r["msg"]


def test_random_image_invalid_json(env, monkeypatch):
    monkeypatch.setattr(
        ts.requests, "get",
        lambda *a, **k: _Resp(payload=None, js_error=True, ctype="application/json"),
    )
    r = ts.resolve_random_image()
    assert r["code"] == ts.CODE_UPSTREAM_ERROR
    assert "格式异常" in r["msg"]


def test_random_image_json_without_url(env, monkeypatch):
    monkeypatch.setattr(
        ts.requests, "get",
        lambda *a, **k: _Resp(payload={"foo": "bar"}, ctype="application/json"),
    )
    r = ts.resolve_random_image()
    assert r["code"] == ts.CODE_UPSTREAM_ERROR
    assert "未返回可用地址" in r["msg"]


# ---------------------------------------------------------------------------
# 头像：size 非法回落
# ---------------------------------------------------------------------------
def test_build_gravatar_invalid_size_falls_back():
    r = ts.build_gravatar("a@b.com", size="不是数字")
    assert "s=200" in r["url"]


# ---------------------------------------------------------------------------
# 远端图片拉取
# ---------------------------------------------------------------------------
class _PlainResp:
    def __init__(self, ctype="image/png", content=b"bin"):
        self.headers = {"Content-Type": ctype}
        self.content = content

    def raise_for_status(self):
        return None


def test_fetch_remote_image_success(monkeypatch):
    monkeypatch.setattr(ts.requests, "get", lambda *a, **k: _PlainResp())
    assert ts.fetch_remote_image("https://img.test/a.png") == b"bin"


def test_fetch_remote_image_rejects_non_image(monkeypatch):
    monkeypatch.setattr(ts.requests, "get", lambda *a, **k: _PlainResp(ctype="text/html"))
    with pytest.raises(ValueError, match="非图片"):
        ts.fetch_remote_image("https://img.test/a.html")


# ---------------------------------------------------------------------------
# 流式翻译：地址异常 / 空行 / 非 data 行 / 未知异常 / close 异常
# ---------------------------------------------------------------------------
def _run(coro):
    return asyncio.run(coro)


async def _collect(agen):
    return [chunk async for chunk in agen]


class _StreamLines:
    def __init__(self, lines, close_raises=False):
        self._lines = lines
        self._close_raises = close_raises
        self.status_code = 200
        self.encoding = ""
        self.closed = False

    def iter_lines(self, decode_unicode=False):
        return iter(self._lines)

    def close(self):
        self.closed = True
        if self._close_raises:
            raise RuntimeError("close boom")


def test_translate_stream_rejects_bad_base(env, monkeypatch):
    monkeypatch.setattr(
        ts, "_build_url", lambda path, base=None: (_ for _ in ()).throw(ValueError())
    )
    out = _run(_collect(ts.translate_stream("hello", "zh")))
    assert any("上游地址配置异常" in chunk for chunk in out)


def test_translate_stream_skips_blank_and_passes_non_data_lines(env, monkeypatch):
    resp = _StreamLines(["", "data: {\"content\":\"你\"}", ":keep-alive"])
    monkeypatch.setattr(ts.requests, "post", lambda *a, **k: resp)
    out = _run(_collect(ts.translate_stream("hello", "zh")))
    assert 'data: {"content":"你"}\n\n' in out
    assert ":keep-alive\n" in out
    assert resp.closed is True


def test_translate_stream_reports_unknown_exception(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(ts.requests, "post", boom)
    out = _run(_collect(ts.translate_stream("hello", "zh")))
    assert any("未知错误" in chunk for chunk in out)


def test_translate_stream_swallows_close_error(env, monkeypatch):
    resp = _StreamLines(['data: {"content":"hi"}'], close_raises=True)
    monkeypatch.setattr(ts.requests, "post", lambda *a, **k: resp)
    out = _run(_collect(ts.translate_stream("hello", "zh")))
    assert 'data: {"content":"hi"}\n\n' in out


def test_translate_stream_upstream_error_status(env, monkeypatch):
    resp = _StreamLines([])
    resp.status_code = 502
    monkeypatch.setattr(ts.requests, "post", lambda *a, **k: resp)
    out = _run(_collect(ts.translate_stream("hello", "zh")))
    assert any("502" in chunk for chunk in out)


# ---------------------------------------------------------------------------
# fetch_tool：未知工具 / 强制刷新 / 缓存写回
# ---------------------------------------------------------------------------
def test_fetch_tool_unknown(env):
    r = ts.fetch_tool("no-such-tool")
    assert r["code"] == ts.CODE_NOT_FOUND


def test_fetch_tool_force_refresh_skips_cache(env, monkeypatch):
    monkeypatch.setattr(ts, "_request", lambda *a, **k: _up(ts.CODE_OK, payload={"city": "北京"}))
    monkeypatch.setattr(ts, "_cache_get", lambda *a: pytest.fail("强制刷新不应读缓存"))
    monkeypatch.setattr(ts, "_cache_put", lambda *a, **k: pytest.fail("强制刷新不应写缓存"))
    r = ts.fetch_tool("weather", {"city": "北京", "fresh": "1"})
    assert r["code"] == ts.CODE_OK
    assert r["data"]["_meta"]["cached"] is False


def test_fetch_tool_caches_success(env, monkeypatch):
    written = {}
    monkeypatch.setattr(ts, "_request", lambda *a, **k: _up(ts.CODE_OK, payload={"list": [1]}))
    monkeypatch.setattr(ts, "_cache_put", lambda *a, **k: written.update({"hit": True}))
    r = ts.fetch_tool("hotboard", {"type": "weibo"})
    assert r["code"] == ts.CODE_OK
    assert written == {"hit": True}


def test_fetch_tool_stale_fallback(env, monkeypatch):
    monkeypatch.setattr(ts, "_request", lambda *a, **k: _up(ts.CODE_UPSTREAM_ERROR, "down"))
    monkeypatch.setattr(
        ts, "_cache_get",
        lambda key, now: ts._CacheEntry({"list": ["old"]}, False, 1234, 0),
    )
    r = ts.fetch_tool("hotboard", {"type": "weibo"})
    assert r["code"] == ts.CODE_OK
    assert r["data"]["_meta"]["stale"] is True
    assert r["data"]["_meta"]["fetched_at"] == 1234


def test_fetch_tool_not_configured(env, monkeypatch):
    monkeypatch.setattr(ts, "platform_ready", lambda: False)
    r = ts.fetch_tool("weather")
    assert r["code"] == ts.CODE_NOT_CONFIGURED


# ---------------------------------------------------------------------------
# P0 回归：上游异常必须分类，不得再被一句「上游服务不可用」笼统吞掉。
# 同时要求 ERROR 级日志带真实异常类型 + 堆栈，且绝不泄漏 API Key。
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "exc,expected_code",
    [
        (requests.exceptions.Timeout("read timed out"), ts.CODE_UPSTREAM_TIMEOUT),
        (requests.exceptions.SSLError("certificate verify failed"), ts.CODE_UPSTREAM_ERROR),
        (requests.exceptions.ProxyError("proxy refused connection"), ts.CODE_UPSTREAM_ERROR),
        (requests.exceptions.ConnectionError("DNS resolution failed"), ts.CODE_UPSTREAM_ERROR),
        (requests.exceptions.InvalidURL("bad url"), ts.CODE_UPSTREAM_ERROR),
        (RuntimeError("unexpected non-network failure"), ts.CODE_UPSTREAM_ERROR),
    ],
)
def test_request_classifies_upstream_exceptions(
    env, monkeypatch, caplog, exc, expected_code
):
    def boom(*a, **k):
        raise exc

    monkeypatch.setattr(ts.requests, "request", boom)
    with caplog.at_level(logging.ERROR, logger="services.tool_service"):
        up = ts._request("/misc/weather", tool="weather", params={"city": "北京"})

    exc_name = type(exc).__name__
    assert up.code == expected_code
    assert up.msg != "上游服务不可用", "禁止把可诊断的异常压缩成同一句文案"
    assert exc_name in up.msg, f"返回文案应标明异常类型 {exc_name}"
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors, "上游异常必须写 ERROR 级日志"
    joined = "\n".join(r.getMessage() for r in errors)
    assert exc_name in joined, "日志必须包含真实异常类型"
    assert "unit-test-key" not in joined, "日志绝不能泄漏 API Key"


def test_request_logs_scrubbed_traceback(env, monkeypatch, caplog):
    def boom(*a, **k):
        raise requests.exceptions.ConnectionError(
            "https://api.fake.test/api?key=unit-test-key refused"
        )

    monkeypatch.setattr(ts.requests, "request", boom)
    with caplog.at_level(logging.ERROR, logger="services.tool_service"):
        up = ts._request("/misc/weather", tool="weather")

    assert up.code == ts.CODE_UPSTREAM_ERROR
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "Traceback" in joined, "必须打印真实异常堆栈"
    assert "unit-test-key" not in joined, "query 模式 Key 必须从堆栈中脱敏"
    assert "***REDACTED***" in joined


def test_request_builtin_connection_error_still_fails_gracefully(
    env, monkeypatch, caplog
):
    """非 requests 体系的异常也要兜住，且不能变成 500。"""
    def boom(*a, **k):
        raise ConnectionError("upstream down")

    monkeypatch.setattr(ts.requests, "request", boom)
    with caplog.at_level(logging.ERROR, logger="services.tool_service"):
        up = ts._request("/misc/weather", tool="weather")
    assert up.code == ts.CODE_UPSTREAM_ERROR


# ---------------------------------------------------------------------------
# P0 续：Windows 注册表 WinINET 系统代理是 TLS 中间人，requests 会自动采信。
# 所有上游调用必须显式固定传输层参数，且绝不关闭 TLS 校验。
# ---------------------------------------------------------------------------
def _transport_env(monkeypatch, *, bypass=True, proxy="", ca=""):
    monkeypatch.setattr(Config, "TOOLS_BYPASS_SYSTEM_PROXY", bypass)
    monkeypatch.setattr(Config, "TOOLS_UPSTREAM_PROXY", proxy)
    monkeypatch.setattr(Config, "TOOLS_CA_BUNDLE", ca)


def test_transport_kwargs_bypass_system_proxy(env, monkeypatch):
    _transport_env(monkeypatch)
    kw = ts._upstream_transport_kwargs()
    assert kw["proxies"] == {
        "http": None, "https": None, "all": None, "all://": None
    }
    assert kw.get("verify", True) is not False, "绝不关闭 TLS 校验"


def test_transport_kwargs_uses_explicit_proxy(env, monkeypatch):
    _transport_env(monkeypatch, proxy="http://127.0.0.1:8080")
    kw = ts._upstream_transport_kwargs()
    assert set(kw["proxies"].values()) == {"http://127.0.0.1:8080"}


def test_transport_kwargs_custom_ca_bundle(env, monkeypatch):
    _transport_env(monkeypatch, ca="C:/certs/mitm-ca.pem")
    kw = ts._upstream_transport_kwargs()
    assert kw["verify"] == "C:/certs/mitm-ca.pem"
    assert kw["verify"] is not False, "走 MITM 代理也应靠 CA 包，不能 verify=False"


def test_transport_kwargs_respects_env_when_bypass_disabled(env, monkeypatch):
    _transport_env(monkeypatch, bypass=False)
    assert "proxies" not in ts._upstream_transport_kwargs()


def test_request_passes_transport_kwargs(env, monkeypatch):
    _transport_env(monkeypatch)
    seen = {}

    def fake(method, url, **kwargs):
        seen.update(kwargs)
        return _Resp(status=200, payload={"code": 0, "data": {}})

    monkeypatch.setattr(ts.requests, "request", fake)
    ts._request("/misc/weather", tool="weather")
    assert seen["proxies"]["https"] is None
    assert seen.get("verify", True) is not False


def test_free_tools_also_pass_transport_kwargs(env, monkeypatch):
    """答案之书 / 时间差 / 随机图必须同样绕开系统代理。"""
    _transport_env(monkeypatch)
    seen = {"get": [], "post": []}

    def fake_get(url, **kwargs):
        seen["get"].append(kwargs)
        return _Resp(status=200, payload={"answer": "ok", "data": {"url": "https://img.test/a.png"}})

    def fake_post(url, **kwargs):
        seen["post"].append(kwargs)
        return _Resp(status=200, payload={"data": {"days": 1}})

    monkeypatch.setattr(ts.requests, "get", fake_get)
    monkeypatch.setattr(ts.requests, "post", fake_post)
    ts.ask_answerbook("问题")
    ts.date_diff("2026-01-01", "2026-01-02")
    ts.resolve_random_image()
    assert seen["get"] and seen["post"]
    assert all(k["proxies"]["https"] is None for k in seen["get"] + seen["post"])
    assert all(k.get("verify", True) is not False for k in seen["get"] + seen["post"])
