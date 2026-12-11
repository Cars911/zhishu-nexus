"""routers/sso、routers/auth、auth.py、dependencies.py 的分支补充测试。

补齐：
* SSO：来源格式校验、浏览器会话失效清理、建立会话时用户不存在、
  授权/设备授权的限流与失败返回、授权码落库失败、PKCE 非 ASCII、设备码签发失败、
  设备轮询 slow_down、Cookie 会话直达；
* auth 路由：限流桶溢出清理、锁定过期自动解锁、注册失败审计、登录锁定 429、管理台登录三分支；
* auth.py：JWT 密钥文件创建/复用、用户表损坏回退、管理员重名与短用户名；
* dependencies：可信代理列表脏值跳过、全可信链取最左、token 缺 username。

只加测试，不改生产逻辑。
"""
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

import auth as auth_mod
import database
import dependencies
import routers.auth as auth_router
import routers.sso as sso

CLIENT_IP = "1.1.1.1"
STATE = "s" * 16


# ---------------------------------------------------------------------------
# routers/sso
# ---------------------------------------------------------------------------
@pytest.fixture
def sso_client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "sso.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(sso, "_client_ip", lambda req: CLIENT_IP)
    monkeypatch.setattr(sso, "verify_slide_token", lambda t, ip: True)
    monkeypatch.setattr(sso, "get_user", lambda u: {"username": u, "role": "user"})
    monkeypatch.setattr(sso, "login_user", lambda u, p, a="": {"ok": True, "token": "jwt", "role": "user"})
    monkeypatch.setattr(sso, "is_admin", lambda u: False)
    monkeypatch.setattr(sso, "_allow_login_attempt", lambda ip: True)
    app = FastAPI()
    app.include_router(sso.router)
    return TestClient(app)


def _authorize_body(**over):
    body = {
        "username": "u3", "password": "p123456", "admin_code": "",
        "client_id": "main-web", "client_origin": "http://testserver",
        "state": STATE, "code_challenge": sso._pkce_challenge("a" * 43),
        "slide_token": "ok",
    }
    body.update(over)
    return body


def test_authorize_rejects_untrimmed_origin(sso_client):
    """归一化后与原始串不一致（多前导空格）→ 来源格式错误。"""
    r = sso_client.post("/v1/sso/authorize", json=_authorize_body(client_origin=" http://testserver"))
    assert r.status_code == 400
    assert "格式错误" in r.json()["detail"]


def test_session_cookie_without_record_is_anonymous(sso_client):
    r = sso_client.get("/v1/sso/session", cookies={sso._SESSION_COOKIE: "no-such-session"})
    assert r.json()["authenticated"] is False


def test_session_cookie_for_deleted_user_is_cleaned(sso_client, monkeypatch):
    sid = "sid-deleted"
    database.create_sso_session(sso._sha256_hex(sid), "ghost", False, int(time.time()) + 3600)
    monkeypatch.setattr(sso, "get_user", lambda u: None)

    r = sso_client.get("/v1/sso/session", cookies={sso._SESSION_COOKIE: sid})
    assert r.json()["authenticated"] is False
    # 失效会话应被顺手删除，避免堆积
    assert database.get_sso_session(sso._sha256_hex(sid)) is None


def test_authorize_rejects_when_user_missing(sso_client, monkeypatch):
    monkeypatch.setattr(sso, "get_user", lambda u: None)
    r = sso_client.post("/v1/sso/authorize", json=_authorize_body())
    assert r.status_code == 401


def test_authorize_rate_limited(sso_client, monkeypatch):
    monkeypatch.setattr(sso, "_allow_login_attempt", lambda ip: False)
    r = sso_client.post("/v1/sso/authorize", json=_authorize_body())
    assert r.status_code == 429


def test_authorize_requires_credentials_without_session(sso_client):
    r = sso_client.post("/v1/sso/authorize", json=_authorize_body(username="", password=""))
    assert r.json()["ok"] is False
    assert "请填写账号信息" in r.json()["message"]


def test_authorize_returns_login_failure(sso_client, monkeypatch):
    monkeypatch.setattr(sso, "login_user", lambda u, p, a="": {"ok": False, "message": "密码错误"})
    r = sso_client.post("/v1/sso/authorize", json=_authorize_body())
    assert r.json() == {"ok": False, "message": "密码错误"}


def test_authorize_reports_code_persist_failure(sso_client, monkeypatch):
    monkeypatch.setattr(database, "create_sso_auth_code", lambda *a, **k: False)
    r = sso_client.post("/v1/sso/authorize", json=_authorize_body())
    assert r.status_code == 503


def test_authorize_reuses_cookie_session(sso_client):
    sid = "sid-existing"
    database.create_sso_session(sso._sha256_hex(sid), "bob", False, int(time.time()) + 3600)
    r = sso_client.post(
        "/v1/sso/authorize", json=_authorize_body(username="", password=""),
        cookies={sso._SESSION_COOKIE: sid},
    )
    assert r.status_code == 200 and r.json()["ok"] is True


def test_token_rejects_non_ascii_verifier(sso_client):
    r = sso_client.post("/v1/sso/token", json={
        "code": "c" * 40, "client_id": "main-web",
        "client_origin": "http://testserver", "code_verifier": "é" * 43,
    })
    assert r.status_code == 400
    assert "PKCE" in r.json()["detail"]


def _biometric_body(**over):
    body = {
        "ticket": sso.biometric_ticket.issue("bob"),
        "second_factor": "pin",
        "pin": "123456",
        "password": "",
        "admin_code": "",
        "device_id": "new-device-id",
        "client_id": "main-web",
        "client_origin": "http://testserver",
        "state": STATE,
        "code_challenge": sso._pkce_challenge("b" * 43),
    }
    body.update(over)
    return body


def test_biometric_authorize_pin_sets_cookie_and_returns_code(sso_client, monkeypatch):
    monkeypatch.setattr(sso.pin_auth, "verify_pin", lambda *a, **k: True)
    r = sso_client.post("/v1/sso/biometric/authorize", json=_biometric_body())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["code"] and body["state"] == STATE
    assert sso._SESSION_COOKIE in r.cookies


def test_biometric_authorize_consumes_bad_ticket(sso_client):
    r = sso_client.post("/v1/sso/biometric/authorize", json=_biometric_body(ticket="x" * 40))
    assert r.status_code == 401


def test_session_token_restores_main_app_login(sso_client):
    sid = "sid-token"
    database.create_sso_session(sso._sha256_hex(sid), "bob", False, int(time.time()) + 3600)
    r = sso_client.post("/v1/sso/session-token", cookies={sso._SESSION_COOKIE: sid})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["token"]
    assert body["username"] == "bob"


def test_session_token_without_cookie_is_401(sso_client):
    assert sso_client.post("/v1/sso/session-token").status_code == 401


def test_device_start_rejects_unsupported_client():
    """client_id 是 Literal，HTTP 层被 422 拦住；直接调用处理函数验证业务分支。"""
    class _Req:
        client_id = "web"

    with pytest.raises(Exception) as exc:
        asyncio.run(sso.start_device_login(_Req(), _request()))
    assert getattr(exc.value, "status_code", None) == 400


def _request(headers=None, client=("127.0.0.1", 1)):
    return Request({
        "type": "http", "method": "POST", "path": "/v1/sso",
        "headers": headers or [], "query_string": b"", "scheme": "http",
        "server": ("testserver", 80), "client": client,
    })


def test_device_start_rate_limited(sso_client, monkeypatch):
    monkeypatch.setattr(sso, "_allow_login_attempt", lambda ip: False)
    r = sso_client.post("/v1/sso/device/start", json={"client_id": "electron"})
    assert r.status_code == 429


def test_device_start_reports_persist_failure(sso_client, monkeypatch):
    monkeypatch.setattr(database, "create_sso_device_code", lambda *a, **k: False)
    r = sso_client.post("/v1/sso/device/start", json={"client_id": "electron"})
    assert r.status_code == 503


def test_device_authorize_rate_limited(sso_client, monkeypatch):
    monkeypatch.setattr(sso, "_allow_login_attempt", lambda ip: False)
    r = sso_client.post("/v1/sso/device/authorize", json={
        "client_id": "electron", "user_code": "ABCD1234",
        "username": "u4", "password": "p123456", "slide_token": "ok",
    })
    assert r.status_code == 429


def test_device_authorize_uses_cookie_session(sso_client):
    sid = "sid-device"
    database.create_sso_session(sso._sha256_hex(sid), "alice", False, int(time.time()) + 3600)
    start = sso_client.post("/v1/sso/device/start", json={"client_id": "electron"}).json()
    r = sso_client.post(
        "/v1/sso/device/authorize",
        json={"client_id": "electron", "user_code": start["user_code"], "slide_token": "ok"},
        cookies={sso._SESSION_COOKIE: sid},
    )
    assert r.status_code == 200 and r.json()["ok"] is True


def test_device_authorize_requires_credentials(sso_client):
    r = sso_client.post("/v1/sso/device/authorize", json={
        "client_id": "electron", "user_code": "ABCD1234",
        "username": "", "password": "", "slide_token": "ok",
    })
    assert r.json()["ok"] is False and "请填写账号信息" in r.json()["message"]


def test_device_authorize_returns_login_failure(sso_client, monkeypatch):
    monkeypatch.setattr(sso, "login_user", lambda u, p, a="": {"ok": False, "message": "密码错误"})
    r = sso_client.post("/v1/sso/device/authorize", json={
        "client_id": "electron", "user_code": "ABCD1234",
        "username": "u4", "password": "bad", "slide_token": "ok",
    })
    assert r.json() == {"ok": False, "message": "密码错误"}


def test_device_authorize_unknown_user_code(sso_client):
    r = sso_client.post("/v1/sso/device/authorize", json={
        "client_id": "electron", "user_code": "ZZZZ9999",
        "username": "u4", "password": "p123456", "slide_token": "ok",
    })
    assert r.json()["ok"] is False and "设备码无效" in r.json()["message"]


def test_device_token_reports_slow_down(sso_client, monkeypatch):
    monkeypatch.setattr(database, "poll_sso_device_code", lambda *a, **k: ("slow_down", None))
    r = sso_client.post("/v1/sso/device/token", json={
        "client_id": "electron", "device_code": "d" * 40,
    })
    assert r.json()["status"] == "slow_down" and r.json()["interval"] == 5


# ---------------------------------------------------------------------------
# routers/auth
# ---------------------------------------------------------------------------
@pytest.fixture
def auth_client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "auth.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(auth_router, "_client_ip", lambda req: CLIENT_IP)
    monkeypatch.setattr(auth_router, "_allow_login_attempt", lambda ip: True)
    monkeypatch.setattr(auth_router, "verify_slide_token", lambda t, ip: True)
    monkeypatch.setattr(auth_router, "login_user", lambda u, p, a="": {"ok": True, "token": "jwt"})
    monkeypatch.setattr(auth_router, "register_user", lambda u, p, e="": {"ok": True})
    auth_router._failed_logins.clear()
    auth_router._login_attempts.clear()
    app = FastAPI()
    app.include_router(auth_router.router)
    yield TestClient(app)
    auth_router._failed_logins.clear()
    auth_router._login_attempts.clear()


def test_login_attempt_buckets_reset_when_overflow(monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr(auth_router, "_LOGIN_MAX_BUCKETS", 3)
    auth_router._login_attempts.clear()
    for i in range(5):
        auth_router._login_attempts[f"ip{i}"] = [now]   # 全部是「近期」，无法按过期清理
    assert auth_router._allow_login_attempt("fresh") is True
    assert len(auth_router._login_attempts) == 1


def test_account_lockout_expires_automatically(monkeypatch):
    monkeypatch.setattr(auth_router, "_LOCKOUT_DURATION_SECONDS", 60)
    now = time.monotonic()
    auth_router._failed_logins["u"] = [now - 600] * 5
    locked, remaining = auth_router.check_account_lockout("u")
    assert locked is False and remaining == 0
    assert "u" not in auth_router._failed_logins


def test_register_failure_writes_audit(auth_client, monkeypatch):
    events = []
    monkeypatch.setattr(auth_router.security_audit, "record_event", lambda *a, **k: events.append((a, k)))
    monkeypatch.setattr(auth_router, "register_user", lambda u, p, e="": {"ok": False, "message": "用户名已存在"})
    r = auth_client.post("/v1/auth/register", json={
        "username": "dup", "password": "p12345678", "email": "", "slide_token": "ok",
    })
    assert r.json()["ok"] is False
    assert any(args[1] == "register_fail" for args, _ in events)


def test_login_locked_account_returns_429(auth_client):
    now = time.monotonic()
    auth_router._failed_logins["victim"] = [now] * auth_router._LOCKOUT_MAX_FAILS
    r = auth_client.post("/v1/auth/login", json={
        "username": "victim", "password": "p12345678", "slide_token": "ok",
    })
    assert r.status_code == 429
    assert "锁定" in r.json()["detail"]


def test_login_failure_triggers_lockout_429(auth_client, monkeypatch):
    monkeypatch.setattr(auth_router, "login_user", lambda u, p, a="": {"ok": False, "message": "密码错误"})
    monkeypatch.setattr(auth_router, "register_failed_login", lambda u: True)
    r = auth_client.post("/v1/auth/login", json={
        "username": "someone", "password": "bad", "slide_token": "ok",
    })
    assert r.status_code == 429
    assert r.headers.get("Retry-After") == str(auth_router._LOCKOUT_DURATION_SECONDS)


def test_login_failure_without_lockout_returns_result(auth_client, monkeypatch):
    monkeypatch.setattr(auth_router, "login_user", lambda u, p, a="": {"ok": False, "message": "密码错误"})
    monkeypatch.setattr(auth_router, "register_failed_login", lambda u: False)
    r = auth_client.post("/v1/auth/login", json={
        "username": "someone", "password": "bad", "slide_token": "ok",
    })
    assert r.status_code == 200 and r.json()["ok"] is False


def test_admin_login_locked_returns_429(auth_client):
    now = time.monotonic()
    auth_router._failed_logins["admin"] = [now] * auth_router._LOCKOUT_MAX_FAILS
    r = auth_client.post("/v1/admin/auth/login", json={"username": "admin", "password": "p"})
    assert r.status_code == 429


def test_admin_login_failure_without_lockout_returns_result(auth_client, monkeypatch):
    monkeypatch.setattr(auth_router, "login_user", lambda u, p, a="": {"ok": False, "message": "密码错误"})
    monkeypatch.setattr(auth_router, "register_failed_login", lambda u: False)
    r = auth_client.post("/v1/admin/auth/login", json={"username": "admin", "password": "bad"})
    assert r.json()["ok"] is False and r.json()["message"] == "密码错误"


def test_admin_login_failure_with_lockout_429(auth_client, monkeypatch):
    monkeypatch.setattr(auth_router, "login_user", lambda u, p, a="": {"ok": False, "message": "密码错误"})
    monkeypatch.setattr(auth_router, "register_failed_login", lambda u: True)
    r = auth_client.post("/v1/admin/auth/login", json={"username": "admin", "password": "bad"})
    assert r.status_code == 429


# ---------------------------------------------------------------------------
# auth.py
# ---------------------------------------------------------------------------
def test_jwt_secret_created_then_reused(tmp_path, monkeypatch):
    secret_file = tmp_path / "jwt_secret.key"
    monkeypatch.setattr(auth_mod, "JWT_SECRET_FILE", secret_file)
    monkeypatch.delenv("JWT_SECRET", raising=False)

    created = auth_mod._load_or_create_jwt_secret()
    assert secret_file.exists() and len(created) == 96
    # 第二次应命中 FileExistsError 分支并读回同一个值
    assert auth_mod._load_or_create_jwt_secret() == created


def test_jwt_secret_prefers_env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "configured-secret")
    assert auth_mod._load_or_create_jwt_secret() == "configured-secret"


def test_load_users_tolerates_corrupt_file(tmp_path, monkeypatch):
    users_file = tmp_path / "users.json"
    users_file.write_text("{not-json", encoding="utf-8")
    monkeypatch.setattr(auth_mod, "USERS_FILE", users_file)
    assert auth_mod._load_users() == {}


def test_create_admin_user_rejects_duplicate(monkeypatch):
    monkeypatch.setattr(auth_mod, "_load_users", lambda: {"root": {"role": "admin"}})
    monkeypatch.setattr(auth_mod, "_save_users", lambda users: None)
    r = auth_mod.create_admin_user("root", "StrongPass1234")
    assert r["ok"] is False and "已被注册" in r["message"]


def test_create_admin_user_rejects_short_name(monkeypatch):
    monkeypatch.setattr(auth_mod, "_load_users", lambda: {})
    monkeypatch.setattr(auth_mod, "_save_users", lambda users: None)
    r = auth_mod.create_admin_user("ab", "StrongPass1234")
    assert r["ok"] is False and "至少需要 3 个字符" in r["message"]


def test_create_admin_user_rejects_weak_password(monkeypatch):
    monkeypatch.setattr(auth_mod, "_load_users", lambda: {})
    monkeypatch.setattr(auth_mod, "_save_users", lambda users: None)
    r = auth_mod.create_admin_user("admin2", "short")
    assert r["ok"] is False and "12 位" in r["message"]


# ---------------------------------------------------------------------------
# dependencies.py
# ---------------------------------------------------------------------------
def test_trusted_proxy_networks_skips_blank_and_invalid(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_IPS", " , 10.0.0.0/8 , not-an-ip ,127.0.0.1")
    dependencies._TRUSTED_NETS_CACHE.clear()
    nets = dependencies._trusted_proxy_networks()
    assert len(nets) == 2
    assert any(str(n) == "10.0.0.0/8" for n in nets)


def test_client_ip_returns_leftmost_when_all_hops_trusted(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "127.0.0.0/8")
    dependencies._TRUSTED_NETS_CACHE.clear()
    req = _request(headers=[(b"x-forwarded-for", b"127.0.0.9, 127.0.0.8")])
    assert dependencies._client_ip(req) == "127.0.0.9"


def test_get_current_user_rejects_token_without_username(monkeypatch):
    monkeypatch.setattr(dependencies, "verify_token", lambda token: {"role": "user"})
    with pytest.raises(Exception) as exc:
        asyncio.run(dependencies.get_current_user(authorization="Bearer token"))
    assert getattr(exc.value, "status_code", None) == 401


def test_get_current_user_rejects_unknown_user(monkeypatch):
    monkeypatch.setattr(dependencies, "verify_token", lambda token: {"username": "ghost"})
    monkeypatch.setattr(dependencies, "get_user", lambda u: None)
    with pytest.raises(Exception) as exc:
        asyncio.run(dependencies.get_current_user(authorization="Bearer token"))
    assert getattr(exc.value, "status_code", None) == 401
