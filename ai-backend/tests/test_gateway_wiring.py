"""装配层回归：深度健康路由必须真的挂上、X-Trace-ID 必须真的下发。

这两个模块此前都只在各自的单测里出现过（`routers/health.py` 自己建 app、
`middleware/trace.py` 自己建 app），所以「代码在、单测过、线上没有」——
本文件直接打 `api_gateway.app`，盯住装配层这一层。
"""
import re

import pytest
from fastapi.testclient import TestClient

from api_gateway import app

client = TestClient(app)

TRACE_RE = re.compile(r"^[0-9a-f]{32}$")


def test_health_detail_is_mounted(monkeypatch):
    # 不外探上游，避免用例依赖网络；SQLite 用标准库只读探测
    monkeypatch.setenv("HEALTH_EXTERNAL_PROBES", "0")
    monkeypatch.setenv("HEALTH_SQLITE_DRIVER", "sqlite3")
    resp = client.get("/v1/health/detail")
    assert resp.status_code in (200, 503), resp.text
    body = resp.json()
    assert set(body) >= {"status", "trace_id", "components", "summary"}
    assert "sqlite" in body["components"]
    # 200 时必需组件不应是 down
    if resp.status_code == 200:
        assert body["components"]["sqlite"]["status"] == "up"


def test_health_detail_is_not_in_openapi_contract():
    schema = app.openapi()
    assert "/v1/health/detail" not in schema["paths"]


def test_every_response_has_trace_id():
    for path in ("/health", "/v1/health/detail", "/v1/nope"):
        resp = client.get(path)
        trace = resp.headers.get("x-trace-id") or ""
        assert TRACE_RE.match(trace), f"{path} 缺少合法 X-Trace-ID: {trace!r}"


def test_health_detail_trace_matches_header(monkeypatch):
    monkeypatch.setenv("HEALTH_EXTERNAL_PROBES", "0")
    resp = client.get("/v1/health/detail")
    header = resp.headers["x-trace-id"]
    assert resp.json()["trace_id"] == header, "响应体 trace_id 必须与响应头一致"


@pytest.mark.parametrize("path", ["/health", "/v1/health/detail", "/settings"])
def test_head_is_supported(path, monkeypatch):
    """监控探针常用 HEAD；FastAPI 默认不给 APIRoute 加 HEAD，这里显式补上。"""
    monkeypatch.setenv("HEALTH_EXTERNAL_PROBES", "0")
    resp = client.head(path)
    assert resp.status_code == 200, path
    assert resp.content == b"", "HEAD 不应返回响应体"


@pytest.mark.parametrize(
    ("path", "location"),
    [
        ("/settings/", "/settings"),
        ("/docs/", "/docs"),
        ("/app", "/app/"),
        ("/app?q=hello", "/app/?q=hello"),
        ("/login-gateway", "/login-gateway/"),
    ],
)
def test_slash_redirects(path, location):
    resp = client.get(path, follow_redirects=False)
    assert resp.status_code == 308
    assert resp.headers["location"] == location
