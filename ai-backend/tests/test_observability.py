# ============================================================
#  tests/test_observability.py — 全链路追踪 / 结构化日志 / 深度健康检查
#
#  覆盖范围：
#   1. 每个响应的 X-Trace-ID（含 4xx、SSE 流式、CORS 暴露、上游透传开关）
#   2. JSON 结构化日志必备字段（timestamp / level / trace_id / message）
#   3. GET /v1/health/detail 的并发探测、独立超时、组件降级 503
#   4. 不破坏既有 OpenAPI 100 操作数契约（含改密码接口）
#
#  注意：所有外部探测在测试里都被 mock，绝不发起真实外网请求。
# ============================================================
import asyncio
import io
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from middleware.trace import (
    TraceIDMiddleware,
    get_trace_id,
    new_trace_id,
    sanitize_trace_id,
    trace_headers,
)
from routers import health
from services.structured_logger import (
    StructuredLogger,
    reset_trace_id,
    set_trace_id,
)


# ------------------------------------------------------------------
#  测试用最小 App：不碰网关业务代码
# ------------------------------------------------------------------
def _build_app(**middleware_kwargs):
    app = FastAPI()
    middleware_kwargs.setdefault("log_requests", False)
    app.add_middleware(TraceIDMiddleware, **middleware_kwargs)

    @app.get("/probe")
    async def probe(request: Request):
        return {
            "state_trace_id": request.state.trace_id,
            "ctx_trace_id": get_trace_id(),
        }

    @app.get("/boom")
    async def boom():
        raise HTTPException(status_code=418, detail="teapot")

    @app.get("/stream")
    async def stream():
        async def gen():
            yield "data: 1\n\n"
            yield "data: 2\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    return app


@pytest.fixture
def traced_client():
    return TestClient(_build_app())


# ------------------------------------------------------------------
#  1. Trace ID 中间件
# ------------------------------------------------------------------
def test_response_header_contains_unique_trace_id(traced_client):
    r1 = traced_client.get("/probe")
    r2 = traced_client.get("/probe")
    assert r1.status_code == 200 and r2.status_code == 200

    t1 = r1.headers.get("X-Trace-ID")
    t2 = r2.headers.get("X-Trace-ID")
    assert t1 and t2, "每个响应都必须带 X-Trace-ID"
    assert t1 != t2, "不同请求必须生成不同的 trace_id"
    assert len(t1) == 32 and all(c in "0123456789abcdef" for c in t1)

    body = r1.json()
    assert body["state_trace_id"] == t1, "必须注入 request.state.trace_id"
    assert body["ctx_trace_id"] == t1, "必须写入 contextvar 供日志自动取用"


def test_trace_header_present_on_4xx_and_streaming_response(traced_client):
    err = traced_client.get("/boom")
    assert err.status_code == 418
    assert err.headers.get("X-Trace-ID"), "HTTPException 响应也要带 trace id"

    stream = traced_client.get("/stream")
    assert stream.status_code == 200
    assert "data: 1" in stream.text and "data: 2" in stream.text
    assert stream.headers.get("X-Trace-ID"), "SSE 流式响应也要带 trace id"


def test_trace_header_exposed_to_browser_when_origin_present(traced_client):
    r = traced_client.get("/probe", headers={"Origin": "http://localhost:5174"})
    exposed = r.headers.get("Access-Control-Expose-Headers", "")
    assert "x-trace-id" in exposed.lower()


def test_inbound_trace_id_ignored_by_default_and_honored_when_enabled():
    inbound = "upstream-trace-0001"
    default_client = TestClient(_build_app())
    r = default_client.get("/probe", headers={"X-Trace-ID": inbound})
    assert r.json()["state_trace_id"] != inbound

    propagating = TestClient(_build_app(propagate_inbound=True))
    r = propagating.get("/probe", headers={"X-Trace-ID": inbound})
    assert r.headers.get("X-Trace-ID") == inbound
    assert r.json()["state_trace_id"] == inbound

    # 非法入站值必须被拒绝，绝不回显（防止响应头注入与日志污染）
    assert sanitize_trace_id("bad\r\nX-Injected: 1") is None
    assert sanitize_trace_id("x" * 200) is None
    assert sanitize_trace_id("abc-123") == "abc-123"
    r = propagating.get("/probe", headers={"X-Trace-ID": "bad value with spaces"})
    assert r.headers.get("X-Trace-ID") != "bad value with spaces"
    assert len(r.headers.get("X-Trace-ID", "")) == 32


def test_new_trace_id_is_uuid4_hex():
    assert len(new_trace_id()) == 32
    assert new_trace_id() != new_trace_id()


def test_trace_headers_helper_covers_unhandled_500():
    # ServerErrorMiddleware 在用户中间件外层，其 500 响应必须由异常处理器显式补头
    class FakeRequest:
        scope = {"state": {"trace_id": "fake-trace-0001"}}

    headers = trace_headers(FakeRequest(), {"X-Error-Id": "err-1"})
    assert headers == {"X-Error-Id": "err-1", "X-Trace-ID": "fake-trace-0001"}
    assert "X-Trace-ID" not in trace_headers({"state": {}})


def test_middleware_emits_one_json_request_log():
    buf = io.StringIO()
    log = StructuredLogger("test.obs.trace_middleware", stream=buf)
    client = TestClient(_build_app(log_requests=True, logger=log))
    r = client.get("/probe")
    lines = [line for line in buf.getvalue().strip().splitlines() if line.strip()]
    assert len(lines) == 1, "每个请求只输出一条 JSON 日志"
    payload = json.loads(lines[0])
    assert payload["trace_id"] == r.headers.get("X-Trace-ID")
    assert payload["status_code"] == 200
    assert payload["path"] == "/probe"
    assert "duration_ms" in payload


# ------------------------------------------------------------------
#  2. 结构化 JSON 日志
# ------------------------------------------------------------------
def test_json_logger_has_required_fields_and_extra_context():
    buf = io.StringIO()
    log = StructuredLogger("test.obs.json_fields", stream=buf)
    token = set_trace_id("trace-abc-123")
    try:
        log.info("sqlite probe ok", component="sqlite", latency_ms=1.25)
    finally:
        reset_trace_id(token)

    payload = json.loads(buf.getvalue().strip().splitlines()[-1])
    assert {"timestamp", "level", "trace_id", "message"} <= set(payload)
    assert payload["level"] == "INFO"
    assert payload["trace_id"] == "trace-abc-123"
    assert payload["message"] == "sqlite probe ok"
    assert payload["component"] == "sqlite"
    assert payload["latency_ms"] == 1.25
    assert payload["timestamp"].endswith("+00:00") or payload["timestamp"].endswith("Z")


def test_json_logger_supports_explicit_trace_id_and_exception():
    buf = io.StringIO()
    log = StructuredLogger("test.obs.json_exception", stream=buf)
    log.warning("degraded", trace_id="explicit-id", component="redis")
    try:
        raise ValueError("probe blew up")
    except ValueError:
        log.error("probe failed", exc_info=True)

    lines = [json.loads(line) for line in buf.getvalue().strip().splitlines()]
    assert lines[0]["trace_id"] == "explicit-id"
    assert lines[0]["level"] == "WARNING"
    assert lines[1]["level"] == "ERROR"
    assert "ValueError: probe blew up" in lines[1]["exception"]


def test_json_logger_installs_single_handler_for_same_name():
    buf = io.StringIO()
    first = StructuredLogger("test.obs.single_handler", stream=buf)
    second = StructuredLogger("test.obs.single_handler", stream=buf)
    first.info("one")
    second.info("two")
    assert len(buf.getvalue().strip().splitlines()) == 2
    assert len(first._logger.handlers) == 1


# ------------------------------------------------------------------
#  3. 深度健康检查
# ------------------------------------------------------------------
PROBE_NAMES = ("ping_sqlite", "ping_redis", "ping_longcat", "ping_deepseek")


def _stub_probes(monkeypatch, **overrides):
    async def up():
        return {"status": "up", "detail": "stub ok"}

    async def unconfigured():
        return {"status": "unconfigured", "detail": "stub not configured"}

    for name in PROBE_NAMES:
        fn = overrides.get(name)
        if fn is None:
            fn = unconfigured if name in ("ping_redis", "ping_longcat") else up
        monkeypatch.setattr(health, name, fn)


@pytest.fixture
def health_client():
    app = FastAPI()
    app.add_middleware(TraceIDMiddleware, log_requests=False)
    # 与生产一致：不进 OpenAPI，保持 100 操作数契约
    app.include_router(health.router, include_in_schema=False)
    return TestClient(app)


def test_health_detail_200_when_all_probes_healthy(health_client, monkeypatch):
    _stub_probes(monkeypatch)
    r = health_client.get("/v1/health/detail")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert set(body["components"]) == {"sqlite", "redis", "meituan_longcat", "deepseek"}
    for name, component in body["components"].items():
        assert component["status"] in ("up", "unconfigured"), name
        assert isinstance(component["latency_ms"], (int, float)), name
        assert component["latency_ms"] >= 0, name
        assert "required" in component
    assert r.headers.get("X-Trace-ID") == body["trace_id"]
    assert r.headers.get("Cache-Control") == "no-store"


def test_health_detail_degrades_to_503_when_sqlite_mock_fails(health_client, monkeypatch):
    async def broken_sqlite():
        raise sqlite3.OperationalError("database is locked")

    _stub_probes(monkeypatch, ping_sqlite=broken_sqlite)
    r = health_client.get("/v1/health/detail")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "degraded"
    assert body["components"]["sqlite"]["status"] == "down"
    assert "database is locked" in body["components"]["sqlite"]["detail"]
    # 其它组件照常返回，故障不扩散
    assert body["components"]["deepseek"]["status"] == "up"
    assert body["down"] == ["sqlite"]
    assert r.headers.get("X-Trace-ID") == body["trace_id"], "降级响应也要能追踪"


def test_health_detail_degrades_to_503_when_upstream_mock_fails(health_client, monkeypatch):
    async def broken_upstream():
        raise httpx.ConnectError("connection refused")

    _stub_probes(monkeypatch, ping_deepseek=broken_upstream)
    r = health_client.get("/v1/health/detail")
    assert r.status_code == 503
    body = r.json()
    assert body["components"]["deepseek"]["status"] == "down"
    assert "connection refused" in body["components"]["deepseek"]["detail"]
    assert body["components"]["sqlite"]["status"] == "up"


def test_health_probe_timeout_is_independent(health_client, monkeypatch):
    monkeypatch.setenv("HEALTH_PROBE_TIMEOUT", "0.05")

    async def hanging():
        await asyncio.sleep(5)

    _stub_probes(monkeypatch, ping_redis=hanging)
    r = health_client.get("/v1/health/detail")
    assert r.status_code == 503
    body = r.json()
    assert body["components"]["redis"]["status"] == "down"
    assert "超时" in body["components"]["redis"]["detail"]
    assert body["components"]["sqlite"]["status"] == "up"


def test_health_probes_run_concurrently(health_client, monkeypatch):
    started = []
    ready = asyncio.Event()

    async def gated():
        started.append(1)
        if len(started) >= len(PROBE_NAMES):
            ready.set()
        # 串行执行时第一个探测会在这里超时 → 503；并发时全部放行
        await asyncio.wait_for(ready.wait(), timeout=1.0)
        return {"status": "up", "detail": "concurrent"}

    _stub_probes(monkeypatch, **{name: gated for name in PROBE_NAMES})
    r = health_client.get("/v1/health/detail")
    assert r.status_code == 200, r.text
    assert len(started) == len(PROBE_NAMES)


def test_sqlite_probe_against_real_database_file(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "probe.db"
        conn = sqlite3.connect(str(db))
        conn.execute("SELECT 1").fetchone()
        conn.close()
        monkeypatch.setattr(health, "DB_PATH", db)
        result = asyncio.run(health.ping_sqlite())
        assert result["status"] == "up"
        assert "SELECT 1" in result["detail"]
        assert result["driver"] in ("sqlalchemy", "sqlite3")


def test_sqlite_probe_can_force_sqlite3_fallback(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "fallback.db"
        conn = sqlite3.connect(str(db))
        conn.execute("SELECT 1").fetchone()
        conn.close()
        monkeypatch.setattr(health, "DB_PATH", db)
        monkeypatch.setenv("HEALTH_SQLITE_DRIVER", "sqlite3")
        result = asyncio.run(health.ping_sqlite())
        assert result["status"] == "up"
        assert result["driver"] == "sqlite3"


def test_sqlite_probe_reports_down_when_file_missing(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.setattr(health, "DB_PATH", Path(tmp) / "missing.db")
        result = asyncio.run(health.ping_sqlite())
        assert result["status"] == "down"
        # 探测不能偷偷创建数据库文件
        assert not (Path(tmp) / "missing.db").exists()


def test_models_url_and_upstream_status_classification(monkeypatch):
    assert health._models_url("https://api.deepseek.com/v1/chat/completions") == (
        "https://api.deepseek.com/v1/models"
    )

    class FakeResponse:
        def __init__(self, code):
            self.status_code = code

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers=None):
            return FakeResponse(current[0])

    current = [503]
    monkeypatch.setattr(health.httpx, "AsyncClient", FakeAsyncClient)

    async def probe(code):
        current[0] = code
        return await health._ping_openai_compatible(
            "https://api.example.com/v1/chat/completions", "dummy", "m", "测试", ""
        )

    assert asyncio.run(probe(503))["status"] == "down"
    assert asyncio.run(probe(401))["status"] == "down"
    assert asyncio.run(probe(200))["status"] == "up"
    assert asyncio.run(probe(404))["status"] == "up"


def test_redis_probe_unconfigured_without_env(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    result = asyncio.run(health.ping_redis())
    assert result["status"] == "unconfigured"


def test_health_router_hidden_from_openapi_and_contract_unchanged():
    for route in health.router.routes:
        if getattr(route, "path", "") == "/v1/health/detail":
            assert route.include_in_schema is False

    from api_gateway import app as gateway_app

    schema = gateway_app.openapi()
    assert "/v1/health/detail" not in schema["paths"]
    assert sum(len(ops) for ops in schema["paths"].values()) == 103  # 关注系统 +3
