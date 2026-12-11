"""大模型调用记账：所有烧钱的接口都必须进每日 Token 配额。

背景（真 bug）：全局限流中间件只认 /v1/chat* 三条路径，而摘要、翻译、作文、
讲题、知识库问答、编程引导同样直接调大模型——这六个口子以前一分钱都不记账，
等于给用户开了六个免费通道。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.ai_tools as ai_tools
import routers.homework as homework
from dependencies import get_current_user
from middleware import rate_limit_asgi
from middleware.rate_limiter import DEFAULT_LLM_PATHS
from services import llm_billing
from services.quota_service import InMemoryBackend, QuotaService

UID = "u-billing"


@pytest.fixture()
def quota():
    service = QuotaService(
        backend=InMemoryBackend(), daily_token_limit=1_000_000, ip_limit=1_000_000
    )
    previous = rate_limit_asgi.shared_quota_service()
    rate_limit_asgi.set_shared_quota_service(service)
    try:
        yield service
    finally:
        rate_limit_asgi.set_shared_quota_service(previous)


def _client(router) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester",
        "uid": UID,
        "role": "user",
    }
    return TestClient(app)


# ---------------- 记账器本身 ----------------
def test_bill_uses_upstream_usage(quota):
    tokens = llm_billing.bill_llm_call(UID, "问", "答", {"total_tokens": 4242})
    assert tokens == 4242
    assert quota.get_token_usage(UID) == 4242


def test_bill_falls_back_to_estimate(quota):
    tokens = llm_billing.bill_llm_call(UID, "你好世界", "abcd", None)
    assert tokens == 5
    assert quota.get_token_usage(UID) == 5


def test_bill_without_uid_does_nothing(quota):
    assert llm_billing.bill_llm_call("", "问", "答", {"total_tokens": 10}) == 0
    assert llm_billing.bill_llm_call(None, "问", "答") == 0


def test_bill_empty_texts_is_zero(quota):
    assert llm_billing.bill_llm_call(UID, "", "") == 0
    assert quota.get_token_usage(UID) == 0


def test_bill_survives_backend_failure(monkeypatch, quota):
    class Boom:
        def record_token_usage(self, *a, **k):
            raise RuntimeError("backend down")

    monkeypatch.setattr(rate_limit_asgi, "shared_quota_service", lambda: Boom())
    assert llm_billing.bill_llm_call(UID, "问", "答") == 0


# ---------------- 各接口真的记上了 ----------------
def test_homework_solve_bills(monkeypatch, quota):
    monkeypatch.setattr(
        homework, "_deepseek_chat",
        lambda messages: {"reply": "答案是 2", "usage": {"total_tokens": 77}},
    )
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    resp = _client(homework.router).post("/v1/homework/solve", json={"text": "1+1=?"})
    assert resp.status_code == 200
    assert quota.get_token_usage(UID) == 77


def test_essay_generate_bills(monkeypatch, quota):
    monkeypatch.setattr(
        homework, "_deepseek_chat",
        lambda messages: {"reply": "正文", "usage": {"total_tokens": 55}},
    )
    monkeypatch.setattr(database, "add_conversation", lambda *a, **k: None)
    resp = _client(homework.router).post(
        "/v1/essay/generate", json={"topic": "窗外的树", "length": 600}
    )
    assert resp.status_code == 200
    assert quota.get_token_usage(UID) == 55


def test_translate_bills(monkeypatch, quota):
    monkeypatch.setattr(
        ai_tools, "deepseek_chat",
        lambda messages: {"reply": "hello", "usage": {"total_tokens": 33}},
    )
    monkeypatch.setattr(ai_tools.event_bus, "publish", _noop)
    resp = _client(ai_tools.router).post(
        "/v1/tools/translate", json={"text": "你好", "target_lang": "en"}
    )
    assert resp.status_code == 200
    assert quota.get_token_usage(UID) == 33


async def _noop(*args, **kwargs):
    return None


# ---------------- 事前闸门覆盖了这些路径 ----------------
def test_preflight_paths_cover_all_llm_endpoints():
    for path in (
        "/v1/homework/solve",
        "/v1/essay/generate",
        "/v1/python/onboard",
        "/v1/tools/summary",
        "/v1/tools/translate",
        "/v1/knowledge/chat",
        "/v1/chat",
        "/v1/chat/stream",
    ):
        assert path in DEFAULT_LLM_PATHS
