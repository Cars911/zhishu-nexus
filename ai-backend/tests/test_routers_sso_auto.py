"""routers/sso.py 单元测试（仅新增测试，不改动业务代码）。

覆盖：
- 纯函数：_origin（归一化/拒绝非法）、_pkce_challenge（确定性/43 字符）、_new_user_code（8 位字母表）
- 注册（slide 失败 ok=False / 成功转发）
- 会话查询（无 cookie→未认证 / 有 cookie→已认证）
- 登出（无 cookie→ok True）
- 授权码发放（client_id 非法 400 / 来源非法 400 / slide 失败 ok=False / 成功签发 code+state）
- 令牌兑换（无效 code→400 / PKCE 匹配成功）
- 设备登录 start（成功返回 device_code+user_code）
- 设备授权（slide 失败 / 成功）
- 设备令牌轮询（pending / approved）
"""
import sys
import time as _time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
import database
import routers.sso as sso
from slide_captcha import verify_slide_token

_CLIENT_IP = "1.1.1.1"
_STATE = "x" * 16  # 满足 min_length=16


@pytest.fixture(autouse=True)
def _setup(tmp_path, monkeypatch):
    db = tmp_path / "sso.sqlite"
    monkeypatch.setattr(database, "DB_PATH", db)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(sso, "_client_ip", lambda req: _CLIENT_IP)
    monkeypatch.setattr(sso, "verify_slide_token", lambda t, ip: True)
    monkeypatch.setattr(sso, "get_user", lambda u: {"username": u, "role": "user"})
    monkeypatch.setattr(sso, "login_user", lambda u, p, a="": {"ok": True, "token": "jwt", "role": "user"})
    monkeypatch.setattr(sso, "register_user", lambda u, p, e="": {"ok": True})
    monkeypatch.setattr(sso, "is_admin", lambda u: False)
    yield


def _client():
    app = FastAPI()
    app.include_router(sso.router)
    return TestClient(app)


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------
def test_origin_normalizes():
    assert sso._origin("https://Example.COM/") == "https://example.com"
    assert sso._origin("http://localhost:8000") == "http://localhost:8000"


def test_origin_rejects_invalid():
    assert sso._origin("") == ""
    assert sso._origin("ftp://x.com") == ""
    assert sso._origin("http://user:pw@x.com") == ""
    assert sso._origin("http://x.com/path?q=1") == ""
    assert sso._origin("not a url") == ""


def test_pkce_challenge_deterministic_and_len():
    v = "a" * 43
    c1 = sso._pkce_challenge(v)
    c2 = sso._pkce_challenge(v)
    assert c1 == c2
    assert len(c1) == 43
    assert all(ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_" for ch in c1)


def test_new_user_code_format():
    code = sso._new_user_code()
    assert len(code) == 8
    assert all(ch in sso._DEVICE_USER_CODE_ALPHABET for ch in code)


# ---------------------------------------------------------------------------
# 注册
# ---------------------------------------------------------------------------
def test_register_slide_fail():
    c = _client()
    # 临时把 verify_slide_token 改成 False（下一测试由 fixture 重置回 True）
    sso.verify_slide_token = lambda t, ip: False
    r = c.post("/v1/sso/register", json={
        "username": "u1", "password": "p123456", "email": "", "slide_token": "bad",
    })
    assert r.status_code == 200
    assert r.json()["ok"] is False


def test_register_success():
    c = _client()
    r = c.post("/v1/sso/register", json={
        "username": "u2", "password": "p123456", "email": "a@b.c", "slide_token": "ok",
    })
    assert r.status_code == 200
    assert r.json()["ok"] is True


# ---------------------------------------------------------------------------
# 会话查询 / 登出
# ---------------------------------------------------------------------------
def test_session_no_cookie_unauthenticated():
    c = _client()
    r = c.get("/v1/sso/session")
    assert r.status_code == 200
    assert r.json()["authenticated"] is False


def test_session_with_cookie_authenticated():
    c = _client()
    sid = "sesscookie123"
    database.create_sso_session(sso._sha256_hex(sid), "bob", False, int(_time.time()) + 3600)
    r = c.get("/v1/sso/session", cookies={sso._SESSION_COOKIE: sid})
    body = r.json()
    assert body["authenticated"] is True
    assert body["username"] == "bob"


def test_logout_no_cookie_ok():
    c = _client()
    r = c.post("/v1/sso/logout")
    assert r.status_code == 200
    assert r.json()["ok"] is True


# ---------------------------------------------------------------------------
# 授权码发放
# ---------------------------------------------------------------------------
def _authorize_body(**over):
    body = {
        "username": "u3", "password": "p123456", "admin_code": "",
        "client_id": "main-web", "client_origin": "http://testserver",
        "state": _STATE, "code_challenge": sso._pkce_challenge("a" * 43),
        "slide_token": "ok",
    }
    body.update(over)
    return body


def test_authorize_bad_client_id_400():
    c = _client()
    r = c.post("/v1/sso/authorize", json=_authorize_body(client_id="evil"))
    assert r.status_code == 400


def test_authorize_bad_origin_400():
    c = _client()
    r = c.post("/v1/sso/authorize", json=_authorize_body(client_origin="http://evil.example.com"))
    assert r.status_code == 400


def test_authorize_slide_fail_ok_false():
    c = _client()
    sso.verify_slide_token = lambda t, ip: False
    r = c.post("/v1/sso/authorize", json=_authorize_body())
    assert r.status_code == 200
    assert r.json()["ok"] is False


def test_authorize_success_issues_code():
    c = _client()
    r = c.post("/v1/sso/authorize", json=_authorize_body())
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["code"]
    assert body["state"] == _STATE


# ---------------------------------------------------------------------------
# 令牌兑换
# ---------------------------------------------------------------------------
def test_token_invalid_code_400():
    c = _client()
    r = c.post("/v1/sso/token", json={
        "code": "x" * 32, "client_id": "main-web",
        "client_origin": "http://testserver", "code_verifier": "a" * 43,
    })
    assert r.status_code == 400


def test_token_exchange_success():
    c = _client()
    verifier = "a" * 43
    challenge = sso._pkce_challenge(verifier)
    code = "x" * 40  # >= 32 字符
    database.create_sso_auth_code(
        sso._sha256_hex(code), "u3", "main-web", "http://testserver",
        challenge, int(_time.time()) + 120,
    )
    r = c.post("/v1/sso/token", json={
        "code": code, "client_id": "main-web",
        "client_origin": "http://testserver", "code_verifier": verifier,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["username"] == "u3"
    assert body["token"]


# ---------------------------------------------------------------------------
# 设备登录
# ---------------------------------------------------------------------------
def test_device_start_success():
    c = _client()
    r = c.post("/v1/sso/device/start", json={"client_id": "electron"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["device_code"]
    assert len(body["user_code"]) == 8


def test_device_start_bad_client_422():
    # SsoDeviceStartRequest.client_id 为 Literal，非法值被 Pydantic 在 422 拦截，
    # 业务层 400 分支（非 Literal 客户端）因此不可达
    c = _client()
    r = c.post("/v1/sso/device/start", json={"client_id": "web"})
    assert r.status_code == 422


def test_device_authorize_slide_fail():
    c = _client()
    sso.verify_slide_token = lambda t, ip: False
    r = c.post("/v1/sso/device/authorize", json={
        "client_id": "electron", "user_code": "ABCD1234",
        "username": "u4", "password": "p123456", "slide_token": "bad",
    })
    assert r.status_code == 200
    assert r.json()["ok"] is False


def test_device_authorize_success(monkeypatch):
    c = _client()
    # device/start 拿到真实 user_code（端点内部直接 approve 该 user_code）
    start = c.post("/v1/sso/device/start", json={"client_id": "electron"}).json()
    user_code = start["user_code"]
    r = c.post("/v1/sso/device/authorize", json={
        "client_id": "electron", "user_code": user_code,
        "username": "u4", "password": "p123456", "slide_token": "ok",
    })
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_device_token_poll_pending_then_approved(monkeypatch):
    c = _client()
    # 用可控时钟驱动数据库时间，避免触发 5s 轮询间隔的 slow_down
    clock = {"t": 1000.0}
    monkeypatch.setattr(database.time, "time", lambda: clock["t"])
    start = c.post("/v1/sso/device/start", json={"client_id": "electron"}).json()
    device_code = start["device_code"]
    user_code = start["user_code"]
    # 未授权 -> pending（同时写入 last_poll_at=1000）
    rp = c.post("/v1/sso/device/token", json={
        "client_id": "electron", "device_code": device_code,
    })
    assert rp.json()["status"] == "authorization_pending"
    # 推进时钟越过轮询间隔再授权
    clock["t"] += 6
    database.approve_sso_device_code(user_code.upper(), "electron", "u5")
    ra = c.post("/v1/sso/device/token", json={
        "client_id": "electron", "device_code": device_code,
    })
    body = ra.json()
    assert body["status"] == "approved"
    assert body["ok"] is True
    assert body["token"]
