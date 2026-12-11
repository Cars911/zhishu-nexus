"""routers/system.py 单元测试（仅新增测试，不改动业务代码）。

覆盖：
- /health 健康检查
- /v1/public-links（env 驱动：非 https 为空 / https 透传）
- _is_admin_token（无 token / 格式错 / verify 失败 / 非管理员 / 管理员）
- /v1/system/restart（403 未授权 / 500 启动器缺失 / 200 成功发起，mock Popen）
- /v1/context（mock build_context_prompt）
- /v1/client/log（mock add_user_log）
- /v1/client/error（限流 429 / 成功返回 report_id）
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.system as system
from dependencies import get_current_user


def _client():
    app = FastAPI()
    app.include_router(system.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "tester", "role": "user"}
    return TestClient(app)


# ---------------------------------------------------------------------------
# 健康检查
# ---------------------------------------------------------------------------
def test_health_ok():
    c = _client()
    r = c.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# 公网链接
# ---------------------------------------------------------------------------
def test_public_links_empty(monkeypatch):
    monkeypatch.setenv("ELECTRON_PUBLIC_URL", "ftp://nope")
    c = _client()
    assert c.get("/v1/public-links").json()["electron_url"] == ""


def test_public_links_https_passthrough(monkeypatch):
    monkeypatch.setenv("ELECTRON_PUBLIC_URL", "https://example.com/app")
    c = _client()
    assert c.get("/v1/public-links").json()["electron_url"] == "https://example.com/app"


# ---------------------------------------------------------------------------
# _is_admin_token
# ---------------------------------------------------------------------------
def test_is_admin_token_none():
    assert system._is_admin_token(None) is False


def test_is_admin_token_bad_format():
    assert system._is_admin_token("Token abc") is False


def test_is_admin_token_verify_fails(monkeypatch):
    monkeypatch.setattr(system, "verify_token", lambda t: None)
    assert system._is_admin_token("Bearer xyz") is False


def test_is_admin_token_user_not_found(monkeypatch):
    monkeypatch.setattr(system, "verify_token", lambda t: {"username": "u"})
    monkeypatch.setattr(system, "get_user", lambda u: None)
    assert system._is_admin_token("Bearer xyz") is False


def test_is_admin_token_non_admin(monkeypatch):
    monkeypatch.setattr(system, "verify_token", lambda t: {"username": "u"})
    monkeypatch.setattr(system, "get_user", lambda u: {"role": "user"})
    assert system._is_admin_token("Bearer xyz") is False


def test_is_admin_token_admin(monkeypatch):
    monkeypatch.setattr(system, "verify_token", lambda t: {"username": "admin"})
    monkeypatch.setattr(system, "get_user", lambda u: {"role": "admin"})
    assert system._is_admin_token("Bearer xyz") is True


# ---------------------------------------------------------------------------
# 重启
# ---------------------------------------------------------------------------
def test_restart_forbidden_without_admin():
    c = _client()
    r = c.post("/v1/system/restart")
    assert r.status_code == 403


def test_restart_launcher_missing_500(monkeypatch, tmp_path):
    monkeypatch.setattr(system, "_is_admin_token", lambda a: True)
    monkeypatch.setattr(system, "LAUNCHER_ENTRY", tmp_path / "absent" / "智枢控制台.ps1")
    c = _client()
    r = c.post("/v1/system/restart")
    # 启动器入口“不存在” -> 500
    assert r.status_code == 500
    assert "启动器不存在" in r.json()["detail"]


def test_restart_success(monkeypatch):
    monkeypatch.setattr(system, "_is_admin_token", lambda a: True)
    # 真实入口存在；只拦截 Popen，避免真的拉起进程
    captured = {}

    monkeypatch.setattr(system.subprocess, "Popen",
                        lambda *a, **k: captured.setdefault("called", True))
    c = _client()
    r = c.post("/v1/system/restart")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert captured.get("called") is True


# ---------------------------------------------------------------------------
# 上下文构建
# ---------------------------------------------------------------------------
def test_build_context(monkeypatch):
    monkeypatch.setattr(database, "build_context_prompt",
                        lambda u, m: f"PROMPT[{u}|{m}]")
    c = _client()
    r = c.get("/v1/context", params={"message": "你好"})
    assert r.status_code == 200
    assert r.json()["prompt"] == "PROMPT[tester|你好]"


# ---------------------------------------------------------------------------
# 客户端日志
# ---------------------------------------------------------------------------
def test_client_log(monkeypatch):
    captured = {}
    monkeypatch.setattr(database, "add_user_log",
                        lambda u, a, d, l: captured.update({"u": u, "a": a}))
    c = _client()
    r = c.post("/v1/client/log", json={"action": "click", "detail": "x", "level": "info"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert captured["a"] == "client_click"


# ---------------------------------------------------------------------------
# 客户端错误上报
# ---------------------------------------------------------------------------
def test_client_error_rate_limited_429(monkeypatch):
    monkeypatch.setattr(system, "_allow_client_error_report", lambda ip: False)
    c = _client()
    r = c.post("/v1/client/error", json={"message": "boom", "source": "frontend"})
    assert r.status_code == 429


def test_client_error_success(monkeypatch):
    monkeypatch.setattr(system, "_allow_client_error_report", lambda ip: True)
    monkeypatch.setattr(system, "_write_error_report", lambda *a, **k: 7)
    monkeypatch.setattr(database, "add_user_log", lambda *a, **k: None)
    c = _client()
    r = c.post("/v1/client/error", json={"message": "boom", "source": "frontend", "stack": "s"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["report_id"] == 7
