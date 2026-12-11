# ============================================================
#  tests/test_security.py — 安全加固回归测试
#  - 安全响应头中间件（CSP / HSTS / X-Frame-Options 等）
#  - CORS 方法 / 请求头白名单收紧
#  - 安全审计日志服务
#  - 网络安全分区接口（可调用 + 不进入 OpenAPI，维持 100 操作数契约）
#  - 账户暴力破解防护（按账户失败锁定）
# ============================================================
import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api_gateway import app as gateway_app
from routers import security
from routers import auth as auth_router
from dependencies import require_admin
from services import security_audit


# ----------------------------- 安全响应头 -----------------------------

def test_security_headers_present_on_html_response():
    client = TestClient(gateway_app)
    # 根路径由 StaticFiles 提供 SPA（HTTP 200），中间件应覆盖所有响应
    resp = client.get("/")
    assert resp.status_code == 200
    headers = resp.headers
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert headers.get("X-Frame-Options") == "DENY"
    assert headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert "Permissions-Policy" in headers
    assert headers.get("Cross-Origin-Opener-Policy") == "same-origin"


def test_csp_enforced_and_restricts_framing_and_objects():
    client = TestClient(gateway_app)
    resp = client.get("/")
    csp = resp.headers.get("Content-Security-Policy")
    assert csp, "应下发 Content-Security-Policy"
    assert "frame-ancestors 'none'" in csp
    assert "object-src 'none'" in csp
    assert "base-uri 'self'" in csp
    assert "form-action 'self'" in csp


def test_cors_methods_are_explicit_allowlist_not_wildcard():
    client = TestClient(gateway_app)
    resp = client.options(
        "/v1/auth/login",
        headers={
            "Origin": "http://localhost:5174",
            "Access-Control-Request-Method": "POST",
        },
    )
    allow = resp.headers.get("access-control-allow-methods", "")
    # 收紧后应包含具体方法，且不能包含裸的 "*"
    assert "GET" in allow
    assert "PATCH" in allow
    assert "DELETE" in allow
    assert allow.strip() != "*"


# ----------------------------- 安全审计日志 -----------------------------

def test_audit_log_record_and_query(tmp_path, monkeypatch):
    log = tmp_path / "security_audit.log"
    monkeypatch.setattr(security_audit, "AUDIT_LOG_PATH", log)
    security_audit.record_event("auth", "login_fail", "测试失败", username="bob", ip="1.2.3.4", severity="warning")
    security_audit.record_event("auth", "login_success", "测试成功", username="bob", severity="info")
    out = security_audit.get_events(limit=50)
    assert out["ok"] is True
    assert out["total"] == 2
    # 倒序：最新在前
    assert out["events"][0]["action"] == "login_success"
    # 按类别过滤
    filtered = security_audit.get_events(category="auth", severity="warning")
    assert filtered["total"] == 1
    assert filtered["events"][0]["action"] == "login_fail"


def test_audit_log_clear(tmp_path, monkeypatch):
    log = tmp_path / "security_audit.log"
    monkeypatch.setattr(security_audit, "AUDIT_LOG_PATH", log)
    security_audit.record_event("auth", "login_fail", "x")
    assert security_audit.clear_events() == 1
    assert security_audit.get_events()["total"] == 0


# ----------------------------- 网络安全分区接口 -----------------------------

@pytest.fixture
def security_client(monkeypatch):
    # 避免测试期间把审计事件写进真实日志
    monkeypatch.setattr(security_audit, "record_event", lambda *a, **k: None)
    app = FastAPI()
    app.include_router(security.router)
    app.dependency_overrides[require_admin] = (
        lambda: {"username": "admin", "role": "admin"}
    )
    return TestClient(app)


def test_security_overview_ok(security_client):
    r = security_client.get("/v1/admin/security/overview")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert "posture" in body and "checks" in body and "score" in body
    assert isinstance(body["checks"], list) and len(body["checks"]) > 0
    # score 为 0-100 整数
    assert 0 <= body["score"] <= 100


def test_security_events_ok(security_client):
    r = security_client.get("/v1/admin/security/events?limit=10")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_security_events_clear_ok(security_client):
    r = security_client.post("/v1/admin/security/events/clear")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_security_endpoints_hidden_from_openapi():
    schema = gateway_app.openapi()
    paths = schema["paths"]
    assert "/v1/admin/security/overview" not in paths
    assert "/v1/admin/security/events" not in paths
    # 维持公开契约：共 100 个操作（新增 /v1/auth/password）
    ops = sum(len(v) for v in paths.values())
    assert ops == 103  # 关注系统 +3


# ----------------------------- 账户暴力破解防护 -----------------------------

@pytest.fixture
def lockout_env(monkeypatch):
    monkeypatch.setattr(security_audit, "record_event", lambda *a, **k: None)
    # 用极小阈值便于测试
    monkeypatch.setattr(auth_router, "_LOCKOUT_MAX_FAILS", 3)
    monkeypatch.setattr(auth_router, "_LOCKOUT_WINDOW_SECONDS", 900)
    monkeypatch.setattr(auth_router, "_LOCKOUT_DURATION_SECONDS", 900)
    monkeypatch.setattr(auth_router, "_failed_logins", {})
    return auth_router


def test_account_lockout_triggers_and_clears(lockout_env):
    assert lockout_env.check_account_lockout("eve") == (False, 0)
    # 连续 3 次失败 → 第 3 次触发锁定
    assert lockout_env.register_failed_login("eve") is False
    assert lockout_env.register_failed_login("eve") is False
    assert lockout_env.register_failed_login("eve") is True
    locked, remaining = lockout_env.check_account_lockout("eve")
    assert locked is True and remaining > 0
    # 成功后清空
    lockout_env.clear_failed_login("eve")
    assert lockout_env.check_account_lockout("eve") == (False, 0)
