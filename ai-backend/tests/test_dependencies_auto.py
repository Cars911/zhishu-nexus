# ============================================================
#  tests/test_dependencies_auto.py — 自动生成的 dependencies.py 单元测试
#  仅覆盖，绝不修改业务代码。
# ============================================================
import sys
import asyncio
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import dependencies
from fastapi import HTTPException


class _FakeRequest:
    def __init__(self, host, headers=None):
        self.client = types.SimpleNamespace(host=host) if host else None
        self.headers = headers or {}


# ----------------------------- _client_ip -----------------------------

def test_client_ip_remote_direct(monkeypatch):
    # 直连对端不在可信列表：无论伪造什么转发头，都强制用 TCP 对端 IP
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    req = _FakeRequest("203.0.113.7")
    assert dependencies._client_ip(req) == "203.0.113.7"
    forged = _FakeRequest(
        "203.0.113.7",
        {"x-forwarded-for": "198.51.100.1", "cf-connecting-ip": "198.51.100.2"},
    )
    assert dependencies._client_ip(forged) == "203.0.113.7"


def test_client_ip_localhost_with_cf_header(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    req = _FakeRequest("127.0.0.1", {"cf-connecting-ip": "198.51.100.9"})
    assert dependencies._client_ip(req) == "198.51.100.9"
    # 头里是脏值 → 回退 TCP 对端，绝不让脏值成为独立限流桶
    bad = _FakeRequest("127.0.0.1", {"cf-connecting-ip": "not-an-ip"})
    assert dependencies._client_ip(bad) == "127.0.0.1"


def test_client_ip_localhost_with_x_forwarded_for(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    # 单跳：直接采用
    req = _FakeRequest("::1", {"x-forwarded-for": "192.0.2.1"})
    assert dependencies._client_ip(req) == "192.0.2.1"
    # 多跳：从右往左跳过可信代理，取最右的非可信跳。
    # 客户端伪造的最左跳必须被忽略，否则可绕过限流。
    forged = _FakeRequest("::1", {"x-forwarded-for": "198.51.100.66, 192.0.2.1, 10.0.0.1"})
    assert dependencies._client_ip(forged) == "10.0.0.1"
    # 可信代理链：末尾是可信跳，应继续往左取到真实客户端
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1,10.0.0.0/8")
    chained = _FakeRequest(
        "127.0.0.1", {"x-forwarded-for": "198.51.100.66, 203.0.113.9, 10.0.0.1"}
    )
    assert dependencies._client_ip(chained) == "203.0.113.9"


def test_client_ip_localhost_no_forwarded(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    assert dependencies._client_ip(_FakeRequest("127.0.0.1", {})) == "127.0.0.1"


def test_client_ip_no_client(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    # 对端缺失：忽略所有转发头，返回 unknown
    req = _FakeRequest(None, {"x-forwarded-for": "8.8.8.8", "cf-connecting-ip": "8.8.4.4"})
    assert dependencies._client_ip(req) == "unknown"


def test_client_ip_rejects_malformed_forwarded_header(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    # 链中任一跳脏 → 整条不信任，回退 TCP 对端
    req = _FakeRequest("127.0.0.1", {"x-forwarded-for": "not-an-ip, 10.0.0.1"})
    assert dependencies._client_ip(req) == "127.0.0.1"
    partial = _FakeRequest("127.0.0.1", {"x-forwarded-for": "8.8.8.8, "})
    assert dependencies._client_ip(partial) == "127.0.0.1"


def test_client_ip_strips_port_from_forwarded_header(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    req = _FakeRequest("::1", {"cf-connecting-ip": "198.51.100.9:443"})
    assert dependencies._client_ip(req) == "198.51.100.9"


def test_client_ip_accepts_bracketed_ipv6_with_port(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)
    req = _FakeRequest("127.0.0.1", {"x-forwarded-for": "[2001:db8::1]:8080"})
    assert dependencies._client_ip(req) == "2001:db8::1"
    # 可信列表支持 CIDR；列表之外的反代不得让转发头生效
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "10.0.0.0/8")
    outsider = _FakeRequest("127.0.0.1", {"x-forwarded-for": "8.8.8.8"})
    assert dependencies._client_ip(outsider) == "127.0.0.1"


# ----------------------------- get_current_user -----------------------------

def test_get_current_user_missing_header():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(dependencies.get_current_user(None))
    assert exc.value.status_code == 401


def test_get_current_user_bad_format():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(dependencies.get_current_user("Token abc"))
    assert exc.value.status_code == 401


def test_get_current_user_invalid_token(monkeypatch):
    monkeypatch.setattr(dependencies, "verify_token", lambda t: None)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(dependencies.get_current_user("Bearer bad"))
    assert exc.value.status_code == 401


def test_get_current_user_user_missing(monkeypatch):
    monkeypatch.setattr(dependencies, "verify_token", lambda t: {"username": "ghost"})
    monkeypatch.setattr(dependencies, "get_user", lambda u: None)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(dependencies.get_current_user("Bearer tok"))
    assert exc.value.status_code == 401


def test_get_current_user_valid(monkeypatch):
    monkeypatch.setattr(dependencies, "verify_token", lambda t: {"username": "alice"})
    monkeypatch.setattr(dependencies, "get_user", lambda u: {"role": "user", "name": "Alice"})
    user = asyncio.run(dependencies.get_current_user("Bearer tok"))
    assert user["username"] == "alice"
    assert user["role"] == "user"
    assert user["name"] == "Alice"


# ----------------------------- require_admin -----------------------------

def test_require_admin_not_admin(monkeypatch):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(dependencies.require_admin({"username": "u", "role": "user"}))
    assert exc.value.status_code == 403


def test_require_admin_is_admin(monkeypatch):
    result = asyncio.run(dependencies.require_admin({"username": "a", "role": "admin"}))
    assert result["role"] == "admin"
