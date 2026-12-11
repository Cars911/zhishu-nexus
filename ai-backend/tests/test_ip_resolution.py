"""客户端 IP 解析（middleware/rate_limiter.py）的防伪造测试。

IP 限流的强度完全取决于这个函数：一旦 ``X-Forwarded-For`` 能被伪造，
攻击者换个头就能绕开所有按 IP 的限流。这里把信任边界钉死：

- 直连方不可信 → 无论带什么转发头，一律用 TCP 对端地址；
- 直连方可信（默认 127.0.0.1）→ 才采信 ``cf-connecting-ip`` / ``X-Forwarded-For``；
- XFF 链从右往左取第一个「非可信」跳，链里出现非法 token 直接退回直连地址。
"""
from __future__ import annotations

import pytest
from starlette.requests import Request

from middleware.rate_limiter import _parse_ip_hop, default_ip_resolver


def _request(client_host: str, headers: dict | None = None) -> Request:
    raw_headers = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/v1/chat",
            "headers": raw_headers,
            "client": (client_host, 50000),
            "server": ("127.0.0.1", 8000),
            "scheme": "http",
            "query_string": b"",
        }
    )


def test_untrusted_peer_cannot_spoof_x_forwarded_for():
    req = _request("203.0.113.9", {"X-Forwarded-For": "1.1.1.1"})
    assert default_ip_resolver(req) == "203.0.113.9"


def test_untrusted_peer_cannot_spoof_cf_connecting_ip():
    req = _request("203.0.113.9", {"CF-Connecting-IP": "1.1.1.1"})
    assert default_ip_resolver(req) == "203.0.113.9"


def test_trusted_peer_uses_cf_connecting_ip():
    req = _request("127.0.0.1", {"CF-Connecting-IP": "198.51.100.7"})
    assert default_ip_resolver(req) == "198.51.100.7"


def test_trusted_peer_cf_header_list_takes_first_hop():
    req = _request("127.0.0.1", {"CF-Connecting-IP": "198.51.100.7, 10.0.0.1"})
    assert default_ip_resolver(req) == "198.51.100.7"


def test_trusted_peer_xff_takes_rightmost_untrusted_hop():
    # 最右是可信代理，往左第一个不可信跳才是真实客户端
    req = _request("127.0.0.1", {"X-Forwarded-For": "198.51.100.7, 127.0.0.1"})
    assert default_ip_resolver(req) == "198.51.100.7"


def test_trusted_peer_xff_all_trusted_falls_back_to_first():
    req = _request("127.0.0.1", {"X-Forwarded-For": "127.0.0.1, ::1"})
    assert default_ip_resolver(req) == "127.0.0.1"


def test_trusted_peer_malformed_xff_falls_back_to_direct():
    req = _request("127.0.0.1", {"X-Forwarded-For": "not-an-ip, 198.51.100.7"})
    assert default_ip_resolver(req) == "127.0.0.1"


def test_trusted_peer_without_forwarding_headers_returns_direct():
    assert default_ip_resolver(_request("127.0.0.1")) == "127.0.0.1"


def test_ipv6_direct_client_is_preserved():
    assert default_ip_resolver(_request("::1")) == "::1"


def test_non_ip_client_host_is_returned_verbatim():
    assert default_ip_resolver(_request("unix-socket")) == "unix-socket"


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("198.51.100.7:12345", "198.51.100.7"),
        ("[2001:db8::1]:443", "2001:db8::1"),
        ("2001:db8::1", "2001:db8::1"),
        ("", None),
        ("garbage", None),
    ],
)
def test_parse_ip_hop(token, expected):
    parsed = _parse_ip_hop(token)
    assert (str(parsed) if parsed is not None else None) == expected


def test_trusted_proxy_env_makes_extra_peer_trusted(monkeypatch):
    """TRUSTED_PROXY_IPS 里加进来的对端也应被信任（缓存键按环境变量隔离）。"""
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "10.0.0.1")
    req = _request("10.0.0.1", {"X-Forwarded-For": "198.51.100.9"})
    assert default_ip_resolver(req) == "198.51.100.9"
