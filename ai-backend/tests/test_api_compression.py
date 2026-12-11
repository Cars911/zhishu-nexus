"""接口 JSON 也走 gzip（此前只有静态文件压）。

手机端拉对话历史、列表页这类 JSON 动辄几十上百 KB，压一下省一半以上。
但接口和静态文件不一样：有些响应没有 content-length，是流式吐的——
那种一旦被缓冲就是内存事故，所以这里锁住三条边界：

* 有 content-length 的 JSON → 压；
* 没有 content-length 的响应 → **不压**（可能是无限流）；
* 超过 ``MAX_BUFFERED_BYTES``（2 MB）的 JSON → 不压，直接透传。
"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse, Response, StreamingResponse
from fastapi.testclient import TestClient

from services.compression import MAX_BUFFERED_BYTES, StaticCompressionMiddleware


def _big_payload(rows: int = 400) -> dict:
    return {"items": [{"id": i, "text": "智枢" * 40} for i in range(rows)]}


@pytest.fixture()
def client():
    app = FastAPI()
    app.add_middleware(StaticCompressionMiddleware)

    @app.get("/v1/history")
    def history():
        return _big_payload()

    @app.get("/v1/streamed")
    def streamed():
        def gen():
            for i in range(50):
                yield json.dumps({"i": i, "text": "智枢" * 40}).encode()

        # 没有 content-length → 判定为「可能无限流」，必须放行不缓冲
        return StreamingResponse(gen(), media_type="application/json")

    @app.get("/v1/sse")
    def sse():
        return PlainTextResponse("data: hi\n\n", media_type="text/event-stream")

    @app.get("/v1/picture")
    def picture():
        return Response(b"\x89PNG" + b"0" * 4000, media_type="image/png")

    @app.get("/v1/huge")
    def huge():
        # 声明 3 MB，但只发一小段：判定阶段就该拒绝，绝不能缓冲
        return Response(
            b"{}",
            media_type="application/json",
            headers={"content-length": str(MAX_BUFFERED_BYTES * 3)},
        )

    @app.get("/v1/tiny")
    def tiny():
        return {"ok": True}

    return TestClient(app)


GZIP_HEADERS = {"Accept-Encoding": "gzip"}


def test_json_api_is_compressed(client):
    plain = client.get("/v1/history", headers={"Accept-Encoding": "identity"})
    zipped = client.get("/v1/history", headers=GZIP_HEADERS)
    assert zipped.headers.get("content-encoding") == "gzip"
    assert int(zipped.headers["content-length"]) < int(plain.headers["content-length"])
    assert zipped.json() == plain.json()


def test_streaming_without_length_is_passed_through(client):
    resp = client.get("/v1/streamed", headers=GZIP_HEADERS)
    assert "content-encoding" not in resp.headers


def test_sse_is_never_compressed(client):
    resp = client.get("/v1/sse", headers=GZIP_HEADERS)
    assert "content-encoding" not in resp.headers


def test_binary_is_not_compressed(client):
    resp = client.get("/v1/picture", headers=GZIP_HEADERS)
    assert "content-encoding" not in resp.headers


def test_oversized_json_is_not_buffered(client):
    resp = client.get("/v1/huge", headers=GZIP_HEADERS)
    assert "content-encoding" not in resp.headers


def test_small_json_is_not_worth_compressing(client):
    resp = client.get("/v1/tiny", headers=GZIP_HEADERS)
    assert "content-encoding" not in resp.headers


def test_identity_client_gets_plain_json(client):
    resp = client.get("/v1/history", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in resp.headers
