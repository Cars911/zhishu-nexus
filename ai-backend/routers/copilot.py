"""Copilot 侧边栏后端：SSE 执行流 + 高危操作的人工审批。

路由：
* ``GET  /v1/agent/copilot?query=...&mode=smart&token=...``  → text/event-stream
* ``POST /v1/agent/copilot/approve``  body ``{"task_id": "...", "approved": true}``

鉴权：EventSource 不能自定义请求头，所以除了 ``Authorization: Bearer`` 之外，
额外接受 ``?token=`` 查询参数（与前端扫码/广播 SSE 的用法一致）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, AsyncIterator, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

import auth
from services import copilot_agent

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_QUERY_CHARS = 4000


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _user_from_request(request: Request, token: Optional[str]) -> dict[str, Any]:
    """从 Bearer 头或 ?token= 取身份；取不到就 401。"""
    raw = token
    if not raw:
        header = request.headers.get("authorization") or ""
        if header.lower().startswith("bearer "):
            raw = header[7:].strip()
    if not raw:
        raise HTTPException(status_code=401, detail="未提供认证令牌")
    payload = auth.verify_token(raw)
    if not payload:
        raise HTTPException(status_code=401, detail="认证令牌无效或已过期")
    username = str(payload.get("username") or "")
    user = auth.get_user(username) if username else None
    if not user:
        raise HTTPException(status_code=401, detail="用户不存在")
    uid = str(user.get("uid") or payload.get("uid") or "")
    if not uid:
        raise HTTPException(status_code=403, detail="该账号缺少业务 ID，请重新登录")
    return {"username": username, **user, "uid": uid}


@router.get("/v1/agent/copilot", include_in_schema=False)
async def copilot_stream(
    request: Request,
    query: str,
    mode: str = "smart",
    token: Optional[str] = None,
):
    query = (query or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="query 不能为空")
    if len(query) > MAX_QUERY_CHARS:
        raise HTTPException(status_code=413, detail="query 过长")
    if mode not in copilot_agent.VALID_MODES:
        raise HTTPException(status_code=400, detail="mode 必须是 auto / manual / smart")

    user = _user_from_request(request, token)
    uid = user["uid"]

    async def _events() -> AsyncIterator[str]:
        started = time.monotonic()

        # 用一个小队列把 agent 的 emit 和 SSE 的 yield 解耦：agent 跑在后台任务里，
        # 主协程负责把队列里的内容吐出去，这样 approval_required 等事件能立刻到达浏览器。
        queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

        async def emit(event: dict[str, Any]) -> None:
            await queue.put(_sse(event))

        async def _run() -> None:
            try:
                await copilot_agent.run_agent(query, mode, uid, emit)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 任何异常都要让前端收到一条 error
                logger.warning("copilot 执行失败 type=%s detail=%s", type(exc).__name__, str(exc)[:240])
                # RuntimeError 是我们主动抛出的用户可读错误（模型线路全部不可用等）；
                # 其他异常只暴露类型，避免把上游响应或内部堆栈带到前端。
                detail = str(exc).strip() if isinstance(exc, RuntimeError) else ""
                text = detail or type(exc).__name__
                await queue.put(_sse({"type": "error", "content": f"执行出错：{text}"}))
            finally:
                await queue.put(None)

        task = asyncio.create_task(_run())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            if not task.done():
                task.cancel()
            logger.info(
                "copilot 结束 mode=%s uid=%s 用时=%.2fs",
                mode,
                uid[:12],
                time.monotonic() - started,
            )

    headers = {
        "Cache-Control": "no-cache, no-transform",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return StreamingResponse(_events(), media_type="text/event-stream", headers=headers)


class ApprovalRequest(BaseModel):
    task_id: str = Field(min_length=8, max_length=64)
    approved: bool


@router.post("/v1/agent/copilot/approve", include_in_schema=False)
async def approve(
    payload: ApprovalRequest,
    request: Request,
    token: Optional[str] = None,
):
    user = _user_from_request(request, token)       # 校验身份，并绑定审批归属
    ok = await copilot_agent.resolve(payload.task_id, payload.approved, uid=user["uid"])
    if not ok:
        # 已经超时/已处理/伪造/不属于当前用户的 task_id：告诉前端「这条审批过期了」，
        # 不区分具体原因，避免泄露其他用户的任务是否存在。
        raise HTTPException(status_code=404, detail="审批请求不存在或已过期")
    logger.info("copilot 审批 task=%s approved=%s", payload.task_id[:8], payload.approved)
    return {"ok": True, "task_id": payload.task_id, "approved": payload.approved}
