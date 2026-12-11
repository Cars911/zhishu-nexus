"""自动生成的单元测试：api_gateway.py

仅做单元测试，不修改任何业务代码。
覆盖：CORS 装配、异常处理器（4xx/5xx）、静态目录挂载、路由注册完整性。
"""
import os
import sys
import asyncio
from pathlib import Path

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import error_reports
from fastapi import HTTPException
from starlette.requests import Request
from starlette.testclient import TestClient

import api_gateway
from api_gateway import app, handle_http_exception, handle_unhandled_exception


def _fake_request(path="/x", method="GET"):
    scope = {"type": "http", "method": method, "path": path, "headers": []}
    return Request(scope)


def _collect_api_paths(application):
    """兼容 FastAPI 将 include_router 的结果包装为 _IncludedRouter 的情况。"""
    paths = set()
    for route in application.routes:
        if type(route).__name__ == "_IncludedRouter":
            inner = getattr(route, "original_router", None)
            if inner is not None:
                for sub in inner.routes:
                    if hasattr(sub, "path"):
                        paths.add(sub.path)
            continue
        if hasattr(route, "path"):
            paths.add(route.path)
    return paths


def test_cors_defaults_to_explicit_allowlist(monkeypatch):
    """未配置 CORS_ORIGINS 时只允许本机开发源与正式域名；显式配置可覆盖，空值回落默认。"""
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    assert api_gateway.DEFAULT_CORS_ORIGINS == [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "https://6i.auxx.cn",
        "http://zhishu.owo.lat",
        "https://zhishu.owo.lat",
    ]
    assert api_gateway._load_cors_origins() == api_gateway.DEFAULT_CORS_ORIGINS
    # 默认绝不允许任意来源
    assert "*" not in api_gateway._cors_origins

    with TestClient(app) as client:
        # 白名单外的来源拿不到 CORS 头
        resp = client.options(
            "/",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert "access-control-allow-origin" not in resp.headers

        # 白名单内的来源按 origin 回显
        for origin in api_gateway._cors_origins:
            resp = client.options(
                "/",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert resp.headers.get("access-control-allow-origin") == origin

    # 显式配置（逗号分隔）覆盖默认
    monkeypatch.setenv("CORS_ORIGINS", "https://a.example, https://b.example")
    assert api_gateway._load_cors_origins() == ["https://a.example", "https://b.example"]
    # 仅空白：回落到默认白名单，而不是通配
    monkeypatch.setenv("CORS_ORIGINS", "  ,  ")
    assert api_gateway._load_cors_origins() == api_gateway.DEFAULT_CORS_ORIGINS


def test_cors_preflight_sso_token_from_admin_console_allowed():
    """来自 admin-console(http://localhost:5174) 的 /v1/sso/token OPTIONS preflight
    必须返回 200/204 并回显 access-control-allow-origin，绝不能 400。

    复现并守护：此前默认白名单缺少 5174，导致 SSO 最后一步 preflight 返回
    '400 Bad Request'（Starlette CORSMiddleware 对非白名单 origin 返回 400）。
    """
    with TestClient(app) as client:
        resp = client.options(
            "/v1/sso/token",
            headers={
                "Origin": "http://localhost:5174",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type, authorization",
            },
        )
    # 关键断言：preflight 不可是 400（之前失败的现象）
    assert resp.status_code in (200, 204), (
        f"SSO token preflight 应返回 200/204，实际 {resp.status_code}: {resp.text}"
    )
    # 必须回显来源，且放行 POST（allow_methods=["*"] → 头值为 "*"）
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:5174"
    allow_methods = resp.headers.get("access-control-allow-methods", "")
    assert ("*" in allow_methods) or ("POST" in allow_methods.upper())


def test_cors_preflight_sso_token_from_loopback_admin_console_allowed():
    """同源 IP 形式 http://127.0.0.1:5174 也应被放行。"""
    with TestClient(app) as client:
        resp = client.options(
            "/v1/sso/token",
            headers={
                "Origin": "http://127.0.0.1:5174",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type, authorization",
            },
        )
    assert resp.status_code in (200, 204)
    assert resp.headers.get("access-control-allow-origin") == "http://127.0.0.1:5174"


def test_sso_authorize_rejects_unknown_client():
    # 未知 client_id 应触发 HTTPException(400)，并经全局处理器返回 detail
    # 注意：state 需 >=16 位、code_challenge 需 43 位，否则会被 Pydantic 挡在 422
    with TestClient(app) as client:
        resp = client.post(
            "/v1/sso/authorize",
            json={
                "client_id": "not-a-real-client",
                "client_origin": "http://localhost:5173",
                "slide_token": "x",
                "state": "a" * 16,
                "code_challenge": "a" * 43,
            },
        )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "不支持的网页登录客户端"


def test_login_gateway_static_mounted():
    with TestClient(app) as client:
        resp = client.get("/login-gateway/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")


def test_frontend_root_served():
    with TestClient(app) as client:
        resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")


def test_core_routes_are_registered():
    paths = _collect_api_paths(app)
    for expected in (
        "/v1/sso/authorize",
        "/v1/sso/register",
        "/v1/sso/token",
        "/v1/auth/login",
        "/v1/auth/register",
        "/v1/auth/slide-config",
        "/v1/auth/slide-verify",
    ):
        assert expected in paths, f"缺失路由: {expected}"


def test_http_exception_handler_returns_detail():
    resp = asyncio.run(
        handle_http_exception(_fake_request(), HTTPException(404, "找不到资源"))
    )
    assert resp.status_code == 404
    assert "找不到资源".encode("utf-8") in resp.body


def test_unhandled_exception_handler_returns_500_and_writes_report(tmp_path, monkeypatch):
    reports_dir = tmp_path / "reports"
    monkeypatch.setattr(error_reports, "ERROR_REPORT_DIR", reports_dir)

    resp = asyncio.run(
        handle_unhandled_exception(_fake_request("/boom"), ValueError("boom"))
    )
    assert resp.status_code == 500
    assert "项目有错误，请联系管理员".encode("utf-8") in resp.body
    assert "X-Error-Id" in resp.headers

    # 应当落盘一份脱敏后的错误报告
    written = list(reports_dir.glob("*.json"))
    assert written, "未生成错误报告文件"
