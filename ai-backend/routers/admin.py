"""管理后台：统计、日志、聊天记录、数据库浏览、实时事件流。"""
import asyncio
import json
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

import database
from dependencies import require_admin
from events import TooManySubscribers, event_bus

router = APIRouter(tags=["admin"])

_MAX_PAGE_LIMIT = 1000


def _clamp_page(limit: int, offset: int) -> tuple[int, int]:
    """限制分页参数，避免 LIMIT -1 全表扫描或巨大 offset 拖慢数据库。"""
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 100
    try:
        offset = int(offset)
    except (TypeError, ValueError):
        offset = 0
    return max(1, min(limit, _MAX_PAGE_LIMIT)), max(0, offset)


# ============================================================
#  路由：风险日志（管理员）
# ============================================================
@router.get("/v1/admin/risk-logs")
def risk_logs(current_user: dict = Depends(require_admin)):
    """查看风险日志（仅管理员）"""
    return {"ok": True, "logs": database.get_risk_logs(limit=200)}


@router.get("/v1/admin/archives")
def list_archives(current_user: dict = Depends(require_admin)):
    """查看所有存档记录（仅管理员）"""
    conn = database.get_conn()
    rows = conn.execute(
        "SELECT * FROM archives ORDER BY created_at DESC LIMIT 100"
    ).fetchall()
    conn.close()
    return {"ok": True, "archives": [dict(r) for r in rows]}


# ============================================================
#  路由：管理后台 - 用户列表（需管理员权限）
# ============================================================
@router.get("/v1/admin/users")
def admin_users(current_user: dict = Depends(require_admin)):
    """获取所有用户列表（仅管理员）"""
    from auth import _load_users
    users = _load_users()
    user_list = []
    for username, info in users.items():
        user_list.append({
            "username": username,
            "email": info.get("email", ""),
            "role": info.get("role", "user"),
            "created_at": info.get("created_at", "")
        })
    return {"ok": True, "users": user_list, "total": len(user_list)}


@router.get("/v1/admin/chat-stats")
def admin_chat_stats(current_user: dict = Depends(require_admin)):
    """获取所有用户的对话统计（仅管理员）"""
    stats = database.get_conversations_stats()
    return {"ok": True, "stats": stats}


@router.get("/v1/admin/chat-history")
def admin_chat_history(
    user_id: str,
    keyword: str = "",
    limit: int = 100,
    offset: int = 0,
    start_time: int = 0,
    end_time: int = 0,
    current_user: dict = Depends(require_admin)
):
    """
    查询特定用户的聊天历史（仅管理员）
    - user_id: 用户名
    - keyword: 关键词搜索（可选）
    - limit/offset: 分页
    - start_time/end_time: 时间范围（Unix 时间戳，可选）
    """
    limit, offset = _clamp_page(limit, offset)
    result = database.search_conversations(
        user_id=user_id, keyword=keyword, limit=limit,
        offset=offset, start_time=start_time, end_time=end_time
    )
    return {"ok": True, "user_id": user_id, "total": result["total"],
            "messages": result["messages"]}


@router.delete("/v1/admin/chat-history")
def admin_delete_chat_history(
    user_id: str,
    current_user: dict = Depends(require_admin)
):
    """删除特定用户的所有聊天历史（仅管理员）"""
    conn = database.get_conn()
    cur = conn.execute("DELETE FROM conversations WHERE user_id=?", (user_id,))
    conn.commit()
    deleted = cur.rowcount
    conn.close()
    return {"ok": True, "message": f"已删除用户 {user_id} 的 {deleted} 条聊天记录"}


@router.get("/v1/admin/logs")
def admin_logs(
    user_id: str = "",
    action: str = "",
    level: str = "",
    limit: int = 100,
    offset: int = 0,
    current_user: dict = Depends(require_admin)
):
    """查询用户系统日志（仅管理员）"""
    limit, offset = _clamp_page(limit, offset)
    result = database.get_user_logs(
        user_id=user_id, action=action, level=level,
        limit=limit, offset=offset
    )
    return {"ok": True, "total": result["total"], "logs": result["logs"]}


@router.get("/v1/stats/realtime")
def realtime_stats(current_user: dict = Depends(require_admin)):
    """获取实时统计数据（仪表盘，仅管理员）"""
    stats = database.get_realtime_stats()
    return {"ok": True, "stats": stats}


# ============================================================
#  数据库浏览（仅管理员）
# ============================================================
@router.get("/v1/admin/db/tables")
def admin_db_tables(current_user: dict = Depends(require_admin)):
    """列出所有表 + 行数 + 列信息"""
    db = str(database.DB_PATH)
    # 走 database.get_conn()：它会先建目录并确保 schema 已初始化；
    # 直接 sqlite3.connect 在全新测试库/首次启动时会拿到一个空文件。
    conn = database.get_conn()
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")
    tables = []
    for (tname,) in cur.fetchall():
        cur.execute(f"SELECT COUNT(*) FROM [{tname}]")
        cnt = cur.fetchone()[0]
        cur.execute(f"PRAGMA table_info([{tname}])")
        cols = [{"name": r[1], "type": r[2]} for r in cur.fetchall()]
        tables.append({"name": tname, "count": cnt, "columns": cols})
    conn.close()
    return {"ok": True, "db_path": db, "tables": tables}

@router.get("/v1/admin/db/query")
def admin_db_query(
    table: str, limit: int = 50, offset: int = 0,
    current_user: dict = Depends(require_admin)
):
    """查询某张表的数据（bytes 自动转 base64，长文本截断到 200 字符）"""
    limit, offset = _clamp_page(limit, offset)
    import base64
    
    # 1. 硬编码白名单字典，彻底杜绝 SQL 注入
    # 注意：以后新增表，必须在这里加一行
    ALLOWED_TABLES = {
        "archives": "SELECT * FROM [archives]",
        "conversations": "SELECT * FROM [conversations]",
        "devices": "SELECT * FROM [devices]",
        "encrypted_contexts": "SELECT * FROM [encrypted_contexts]",
        "memories": "SELECT * FROM [memories]",
        "risk_logs": "SELECT * FROM [risk_logs]",
        "user_logs": "SELECT * FROM [user_logs]",
        "user_state": "SELECT * FROM [user_state]",
        "forum_posts": "SELECT * FROM [forum_posts]",
        "forum_comments": "SELECT * FROM [forum_comments]",
        "forum_treeholes": "SELECT * FROM [forum_treeholes]",
        "python_projects": "SELECT * FROM [python_projects]",
        "recruitment_applications": "SELECT * FROM [recruitment_applications]"
    }
    
    if table not in ALLOWED_TABLES:
        return {"ok": False, "message": "非法表名或未授权访问"}

    # 2. 使用项目统一的数据库连接池（自动开启 WAL 和 Row 映射）
    conn = database.get_conn()
    try:
        cur = conn.cursor()
        
        # 获取列名
        cur.execute(f"PRAGMA table_info([{table}])")
        col_names = [r["name"] for r in cur.fetchall()]
        
        # 3. 获取总数 (安全的硬编码 SQL)
        count_sql = f"SELECT COUNT(*) as count FROM [{table}]"
        cur.execute(count_sql)
        total = cur.fetchone()["count"]
        
        # 4. 获取分页数据 (安全的硬编码 SQL)
        data_sql = f"{ALLOWED_TABLES[table]} ORDER BY 1 DESC LIMIT ? OFFSET ?"
        cur.execute(data_sql, (limit, offset))
        rows = cur.fetchall()
        
        # 5. 数据脱敏与格式化
        formatted_rows = []
        for row in rows:
            display = {}
            for col_name in col_names:
                v = row[col_name]
                if isinstance(v, bytes):
                    display[col_name] = {
                        "__bytes__": len(v), 
                        "b64": base64.b64encode(v[:32]).decode() + "..."
                    }
                elif isinstance(v, str) and len(v) > 200:
                    display[col_name] = v[:200] + "..."
                else:
                    display[col_name] = v
            formatted_rows.append(display)
            
        return {
            "ok": True, 
            "table": table, 
            "total": total, 
            "rows": formatted_rows, 
            "columns": col_names
        }
        
    except Exception as e:
        return {"ok": False, "message": f"数据库查询失败: {str(e)}"}
    finally:
        conn.close()

@router.get("/v1/admin/db/decrypt-context")
def admin_decrypt_context(
    id: int = 0, user_id: str = "",
    current_user: dict = Depends(require_admin)
):
    """尝试用 STORAGE_MASTER_KEY 解密 encrypted_contexts 的某条"""
    import sqlite3, os, json
    from crypto_core import derive_keys, decrypt_chunk
    from dotenv import load_dotenv
    load_dotenv()
    master_hex = os.environ.get("STORAGE_MASTER_KEY", "")
    if not master_hex:
        return {"ok": False, "message": "未配置 STORAGE_MASTER_KEY"}
    try:
        storage_key = bytes.fromhex(master_hex)
    except Exception:
        return {"ok": False, "message": "STORAGE_MASTER_KEY 格式错误（应为 hex）"}
    db = str(database.DB_PATH)
    conn = sqlite3.connect(db)
    cur = conn.cursor()
    if id:
        cur.execute("SELECT * FROM encrypted_contexts WHERE id=?", (id,))
    elif user_id:
        cur.execute("SELECT * FROM encrypted_contexts WHERE user_id=? ORDER BY id DESC LIMIT 1", (user_id,))
    else:
        return {"ok": False, "message": "需提供 id 或 user_id"}
    row = cur.fetchone()
    if not row:
        return {"ok": False, "message": "未找到记录"}
    cur.execute(f"PRAGMA table_info([encrypted_contexts])")
    col_names = [r[1] for r in cur.fetchall()]
    data = dict(zip(col_names, row))
    blob = data["encrypted_blob"]
    try:
        storage_enc_key, _ = derive_keys(storage_key)
        plaintext = decrypt_chunk(storage_enc_key, blob)
        if isinstance(plaintext, bytes):
            plaintext = plaintext.decode("utf-8", errors="replace")
        # 尝试 JSON 美化
        try: plaintext = json.dumps(json.loads(plaintext), ensure_ascii=False, indent=2)
        except: pass
        return {"ok": True, "id": data["id"], "user_id": data["user_id"],
                "context_name": data["context_name"], "file_hash": data["file_hash"],
                "chunk_count": data["chunk_count"], "created_at": data["created_at"],
                "plaintext": plaintext}
    except Exception as e:
        return {"ok": False, "message": f"解密失败: {e}"}
    finally:
        conn.close()


async def _client_disconnected(request: Request) -> bool:
    """判断客户端是否已断开；拿不到 receive 通道时（例如测试构造的 Request）当作没断。"""
    try:
        return await request.is_disconnected()
    except Exception:
        return False


# ============================================================
#  实时事件流 SSE（仅管理员，订阅所有关键事件）
# ============================================================
@router.get("/v1/admin/stream")
async def admin_stream(
    request: Request,
    # token: str = ""  <-- 删掉这行
):
    from auth import verify_token
    from services.security_advanced import admin_guard, default_blocklist

    auth_header = request.headers.get("Authorization", "")
    real_token = auth_header.replace("Bearer ", "")  # 只从 Header 拿

    if not real_token:
        raise HTTPException(401, "未提供 token")
    payload = verify_token(real_token)
    if not payload or default_blocklist().is_blocked(real_token, payload):
        raise HTTPException(401, "token 无效")
    from auth import get_user

    user = get_user(payload["username"])
    # 统一权限钩子：与 dependencies.require_admin 共用同一份 admin_guard 判定，
    # 避免 SSE 链路自写 role 检查而与主站漂移（且兼容 EventSource 的 Header 传参）。
    admin_guard(user)

    try:
        q = event_bus.subscribe()
    except TooManySubscribers as exc:
        raise HTTPException(
            429,
            "管理事件流连接数已达上限，请稍后重试",
            headers={"Retry-After": "5"},
        ) from exc

    async def gen():
        try:
            last = time.time()
            while True:
                if await _client_disconnected(request):
                    break
                try:
                    evt = await asyncio.wait_for(q.get(), timeout=1.0)
                    # 简化格式：只发 data，不用 event: 前缀
                    # 这样浏览器 EventSource 的 onmessage 能收到所有事件
                    yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    if time.time() - last > 15:
                        yield ": keep-alive\n\n"
                        last = time.time()
                    continue
        finally:
            event_bus.unsubscribe(q)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "Connection": "keep-alive",
                                      "X-Accel-Buffering": "no"})