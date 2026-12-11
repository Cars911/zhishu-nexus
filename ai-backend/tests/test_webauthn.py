"""WebAuthn（Passkey）测试：用软件认证器跑完整注册 → 登录，并逐条打拒绝路径。

软件认证器就是一把 P-256 私钥 + 手写 CBOR，等价于 Windows Hello 在背后做的事：
平台签名、我们把公钥存下来、登录时验签。这样测试不需要真指纹硬件。
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sys
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import auth  # noqa: E402
import user_store  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from models import WebAuthnCredential  # noqa: E402
from services import webauthn_service as wa  # noqa: E402

USER = "passkey-tester"
PASSWORD = "Passkey12345"
RP_ID = "testserver"
ORIGIN = "http://testserver"


# --------------------------------------------------------------------------- CBOR 编码


def _head(major: int, value: int) -> bytes:
    if value < 24:
        return bytes([(major << 5) | value])
    if value < 256:
        return bytes([(major << 5) | 24, value])
    if value < 65536:
        return bytes([(major << 5) | 25]) + value.to_bytes(2, "big")
    return bytes([(major << 5) | 26]) + value.to_bytes(4, "big")


def cbor(value) -> bytes:
    if isinstance(value, bool):
        return bytes([0xF5 if value else 0xF4])
    if isinstance(value, int):
        return _head(0, value) if value >= 0 else _head(1, -1 - value)
    if isinstance(value, bytes):
        return _head(2, len(value)) + value
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return _head(3, len(raw)) + raw
    if isinstance(value, list):
        return _head(4, len(value)) + b"".join(cbor(item) for item in value)
    if isinstance(value, dict):
        body = b"".join(cbor(k) + cbor(v) for k, v in value.items())
        return _head(5, len(value)) + body
    raise TypeError(f"不支持的 CBOR 类型: {type(value)!r}")


def b64u(raw: bytes) -> str:
    return wa.b64url_encode(raw)


# --------------------------------------------------------------------------- 认证器


class SoftAuthenticator:
    """软件认证器：一把私钥 + 一个凭据 ID。"""

    def __init__(self, rp_id: str = RP_ID):
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = b"\x5e" + hashlib.sha256(secrets.token_bytes(16)).digest()[:31]
        self.sign_count = 0
        self.rp_id = rp_id

    def cose_key(self) -> bytes:
        numbers = self.private_key.public_key().public_numbers()
        return cbor({1: 2, 3: wa.ALG_ES256, -1: 1,
                     -2: numbers.x.to_bytes(32, "big"),
                     -3: numbers.y.to_bytes(32, "big")})

    def auth_data(self, *, attested: bool, sign_count: int) -> bytes:
        out = hashlib.sha256(self.rp_id.encode("utf-8")).digest()
        flags = 0x01 | 0x04 | (0x40 if attested else 0x00)
        out += bytes([flags]) + sign_count.to_bytes(4, "big")
        if attested:
            out += b"\x00" * 16 + len(self.credential_id).to_bytes(2, "big") + self.credential_id
            out += self.cose_key()
        return out

    def attestation(self, challenge: str, origin: str = ORIGIN) -> dict:
        auth_data = self.auth_data(attested=True, sign_count=self.sign_count)
        client_data = json.dumps({
            "type": "webauthn.create",
            "challenge": challenge,
            "origin": origin,
            "crossOrigin": False,
        }).encode("utf-8")
        return {
            "client_data_json": b64u(client_data),
            "attestation_object": b64u(cbor({"fmt": "none", "attStmt": {}, "authData": auth_data})),
        }

    def assertion(self, challenge: str, *, sign_count: int | None = None,
                  origin: str = ORIGIN) -> dict:
        count = self.sign_count + 1 if sign_count is None else sign_count
        auth_data = self.auth_data(attested=False, sign_count=count)
        client_data = json.dumps({
            "type": "webauthn.get",
            "challenge": challenge,
            "origin": origin,
            "crossOrigin": False,
        }).encode("utf-8")
        signature = self.private_key.sign(
            auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256())
        )
        self.sign_count = count
        return {
            "credential_id": b64u(self.credential_id),
            "client_data_json": b64u(client_data),
            "authenticator_data": b64u(auth_data),
            "signature": b64u(signature),
        }


# --------------------------------------------------------------------------- 夹具


@pytest.fixture()
def users_file(tmp_path, monkeypatch):
    path = tmp_path / "users.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(auth, "USERS_FILE", path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path)
    monkeypatch.delenv("WEBAUTHN_RP_ID", raising=False)
    monkeypatch.delenv("WEBAUTHN_ORIGIN", raising=False)
    wa.clear_challenges()
    auth.register_user(USER, PASSWORD)
    yield path
    wa.clear_challenges()


@pytest.fixture()
def client(users_file):
    from dependencies import get_current_user
    from routers import webauthn as webauthn_router

    app = FastAPI()
    app.include_router(webauthn_router.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": USER, "uid": "NX_webauthn1234567"}
    return TestClient(app)


@pytest.fixture()
def anonymous_client(users_file):
    from routers import webauthn as webauthn_router

    app = FastAPI()
    app.include_router(webauthn_router.router)
    return TestClient(app)


def _rows(username: str = USER) -> list[WebAuthnCredential]:
    engine = user_store._resolve_engine(auth.USERS_FILE, None)
    with user_store.session_scope(engine) as session:
        return list(session.query(WebAuthnCredential).filter_by(username=username).all())


def _register(client: TestClient, authn: SoftAuthenticator) -> dict:
    options = client.post("/v1/auth/webauthn/register/options").json()
    payload = authn.attestation(options["challenge"])
    response = client.post("/v1/auth/webauthn/register/verify", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _login(anonymous_client: TestClient, authn: SoftAuthenticator, username: str = USER) -> dict:
    options = anonymous_client.post("/v1/auth/webauthn/login/options",
                                    json={"username": username}).json()
    payload = authn.assertion(options["options"]["challenge"])
    return anonymous_client.post("/v1/auth/webauthn/login/verify",
                                 json={"username": username, **payload})


def test_discoverable_login_finds_account_and_issues_ticket(client, anonymous_client):
    """新设备不输用户名：认证器返回 credential_id，后端反查账号并发短时票据。"""
    authn = SoftAuthenticator()
    _register(client, authn)

    options = anonymous_client.post("/v1/auth/webauthn/discover/options").json()
    assert options["options"]["allowCredentials"] == []
    challenge = options["options"]["challenge"]
    payload = authn.assertion(challenge)
    response = anonymous_client.post(
        "/v1/auth/webauthn/discover/verify",
        json={"challenge": challenge, **payload},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["username"] == USER
    assert body["ticket"]
    assert body["has_pin"] is False
    assert body["display_name"] == USER

    replay = anonymous_client.post(
        "/v1/auth/webauthn/discover/verify",
        json={"challenge": challenge, **payload},
    )
    assert replay.status_code == 400


# --------------------------------------------------------------------------- 注册


def test_register_options_requires_login(anonymous_client):
    assert anonymous_client.post("/v1/auth/webauthn/register/options").status_code == 401


def test_register_options_shape(client):
    data = client.post("/v1/auth/webauthn/register/options").json()
    assert data["rp"] == {"id": RP_ID, "name": "智枢"}
    assert data["pubKeyCredParams"] == [{"type": "public-key", "alg": -7}]
    assert data["attestation"] == "none"
    assert "excludeCredentials" not in data  # 第一次注册没有可排除的凭据
    assert len(wa.b64url_decode(data["challenge"])) == 32


def test_register_then_stored(client):
    authn = SoftAuthenticator()
    result = _register(client, authn)
    assert result["credential_id"] == b64u(authn.credential_id)

    rows = _rows()
    assert len(rows) == 1
    assert rows[0].rp_id == RP_ID
    assert rows[0].sign_count == 0
    assert rows[0].x_hex and rows[0].y_hex

    status = client.get("/v1/auth/webauthn/status", params={"username": USER}).json()
    assert status == {"enabled": True, "count": 1}


def test_register_excludes_existing_credentials(client):
    authn = SoftAuthenticator()
    _register(client, authn)
    data = client.post("/v1/auth/webauthn/register/options").json()
    assert data["excludeCredentials"] == [{"type": "public-key", "id": b64u(authn.credential_id)}]


def test_register_rejects_wrong_challenge(client):
    options = client.post("/v1/auth/webauthn/register/options").json()
    payload = SoftAuthenticator().attestation("A" * 43)  # 和 options 里的挑战不一致
    response = client.post("/v1/auth/webauthn/register/verify", json=payload)
    assert response.status_code == 400
    assert "challenge" in response.text


def test_register_challenge_is_single_use(client):
    options = client.post("/v1/auth/webauthn/register/options").json()
    authn = SoftAuthenticator()
    payload = authn.attestation(options["challenge"])
    assert client.post("/v1/auth/webauthn/register/verify", json=payload).status_code == 200
    again = client.post("/v1/auth/webauthn/register/verify", json=payload)
    assert again.status_code == 400
    assert "过期" in again.text or "challenge" in again.text


def test_register_rejects_foreign_rp_id(client):
    options = client.post("/v1/auth/webauthn/register/options").json()
    payload = SoftAuthenticator("evil.example.com").attestation(options["challenge"])
    response = client.post("/v1/auth/webauthn/register/verify", json=payload)
    assert response.status_code == 400
    assert "rpId" in response.text


def test_register_rejects_origin_mismatch(client):
    options = client.post("/v1/auth/webauthn/register/options").json()
    payload = SoftAuthenticator().attestation(options["challenge"], origin="https://evil.example")
    response = client.post("/v1/auth/webauthn/register/verify", json=payload)
    assert response.status_code == 400
    assert "origin" in response.text


def test_register_limits_credentials_per_user(client):
    for _ in range(5):  # 上限 5 个
        _register(client, SoftAuthenticator())
    response = client.post("/v1/auth/webauthn/register/options")
    assert response.status_code == 409


# --------------------------------------------------------------------------- 登录


def test_login_options_hide_unknown_user(anonymous_client):
    data = anonymous_client.post("/v1/auth/webauthn/login/options",
                                 json={"username": "nobody-here"}).json()
    assert data == {"enabled": False}


def test_login_options_list_credentials(client, anonymous_client):
    authn = SoftAuthenticator()
    _register(client, authn)
    data = anonymous_client.post("/v1/auth/webauthn/login/options",
                                 json={"username": USER}).json()
    assert data["enabled"] is True
    assert data["options"]["rpId"] == RP_ID
    assert data["options"]["allowCredentials"][0]["id"] == b64u(authn.credential_id)


def test_login_success_returns_token_and_bumps_counter(client, anonymous_client):
    authn = SoftAuthenticator()
    _register(client, authn)
    response = _login(anonymous_client, authn)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["username"] == USER
    assert auth.verify_token(body["token"])

    row = _rows()[0]
    assert row.sign_count == 1
    assert row.last_used_at


def test_login_rejects_bad_signature(client, anonymous_client):
    authn = SoftAuthenticator()
    _register(client, authn)
    options = anonymous_client.post("/v1/auth/webauthn/login/options",
                                    json={"username": USER}).json()
    payload = SoftAuthenticator().assertion(options["options"]["challenge"])  # 另一把私钥
    payload["credential_id"] = b64u(authn.credential_id)
    response = anonymous_client.post("/v1/auth/webauthn/login/verify",
                                     json={"username": USER, **payload})
    assert response.status_code == 400
    assert "签名" in response.text


def test_login_rejects_replayed_challenge(client, anonymous_client):
    authn = SoftAuthenticator()
    _register(client, authn)
    options = anonymous_client.post("/v1/auth/webauthn/login/options",
                                    json={"username": USER}).json()
    payload = authn.assertion(options["options"]["challenge"])
    first = anonymous_client.post("/v1/auth/webauthn/login/verify", json={"username": USER, **payload})
    assert first.status_code == 200
    replay = anonymous_client.post("/v1/auth/webauthn/login/verify", json={"username": USER, **payload})
    assert replay.status_code == 400


def test_login_rejects_sign_count_rollback(client, anonymous_client):
    authn = SoftAuthenticator()
    _register(client, authn)
    # 先正常登录一次，库里 sign_count = 1
    assert _login(anonymous_client, authn).status_code == 200
    options = anonymous_client.post("/v1/auth/webauthn/login/options",
                                    json={"username": USER}).json()
    payload = authn.assertion(options["options"]["challenge"], sign_count=1)  # 没有前进
    response = anonymous_client.post("/v1/auth/webauthn/login/verify",
                                     json={"username": USER, **payload})
    assert response.status_code == 400
    assert "计数器" in response.text


def test_login_rejects_unknown_credential(anonymous_client):
    response = anonymous_client.post("/v1/auth/webauthn/login/verify", json={
        "username": USER, "credential_id": "bm90LWEtY3JlZGVudGlhbC1pZA",
        "client_data_json": "eyJ0eXBlIjoid2ViYXV0aG4uZ2V0In0",
        "authenticator_data": "A" * 40, "signature": "A" * 40})
    assert response.status_code == 400
    assert "凭据不存在" in response.text


# --------------------------------------------------------------------------- 管理


def test_list_and_delete_credentials(client):
    authn = SoftAuthenticator()
    result = _register(client, authn)
    listing = client.get("/v1/auth/webauthn/credentials").json()
    assert [item["credential_id"] for item in listing["items"]] == [result["credential_id"]]

    assert client.delete(f"/v1/auth/webauthn/credentials/{result['credential_id']}").status_code == 200
    assert client.get("/v1/auth/webauthn/credentials").json()["items"] == []


def test_delete_other_users_credential_is_404(client):
    other = SoftAuthenticator()
    _register(client, other)
    # 换一个账号去删
    from routers import webauthn as webauthn_router

    app = FastAPI()
    app.include_router(webauthn_router.router)
    from dependencies import get_current_user

    app.dependency_overrides[get_current_user] = lambda: {"username": "someone-else", "uid": "NX_other0000000000"}
    other_client = TestClient(app)
    response = other_client.delete(f"/v1/auth/webauthn/credentials/{b64u(other.credential_id)}")
    assert response.status_code == 404


def test_webauthn_endpoints_not_in_openapi():
    from routers import webauthn as webauthn_router

    for route in webauthn_router.router.routes:
        assert route.include_in_schema is False
