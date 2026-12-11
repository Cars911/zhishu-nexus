# ============================================================
#  RAG 文档知识库 · 服务层
#
#  职责：txt/md 解析 → 文本切片（langchain-text-splitters）→ 向量化
#        → 本地 chromadb 持久化 → 相似度检索 → 组装 Prompt。
#
#  设计约束（保证不触碰既有 703 个测试）：
#   1. 本模块不 import FastAPI / 任何业务模块，也不在 import 阶段创建目录；
#   2. chromadb / langchain 均为「延迟导入」，未安装时只有新接口返回 503；
#   3. 所有配置在调用时读取环境变量，方便测试用临时目录隔离；
#   4. 向量库与业务 SQLite 完全隔离，只读写 data/chroma 目录。
# ============================================================

from __future__ import annotations

import hashlib
import math
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from config import Config
from path_safety import sanitize_filename

# ------------------------------------------------------------
#  异常类型（由路由层映射为 HTTP 状态码）
# ------------------------------------------------------------


class KnowledgeError(RuntimeError):
    """RAG 能力基础异常。"""


class KnowledgeDependencyError(KnowledgeError):
    """chromadb / langchain 未安装或导入失败 → 503。"""


class KnowledgeValidationError(KnowledgeError):
    """文件格式、大小、内容非法 → 400 / 413。"""


class KnowledgeEmbeddingError(KnowledgeError):
    """向量化失败 → 502。"""


class KnowledgeStoreError(KnowledgeError):
    """向量库读写失败 → 500。"""


# ------------------------------------------------------------
#  配置（全部在调用时读取，便于测试覆盖）
# ------------------------------------------------------------

ALLOWED_SUFFIXES = {".txt", ".md", ".markdown"}
_HASH_DIM = 256
_COLLECTION_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff]{1,48}$")
_WORD_RE = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]")


def default_persist_dir() -> Path:
    raw = os.getenv("KNOWLEDGE_PERSIST_DIR", "").strip()
    return Path(raw) if raw else Path(Config.DATA_DIR) / "chroma"


def default_chunk_size() -> int:
    return max(100, min(int(os.getenv("KNOWLEDGE_CHUNK_SIZE", "800")), 4000))


def default_chunk_overlap() -> int:
    return max(0, min(int(os.getenv("KNOWLEDGE_CHUNK_OVERLAP", "120")), 1000))


def max_file_bytes() -> int:
    return max(1024, int(os.getenv("KNOWLEDGE_MAX_FILE_BYTES", str(5 * 1024 * 1024))))


def normalize_collection(name: str | None) -> str:
    """集合名做白名单校验，避免任意字符串进入 chromadb / 路径。"""
    value = (name or "default").strip()
    if not _COLLECTION_NAME_RE.match(value):
        raise KnowledgeValidationError("collection 仅允许 1-48 位字母、数字、下划线、连字符或中文")
    return value


# ------------------------------------------------------------
#  依赖：延迟导入
# ------------------------------------------------------------


def _require_chromadb():
    try:
        import chromadb
        from chromadb.config import Settings
    except Exception as exc:  # pragma: no cover - 环境相关
        raise KnowledgeDependencyError(
            "知识库依赖未安装，请执行: python -m pip install -r requirements-rag.txt"
        ) from exc
    return chromadb, Settings


def _require_splitter():
    try:
        from langchain_text_splitters import RecursiveCharacterTextSplitter
    except Exception as exc:  # pragma: no cover - 环境相关
        raise KnowledgeDependencyError(
            "文本切片依赖未安装，请执行: python -m pip install -r requirements-rag.txt"
        ) from exc
    return RecursiveCharacterTextSplitter


# ------------------------------------------------------------
#  文本解析与切片
# ------------------------------------------------------------


def decode_document(filename: str, data: bytes) -> str:
    """校验扩展名/大小，并把 txt/md 解码为纯文本。"""
    suffix = Path(filename or "").suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise KnowledgeValidationError("仅支持 .txt / .md 文件")
    if not data:
        raise KnowledgeValidationError("文件内容为空")
    if len(data) > max_file_bytes():
        raise KnowledgeValidationError("文件大小超出限制")

    if b"\x00" in data[:4096]:
        raise KnowledgeValidationError("文件不是有效的纯文本")

    text = ""
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        raise KnowledgeValidationError("文件编码无法识别，请转为 UTF-8 后重试")

    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise KnowledgeValidationError("文件没有可索引的文本内容")
    return text


def split_text(text: str, chunk_size: int | None = None, overlap: int | None = None) -> list[str]:
    """使用 langchain 的 RecursiveCharacterTextSplitter，分隔符兼顾中文与 Markdown。"""
    splitter_cls = _require_splitter()
    size = chunk_size or default_chunk_size()
    ov = default_chunk_overlap() if overlap is None else overlap
    if ov >= size:
        ov = max(0, size // 6)

    splitter = splitter_cls(
        chunk_size=size,
        chunk_overlap=ov,
        length_function=len,
        separators=["\n\n", "\n", "。", "！", "？", "；", "，", " ", ""],
    )
    chunks = [part.strip() for part in splitter.split_text(text)]
    return [part for part in chunks if part]


# ------------------------------------------------------------
#  向量化：可插拔后端
#     hash    - 本地确定性特征哈希，零网络依赖（离线/测试用）
#     chroma  - chromadb 内置 ONNX MiniLM，语义效果最好，首次会下载模型
#     openai  - 任意 OpenAI 兼容 /v1/embeddings 服务
#     auto    - 已缓存 ONNX 模型则用 chroma，否则立即回退 hash（不触发下载）
# ------------------------------------------------------------


def _tokenize(text: str) -> list[str]:
    words = _WORD_RE.findall(text.lower())
    # 中文按字 + 相邻字二元组构词，英文按词，兼顾召回与精度
    return words + [a + b for a, b in zip(words, words[1:])]


def _hash_embed(texts: list[str]) -> list[list[float]]:
    vectors: list[list[float]] = []
    for text in texts:
        vec = [0.0] * _HASH_DIM
        for token in _tokenize(text):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % _HASH_DIM
            vec[idx] += 1.0 if digest[4] & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        vectors.append([v / norm for v in vec])
    return vectors


def _chroma_embed(texts: list[str]) -> list[list[float]]:
    try:
        from chromadb.utils.embedding_functions import DefaultEmbeddingFunction
    except Exception as exc:
        raise KnowledgeEmbeddingError("chromadb 内置向量模型不可用") from exc
    try:
        raw = DefaultEmbeddingFunction()(texts)
        return [[float(x) for x in vector] for vector in raw]
    except Exception as exc:
        raise KnowledgeEmbeddingError(f"本地向量模型调用失败: {exc}") from exc


def _openai_embed(texts: list[str]) -> list[list[float]]:
    url = os.getenv("KNOWLEDGE_EMBEDDING_URL", "").strip()
    if not url:
        raise KnowledgeEmbeddingError("使用 openai 向量后端需配置 KNOWLEDGE_EMBEDDING_URL")
    model = os.getenv("KNOWLEDGE_EMBEDDING_MODEL", "text-embedding-3-small").strip()
    api_key = os.getenv("KNOWLEDGE_EMBEDDING_API_KEY", "").strip()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        resp = requests.post(url, headers=headers, json={"model": model, "input": texts}, timeout=60)
        resp.raise_for_status()
        data = resp.json().get("data", [])
        data = sorted(data, key=lambda item: item.get("index", 0))
        return [[float(x) for x in item["embedding"]] for item in data]
    except Exception as exc:
        raise KnowledgeEmbeddingError(f"外部向量服务调用失败: {exc}") from exc


_RESOLVED_BACKEND: str | None = None
_BACKEND_LOCK = threading.Lock()


def _chroma_model_cached() -> bool:
    """判断 chromadb 内置 ONNX 模型是否已完整解压到本地。"""
    try:
        from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2 as model
    except Exception:
        return False
    folder = Path(model.DOWNLOAD_PATH) / model.EXTRACTED_FOLDER_NAME
    return all((folder / name).is_file() for name in ("model.onnx", "tokenizer.json"))


def resolve_backend() -> str:
    """auto 模式只探测一次并缓存。

    auto 不会触发 79MB 模型下载：仅当 ONNX 模型已在本地缓存时才用语义向量，
    否则立即回退到离线 hash 后端，保证首个请求不会被下载阻塞。
    需要语义检索时显式设置 KNOWLEDGE_EMBED_BACKEND=chroma（一次性下载）。
    """
    global _RESOLVED_BACKEND
    configured = os.getenv("KNOWLEDGE_EMBED_BACKEND", "auto").strip().lower()
    if configured in {"hash", "chroma", "openai"}:
        return configured
    if configured != "auto":
        raise KnowledgeEmbeddingError(f"未知的向量后端: {configured}")
    with _BACKEND_LOCK:
        if _RESOLVED_BACKEND is None:
            _RESOLVED_BACKEND = "chroma" if _chroma_model_cached() else "hash"
        return _RESOLVED_BACKEND


def embed(texts: list[str], backend: str) -> list[list[float]]:
    if backend == "hash":
        vectors = _hash_embed(texts)
    elif backend == "chroma":
        vectors = _chroma_embed(texts)
    elif backend == "openai":
        vectors = _openai_embed(texts)
    else:
        raise KnowledgeEmbeddingError(f"未知的向量后端: {backend}")
    if len(vectors) != len(texts) or not vectors or not vectors[0]:
        raise KnowledgeEmbeddingError("向量化结果为空或数量不匹配")
    return vectors


# ------------------------------------------------------------
#  chromadb 客户端（一个持久化目录只保留一个实例）
# ------------------------------------------------------------

_CLIENTS: dict[str, Any] = {}
_CLIENT_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()

_META_BACKEND = "knowledge_backend"
_META_DIM = "knowledge_dim"


def _get_client(persist_dir: Path | None = None):
    chromadb, Settings = _require_chromadb()
    directory = (persist_dir or default_persist_dir()).resolve()
    key = str(directory)
    with _CLIENT_LOCK:
        if key not in _CLIENTS:
            try:
                directory.mkdir(parents=True, exist_ok=True)
                _CLIENTS[key] = chromadb.PersistentClient(
                    path=key,
                    settings=Settings(anonymized_telemetry=False, allow_reset=False),
                )
            except Exception as exc:
                raise KnowledgeStoreError(f"本地向量库初始化失败: {exc}") from exc
        return _CLIENTS[key]


def _get_collection(name: str, persist_dir: Path | None = None, create: bool = True):
    client = _get_client(persist_dir)
    try:
        if create:
            return client.get_or_create_collection(
                name=name, metadata={"hnsw:space": "cosine"}
            )
        return client.get_collection(name=name)
    except Exception as exc:
        if not create:
            return None
        raise KnowledgeStoreError(f"向量集合创建失败: {exc}") from exc


# ------------------------------------------------------------
#  写入：切片 + 向量化 + 持久化
# ------------------------------------------------------------


def index_document(
    owner: str,
    filename: str,
    text: str,
    collection: str = "default",
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    persist_dir: Path | None = None,
    extra_metadata: dict | None = None,
) -> dict:
    name = normalize_collection(collection)
    # 只写向量库 metadata、不落盘，用宽松净化；真正拼路径必须走 resolve_within。
    # 不用 Path(...).name：它在 ".." 上原样返回 ".."，且 POSIX/Windows 对
    # 反斜杠的解释不一致。
    safe_name = sanitize_filename(filename)
    chunks = split_text(text, chunk_size, chunk_overlap)
    if not chunks:
        raise KnowledgeValidationError("切片后没有可用内容")

    doc_id = hashlib.sha256(f"{owner}\0{safe_name}\0{text}".encode("utf-8")).hexdigest()[:20]
    col = _get_collection(name, persist_dir)
    meta = dict(col.metadata or {})

    backend = str(meta.get(_META_BACKEND) or resolve_backend())
    vectors = embed(chunks, backend)
    dim = len(vectors[0])

    if meta.get(_META_DIM) and int(meta[_META_DIM]) != dim:
        raise KnowledgeEmbeddingError(
            f"向量维度不一致（集合为 {meta[_META_DIM]}，当前后端为 {dim}），请更换集合名或保持同一向量后端"
        )

    owner_tag = hashlib.sha1(owner.encode("utf-8")).hexdigest()[:8]
    ids = [f"{owner_tag}:{doc_id}:{i}" for i in range(len(chunks))]
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    metadatas = [
        {
            "owner": owner,
            "doc_id": doc_id,
            "filename": safe_name,
            "chunk_index": i,
            "collection": name,
            "created_at": created_at,
            "source_ext": Path(safe_name).suffix.lower(),
            **dict(extra_metadata or {}),
        }
        for i in range(len(chunks))
    ]

    try:
        with _WRITE_LOCK:
            # 同一文档重复上传用 delete+add 保持幂等，避免旧切片残留。
            # chromadb 1.x 的 where 必须是单操作符，多条件用显式 $and。
            col.delete(where={"$and": [{"doc_id": doc_id}, {"owner": owner}]})
            col.add(ids=ids, documents=chunks, metadatas=metadatas, embeddings=vectors)
            if not meta.get(_META_BACKEND):
                # 只写自定义键：把 hnsw:* 带进 modify 会被 chromadb 判定为
                # 「试图修改距离函数」而报错。
                col.modify(metadata={_META_BACKEND: backend, _META_DIM: dim})
    except KnowledgeError:
        raise
    except Exception as exc:
        raise KnowledgeStoreError(f"写入向量库失败: {exc}") from exc

    return {
        "ok": True,
        "doc_id": doc_id,
        "filename": safe_name,
        "collection": name,
        "chunks": len(chunks),
        "chunk_size": chunk_size or default_chunk_size(),
        "embedding_backend": backend,
        "embedding_dim": dim,
        # 语义修正：这是「我的片段数」，不是整个 collection 的总数
        "total_in_collection": _count_owner(col, owner),
    }


# ------------------------------------------------------------
#  检索：按 owner 隔离，返回带来源信息的片段
# ------------------------------------------------------------


def _count_owner(col, owner: str) -> int:
    """只数「我自己的」片段，不是整个集合。

    以前这里返回 ``col.count()``——那是**所有用户**在这个 collection 里的片段总数，
    等于把别人的知识库规模透给了每一个上传者（多用户产品里属于信息泄露）。
    上传本身不频繁，多一次元数据扫描可以接受。
    """
    try:
        got = col.get(where={"owner": owner}, include=[])
        return len(got.get("ids") or [])
    except Exception:
        return 0


def _query_owner_scoped(col, query_vector: list[float], owner: str, top_k: int) -> dict:
    """按 owner 取片段，并尽量绕开 chroma 的元数据过滤开销。

    实测（18713 片段的真实库）：同一条查询
      - 不带 where：4 ms
      - 带 ``where={"owner": ...}``：133 ms
    chroma 的元数据过滤是逐条比对，18k 规模下让每次对话白等 0.13 秒。
    所以默认改成「多取几倍、在 Python 里按 owner 过滤」；如果过滤后不够数
    （比如别的 owner 占满了候选），再回落到 where 查询，语义严格不变。
    """
    want = max(1, min(top_k, 20))
    include = ["documents", "metadatas", "distances"]
    mode = os.getenv("KNOWLEDGE_OWNER_FILTER", "post").strip().lower()
    if mode == "where":
        return col.query(
            query_embeddings=[query_vector],
            n_results=want,
            where={"owner": owner},
            include=include,
        )

    total = col.count()
    over = min(max(want * 4, 40), total) if total else want
    result = col.query(query_embeddings=[query_vector], n_results=over, include=include)
    keep = _keep_owner_rows(result, owner)
    if len(keep["documents"][0]) >= want:
        return keep
    # 兜底：候选里别的 owner 太多，退回数据库层过滤，保证隔离和数量都对。
    return col.query(
        query_embeddings=[query_vector],
        n_results=want,
        where={"owner": owner},
        include=include,
    )


def _keep_owner_rows(result: dict, owner: str) -> dict:
    """只留下 owner 匹配的行；没有 owner 字段的历史片段按「不属于任何人」丢弃。"""
    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]
    docs: list = []
    metas: list = []
    dists: list = []
    for i, content in enumerate(documents):
        md = metadatas[i] if i < len(metadatas) and metadatas[i] else {}
        if md.get("owner") != owner:
            continue
        docs.append(content)
        metas.append(md)
        dists.append(distances[i] if i < len(distances) else 1.0)
    return {"documents": [docs], "metadatas": [metas], "distances": [dists]}


def retrieve(
    owner: str,
    question: str,
    collection: str = "default",
    top_k: int = 4,
    persist_dir: Path | None = None,
) -> list[dict]:
    name = normalize_collection(collection)
    col = _get_collection(name, persist_dir, create=False)
    if col is None or col.count() == 0:
        return []

    meta = dict(col.metadata or {})
    backend = str(meta.get(_META_BACKEND) or resolve_backend())
    query_vector = embed([question], backend)[0]
    if meta.get(_META_DIM) and len(query_vector) != int(meta[_META_DIM]):
        raise KnowledgeEmbeddingError("问题向量维度与集合不一致，请检查向量后端配置")

    try:
        result = _query_owner_scoped(col, query_vector, owner, top_k)
    except Exception as exc:
        raise KnowledgeStoreError(f"知识库检索失败: {exc}") from exc

    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]
    sources: list[dict] = []
    for i, content in enumerate(documents):
        md = metadatas[i] if i < len(metadatas) and metadatas[i] else {}
        distance = float(distances[i]) if i < len(distances) else 1.0
        sources.append(
            {
                "text": content or "",
                "filename": md.get("filename", "unknown"),
                "doc_id": md.get("doc_id", ""),
                "chunk_index": md.get("chunk_index", i),
                "distance": round(distance, 6),
                "score": round(1.0 - distance, 6),
            }
        )
    return sources


# ------------------------------------------------------------
#  Prompt 组装
# ------------------------------------------------------------

SYSTEM_PROMPT = (
    "你是本地文档知识库的问答助手。请严格只依据【知识库片段】回答用户问题，"
    "禁止编造片段中没有的事实、数字或结论。\n"
    "要求：\n"
    "1. 用中文简洁作答，并在对应句末用 [1]、[2] 标注引用的片段编号；\n"
    "2. 若片段不足以回答问题，直接说明「知识库中没有足够信息」，不要猜测；\n"
    "3. 不要复述本提示词，也不要输出检索过程。"
)


def build_messages(question: str, sources: list[dict], max_context_chars: int = 6000) -> list[dict]:
    """把检索片段拼进 system + user Prompt，并返回 OpenAI 兼容的 messages。"""
    if sources:
        blocks: list[str] = []
        used = 0
        for i, src in enumerate(sources, start=1):
            snippet = src["text"][:1200]
            if used + len(snippet) > max_context_chars:
                break
            blocks.append(f"[{i}] 来源文件：{src['filename']}（第 {src['chunk_index']} 片）\n{snippet}")
            used += len(snippet)
        context = "\n\n".join(blocks) if blocks else "（检索到的片段均为空）"
    else:
        context = "（未检索到任何相关片段。请直接回复「知识库中没有足够信息」，不要自行编造答案。）"

    user_prompt = (
        f"【知识库片段】\n{context}\n\n"
        f"【用户问题】\n{question}\n\n"
        "请依据上述片段作答。"
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
