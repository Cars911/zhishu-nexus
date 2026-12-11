"""改密码接口的回归网：改完旧 token 必须立刻失效，改失败一律不能动纪元。

背景：`credential_epoch` 与 `rotate_credential_epoch()` 早就写好了，但全仓没有
任何改密码入口 —— 密码泄漏后用户无法自救。这里锁死三条语义：
1. 改成功 → 旧 token 401「凭证已变更」，新密码可登录、旧密码不可；
2. 改失败（旧密码错 / 新密码弱 / 与旧密码相同）→ 纪元不变，旧 token 继续可用；
3. 没有令牌 → 401，且不接受 body 里传别人的用户名。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient

import auth
import api_gateway
from services import security_audit

OLD = "StrongPass123"
NEW = "AnotherPass456"


@pytest.fixture
def users_file(tmp_path, monkeypatch):
    """把用户库与审计日志都指向临时位置，绝不碰真实的 data/。"""
    path = tmp_path / "users.json"
    monkeypatch.setattr(auth, "USERS_FILE", path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path)
    monkeypatch.setattr(security_audit, "record_event", lambda *a, **k: None)
    # 改密码会 revoke 用户名与 uid，blocklist 是进程级单例：不清会让后一个用例
    # 拿到「上一个 alice 已被撤销」的 401，是测试间污染而不是产品 bug。
    from services.security_advanced import default_blocklist

    default_blocklist().clear()
    return path


@pytest.fixture
def client():
    return TestClient(api_gateway.app)


def _register(username="alice", password=OLD):
    result = auth.register_user(username, password)
    assert result["ok"] is True, result
    return result


def _auth_header(token):
    return {"Authorization": f"Bearer {token}"}


def _probe(client, token):
    """用带 token 的只读接口探活，返回状态码。"""
    return client.get("/v1/memory", headers=_auth_header(token)).status_code


def test_change_password_rotates_epoch_and_kills_old_token(users_file, client):
    _register()
    old_token = auth.create_token("alice")
    assert _probe(client, old_token) == 200

    resp = client.post(
        "/v1/auth/password",
        json={"old_password": OLD, "new_password": NEW},
        headers=_auth_header(old_token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["relogin_required"] is True

    # 旧 token 立刻失效。两条防线任意一条先生效都可以：当前进程内是 blocklist
    # （「认证令牌已注销或失效」），跨进程/重启后靠 cv 纪元（「凭证已变更」）。
    resp = client.get("/v1/memory", headers=_auth_header(old_token))
    assert resp.status_code == 401
    assert resp.json()["detail"] in {"凭证已变更，请重新登录", "认证令牌已注销或失效"}

    # 新签发的 token 正常
    assert _probe(client, auth.create_token("alice")) == 200

    # 密码真的换了
    assert auth.login_user("alice", NEW)["ok"] is True
    assert auth.login_user("alice", OLD)["ok"] is False


def test_wrong_old_password_keeps_epoch(users_file, client):
    _register()
    token = auth.create_token("alice")
    epoch_before = auth._load_users()["alice"].get("credential_epoch", "")

    resp = client.post(
        "/v1/auth/password",
        json={"old_password": "NotMyPassword999", "new_password": NEW},
        headers=_auth_header(token),
    )
    assert resp.status_code == 400
    assert "原密码不正确" in resp.json()["detail"]

    # 纪元没动，旧 token 还能用，密码也没变
    assert auth._load_users()["alice"].get("credential_epoch", "") == epoch_before
    assert _probe(client, token) == 200
    assert auth.login_user("alice", OLD)["ok"] is True


def test_weak_new_password_rejected(users_file, client):
    _register()
    token = auth.create_token("alice")
    resp = client.post(
        "/v1/auth/password",
        json={"old_password": OLD, "new_password": "short1"},
        headers=_auth_header(token),
    )
    assert resp.status_code == 400
    assert "10 位" in resp.json()["detail"]
    assert _probe(client, token) == 200
    assert auth.login_user("alice", OLD)["ok"] is True


def test_same_password_rejected(users_file, client):
    _register()
    token = auth.create_token("alice")
    resp = client.post(
        "/v1/auth/password",
        json={"old_password": OLD, "new_password": OLD},
        headers=_auth_header(token),
    )
    assert resp.status_code == 400
    assert "不能与原密码相同" in resp.json()["detail"]
    assert _probe(client, token) == 200


def test_requires_token(users_file, client):
    _register()
    resp = client.post(
        "/v1/auth/password", json={"old_password": OLD, "new_password": NEW}
    )
    assert resp.status_code == 401


def test_body_cannot_target_another_user(users_file, client):
    """body 里塞 username 无效：身份只认令牌，alice 改不了 bob。"""
    _register("alice")
    _register("bob")
    token = auth.create_token("alice")
    resp = client.post(
        "/v1/auth/password",
        json={"old_password": OLD, "new_password": NEW, "username": "bob"},
        headers=_auth_header(token),
    )
    assert resp.status_code == 200
    # bob 的密码没被改，纪元也没动
    assert auth.login_user("bob", OLD)["ok"] is True
    assert not auth._load_users()["bob"].get("credential_epoch")
