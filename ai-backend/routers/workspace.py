"""Python 工作区安全运行接口（P0 加固，2026-11-20）。

历史事实：本仓库此前**没有** ``/api/workspace/run``，前端 Python 工作区跑在
浏览器 Pyodide Web Worker 里。本路由是补齐「如果将来需要服务端运行」的安全
实现：AST 白名单 + 隔离子进程 + 中间件限流，并在网关以
``include_in_schema=False`` 注册（保持 99 个 OpenAPI 操作数契约）。

运维开关：``WORKSPACE_RUN_ENABLED=0`` 可直接下线该接口（404）。
"""
from __future__ import annotations

import asyncio
import os

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from dependencies import get_current_user
from services.workspace_sandbox import (
    MAX_SOURCE_CHARS,
    WorkspaceSecurityError,
    run_code,
)

router = APIRouter(tags=["workspace"])


class WorkspaceRunRequest(BaseModel):
    code: str = Field(..., max_length=MAX_SOURCE_CHARS)


def _audit_blocked(username: str, detail: str) -> None:
    try:
        from services import security_audit

        security_audit.record_event(
            "workspace", "blocked_code",
            detail=detail[:200], username=username, severity="warning",
        )
    except Exception:
        # 审计失败不能影响主链路的拒绝结论
        pass


@router.post("/api/workspace/run")
async def run_workspace(
    req: WorkspaceRunRequest,
    current_user: dict = Depends(get_current_user),
):
    """执行经 AST 白名单校验的纯数据代码；危险代码 400，死循环 408。"""
    if os.getenv("WORKSPACE_RUN_ENABLED", "1") != "1":
        raise HTTPException(status_code=404, detail="工作区运行接口已关闭")

    try:
        result = await asyncio.to_thread(run_code, req.code)
    except WorkspaceSecurityError as exc:
        _audit_blocked(str(current_user.get("username", "")), str(exc))
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    if result.get("timeout"):
        return JSONResponse(
            status_code=408,
            content={
                "ok": False,
                "timeout": True,
                "output": result.get("output", ""),
                "detail": result.get("error", "执行超时"),
                "duration_ms": result.get("duration_ms", 0),
            },
        )
    return {
        "ok": result["ok"],
        "output": result["output"],
        "truncated": result.get("truncated", False),
        "returncode": result.get("returncode", 0),
        "duration_ms": result["duration_ms"],
    }
