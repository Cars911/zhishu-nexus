"""向量化失败要退额度：不能因为一次库故障就吃掉用户当天的「向量化」次数。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_current_user
from middleware import rate_limit_asgi
from services import call_quota
from services.quota_service import InMemoryBackend, QuotaService

UID = "NX_" + "abcd1234" * 2  # 记忆服务只认 ^NX_[0-9A-Za-z]{16}$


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


def test_memory_index_refunds_when_vector_store_fails(monkeypatch, quota):
    import routers.memory as memory

    monkeypatch.setenv("INDEX_DAILY_CALL_LIMIT", "3")

    def _boom(*_a, **_k):
        raise RuntimeError("chroma 挂了")

    monkeypatch.setattr(memory.past_svc, "index_note", _boom)

    resp = _client(memory.router).post("/v1/memory/index", json={"text": "记住：服务器跑在 8000 端口"})

    assert resp.status_code == 503
    assert call_quota.used(UID, "index") == 0  # 预扣已经退回去了


def test_memory_index_refunds_on_invalid_content(monkeypatch, quota):
    import routers.memory as memory

    monkeypatch.setenv("INDEX_DAILY_CALL_LIMIT", "3")

    def _reject(*_a, **_k):
        raise ValueError("内容为空")

    monkeypatch.setattr(memory.past_svc, "index_note", _reject)

    resp = _client(memory.router).post("/v1/memory/index", json={"text": "恰好两个字"})

    assert resp.status_code == 400
    assert call_quota.used(UID, "index") == 0


def test_knowledge_upload_refunds_when_index_fails(monkeypatch, quota):
    import routers.knowledge as knowledge

    monkeypatch.setenv("INDEX_DAILY_CALL_LIMIT", "3")
    monkeypatch.setattr(knowledge.svc, "max_file_bytes", lambda: 5 * 1024 * 1024)
    monkeypatch.setattr(knowledge.svc, "decode_document", lambda name, data: data.decode("utf-8"))
    monkeypatch.setattr(knowledge, "sanitize_rag_text", lambda text: (text, []))

    def _boom(*_a, **_k):
        raise knowledge.svc.KnowledgeStoreError("写库失败")

    monkeypatch.setattr(knowledge.svc, "index_document", _boom)

    files = {"file": ("note.txt", "服务器跑在 8000 端口".encode("utf-8"), "text/plain")}
    resp = _client(knowledge.router).post("/v1/knowledge/upload", files=files)

    assert resp.status_code == 503, resp.text
    assert call_quota.used(UID, "index") == 0
