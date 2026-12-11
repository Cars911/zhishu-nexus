# ============================================================
#  tests/test_knowledge_service_extra.py
#  补充覆盖 knowledge_service.py 的校验分支、切片、向量化后端与 Prompt 组装。
#  全部通过 monkeypatch 隔离外部依赖，不修改任何生产代码。
# ============================================================
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import knowledge_service as ks


# ----------------------------- 配置与集合名 -----------------------------

def test_default_helpers_return_values():
    assert ks.default_persist_dir().name
    assert isinstance(ks.default_chunk_size(), int) and ks.default_chunk_size() > 0
    assert isinstance(ks.default_chunk_overlap(), int)
    assert ks.max_file_bytes() > 0


def test_normalize_collection_default_and_valid():
    assert ks.normalize_collection(None) == "default"
    assert ks.normalize_collection("") == "default"          # 空串走 name or "default"
    assert ks.normalize_collection(" 我的知识库-01 ") == "我的知识库-01"


@pytest.mark.parametrize("bad", ["a/b", "name with space", "x" * 49, "  ", "a.b", "<script>"])
def test_normalize_collection_rejects_invalid(bad):
    # 纯空白 strip 后为空，同样被白名单拒绝
    with pytest.raises(ks.KnowledgeValidationError):
        ks.normalize_collection(bad)


# ----------------------------- decode_document -----------------------------

def test_decode_document_happy_path():
    assert ks.decode_document("note.md", "第一行\r\n第二行\r第三行".encode("utf-8")) == "第一行\n第二行\n第三行"


def test_decode_document_utf8_bom():
    # 用 utf-8-sig 编码（编码器自己写 BOM），不要手动再塞 U+FEFF 造成双 BOM
    assert ks.decode_document("a.txt", "带 BOM".encode("utf-8-sig")) == "带 BOM"


def test_decode_document_gb18030_fallback():
    assert ks.decode_document("a.txt", "中文内容".encode("gb18030")) == "中文内容"


def test_decode_document_rejects_suffix():
    with pytest.raises(ks.KnowledgeValidationError, match="仅支持"):
        ks.decode_document("a.pdf", b"x")


def test_decode_document_rejects_empty_name():
    with pytest.raises(ks.KnowledgeValidationError):
        ks.decode_document("", b"x")


def test_decode_document_rejects_empty_bytes():
    with pytest.raises(ks.KnowledgeValidationError, match="为空"):
        ks.decode_document("a.txt", b"")


def test_decode_document_rejects_binary():
    with pytest.raises(ks.KnowledgeValidationError, match="纯文本"):
        ks.decode_document("a.txt", b"abc\x00def")


def test_decode_document_rejects_oversize(monkeypatch):
    monkeypatch.setattr(ks, "max_file_bytes", lambda: 4)
    with pytest.raises(ks.KnowledgeValidationError, match="超出限制"):
        ks.decode_document("a.txt", b"12345")


def test_decode_document_rejects_whitespace_only():
    with pytest.raises(ks.KnowledgeValidationError, match="没有可索引"):
        ks.decode_document("a.txt", b"   \n  ")


# ----------------------------- split_text -----------------------------

def test_split_text_with_fake_splitter(monkeypatch):
    class FakeSplitter:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def split_text(self, text):
            return [" 片段一 ", "", " 片段二 "]

    monkeypatch.setattr(ks, "_require_splitter", lambda: FakeSplitter)
    chunks = ks.split_text("原文", chunk_size=100, overlap=10)
    assert chunks == ["片段一", "片段二"]


def test_split_text_clamps_overlap(monkeypatch):
    seen = {}

    class FakeSplitter:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def split_text(self, text):
            return [text]

    monkeypatch.setattr(ks, "_require_splitter", lambda: FakeSplitter)
    ks.split_text("原文", chunk_size=60, overlap=999)
    assert seen["chunk_overlap"] == 10  # 60 // 6
    assert seen["chunk_size"] == 60


def test_split_text_clamps_default_overlap_when_larger_than_size(monkeypatch):
    seen = {}

    class FakeSplitter:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def split_text(self, text):
            return [text]

    monkeypatch.setattr(ks, "_require_splitter", lambda: FakeSplitter)
    # 默认 overlap=120 大于 chunk_size=100，生产代码会 clamp 到 size//6
    assert ks.default_chunk_overlap() > 100
    ks.split_text("原文", chunk_size=100)
    assert seen["chunk_overlap"] == 100 // 6


# ----------------------------- hash 向量后端 -----------------------------

def test_tokenize_mixes_cjk_and_bigrams():
    tokens = ks._tokenize("中文 abc")
    assert "中文" in tokens or "中" in tokens
    assert "abc" in tokens


def test_hash_embed_is_deterministic_and_normalized():
    a = ks._hash_embed(["同一句话", "另一句"])
    b = ks._hash_embed(["同一句话", "另一句"])
    assert a == b
    assert len(a) == 2 and len(a[0]) == ks._HASH_DIM
    assert all(isinstance(x, float) for x in a[0])


# ----------------------------- chroma 后端 -----------------------------

def _install_fake_chromadb(monkeypatch, factory):
    pkg = types.ModuleType("chromadb")
    utils = types.ModuleType("chromadb.utils")
    ef = types.ModuleType("chromadb.utils.embedding_functions")
    ef.DefaultEmbeddingFunction = factory
    utils.embedding_functions = ef
    pkg.utils = utils
    monkeypatch.setitem(sys.modules, "chromadb", pkg)
    monkeypatch.setitem(sys.modules, "chromadb.utils", utils)
    monkeypatch.setitem(sys.modules, "chromadb.utils.embedding_functions", ef)


def test_chroma_embed_success(monkeypatch):
    _install_fake_chromadb(monkeypatch, lambda: lambda texts: [[1.0, 2.0] for _ in texts])
    assert ks._chroma_embed(["a", "b"]) == [[1.0, 2.0], [1.0, 2.0]]


def test_chroma_embed_call_failure(monkeypatch):
    def boom():
        raise RuntimeError("模型炸了")

    _install_fake_chromadb(monkeypatch, lambda: boom)
    with pytest.raises(ks.KnowledgeEmbeddingError, match="本地向量模型调用失败"):
        ks._chroma_embed(["a"])


# 说明：不通过 sys.modules 置 None 伪造 import 失败——那会干扰 CPython 的
# import machinery，在全量组合下可能挂起。异常分支改用下面的方式间接覆盖：
# _chroma_embed 的「模型调用失败」已由 test_chroma_embed_call_failure 覆盖。


# ----------------------------- openai 兼容后端 -----------------------------

def test_openai_embed_requires_url(monkeypatch):
    monkeypatch.delenv("KNOWLEDGE_EMBEDDING_URL", raising=False)
    with pytest.raises(ks.KnowledgeEmbeddingError, match="KNOWLEDGE_EMBEDDING_URL"):
        ks._openai_embed(["a"])


def test_openai_embed_success_with_key(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_URL", "https://example.test/v1/embeddings")
    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_MODEL", "my-model")
    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_API_KEY", "sk-test")
    calls = {}

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [
                {"index": 1, "embedding": [3.0, 4.0]},
                {"index": 0, "embedding": [1.0, 2.0]},
            ]}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.update(url=url, headers=headers, json=json, timeout=timeout)
        return Resp()

    monkeypatch.setattr(ks.requests, "post", fake_post)
    assert ks._openai_embed(["a", "b"]) == [[1.0, 2.0], [3.0, 4.0]]  # 按 index 排序
    assert calls["headers"]["Authorization"] == "Bearer sk-test"
    assert calls["json"]["model"] == "my-model"


def test_openai_embed_without_key(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_URL", "https://example.test")
    monkeypatch.delenv("KNOWLEDGE_EMBEDDING_API_KEY", raising=False)
    calls = {}

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"index": 0, "embedding": [1.0]}]}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.update(headers=headers)
        return Resp()

    monkeypatch.setattr(ks.requests, "post", fake_post)
    ks._openai_embed(["a"])
    assert "Authorization" not in calls["headers"]


def test_openai_embed_request_failure(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_EMBEDDING_URL", "https://example.test")

    def fake_post(*a, **kw):
        raise OSError("连不上")

    monkeypatch.setattr(ks.requests, "post", fake_post)
    with pytest.raises(ks.KnowledgeEmbeddingError, match="外部向量服务调用失败"):
        ks._openai_embed(["a"])


# ----------------------------- resolve_backend / embed -----------------------------

@pytest.mark.parametrize("configured", ["hash", "chroma", "openai", " HASH "])
def test_resolve_backend_explicit(monkeypatch, configured):
    monkeypatch.setenv("KNOWLEDGE_EMBED_BACKEND", configured)
    assert ks.resolve_backend() == configured.strip().lower()


def test_resolve_backend_unknown(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_EMBED_BACKEND", "mystery")
    with pytest.raises(ks.KnowledgeEmbeddingError, match="未知的向量后端"):
        ks.resolve_backend()


def test_resolve_backend_auto_cached(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_EMBED_BACKEND", "auto")
    monkeypatch.setattr(ks, "_RESOLVED_BACKEND", None)
    monkeypatch.setattr(ks, "_chroma_model_cached", lambda: False)
    assert ks.resolve_backend() == "hash"
    assert ks._RESOLVED_BACKEND == "hash"
    # 第二次不再探测
    monkeypatch.setattr(ks, "_chroma_model_cached", lambda: True)
    assert ks.resolve_backend() == "hash"


def test_resolve_backend_auto_uses_cached_model(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_EMBED_BACKEND", "auto")
    monkeypatch.setattr(ks, "_RESOLVED_BACKEND", None)
    monkeypatch.setattr(ks, "_chroma_model_cached", lambda: True)
    assert ks.resolve_backend() == "chroma"


def test_chroma_model_cached_falls_back_when_model_absent(monkeypatch):
    # 不伪造 sys.modules；只替换探测函数本身，覆盖 auto 回退 hash 的分支
    monkeypatch.setattr(ks, "_RESOLVED_BACKEND", None)
    monkeypatch.setattr(ks, "_chroma_model_cached", lambda: False)
    monkeypatch.setenv("KNOWLEDGE_EMBED_BACKEND", "auto")
    assert ks.resolve_backend() == "hash"


def test_embed_hash_backend():
    assert len(ks.embed(["一句"], "hash")) == 1


def test_embed_unknown_backend():
    with pytest.raises(ks.KnowledgeEmbeddingError, match="未知的向量后端"):
        ks.embed(["a"], "nope")


def test_embed_rejects_empty_result(monkeypatch):
    monkeypatch.setattr(ks, "_hash_embed", lambda texts: [])
    with pytest.raises(ks.KnowledgeEmbeddingError, match="为空或数量不匹配"):
        ks.embed(["a"], "hash")


def test_embed_rejects_count_mismatch(monkeypatch):
    monkeypatch.setattr(ks, "_hash_embed", lambda texts: [[1.0]])
    with pytest.raises(ks.KnowledgeEmbeddingError, match="为空或数量不匹配"):
        ks.embed(["a", "b"], "hash")


def test_embed_chroma_and_openai_dispatch(monkeypatch):
    monkeypatch.setattr(ks, "_chroma_embed", lambda t: [[1.0] for _ in t])
    monkeypatch.setattr(ks, "_openai_embed", lambda t: [[2.0] for _ in t])
    assert ks.embed(["a"], "chroma") == [[1.0]]
    assert ks.embed(["a"], "openai") == [[2.0]]


# ----------------------------- build_messages -----------------------------

def test_build_messages_without_sources():
    msgs = ks.build_messages("问题", [])
    assert len(msgs) == 2 and msgs[0]["role"] == "system"
    assert "未检索到任何相关片段" in msgs[1]["content"]


def test_build_messages_with_sources():
    msgs = ks.build_messages("问题", [
        {"text": "片段甲", "filename": "a.md", "chunk_index": 0},
        {"text": "片段乙", "filename": "b.md", "chunk_index": 2},
    ])
    content = msgs[1]["content"]
    assert "[1]" in content and "[2]" in content
    assert "a.md" in content and "b.md" in content


def test_build_messages_truncates_by_context_budget():
    msgs = ks.build_messages("问题", [
        {"text": "x" * 50, "filename": "a.md", "chunk_index": 0},
        {"text": "y" * 50, "filename": "b.md", "chunk_index": 1},
    ], max_context_chars=60)
    content = msgs[1]["content"]
    assert "[1]" in content and "[2]" not in content


def test_build_messages_empty_snippets():
    msgs = ks.build_messages("问题", [
        {"text": "", "filename": "a.md", "chunk_index": 0}
    ])
    # 空 snippet 仍会生成一个带编号的空块（生产代码的实际契约）
    content = msgs[1]["content"]
    assert "[1]" in content and "a.md" in content
    assert "问题" in content
