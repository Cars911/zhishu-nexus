"""二级密码（PIN）的单元测试 + 路由测试。

要点：
* 弱口令 / 顺子必须拒绝；
* 连续失败 5 次锁定，锁定期内正确的 PIN 也不能用；
* PIN 只认登记过的那台设备；
* 路由层：设置/关闭要登录 + 主密码，解锁能换到可用的 JWT。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import auth  # noqa: E402
import user_store  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from services import pin_auth  # noqa: E402

USER = "pin-tester"
PASSWORD = "PinTest12345"
DEVICE = "device-abcdefgh"


@pytest.fixture()
def users_file(tmp_path, monkeypatch):
    path = tmp_path / "users.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(auth, "USERS_FILE", path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path)
    auth.register_user(USER, PASSWORD)
    yield path


@pytest.fixture()
def client(users_file, monkeypatch):
    from dependencies import get_current_user
    from routers import pin as pin_router

    app = FastAPI()
    app.include_router(pin_router.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": USER, "uid": "NX_abcdefgh12345678"}
    return TestClient(app)


# ---------------------------- 校验与哈希 ----------------------------


def test_validate_pin_accepts_normal_pin():
    assert pin_auth.validate_pin("258013") == "258013"
    assert pin_auth.validate_pin(" 258013 ") == "258013"


@pytest.mark.parametrize("bad", ["12345", "1234567", "abcdef", "12 34 56", ""])
def test_validate_pin_rejects_bad_format(bad):
    with pytest.raises(pin_auth.PinError):
        pin_auth.validate_pin(bad)


@pytest.mark.parametrize("weak", ["123456", "000000", "111111", "654321"])
def test_validate_pin_rejects_weak_pins(weak):
    with pytest.raises(pin_auth.PinError):
        pin_auth.validate_pin(weak)


@pytest.mark.parametrize("seq", ["234567", "987654"])
def test_validate_pin_rejects_sequences(seq):
    with pytest.raises(pin_auth.PinError):
        pin_auth.validate_pin(seq)


def test_hash_is_salted_and_comparable():
    salt = "a" * 32
    hashed = pin_auth._hash_pin("258013", salt)
    assert hashed.startswith("pbkdf2_sha256$")
    assert pin_auth._check_hash("258013", hashed, salt)
    assert not pin_auth._check_hash("258014", hashed, salt)
    assert pin_auth._hash_pin("258013", "b" * 32) != hashed


# ---------------------------- 存取 ----------------------------


def test_set_and_status_and_clear(users_file):
    info = pin_auth.set_pin(USER, "258013", DEVICE)
    assert info["enabled"] is True

    status = pin_auth.pin_status(USER, DEVICE)
    assert status["enabled"] and status["device_match"] and status["locked_until"] == 0.0

    assert pin_auth.pin_status(USER, "device-other")["device_match"] is False
    assert pin_auth.verify_pin(USER, "258013", DEVICE) is True

    assert pin_auth.clear_pin(USER) is True
    assert pin_auth.pin_status(USER, DEVICE)["enabled"] is False
    assert pin_auth.clear_pin(USER) is False


def test_set_pin_requires_long_device_id(users_file):
    with pytest.raises(pin_auth.PinError):
        pin_auth.set_pin(USER, "258013", "short")


def test_verify_rejects_other_device(users_file):
    pin_auth.set_pin(USER, "258013", DEVICE)
    with pytest.raises(pin_auth.PinError):
        pin_auth.verify_pin(USER, "258013", "device-xxxxxxxx")


def test_verify_with_biometric_ticket_binds_new_device(users_file):
    """指纹/面容已证明本人后，PIN 可作为第二因子并把这台新设备登记下来。"""
    pin_auth.set_pin(USER, "258013", DEVICE)
    new_device = "device-new-abcdef"
    assert pin_auth.verify_pin(
        USER, "258013", new_device,
        allow_device_mismatch=True, bind_device=True,
    ) is True
    status = pin_auth.pin_status(USER, new_device)
    assert status["enabled"] is True
    assert status["device_match"] is True


def test_verify_unknown_user_reports_not_configured(users_file):
    with pytest.raises(pin_auth.PinError):
        pin_auth.verify_pin("nobody", "258013", DEVICE)


# ---------------------------- 失败锁定 ----------------------------


def test_five_failures_lock_the_pin(users_file):
    pin_auth.set_pin(USER, "258013", DEVICE)
    for _ in range(pin_auth.MAX_FAILURES - 1):
        with pytest.raises(pin_auth.PinError):
            pin_auth.verify_pin(USER, "999999", DEVICE)
    with pytest.raises(pin_auth.PinLocked):
        pin_auth.verify_pin(USER, "999999", DEVICE)  # 第 5 次：直接锁

    status = pin_auth.pin_status(USER, DEVICE)
    assert status["locked_until"] > time.time()

    # 锁定期内即使 PIN 正确也拒绝
    with pytest.raises(pin_auth.PinLocked):
        pin_auth.verify_pin(USER, "258013", DEVICE)


def test_success_resets_failure_counter(users_file):
    pin_auth.set_pin(USER, "258013", DEVICE)
    for _ in range(pin_auth.MAX_FAILURES - 1):
        with pytest.raises(pin_auth.PinError):
            pin_auth.verify_pin(USER, "999999", DEVICE)
    assert pin_auth.verify_pin(USER, "258013", DEVICE) is True
    # 计数已清零：再错 4 次也不会锁
    for _ in range(pin_auth.MAX_FAILURES - 1):
        with pytest.raises(pin_auth.PinError):
            pin_auth.verify_pin(USER, "999999", DEVICE)
    assert pin_auth.pin_status(USER, DEVICE)["locked_until"] == 0.0


# ---------------------------- 路由 ----------------------------


def test_status_endpoint_does_not_leak(client):
    resp = client.get(f"/v1/auth/pin/status?username={USER}&device_id={DEVICE}")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"enabled": False, "usable": False, "locked_until": 0.0}


def test_set_requires_password(client):
    resp = client.post("/v1/auth/pin", json={"password": "wrong", "pin": "258013", "device_id": DEVICE})
    assert resp.status_code == 400
    assert "主密码" in resp.json()["detail"]


def test_set_then_verify_flow(client):
    resp = client.post("/v1/auth/pin", json={"password": PASSWORD, "pin": "258013", "device_id": DEVICE})
    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is True

    status = client.get(f"/v1/auth/pin/status?username={USER}&device_id={DEVICE}").json()
    assert status["enabled"] and status["usable"]

    bad = client.post("/v1/auth/pin/verify", json={"username": USER, "pin": "999999", "device_id": DEVICE})
    assert bad.status_code == 400
    # 统一文案，不区分「用户不存在 / PIN 错误」
    assert bad.json()["detail"] == "PIN 不正确"

    ok = client.post("/v1/auth/pin/verify", json={"username": USER, "pin": "258013", "device_id": DEVICE})
    assert ok.status_code == 200, ok.text
    token = ok.json()["token"]
    assert auth.verify_token(token)["username"] == USER


def test_verify_locked_returns_429(client):
    client.post("/v1/auth/pin", json={"password": PASSWORD, "pin": "258013", "device_id": DEVICE})
    for _ in range(pin_auth.MAX_FAILURES):
        client.post("/v1/auth/pin/verify", json={"username": USER, "pin": "999999", "device_id": DEVICE})
    resp = client.post("/v1/auth/pin/verify", json={"username": USER, "pin": "258013", "device_id": DEVICE})
    assert resp.status_code == 429


def test_delete_requires_password_and_disables(client):
    client.post("/v1/auth/pin", json={"password": PASSWORD, "pin": "258013", "device_id": DEVICE})
    bad = client.request("DELETE", "/v1/auth/pin", json={"password": "nope"})
    assert bad.status_code == 400
    good = client.request("DELETE", "/v1/auth/pin", json={"password": PASSWORD})
    assert good.status_code == 200
    assert client.get(f"/v1/auth/pin/status?username={USER}&device_id={DEVICE}").json()["enabled"] is False


def test_pin_routes_stay_out_of_openapi():
    import api_gateway

    spec = api_gateway.app.openapi()
    assert "/v1/auth/pin" not in spec["paths"]
    assert "/v1/auth/pin/verify" not in spec["paths"]
