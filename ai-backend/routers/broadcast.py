"""管理员广播 + 用户 SSE 订阅。"""
import asyncio
import json
import time
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

import database
from auth import get_user, verify_token
from dependencies import require_admin
from services.security_advanced import admin_guard

router = APIRouter(tags=["broadcast"])


# ============================================================
#  实时广播系统（管理员 → 个人/全体，网站内弹窗）
#  user_id -> {connection_token: asyncio.Queue}
#  同一用户多标签页/多端各自一个队列，互不覆盖。
# ============================================================
_broadcast_streams: dict[str, dict[str, asyncio.Queue]] = {}
_broadcast_lock = asyncio.Lock()
_MAX_CONNECTIONS_PER_USER = 5
# 每个 SSE 订阅都常驻一个生成器任务 + 一个队列，单 worker 上不能无限开。
# 单用户 5 条的上限只挡住「一个人开很多标签页」，挡不住「很多账号各开 5 条」，
# 所以再加一条全站总数闸门；到顶就明确 429，而不是慢慢把 worker 拖垮。
_MAX_TOTAL_CONNECTIONS = 200


async def _broadcast_register(user_id: str) -> tuple[str, "asyncio.Queue"]:
    async with _broadcast_lock:
        total = sum(len(q) for q in _broadcast_streams.values())
        if total >= _MAX_TOTAL_CONNECTIONS:
            raise HTTPException(
                429,
                "广播连接数已达上限，请稍后重试",
                headers={"Retry-After": "5"},
            )
        user_queues = _broadcast_streams.setdefault(user_id, {})
        # 超过上限时踢掉最早的连接
        while len(user_queues) >= _MAX_CONNECTIONS_PER_USER:
            oldest = next(iter(user_queues))
            user_queues.pop(oldest, None)
        token = uuid.uuid4().hex
        queue: "asyncio.Queue" = asyncio.Queue(maxsize=100)
        user_queues[token] = queue
        return token, queue


async def _broadcast_unregister(user_id: str, token: str):
    async with _broadcast_lock:
        user_queues = _broadcast_streams.get(user_id)
        if not user_queues:
            return
        user_queues.pop(token, None)
        if not user_queues:
            _broadcast_streams.pop(user_id, None)


async def _broadcast_push(target: str, message: str, level: str, sender: str, broadcast_id: int):
    """target='all' 时广播给所有在线用户；否则只发给指定 user_id"""
    payload = {
        "message": message,
        "level": level,
        "sender": sender,
        "target": target if target != "all" else "全体",
        "ts": time.time(),
        "id": broadcast_id,
    }
    async with _broadcast_lock:
        if target == "all":
            queues = [q for user_queues in _broadcast_streams.values() for q in user_queues.values()]
        else:
            queues = list(_broadcast_streams.get(target, {}).values())

    delivered = 0
    for queue in queues:
        try:
            queue.put_nowait(payload)
            delivered += 1
        except asyncio.QueueFull:
            # 队列满，丢弃这条消息（用户可能没在收听）
            pass
    return delivered


class BroadcastRequest(BaseModel):
    message: str
    target: str = "all"   # 'all' 或具体 user_id
    level: str = "info"   # info / warning / error


@router.post("/v1/admin/broadcast")
async def admin_broadcast(req: BroadcastRequest, current_user: dict = Depends(require_admin)):
    """管理员发送广播：可对个人或全体发送，前端通过 SSE 弹窗显示。

    权限统一走 ``require_admin``（内部委托 ``admin_guard``）；此处再显式
    调一次 ``admin_guard`` 作为纵深防御，避免将来依赖被误改导致裸奔。
    """
    admin_guard(current_user)
    msg = (req.message or "").strip()
    if not msg:
        raise HTTPException(400, "广播内容不能为空")
    if len(msg) > 1000:
        raise HTTPException(400, "广播内容过长（>1000 字符）")
    sender = current_user.get("username", "admin")
    broadcast_id = database.create_broadcast(sender, msg, req.level, "" if req.target == "all" else req.target)
    delivered = await _broadcast_push(req.target, msg, req.level, sender, broadcast_id)
    try:
        database.add_user_log(current_user["username"], "broadcast",
                              f"target={req.target}, level={req.level}, msg={msg[:80]}")
    except Exception:
        pass
    return {
        "ok": True,
        "target": req.target,
        "level": req.level,
        "delivered": delivered,
        "online_users": len(_broadcast_streams),
    }


@router.get("/v1/broadcast/subscribe")
async def broadcast_subscribe(
    request: Request,
    authorization: Optional[str] = Header(None),
    last_event_id: str = Header("0", alias="Last-Event-ID"),
    token: Optional[str] = None,
):
    """SSE 订阅广播。

    浏览器 EventSource 不能自定义 header，因此同时支持 ?token= 查询参数；
    header 优先。支持 Last-Event-ID 断线重放。
    """
    auth_header = authorization or (f"Bearer {token}" if token else None)
    if not auth_header:
        raise HTTPException(401, "未提供认证令牌")
    parts = auth_header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(401, "认证令牌格式错误")
    payload = verify_token(parts[1])
    if not payload:
        raise HTTPException(401, "认证令牌无效或已过期")
    user = get_user(payload["username"])
    if not user:
        raise HTTPException(401, "用户不存在")
    user_id = payload["username"]

    connection_token, queue = await _broadcast_register(user_id)
    try:
        after_id = max(0, int(last_event_id or 0))
    except ValueError:
        after_id = 0
    replay = database.get_broadcasts(user_id, after_id=after_id)

    async def event_stream():
        try:
            yield f"event: hello\ndata: {json.dumps({'user': user_id, 'ts': time.time()}, ensure_ascii=False)}\n\n"
            for msg in replay:
                yield f"id: {msg['id']}\nevent: broadcast\ndata: {json.dumps(msg, ensure_ascii=False)}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15)
                    yield f"id: {msg['id']}\nevent: broadcast\ndata: {json.dumps(msg, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    # 心跳保活
                    yield f"event: ping\ndata: {json.dumps({'ts': time.time()}, ensure_ascii=False)}\n\n"
        finally:
            await _broadcast_unregister(user_id, connection_token)

    return StreamingResponse(event_stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
