"""RAG 文档知识库（新增能力）测试。

隔离策略：每个用例用 tmp_path 作为 chromadb 持久化目录、强制 hash 向量后端，
不访问网络、不调用真实大模型、不写业务 SQLite、不写真实 data/chroma。
"""
import math
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import knowledge_service as svc
import routers.knowledge as knowledge_router
from api_gateway import app as gateway_app
from dependencies import get_current_user

SAMPLE = (
    "# 战狼特训团\n\n"
    "招新时间是每年三月，报名地点为深圳。\n\n"
    "训练内容包括队列、体能与团队协作。\n\n"
    "入团需通过体能测评与面试，测评项目为三公里跑和引体向上。"
)


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_PERSIST_DIR", str(tmp_path / "chroma"))
    monkeypatch.setenv("KNOWLEDGE_EMBED_BACKEND", "hash")
    monkeypatch.setattr(
        knowledge_router,
        "_deepseek_chat",
        lambda messages, deep_thinking=False: {"reply": "依据片段给出的回答 [1]", "thought": ""},
    )
    yield


def _client(authenticated=True):
    app = FastAPI()
    app.include_router(knowledge_router.router)
    if authenticated:
        app.dependency_overrides[get_current_user] = lambda: {
            "username": "tester", "role": "user"
        }
    return TestClient(app)


# ---------------------------------------------------------------------------
#  服务层：解析 / 切片 / 向量化 / Prompt
# ---------------------------------------------------------------------------

def test_decode_document_accepts_txt_and_md():
    assert "招新" in svc.decode_document("note.md", SAMPLE.encode("utf-8"))
    # UTF-8 BOM 与 CRLF 需要被归一化
    assert "招新" in svc.decode_document("note.txt", "\ufeff\r\n招新\r\n".encode("utf-8"))
    # 中文 GBK 文本兼容
    assert "招新" in svc.decode_document("note.txt", "招新".encode("gb18030"))


def test_decode_document_rejects_bad_input():
    for name, payload in (
        ("evil.exe", b"MZ"),
        ("a.pdf", b"%PDF"),
        ("empty.txt", b""),
        ("binary.txt", b"\x00\x01\x02"),
        ("blank.md", b"   \n\n  "),
    ):
        with pytest.raises(svc.KnowledgeValidationError):
            svc.decode_document(name, payload)


def test_decode_document_enforces_size_limit(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_MAX_FILE_BYTES", "1024")
    with pytest.raises(svc.KnowledgeValidationError):
        svc.decode_document("big.txt", b"x" * 2048)


def test_split_text_produces_multiple_chunks_with_langchain():
    chunks = svc.split_text(SAMPLE * 20, chunk_size=80, overlap=10)
    assert len(chunks) > 3
    assert all(chunk for chunk in chunks)
    assert all(len(chunk) <= 80 + 10 for chunk in chunks)


def test_hash_embedding_deterministic_and_normalized():
    a = svc.embed(["知识库检索", "向量化"], "hash")
    b = svc.embed(["知识库检索", "向量化"], "hash")
    assert a == b
    assert len(a[0]) == svc._HASH_DIM
    assert math.isclose(math.sqrt(sum(x * x for x in a[0])), 1.0, abs_tol=1e-6)


def test_build_messages_injects_context_and_question():
    sources = [
        {"text": "招新时间是每年三月", "filename": "a.md", "doc_id": "d1", "chunk_index": 0,
         "distance": 0.2, "score": 0.8}
    ]
    messages = svc.build_messages("什么时候招新？", sources)
    assert messages[0]["role"] == "system"
    assert "只依据" in messages[0]["content"]
    assert "[1]" in messages[1]["content"]
    assert "a.md" in messages[1]["content"]
    assert "什么时候招新？" in messages[1]["content"]


def test_build_messages_handles_empty_knowledge_base():
    messages = svc.build_messages("问题", [])
    assert "没有足够信息" in messages[1]["content"]
    assert "未检索到任何相关片段" in messages[1]["content"]


def test_normalize_collection_rejects_bad_names():
    assert svc.normalize_collection("team-docs") == "team-docs"
    assert svc.normalize_collection("") == "default"  # 空值回落到默认集合
    with pytest.raises(svc.KnowledgeValidationError):
        svc.normalize_collection("../etc/passwd")
    with pytest.raises(svc.KnowledgeValidationError):
        svc.normalize_collection("a" * 49)


# ---------------------------------------------------------------------------
#  服务层：真实 chromadb 读写（临时目录）
# ---------------------------------------------------------------------------

def test_index_then_retrieve_roundtrip(tmp_path):
    store = tmp_path / "chroma"
    result = svc.index_document("alice", "unit.md", SAMPLE, "docs", persist_dir=store)
    assert result["ok"] is True
    assert result["chunks"] >= 1
    assert result["embedding_backend"] == "hash"
    assert result["total_in_collection"] == result["chunks"]

    hits = svc.retrieve("alice", "招新时间和报名地点", "docs", 3, persist_dir=store)
    assert hits
    assert hits[0]["filename"] == "unit.md"
    assert "招新" in hits[0]["text"]
    assert 0.0 <= hits[0]["distance"] <= 2.0


def test_reupload_is_idempotent(tmp_path):
    store = tmp_path / "chroma"
    first = svc.index_document("alice", "unit.md", SAMPLE, "docs", persist_dir=store)
    second = svc.index_document("alice", "unit.md", SAMPLE, "docs", persist_dir=store)
    assert first["doc_id"] == second["doc_id"]
    assert first["chunks"] == second["chunks"] == second["total_in_collection"]


def test_retrieve_is_scoped_to_owner(tmp_path):
    store = tmp_path / "chroma"
    svc.index_document("alice", "unit.md", SAMPLE, "docs", persist_dir=store)
    assert svc.retrieve("bob", "招新时间", "docs", 3, persist_dir=store) == []


def test_chat_on_unknown_collection_returns_no_sources(tmp_path):
    hits = svc.retrieve("alice", "任何问题", "never-created", 3,
                        persist_dir=tmp_path / "chroma")
    assert hits == []


# ---------------------------------------------------------------------------
#  路由层
# ---------------------------------------------------------------------------

def test_upload_route_success():
    c = _client()
    r = c.post(
        "/v1/knowledge/upload",
        files={"file": ("unit.md", SAMPLE.encode("utf-8"), "text/markdown")},
        data={"collection": "docs"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["filename"] == "unit.md"
    assert body["collection"] == "docs"
    assert body["chunks"] >= 1


def test_upload_route_validation_and_auth():
    c = _client()
    bad_ext = c.post("/v1/knowledge/upload", files={"file": ("evil.exe", b"MZ", "application/octet-stream")})
    assert bad_ext.status_code == 400
    assert "txt" in bad_ext.json()["detail"]

    bad_collection = c.post(
        "/v1/knowledge/upload",
        files={"file": ("a.txt", SAMPLE.encode("utf-8"), "text/plain")},
        data={"collection": "../escape"},
    )
    assert bad_collection.status_code == 400

    anon = _client(authenticated=False)
    assert anon.post(
        "/v1/knowledge/upload",
        files={"file": ("a.txt", SAMPLE.encode("utf-8"), "text/plain")},
    ).status_code == 401


def test_upload_route_maps_missing_dependency_to_503():
    c = _client()
    with patch.object(svc, "split_text", side_effect=svc.KnowledgeDependencyError("依赖缺失")):
        r = c.post(
            "/v1/knowledge/upload",
            files={"file": ("a.txt", SAMPLE.encode("utf-8"), "text/plain")},
        )
    assert r.status_code == 503


def test_chat_route_retrieves_then_injects_into_prompt():
    c = _client()
    c.post(
        "/v1/knowledge/upload",
        files={"file": ("unit.md", SAMPLE.encode("utf-8"), "text/markdown")},
        data={"collection": "docs"},
    )
    captured = {}

    def _spy(messages, deep_thinking=False):
        captured["messages"] = messages
        return {"reply": "招新时间是每年三月 [1]", "thought": ""}

    with patch.object(knowledge_router, "_deepseek_chat", _spy):
        r = c.post(
            "/v1/knowledge/chat",
            json={"question": "什么时候招新？", "collection": "docs", "include_prompt": True},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["answer"] == body["reply"] == "招新时间是每年三月 [1]"
    assert body["retrieved"] >= 1
    assert body["sources"][0]["filename"] == "unit.md"
    assert body["prompt_messages"] == captured["messages"]
    prompt = captured["messages"][1]["content"]
    assert "unit.md" in prompt and "什么时候招新？" in prompt


def test_chat_route_empty_base_still_calls_llm_with_guard():
    c = _client()
    captured = {}

    def _spy(messages, deep_thinking=False):
        captured["messages"] = messages
        return {"reply": "知识库中没有足够信息", "thought": ""}

    with patch.object(knowledge_router, "_deepseek_chat", _spy):
        r = c.post("/v1/knowledge/chat", json={"question": "任意问题"})
    assert r.status_code == 200
    assert r.json()["retrieved"] == 0
    assert r.json()["sources"] == []
    assert "没有足够信息" in captured["messages"][1]["content"]


def test_chat_route_maps_llm_error_to_502():
    c = _client()
    with patch.object(knowledge_router, "_deepseek_chat",
                      side_effect=lambda messages, deep_thinking=False: {"reply": "[错误] 上游失败", "thought": ""}):
        r = c.post("/v1/knowledge/chat", json={"question": "问题"})
    assert r.status_code == 502


def test_chat_route_validation():
    c = _client()
    assert c.post("/v1/knowledge/chat", json={"question": "   "}).status_code == 400
    assert c.post("/v1/knowledge/chat", json={"question": "x", "top_k": 99}).status_code == 422


# ---------------------------------------------------------------------------
#  集成：新路由可调用，但不改动既有 OpenAPI 契约
# ---------------------------------------------------------------------------

def _all_paths(application):
    paths = set()
    for route in application.routes:
        if type(route).__name__ == "_IncludedRouter":
            inner = getattr(route, "original_router", None)
            if inner is not None:
                paths.update(sub.path for sub in inner.routes if hasattr(sub, "path"))
        elif hasattr(route, "path"):
            paths.add(route.path)
    return paths


def test_knowledge_routes_registered_without_changing_openapi_contract():
    paths = _all_paths(gateway_app)
    assert "/v1/knowledge/upload" in paths
    assert "/v1/knowledge/chat" in paths

    schema = gateway_app.openapi()
    assert sum(len(ops) for ops in schema["paths"].values()) == 103  # 关注系统 +3
    assert not [p for p in schema["paths"] if p.startswith("/v1/knowledge")]
