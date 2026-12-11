# ============================================================
#  智枢 - 主入口（装配层）
#  业务路由已按模块拆分到 routers/，公共能力在 events / error_reports /
#  ai_service / settings / schemas 中。这里只负责创建 app、挂中间件、
#  注册路由与全局异常处理，保持所有对外路径不变。
# ============================================================

import asyncio
import logging
import os
import sqlite3
import threading
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

import error_reports  # noqa: F401  安装 sys / threading 全局异常钩子（必须尽早导入）
from logging_setup import configure_logging
from config import Config
from version import APP_NAME, APP_VERSION, APP_VERSION_TAG
from dependencies import get_current_user  # noqa: F401  兼容既有测试的导入路径
from error_reports import _write_error_report
from events import event_bus
from middleware.rate_limit_asgi import DualRateLimitASGIMiddleware
from middleware.trace import TraceIDMiddleware
from middleware.trace import trace_headers
from middleware.workspace_rate_limit import WorkspaceRateLimitMiddleware
from services.security_headers import SecurityHeadersMiddleware
from services.compression import StaticCompressionMiddleware
from services.static_cache import StaticCacheMiddleware
from routers import (
    admin,
    ai_tools,
    archive,
    auth,
    broadcast,
    chat,
    context,
    conversation_import,
    copilot,
    data,
    forum,
    health,
    homework,
    intent,
    knowledge,
    memory,
    pair,
    pin,
    webauthn,
    profile,
    recruitment,
    security,
    system,
    sso,
    tools,
    workspace,
)

# ============================================================
#  创建应用
# ============================================================
# 文档（/docs / /redoc / /openapi.json）默认开启便于本地开发；生产环境把
# DOCS_ENABLED=0 关闭，减少技术栈暴露与接口枚举面（schema 仍可被代码读取，不影响契约测试）。
_DOCS_ENABLED = os.getenv("DOCS_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
app = FastAPI(
    title=APP_NAME,
    description="整合本地Ollama、云端DeepSeek、画图、地图、搜索及协同工作流",
    version=APP_VERSION,
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url="/redoc" if _DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
)

# 让业务 logger 的 INFO 也能落盘（此前无任何 logging 配置，INFO 全部静默丢弃）。
configure_logging()

# 启动期安全提醒：本地假上游 + 生产库会把测试数据写进真实数据库
# （2026-11-23 出现过 726 条 user_id='tester' 的假会话）。
from services import startup_guard as _startup_guard

_guard_warning = _startup_guard.check_upstream_safety()
if _guard_warning:
    logging.getLogger("startup_guard").error("启动安全提醒：%s", _guard_warning)

# 静态资源 gzip：注册在最内层（紧贴路由），只压 .js/.css/.html 这类静态文件，
# 不碰 /v1 接口与 SSE（详见 services/compression.py 的注释）。
app.add_middleware(StaticCompressionMiddleware)
app.add_middleware(StaticCacheMiddleware)

# 全局双重限流（IP 滑动窗口 + 每日 Token 配额）放在 CORS **之内**：
# 这样 429 也带上 Access-Control-Allow-Origin，跨源前端才读得到错误体。
# 必须用纯 ASGI 版本；另外它此前从未注册过（代码在、单测过、线上没有），
# tests/test_rate_limit_asgi.py 里有专门的回归闸门盯着这件事。
app.add_middleware(DualRateLimitASGIMiddleware)

# CORS：默认不允许任意来源。未配置 CORS_ORIGINS 时回落到最小白名单
#（本机开发源 + 正式域名）；生产必须显式配置可信来源以收紧。
DEFAULT_CORS_ORIGINS = [
    # 本机 Electron 客户端（5173）
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    # 本机管理端 admin-console（5174）—— SSO 登录 preflight 的来源
    "http://localhost:5174",
    "http://127.0.0.1:5174",
    # 正式域名
    "https://6i.auxx.cn",
    # 当前实际在用的域名（FRP 免费隧道；HTTPS 未落地，所以 http/https 两条都写）
    "http://zhishu.owo.lat",
    "https://zhishu.owo.lat",
]


def _load_cors_origins() -> list:
    """从环境变量读取可信来源；未配置或仅空白时回落到默认白名单。"""
    raw = (os.getenv("CORS_ORIGINS") or "").strip()
    if not raw:
        return list(DEFAULT_CORS_ORIGINS)
    origins = [o.strip() for o in raw.split(",") if o.strip()]
    return origins or list(DEFAULT_CORS_ORIGINS)


_cors_origins = _load_cors_origins()
# CORS 收紧：方法 / 请求头都改为明确白名单，避免 ``*`` 带来过大攻击面。
# 凭据（cookie）保持默认关闭——本系统 API 走 Bearer，SSO 的 cookie 由网关同源处理。
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "Origin", "X-Requested-With"],
)

# 工作区运行接口的路径级限流：只拦 /api/workspace/run 与 /v1/workspace/run，
# 放在 SecurityHeadersMiddleware 之内，保证连 429 响应也带全套安全响应头。
app.add_middleware(WorkspaceRateLimitMiddleware)

# 安全响应头中间件（CSP / HSTS / X-Frame-Options 等），覆盖所有响应，
# 必须在 CORS 之后注册（作为最外层），确保连 CORS 预检响应也带上安全头。
app.add_middleware(SecurityHeadersMiddleware)

# 全链路 Trace ID：最外层纯 ASGI，给每个响应补 X-Trace-ID 并写入 contextvar，
# 业务日志因此能带同一个 trace_id。默认不逐请求打访问日志（静态资源太多，
# 需要时用 TRACE_LOG_REQUESTS=1 显式打开）。
app.add_middleware(TraceIDMiddleware, log_requests=False)
app.state.event_bus = event_bus

ROUTERS = (
    forum.router,
    chat.router,
    auth.router,
    intent.router,
    homework.router,
    ai_tools.router,
    broadcast.router,
    archive.router,
    context.router,
    data.router,
    admin.router,
    pair.router,
    recruitment.router,
    system.router,
    sso.router,
)
for _router in ROUTERS:
    app.include_router(_router)

# RAG 知识库：本轮只交付底层 API，先冻结对外契约，因此这两个新路由
# 不进入 OpenAPI schema（test_api_contract.py 对接口集合与数量做精确断言）。
# 路由本身照常可调用；前端接入时把 KNOWLEDGE_OPENAPI_VISIBLE=1 打开，
# 并同步 api_contract.json 快照与契约测试的 route count 即可。
app.include_router(
    knowledge.router,
    include_in_schema=os.getenv("KNOWLEDGE_OPENAPI_VISIBLE", "0") == "1",
)

# 个人资料（昵称 / 头像 / 账号信息）：同样默认不进入 OpenAPI，保持既有契约快照；
# 需要文档时把 PROFILE_OPENAPI_VISIBLE=1 打开，并同步 api_contract.json 与契约用例。
app.include_router(
    profile.router,
    include_in_schema=os.getenv("PROFILE_OPENAPI_VISIBLE", "0") == "1",
)

# 对话分享链接导入：安全敏感的写接口，默认不进 OpenAPI 文档面；
# 前端导入弹窗仍可正常调用，需要调试时显式打开 IMPORT_OPENAPI_VISIBLE=1。
app.include_router(
    conversation_import.router,
    include_in_schema=os.getenv("IMPORT_OPENAPI_VISIBLE", "0") == "1",
)

# 设置中心是一个独立页面（不占 SPA 的 hash 路由），静态目录不会自动映射 /settings，
# 这里给一个显式入口；它不参与 OpenAPI 契约。
_FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"


@app.get("/settings", include_in_schema=False)
@app.head("/settings", include_in_schema=False)
def settings_page() -> FileResponse:
    return FileResponse(_FRONTEND_DIR / "settings.html", media_type="text/html")


@app.get("/support", include_in_schema=False)
@app.head("/support", include_in_schema=False)
def support_page() -> FileResponse:
    return FileResponse(_FRONTEND_DIR / "support.html", media_type="text/html")


# 统一斜杠：这些入口在真实浏览器里经常被手输/旧链接带上尾斜杠，
# 交给 StaticFiles 会直接 404。显式 308 到规范地址，查询串原样保留。
@app.get("/settings/", include_in_schema=False)
def settings_slash(request: Request) -> RedirectResponse:
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(url=f"/settings{query}", status_code=308)


@app.get("/support/", include_in_schema=False)
def support_slash(request: Request) -> RedirectResponse:
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(url=f"/support{query}", status_code=308)


@app.get("/docs/", include_in_schema=False)
def docs_slash(request: Request) -> RedirectResponse:
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(url=f"/docs{query}", status_code=308)


@app.get("/app", include_in_schema=False)
def app_no_slash(request: Request) -> RedirectResponse:
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(url=f"/app/{query}", status_code=308)


@app.get("/login-gateway", include_in_schema=False)
def login_gateway_no_slash(request: Request) -> RedirectResponse:
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(url=f"/login-gateway/{query}", status_code=308)


# 深度健康检查：/v1/health/detail（组件级并发探测，任一 down → 503）。
# 只做可观测，不进入 OpenAPI 契约。
app.include_router(health.router, include_in_schema=False)

# 用户级长期记忆 / 历史对话检索：默认不进入 OpenAPI（100-op 契约）。
# 路由只认 current_user["uid"]，无 uid 的历史 token 直接 403。
app.include_router(memory.router, include_in_schema=False)

# 极客百宝箱代理接口：沿用上面 knowledge 的开关模式，默认不进入 OpenAPI，
# 以保证接口契约快照（100 个操作）与既有回归用例不受影响。路由照常可调用，
# 前端只请求自有的 /v1/tools/*；需要开放文档时把 TOOLS_OPENAPI_VISIBLE=1
# 打开，并同步 api_contract.json 快照与契约测试里的 route count。
app.include_router(
    tools.router,
    include_in_schema=os.getenv("TOOLS_OPENAPI_VISIBLE", "0") == "1",
)

# 网络安全分区接口：同样默认不进入 OpenAPI，保持 100 操作数契约不变。
app.include_router(
    security.router,
    include_in_schema=os.getenv("SECURITY_OPENAPI_VISIBLE", "0") == "1",
)

# Python 工作区安全运行接口：AST 白名单 + 子进程隔离 + 中间件限流。
# 默认不进入 OpenAPI（100-op 契约）；WORKSPACE_RUN_ENABLED=0 可直接下线。
app.include_router(workspace.router, include_in_schema=False)

# Copilot 侧边栏：SSE 执行流 + 高危操作的挂起/审批/唤醒。
# 默认不进入 OpenAPI（保持既有契约快照不变）。
app.include_router(copilot.router, include_in_schema=False)
app.include_router(pin.router, include_in_schema=False)
app.include_router(webauthn.router, include_in_schema=False)


# ============================================================
#  全局异常处理
# ============================================================
@app.exception_handler(HTTPException)
async def handle_http_exception(request: Request, exc: HTTPException):
    if exc.status_code < 500:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers,
        )

    report_id = (exc.headers or {}).get("X-Error-Id") or _write_error_report(
        exc.detail,
        source="http",
        context={"method": request.method, "path": request.url.path, "status": exc.status_code},
    )
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": "项目有错误，请联系管理员", "error_id": report_id},
        headers=trace_headers(request, {**(exc.headers or {}), "X-Error-Id": report_id}),
    )


@app.exception_handler(sqlite3.OperationalError)
async def handle_db_operational_error(request: Request, exc: sqlite3.OperationalError):
    """SQLite 锁冲突是并发下的**预期**结果，不该当成 500 未知异常。

    `busy_timeout` 等不到写锁时抛 `database is locked`；给客户端 503 + Retry-After，
    比「项目有错误，请联系管理员」更有信息量，也不会在 error report 里刷噪声。
    """
    from services.error_handlers import is_db_busy, db_busy_response

    if is_db_busy(exc):
        return db_busy_response()
    return JSONResponse(status_code=500, content={"detail": "数据库错误", "error": "db_error"})


@app.exception_handler(Exception)
async def handle_unhandled_exception(request: Request, exc: Exception):
    report_id = _write_error_report(
        exc,
        source="api",
        context={"method": request.method, "path": request.url.path},
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "项目有错误，请联系管理员", "error_id": report_id},
        headers=trace_headers(request, {"X-Error-Id": report_id}),
    )


async def _install_asyncio_exception_handler():
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()

    def report_asyncio_exception(active_loop, context):
        error = context.get("exception") or RuntimeError(context.get("message", "未处理的异步任务异常"))
        # 浏览器关页 / 移动网络切换造成的断连不是服务端缺陷，落到 error_reports
        # 只会刷屏（Windows 上尤其明显：WinError 10054）。直接吞掉，不写报告。
        if isinstance(error, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        if type(error).__name__ in ("ClientDisconnected", "ClientDisconnect"):
            return
        _write_error_report(error, source="asyncio", context={"task": str(context.get("future", ""))[:300]})
        if previous_handler:
            previous_handler(active_loop, context)
        else:
            active_loop.default_exception_handler(context)

    loop.set_exception_handler(report_asyncio_exception)


async def _prewarm_past_memory():
    """可选：后台预热历史记忆向量库，避免重启后第一条对话卡 5~9 秒。

    ``PAST_MEMORY_PREWARM=1`` 才生效（默认关），预热线程是 daemon，失败静默降级。
    """
    if os.getenv("PAST_MEMORY_PREWARM", "0").strip().lower() not in ("1", "true", "yes", "on"):
        return
    # 记忆整体关掉时预热没有意义：chroma 索引 254 MB，白占 ~380 MB 常驻内存
    try:
        from services import past_memory as _pm

        if not _pm.enabled():
            return
    except Exception:  # noqa: BLE001 - 判断失败就按老行为继续，别把启动搞挂
        pass

    def _warm() -> None:
        try:
            from services import past_memory

            past_memory.warm_up()
        except Exception:  # noqa: BLE001 - 预热永远不许影响主流程
            pass

    threading.Thread(target=_warm, name="past-memory-prewarm", daemon=True).start()


app.router.add_event_handler("startup", _install_asyncio_exception_handler)
app.router.add_event_handler("startup", _prewarm_past_memory)
# 流式容灾适配器持有 httpx 连接池，进程退出时优雅释放
app.router.add_event_handler("shutdown", chat.close_adapter)


# ============================================================
#  静态文件挂载（必须放在所有 API 路由之后）
# ============================================================
app.mount(
    "/login-gateway",
    StaticFiles(directory=str(Path(__file__).resolve().parent.parent / "login-gateway"), html=True),
    name="login-gateway",
)
# "/app/" 是宣传门户首屏（/landing/）的对话入口，复用同一份主站 SPA。
# 单独挂载一次，使相对资源（design.css / theme.js / motion.js 等）在
# /app/ 前缀下也能正确解析，而不必复制一份 index.html。
app.mount(
    "/app",
    StaticFiles(directory=str(Path(__file__).resolve().parent / "frontend"), html=True),
    name="frontend-app",
)
app.mount(
    "/",
    StaticFiles(directory=str(Path(__file__).resolve().parent / "frontend"), html=True),
    name="frontend",
)


# ============================================================
#  启动
# ============================================================
if __name__ == "__main__":
    host = Config.GATEWAY_HOST or "0.0.0.0"
    port = int(Config.GATEWAY_PORT or 8000)

    print(f"🚀 {APP_NAME} {APP_VERSION_TAG} 启动中...")
    print(f"📍 访问地址: http://127.0.0.1:{port}")
    print(f"📄 API 文档: http://127.0.0.1:{port}/docs")
    print("🔐 加密存档: POST /v1/archive/init → chunk → complete")
    print("🛡️  设备风险: 五级分级（绿/黄/橙/红/黑）")
    print("💾 SQLite 数据仓: conversations / memories / user_state")
    print("📱 配对引导: GET  /pair/setup")
    print("👤 认证: POST /v1/auth/register | POST /v1/auth/login")
    print("🔑 管理员验证码已从 .env(ADMIN_VERIFY_CODE) 读取（不打印）", flush=True)
    if "*" in _cors_origins:
        print(
            "⚠️  安全提示: 你显式配置了 CORS_ORIGINS=*（允许任意来源跨域）；"
            "生产环境应改为具体的可信来源白名单（见 .env.example）",
            flush=True,
        )
    else:
        print(f"🌐 CORS 允许来源: {', '.join(_cors_origins)}", flush=True)
    uvicorn.run(app, host=host, port=port)
