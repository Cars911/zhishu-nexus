#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""历史对话 -> ChromaDB 向量索引（个人记忆 RAG 的离线建库工具）。

用法
----
    # 1) 先确认归属：语料按 uid 隔离，必须显式指定拥有者
    python scripts/build_rag_index.py --username admin123 --rebuild
    python scripts/build_rag_index.py --uid NX_BMPtuuMNycaIRJM4 --limit 20 --dry-run

    # 2) 检索冒烟测试（不重建索引）
    python scripts/build_rag_index.py --username admin123 --query "长葛二高分数线"

    # 3) 在代码里接入（服务层唯一入口）
    from services.past_memory import search_past_memory
    hits = search_past_memory("……", uid=current_user["uid"])

要点
----
* 清洗规则与 export_finetune_data.py 完全同源（直接复用 iter_clean_pairs），
  不会把思维链 / 搜索结果 / 报错 / 敏感信息写进向量库。
* 向量库复用 ai-backend/knowledge_service.py：chromadb + 本地确定性
  hash 向量（默认，零网络依赖）。需要语义检索时设 --backend chroma。
* 每个 chunk 的 metadata.owner 就是 uid，检索强制 where owner=uid，
  不存在跨用户读取的可能。
* 613MB 导出物里约 1000 个 webp 图片与 zip 副本没有文本，不参与建库；
  真正可索引的是 1243 个会话 JSON 中的约 1500 万字符问答正文。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "ai-backend"
SCRIPTS = ROOT / "scripts"

DEFAULT_SOURCE = ROOT / "文档" / "deepseek_data-2026-11-21" / "chat_sessions"
DEFAULT_USERS_DB = BACKEND / "data" / "users.db"
UID_RE = re.compile(r"^NX_[0-9A-Za-z]{16}$")


@contextmanager
def _backend_path() -> Iterator[None]:
    """只在真正需要导入后端模块时临时加 ai-backend 到 sys.path。

    根目录的 ``tests/`` 与 ``ai-backend/tests/`` 可能在同一个 pytest 进程里
    收集：根目录有 ``schemas/`` 包，后端有 ``schemas.py``。若在这里做模块级
    ``sys.path.insert``，会静默遮蔽根包，导致 test_tool_registry 导入失败。
    """
    path = str(BACKEND)
    sys.path.insert(0, path)
    try:
        yield
    finally:
        try:
            sys.path.remove(path)
        except ValueError:
            pass


def _load_exporter():
    """按文件路径加载清洗模块，避免根目录 scripts 不是包导致的导入问题。"""
    name = "_finetune_export_for_rag"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / "export_finetune_data.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def resolve_uid(
    uid: str | None = None,
    username: str | None = None,
    users_db: str | os.PathLike | None = None,
) -> str:
    """确定语料归属 uid；拒绝任何「不指定归属就全员可读」的退化行为。"""
    candidate = (uid or os.getenv("PAST_MEMORY_OWNER_UID", "")).strip()
    if candidate:
        if not UID_RE.fullmatch(candidate):
            raise ValueError(f"uid 格式非法（应为 NX_ + 16 位字母数字）: {candidate}")
        return candidate
    if username:
        db = Path(users_db or DEFAULT_USERS_DB)
        if not db.is_file():
            raise FileNotFoundError(f"用户库不存在: {db}")
        # Windows 绝对路径必须写成 file:///C:/...，直接拼 "file:C:/..." 会
        # 被 sqlite 当成带 authority 的 URI 而打开一个空库，查不到任何用户。
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            row = conn.execute(
                "SELECT uid FROM users WHERE username = ?", (username,)
            ).fetchone()
        finally:
            conn.close()
        if not row or not row[0]:
            raise ValueError(f"用户 {username} 不存在或尚未分配 uid")
        return str(row[0])
    raise ValueError(
        "必须指定 --uid / --username，或在 .env 设置 PAST_MEMORY_OWNER_UID；"
        "历史语料绝不建成全员可读的公共集合"
    )


def iter_session_texts(
    source_dir: str | os.PathLike = DEFAULT_SOURCE,
    *,
    limit: int | None = None,
    stats: Counter | None = None,
) -> Iterator[tuple[str, str]]:
    """按会话聚合清洗后的问答，产出 ``(session_id, 文本)``。"""
    exporter = _load_exporter()
    st = stats if stats is not None else Counter()
    current_id: str | None = None
    blocks: list[str] = []
    for session_id, record in exporter.iter_clean_pairs(source_dir, limit=limit, stats=st):
        if current_id is not None and session_id != current_id:
            yield current_id, "\n\n".join(blocks)
            blocks = []
        current_id = session_id
        blocks.append(
            f"【用户提问】{record['instruction']}\n【助手回答】{record['output']}"
        )
        st["records"] += 1
    if current_id is not None and blocks:
        yield current_id, "\n\n".join(blocks)


def build_index(
    source_dir: str | os.PathLike = DEFAULT_SOURCE,
    *,
    uid: str,
    collection: str = "past_memory",
    persist_dir: str | os.PathLike | None = None,
    limit: int | None = None,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    backend: str = "hash",
    rebuild: bool = False,
    dry_run: bool = False,
) -> dict:
    """把清洗后的历史问答切块、向量化并写入 chromadb，返回统计字典。"""
    st: Counter = Counter({"sessions": 0, "records": 0, "chars": 0, "chunks": 0, "errors": 0})
    directory = Path(persist_dir).resolve() if persist_dir else None
    os.environ["KNOWLEDGE_EMBED_BACKEND"] = backend
    if persist_dir:
        os.environ["KNOWLEDGE_PERSIST_DIR"] = str(directory)

    with _backend_path():
        from services import past_memory

        if rebuild and not dry_run:
            past_memory.drop_collection(collection, directory)
            st["rebuilt"] = 1

        for session_id, text in iter_session_texts(source_dir, limit=limit, stats=st):
            st["sessions"] += 1
            st["chars"] += len(text)
            if dry_run:
                continue
            try:
                result = past_memory.index_session(
                    uid,
                    session_id,
                    text,
                    collection=collection,
                    persist_dir=directory,
                    chunk_size=chunk_size,
                    chunk_overlap=chunk_overlap,
                )
                st["chunks"] += int(result.get("chunks", 0))
            except Exception as exc:  # 单个会话失败不阻断全量建库
                st["errors"] += 1
                st[f"error:{type(exc).__name__}"] += 1
                print(f"[WARN] 会话 {session_id} 入库失败: {exc}", file=sys.stderr)
    return {"uid": uid, "collection": collection, "backend": backend, **dict(st)}


def search(query: str, *, uid: str, collection: str = "past_memory", top_k: int = 3) -> list[dict]:
    """CLI 冒烟检索；生产链路请用 services.past_memory.search_past_memory。"""
    with _backend_path():
        from services import past_memory

        return past_memory.search_past_memory(
            query, uid=uid, top_k=top_k, collection=collection
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建个人历史对话向量索引")
    parser.add_argument("--source", default=str(DEFAULT_SOURCE), help="历史对话导出目录")
    parser.add_argument("--uid", default="", help="语料归属 uid（优先级最高）")
    parser.add_argument("--username", default="", help="按用户名从 users.db 解析 uid")
    parser.add_argument("--users-db", default=str(DEFAULT_USERS_DB))
    parser.add_argument("--collection", default="past_memory")
    parser.add_argument("--persist-dir", default="", help="chromadb 持久化目录")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 个会话（0=全量）")
    parser.add_argument("--chunk-size", type=int, default=0)
    parser.add_argument("--chunk-overlap", type=int, default=-1)
    parser.add_argument("--backend", default="hash", choices=["hash", "chroma", "openai", "auto"])
    parser.add_argument("--rebuild", action="store_true", help="先删除旧集合再建库")
    parser.add_argument("--dry-run", action="store_true", help="只统计不写向量库")
    parser.add_argument("--query", default="", help="只做检索冒烟测试，不建库")
    parser.add_argument("--top-k", type=int, default=3)
    args = parser.parse_args(argv)

    try:
        uid = resolve_uid(args.uid, args.username, args.users_db)
        if args.query:
            hits = search(args.query, uid=uid, collection=args.collection, top_k=args.top_k)
            print(json.dumps({"uid": uid, "hits": hits}, ensure_ascii=False, indent=2)[:6000])
            return 0
        result = build_index(
            args.source,
            uid=uid,
            collection=args.collection,
            persist_dir=args.persist_dir or None,
            limit=args.limit or None,
            chunk_size=args.chunk_size or None,
            chunk_overlap=None if args.chunk_overlap < 0 else args.chunk_overlap,
            backend=args.backend,
            rebuild=args.rebuild,
            dry_run=args.dry_run,
        )
    except (ValueError, FileNotFoundError) as exc:
        print(f"建库失败: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
