"""routers/auth.py 的单元测试（仅新增测试，不改动业务代码）。

覆盖：
- 登录限流 _allow_login_attempt（正常计数 / 达上限拒绝 / 新 IP 独立 / 窗口过期重置）
- 滑动拼图验证码配置与校验端点
- Turnstile 端点已移除（404）
- 注册（滑动验证失败 / 成功）
- 登录（限流 429 / 滑动验证失败 / 成功）
- 管理后台登录（限流 / 成功 / 非管理员拒绝）
- 获取当前用户 /me（依赖覆盖）
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routers.auth as auth_router
from dependencies import get_current_user
from schemas import AdminConsoleLoginRequest, LoginRequest, RegisterRequest
from routers import auth as _auth_mod  # 确保包路径正确


@pytest.fixture(autouse=True)
def _clear_account_lockout():
    """账户锁定状态为模块级全局，测试间需隔离，避免相互污染（新增锁定逻辑后必需）。"""
    auth_router._failed_logins.clear()
    yield
    auth_router._failed_logins.clear()


# ---------------------------------------------------------------------------
# 辅助：构造测试应用
# ---------------------------------------------------------------------------
def _make_client():
    app = FastAPI()
    app.include_router(auth_router.router)
    return TestClient(app)


# ---------------------------------------------------------------------------
# 限流
# ---------------------------------------------------------------------------
class _Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


def test_allow_login_attempt_counts_up_to_max(monkeypatch):
    clock = _Clock(1000.0)
    monkeypatch.setattr(auth_router.time, "monotonic", clock)
    auth_router._login_attempts.clear()
    ip = "9.9.9.9"
    for i in range(auth_router._LOGIN_MAX_ATTEMPTS):
        assert auth_router._allow_login_attempt(ip) is True
    # 第 11 次被拒
    assert auth_router._allow_login_attempt(ip) is False


def test_allow_login_attempt_separate_buckets(monkeypatch):
    clock = _Clock(1000.0)
    monkeypatch.setattr(auth_router.time, "monotonic", clock)
    auth_router._login_attempts.clear()
    ip_a = "1.1.1.1"
    for _ in range(auth_router._LOGIN_MAX_ATTEMPTS):
        assert auth_router._allow_login_attempt(ip_a) is True
    # A 已达上限，但 B 是新桶，仍可放行
    assert auth_router._allow_login_attempt("2.2.2.2") is True


def test_allow_login_attempt_window_expiry(monkeypatch):
    clock = _Clock(1000.0)
    monkeypatch.setattr(auth_router.time, "monotonic", clock)
    auth_router._login_attempts.clear()
    ip = "3.3.3.3"
    assert auth_router._allow_login_attempt(ip) is True
    # 推进超过窗口
    clock.advance(auth_router._LOGIN_WINDOW_SECONDS + 1)
    # 旧记录已过窗口，应再次放行
    assert auth_router._allow_login_attempt(ip) is True


# ---------------------------------------------------------------------------
# 滑动拼图验证码
# ---------------------------------------------------------------------------
def test_slide_config_returns_challenge(monkeypatch):
    monkeypatch.setattr(
        auth_router, "create_challenge",
        lambda: {"challenge_id": "cid12345678", "bg": "bg", "slider": "sl"},
    )
    c = _make_client()
    r = c.get("/v1/auth/slide-config")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["challenge_id"] == "cid12345678"
    assert "bg" in body and "slider" in body


def test_slide_verify_success(monkeypatch):
    monkeypatch.setattr(auth_router, "_client_ip", lambda req: "5.5.5.5")
    monkeypatch.setattr(auth_router, "verify_attempt", lambda cid, x, ip: "tok-abc")
    c = _make_client()
    r = c.post("/v1/auth/slide-verify",
               json={"challenge_id": "cid12345678", "x": 120})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["slide_token"] == "tok-abc"


def test_slide_verify_failure(monkeypatch):
    monkeypatch.setattr(auth_router, "_client_ip", lambda req: "6.6.6.6")
    monkeypatch.setattr(auth_router, "verify_attempt", lambda cid, x, ip: None)
    c = _make_client()
    r = c.post("/v1/auth/slide-verify",
               json={"challenge_id": "cid12345678", "x": 120})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False


# ---------------------------------------------------------------------------
# 验证码收敛：Turnstile 端点已移除
# ---------------------------------------------------------------------------
def test_turnstile_config_endpoint_removed():
    c = _make_client()
    r = c.get("/v1/auth/turnstile-config")
    assert r.status_code == 404


def test_turnstile_widget_endpoint_removed():
    c = _make_client()
    r = c.get("/v1/auth/turnstile-widget")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# 注册
# ---------------------------------------------------------------------------
def test_register_slide_fail(monkeypatch):
    monkeypatch.setattr(auth_router, "_client_ip", lambda req: "7.7.7.7")
    monkeypatch.setattr(auth_router, "verify_slide_token", lambda tok, ip: False)
    c = _make_client()
    r = c.post("/v1/auth/register",
               json={"username": "u1", "password": "p123456", "email": ""})
    assert r.status_code == 200
    assert r.json()["ok"] is False


def test_register_success(monkeypatch):
    monkeypatch.setattr(auth_router, "_client_ip", lambda req: "7.7.7.7")
    monkeypatch.setattr(auth_router, "verify_slide_token", lambda tok, ip: True)
    monkeypatch.setattr(
        auth_router, "register_user",
        lambda username, password, email: {"ok": True, "username": username},
    )
    c = _make_client()
    r = c.post("/v1/auth/register",
               json={"username": "u2", "password": "p123456", "email": "a@b.c"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["username"] == "u2"


# ---------------------------------------------------------------------------
# 登录（含限流）
# ---------------------------------------------------------------------------
def _fill_rate_limit(ip="8.8.8.8"):
    auth_router._login_attempts.clear()
    auth_router._login_attempts[ip] = [
        auth_router.time.monotonic()
    ] * auth_router._LOGIN_MAX_ATTEMPTS


def test_login_rate_limited(monkeypatch):
    monkeypatch.setattr(auth_router, "_client_ip", lambda req: "8.8.8.8")
    # 填满限流桶
    auth_router._login_attempts.clear()
    auth_router._login_attempts["8.8.8.8"] = [
        auth_router.time.monotonic()
    ] * auth_router._LOGIN_MAX_ATTEMPTS
    c = _make_client()
    r = c.post("/v1/auth/login",
               json={"username": "u", "password": "p", "slide_token": "t"})
    assert r.status_code == 429
    assert r.headers.get("Retry-After") == "60"


def test_login_slide_fail(monkeypatch):
    monkeypatch.setattr(auth_router, "_client_ip", lambda req: "8.8.8.8")
    monkeypatch.setattr(auth_router, "verify_slide_token", lambda tok, ip: False)
    auth_router._login_attempts.clear()
    c = _make_client()
    r = c.post("/v1/auth/login",
               json={"username": "u", "password": "p", "slide_token": "bad"})
    assert r.status_code == 200
    assert r.json()["ok"] is False


def test_login_success(monkeypatch):
    monkeypatch.setattr(auth_router, "_client_ip", lambda req: "8.8.8.8")
    monkeypatch.setattr(auth_router, "verify_slide_token", lambda tok, ip: True)
    monkeypatch.setattr(
        auth_router, "login_user",
        lambda username, password, admin_code: {
            "ok": True, "token": "jwt", "role": "user",
        },
    )
    auth_router._login_attempts.clear()
    c = _make_client()
    r = c.post("/v1/auth/login",
               json={"username": "u", "password": "p", "slide_token": "good"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["token"] == "jwt"


# ---------------------------------------------------------------------------
# 管理后台登录
# ---------------------------------------------------------------------------
def test_admin_console_login_rate_limited(monkeypatch):
    monkeypatch.setattr(auth_router, "_client_ip", lambda req: "9.9.9.1")
    auth_router._login_attempts.clear()
    auth_router._login_attempts["9.9.9.1"] = [
        auth_router.time.monotonic()
    ] * auth_router._LOGIN_MAX_ATTEMPTS
    c = _make_client()
    r = c.post("/v1/admin/auth/login",
               json={"username": "a", "password": "p", "admin_code": "c"})
    assert r.status_code == 429


def test_admin_console_login_success(monkeypatch):
    monkeypatch.setattr(auth_router, "_client_ip", lambda req: "9.9.9.2")
    monkeypatch.setattr(
        auth_router, "login_user",
        lambda username, password, admin_code: {
            "ok": True, "token": "jwt", "role": "admin",
        },
    )
    monkeypatch.setattr(auth_router, "is_admin", lambda username: True)
    auth_router._login_attempts.clear()
    c = _make_client()
    r = c.post("/v1/admin/auth/login",
               json={"username": "admin", "password": "p", "admin_code": "c"})
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_admin_console_login_non_admin(monkeypatch):
    monkeypatch.setattr(auth_router, "_client_ip", lambda req: "9.9.9.3")
    monkeypatch.setattr(
        auth_router, "login_user",
        lambda username, password, admin_code: {
            "ok": True, "token": "jwt", "role": "user",
        },
    )
    monkeypatch.setattr(auth_router, "is_admin", lambda username: False)
    auth_router._login_attempts.clear()
    c = _make_client()
    r = c.post("/v1/admin/auth/login",
               json={"username": "notadmin", "password": "p", "admin_code": "c"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False


# ---------------------------------------------------------------------------
# 当前用户
# ---------------------------------------------------------------------------
def test_me_returns_user(monkeypatch):
    c = _make_client()
    c.app.dependency_overrides[get_current_user] = lambda: {
        "username": "me", "email": "me@x.com", "role": "user", "created_at": "t0",
        "nickname": "小智", "avatar_url": "data:image/webp;base64,AAAA",
    }
    r = c.get("/v1/auth/me")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["username"] == "me"
    assert body["role"] == "user"
    assert body["nickname"] == "小智"
    assert body["display_name"] == "小智"
    assert body["avatar_url"] == "data:image/webp;base64,AAAA"
    assert body["has_avatar"] is True
    c.app.dependency_overrides.clear()


def test_me_without_profile_falls_back_to_username(monkeypatch):
    c = _make_client()
    c.app.dependency_overrides[get_current_user] = lambda: {
        "username": "plain", "role": "user",
    }
    r = c.get("/v1/auth/me")
    assert r.status_code == 200
    body = r.json()
    assert body["nickname"] == ""
    assert body["display_name"] == "plain"
    assert body["avatar_url"] == ""
    assert body["has_avatar"] is False
    c.app.dependency_overrides.clear()
