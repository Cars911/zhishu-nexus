# ============================================================
#  tests/test_rate_limiter.py — 双重限流中间件单元测试
# ============================================================
"""隔离测试：自建 FastAPI app + TestClient，绝不触碰 api_gateway 主应用。

覆盖：
* QuotaService：滑动窗口边界（含与固定窗口的区分）、假时钟跨天归零、并发原子性；
* DualRateLimitMiddleware：静态请求只做 IP 限流、LLM 路由叠加 Token 配额、
  429 响应体与 Retry-After、响应头 / JSON 响应体两种计费通道、SSE 不被消费、
  IP / uid 隔离、匿名桶、豁免路径、并发触发 429、XFF 防伪造。

运行::

    cd ai-backend && python -m pytest -q tests/test_rate_limiter.py
"""
from __future__ import annotations

import sys
import time
import warnings
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from starlette.requests import Request

from middleware import rate_limiter as rl
from middleware.rate_limiter import (
    DualRateLimitMiddleware,
    default_ip_resolver,
    default_uid_resolver,
)
from services.quota_service import InMemoryBackend, QuotaService

warnings.filterwarnings("ignore", category=DeprecationWarning)
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

T0 = 1_700_000_000.0  # 固定假时钟起点，避免依赖真实时间 / 时区边界


class FakeClock:
    def __init__(self, value: float = T0):
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


# ============================================================
#  一、QuotaService 单元测试
# ============================================================
def test_sliding_window_boundary_and_retry_after():
    clock = FakeClock()
    q = QuotaService(ip_limit=3, ip_window=60.0, clock=clock)

    assert [q.hit_ip("1.1.1.1").allowed for _ in range(3)] == [True, True, True]
    blocked = q.hit_ip("1.1.1.1")
    assert blocked.allowed is False
    assert blocked.remaining == 0
    assert 0 < blocked.retry_after <= 60

    # 窗口整体滚出后恢复放行（不是靠「整点清零」）
    clock.advance(61)
    assert q.hit_ip("1.1.1.1").allowed is True


def test_sliding_window_differs_from_fixed_window():
    """t=0/30/59 打满 3 次；t=60 只释放 1 个槽，t=61 立刻再次拒绝。

    固定窗口（每分钟清零）在 t=60 会重置为 0，t=61 应仍可放行 2 次；
    滑动窗口只滚出最老的一次，因此 t=61 必须拒绝。
    """
    clock = FakeClock()
    q = QuotaService(ip_limit=3, ip_window=60.0, clock=clock)

    assert q.hit_ip("2.2.2.2").allowed is True  # t = T0
    clock.advance(30)
    assert q.hit_ip("2.2.2.2").allowed is True  # t = T0+30
    clock.advance(29)
    assert q.hit_ip("2.2.2.2").allowed is True  # t = T0+59，窗口已满

    clock.advance(1)  # t = T0+60，最老一条 (T0) 恰好过期
    allowed_at_60 = q.hit_ip("2.2.2.2")
    assert allowed_at_60.allowed is True
    assert allowed_at_60.count == 3

    clock.advance(1)  # t = T0+61
    assert q.hit_ip("2.2.2.2").allowed is False


def test_ip_isolation_in_service():
    q = QuotaService(ip_limit=1, clock=FakeClock())
    assert q.hit_ip("3.3.3.3").allowed is True
    assert q.hit_ip("3.3.3.3").allowed is False
    assert q.hit_ip("4.4.4.4").allowed is True  # 另一个 IP 独立计数


def test_daily_token_quota_rollover_with_fake_clock():
    clock = FakeClock()
    q = QuotaService(
        daily_token_limit=100, clock=clock, utc_day=True
    )  # UTC 换日，期望值可精确计算
    q.record_token_usage("NX_alice", 100)
    before = q.check_token_quota("NX_alice")
    assert before.allowed is False

    next_utc_midnight = (int(T0) // 86400 + 1) * 86400
    clock.value = float(next_utc_midnight + 1)

    status = q.check_token_quota("NX_alice")
    assert status.allowed is True
    assert status.used == 0
    assert status.remaining == 100
    assert status.day != before.day


def test_pending_estimate_blocks_before_settlement():
    q = QuotaService(daily_token_limit=100, clock=FakeClock())
    q.record_token_usage("NX_bob", 90)
    assert q.check_token_quota("NX_bob").allowed is True
    assert q.check_token_quota("NX_bob", pending=10).allowed is False
    assert q.check_token_quota("NX_bob", pending=9).allowed is True


def test_record_token_usage_ignores_invalid_values():
    q = QuotaService(daily_token_limit=100, clock=FakeClock())
    assert q.record_token_usage("NX_c", 0) == 0
    assert q.record_token_usage("NX_c", -5) == 0
    assert q.record_token_usage("NX_c", "not-a-number") == 0  # type: ignore[arg-type]
    assert q.record_token_usage("NX_c", 7) == 7
    assert q.get_token_usage("NX_c") == 7


def test_reset_clears_ip_and_token_state():
    q = QuotaService(ip_limit=1, daily_token_limit=100, clock=FakeClock())
    q.hit_ip("5.5.5.5")
    q.record_token_usage("NX_d", 50)
    q.reset()
    assert q.hit_ip("5.5.5.5").allowed is True
    assert q.get_token_usage("NX_d") == 0


def test_invalid_config_rejected():
    with pytest.raises(ValueError):
        QuotaService(ip_limit=0)
    with pytest.raises(ValueError):
        QuotaService(ip_window=0)
    with pytest.raises(ValueError):
        QuotaService(daily_token_limit=0)


def test_concurrent_hits_are_atomic():
    """200 个线程同时抢 50 个槽位，必须精确放行 50 次，不能超发。"""
    q = QuotaService(ip_limit=50, clock=FakeClock())
    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(lambda _: q.hit_ip("6.6.6.6").allowed, range(200)))
    assert sum(results) == 50


def test_concurrent_token_increments_are_exact():
    q = QuotaService(daily_token_limit=10**9, clock=FakeClock())
    with ThreadPoolExecutor(max_workers=32) as pool:
        list(pool.map(lambda _: q.record_token_usage("NX_e", 1), range(300)))
    assert q.get_token_usage("NX_e") == 300


def test_backend_is_pluggable_and_defaults_to_memory():
    q = QuotaService(clock=FakeClock())
    assert isinstance(q.backend, InMemoryBackend)
    assert q.backend_name == "InMemoryBackend"
    custom = InMemoryBackend(clock=FakeClock())
    assert QuotaService(backend=custom, clock=FakeClock()).backend is custom


# ============================================================
#  二、中间件测试（隔离 app）
# ============================================================
def build_app(*, quota, uid="NX_user", ip="9.9.9.9", **middleware_kwargs):
    """搭一个与生产网关完全无关的测试 app。"""
    app = FastAPI()

    @app.get("/static")
    def static():
        return {"ok": True}

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.post("/v1/chat/completions")
    def chat_completions():
        return {"reply": "hi", "usage": {"total_tokens": 40}}

    @app.post("/v1/chat/stream")
    def chat_stream():
        def gen():
            yield b'data: {"usage":{"total_tokens":9999}}\n\n'
            yield b"data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/v1/chat/completions/headered")
    def headered():
        return StreamingResponse(
            iter([b"data: chunk\n\n"]),
            media_type="text/event-stream",
            headers={"X-Total-Tokens": "55"},
        )

    kwargs = {
        "quota_service": quota,
        "enabled": True,
        "ip_resolver": lambda r: r.headers.get("x-test-ip", ip),
        "uid_resolver": lambda r: r.headers.get("x-test-uid", uid),
    }
    kwargs.update(middleware_kwargs)
    app.add_middleware(DualRateLimitMiddleware, **kwargs)
    return TestClient(app)


def test_static_requests_only_ip_limited_and_no_quota_headers():
    """普通/静态请求：触发 429 只能来自 IP 限流，且不应出现配额响应头。"""
    quota = QuotaService(ip_limit=3, daily_token_limit=1, clock=FakeClock())
    client = build_app(quota=quota)

    first = client.get("/static")
    assert first.status_code == 200
    assert first.headers["X-RateLimit-Limit"] == "3"
    assert "X-Quota-Limit" not in first.headers

    assert [client.get("/static").status_code for _ in range(2)] == [200, 200]
    blocked = client.get("/static")
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "rate_limit_exceeded"
    assert blocked.json()["scope"] == "ip"
    assert blocked.headers["Retry-After"].isdigit()
    # 静态请求绝不扣 Token 配额
    assert quota.get_token_usage("NX_user") == 0


def test_llm_route_ip_limit_returns_429():
    quota = QuotaService(ip_limit=2, daily_token_limit=100_000, clock=FakeClock())
    client = build_app(quota=quota)
    assert client.post("/v1/chat/completions").status_code == 200
    assert client.post("/v1/chat/completions").status_code == 200
    blocked = client.post("/v1/chat/completions")
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "rate_limit_exceeded"


def test_llm_route_token_quota_returns_429():
    quota = QuotaService(ip_limit=100, daily_token_limit=100, clock=FakeClock())
    quota.record_token_usage("NX_user", 100)
    client = build_app(quota=quota)

    blocked = client.post("/v1/chat/completions")
    assert blocked.status_code == 429
    body = blocked.json()
    assert body["error"] == "token_quota_exceeded"
    assert body["scope"] == "token"
    assert body["used"] == 100
    assert body["limit"] == 100
    assert int(blocked.headers["Retry-After"]) >= 1
    assert blocked.headers["X-Quota-Limit"] == "100"
    assert blocked.headers["X-Quota-Used"] == "100"


def test_token_usage_recorded_from_json_body():
    quota = QuotaService(ip_limit=100, daily_token_limit=1_000, clock=FakeClock())
    client = build_app(quota=quota)

    r1 = client.post("/v1/chat/completions")
    assert r1.status_code == 200
    assert r1.json() == {"reply": "hi", "usage": {"total_tokens": 40}}  # 响应体未被破坏
    assert r1.headers["X-Token-Usage-Recorded"] == "40"
    assert quota.get_token_usage("NX_user") == 40

    r2 = client.post("/v1/chat/completions")
    assert r2.status_code == 200
    assert quota.get_token_usage("NX_user") == 80


def test_json_body_derived_quota_eventually_blocks():
    """连续调用直至累计用量触顶，下一次调用被配额闸门拒绝（端到端闭环）。"""
    quota = QuotaService(ip_limit=100, daily_token_limit=100, clock=FakeClock())
    client = build_app(quota=quota)
    assert client.post("/v1/chat/completions").status_code == 200  # 40
    assert client.post("/v1/chat/completions").status_code == 200  # 80
    assert client.post("/v1/chat/completions").status_code == 200  # 120（事后计费可小幅超额）
    blocked = client.post("/v1/chat/completions")
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "token_quota_exceeded"
    assert blocked.json()["used"] == 120


def test_response_header_accounting_and_sse_body_untouched():
    """SSE 响应带 X-Total-Tokens：按头计费，流式内容原样透传，不读 body。"""
    quota = QuotaService(ip_limit=100, daily_token_limit=1_000, clock=FakeClock())
    client = build_app(quota=quota)

    resp = client.get("/v1/chat/completions/headered")
    assert resp.status_code == 200
    assert resp.text == "data: chunk\n\n"
    assert resp.headers["X-Token-Usage-Recorded"] == "55"
    assert quota.get_token_usage("NX_user") == 55  # 取响应头，不是 body 里的 9999


def test_sse_without_usage_header_is_never_consumed_or_charged():
    quota = QuotaService(ip_limit=100, daily_token_limit=1_000, clock=FakeClock())
    client = build_app(quota=quota)

    resp = client.post("/v1/chat/stream")
    assert resp.status_code == 200
    assert resp.text == 'data: {"usage":{"total_tokens":9999}}\n\ndata: [DONE]\n\n'
    assert "X-Token-Usage-Recorded" not in resp.headers
    assert quota.get_token_usage("NX_user") == 0  # 绝不解析 SSE 里的 usage


def test_uid_isolation():
    quota = QuotaService(ip_limit=100, daily_token_limit=100, clock=FakeClock())
    quota.record_token_usage("NX_exhausted", 100)
    client = build_app(quota=quota)

    blocked = client.post("/v1/chat/completions", headers={"X-Test-Uid": "NX_exhausted"})
    assert blocked.status_code == 429
    ok = client.post("/v1/chat/completions", headers={"X-Test-Uid": "NX_fresh"})
    assert ok.status_code == 200


def test_ip_isolation():
    quota = QuotaService(ip_limit=1, daily_token_limit=100_000, clock=FakeClock())
    client = build_app(quota=quota)

    assert client.get("/static", headers={"X-Test-Ip": "10.0.0.1"}).status_code == 200
    assert client.get("/static", headers={"X-Test-Ip": "10.0.0.1"}).status_code == 429
    assert client.get("/static", headers={"X-Test-Ip": "10.0.0.2"}).status_code == 200


def test_exempt_path_and_options_are_not_limited():
    quota = QuotaService(ip_limit=1, clock=FakeClock())
    client = build_app(quota=quota)

    assert [client.get("/health").status_code for _ in range(5)] == [200] * 5
    assert client.options("/static").status_code in (200, 405)
    # 豁免请求不消耗 IP 槽位
    assert client.get("/static").status_code == 200
    assert client.get("/static").status_code == 429


def test_disabled_middleware_passes_everything_through():
    quota = QuotaService(ip_limit=1, daily_token_limit=1, clock=FakeClock())
    client = build_app(quota=quota, enabled=False)
    assert [client.post("/v1/chat/completions").status_code for _ in range(5)] == [200] * 5
    assert quota.get_token_usage("NX_user") == 0


def test_anonymous_calls_still_quota_limited():
    """解析不出 uid 时归入 anon:<ip> 桶，同样受配额约束，不存在匿名绕过。"""
    quota = QuotaService(ip_limit=100, daily_token_limit=100, clock=FakeClock())
    client = build_app(quota=quota, uid_resolver=lambda r: None)
    quota.record_token_usage("anon:9.9.9.9", 100)

    blocked = client.post("/v1/chat/completions")
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "token_quota_exceeded"


def test_estimated_tokens_header_blocks_early():
    quota = QuotaService(ip_limit=100, daily_token_limit=100, clock=FakeClock())
    quota.record_token_usage("NX_user", 90)
    client = build_app(quota=quota)
    blocked = client.post("/v1/chat/completions", headers={"X-Estimated-Tokens": "20"})
    assert blocked.status_code == 429
    assert blocked.json()["error"] == "token_quota_exceeded"


def test_concurrent_requests_trigger_429_with_testclient():
    """需求点：httpx TestClient 模拟并发，验证 429 被正确触发且无超发。"""
    quota = QuotaService(ip_limit=10, daily_token_limit=10**9, clock=FakeClock())
    client = build_app(quota=quota)

    with ThreadPoolExecutor(max_workers=32) as pool:
        codes = list(pool.map(lambda _: client.get("/static").status_code, range(80)))

    tally = Counter(codes)
    assert tally[200] == 10, f"应精确放行 10 次，实际 {tally}"
    assert tally[429] == 70, f"应精确拒绝 70 次，实际 {tally}"
    assert set(tally) == {200, 429}


# ============================================================
#  三、IP / uid 解析器的安全属性
# ============================================================
def make_request(client_host: str, headers: dict) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/v1/chat",
        "raw_path": b"/v1/chat",
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": (client_host, 12345),
        "server": ("testserver", 80),
        "scheme": "http",
        "http_version": "1.1",
    }
    return Request(scope)


def test_untrusted_peer_cannot_spoof_xff(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1")
    req = make_request("1.2.3.4", {"X-Forwarded-For": "9.9.9.9", "CF-Connecting-IP": "8.8.8.8"})
    assert default_ip_resolver(req) == "1.2.3.4"


def test_trusted_proxy_xff_uses_rightmost_untrusted_hop(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1")
    req = make_request("127.0.0.1", {"X-Forwarded-For": "9.9.9.9, 10.0.0.1, 127.0.0.1"})
    assert default_ip_resolver(req) == "10.0.0.1"


def test_trusted_proxy_prefers_cf_connecting_ip(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1")
    req = make_request(
        "127.0.0.1",
        {"CF-Connecting-IP": "8.8.4.4", "X-Forwarded-For": "9.9.9.9"},
    )
    assert default_ip_resolver(req) == "8.8.4.4"


def test_malformed_xff_falls_back_to_direct_peer(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "127.0.0.1,::1")
    req = make_request("127.0.0.1", {"X-Forwarded-For": "9.9.9.9, not-an-ip"})
    assert default_ip_resolver(req) == "127.0.0.1"


def test_uid_resolver_never_trusts_client_supplied_uid_header():
    req = make_request("1.2.3.4", {"X-User-Id": "NX_admin", "X-UID": "NX_admin"})
    assert default_uid_resolver(req) is None


def test_uid_resolver_reads_request_state_first():
    req = make_request("1.2.3.4", {"Authorization": "Bearer garbage"})
    req.state.uid = "NX_from_auth"
    assert default_uid_resolver(req) == "NX_from_auth"


def test_default_llm_paths_cover_chat_completions_and_real_chat_routes():
    # 三条聊天端点 + 六个「同样直接调大模型」的业务接口，缺一个就是一条免费通道
    assert rl._normalize_paths(rl.DEFAULT_LLM_PATHS) == (
        "/v1/chat/completions",
        "/v1/chat",
        "/v1/chat/stream",
        "/v1/homework/solve",
        "/v1/essay/generate",
        "/v1/python/onboard",
        "/v1/tools/summary",
        "/v1/tools/translate",
        "/v1/knowledge/chat",
    )
    for path in (
        "/v1/homework/solve",
        "/v1/essay/generate",
        "/v1/python/onboard",
        "/v1/tools/summary",
        "/v1/tools/translate",
        "/v1/knowledge/chat",
    ):
        assert rl.DualRateLimitMiddleware._matches(path, rl.DEFAULT_LLM_PATHS)
    assert rl.DualRateLimitMiddleware._matches("/v1/chat/stream", rl.DEFAULT_LLM_PATHS)
    assert not rl.DualRateLimitMiddleware._matches("/v1/chatroom", rl.DEFAULT_LLM_PATHS)
    assert not rl.DualRateLimitMiddleware._matches("/v1/tools/avatar", rl.DEFAULT_LLM_PATHS)
