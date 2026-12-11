"""用户数据查询（对话/记忆/状态/同步）。"""
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

import database
from dependencies import get_current_user
from services.security_advanced import assert_owner

router = APIRouter(tags=["data"])

_MAX_LIMIT = 200


def _resolve_user_id(user_id: str, current_user: dict, limit: int) -> tuple[str, int]:
    """只允许查询自己的数据；管理员可通过 user_id 查询他人。

    修复 IDOR：原实现直接使用 query 里的 user_id，任何登录用户都能读他人对话/记忆。
    """
    uid = current_user["username"]
    if user_id and user_id != uid:
        # 统一归属判定（支持 uid / username）；非本人且非管理员直接 403
        assert_owner(user_id, current_user, detail="无权查看其他用户的数据")
        uid = user_id
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 50
    limit = max(1, min(limit, _MAX_LIMIT))
    return uid, limit


# ============================================================
#  路由：数据查询（读档）
# ============================================================
@router.get("/v1/data/conversations")
def get_conversations(user_id: str = "", limit: int = 50,
                      current_user: dict = Depends(get_current_user)):
    """查询对话记录（仅本人，管理员可指定他人）"""
    uid, limit = _resolve_user_id(user_id, current_user, limit)
    return {"ok": True, "conversations": database.get_conversations(uid, limit)}


@router.get("/v1/data/memories")
def get_memories(user_id: str = "", limit: int = 100,
                 current_user: dict = Depends(get_current_user)):
    """查询长期记忆（仅本人，管理员可指定他人）"""
    uid, limit = _resolve_user_id(user_id, current_user, limit)
    return {"ok": True, "memories": database.get_memories(uid, limit)}


@router.get("/v1/data/state")
def get_state(current_user: dict = Depends(get_current_user)):
    """查询用户状态（人设等）"""
    state = database.get_user_state(current_user["username"])
    return {"ok": True, "state": state}


@router.get("/v1/data/export", include_in_schema=False)
def export_my_data(current_user: dict = Depends(get_current_user)):
    """导出当前用户的全部数据（对话 / 长期记忆 / 人设状态）为一个 JSON 文件。

    只认 token 里的本人身份，**不接受** user_id 参数——这是隐私导出，不是管理查询。
    不进入 OpenAPI 契约；响应带 Content-Disposition，浏览器可直接存盘。
    """
    uid = current_user["username"]
    exported_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    payload = {
        "ok": True,
        "exported_at": exported_at,
        "user": {
            "username": uid,
            "uid": current_user.get("uid", ""),
        },
        "state": database.get_user_state(uid),
        "memories": database.get_memories(uid, 2000),
        "conversations": database.get_conversations(uid, 2000),
    }
    filename = f"zhishu-data-{exported_at[:10]}.json"
    return JSONResponse(
        content=payload,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/v1/data/sync")
def sync_mark(ids: List[int], current_user: dict = Depends(get_current_user)):
    """标记对话为已同步"""
    database.mark_synced(current_user["username"], ids)
    return {"ok": True, "message": f"已标记 {len(ids)} 条为已同步"}
