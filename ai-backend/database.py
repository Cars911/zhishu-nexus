# ============================================================
#  database.py - SQLite 数据库层
#  表：conversations / memories / user_state / archives / devices / risk_logs
#      / recruitment_applications / tool_cache / tool_api_usage / imported_contexts
# ============================================================
import os
import sqlite3
import threading
import json
import time
import hmac
from pathlib import Path
from typing import Optional

# 默认写生产库；测试/探针进程用 NEXUS_DB_PATH 指到临时文件，
# 免得假上游起的服务把测试会话写进真实数据库（2026-11-23 踩过）。
DB_PATH = Path(
    os.getenv("NEXUS_DB_PATH") or (Path(__file__).parent / "data" / "ai_gateway.db")
)
_SCHEMA_READY = False
# 冷启动时多个请求会同时进来，executescript 建 26 张表+FTS 不能并发跑
_SCHEMA_LOCK = threading.Lock()
# journal_mode=WAL 是持久化到数据库文件的设置，同一 DB 文件只需设置一次
_WAL_READY_PATH: Optional[str] = None

HISTORY_IMPORT_TITLE = "导入的对话"

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL,              -- user / assistant / system
    content TEXT NOT NULL,
    model_used TEXT,
    conversation_title TEXT NOT NULL DEFAULT '', -- 空=普通聊天；“导入的对话”=历史导入会话
    imported INTEGER NOT NULL DEFAULT 0, -- 1=来自外部历史对话导入，前端打“历史导入”标签
    created_at INTEGER NOT NULL,
    synced INTEGER DEFAULT 1          -- 1=已同步, 0=待同步
);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    content TEXT NOT NULL,           -- AI 总结的记忆条目
    importance REAL DEFAULT 0.5,     -- 重要度 0~1
    source TEXT,                     -- 来源：auto(自动) / manual(手动)
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS user_state (
    user_id TEXT PRIMARY KEY,
    persona TEXT,                    -- 人设 JSON
    settings TEXT,                   -- 设置 JSON
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS python_projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'python',
    code TEXT NOT NULL DEFAULT '',
    description TEXT DEFAULT '',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    deleted INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_python_projects_user ON python_projects(user_id);

CREATE TABLE IF NOT EXISTS archives (
    archive_id TEXT PRIMARY KEY,
    user_id TEXT,
    device_id TEXT,
    total_chunks INTEGER,
    file_hash TEXT,
    status TEXT,                     -- uploading / complete / failed
    created_at INTEGER NOT NULL,
    completed_at INTEGER
);

CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    user_id TEXT,
    authorized INTEGER DEFAULT 1,    -- 1=授权, 0=未授权
    last_ip TEXT,
    last_city TEXT,
    last_gps TEXT,                   -- "lat,lon"
    last_seen INTEGER,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS risk_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    archive_id TEXT,
    device_id TEXT,
    user_id TEXT,
    risk_level TEXT,                 -- green / yellow / orange / red / black
    reason TEXT,
    ip TEXT,
    city TEXT,
    gps TEXT,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_conv_user ON conversations(user_id);
CREATE INDEX IF NOT EXISTS idx_mem_user ON memories(user_id);
CREATE INDEX IF NOT EXISTS idx_archive_status ON archives(status);
CREATE INDEX IF NOT EXISTS idx_risk_level ON risk_logs(risk_level);

CREATE TABLE IF NOT EXISTS encrypted_contexts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    context_name TEXT DEFAULT 'default',   -- 上下文名称（支持多份存档）
    encrypted_blob BLOB NOT NULL,          -- 用 STORAGE_MASTER_KEY 加密的对话上下文
    iv BLOB NOT NULL,                      -- AES-GCM nonce
    file_hash TEXT,                        -- 明文 SHA-256
    chunk_count INTEGER,                   -- 分片数
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ctx_user ON encrypted_contexts(user_id);

CREATE TABLE IF NOT EXISTS imported_contexts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,                -- 绑定导入者，绝不跨用户复用
    source_url TEXT NOT NULL DEFAULT '', -- 原始分享链接（文件导入为空）
    source_host TEXT NOT NULL DEFAULT '', -- kimi.moonshot.cn / kimi.com / chat.deepseek.com / chatglm.cn / file
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,                -- 清洗后的纯文本对话正文
    message_count INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_imported_ctx_user ON imported_contexts(user_id);

CREATE TABLE IF NOT EXISTS user_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    action TEXT NOT NULL,           -- login / chat / draw / api / error
    detail TEXT,                    -- 详细信息
    level TEXT DEFAULT 'info',      -- info / success / warning / error
    ip TEXT,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_user ON user_logs(user_id);
CREATE INDEX IF NOT EXISTS idx_logs_action ON user_logs(action);

CREATE TABLE IF NOT EXISTS forum_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    is_anonymous INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'normal',
    view_count INTEGER NOT NULL DEFAULT 0,
    like_count INTEGER NOT NULL DEFAULT 0,
    comment_count INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_forum_posts_created ON forum_posts(status, created_at DESC);

CREATE TABLE IF NOT EXISTS forum_tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS forum_post_tags (
    post_id INTEGER NOT NULL REFERENCES forum_posts(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES forum_tags(id) ON DELETE CASCADE,
    PRIMARY KEY (post_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_forum_post_tags_tag ON forum_post_tags(tag_id, post_id);

CREATE TABLE IF NOT EXISTS forum_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL REFERENCES forum_posts(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    content TEXT NOT NULL,
    is_anonymous INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'normal',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_forum_comments_post ON forum_comments(post_id, created_at);

CREATE TABLE IF NOT EXISTS forum_likes (
    user_id TEXT NOT NULL,
    post_id INTEGER NOT NULL REFERENCES forum_posts(id) ON DELETE CASCADE,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, post_id)
);
CREATE TABLE IF NOT EXISTS forum_favorites (
    user_id TEXT NOT NULL,
    post_id INTEGER NOT NULL REFERENCES forum_posts(id) ON DELETE CASCADE,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, post_id)
);

CREATE TABLE IF NOT EXISTS forum_treeholes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    content TEXT NOT NULL,
    is_anonymous INTEGER NOT NULL DEFAULT 1,
    allow_reply INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'normal',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_forum_treeholes_created ON forum_treeholes(status, created_at DESC);
CREATE TABLE IF NOT EXISTS forum_treehole_replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    treehole_id INTEGER NOT NULL REFERENCES forum_treeholes(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    content TEXT NOT NULL,
    is_anonymous INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'normal',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_forum_treehole_replies_parent ON forum_treehole_replies(treehole_id, created_at);

CREATE TABLE IF NOT EXISTS forum_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id INTEGER NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS forum_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    target_type TEXT DEFAULT '',
    target_id INTEGER DEFAULT 0,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_forum_notifications_user ON forum_notifications(user_id, is_read, created_at DESC);

-- 关注关系：follower_id / followed_id 都存业务 uid（NX_UID），不暴露用户名。
-- UNIQUE 兜底：重复关注用 INSERT OR IGNORE 幂等处理，不会产生脏行。
CREATE TABLE IF NOT EXISTS follows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    follower_id TEXT NOT NULL,
    followed_id TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    UNIQUE (follower_id, followed_id)
);
CREATE INDEX IF NOT EXISTS idx_follows_followed ON follows(followed_id);
CREATE INDEX IF NOT EXISTS idx_follows_follower ON follows(follower_id);

CREATE TABLE IF NOT EXISTS broadcast_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_user TEXT,
    sender TEXT NOT NULL,
    message TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT 'info',
    created_at INTEGER NOT NULL,
    expires_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_broadcast_target ON broadcast_messages(target_user, created_at DESC);

CREATE TABLE IF NOT EXISTS recruitment_applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    department TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new', 'reviewed')),
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_recruitment_created ON recruitment_applications(status, created_at DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS forum_posts_fts USING fts5(title, content);

CREATE TABLE IF NOT EXISTS sso_auth_codes (
    code_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    client_id TEXT NOT NULL,
    client_origin TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sso_auth_codes_expiry ON sso_auth_codes(expires_at);

CREATE TABLE IF NOT EXISTS sso_device_codes (
    device_code_hash TEXT PRIMARY KEY,
    user_code TEXT NOT NULL UNIQUE,
    client_id TEXT NOT NULL,
    username TEXT,
    expires_at INTEGER NOT NULL,
    last_poll_at INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sso_device_codes_expiry ON sso_device_codes(expires_at);

CREATE TABLE IF NOT EXISTS sso_sessions (
    session_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    expires_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sso_sessions_expiry ON sso_sessions(expires_at);

-- 极客百宝箱：第三方 API 聚合平台响应缓存。
-- cache_key = 工具名 + 规范化参数摘要；expires_at 为写入时固化的 TTL 到期时间；
-- stale_until 之后再无降级价值，由 tool_service 写路径顺带清理。
CREATE TABLE IF NOT EXISTS tool_cache (
    cache_key   TEXT PRIMARY KEY,
    tool        TEXT NOT NULL,
    params      TEXT NOT NULL DEFAULT '',
    payload     TEXT NOT NULL,
    fetched_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    stale_until INTEGER NOT NULL,
    hit_count   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tool_cache_tool_expiry ON tool_cache(tool, expires_at);
CREATE INDEX IF NOT EXISTS idx_tool_cache_cleanup ON tool_cache(stale_until);

-- 极客百宝箱：上游调用日额度熔断。tool='__all__' 为当日汇总行。
-- 每一次真实 HTTP 上游请求（含搜索 / OCR）都在此计数，失败也计入，
-- 防止重试风暴把每月 3500 积分刷爆。
CREATE TABLE IF NOT EXISTS tool_api_usage (
    day         TEXT NOT NULL,
    tool        TEXT NOT NULL,
    calls       INTEGER NOT NULL DEFAULT 0,
    credits     INTEGER NOT NULL DEFAULT 0,
    blocked     INTEGER NOT NULL DEFAULT 0,
    updated_at  INTEGER NOT NULL,
    PRIMARY KEY (day, tool)
);
"""


def _ensure_initialized(db_key: str) -> None:
    """把「切 WAL + 建表」这两件只该做一次的事，收进一把进程级锁里。

    直接在业务连接上做这两件事是错的：多个请求并发进来时，每个连接都会看到
    `_SCHEMA_READY`/`_WAL_READY_PATH` 还没置位，于是同时执行
    `PRAGMA journal_mode=WAL` 和 `executescript(SCHEMA)` ——
    切 WAL 需要短暂的独占访问，和另一个连接写 schema 撞上就抛 `database is locked`。
    （实测：6 个线程同时首次连接，原实现 5 个抛 OperationalError。）
    """
    global _SCHEMA_READY, _WAL_READY_PATH
    if _SCHEMA_READY and _WAL_READY_PATH == db_key:
        return
    with _SCHEMA_LOCK:
        if _SCHEMA_READY and _WAL_READY_PATH == db_key:
            return
        boot = sqlite3.connect(db_key)
        try:
            boot.execute("PRAGMA journal_mode=WAL")
            boot.executescript(SCHEMA)
            # 2026-12-05：conversations 增加会话标题列。CREATE IF NOT EXISTS 不会
            # 自动改老表，这里做一次幂等迁移；新库在 SCHEMA 里已经带上该列。
            columns = {row[1] for row in boot.execute("PRAGMA table_info(conversations)").fetchall()}
            if "conversation_title" not in columns:
                boot.execute(
                    "ALTER TABLE conversations ADD COLUMN "
                    "conversation_title TEXT NOT NULL DEFAULT ''"
                )
            if "imported" not in columns:
                boot.execute(
                    "ALTER TABLE conversations ADD COLUMN "
                    "imported INTEGER NOT NULL DEFAULT 0"
                )
            boot.execute(
                "CREATE INDEX IF NOT EXISTS idx_conv_user_title "
                "ON conversations(user_id, conversation_title)"
            )
            boot.commit()
        finally:
            boot.close()
        _WAL_READY_PATH = db_key
        _SCHEMA_READY = True


def get_conn() -> sqlite3.Connection:
    """获取数据库连接（启用 WAL 模式提高并发）"""
    DB_PATH.parent.mkdir(exist_ok=True)
    db_key = str(DB_PATH)
    _ensure_initialized(db_key)
    conn = sqlite3.connect(db_key)
    conn.row_factory = sqlite3.Row
    # 这三条是连接级 pragma，每个连接都要设
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    # 写锁冲突时最多等 5s 再报错（显式设置，不依赖 sqlite3.connect(timeout=...) 的默认值）
    conn.execute("PRAGMA busy_timeout=5000")
    return conn

def create_sso_auth_code(
    code_hash: str,
    username: str,
    client_id: str,
    client_origin: str,
    code_challenge: str,
    expires_at: int,
) -> bool:
    conn = get_conn()
    try:
        now = int(time.time())
        conn.execute("DELETE FROM sso_auth_codes WHERE expires_at <= ?", (now,))
        conn.execute("DELETE FROM sso_device_codes WHERE expires_at <= ?", (now,))
        conn.execute("DELETE FROM sso_sessions WHERE expires_at <= ?", (now,))
        conn.execute(
            "INSERT INTO sso_auth_codes "
            "(code_hash, username, client_id, client_origin, code_challenge, expires_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (code_hash, username, client_id, client_origin, code_challenge, expires_at, now),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        conn.rollback()
        return False
    finally:
        conn.close()


def consume_sso_auth_code(
    code_hash: str,
    client_id: str,
    client_origin: str,
    code_challenge: str,
) -> Optional[str]:
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT username, client_id, client_origin, code_challenge, expires_at "
            "FROM sso_auth_codes WHERE code_hash=?",
            (code_hash,),
        ).fetchone()
        if (
            not row
            or row["expires_at"] <= int(time.time())
            or row["client_id"] != client_id
            or row["client_origin"] != client_origin
            or not hmac.compare_digest(row["code_challenge"], code_challenge)
        ):
            conn.rollback()
            return None
        conn.execute("DELETE FROM sso_auth_codes WHERE code_hash=?", (code_hash,))
        conn.commit()
        return row["username"]
    finally:
        conn.close()


def create_sso_device_code(
    device_code_hash: str,
    user_code: str,
    client_id: str,
    expires_at: int,
) -> bool:
    conn = get_conn()
    try:
        now = int(time.time())
        conn.execute("DELETE FROM sso_device_codes WHERE expires_at <= ?", (now,))
        conn.execute(
            "INSERT INTO sso_device_codes "
            "(device_code_hash, user_code, client_id, expires_at, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (device_code_hash, user_code, client_id, expires_at, now),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        conn.rollback()
        return False
    finally:
        conn.close()


def create_sso_session(
    session_hash: str,
    username: str,
    is_admin: bool,
    expires_at: int,
) -> None:
    conn = get_conn()
    try:
        now = int(time.time())
        conn.execute("DELETE FROM sso_sessions WHERE expires_at <= ?", (now,))
        conn.execute(
            "INSERT INTO sso_sessions (session_hash, username, is_admin, expires_at, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (session_hash, username, int(is_admin), expires_at, now),
        )
        conn.commit()
    finally:
        conn.close()


def get_sso_session(session_hash: str) -> Optional[dict]:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT username, is_admin, expires_at FROM sso_sessions "
            "WHERE session_hash=? AND expires_at>?",
            (session_hash, int(time.time())),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def delete_sso_session(session_hash: str) -> None:
    conn = get_conn()
    try:
        conn.execute("DELETE FROM sso_sessions WHERE session_hash=?", (session_hash,))
        conn.commit()
    finally:
        conn.close()


def approve_sso_device_code(
    user_code: str,
    client_id: str,
    username: str,
) -> bool:
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE sso_device_codes SET username=? "
            "WHERE user_code=? AND client_id=? AND username IS NULL AND expires_at>?",
            (username, user_code, client_id, int(time.time())),
        )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def poll_sso_device_code(
    device_code_hash: str,
    client_id: str,
    min_interval_seconds: int = 5,
) -> tuple[str, Optional[str]]:
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT username, expires_at, last_poll_at FROM sso_device_codes "
            "WHERE device_code_hash=? AND client_id=?",
            (device_code_hash, client_id),
        ).fetchone()
        now = int(time.time())
        if not row or row["expires_at"] <= now:
            if row:
                conn.execute(
                    "DELETE FROM sso_device_codes WHERE device_code_hash=?",
                    (device_code_hash,),
                )
                conn.commit()
            else:
                conn.rollback()
            return "expired", None
        if row["last_poll_at"] and now - row["last_poll_at"] < min_interval_seconds:
            conn.rollback()
            return "slow_down", None
        if not row["username"]:
            conn.execute(
                "UPDATE sso_device_codes SET last_poll_at=? WHERE device_code_hash=?",
                (now, device_code_hash),
            )
            conn.commit()
            return "pending", None
        conn.execute(
            "DELETE FROM sso_device_codes WHERE device_code_hash=?",
            (device_code_hash,),
        )
        conn.commit()
        return "approved", row["username"]
    finally:
        conn.close()


# ============================================================
#  对话
# ============================================================
def add_conversation(user_id: str, role: str, content: str,
                     model_used: str = "", synced: int = 1,
                     conversation_title: str = "", imported: int = 0) -> int:
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO conversations "
        "(user_id, role, content, model_used, conversation_title, imported, created_at, synced) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (user_id, role, content, model_used, conversation_title or "",
         1 if imported else 0, int(time.time()), synced)
    )
    conn.commit()
    rowid = cur.lastrowid
    conn.close()
    return rowid


def get_conversations(user_id: str, limit: int = 50) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM conversations WHERE user_id=? ORDER BY id DESC LIMIT ?",
        (user_id, limit)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_imported_conversation(user_id: str, content: str,
                              source_name: str = "") -> int:
    """把整段历史对话作为一条 system 消息，存入名为“导入的对话”的新会话。"""
    return add_conversation(
        user_id=user_id,
        role="system",
        content=content,
        model_used=f"history-import:{source_name}"[:120],
        conversation_title=HISTORY_IMPORT_TITLE,
        imported=1,
    )


def get_latest_imported_conversation(user_id: str,
                                     title: str = HISTORY_IMPORT_TITLE) -> Optional[dict]:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM conversations WHERE user_id=? AND conversation_title=? "
            "AND role='system' ORDER BY id DESC LIMIT 1",
            (user_id, title),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def has_imported_conversation(user_id: str,
                              title: str = HISTORY_IMPORT_TITLE) -> bool:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT 1 FROM conversations WHERE user_id=? AND conversation_title=? "
            "AND role='system' LIMIT 1",
            (user_id, title),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def list_imported_conversations(user_id: str, limit: int = 20,
                                title: str = HISTORY_IMPORT_TITLE) -> list[dict]:
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, conversation_title, model_used, created_at, content, "
            "LENGTH(content) AS char_count, SUBSTR(content, 1, 200) AS preview "
            "FROM conversations WHERE user_id=? AND conversation_title=? AND role='system' "
            "ORDER BY id DESC LIMIT ?",
            (user_id, title, max(1, min(int(limit), 100))),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ============================================================
#  外部导入的对话上下文
# ============================================================
def add_imported_context(user_id: str, source_url: str, source_host: str,
                         title: str, content: str, message_count: int = 0) -> int:
    """把清洗后的分享对话写入当前用户的上下文，返回记录 id。"""
    content = content or ""
    now = int(time.time())
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO imported_contexts "
            "(user_id, source_url, source_host, title, content, message_count, char_count, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                user_id, source_url or "", source_host or "", title or "",
                content, max(int(message_count or 0), 0), len(content), now,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_latest_imported_context(user_id: str) -> Optional[dict]:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM imported_contexts WHERE user_id=? ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def has_imported_context(user_id: str) -> bool:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT 1 FROM imported_contexts WHERE user_id=? LIMIT 1",
            (user_id,),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def list_imported_contexts(user_id: str, limit: int = 20) -> list[dict]:
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM imported_contexts WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, max(1, min(int(limit), 100))),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()



def get_conversations_stats() -> list[dict]:
    """获取所有用户的对话统计（管理员用）"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT user_id, COUNT(*) as msg_count, MAX(created_at) as last_active "
        "FROM conversations GROUP BY user_id ORDER BY msg_count DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def search_conversations(user_id: str, keyword: str = "", limit: int = 100,
                         offset: int = 0, start_time: int = 0,
                         end_time: int = 0) -> dict:
    """
    管理员查询特定用户的聊天历史（支持关键词搜索、分页、时间范围）
    返回: {"messages": [...], "total": 总数}
    """
    conn = get_conn()
    # 构建查询条件
    conditions = ["user_id=?"]
    params: list = [user_id]
    if keyword:
        conditions.append("content LIKE ?")
        params.append(f"%{keyword}%")
    if start_time:
        conditions.append("created_at >= ?")
        params.append(start_time)
    if end_time:
        conditions.append("created_at <= ?")
        params.append(end_time)
    where = " AND ".join(conditions)

    # 总数
    total = conn.execute(
        f"SELECT COUNT(*) FROM conversations WHERE {where}", params
    ).fetchone()[0]

    # 分页查询
    rows = conn.execute(
        f"SELECT id, user_id, role, content, model_used, created_at "
        f"FROM conversations WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
        params + [limit, offset]
    ).fetchall()
    conn.close()

    messages = []
    for r in rows:
        d = dict(r)
        d["created_at_str"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(d["created_at"]))
        messages.append(d)
    return {"messages": messages, "total": total}


# ============================================================
#  用户系统日志
# ============================================================
def add_user_log(user_id: str, action: str, detail: str = "",
                 level: str = "info", ip: str = "") -> int:
    """记录用户操作日志"""
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO user_logs (user_id, action, detail, level, ip, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (user_id, action, detail, level, ip, int(time.time()))
    )
    conn.commit()
    rowid = cur.lastrowid
    conn.close()
    return rowid


def get_user_logs(user_id: str = "", action: str = "", level: str = "",
                  limit: int = 100, offset: int = 0) -> dict:
    """查询用户日志（支持按用户、动作、级别过滤）"""
    conn = get_conn()
    conditions = []
    params: list = []
    if user_id:
        conditions.append("user_id=?")
        params.append(user_id)
    if action:
        conditions.append("action=?")
        params.append(action)
    if level:
        conditions.append("level=?")
        params.append(level)
    where = " AND ".join(conditions) if conditions else "1=1"

    total = conn.execute(f"SELECT COUNT(*) FROM user_logs WHERE {where}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT * FROM user_logs WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
        params + [limit, offset]
    ).fetchall()
    conn.close()

    logs = []
    for r in rows:
        d = dict(r)
        d["created_at_str"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(d["created_at"]))
        logs.append(d)
    return {"logs": logs, "total": total}


def get_realtime_stats() -> dict:
    """获取实时统计数据（仪表盘用）"""
    conn = get_conn()
    now = int(time.time())
    today_start = now - 86400  # 最近24小时

    total_messages = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    today_messages = conn.execute(
        "SELECT COUNT(*) FROM conversations WHERE created_at>=?", (today_start,)
    ).fetchone()[0]
    today_draws = conn.execute(
        "SELECT COUNT(*) FROM user_logs WHERE action='draw' AND level='success' AND created_at>=?",
        (today_start,)
    ).fetchone()[0]
    today_errors = conn.execute(
        "SELECT COUNT(*) FROM user_logs WHERE level='error' AND created_at>=?",
        (today_start,)
    ).fetchone()[0]
    active_users = conn.execute(
        "SELECT COUNT(DISTINCT user_id) FROM conversations WHERE created_at>=?",
        (today_start,)
    ).fetchone()[0]
    conn.close()
    return {
        "total_messages": total_messages,
        "today_messages": today_messages,
        "today_draws": today_draws,
        "today_errors": today_errors,
        "active_users_24h": active_users
    }


def get_pending_conversations(user_id: str) -> list[dict]:
    """获取待同步的对话"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM conversations WHERE user_id=? AND synced=0 ORDER BY id ASC",
        (user_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def mark_synced(user_id: str, ids: list[int]):
    """标记对话为已同步（单次最多 500 个 id，避免 SQLite 变量上限）"""
    if not ids:
        return
    ids = list(dict.fromkeys(ids))[:500]
    conn = get_conn()
    placeholders = ",".join("?" * len(ids))
    conn.execute(
        f"UPDATE conversations SET synced=1 WHERE user_id=? AND id IN ({placeholders})",
        [user_id] + ids
    )
    conn.commit()
    conn.close()


# ============================================================
#  记忆
# ============================================================
def add_memory(user_id: str, content: str, importance: float = 0.5,
               source: str = "auto") -> int:
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO memories (user_id, content, importance, source, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (user_id, content, importance, source, int(time.time()))
    )
    conn.commit()
    rowid = cur.lastrowid
    conn.close()
    return rowid


def get_memories(user_id: str, limit: int = 100) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM memories WHERE user_id=? ORDER BY importance DESC, id DESC LIMIT ?",
        (user_id, limit)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def create_recruitment_application(name: str, department: str) -> int:
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO recruitment_applications (name, department, created_at) VALUES (?, ?, ?)",
            (name, department, int(time.time())),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def get_recruitment_applications(limit: int = 100, offset: int = 0) -> dict:
    conn = get_conn()
    try:
        total = conn.execute("SELECT COUNT(*) FROM recruitment_applications").fetchone()[0]
        new_count = conn.execute(
            "SELECT COUNT(*) FROM recruitment_applications WHERE status='new'"
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT id, name, department, status, created_at "
            "FROM recruitment_applications ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        return {"applications": [dict(row) for row in rows], "total": total, "new_count": new_count}
    finally:
        conn.close()


def update_recruitment_application_status(application_id: int, status: str) -> bool:
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE recruitment_applications SET status=? WHERE id=?",
            (status, application_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ============================================================
#  用户状态
# ============================================================
def save_user_state(user_id: str, persona: Optional[dict] = None,
                    settings: Optional[dict] = None):
    conn = get_conn()
    now = int(time.time())
    existing = conn.execute(
        "SELECT * FROM user_state WHERE user_id=?", (user_id,)
    ).fetchone()

    if existing:
        persona_str = json.dumps(persona, ensure_ascii=False) if persona else existing["persona"]
        settings_str = json.dumps(settings, ensure_ascii=False) if settings else existing["settings"]
        conn.execute(
            "UPDATE user_state SET persona=?, settings=?, updated_at=? WHERE user_id=?",
            (persona_str, settings_str, now, user_id)
        )
    else:
        conn.execute(
            "INSERT INTO user_state (user_id, persona, settings, updated_at) VALUES (?, ?, ?, ?)",
            (user_id,
             json.dumps(persona or {}, ensure_ascii=False),
             json.dumps(settings or {}, ensure_ascii=False),
             now)
        )
    conn.commit()
    conn.close()


def get_user_state(user_id: str) -> Optional[dict]:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM user_state WHERE user_id=?", (user_id,)
    ).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    d["persona"] = json.loads(d["persona"]) if d["persona"] else {}
    d["settings"] = json.loads(d["settings"]) if d["settings"] else {}
    return d


# ============================================================
#  Python 工作区项目
# ============================================================
def create_python_project(user_id: str, name: str, language: str = 'python',
                         code: str = '', description: str = '') -> dict:
    conn = get_conn()
    now = int(time.time())
    project_name = (name or 'my_first_project').strip() or 'my_first_project'
    cur = conn.execute(
        "INSERT INTO python_projects (user_id, name, language, code, description, created_at, updated_at, deleted) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
        (user_id, project_name, language or 'python', code or '', description or '', now, now)
    )
    conn.commit()
    project_id = cur.lastrowid
    row = conn.execute(
        "SELECT * FROM python_projects WHERE id=?", (project_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else {}


def list_python_projects(user_id: str) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM python_projects WHERE user_id=? AND deleted=0 ORDER BY updated_at DESC",
        (user_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_python_project(user_id: str, project_id: int) -> Optional[dict]:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM python_projects WHERE user_id=? AND id=? AND deleted=0",
        (user_id, project_id)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def save_python_project(user_id: str, project_id: int, name: str, language: str = 'python',
                       code: str = '', description: str = '') -> Optional[dict]:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM python_projects WHERE user_id=? AND id=? AND deleted=0",
        (user_id, project_id)
    ).fetchone()
    if not row:
        conn.close()
        return None
    now = int(time.time())
    project_name = (name or row['name']).strip() or row['name']
    conn.execute(
        "UPDATE python_projects SET name=?, language=?, code=?, description=?, updated_at=? WHERE id=?",
        (project_name, language or row['language'], code or row['code'], description or row['description'], now, project_id)
    )
    updated = conn.execute(
        "SELECT * FROM python_projects WHERE id=?", (project_id,)
    ).fetchone()
    conn.commit()
    conn.close()
    return dict(updated) if updated else None


# ============================================================
#  存档
# ============================================================
def create_archive(archive_id: str, user_id: str, device_id: str,
                   total_chunks: int, file_hash: str) -> bool:
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO archives (archive_id, user_id, device_id, total_chunks, "
            "file_hash, status, created_at) VALUES (?, ?, ?, ?, ?, 'uploading', ?)",
            (archive_id, user_id, device_id, total_chunks, file_hash, int(time.time()))
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def update_archive_status(archive_id: str, status: str):
    conn = get_conn()
    now = int(time.time()) if status == "complete" else None
    conn.execute(
        "UPDATE archives SET status=?, completed_at=? WHERE archive_id=?",
        (status, now, archive_id)
    )
    conn.commit()
    conn.close()


def get_archive(archive_id: str) -> Optional[dict]:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM archives WHERE archive_id=?", (archive_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


# ============================================================
#  加密上下文（对话存档）
# ============================================================
def save_encrypted_context(user_id: str, context_name: str,
                           encrypted_blob: bytes, iv: bytes,
                           file_hash: str, chunk_count: int) -> int:
    """
    保存加密后的对话上下文（服务端存储密钥加密）。
    同一 user_id + context_name 则更新。
    """
    conn = get_conn()
    now = int(time.time())
    # 检查是否已存在
    row = conn.execute(
        "SELECT id FROM encrypted_contexts WHERE user_id=? AND context_name=?",
        (user_id, context_name)
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE encrypted_contexts SET encrypted_blob=?, iv=?, file_hash=?, "
            "chunk_count=?, updated_at=? WHERE id=?",
            (encrypted_blob, iv, file_hash, chunk_count, now, row["id"])
        )
        ctx_id = row["id"]
    else:
        cur = conn.execute(
            "INSERT INTO encrypted_contexts (user_id, context_name, encrypted_blob, "
            "iv, file_hash, chunk_count, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, context_name, encrypted_blob, iv, file_hash,
             chunk_count, now, now)
        )
        ctx_id = cur.lastrowid
    conn.commit()
    conn.close()
    return ctx_id


def get_encrypted_context(user_id: str, context_name: str = "default") -> Optional[dict]:
    """读取加密上下文"""
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM encrypted_contexts WHERE user_id=? AND context_name=? "
        "ORDER BY updated_at DESC LIMIT 1",
        (user_id, context_name)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def list_contexts(user_id: str) -> list[dict]:
    """列出用户所有上下文存档"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, context_name, file_hash, chunk_count, updated_at "
        "FROM encrypted_contexts WHERE user_id=? ORDER BY updated_at DESC",
        (user_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ============================================================
#  设备
# ============================================================
def register_device(device_id: str, user_id: str) -> bool:
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO devices (device_id, user_id, authorized, created_at) "
            "VALUES (?, ?, 0, ?)",
            (device_id, user_id, int(time.time()))
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def get_device(device_id: str) -> Optional[dict]:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM devices WHERE device_id=?", (device_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def update_device_info(device_id: str, ip: str = "", city: str = "", gps: str = ""):
    conn = get_conn()
    conn.execute(
        "UPDATE devices SET last_ip=?, last_city=?, last_gps=?, last_seen=? WHERE device_id=?",
        (ip, city, gps, int(time.time()), device_id)
    )
    conn.commit()
    conn.close()


def is_device_authorized(device_id: str) -> bool:
    dev = get_device(device_id)
    return dev is not None and dev.get("authorized", 0) == 1


# ============================================================
#  风险日志
# ============================================================
def add_risk_log(archive_id: str, device_id: str, user_id: str,
                 risk_level: str, reason: str, ip: str = "",
                 city: str = "", gps: str = "") -> int:
    conn = get_conn()
    cur = conn.execute(
        "INSERT INTO risk_logs (archive_id, device_id, user_id, risk_level, "
        "reason, ip, city, gps, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (archive_id, device_id, user_id, risk_level, reason, ip, city, gps, int(time.time()))
    )
    conn.commit()
    rowid = cur.lastrowid
    conn.close()
    return rowid


def get_risk_logs(limit: int = 100) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM risk_logs ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ============================================================
#  读档：构建 Prompt
# ============================================================
def build_context_prompt(user_id: str, current_input: str) -> str:
    """
    读档：角色设定 + 长期记忆 + 相关历史 + 最近对话 + 当前输入
    """
    parts = []

    # 1. 角色设定
    state = get_user_state(user_id)
    if state and state.get("persona"):
        parts.append(f"【角色设定】\n{json.dumps(state['persona'], ensure_ascii=False, indent=2)}")

    # 2. 长期记忆
    memories = get_memories(user_id, limit=30)
    if memories:
        mem_text = "\n".join(f"- {m['content']}" for m in memories)
        parts.append(f"【长期记忆】\n{mem_text}")

    # 3. 外部导入的分享对话（只取最近一次；正文过长时截断，避免 prompt 爆炸）
    imported = get_latest_imported_context(user_id)
    if imported and imported.get("content"):
        host = imported.get("source_host") or "导入"
        title = imported.get("title") or "导入的对话"
        parts.append(
            f"【导入的对话上下文｜{host}｜{title}】\n"
            f"{str(imported['content'])[:8000]}"
        )

    # 3.1 历史对话一键导入：整段文本存在 conversations 的“导入的对话”会话里。
    history = get_latest_imported_conversation(user_id)
    if history and history.get("content"):
        parts.append(
            f"【历史导入对话｜{HISTORY_IMPORT_TITLE}】\n"
            f"{str(history['content'])[:8000]}"
        )

    # 4. 最近对话（排除整段历史导入，否则会和 3.1 重复并撑爆 prompt）
    convs = [
        c for c in get_conversations(user_id, limit=20)
        if c.get("conversation_title") != HISTORY_IMPORT_TITLE
    ]
    if convs:
        conv_text = "\n".join(f"{c['role']}: {c['content']}" for c in reversed(convs))
        parts.append(f"【最近对话】\n{conv_text}")

    # 5. 当前输入
    parts.append(f"【当前输入】\n{current_input}")

    return "\n\n".join(parts)


# ============================================================
#  校园论坛
# ============================================================
def create_forum_post(user_id: str, title: str, content: str,
                      is_anonymous: bool, tags: list[str]) -> dict:
    now = int(time.time())
    clean_tags = list(dict.fromkeys(tag.strip() for tag in tags if tag.strip()))[:3]
    conn = get_conn()
    try:
        cursor = conn.execute(
            "INSERT INTO forum_posts (user_id, title, content, is_anonymous, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, title, content, int(is_anonymous), now, now),
        )
        post_id = cursor.lastrowid
        for tag in clean_tags:
            conn.execute("INSERT OR IGNORE INTO forum_tags (name) VALUES (?)", (tag,))
            tag_id = conn.execute("SELECT id FROM forum_tags WHERE name=?", (tag,)).fetchone()[0]
            conn.execute("INSERT INTO forum_post_tags (post_id, tag_id) VALUES (?, ?)", (post_id, tag_id))
        conn.execute("INSERT INTO forum_posts_fts (rowid, title, content) VALUES (?, ?, ?)", (post_id, title, content))
        conn.commit()
        return {"id": post_id, "user_id": user_id, "title": title, "content": content,
                "is_anonymous": bool(is_anonymous), "tags": clean_tags, "created_at": now,
                "like_count": 0, "comment_count": 0, "view_count": 0}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_forum_posts(user_id: str = "", tag: str = "", sort: str = "new",
                     search: str = "", unresolved: bool = False,
                     limit: int = 30, offset: int = 0) -> list[dict]:
    clauses = ["p.status='normal'"]
    params: list = []
    if tag:
        clauses.append("EXISTS (SELECT 1 FROM forum_post_tags pt JOIN forum_tags t ON t.id=pt.tag_id WHERE pt.post_id=p.id AND t.name=?)")
        params.append(tag)
    if search:
        clauses.append("(p.id IN (SELECT rowid FROM forum_posts_fts WHERE forum_posts_fts MATCH ?) OR p.title LIKE ? OR p.content LIKE ?)")
        query = '"' + search.replace('"', '""')[:100] + '"'
        params.extend([query, f"%{search}%", f"%{search}%"])
    if unresolved:
        clauses.append("EXISTS (SELECT 1 FROM forum_post_tags pt JOIN forum_tags t ON t.id=pt.tag_id WHERE pt.post_id=p.id AND t.name='求助')")
    order = "p.created_at DESC, p.id DESC"
    if sort == "hot":
        order = "(p.like_count + p.comment_count * 2) DESC, p.created_at DESC"
    params.extend([max(1, min(limit, 100)), max(0, offset)])
    conn = get_conn()
    try:
        rows = conn.execute(
            f"SELECT p.*, EXISTS(SELECT 1 FROM forum_likes l WHERE l.post_id=p.id AND l.user_id=?) AS liked, "
            f"EXISTS(SELECT 1 FROM forum_favorites f WHERE f.post_id=p.id AND f.user_id=?) AS favorited "
            f"FROM forum_posts p WHERE {' AND '.join(clauses)} ORDER BY {order} LIMIT ? OFFSET ?",
            [user_id, user_id, *params],
        ).fetchall()
        tags_by_post: dict[int, list[str]] = {}
        if rows:
            placeholders = ",".join("?" for _ in rows)
            for tag_row in conn.execute(
                "SELECT pt.post_id, t.name FROM forum_post_tags pt "
                "JOIN forum_tags t ON t.id=pt.tag_id "
                f"WHERE pt.post_id IN ({placeholders}) "
                "ORDER BY pt.post_id, t.name",
                [row["id"] for row in rows],
            ):
                tags_by_post.setdefault(tag_row["post_id"], []).append(tag_row["name"])

        result = []
        for row in rows:
            item = dict(row)
            item["tags"] = tags_by_post.get(item["id"], [])
            result.append(item)
        return result
    finally:
        conn.close()


def get_forum_post(post_id: int, increment_view: bool = False) -> Optional[dict]:
    conn = get_conn()
    try:
        if increment_view:
            conn.execute("UPDATE forum_posts SET view_count=view_count+1 WHERE id=? AND status='normal'", (post_id,))
            conn.commit()
        row = conn.execute("SELECT * FROM forum_posts WHERE id=? AND status='normal'", (post_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["tags"] = [r[0] for r in conn.execute(
            "SELECT t.name FROM forum_tags t JOIN forum_post_tags pt ON pt.tag_id=t.id WHERE pt.post_id=? ORDER BY t.name",
            (post_id,),
        )]
        item["comments"] = [dict(r) for r in conn.execute(
            "SELECT id, user_id, content, is_anonymous, created_at FROM forum_comments WHERE post_id=? AND status='normal' ORDER BY created_at",
            (post_id,),
        )]
        return item
    finally:
        conn.close()


def create_forum_comment(user_id: str, post_id: int, content: str, is_anonymous: bool) -> Optional[dict]:
    now = int(time.time())
    conn = get_conn()
    try:
        post = conn.execute("SELECT user_id FROM forum_posts WHERE id=? AND status='normal'", (post_id,)).fetchone()
        if not post:
            return None
        cursor = conn.execute(
            "INSERT INTO forum_comments (post_id, user_id, content, is_anonymous, created_at) VALUES (?, ?, ?, ?, ?)",
            (post_id, user_id, content, int(is_anonymous), now),
        )
        conn.execute("UPDATE forum_posts SET comment_count=comment_count+1, updated_at=? WHERE id=?", (now, post_id))
        if post["user_id"] != user_id:
            conn.execute(
                "INSERT INTO forum_notifications (user_id, kind, content, target_type, target_id, created_at) VALUES (?, 'reply', ?, 'post', ?, ?)",
                (post["user_id"], "有人回应了你的帖子", post_id, now),
            )
        conn.commit()
        return {"id": cursor.lastrowid, "user_id": user_id, "content": content,
                "is_anonymous": bool(is_anonymous), "created_at": now}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def toggle_forum_relation(user_id: str, post_id: int, relation: str) -> Optional[bool]:
    table = "forum_likes" if relation == "like" else "forum_favorites"
    conn = get_conn()
    try:
        exists = conn.execute(f"SELECT 1 FROM {table} WHERE user_id=? AND post_id=?", (user_id, post_id)).fetchone()
        if exists:
            conn.execute(f"DELETE FROM {table} WHERE user_id=? AND post_id=?", (user_id, post_id))
            active = False
        else:
            if not conn.execute("SELECT 1 FROM forum_posts WHERE id=? AND status='normal'", (post_id,)).fetchone():
                return None
            conn.execute(f"INSERT INTO {table} (user_id, post_id, created_at) VALUES (?, ?, ?)", (user_id, post_id, int(time.time())))
            active = True
        if relation == "like":
            conn.execute("UPDATE forum_posts SET like_count=(SELECT COUNT(*) FROM forum_likes WHERE post_id=?) WHERE id=?", (post_id, post_id))
        conn.commit()
        return active
    finally:
        conn.close()


def follow_user(follower_id: str, followed_id: str) -> bool:
    """建立关注关系（幂等：重复关注不会产生脏行）。"""
    conn = get_conn()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO follows (follower_id, followed_id, created_at) VALUES (?, ?, ?)",
            (follower_id, followed_id, int(time.time())),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def unfollow_user(follower_id: str, followed_id: str) -> bool:
    """取消关注（幂等：本来没关注也算成功）。"""
    conn = get_conn()
    try:
        conn.execute(
            "DELETE FROM follows WHERE follower_id=? AND followed_id=?",
            (follower_id, followed_id),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def is_following(follower_id: str, followed_id: str) -> bool:
    if not follower_id or not followed_id:
        return False
    conn = get_conn()
    try:
        return conn.execute(
            "SELECT 1 FROM follows WHERE follower_id=? AND followed_id=?",
            (follower_id, followed_id),
        ).fetchone() is not None
    finally:
        conn.close()


def list_following(follower_id: str) -> set[str]:
    """当前用户关注的全部 uid：列表接口一次查完，避免每条帖子再打一次库。"""
    if not follower_id:
        return set()
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT followed_id FROM follows WHERE follower_id=?", (follower_id,)
        ).fetchall()
        return {row["followed_id"] for row in rows}
    finally:
        conn.close()


def follow_stats(user_id: str) -> dict:
    """粉丝数 / 关注数。"""
    conn = get_conn()
    try:
        followers = conn.execute(
            "SELECT COUNT(*) AS c FROM follows WHERE followed_id=?", (user_id,)
        ).fetchone()["c"]
        following = conn.execute(
            "SELECT COUNT(*) AS c FROM follows WHERE follower_id=?", (user_id,)
        ).fetchone()["c"]
        return {"followers": int(followers), "following": int(following)}
    finally:
        conn.close()


def list_user_public_posts(user_id: str, limit: int = 6) -> list[dict]:
    """用户主页展示用：只取实名的正常帖，匿名帖不归属到个人。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, title, created_at, like_count, comment_count FROM forum_posts "
            "WHERE user_id=? AND status='normal' AND is_anonymous=0 "
            "ORDER BY created_at DESC LIMIT ?",
            (user_id, max(0, min(int(limit), 20))),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def list_forum_tags() -> list[dict]:
    conn = get_conn()
    try:
        return [dict(row) for row in conn.execute(
            "SELECT t.name, COUNT(p.id) AS post_count FROM forum_tags t "
            "LEFT JOIN forum_post_tags pt ON pt.tag_id=t.id "
            "LEFT JOIN forum_posts p ON p.id=pt.post_id AND p.status='normal' "
            "GROUP BY t.id ORDER BY post_count DESC, t.name"
        )]
    finally:
        conn.close()


def create_forum_treehole(user_id: str, content: str, is_anonymous: bool,
                          allow_reply: bool) -> dict:
    now = int(time.time())
    conn = get_conn()
    try:
        cursor = conn.execute(
            "INSERT INTO forum_treeholes (user_id, content, is_anonymous, allow_reply, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, content, int(is_anonymous), int(allow_reply), now),
        )
        conn.commit()
        return {"id": cursor.lastrowid, "user_id": user_id, "content": content,
                "is_anonymous": bool(is_anonymous), "allow_reply": bool(allow_reply),
                "created_at": now, "replies": []}
    finally:
        conn.close()


def list_forum_treeholes(user_id: str = "", mine_only: bool = False, limit: int = 100) -> list[dict]:
    conn = get_conn()
    try:
        clauses = ["status='normal'"]
        params: list = []
        if mine_only:
            clauses.append("user_id=?")
            params.append(user_id)
        params.append(max(1, min(limit, 200)))
        rows = conn.execute(
            f"SELECT * FROM forum_treeholes WHERE {' AND '.join(clauses)} ORDER BY created_at DESC, id DESC LIMIT ?",
            params,
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["replies"] = [dict(reply) for reply in conn.execute(
                "SELECT id, user_id, content, is_anonymous, created_at FROM forum_treehole_replies WHERE treehole_id=? AND status='normal' ORDER BY created_at",
                (item["id"],),
            )]
            result.append(item)
        return result
    finally:
        conn.close()


def create_treehole_reply(user_id: str, treehole_id: int, content: str,
                          is_anonymous: bool) -> Optional[dict]:
    now = int(time.time())
    conn = get_conn()
    try:
        treehole = conn.execute(
            "SELECT user_id, allow_reply FROM forum_treeholes WHERE id=? AND status='normal'",
            (treehole_id,),
        ).fetchone()
        if not treehole or not treehole["allow_reply"]:
            return None
        cursor = conn.execute(
            "INSERT INTO forum_treehole_replies (treehole_id, user_id, content, is_anonymous, created_at) VALUES (?, ?, ?, ?, ?)",
            (treehole_id, user_id, content, int(is_anonymous), now),
        )
        if treehole["user_id"] != user_id:
            conn.execute(
                "INSERT INTO forum_notifications (user_id, kind, content, target_type, target_id, created_at) VALUES (?, 'treehole_reply', ?, 'treehole', ?, ?)",
                (treehole["user_id"], "有人回应了你的树洞", treehole_id, now),
            )
        conn.commit()
        return {"id": cursor.lastrowid, "user_id": user_id, "content": content,
                "is_anonymous": bool(is_anonymous), "created_at": now}
    finally:
        conn.close()


def list_forum_notifications(user_id: str, limit: int = 100) -> list[dict]:
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, kind, content, target_type, target_id, is_read, created_at "
            "FROM forum_notifications WHERE user_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
            (user_id, max(1, min(limit, 200))),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def mark_forum_notification_read(user_id: str, notification_id: int) -> bool:
    conn = get_conn()
    try:
        cursor = conn.execute(
            "UPDATE forum_notifications SET is_read=1 WHERE id=? AND user_id=?",
            (notification_id, user_id),
        )
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def add_forum_report(user_id: str, target_type: str, target_id: int, reason: str) -> int:
    conn = get_conn()
    try:
        cursor = conn.execute(
            "INSERT INTO forum_reports (user_id, target_type, target_id, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, target_type, target_id, reason, int(time.time())),
        )
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def create_broadcast(sender: str, message: str, level: str, target_user: str = "") -> int:
    conn = get_conn()
    try:
        cursor = conn.execute(
            "INSERT INTO broadcast_messages (target_user, sender, message, level, created_at) VALUES (?, ?, ?, ?, ?)",
            (target_user or None, sender, message, level, int(time.time())),
        )
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def get_broadcasts(user_id: str, after_id: int = 0, limit: int = 50) -> list[dict]:
    conn = get_conn()
    try:
        conn.execute("BEGIN")
        latest_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM broadcast_messages").fetchone()[0]
        rows = conn.execute(
            "SELECT id, sender, message, level, created_at FROM broadcast_messages "
            "WHERE id>? AND id<=? AND (target_user IS NULL OR target_user=?) "
            "ORDER BY id DESC LIMIT ?",
            (after_id, latest_id, user_id, max(1, min(limit, 100))),
        ).fetchall()
        return [dict(row) for row in reversed(rows)]
    finally:
        conn.close()
