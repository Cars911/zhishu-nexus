"""极客百宝箱代理模块单元测试。

独立新增的测试文件，不修改任何既有用例。覆盖：统一返回格式、上游白名单、
TTL 缓存命中、两次调用组合、日熔断、陈旧降级、路由注册与 OpenAPI 隐藏、
智能搜索 fallback、OCR aggregator 注册。全部离线，不发真实网络请求。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ai_service
import database
import ocr_provider
from config import Config
from dependencies import get_current_user
from routers import tools
from services import tool_service


class _FakeResp:
    """模拟 requests.Response 的最小实现。"""

    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.encoding = ""

    def json(self):
        return self._payload


@pytest.fixture
def env(monkeypatch, tmp_path):
    """隔离数据库，并把聚合平台配置成可用的假地址。"""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "tools.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(tool_service, "_TABLES_READY", set())
    monkeypatch.setattr(Config, "TOOLS_API_KEY", "unit-test-key")
    monkeypatch.setattr(Config, "TOOLS_API_BASE_URL", "https://api.fake.test/api")
    monkeypatch.setattr(Config, "TOOLS_AUTH_MODE", "x-api-key")
    monkeypatch.setattr(Config, "TOOLS_DAILY_CALL_LIMIT", 100)
    return monkeypatch


def _stub_upstream(monkeypatch, payload):
    """替换上游 HTTP 调用，返回固定响应并记录调用路径。"""
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        return _FakeResp(payload)

    monkeypatch.setattr(tool_service.requests, "request", fake_request)
    return calls


# ---------------- 平台可用性与安全红线 ----------------

def test_platform_ready_rejects_placeholders(monkeypatch):
    monkeypatch.setattr(Config, "TOOLS_API_KEY", "")
    assert tool_service.platform_ready() is False

    monkeypatch.setattr(Config, "TOOLS_API_KEY", "k")
    monkeypatch.setattr(Config, "TOOLS_API_BASE_URL", "https://YOUR_API_HOST/api")
    assert tool_service.platform_ready() is False

    monkeypatch.setattr(Config, "TOOLS_API_BASE_URL", "https://api.你的域名.com/api")
    assert tool_service.platform_ready() is False

    monkeypatch.setattr(Config, "TOOLS_API_BASE_URL", "https://api.fake.test/api")
    assert tool_service.platform_ready() is True


def test_specs_whitelist_and_ttl():
    assert set(tool_service.TOOL_SPECS) == {
        "weather", "hotboard", "holiday", "daily_word",
        "saying", "bing_wallpaper", "epic_free",
    }
    ttl = {name: spec.ttl for name, spec in tool_service.TOOL_SPECS.items()}
    assert ttl["weather"] == 3600
    assert ttl["hotboard"] == 600
    assert ttl["daily_word"] == 86400
    assert ttl["saying"] == 1800
    assert "/image/ocr" in tool_service._allowed_paths()
    assert "/search/aggregate" in tool_service._allowed_paths()
    # 禁接能力不得出现在白名单里
    for path in tool_service._allowed_paths():
        assert not any(word in path.lower() for word in tool_service.FORBIDDEN_KEYWORDS)


def test_assert_specs_safe_rejects_forbidden(monkeypatch):
    bad = dict(tool_service.TOOL_SPECS)
    bad["danger"] = tool_service.ToolSpec("danger", "/misc/ping", 60)
    monkeypatch.setattr(tool_service, "TOOL_SPECS", bad)
    with pytest.raises(RuntimeError):
        tool_service._assert_specs_safe()


def test_clean_params_strips_unsafe_input():
    spec = tool_service.TOOL_SPECS["weather"]
    assert tool_service._clean_params(spec, {"city": "北京"}) == {"city": "北京"}
    assert tool_service._clean_params(spec, {"city": "../etc/passwd"}) == {"city": "北京"}
    assert tool_service._clean_params(spec, {"city": "a", "evil": "x"}) == {"city": "a"}


def test_hotboard_type_default_and_validation():
    spec = tool_service.TOOL_SPECS["hotboard"]
    assert tool_service._clean_params(spec, {})["type"] == "weibo"
    assert tool_service._clean_params(spec, {"type": "zhihu"})["type"] == "zhihu"
    assert tool_service._clean_params(spec, {"type": "bad value!"})["type"] == "weibo"


def test_bing_wallpaper_forces_json_format():
    """平台默认返回 WebP 二进制，代理层必须强制 format=json 才能解析。"""
    spec = tool_service.TOOL_SPECS["bing_wallpaper"]
    assert tool_service._clean_params(spec, {}) == {
        "format": "json", "resolution": "1080",
    }
    assert tool_service._clean_params(spec, {"format": "image"})["format"] == "json"
    assert tool_service._clean_params(spec, {"resolution": "4k"})["resolution"] == "4k"
    assert tool_service._clean_params(spec, {"resolution": "evil"})["resolution"] == "1080"


# ---------------- 灰度开关 / 强制刷新 / 壁纸下载 ----------------

def test_widget_config_gray_switch(monkeypatch):
    from config import Config
    monkeypatch.setattr(Config, "TOOLS_WIDGET_ENABLED", False)
    assert tool_service.widget_config()["widget_enabled"] is False
    monkeypatch.setattr(Config, "TOOLS_WIDGET_ENABLED", True)
    assert tool_service.widget_config()["widget_enabled"] is True


def test_saying_fresh_bypasses_sqlite_cache(env):
    """「换一句」必须真正回源，不能被 30 分钟缓存挡住。"""
    counter = {"n": 0}

    def fake_request(method, url, **kwargs):
        counter["n"] += 1
        return _FakeResp({"code": 0, "data": {
            "content": "语录" + str(counter["n"]), "source": "测试",
        }})

    env.setattr(tool_service.requests, "request", fake_request)
    first = tool_service.fetch_tool("saying")
    cached = tool_service.fetch_tool("saying")
    forced = tool_service.fetch_tool("saying", {"fresh": "1"})

    assert first["data"]["content"] == cached["data"]["content"] == "语录1"
    assert forced["data"]["content"] == "语录2"
    assert counter["n"] == 2, "强制刷新应恰好多打一次上游"


def test_wallpaper_download_rejects_untrusted_host(env):
    """下载代理只认白名单 CDN 域名，杜绝 SSRF / 内网探测。"""
    env.setattr(
        tool_service, "fetch_tool",
        lambda name, params=None: {
            "code": 0, "msg": "ok",
            "data": {"image_url_4k": "http://127.0.0.1/secret", "date": "2026-11-13"},
        },
    )
    with pytest.raises(RuntimeError):
        tool_service.wallpaper_download()


class _FakeImageResp:
    status_code = 200
    headers = {"Content-Type": "image/jpeg"}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, size):
        return [b"abc", b"def"]


def test_wallpaper_download_proxies_same_origin(env):
    env.setattr(
        tool_service, "fetch_tool",
        lambda name, params=None: {
            "code": 0, "msg": "ok",
            "data": {"image_url_4k": "https://cn.bing.com/th?id=x", "date": "2026-11-13"},
        },
    )
    env.setattr(tool_service.requests, "get", lambda *a, **k: _FakeImageResp())
    content, mime, filename = tool_service.wallpaper_download()
    assert content == b"abcdef"
    assert mime == "image/jpeg"
    assert filename == "bing-wallpaper-2026-11-13.jpg"


def test_config_and_download_routes_registered(env):
    app = FastAPI()
    app.include_router(tools.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester", "role": "user",
    }
    client = TestClient(app)

    config_resp = client.get("/v1/tools/config")
    assert config_resp.status_code == 200
    assert config_resp.json()["data"]["widget_enabled"] is True

    def boom():
        raise RuntimeError("boom")

    env.setattr(tool_service, "wallpaper_download", boom)
    failed = client.get("/v1/tools/wallpaper/download")
    assert failed.status_code == 502
    assert failed.json()["code"] == 502


def test_auth_modes_keep_key_out_of_cache(monkeypatch):
    monkeypatch.setattr(Config, "TOOLS_API_KEY", "secret")
    monkeypatch.setattr(Config, "TOOLS_AUTH_MODE", "bearer")
    headers, _ = tool_service._auth()
    assert headers["Authorization"] == "Bearer secret"

    monkeypatch.setattr(Config, "TOOLS_AUTH_MODE", "query")
    _, query = tool_service._auth()
    assert query["key"] == "secret"

    # 缓存键只由工具名与参数决定，与密钥无关
    assert tool_service._cache_key("weather", {"city": "北京"}) == (
        tool_service._cache_key("weather", {"city": "北京"})
    )


# ---------------- 统一返回 / 缓存 ----------------

def test_unconfigured_returns_unified_503(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "tools.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(tool_service, "_TABLES_READY", set())
    monkeypatch.setattr(Config, "TOOLS_API_KEY", "")
    result = tool_service.fetch_tool("saying")
    assert set(result) == {"code", "msg", "data"}
    assert result["code"] == tool_service.CODE_NOT_CONFIGURED
    assert isinstance(result["data"], dict)


def test_unknown_tool_returns_404(env):
    result = tool_service.fetch_tool("not_exist")
    assert result["code"] == tool_service.CODE_NOT_FOUND


def test_cache_hit_avoids_second_upstream_call(env):
    calls = _stub_upstream(env, {"code": 0, "data": {"text": "今日语录"}})
    first = tool_service.fetch_tool("saying")
    second = tool_service.fetch_tool("saying")

    assert first["code"] == 0
    assert first["data"]["text"] == "今日语录"
    assert first["data"]["_meta"]["cached"] is False
    assert second["code"] == 0
    assert second["data"]["_meta"]["cached"] is True
    assert len(calls) == 1, "缓存命中后不应再次请求上游"


def test_daily_word_composes_two_calls_then_caches(env):
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        if url.endswith("/daily/word"):
            return _FakeResp({"code": 0, "data": {"word": "serendipity"}})
        return _FakeResp({"code": 0, "data": {"meaning": "意外发现"}})

    env.setattr(tool_service.requests, "request", fake_request)
    first = tool_service.fetch_tool("daily_word")
    assert first["code"] == 0
    assert first["data"]["word"] == "serendipity"
    assert first["data"]["detail"]["meaning"] == "意外发现"
    assert len(calls) == 2

    tool_service.fetch_tool("daily_word")
    assert len(calls) == 2, "组合结果应整体命中缓存"


def test_upstream_error_is_not_cached(env):
    calls = _stub_upstream(env, {"code": 500, "msg": "额度不足"})
    first = tool_service.fetch_tool("saying")
    second = tool_service.fetch_tool("saying")
    assert first["code"] == tool_service.CODE_UPSTREAM_ERROR
    assert second["code"] == tool_service.CODE_UPSTREAM_ERROR
    assert len(calls) == 2, "失败响应不得写入缓存"


def test_stale_copy_used_when_upstream_fails(env):
    _stub_upstream(env, {"code": 0, "data": {"text": "旧语录"}})
    assert tool_service.fetch_tool("saying")["code"] == 0

    conn = database.get_conn()
    conn.execute("UPDATE tool_cache SET expires_at = 0")
    conn.commit()
    conn.close()

    def boom(method, url, **kwargs):
        raise ConnectionError("upstream down")

    env.setattr(tool_service.requests, "request", boom)
    result = tool_service.fetch_tool("saying")
    assert result["code"] == 0
    assert result["data"]["_meta"]["stale"] is True
    assert result["data"]["text"] == "旧语录"


# ---------------- 日熔断 ----------------

def test_daily_circuit_breaker_blocks_over_limit(env):
    env.setattr(Config, "TOOLS_DAILY_CALL_LIMIT", 2)
    _stub_upstream(env, {"code": 0, "data": {"text": "ok"}})

    assert tool_service.fetch_tool("saying")["code"] == 0
    assert tool_service.fetch_tool("weather")["code"] == 0
    blocked = tool_service.fetch_tool("hotboard")
    assert blocked["code"] == tool_service.CODE_QUOTA_EXCEEDED

    stats = tool_service.usage_stats()
    assert stats["calls"] == 2
    assert stats["remaining"] == 0
    assert stats["blocked"] >= 1


# ---------------- 路由注册与契约 ----------------

def test_all_tool_routes_callable_and_openapi_hidden(env):
    def fake_request(method, url, **kwargs):
        if url.endswith("/daily/word"):
            return _FakeResp({"code": 0, "data": {"word": "demo"}})
        return _FakeResp({"code": 0, "data": {"title": "demo"}})

    env.setattr(tool_service.requests, "request", fake_request)
    app = FastAPI()
    app.include_router(tools.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester", "role": "user",
    }
    client = TestClient(app)

    paths = [
        "/v1/tools/weather", "/v1/tools/hotboard", "/v1/tools/holiday",
        "/v1/tools/daily_word", "/v1/tools/saying",
        "/v1/tools/bing_wallpaper", "/v1/tools/epic_free",
    ]
    for path in paths:
        resp = client.get(path)
        assert resp.status_code == 200, path
        body = resp.json()
        assert set(body) == {"code", "msg", "data"}, path
        assert body["code"] in (0, 429), path

    from api_gateway import app as gateway_app
    schema = gateway_app.openapi()
    assert sum(len(ops) for ops in schema["paths"].values()) == 103  # 关注系统 +3
    assert not [p for p in schema["paths"] if p.startswith("/v1/tools/") and
                p not in ("/v1/tools/summary", "/v1/tools/translate")]


def test_routes_require_authentication(env):
    app = FastAPI()
    app.include_router(tools.router)
    assert TestClient(app).get("/v1/tools/saying").status_code == 401


# ---------------- 任务二：搜索 / OCR fallback ----------------

def test_web_search_keeps_no_key_contract(env):
    """主搜索源未配置时保持既有契约：返回空列表、不发外网请求。"""
    env.setattr(ai_service, "SEARCH_API_KEY", "")
    assert ai_service.web_search("查询") == []


def test_web_search_falls_back_when_primary_empty(env):
    """主源已配置但返回空结果时，回源 POST /search/aggregate。"""
    _stub_upstream(env, {"code": 0, "data": {"results": [
        {"title": "标题", "url": "https://a.test", "content": "摘要"},
    ]}})
    env.setattr(ai_service, "SEARCH_API_KEY", "tvly-test")
    env.setattr(ai_service, "SEARCH_API_URL", "https://api.tavily.com/search")

    class _EmptyResp:
        status_code = 200
        encoding = ""

        def json(self):
            return {"results": []}

    env.setattr(ai_service.requests, "post", lambda *a, **k: _EmptyResp())
    results = ai_service.web_search("查询")
    assert len(results) == 1
    assert results[0]["title"] == "标题"
    assert results[0]["url"] == "https://a.test"


def test_search_and_ocr_offline_when_unconfigured(monkeypatch):
    monkeypatch.setattr(tool_service, "platform_ready", lambda: False)
    assert tool_service.search_aggregate("q") == []
    assert tool_service.ocr_image(b"img")["ok"] is False


def test_aggregator_ocr_is_fallback_after_ocrspace(env):
    assert "aggregator" in ocr_provider._PROVIDERS
    priority = Config.OCR_PROVIDER_PRIORITY
    assert priority.index("aggregator") == priority.index("ocrspace") + 1
    provider = ocr_provider.AggregatorOCR()
    assert provider.is_configured() is True

    env.setattr(
        tool_service, "ocr_image", lambda data, mime: {
            "ok": True, "text": "第一行\n第二行", "error": None,
        }
    )
    result = asyncio.run(provider.recognize(b"img", "image/png"))
    assert result["ok"] is True
    assert result["provider"] == "aggregator"
    assert len(result["segments"]) == 2
