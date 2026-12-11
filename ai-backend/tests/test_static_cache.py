"""静态资源 Cache-Control 分类。

没有 Cache-Control 时浏览器走启发式缓存：重复访问未必有收益，发版后又可能
读到旧 HTML。这里锁住三档策略，以及「接口和 SSE 一根头都不许加」。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from services.static_cache import (
    HTML_CACHE,
    IMMUTABLE_CACHE,
    STATIC_CACHE,
    VERSIONED_CACHE,
    StaticCacheMiddleware,
    _cache_policy,
)


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/", HTML_CACHE),
        ("/index.html", HTML_CACHE),
        ("/docs/", HTML_CACHE),
        ("/app.js", STATIC_CACHE),
        ("/app.css", STATIC_CACHE),
        ("/vendor/qrcode-generator.js", IMMUTABLE_CACHE),
        ("/vendor/marked.min.js", IMMUTABLE_CACHE),
        ("/v1/chat/stream", None),
        ("/v1/health", None),
        ("/logo.png", STATIC_CACHE),
        ("/favicon.ico", STATIC_CACHE),
        ("/apple-touch-icon.png", STATIC_CACHE),
        ("/fonts/x.woff2", None),
    ],
)
def test_policy_table(path, expected):
    assert _cache_policy(path) == expected


@pytest.mark.parametrize(
    "path,query,expected",
    [
        ("/app.js", "v=21", VERSIONED_CACHE),
        ("/app.css", "version=18", VERSIONED_CACHE),
        ("/logo.png", "ver=2", VERSIONED_CACHE),
        ("/app.js", "foo=1", STATIC_CACHE),
        ("/app.js", "v=", STATIC_CACHE),
        ("/index.html", "v=1", HTML_CACHE),
    ],
)
def test_versioned_query_gets_long_cache(path, query, expected):
    assert _cache_policy(path, query) == expected


@pytest.fixture()
def client(tmp_path):
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (static_dir / "app.js").write_text("console.log('hi');", encoding="utf-8")
    (static_dir / "index.html").write_text("<html><body>hi</body></html>", encoding="utf-8")
    vendor = static_dir / "vendor"
    vendor.mkdir()
    (vendor / "lib.js").write_text("var lib = 1;", encoding="utf-8")

    app = FastAPI()
    app.add_middleware(StaticCacheMiddleware)

    @app.get("/v1/ping")
    def ping():
        return {"ok": True}

    @app.get("/stream/plain", response_class=PlainTextResponse)
    def stream_plain():
        return PlainTextResponse("chunk", media_type="text/event-stream")

    app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")
    return TestClient(app)


def test_js_gets_short_cache(client):
    resp = client.get("/app.js")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == STATIC_CACHE


def test_versioned_js_gets_immutable_cache(client):
    resp = client.get("/app.js?v=21")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == VERSIONED_CACHE


def test_vendor_gets_immutable(client):
    resp = client.get("/vendor/lib.js")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == IMMUTABLE_CACHE


def test_html_is_no_cache(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == HTML_CACHE


def test_api_paths_are_untouched(client):
    resp = client.get("/v1/ping")
    assert resp.status_code == 200
    assert "cache-control" not in resp.headers


def test_sse_path_is_untouched(client):
    resp = client.get("/stream/plain")
    assert "cache-control" not in resp.headers


def test_missing_file_does_not_get_cache_header(client):
    resp = client.get("/nope.js")
    assert resp.status_code == 404
    assert "cache-control" not in resp.headers


def test_post_is_not_cached(client):
    resp = client.post("/app.js")
    assert "cache-control" not in resp.headers
