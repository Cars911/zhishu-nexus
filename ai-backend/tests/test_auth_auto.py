"""自动生成的单元测试：auth.py

仅做单元测试，不修改任何业务代码。
将 USERS_FILE 重定向到临时文件，避免污染真实用户库。
人机验证已收敛到 slide_captcha，本文件校验 auth 模块不再保留 Turnstile 残留。
"""
import os
import sys
import json
from pathlib import Path

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import auth


@pytest.fixture
def tmp_users(tmp_path, monkeypatch):
    users_file = tmp_path / "users.json"
    monkeypatch.setattr(auth, "USERS_FILE", users_file)
    return users_file


# ---------------- 密码哈希 ----------------
def test_hash_and_verify_password():
    stored = auth.hash_password("SuperSecret1")
    assert auth.verify_password("SuperSecret1", stored) is True
    assert auth.verify_password("WrongPassword1", stored) is False


def test_verify_password_malformed_returns_false():
    assert auth.verify_password("x", "not-a-valid-hash") is False
    assert auth.verify_password("x", "") is False


# ---------------- base64 工具 ----------------
def test_b64_roundtrip():
    data = b"hello world \xff\xfe"
    enc = auth._b64encode(data)
    assert auth._b64decode(enc) == data


# ---------------- JWT ----------------
def test_create_and_verify_token():
    token = auth.create_token("alice")
    payload = auth.verify_token(token)
    assert payload is not None
    assert payload["username"] == "alice"
    assert payload["exp"] > payload["iat"]


def test_verify_token_tampered():
    token = auth.create_token("alice")
    header, payload, sig = token.split(".")
    bad = f"{header}.{payload}.deadbeef"
    assert auth.verify_token(bad) is None


def test_verify_token_expired(monkeypatch):
    monkeypatch.setattr(auth, "JWT_EXPIRE_HOURS", -1)
    token = auth.create_token("alice")
    assert auth.verify_token(token) is None


# ---------------- 原子写 JSON ----------------
def test_atomic_write_json(tmp_path):
    target = tmp_path / "x.json"
    auth._atomic_write_json(target, {"k": 1})
    assert json.loads(target.read_text(encoding="utf-8")) == {"k": 1}
    # 不应残留 .tmp 文件
    assert not list(tmp_path.glob("*.tmp"))


# ---------------- 注册 ----------------
def test_register_user_success(tmp_users):
    res = auth.register_user("bob", "Password123", "bob@x.com")
    assert res["ok"] is True
    assert auth.get_user("bob") is not None
    assert auth.is_admin("bob") is False


def test_register_user_duplicate(tmp_users):
    auth.register_user("bob", "Password123")
    res = auth.register_user("bob", "Password123")
    assert res["ok"] is False
    assert "已被注册" in res["message"]


def test_register_user_invalid_username(tmp_users):
    res = auth.register_user("ab", "Password123")
    assert res["ok"] is False


def test_register_user_weak_password(tmp_users):
    res = auth.register_user("carol", "short1")
    assert res["ok"] is False
    # 长度足够、含字母，但缺少数字 → 应被拒绝
    res2 = auth.register_user("carol", "alllettersno")
    assert res2["ok"] is False


# ---------------- 管理员 ----------------
def test_create_admin_user_and_login(tmp_users):
    res = auth.create_admin_user("admin1", "AdminPass1234")
    assert res["ok"] is True
    assert auth.is_admin("admin1") is True

    # 正确验证码登录
    ok = auth.login_user("admin1", "AdminPass1234", admin_code="1234567890123456")
    assert ok["ok"] is True
    assert "token" in ok

    # 错误验证码
    bad = auth.login_user("admin1", "AdminPass1234", admin_code="0000000000000000")
    assert bad["ok"] is False
    assert "验证码" in bad["message"]


def test_create_admin_user_weak_password(tmp_users):
    res = auth.create_admin_user("admin2", "short1")
    assert res["ok"] is False


def test_login_admin_without_code_configured(tmp_users, monkeypatch):
    auth.create_admin_user("admin3", "AdminPass1234")
    monkeypatch.setattr(auth, "ADMIN_VERIFICATION_CODE", "")
    res = auth.login_user("admin3", "AdminPass1234", admin_code="")
    assert res["ok"] is False
    assert "未配置" in res["message"]


# ---------------- 普通登录 ----------------
def test_login_user_wrong_password(tmp_users):
    auth.register_user("dave", "Password123")
    res = auth.login_user("dave", "WrongPass123")
    assert res["ok"] is False


def test_login_user_unknown(tmp_users):
    res = auth.login_user("ghost", "Password123")
    assert res["ok"] is False


# ---------------- 验证码收敛（无 Turnstile 残留 + slide_token 失败关闭） ----------------
def test_auth_has_no_turnstile_residue():
    assert not hasattr(auth, "verify_turnstile")
    assert not hasattr(auth, "TURNSTILE_SITE_KEY")
    assert not hasattr(auth, "TURNSTILE_SECRET_KEY")
    assert not hasattr(auth, "requests")


def test_verify_slide_token_empty_token_fails_closed():
    from slide_captcha import verify_slide_token

    assert verify_slide_token("", "1.2.3.4") is False


def test_verify_slide_token_malformed_token_fails_closed():
    from slide_captcha import verify_slide_token

    assert verify_slide_token("not-a-valid-token", "1.2.3.4") is False


def test_verify_slide_token_tampered_signature_fails_closed():
    from uuid import uuid4

    import base64
    import hashlib
    import hmac
    import time

    from slide_captcha import SLIDE_SECRET, verify_slide_token

    payload_b64 = base64.urlsafe_b64encode(
        json.dumps(
            {"cid": "abc", "ip": "", "exp": int(time.time()) + 300, "r": uuid4().hex[:16]},
            separators=(",", ":"),
        ).encode("utf-8")
    ).decode("ascii").rstrip("=")
    sig = hmac.new(SLIDE_SECRET.encode(), payload_b64.encode(), hashlib.sha256).hexdigest()
    assert verify_slide_token(f"{payload_b64}.{sig}", "1.2.3.4") is True
    assert verify_slide_token(f"{payload_b64}.deadbeef", "1.2.3.4") is False
