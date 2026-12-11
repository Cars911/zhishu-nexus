"""深度健康检查：GET /v1/health/detail（可观测性基础设施，零业务侵入）。

契约
----
* 所有组件探测 **异步并发**（``asyncio.gather``），阻塞型 I/O 丢进线程池，
  整体耗时 ≈ 最慢的那个组件，而不是所有组件之和。
* 每个探测独立超时、独立异常隔离；单个组件挂掉不会拖垮整个端点。
* 组件状态：``up`` / ``down`` / ``unconfigured``。
  ``down`` 即降级 → **HTTP 503**；``unconfigured``（可选组件未配置）不算故障。
* 响应体带 ``trace_id``，响应头带 ``X-Trace-ID``（200 与 503 都有）。
* 路由 ``include_in_schema=False``，注册时也请保持隐藏，否则会破坏
  ``test_api_contract.py`` 的 100 操作数契约。

探测清单
--------
1. ``sqlite``（必需）：优先 SQLAlchemy 2.x 执行 ``SELECT 1``；环境里没装
   SQLAlchemy 时自动回落到标准库 ``sqlite3`` 只读连接，语义等价。
   只读探测，数据库文件不存在直接报 down，**不会偷偷建库**。
2. ``redis``（可选）：仅当配置了 ``REDIS_URL`` 才探测 ``PING``。
   本仓库目前没有 Redis，默认返回 ``unconfigured``。
3. ``meituan_longcat`` / ``deepseek``（可选）：读 Config 里的
   ``LONGCAT_*`` / ``DEEPSEEK_*``（真实凭据只在 .env），用轻量
   ``GET /models`` 验证网络 + TLS + 鉴权通道，不产生 token 消耗。
   未配置 Key 或 ``HEALTH_EXTERNAL_PROBES=0`` 时返回 ``unconfigured``。

环境变量
--------
``HEALTH_PROBE_TIMEOUT``（默认 2.0s，单组件超时）、
``HEALTH_EXTERNAL_PROBES``（默认 1）、
``HEALTH_SQLITE_DRIVER``（auto / sqlalchemy / sqlite3，默认 auto）、
``HEALTH_LONGCAT_PROBE_URL`` / ``HEALTH_DEEPSEEK_PROBE_URL``（自定义探测 URL）、
``REDIS_URL``（可选）。
"""
from __future__ import annotations

import asyncio
import importlib.util
import inspect
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from config import Config
from middleware.trace import TRACE_ID_HEADER, get_trace_id
from upstream_transport import httpx_transport_kwargs
from services.structured_logger import StructuredLogger

router = APIRouter(prefix="/v1/health", tags=["observability"])
logger = StructuredLogger("observability.health")

#: 允许测试/运维替换数据库路径；None 表示复用 database.DB_PATH
DB_PATH: Path | None = None

#: (组件名, 模块内探测函数名, 是否必需)
#: 存函数名而不是函数对象，保证 monkeypatch 能在运行时生效
PROBE_SPECS = (
    ("sqlite", "ping_sqlite", True),
    ("redis", "ping_redis", False),
    ("meituan_longcat", "ping_longcat", False),
    ("deepseek", "ping_deepseek", False),
)


# ------------------------------------------------------------------
#  配置读取（每次调用都读，便于运维改 env 后无需重启也能验证）
# ------------------------------------------------------------------
def _probe_timeout() -> float:
    raw = os.getenv("HEALTH_PROBE_TIMEOUT", "").strip()
    try:
        value = float(raw) if raw else 2.0
    except ValueError:
        value = 2.0
    return max(0.01, min(value, 30.0))


def _external_enabled() -> bool:
    return os.getenv("HEALTH_EXTERNAL_PROBES", "1").strip().lower() not in (
        "0", "false", "no", "off",
    )


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _sqlite_driver() -> str:
    requested = os.getenv("HEALTH_SQLITE_DRIVER", "auto").strip().lower()
    if requested not in ("auto", "sqlalchemy", "sqlite3"):
        requested = "auto"
    if requested == "auto":
        return "sqlalchemy" if _has_module("sqlalchemy") else "sqlite3"
    return requested


def _sqlite_path() -> Path:
    if DB_PATH is not None:
        return Path(DB_PATH)
    from database import DB_PATH as project_db_path  # 延迟导入，避免装配期副作用

    return Path(project_db_path)


def _safe_target(url: str) -> str:
    """只暴露 host，不把带 query/凭据的完整 URL 写进响应。"""
    return urlparse(url).netloc or "unknown"


# ------------------------------------------------------------------
#  各组件探测（均为 async，返回 {"status": ..., "detail": ...}）
# ------------------------------------------------------------------
def _sqlite_ping_sync(path: Path, driver: str, timeout: float) -> dict[str, Any]:
    target = path.name
    if not path.exists() or path.is_dir():
        return {
            "status": "down",
            "detail": "SQLite 文件不存在（只读探测，不会创建）",
            "driver": driver,
            "target": target,
        }
    if driver == "sqlalchemy":
        if not _has_module("sqlalchemy"):
            return {
                "status": "down",
                "detail": "HEALTH_SQLITE_DRIVER=sqlalchemy 但未安装 sqlalchemy",
                "driver": "sqlalchemy",
                "target": target,
            }
        from sqlalchemy import create_engine, text

        # Windows 绝对路径用 posix 形式，sqlite3 能直接识别盘符
        engine = create_engine(
            f"sqlite:///{path.resolve().as_posix()}",
            connect_args={"timeout": timeout},
        )
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        finally:
            engine.dispose()
        return {
            "status": "up",
            "detail": "SELECT 1 via SQLAlchemy",
            "driver": "sqlalchemy",
            "target": target,
        }

    # 标准库 sqlite3：mode=ro 保证探测绝不写库、绝不隐式创建文件
    uri = f"{path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=timeout)
    try:
        conn.execute("SELECT 1").fetchone()
    finally:
        conn.close()
    return {
        "status": "up",
        "detail": "SELECT 1 via sqlite3 (read-only)",
        "driver": "sqlite3",
        "target": target,
    }


async def ping_sqlite() -> dict[str, Any]:
    """Ping SQLite：优先 SQLAlchemy，缺失时等价回落到 sqlite3。"""
    result = await asyncio.to_thread(
        _sqlite_ping_sync, _sqlite_path(), _sqlite_driver(), _probe_timeout()
    )
    return result


async def ping_redis() -> dict[str, Any]:
    """Ping Redis：仅当项目配置了 REDIS_URL 且安装了客户端。"""
    url = os.getenv("REDIS_URL", "").strip()
    if not url:
        return {"status": "unconfigured", "detail": "未配置 REDIS_URL，跳过探测"}
    if not _has_module("redis"):
        return {
            "status": "down",
            "detail": "已配置 REDIS_URL，但 redis 客户端未安装（pip install redis）",
            "target": _safe_target(url),
        }
    timeout = _probe_timeout()

    def _do_ping() -> dict[str, Any]:
        import redis

        client = redis.Redis.from_url(
            url, socket_connect_timeout=timeout, socket_timeout=timeout
        )
        try:
            ok = bool(client.ping())
        finally:
            try:
                close = getattr(client, "close", None)
                if callable(close):
                    close()
            except Exception:
                pass
        return {
            "status": "up" if ok else "down",
            "detail": "PING -> PONG" if ok else "PING 未返回 True",
            "target": _safe_target(url),
        }

    return await asyncio.to_thread(_do_ping)


def _upstream_config(kind: str) -> tuple[str, str, str, str, str]:
    if kind == "longcat":
        return (
            (Config.LONGCAT_ENDPOINT or "").strip(),
            (Config.LONGCAT_API_KEY or "").strip(),
            (Config.LONGCAT_MODEL or "").strip(),
            "美团 LongCat",
            os.getenv("HEALTH_LONGCAT_PROBE_URL", "").strip(),
        )
    return (
        (Config.DEEPSEEK_ENDPOINT or "").strip(),
        (Config.DEEPSEEK_API_KEY or "").strip(),
        (Config.DEEPSEEK_MODEL or "").strip(),
        "DeepSeek",
        os.getenv("HEALTH_DEEPSEEK_PROBE_URL", "").strip(),
    )


def _models_url(endpoint: str) -> str:
    """把 /v1/chat/completions 归约成 /v1/models（不消耗 token）。"""
    base = endpoint.rstrip("/")
    suffix = "/chat/completions"
    if base.endswith(suffix):
        base = base[: -len(suffix)]
    return base.rstrip("/") + "/models"


async def _ping_openai_compatible(
    endpoint: str, key: str, model: str, label: str, override: str
) -> dict[str, Any]:
    url = override or _models_url(endpoint)
    target = _safe_target(url)
    timeout = _probe_timeout()
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(timeout), follow_redirects=True,
        **httpx_transport_kwargs(),
    ) as client:
        # 只发 Bearer，不打印、不回显任何凭据
        resp = await client.get(
            url,
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        )
    code = resp.status_code
    if code in (401, 403):
        return {
            "status": "down",
            "detail": f"{label} 鉴权失败 HTTP {code}（检查 API Key）",
            "target": target,
        }
    if code >= 500:
        return {
            "status": "down",
            "detail": f"{label} 上游 HTTP {code}",
            "target": target,
        }
    if code in (404, 405):
        # 有些厂商不实现 /models；能拿到 404/405 说明网络 + TLS + 路由都通
        return {
            "status": "up",
            "detail": f"{label} 连通性正常（HTTP {code}，未实现 /models，仅验证网络/TLS）",
            "target": target,
        }
    return {
        "status": "up",
        "detail": f"{label} HTTP {code}",
        "target": target,
        "model": model,
    }


async def _ping_upstream(kind: str) -> dict[str, Any]:
    if not _external_enabled():
        return {"status": "unconfigured", "detail": "HEALTH_EXTERNAL_PROBES=0，外部探测已关闭"}
    endpoint, key, model, label, override = _upstream_config(kind)
    if not (endpoint and key and model):
        return {
            "status": "unconfigured",
            "detail": f"{label} 未配置（Endpoint/Key/Model 需齐全），跳过探测",
        }
    return await _ping_openai_compatible(endpoint, key, model, label, override)


async def ping_longcat() -> dict[str, Any]:
    return await _ping_upstream("longcat")


async def ping_deepseek() -> dict[str, Any]:
    return await _ping_upstream("deepseek")


# ------------------------------------------------------------------
#  并发调度与降级判定
# ------------------------------------------------------------------
async def _measure(
    name: str, fn_name: str, required: bool, timeout: float
) -> tuple[str, dict[str, Any]]:
    """单组件探测：独立超时 + 独立异常隔离 + 统一延迟统计。"""
    started = time.perf_counter()
    try:
        fn = globals()[fn_name]  # 运行时取，保证 monkeypatch 生效
        outcome = fn()
        result = (
            await asyncio.wait_for(outcome, timeout=timeout)
            if inspect.isawaitable(outcome)
            else outcome
        )
    except asyncio.TimeoutError:
        result = {"status": "down", "detail": f"探测超时（>{timeout:g}s）"}
    except Exception as exc:  # noqa: BLE001 - 健康检查必须吞掉所有组件异常
        result = {
            "status": "down",
            "detail": f"{type(exc).__name__}: {str(exc)[:160]}",
        }
    if not isinstance(result, dict):
        result = {"status": "down", "detail": "探测函数返回了非 dict 结果"}
    result.setdefault("status", "down")
    result.setdefault("detail", "")
    result["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
    result["required"] = required
    return name, result


async def _probe_all(timeout: float) -> dict[str, dict[str, Any]]:
    pairs = await asyncio.gather(
        *(_measure(name, fn_name, required, timeout) for name, fn_name, required in PROBE_SPECS)
    )
    return dict(pairs)


@router.get("/detail", include_in_schema=False)
@router.head("/detail", include_in_schema=False)
async def health_detail(request: Request) -> JSONResponse:
    """深度健康检查：任一组件 down → 503 degraded，否则 200 ok。"""
    timeout = _probe_timeout()
    wall_start = time.perf_counter()
    components = await _probe_all(timeout)
    down = [name for name, item in components.items() if item["status"] == "down"]
    degraded = bool(down)

    state = request.scope.get("state") or {}
    trace_id = state.get("trace_id") or get_trace_id()
    body: dict[str, Any] = {
        "status": "degraded" if degraded else "ok",
        "trace_id": trace_id,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "duration_ms": round((time.perf_counter() - wall_start) * 1000, 2),
        "probe_timeout_s": timeout,
        "down": down,
        "summary": {
            "up": sum(1 for c in components.values() if c["status"] == "up"),
            "down": len(down),
            "unconfigured": sum(
                1 for c in components.values() if c["status"] == "unconfigured"
            ),
        },
        "components": components,
    }
    logger.info(
        "health detail completed",
        status=body["status"],
        down=down,
        duration_ms=body["duration_ms"],
    )

    headers = {"Cache-Control": "no-store"}
    if trace_id and trace_id != "-":
        # 即使没挂 TraceIDMiddleware，本端点自身也保证可追踪
        headers[TRACE_ID_HEADER] = trace_id
    return JSONResponse(
        status_code=503 if degraded else 200,
        content=body,
        headers=headers,
    )
