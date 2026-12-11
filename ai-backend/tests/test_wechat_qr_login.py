"""普通浏览器微信扫码登录（routers/auth.py 的 /v1/auth/wechat/qr/*）测试。

链路设计（把「公众号网页授权」反过来用，无需微信开放平台网站应用资质）：

1. 电脑端 ``GET /qr/ticket`` 拿票据，前端把 scan_url 渲染成二维码；
2. 手机微信扫码 → ``GET /qr/enter?ticket=…`` → 302 到微信授权页，同时把
   state 和票据绑定、下发 state Cookie；
3. 微信回调 → 校验 state → JWT 挂到票据上，手机端显示「电脑端已登录」；
4. 电脑端 ``GET /qr/poll?ticket=…`` 取票，一次性，取走即焚。

覆盖：未配 secret、未知/过期票据、正常全流程、一次性取票、超时过期、
以及「不带票据的普通回调仍走原成功页」的回归。
"""
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
import routers.auth as auth_router
from config import Config

TOKEN_RE = __import__("re").compile(r'var TOKEN = "([^"]+)";')


@pytest.fixture(autouse=True)
def clean_qr_state():
    """票据表是模块级字典，测试之间必须清干净，避免串票。"""
    with auth_router._qr_lock:
        auth_router._qr_tickets.clear()
        auth_router._qr_state_to_ticket.clear()
    yield
    with auth_router._qr_lock:
        auth_router._qr_tickets.clear()
        auth_router._qr_state_to_ticket.clear()


@pytest.fixture
def users_file(tmp_path, monkeypatch):
    path = tmp_path / "users.json"
    monkeypatch.setattr(auth, "USERS_FILE", path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path)
    return path


@pytest.fixture
def client(users_file, monkeypatch):
    monkeypatch.setattr(Config, "WECHAT_APP_ID", "wxtestappid")
    monkeypatch.setattr(Config, "WECHAT_APP_SECRET", "test-secret")
    monkeypatch.setattr(
        Config, "WECHAT_OAUTH_REDIRECT_URI", "http://zhishu.owo.lat/v1/auth/wechat/callback"
    )
    monkeypatch.setattr(Config, "WECHAT_OAUTH_SCOPE", "snsapi_base")
    app = FastAPI()
    app.include_router(auth_router.router)
    return TestClient(app)


def _stub_openid(monkeypatch, openid: str = "oQR0000000000000000000000000") -> None:
    async def fake_exchange(code: str) -> str:
        return openid

    monkeypatch.setattr(auth_router, "_exchange_wechat_code", fake_exchange)


def _ticket(client) -> dict:
    response = client.get("/v1/auth/wechat/qr/ticket")
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# /qr/ticket
# ---------------------------------------------------------------------------
def test_ticket_requires_app_secret(client, monkeypatch):
    monkeypatch.setattr(Config, "WECHAT_APP_SECRET", "")

    response = client.get("/v1/auth/wechat/qr/ticket")

    assert response.status_code == 503
    body = response.json()
    assert body["ok"] is False
    assert "WECHAT_APP_SECRET" in body["message"]


def test_ticket_issues_scan_url_pointing_back_to_enter(client):
    body = _ticket(client)

    assert body["ok"] is True
    assert body["ticket"]
    assert body["expires_in"] == auth_router._QR_TICKET_TTL_SECONDS
    assert body["poll_interval_ms"] > 0
    scan = urlparse(body["scan_url"])
    assert scan.path == "/v1/auth/wechat/qr/enter"
    assert parse_qs(scan.query)["ticket"] == [body["ticket"]]


def test_ticket_is_unique_per_request(client):
    assert _ticket(client)["ticket"] != _ticket(client)["ticket"]


# ---------------------------------------------------------------------------
# /qr/enter
# ---------------------------------------------------------------------------
def test_enter_rejects_unknown_ticket(client):
    response = client.get("/v1/auth/wechat/qr/enter?ticket=nope", follow_redirects=False)

    assert response.status_code == 410
    assert "二维码已过期" in response.text


def test_enter_redirects_to_wechat_and_binds_state(client):
    ticket = _ticket(client)["ticket"]

    response = client.get(f"/v1/auth/wechat/qr/enter?ticket={ticket}", follow_redirects=False)

    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("https://open.weixin.qq.com/connect/oauth2/authorize?")
    state = parse_qs(urlparse(location).query)["state"][0]
    with auth_router._qr_lock:
        assert auth_router._qr_state_to_ticket.get(state) == ticket
    assert auth_router.OAUTH_STATE_COOKIE in response.cookies


def test_enter_without_secret_reports_error_page(client, monkeypatch):
    ticket = _ticket(client)["ticket"]
    monkeypatch.setattr(Config, "WECHAT_APP_SECRET", "")

    response = client.get(f"/v1/auth/wechat/qr/enter?ticket={ticket}", follow_redirects=False)

    assert response.status_code == 500
    assert "WECHAT_APP_SECRET" in response.text


# ---------------------------------------------------------------------------
# /qr/poll
# ---------------------------------------------------------------------------
def test_poll_unknown_ticket_reports_expired(client):
    response = client.get("/v1/auth/wechat/qr/poll?ticket=nope")

    assert response.status_code == 200
    assert response.json()["status"] == "expired"


def test_poll_stays_pending_until_scanned(client):
    ticket = _ticket(client)["ticket"]

    body = client.get(f"/v1/auth/wechat/qr/poll?ticket={ticket}").json()

    assert body["ok"] is True
    assert body["status"] == "pending"
    assert "token" not in body


# ---------------------------------------------------------------------------
# 全流程
# ---------------------------------------------------------------------------
def test_full_qr_login_flow_delivers_token_once(client, users_file, monkeypatch):
    _stub_openid(monkeypatch)
    ticket = _ticket(client)["ticket"]

    enter = client.get(f"/v1/auth/wechat/qr/enter?ticket={ticket}", follow_redirects=False)
    state = parse_qs(urlparse(enter.headers["location"]).query)["state"][0]

    callback = client.get(f"/v1/auth/wechat/callback?code=CODE1&state={state}")

    assert callback.status_code == 200
    assert "电脑端已登录" in callback.text
    assert "ai_gateway_token" not in callback.text, "扫码登录的 JWT 只走轮询，不能写进手机端页面"

    first = client.get(f"/v1/auth/wechat/qr/poll?ticket={ticket}").json()
    assert first["status"] == "ok"
    assert auth.verify_token(first["token"]) is not None
    assert users_file.exists(), "应当为扫码用户建号"

    second = client.get(f"/v1/auth/wechat/qr/poll?ticket={ticket}").json()
    assert second["status"] == "expired", "票据一次性，取走即焚"


def test_callback_without_ticket_keeps_legacy_success_page(client, monkeypatch):
    """回归：手机微信内直接点按钮的老链路不能因为扫码改造而改变。"""
    _stub_openid(monkeypatch)

    authorize = client.get("/v1/auth/wechat/authorize", follow_redirects=False)
    state = parse_qs(urlparse(authorize.headers["location"]).query)["state"][0]

    response = client.get(f"/v1/auth/wechat/callback?code=CODE1&state={state}")

    assert response.status_code == 200
    assert "登录成功" in response.text
    assert TOKEN_RE.search(response.text), "老链路仍应把 JWT 写进页面"


# ---------------------------------------------------------------------------
# 过期与容量兜底
# ---------------------------------------------------------------------------
def test_expired_ticket_is_purged(client):
    ticket = _ticket(client)["ticket"]
    with auth_router._qr_lock:
        auth_router._qr_tickets[ticket]["expires_at"] = auth_router._qr_now() - 1

    assert client.get(f"/v1/auth/wechat/qr/poll?ticket={ticket}").json()["status"] == "expired"
    with auth_router._qr_lock:
        assert ticket not in auth_router._qr_tickets


def test_issue_clears_table_when_capacity_reached(client, monkeypatch):
    monkeypatch.setattr(auth_router, "_QR_TICKET_MAX_ENTRIES", 2)

    _ticket(client)
    _ticket(client)
    ticket = _ticket(client)["ticket"]

    with auth_router._qr_lock:
        assert len(auth_router._qr_tickets) == 1
        assert ticket in auth_router._qr_tickets


def test_deliver_refuses_unknown_or_taken_ticket():
    assert auth_router._qr_deliver("missing", "tok", "user") is False
    ticket = auth_router._qr_issue()
    assert auth_router._qr_deliver(ticket, "tok", "user") is True
    assert auth_router._qr_deliver(ticket, "tok2", "user2") is False
