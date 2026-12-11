"""历史记忆的词面索引：SQLite FTS5，中文按字二元组切好再入索引。

为什么另开一个库：向量检索是字符哈希，同义改写和长短语都不擅长，
而「首 token 闸门」「回调域名」这种**原话**恰恰是用户最常问自己的东西。
FTS5 的 trigram 分词器要求查询词 ≥3 个字符，两字中文词（容灾、闸门）直接失效；
所以这里自己做二元组展开，再用默认分词器按空格切——两字、三字、任意长度都能命中。

索引是可选的旁路：库不存在、FTS5 不可用、任何异常都只降级为空结果，
绝不把异常抛进聊天链路。
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "past_memory_fts.db"
DEFAULT_LIMIT = 20
# 一条 MATCH 里最多几个词项：词项越多 FTS 越慢（22 项 78ms vs 8 项 12.7ms）
MAX_MATCH_TERMS = 8

_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_ASCII_WORD = re.compile(r"[a-z0-9_]{2,}")
_QUOTE = '"'

_lock = threading.Lock()


def db_path() -> Path:
    raw = os.getenv("PAST_MEMORY_FTS_PATH", "").strip()
    return Path(raw) if raw else DEFAULT_DB


def enabled() -> bool:
    return os.getenv("PAST_MEMORY_LEXICAL_INDEX", "1").strip().lower() in ("1", "true", "yes", "on")


def expand(text: str) -> str:
    """把中文切成字二元组，英文/数字保留原词；返回 FTS 可用的空格分隔串。"""
    lowered = (text or "").lower()
    parts: list[str] = []
    for run in _CJK_RUN.findall(lowered):
        if len(run) == 1:
            parts.append(run)
            continue
        parts.extend(run[i : i + 2] for i in range(len(run) - 1))
    parts.extend(_ASCII_WORD.findall(lowered))
    return " ".join(parts)


def build_match_query(query: str) -> str:
    """把问题转成 FTS5 的 MATCH 表达式（OR 连接，任一特征命中即可）。

    实测：MATCH 的耗时随词项数**超线性**增长——同一句 22 个词项 78ms，
    只取 8 个词项 12.7ms。长问题切出来的二元组后段基本是虚词，
    所以只取前 :data:`MAX_MATCH_TERMS` 个（保序去重后），召回几乎不掉。
    """
    terms = [term for term in expand(query).split() if term]
    seen: list[str] = []
    for term in terms:
        if term not in seen:
            seen.append(term)
    return " OR ".join(_QUOTE + term.replace(_QUOTE, "") + _QUOTE for term in seen[:MAX_MATCH_TERMS])


def _connect(path: Path | None = None) -> sqlite3.Connection:
    target = path or db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


_CREATE_FTS_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(
    body,
    owner UNINDEXED,
    doc_id UNINDEXED,
    chunk_index UNINDEXED,
    filename UNINDEXED,
    tokenize='unicode61'
)
"""

_CREATE_BODY_SQL = """
CREATE TABLE IF NOT EXISTS chunk_body (
    rowid INTEGER PRIMARY KEY,
    text TEXT NOT NULL
)
"""


def create_schema(conn: sqlite3.Connection) -> None:
    conn.execute(_CREATE_FTS_SQL)
    conn.execute(_CREATE_BODY_SQL)
    conn.commit()


def is_ready(path: Path | None = None) -> bool:
    target = path or db_path()
    if not target.exists():
        return False
    try:
        conn = _connect(target)
        try:
            row = conn.execute("SELECT count(*) FROM chunk_fts").fetchone()
            return bool(row and row[0] > 0)
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _next_rowid(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(MAX(rowid), 0) + 1 FROM chunk_fts").fetchone()
    return int(row[0]) if row else 1


def index_rows(rows: list[dict], path: Path | None = None) -> int:
    """批量写入片段。``rows`` 每项需要 text/owner/doc_id/chunk_index/filename。"""
    usable = [row for row in rows if row.get("text")]
    if not usable:
        return 0
    conn = _connect(path)
    try:
        with _lock, conn:
            create_schema(conn)
            cursor = _next_rowid(conn)
            for row in usable:
                conn.execute(
                    "INSERT INTO chunk_fts (rowid, body, owner, doc_id, chunk_index, filename) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        cursor,
                        expand(row.get("text", "")),
                        row.get("owner", ""),
                        row.get("doc_id", ""),
                        int(row.get("chunk_index", 0)),
                        row.get("filename", ""),
                    ),
                )
                conn.execute(
                    "INSERT INTO chunk_body (rowid, text) VALUES (?, ?)",
                    (cursor, row.get("text", "")),
                )
                cursor += 1
        return len(usable)
    finally:
        conn.close()


def replace_document(rows: list[dict], path: Path | None = None) -> int:
    """按 doc_id 覆盖写入（同一会话重新索引时先删旧行，避免重复堆叠）。"""
    if not rows:
        return 0
    doc_ids = {row.get("doc_id", "") for row in rows}
    conn = _connect(path)
    try:
        with _lock, conn:
            create_schema(conn)
            for doc_id in doc_ids:
                stale = conn.execute("SELECT rowid FROM chunk_fts WHERE doc_id = ?", (doc_id,)).fetchall()
                for record in stale:
                    conn.execute("DELETE FROM chunk_fts WHERE rowid = ?", (record[0],))
                    conn.execute("DELETE FROM chunk_body WHERE rowid = ?", (record[0],))
            cursor = _next_rowid(conn)
            for row in rows:
                if not row.get("text"):
                    continue
                conn.execute(
                    "INSERT INTO chunk_fts (rowid, body, owner, doc_id, chunk_index, filename) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        cursor,
                        expand(row.get("text", "")),
                        row.get("owner", ""),
                        row.get("doc_id", ""),
                        int(row.get("chunk_index", 0)),
                        row.get("filename", ""),
                    ),
                )
                conn.execute("INSERT INTO chunk_body (rowid, text) VALUES (?, ?)", (cursor, row.get("text", "")))
                cursor += 1
        return len(rows)
    finally:
        conn.close()


def delete_document(doc_id: str, path: Path | None = None) -> int:
    """按 doc_id 删掉该文档在词面索引里的所有行，返回删掉的片段数。"""
    if not doc_id:
        return 0
    conn = _connect(path)
    try:
        with _lock, conn:
            create_schema(conn)
            rows = conn.execute("SELECT rowid FROM chunk_fts WHERE doc_id = ?", (doc_id,)).fetchall()
            for record in rows:
                conn.execute("DELETE FROM chunk_fts WHERE rowid = ?", (record[0],))
                conn.execute("DELETE FROM chunk_body WHERE rowid = ?", (record[0],))
            return len(rows)
    except sqlite3.Error as exc:  # pragma: no cover - 库损坏时只告警
        logger.warning("词面索引删除失败: %s", exc)
        return 0
    finally:
        conn.close()


def search(query: str, owner: str, limit: int = DEFAULT_LIMIT, path: Path | None = None) -> list[dict]:
    """按词面命中返回片段（BM25 排序）。索引缺失或异常时返回空列表。"""
    if not query or not owner or not enabled():
        return []
    match = build_match_query(query)
    if not match:
        return []
    target = path or db_path()
    if not target.exists():
        return []
    try:
        conn = _connect(target)
        try:
            cursor = conn.execute(
                "SELECT f.doc_id, f.chunk_index, f.filename, f.rowid AS row_id, "
                "bm25(chunk_fts) AS score, b.text AS text "
                "FROM chunk_fts f LEFT JOIN chunk_body b ON b.rowid = f.rowid "
                "WHERE chunk_fts MATCH ? AND f.owner = ? "
                "ORDER BY score LIMIT ?",
                (match, owner, max(1, int(limit))),
            )
            return [dict(row) for row in cursor.fetchall()]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning("词面索引查询降级: %s", exc)
        return []


def count(path: Path | None = None) -> int:
    target = path or db_path()
    if not target.exists():
        return 0
    try:
        conn = _connect(target)
        try:
            row = conn.execute("SELECT count(*) FROM chunk_fts").fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()
    except sqlite3.Error:
        return 0
