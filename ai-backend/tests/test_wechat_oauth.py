"""微信网页授权登录（routers/auth.py）测试。

覆盖：
* /authorize 拼装微信授权 URL（appid / redirect_uri / scope / #wechat_redirect），
  并签发一次性 state + HttpOnly Cookie（CSRF）；
* /callback：缺 code、state 校验、微信 errcode、首次建号（NX_ uid + openid 落库）、老用户复用；
* 出站请求必须 trust_env=False（不继承系统代理），且参数完整；
* 登录成功页把 JWT 写进同源 localStorage 的 ai_gateway_token。
"""
import asyncio
import json
import re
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
from user_store import DuplicateUserError  # noqa: F401  （确保异常类型可导入）

UID_RE = re.compile(r"^NX_[A-Za-z0-9]{16}$")
TOKEN_RE = re.compile(r'var TOKEN = "([^"]+)";')


@pytest.fixture
def users_file(tmp_path, monkeypatch):
    """用户库指向临时文件，绝不触碰真实 data/users.json。"""
    path = tmp_path / "users.json"
    monkeypatch.setattr(auth, "USERS_FILE", path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path)
    return path


@pytest.fixture
def client(users_file, monkeypatch):
    monkeypatch.setattr(Config, "WECHAT_APP_ID", "wxtestappid")
    monkeypatch.setattr(Config, "WECHAT_APP_SECRET", "test-secret")
    monkeypatch.setattr(
        Config, "WECHAT_OAUTH_REDIRECT_URI", "https://6i.auxx.cn/v1/auth/wechat/callback"
    )
    monkeypatch.setattr(Config, "WECHAT_OAUTH_SCOPE", "snsapi_base")
    app = FastAPI()
    app.include_router(auth_router.router)
    return TestClient(app)


def _records(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _stub_openid(monkeypatch, openid: str) -> None:
    async def fake_exchange(code: str) -> str:
        return openid

    monkeypatch.setattr(auth_router, "_exchange_wechat_code", fake_exchange)


def _callback_url(client, code: str) -> str:
    """模拟真实授权起点：先 /authorize 拿一次性 state + HttpOnly Cookie。

    2026-11-20 起回调强制校验 state（CSRF 防护），因此所有成功 / 业务失败
    分支都必须先走 /authorize，不能再直接裸调 /callback。
    """
    r = client.get("/v1/auth/wechat/authorize", follow_redirects=False)
    assert r.status_code == 302
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    return f"/v1/auth/wechat/callback?code={code}&state={state}"


# ---------------------------------------------------------------------------
# /authorize
# ---------------------------------------------------------------------------
def test_authorize_redirects_to_wechat(client):
    response = client.get("/v1/auth/wechat/authorize", follow_redirects=False)

    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("https://open.weixin.qq.com/connect/oauth2/authorize?")
    assert location.endswith("#wechat_redirect")

    query = parse_qs(urlparse(location).query)
    assert query["appid"] == ["wxtestappid"]
    assert query["redirect_uri"] == ["https://6i.auxx.cn/v1/auth/wechat/callback"]
    assert query["response_type"] == ["code"]
    assert query["scope"] == ["snsapi_base"]


def test_authorize_without_secret_shows_error(client, monkeypatch):
    monkeypatch.setattr(Config, "WECHAT_APP_SECRET", "")

    response = client.get("/v1/auth/wechat/authorize", follow_redirects=False)

    assert response.status_code == 500
    assert "WECHAT_APP_SECRET" in response.text


# ---------------------------------------------------------------------------
# /callback —— 失败分支
# ---------------------------------------------------------------------------
def test_callback_requires_code(client):
    response = client.get("/v1/auth/wechat/callback")

    assert response.status_code == 400
    assert "缺少 code" in response.text


def test_callback_surfaces_wechat_error(client, monkeypatch):
    async def fake_exchange(code: str) -> str:
        raise auth_router.WechatOAuthError("微信授权失败（40029）：invalid code")

    monkeypatch.setattr(auth_router, "_exchange_wechat_code", fake_exchange)

    response = client.get(_callback_url(client, "BAD"))

    assert response.status_code == 400
    assert "40029" in response.text
    assert not auth._load_users(), "授权失败时不应创建用户"


# ---------------------------------------------------------------------------
# /callback —— 首次建号 / 老用户复用
# ---------------------------------------------------------------------------
def test_callback_creates_user_with_nx_uid(client, users_file, monkeypatch):
    openid = "oABC123456789012345678901234"
    _stub_openid(monkeypatch, openid)

    response = client.get(_callback_url(client, "CODE1"))

    assert response.status_code == 200
    assert "登录成功" in response.text
    assert "ai_gateway_token" in response.text

    users = _records(users_file)
    assert len(users) == 1
    username, record = next(iter(users.items()))

    assert username.startswith("wx_")
    assert UID_RE.match(record["uid"]), record["uid"]
    assert record["openid"] == openid
    assert record["auth_provider"] == "wechat"
    assert record["password"] == "", "微信用户不应有可用本地密码"

    token = TOKEN_RE.search(response.text).group(1)
    payload = auth.verify_token(token)
    assert payload is not None
    assert payload["username"] == username
    assert payload["uid"] == record["uid"]

    # 空密码 hash 必须让账号密码登录恒失败，避免微信账号被密码登录绕过
    assert auth.verify_password("", record["password"]) is False


def test_callback_reuses_existing_openid(client, users_file, monkeypatch):
    openid = "oSAMEOPENID000000000000000000"
    _stub_openid(monkeypatch, openid)

    # 每次授权都是独立的 state（用后即焚），所以两次回调各自先 /authorize
    first = client.get(_callback_url(client, "CODE1"))
    second = client.get(_callback_url(client, "CODE2"))

    assert first.status_code == 200 and second.status_code == 200

    users = _records(users_file)
    assert len(users) == 1, "同一 openid 不应重复建号"

    first_token = TOKEN_RE.search(first.text).group(1)
    second_token = TOKEN_RE.search(second.text).group(1)
    assert auth.verify_token(first_token)["uid"] == auth.verify_token(second_token)["uid"]


def test_wechat_username_is_sanitized(client, users_file, monkeypatch):
    openid = "o-X_Y/Z.1234567890abcdefg"
    _stub_openid(monkeypatch, openid)

    response = client.get(_callback_url(client, "CODE1"))

    assert response.status_code == 200
    username = next(iter(_records(users_file)))
    assert re.fullmatch(r"[\w.-]{3,24}", username), username


# ---------------------------------------------------------------------------
# 出站请求：必须绕过代理、参数完整
# ---------------------------------------------------------------------------
def test_exchange_wechat_code_disables_env_proxy(monkeypatch):
    monkeypatch.setattr(Config, "WECHAT_APP_ID", "wxtestappid")
    monkeypatch.setattr(Config, "WECHAT_APP_SECRET", "test-secret")

    captured = {}

    class FakeResponse:
        def json(self):
            return {"openid": "oTestOpenid", "access_token": "at"}

    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        async def get(self, url, params=None):
            captured["url"] = url
            captured["params"] = params
            return FakeResponse()

    monkeypatch.setattr(auth_router.httpx, "AsyncClient", FakeClient)

    openid = asyncio.run(auth_router._exchange_wechat_code("CODE"))

    assert openid == "oTestOpenid"
    assert captured["trust_env"] is False, "必须显式关闭环境代理，防止 MITM 代理与密钥外泄"
    assert captured["url"] == "https://api.weixin.qq.com/sns/oauth2/access_token"
    assert captured["params"]["appid"] == "wxtestappid"
    assert captured["params"]["secret"] == "test-secret"
    assert captured["params"]["code"] == "CODE"
    assert captured["params"]["grant_type"] == "authorization_code"


def test_exchange_rejects_missing_secret(monkeypatch):
    monkeypatch.setattr(Config, "WECHAT_APP_SECRET", "")

    with pytest.raises(auth_router.WechatOAuthError):
        asyncio.run(auth_router._exchange_wechat_code("CODE"))


def test_exchange_rejects_payload_without_openid(monkeypatch):
    monkeypatch.setattr(Config, "WECHAT_APP_SECRET", "test-secret")

    class FakeResponse:
        def json(self):
            return {"access_token": "at", "scope": "snsapi_base"}

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        async def get(self, url, params=None):
            return FakeResponse()

    monkeypatch.setattr(auth_router.httpx, "AsyncClient", FakeClient)

    with pytest.raises(auth_router.WechatOAuthError):
        asyncio.run(auth_router._exchange_wechat_code("CODE"))


@pytest.mark.parametrize("payload", [[], ["openid"], "openid", 123, None])
def test_exchange_rejects_non_dict_payload(monkeypatch, payload):
    """非 dict 响应不能冒成 AttributeError（500 栈），必须转 WechatOAuthError。"""
    monkeypatch.setattr(Config, "WECHAT_APP_SECRET", "test-secret")

    class FakeResponse:
        def json(self):
            return payload

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info):
            return False

        async def get(self, url, params=None):
            return FakeResponse()

    monkeypatch.setattr(auth_router.httpx, "AsyncClient", FakeClient)

    with pytest.raises(auth_router.WechatOAuthError):
        asyncio.run(auth_router._exchange_wechat_code("CODE"))


# ---------------------------------------------------------------------------
# /callback —— 并发建号连续冲突：必须给可读错误页，不能抛 500 栈
# ---------------------------------------------------------------------------
def test_callback_reports_conflict_instead_of_raising(client, monkeypatch):
    _stub_openid(monkeypatch, "oConflict00000000000000000000")

    calls = {"n": 0}

    def always_conflict(openid):
        calls["n"] += 1
        raise auth_router.user_store.DuplicateUserError("uid 碰撞")

    monkeypatch.setattr(auth_router, "_find_or_create_wechat_user", always_conflict)

    response = client.get(_callback_url(client, "CODE1"))

    assert response.status_code == 503
    assert "账号创建冲突" in response.text
    assert calls["n"] == 2, "应当重试一次再报错"
