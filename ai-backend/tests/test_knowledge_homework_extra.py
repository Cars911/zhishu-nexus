"""knowledge_service、routers/knowledge、routers/homework 的分支补充测试。

补齐：
* decode_document 编码全失败；chromadb 内置向量模型导入/调用失败、ONNX 模型缓存探测；
* _get_client / _get_collection 初始化异常包装；index_document 的空切片、维度不一致、写入异常；
* retrieve 的维度不一致与检索异常；
* routers/knowledge 的异常映射（依赖/校验/向量/存储/未知）与上传/问答的 HTTPException 透传；
* routers/homework 的 OCR 全链路（data URI、非法 base64、空、超大、识别失败、成功）与建项目失败。

只加测试，不改生产逻辑。
"""
import base64
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import database
import knowledge_service as ks
from dependencies import get_current_user
from routers import homework as hw
from routers import knowledge as knowledge_router


# ---------------------------------------------------------------------------
# decode_document
# ---------------------------------------------------------------------------
def test_decode_document_rejects_undecodable_bytes():
    with pytest.raises(ks.KnowledgeValidationError, match="编码无法识别"):
        ks.decode_document("a.txt", b"\xff\xff")


# ---------------------------------------------------------------------------
# 向量后端：chromadb 导入 / 调用失败
# ---------------------------------------------------------------------------
def test_chroma_embed_reports_missing_default_embedding(monkeypatch):
    """chromadb 存在但缺少 DefaultEmbeddingFunction → 包装为 KnowledgeEmbeddingError。"""
    empty_module = types.ModuleType("chromadb.utils.embedding_functions")
    monkeypatch.setitem(sys.modules, "chromadb.utils.embedding_functions", empty_module)
    with pytest.raises(ks.KnowledgeEmbeddingError, match="内置向量模型不可用"):
        ks._chroma_embed(["文本"])


def test_chroma_model_cached_false_when_files_missing(monkeypatch, tmp_path):
    class _Model:
        DOWNLOAD_PATH = str(tmp_path)
        EXTRACTED_FOLDER_NAME = "onnx"

    fake = types.ModuleType("onnx_probe")
    fake.ONNXMiniLM_L6_V2 = _Model
    monkeypatch.setitem(
        sys.modules,
        "chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2",
        fake,
    )
    assert ks._chroma_model_cached() is False

    folder = tmp_path / "onnx"
    folder.mkdir()
    (folder / "model.onnx").write_bytes(b"m")
    (folder / "tokenizer.json").write_bytes(b"t")
    assert ks._chroma_model_cached() is True


def test_chroma_model_cached_false_when_import_fails(monkeypatch):
    """模块存在但缺少 ONNXMiniLM_L6_V2 → 视为模型不可用。"""
    monkeypatch.setitem(
        sys.modules,
        "chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2",
        types.ModuleType("onnx_probe_empty"),
    )
    assert ks._chroma_model_cached() is False


# ---------------------------------------------------------------------------
# 客户端 / 集合初始化异常
# ---------------------------------------------------------------------------
class _BoomChromadb:
    @staticmethod
    def PersistentClient(**kwargs):
        raise RuntimeError("disk full")


def test_get_client_wraps_initialization_error(monkeypatch, tmp_path):
    monkeypatch.setattr(ks, "_require_chromadb", lambda: (_BoomChromadb, lambda **k: object()))
    monkeypatch.setattr(ks, "_CLIENTS", {})
    with pytest.raises(ks.KnowledgeStoreError, match="初始化失败"):
        ks._get_client(tmp_path / "store")


class _BoomCollectionClient:
    def get_or_create_collection(self, **kwargs):
        raise RuntimeError("collection broken")

    def get_collection(self, **kwargs):
        raise RuntimeError("collection broken")


def test_get_collection_wraps_create_error(monkeypatch):
    monkeypatch.setattr(ks, "_get_client", lambda persist_dir=None: _BoomCollectionClient())
    with pytest.raises(ks.KnowledgeStoreError, match="创建失败"):
        ks._get_collection("demo", create=True)


def test_get_collection_returns_none_when_missing_and_not_creating(monkeypatch):
    monkeypatch.setattr(ks, "_get_client", lambda persist_dir=None: _BoomCollectionClient())
    assert ks._get_collection("demo", create=False) is None


# ---------------------------------------------------------------------------
# index_document / retrieve 的失败分支
# ---------------------------------------------------------------------------
class _FakeCol:
    def __init__(self, metadata=None, dim=3, fail_on=None):
        self.metadata = metadata or {}
        self._dim = dim
        self._fail_on = fail_on
        self.deleted = False
        self.added = None
        self.modified = None

    def delete(self, where=None):
        if self._fail_on == "delete":
            raise RuntimeError("delete failed")
        self.deleted = True

    def add(self, ids=None, documents=None, metadatas=None, embeddings=None):
        if self._fail_on == "add":
            raise RuntimeError("add failed")
        self.added = {"ids": ids, "documents": documents, "embeddings": embeddings}

    def modify(self, metadata=None):
        self.modified = metadata

    def count(self):
        return 1

    def query(self, **kwargs):
        if self._fail_on == "query":
            raise RuntimeError("query failed")
        return {
            "documents": [["片段"]],
            "metadatas": [[{"filename": "a.txt", "doc_id": "d1", "chunk_index": 0}]],
            "distances": [[0.1]],
        }


def test_index_document_rejects_empty_chunks(monkeypatch):
    monkeypatch.setattr(ks, "split_text", lambda *a, **k: [])
    with pytest.raises(ks.KnowledgeValidationError, match="没有可用内容"):
        ks.index_document("alice", "a.txt", "正文")


def test_index_document_rejects_dimension_mismatch(monkeypatch):
    col = _FakeCol(metadata={ks._META_DIM: 3}, dim=2)
    monkeypatch.setattr(ks, "_get_collection", lambda *a, **k: col)
    monkeypatch.setattr(ks, "embed", lambda texts, backend=None: [[0.1, 0.2]])
    monkeypatch.setattr(ks, "resolve_backend", lambda: "hash")
    with pytest.raises(ks.KnowledgeEmbeddingError, match="向量维度不一致"):
        ks.index_document("alice", "a.txt", "正文")


def test_index_document_wraps_write_failure(monkeypatch):
    col = _FakeCol(fail_on="add")
    monkeypatch.setattr(ks, "_get_collection", lambda *a, **k: col)
    monkeypatch.setattr(ks, "embed", lambda texts, backend=None: [[0.1, 0.2, 0.3] for _ in texts])
    monkeypatch.setattr(ks, "resolve_backend", lambda: "hash")
    with pytest.raises(ks.KnowledgeStoreError, match="写入向量库失败"):
        ks.index_document("alice", "a.txt", "正文")


def test_index_document_passes_knowledge_error_through(monkeypatch):
    """KnowledgeError 子类必须原样抛出，不能被二次包装成 StoreError。"""
    col = _FakeCol(fail_on="delete")
    monkeypatch.setattr(ks, "_get_collection", lambda *a, **k: col)
    monkeypatch.setattr(ks, "embed", lambda texts, backend=None: [[0.1, 0.2, 0.3] for _ in texts])
    monkeypatch.setattr(ks, "resolve_backend", lambda: "hash")

    def boom(where=None):
        raise ks.KnowledgeEmbeddingError("原始错误")

    monkeypatch.setattr(col, "delete", boom)
    with pytest.raises(ks.KnowledgeEmbeddingError, match="原始错误"):
        ks.index_document("alice", "a.txt", "正文")


def test_index_document_success_sets_metadata(monkeypatch):
    col = _FakeCol()
    monkeypatch.setattr(ks, "_get_collection", lambda *a, **k: col)
    monkeypatch.setattr(ks, "embed", lambda texts, backend=None: [[0.1, 0.2, 0.3] for _ in texts])
    monkeypatch.setattr(ks, "resolve_backend", lambda: "hash")
    out = ks.index_document("alice", "a.txt", "第一段\n\n第二段")
    assert out["ok"] is True and out["chunks"] >= 1
    assert col.modified and col.modified[ks._META_DIM] == 3


def test_retrieve_rejects_dimension_mismatch(monkeypatch):
    col = _FakeCol(metadata={ks._META_DIM: 5})
    monkeypatch.setattr(ks, "_get_collection", lambda *a, **k: col)
    monkeypatch.setattr(ks, "embed", lambda texts, backend=None: [[0.1, 0.2, 0.3]])
    monkeypatch.setattr(ks, "resolve_backend", lambda: "hash")
    with pytest.raises(ks.KnowledgeEmbeddingError, match="维度与集合不一致"):
        ks.retrieve("alice", "问题")


def test_retrieve_wraps_query_failure(monkeypatch):
    col = _FakeCol(fail_on="query")
    monkeypatch.setattr(ks, "_get_collection", lambda *a, **k: col)
    monkeypatch.setattr(ks, "embed", lambda texts, backend=None: [[0.1, 0.2, 0.3]])
    monkeypatch.setattr(ks, "resolve_backend", lambda: "hash")
    with pytest.raises(ks.KnowledgeStoreError, match="检索失败"):
        ks.retrieve("alice", "问题")


def test_retrieve_maps_hits(monkeypatch):
    col = _FakeCol()
    monkeypatch.setattr(ks, "_get_collection", lambda *a, **k: col)
    monkeypatch.setattr(ks, "embed", lambda texts, backend=None: [[0.1, 0.2, 0.3]])
    monkeypatch.setattr(ks, "resolve_backend", lambda: "hash")
    hits = ks.retrieve("alice", "问题", top_k=3)
    assert hits and hits[0]["text"] == "片段"
    assert hits[0]["score"] is not None


# ---------------------------------------------------------------------------
# routers/knowledge
# ---------------------------------------------------------------------------
@pytest.fixture
def kb_client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "kb.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    app = FastAPI()
    app.include_router(knowledge_router.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "alice"}
    return TestClient(app)


@pytest.mark.parametrize(
    "exc,status",
    [
        (ks.KnowledgeDependencyError("缺依赖"), 503),
        (ks.KnowledgeValidationError("非法集合"), 400),
        (ks.KnowledgeEmbeddingError("模型不可用"), 502),
        # 向量库写失败是暂时性故障：503 + 可重试文案，不是「项目有错误」
        (ks.KnowledgeStoreError("写库失败"), 503),
        (RuntimeError("未知"), 500),
    ],
)
def test_raise_for_maps_exception_types(exc, status):
    with pytest.raises(HTTPException) as info:
        knowledge_router._raise_for(exc)
    assert info.value.status_code == status
    if status == 500:
        assert info.value.detail == "项目有错误，请联系管理员"
    elif status == 503 and isinstance(exc, ks.KnowledgeStoreError):
        assert info.value.detail == "知识库暂时不可用，请稍后重试"


def test_upload_rejects_oversized_file(kb_client, monkeypatch):
    monkeypatch.setattr(ks, "max_file_bytes", lambda: 4)
    r = kb_client.post(
        "/v1/knowledge/upload",
        files={"file": ("a.txt", b"0123456789", "text/plain")},
        data={"collection": "default"},
    )
    assert r.status_code == 400
    assert "文件大小超出限制" in r.json()["detail"]


def test_upload_passes_http_exception_through(kb_client, monkeypatch):
    def boom(name):
        raise HTTPException(status_code=418, detail="自定义拒绝")

    monkeypatch.setattr(knowledge_router.svc, "normalize_collection", boom)
    r = kb_client.post(
        "/v1/knowledge/upload",
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={"collection": "default"},
    )
    assert r.status_code == 418


def test_knowledge_chat_passes_http_exception_through(kb_client, monkeypatch):
    def boom(name):
        raise HTTPException(status_code=409, detail="冲突")

    monkeypatch.setattr(knowledge_router.svc, "normalize_collection", boom)
    r = kb_client.post("/v1/knowledge/chat", json={"question": "问题"})
    assert r.status_code == 409


def test_knowledge_chat_maps_service_error(kb_client, monkeypatch):
    monkeypatch.setattr(
        knowledge_router.svc, "normalize_collection", lambda name: "default"
    )
    monkeypatch.setattr(
        knowledge_router.svc, "retrieve",
        lambda *a, **k: (_ for _ in ()).throw(ks.KnowledgeStoreError("读库失败")),
    )
    r = kb_client.post("/v1/knowledge/chat", json={"question": "问题"})
    assert r.status_code == 503
    assert r.json()["detail"] == "知识库暂时不可用，请稍后重试"


# ---------------------------------------------------------------------------
# routers/homework：OCR
# ---------------------------------------------------------------------------
@pytest.fixture
def hw_client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "hw.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    app = FastAPI()
    app.include_router(hw.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "alice"}
    return TestClient(app)


def test_ocr_accepts_data_uri(hw_client, monkeypatch):
    seen = {}

    async def fake_recognize(data, mime="image/jpeg"):
        seen["bytes"] = data
        seen["mime"] = mime
        return {"ok": True, "provider": "baidu", "text": "识别文本", "segments": []}

    monkeypatch.setattr(hw, "recognize_image", fake_recognize)
    payload = base64.b64encode(b"PNGDATA").decode()
    r = hw_client.post("/v1/ocr", json={
        "image_base64": f"data:image/png;base64,{payload}", "mime_type": "image/png",
    })
    assert r.status_code == 200
    assert seen["bytes"] == b"PNGDATA" and seen["mime"] == "image/png"
    assert r.json()["text"] == "识别文本"


def test_ocr_rejects_invalid_base64(hw_client):
    r = hw_client.post("/v1/ocr", json={"image_base64": "!!!not base64!!!"})
    assert r.status_code == 400
    assert "base64" in r.json()["detail"]


def test_ocr_rejects_empty_image(hw_client):
    r = hw_client.post("/v1/ocr", json={"image_base64": ""})
    assert r.status_code == 400
    assert "为空" in r.json()["detail"]


def test_ocr_rejects_oversized_image(hw_client):
    big = base64.b64encode(b"x" * (10 * 1024 * 1024 + 1)).decode()
    r = hw_client.post("/v1/ocr", json={"image_base64": big})
    assert r.status_code == 413


def test_ocr_maps_recognizer_failure(hw_client, monkeypatch):
    async def fake_recognize(data, mime="image/jpeg"):
        return {"ok": False, "error": "上游超时"}

    monkeypatch.setattr(hw, "recognize_image", fake_recognize)
    r = hw_client.post("/v1/ocr", json={
        "image_base64": base64.b64encode(b"img").decode(),
    })
    assert r.status_code == 502
    assert "上游超时" in r.json()["detail"]


def test_create_python_project_reports_failure(hw_client, monkeypatch):
    monkeypatch.setattr(database, "create_python_project", lambda *a, **k: None)
    r = hw_client.post("/v1/python/projects", json={"name": "demo"})
    assert r.status_code == 500
    assert "创建项目失败" in r.json()["detail"]
