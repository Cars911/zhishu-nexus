"""按用户计费的「每日调用次数」闸门：画图 / 联网搜索 / OCR。

这三类接口按**次**计费（第三方图像、搜索、OCR 服务），而全局限流只按 IP 算
（frpc 隧道进来时全站还是同一个 IP），对单个用户等于没有上限。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import routers.homework as homework
from dependencies import get_current_user
from middleware import rate_limit_asgi
from services import call_quota
from services.quota_service import InMemoryBackend, QuotaService

UID = "u-calls"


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


# ---------------- 限额读取 ----------------
def test_default_limits():
    assert call_quota.daily_limit("draw") == 30
    assert call_quota.daily_limit("search") == 100
    assert call_quota.daily_limit("ocr") == 50


def test_env_overrides_and_bad_values_fall_back(monkeypatch):
    monkeypatch.setenv("DRAW_DAILY_CALL_LIMIT", "7")
    assert call_quota.daily_limit("draw") == 7
    monkeypatch.setenv("DRAW_DAILY_CALL_LIMIT", "not-a-number")
    assert call_quota.daily_limit("draw") == 30
    monkeypatch.setenv("DRAW_DAILY_CALL_LIMIT", "-5")
    assert call_quota.daily_limit("draw") == 0


# ---------------- 预扣与超额 ----------------
def test_charge_increments_and_counts_per_day(quota):
    assert call_quota.charge(UID, "draw") == 1
    assert call_quota.charge(UID, "draw") == 2
    assert call_quota.used(UID, "draw") == 2


def test_charge_rejects_over_limit_with_headers(monkeypatch, quota):
    monkeypatch.setenv("DRAW_DAILY_CALL_LIMIT", "2")
    call_quota.charge(UID, "draw")
    call_quota.charge(UID, "draw")
    with pytest.raises(HTTPException) as excinfo:
        call_quota.charge(UID, "draw")
    err = excinfo.value
    assert err.status_code == 429
    assert "画图" in err.detail
    assert err.headers["X-Call-Quota-Limit"] == "2"
    assert "Retry-After" in err.headers


def test_kinds_are_independent(monkeypatch, quota):
    monkeypatch.setenv("OCR_DAILY_CALL_LIMIT", "1")
    call_quota.charge(UID, "ocr")
    with pytest.raises(HTTPException):
        call_quota.charge(UID, "ocr")
    # 别的类别不受影响
    assert call_quota.charge(UID, "search") == 1


def test_zero_limit_disables_gate(monkeypatch, quota):
    monkeypatch.setenv("SEARCH_DAILY_CALL_LIMIT", "0")
    for _ in range(5):
        assert call_quota.charge(UID, "search") == 0
    assert call_quota.used(UID, "search") == 0


def test_missing_uid_is_not_charged(quota):
    assert call_quota.charge(None, "draw") == 0
    assert call_quota.used("", "draw") == 0


# ---------------- 端点接线 ----------------
def test_ocr_endpoint_charges_and_blocks(monkeypatch, quota):
    monkeypatch.setenv("OCR_DAILY_CALL_LIMIT", "1")
    async def _fake_recognize(data, mime):
        return {"ok": True, "provider": "fake", "text": "你好"}

    monkeypatch.setattr(homework, "recognize_image", _fake_recognize)
    client = _client(homework.router)
    body = {"image_base64": "aGVsbG8=", "mime_type": "image/png"}
    assert client.post("/v1/ocr", json=body).status_code == 200
    resp = client.post("/v1/ocr", json=body)
    assert resp.status_code == 429
    assert resp.json()["detail"].startswith("今日图像识别调用次数已用尽")


def test_ocr_invalid_payload_does_not_consume_quota(monkeypatch, quota):
    monkeypatch.setenv("OCR_DAILY_CALL_LIMIT", "1")
    async def _fake_recognize(data, mime):
        return {"ok": True, "provider": "fake", "text": "ok"}

    monkeypatch.setattr(homework, "recognize_image", _fake_recognize)
    client = _client(homework.router)
    assert client.post("/v1/ocr", json={"image_base64": "不是base64!!"}).status_code == 400
    assert call_quota.used(UID, "ocr") == 0
    assert client.post("/v1/ocr", json={"image_base64": "aGVsbG8="}).status_code == 200

# ---------------- 向量化（CPU 成本）也走同一张闸门 ----------------
def test_index_kind_defaults_to_fifty_per_day():
    assert call_quota.daily_limit("index") == 50


def test_index_kind_blocks_after_limit(monkeypatch, quota):
    monkeypatch.setenv("INDEX_DAILY_CALL_LIMIT", "2")
    assert call_quota.charge(UID, "index") == 1
    assert call_quota.charge(UID, "index") == 2
    with pytest.raises(HTTPException) as exc:
        call_quota.charge(UID, "index")
    assert exc.value.status_code == 429
    # 图像/搜索/OCR 各自独立，不受向量化影响
    assert call_quota.charge(UID, "draw") == 1


def test_index_kind_zero_disables_gate(monkeypatch, quota):
    monkeypatch.setenv("INDEX_DAILY_CALL_LIMIT", "0")
    for _ in range(3):
        assert call_quota.charge(UID, "index") == 0
    assert call_quota.used(UID, "index") == 0


def test_memory_index_endpoint_charges_quota(monkeypatch, quota):
    """`POST /v1/memory/index` 写入前必须扣额度：超过上限就是 429，不是继续烧 CPU。"""
    import routers.memory as memory

    monkeypatch.setenv("INDEX_DAILY_CALL_LIMIT", "1")
    calls: list[tuple[str, str, str]] = []

    def _fake_index_note(uid, text, *, title=""):
        calls.append((uid, text, title))
        return {"doc_id": "fake-doc", "chunks": 1}

    monkeypatch.setattr(memory.past_svc, "index_note", _fake_index_note)
    # 记忆服务的 uid 必须是业务 ID 形态（NX_ 前缀），否则 normalize_uid 直接 403；
    # 这里单独造一个客户端，避免和文件顶部那个测试用 UID 混在一起。
    memory_uid = "NX_" + "abcd1234" * 2  # 必须匹配 ^NX_[0-9A-Za-z]{16}$
    app = FastAPI()
    app.include_router(memory.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester", "uid": memory_uid, "role": "user",
    }
    client = TestClient(app)

    first = client.post("/v1/memory/index", json={"text": "记住：服务器跑在 8000 端口"})
    assert first.status_code == 200, first.text
    second = client.post("/v1/memory/index", json={"text": "再记一条"})
    assert second.status_code == 429
    assert second.json()["detail"].startswith("今日向量化调用次数已用尽")
    assert len(calls) == 1  # 被拦下的那次没有真的去向量化
    # 预扣是「先原子自增再判超额」，所以被拦下的那次也会记数（并发下不会超发）；
    # 这里断言的正是这个语义，别改成 == 1。
    assert call_quota.used(memory_uid, "index") == 2

def test_knowledge_upload_charges_index_quota(monkeypatch, quota):
    """知识库上传 = 切片 + 嵌入，属于 CPU 成本，必须计入「向量化」额度。"""
    import routers.knowledge as knowledge

    monkeypatch.setenv("INDEX_DAILY_CALL_LIMIT", "1")
    charged: list[tuple[str, str]] = []

    def _fake_charge(uid, kind):
        charged.append((uid, kind))
        if len(charged) > 1:
            raise HTTPException(status_code=429, detail="今日向量化调用次数已用尽（上限 1 次），请明天再试")
        return len(charged)

    def _fake_index_document(owner, name, text, collection, *_a):
        return {"ok": True, "doc_id": "d", "chunks": 1}

    monkeypatch.setattr(knowledge.call_quota, "charge", _fake_charge)
    monkeypatch.setattr(knowledge.svc, "index_document", _fake_index_document)
    monkeypatch.setattr(knowledge.svc, "normalize_collection", lambda c: c)
    monkeypatch.setattr(knowledge.svc, "max_file_bytes", lambda: 5 * 1024 * 1024)
    monkeypatch.setattr(knowledge.svc, "decode_document", lambda name, data: data.decode("utf-8"))
    monkeypatch.setattr(knowledge, "sanitize_rag_text", lambda text: (text, []))

    client = _client(knowledge.router)
    files = {"file": ("note.txt", "服务器跑在 8000 端口".encode("utf-8"), "text/plain")}
    assert client.post("/v1/knowledge/upload", files=files).status_code == 200
    second = client.post("/v1/knowledge/upload", files=files)
    assert second.status_code == 429
    assert [kind for _uid, kind in charged] == ["index", "index"]


# ---------------- 失败要退额度：不能让用户为上游超时买单 ----------------
def test_refund_returns_one_and_never_goes_negative(monkeypatch, quota):
    monkeypatch.setenv("DRAW_DAILY_CALL_LIMIT", "5")
    assert call_quota.charge(UID, "draw") == 1
    assert call_quota.refund(UID, "draw") == 0
    # 再退一次也不能变成 -1
    assert call_quota.refund(UID, "draw") == 0
    assert call_quota.used(UID, "draw") == 0


def test_refund_ignores_disabled_gate_and_missing_uid(monkeypatch, quota):
    monkeypatch.setenv("DRAW_DAILY_CALL_LIMIT", "0")
    assert call_quota.refund(UID, "draw") == 0
    monkeypatch.setenv("DRAW_DAILY_CALL_LIMIT", "5")
    assert call_quota.refund(None, "draw") == 0


def test_search_failure_refunds_quota(monkeypatch, quota):
    import routers.ai_tools as ai_tools

    monkeypatch.setenv("SEARCH_DAILY_CALL_LIMIT", "3")
    monkeypatch.setattr(ai_tools, "SEARCH_API_KEY", "fake-key")

    def _boom(*_a, **_kw):
        raise RuntimeError("上游 502")

    monkeypatch.setattr(ai_tools, "_web_search", _boom)
    client = _client(ai_tools.router)
    resp = client.post("/v1/search", json={"query": "今天天气", "limit": 3})

    assert resp.status_code == 500
    assert call_quota.used(UID, "search") == 0


def test_ocr_failure_refunds_quota(monkeypatch, quota):
    import routers.homework as homework

    monkeypatch.setenv("OCR_DAILY_CALL_LIMIT", "3")

    async def _bad(_data, _mime):
        return {"ok": False, "error": "provider down"}

    monkeypatch.setattr(homework, "recognize_image", _bad)
    client = _client(homework.router)
    resp = client.post("/v1/ocr", json={"image_base64": "aGVsbG8=", "mime_type": "image/png"})

    assert resp.status_code == 502
    assert call_quota.used(UID, "ocr") == 0


def test_draw_total_failure_refunds_quota(monkeypatch, quota):
    import routers.ai_tools as ai_tools

    monkeypatch.setenv("DRAW_DAILY_CALL_LIMIT", "3")
    monkeypatch.setenv("DRAW_ATTEMPT_TIMEOUT", "0.2")
    monkeypatch.setenv("DRAW_TOTAL_BUDGET", "0.6")

    def _boom(*_a, **_kw):
        raise RuntimeError("provider down")

    for name in ("_draw_with_pollinations", "_draw_with_qwen", "_draw_with_agnes", "_draw_with_hf"):
        monkeypatch.setattr(ai_tools, name, _boom)
    monkeypatch.setattr(ai_tools, "DASHSCOPE_API_KEY", "")
    monkeypatch.setattr(ai_tools, "AGNES_API_KEY", "")
    monkeypatch.setattr(ai_tools, "HF_TOKEN", "")

    client = _client(ai_tools.router)
    resp = client.post("/v1/draw", json={"prompt": "一只猫", "width": 512, "height": 512})

    assert resp.status_code in (500, 504)
    assert call_quota.used(UID, "draw") == 0


# ---------------- 成功响应也要告诉用户「今天还剩几次」 ----------------
def test_search_success_reports_remaining_quota(monkeypatch, quota):
    import routers.ai_tools as ai_tools

    monkeypatch.setenv("SEARCH_DAILY_CALL_LIMIT", "3")
    monkeypatch.setattr(ai_tools, "SEARCH_API_KEY", "fake-key")
    monkeypatch.setattr(ai_tools, "_web_search", lambda *_a, **_kw: [{"title": "t"}])

    client = _client(ai_tools.router)
    resp = client.post("/v1/search", json={"query": "天气"})

    assert resp.status_code == 200
    assert resp.headers["X-Call-Quota-Limit"] == "3"
    assert resp.headers["X-Call-Quota-Used"] == "1"


def test_ocr_success_reports_remaining_quota(monkeypatch, quota):
    monkeypatch.setenv("OCR_DAILY_CALL_LIMIT", "5")

    async def _fake_recognize(data, mime):
        return {"ok": True, "provider": "fake", "text": "ok"}

    monkeypatch.setattr(homework, "recognize_image", _fake_recognize)
    client = _client(homework.router)
    resp = client.post("/v1/ocr", json={"image_base64": "aGVsbG8=", "mime_type": "image/png"})

    assert resp.status_code == 200
    assert resp.headers["X-Call-Quota-Limit"] == "5"
    assert resp.headers["X-Call-Quota-Used"] == "1"


def test_draw_success_reports_remaining_quota(monkeypatch, quota):
    import routers.ai_tools as ai_tools

    monkeypatch.setenv("DRAW_DAILY_CALL_LIMIT", "4")
    monkeypatch.setattr(ai_tools, "_draw_with_pollinations", lambda *_a, **_kw: b"\x89PNG fake")

    client = _client(ai_tools.router)
    resp = client.post("/v1/draw", json={"prompt": "一只猫", "width": 512, "height": 512})

    assert resp.status_code == 200
    assert resp.headers["X-Call-Quota-Limit"] == "4"
    assert resp.headers["X-Call-Quota-Used"] == "1"
