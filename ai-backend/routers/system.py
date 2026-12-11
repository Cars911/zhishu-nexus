"""健康检查、公网链接、客户端日志/错误上报、上下文构建、服务重启。"""
import asyncio
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request

import database
from auth import get_user, verify_token
from config import Config
from dependencies import get_current_user
from error_reports import _allow_client_error_report, _write_error_report
from events import event_bus
from schemas import ClientErrorReport, ClientLogRequest
from services.security_advanced import admin_guard, default_blocklist
from version import APP_VERSION, APP_VERSION_TAG

router = APIRouter(tags=["system"])

# routers/system.py -> ai-backend -> 项目根；桌面启动器为 PowerShell 脚本。
LAUNCHER_ROOT = Path(__file__).resolve().parents[2]
LAUNCHER_ENTRY = LAUNCHER_ROOT / "智枢控制台.ps1"

POWERSHELL_EXE = shutil.which("pwsh") or shutil.which("powershell") or ""
if not POWERSHELL_EXE and os.name == "nt":
    candidate = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if candidate.exists():
        POWERSHELL_EXE = str(candidate)

RESTART_ARGS = [
    "-NoProfile", "-ExecutionPolicy", "Bypass",
    "-File", str(LAUNCHER_ENTRY),
    "-Headless", "-Action", "Restart", "-AsJson",
]


# ============================================================
#  路由：健康检查
# ============================================================
@router.get("/health")
@router.head("/health", include_in_schema=False)
def health_check():
    return {
        "status": "ok",
        "service": f"AI 网关 {APP_VERSION_TAG}",
        "version": APP_VERSION,
        "features": ["聊天对话", "多模型协同", "画图生成", "地图导航", "联网搜索",
                     "加密存档", "设备配对", "用户认证", "设备风险分级", "SQLite 数据仓"],
        "message": "服务运行正常"
    }


@router.get("/v1/public-links")
def public_links():
    electron_url = os.getenv("ELECTRON_PUBLIC_URL", "").strip()
    if not electron_url.startswith("https://"):
        electron_url = ""
    afdian_url = os.getenv("AFDIAN_URL", Config.AFDIAN_URL).strip()
    if not afdian_url.startswith("https://"):
        afdian_url = ""
    return {"electron_url": electron_url, "afdian_url": afdian_url}


def _is_admin_token(authorization: Optional[str]) -> bool:
    """管理员 token 判定，权限结论统一委托 ``admin_guard``（单一真源）。

    保留 bool 返回值以兼容既有运维脚本 / 单测；``system_restart`` 之外不要
    再用自写的 ``role != "admin"`` 分支。
    """
    if not authorization:
        return False
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    payload = verify_token(parts[1])
    if not payload or default_blocklist().is_blocked(parts[1], payload):
        return False
    user = get_user(payload.get("username", ""))
    if not user:
        return False
    try:
        admin_guard(user)
    except HTTPException:
        return False
    return True


@router.post("/v1/system/restart")
def system_restart(request: Request, authorization: Optional[str] = Header(None)):
    """重启后端服务（用于前端崩溃兜底页触发恢复）。

    安全：必须携带管理员 token。不能使用 request.client.host 判定“本机”，
    因为 cloudflared 隧道转发进来的公网请求同样是 127.0.0.1。
    """
    if not _is_admin_token(authorization):
        raise HTTPException(status_code=403, detail="仅允许管理员触发重启")

    # PowerShell 是唯一桌面启动器；这里以无界面 Restart 动作调用同一份脚本。
    if not LAUNCHER_ENTRY.exists():
        raise HTTPException(status_code=500, detail="启动器不存在")
    if not POWERSHELL_EXE:
        raise HTTPException(status_code=500, detail="未找到 PowerShell")

    try:
        log_path = LAUNCHER_ROOT / "logs" / "launcher-restart.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "ab", buffering=0) as log_file:
            subprocess.Popen(
                [POWERSHELL_EXE] + RESTART_ARGS,
                cwd=str(LAUNCHER_ROOT),
                stdout=log_file,
                stderr=log_file,
                stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        return {"ok": True, "message": "后台重启已发起"}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"重启失败：{exc}")


# ============================================================
#  路由：读档（构建上下文 Prompt）
# ============================================================
@router.get("/v1/context")
def build_context(message: str, current_user: dict = Depends(get_current_user)):
    """读档：角色设定 + 长期记忆 + 历史对话 + 当前输入"""
    prompt = database.build_context_prompt(current_user["username"], message)
    return {"ok": True, "prompt": prompt, "message": "上下文已构建"}


@router.post("/v1/client/log")
async def client_log(
    req: ClientLogRequest,
    current_user: dict = Depends(get_current_user)
):
    """客户端上报日志（供客户端记录本地操作）"""
    user_id = current_user.get("username", "unknown")
    database.add_user_log(user_id, f"client_{req.action}", req.detail, req.level)
    asyncio.create_task(event_bus.publish("client_log", f"用户={user_id}, action={req.action}, level={req.level}", req.level))
    return {"ok": True}


@router.post("/v1/client/error")
async def client_error(req: ClientErrorReport, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    if not _allow_client_error_report(client_ip):
        raise HTTPException(status_code=429, detail="错误上报过于频繁，请稍后重试")

    message = req.message.strip() or "前端未提供错误详情"
    source = req.source.strip() or "frontend"
    username = "anonymous"
    forwarded = request.headers.get("authorization", "").split()
    if len(forwarded) == 2 and forwarded[0].lower() == "bearer":
        payload = verify_token(forwarded[1])
        if payload and get_user(payload.get("username", "")):
            username = payload["username"]

    report_id = _write_error_report(
        message,
        source=f"client:{source}",
        stack=req.stack,
        context={"user": username, "path": request.url.path},
    )
    database.add_user_log(username, "frontend_error", f"report_id={report_id}; source={source}", "error")
    asyncio.create_task(event_bus.publish("client_error", f"用户={username}, report={report_id}", "error"))
    return {"ok": True, "report_id": report_id}