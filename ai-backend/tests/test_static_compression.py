"""静态资源 gzip 压缩中间件的行为测试。

重点锁死四件事：
1. 静态资源在客户端支持时被压缩（Content-Encoding: gzip + Content-Length 变小）；
2. 客户端声明 identity / 带 Range / 已有 Content-Encoding 时**不**重复压缩；
3. SSE（text/event-stream）绝不被压缩——否则前端打字机效果会被拖成一次性吐完；
4. 非静态路径（/v1 接口）完全不碰。

注：httpx 的 TestClient 会自动解压 gzip 响应体，所以「真的压过了」主要靠
Content-Encoding 头 + Content-Length 小于原始长度来断言。
"""
from __future__ import annotations

import gzip

import pytest
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.testclient import TestClient

from services.compression import MIN_SIZE, StaticCompressionMiddleware

BIG = "A" * (MIN_SIZE * 4)  # 明显大于阈值、压缩率极高


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/assets/app.js")
    def big_asset():
        return {"content": BIG}  # 用 JSON 承载，拿到足够大的正文

    @app.api_route("/assets/head.js", methods=["GET", "HEAD"])
    def head_asset():
        return {"content": BIG}

    @app.get("/assets/tiny.js")
    def tiny_asset():
        return {"content": "x"}

    @app.get("/v1/stream")
    def stream():
        async def gen():
            for i in range(3):
                yield f"data: {i}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/")
    def index():
        # 目录首页：scope 的 path 是 "/"，但响应体是整张 index.html
        return HTMLResponse("<html><body>" + BIG + "</body></html>")

    @app.get("/stream/")
    def stream_at_dir():
        async def gen():
            for i in range(3):
                yield f"data: {i}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    app.add_middleware(StaticCompressionMiddleware)
    return app


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(_app())


def test_compresses_when_client_accepts_gzip(client):
    resp = client.get("/assets/app.js", headers={"Accept-Encoding": "gzip"})
    assert resp.status_code == 200
    assert resp.headers["content-encoding"] == "gzip"
    assert resp.headers["vary"].lower() == "accept-encoding"
    plain = client.get("/assets/app.js", headers={"Accept-Encoding": "identity"})
    # 正文经 httpx 自动解压后应与未压缩版本一致
    assert resp.content == plain.content
    # 且传输体积确实变小了
    assert int(resp.headers["content-length"]) < len(plain.content)


def test_no_compression_when_client_explicitly_identity(client):
    resp = client.get("/assets/app.js", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in resp.headers


def test_no_compression_below_threshold(client):
    resp = client.get("/assets/tiny.js", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in resp.headers


def test_range_requests_are_passed_through(client):
    resp = client.get(
        "/assets/app.js",
        headers={"Accept-Encoding": "gzip", "Range": "bytes=0-9"},
    )
    assert "content-encoding" not in resp.headers


def test_sse_is_never_compressed(client):
    resp = client.get("/v1/stream", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in resp.headers
    assert resp.text.count("data:") == 3


def test_non_static_path_is_passed_through(client):
    resp = client.get("/v1/stream?x=1", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in resp.headers


def test_existing_content_encoding_is_not_double_encoded():
    app = FastAPI()

    @app.get("/assets/pre.js")
    def pre_encoded():
        body = gzip.compress(BIG.encode())
        return StreamingResponse(
            iter([body]),
            media_type="application/javascript",
            headers={"Content-Encoding": "gzip"},
        )

    app.add_middleware(StaticCompressionMiddleware)
    c = TestClient(app)
    resp = c.get("/assets/pre.js", headers={"Accept-Encoding": "gzip"})
    assert resp.headers["content-encoding"] == "gzip"
    assert resp.content == BIG.encode()  # 解压一次即原样，未被压两遍


def test_head_request_is_not_compressed(client):
    resp = client.head("/assets/head.js", headers={"Accept-Encoding": "gzip"})
    assert resp.status_code == 200
    assert "content-encoding" not in resp.headers


def test_directory_index_is_compressed(client):
    """``/`` 的 scope path 没有后缀，但返回的是整张 index.html，必须压。"""
    resp = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert resp.status_code == 200
    assert resp.headers["content-encoding"] == "gzip"
    plain = client.get("/", headers={"Accept-Encoding": "identity"})
    assert resp.content == plain.content
    assert int(resp.headers["content-length"]) < len(plain.content)


def test_sse_under_directory_path_is_not_compressed(client):
    """即使路径以 / 结尾，text/event-stream 也绝不压缩。"""
    resp = client.get("/stream/", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in resp.headers
    assert resp.text.count("data:") == 3
