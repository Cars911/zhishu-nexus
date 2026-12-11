"""第三方 API 聚合平台代理服务（智枢 · 极客百宝箱）。

职责
----
* 上游路径全部由 ``TOOL_SPECS`` 声明式白名单固定，前端无法指定任意路径；
* 所有第三方请求只在本模块内发起，密钥仅从 ``config.Config`` 读取（.env）；
* 高频工具走 SQLite TTL 缓存（``tool_cache``），支持陈旧降级与并发单飞；
* 每一次上游 HTTP 调用都经过 ``tool_api_usage`` 日熔断，防刷爆 3500 积分；
* 统一返回 ``{"code": int, "msg": str, "data": dict}``，HTTP 恒 200。

平台真实返回字段尚未确定时，``_unwrap`` 只做通用包络解包；字段映射集中在
``_normalize`` / ``_normalize_results`` / ``_extract_text``，接入真实平台后
只需调整这几处，不必改动路由与前端。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import date
from typing import Any, AsyncGenerator, NamedTuple
from urllib.parse import quote, urlparse

import requests
from starlette.concurrency import iterate_in_threadpool

import database
from config import Config
from services import http_session
from upstream_transport import requests_transport_kwargs

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 统一返回码（业务码，HTTP 状态恒为 200）
# ---------------------------------------------------------------------------
CODE_OK = 0
CODE_BAD_REQUEST = 400
CODE_NOT_FOUND = 404
CODE_QUOTA_EXCEEDED = 429
CODE_NOT_CONFIGURED = 503
CODE_UPSTREAM_ERROR = 502
CODE_UPSTREAM_TIMEOUT = 504


@dataclass(frozen=True)
class ToolSpec:
    """单个工具的上游声明：路径固定、TTL 固定、参数白名单固定。"""

    name: str
    path: str
    ttl: int = 0
    params: tuple[str, ...] = ()
    cost: int = 1
    compose: bool = False


# 安全红线 3：禁接能力。任何上游路径命中关键词、或单次积分消耗超过上限，
# 模块自检直接拒绝注册，防止后续扩表时误接入高危 / 高消耗接口。
FORBIDDEN_KEYWORDS = (
    "port-scan", "portscan", "ping", "qq", "privacy",
    "code-run", "code-exec", "execute", "sandbox",
    "express", "kuaidi", "shipping", "logistics",
)
MAX_SINGLE_COST = 10

COMPOSE_LOOKUP_PATH = "/dictionary/lookup"
SEARCH_PATH = "/search/aggregate"
OCR_PATH = "/image/ocr"

# TTL 单位：秒。saying 保留 30 分钟随机性，daily_word 天然每日一词。
TOOL_SPECS: dict[str, ToolSpec] = {
    "weather": ToolSpec("weather", "/misc/weather", 3600, ("city",)),
    "hotboard": ToolSpec("hotboard", "/misc/hotboard", 600, ("type",)),
    "holiday": ToolSpec("holiday", "/misc/holiday-calendar", 86400, ("date",)),
    "daily_word": ToolSpec("daily_word", "/daily/word", 86400, (), 2, True),
    "saying": ToolSpec("saying", "/saying/random", 1800),
    "bing_wallpaper": ToolSpec(
        "bing_wallpaper", "/image/bing-daily", 86400, ("format", "resolution")
    ),
    "epic_free": ToolSpec("epic_free", "/game/epic-free", 21600),
}


def _assert_specs_safe() -> None:
    """启动自检：白名单里不得出现禁接能力或高消耗接口。"""
    for name, spec in TOOL_SPECS.items():
        lowered = spec.path.lower()
        if any(word in lowered for word in FORBIDDEN_KEYWORDS):
            raise RuntimeError(f"工具 {name} 命中禁接能力关键词: {spec.path}")
        if spec.cost > MAX_SINGLE_COST:
            raise RuntimeError(f"工具 {name} 单次积分消耗过高: {spec.cost}")
        if not spec.path.startswith("/"):
            raise RuntimeError(f"工具 {name} 上游路径必须以 / 开头")


_assert_specs_safe()


def _allowed_paths() -> frozenset[str]:
    """全部允许发往聚合平台的路径，其他一律拒绝。"""
    paths = {spec.path for spec in TOOL_SPECS.values()}
    paths.update({COMPOSE_LOOKUP_PATH, SEARCH_PATH, OCR_PATH})
    return frozenset(paths)


# ---------------------------------------------------------------------------
# 平台可用性 / 统一响应
# ---------------------------------------------------------------------------
_PLACEHOLDER_HOSTS = (
    "YOUR_API_HOST", "example.com", "待填", "你的", "聚合站域名",
)


def platform_ready() -> bool:
    """凭据与 Base URL 是否已完成配置。

    Key 为空或 Base URL 仍是占位符时返回 False，此时绝不发起外网请求：
    既避免无意义超时（例如中文占位域名），也保证测试环境完全离线。
    """
    if not getattr(Config, "TOOLS_API_KEY", ""):
        return False
    base = getattr(Config, "TOOLS_API_BASE_URL", "") or ""
    if not base.startswith(("http://", "https://")) or not base.isascii():
        return False
    return not any(token in base for token in _PLACEHOLDER_HOSTS)


def _ok(data: Any, *, tool: str = "", cached: bool = False,
        stale: bool = False, fetched_at: int = 0, msg: str = "ok") -> dict:
    """构造成功响应；data 恒为 dict，附带缓存元信息。"""
    meta = {
        "tool": tool,
        "cached": cached,
        "stale": stale,
        "fetched_at": fetched_at or int(time.time()),
    }
    body = dict(data) if isinstance(data, dict) else {"items": data}
    body["_meta"] = meta
    return {"code": CODE_OK, "msg": msg, "data": body}


def _fail(code: int, msg: str, tool: str = "") -> dict:
    """构造失败响应；不暴露上游地址与任何凭据。"""
    return {
        "code": code,
        "msg": msg,
        "data": {"_meta": {"tool": tool, "cached": False, "stale": False}},
    }


class _Upstream(NamedTuple):
    """单次上游调用的中间结果。"""

    code: int
    msg: str
    payload: Any


# ---------------------------------------------------------------------------
# 参数清洗与缓存键
# ---------------------------------------------------------------------------
def _clean_params(spec: ToolSpec, raw: dict) -> dict:
    """只保留白名单参数并清洗，杜绝任意路径拼接 / SSRF 注入。"""
    clean: dict[str, str] = {}
    for key in spec.params:
        value = raw.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if not text or len(text) > 64:
            continue
        # 控制字符与 URL 分隔符一律丢弃，避免参数被拼成另一条上游路径
        if any(ch in text for ch in ("\r", "\n", "/", "\\", "#", "?")):
            continue
        clean[key] = text
    if spec.name == "weather" and "city" not in clean:
        clean["city"] = getattr(Config, "TOOLS_DEFAULT_CITY", "") or "北京"
    if spec.name == "hotboard":
        # 平台把 type 设为必填枚举；前端不传时用后端默认值，
        # 并限定为小写字母/数字/连字符，避免把任意值透传给上游。
        board = (
            clean.get("type")
            or getattr(Config, "TOOLS_DEFAULT_HOTBOARD_TYPE", "weibo")
            or "weibo"
        ).lower()
        if not re.fullmatch(r"[a-z0-9-]{2,32}", board):
            board = "weibo"
        clean["type"] = board
    if spec.name == "bing_wallpaper":
        # 平台默认 format=image 直接返回 WebP 二进制，代理层解析不了 JSON；
        # 这里固定为 json 以拿到图片 URL，并限定分辨率枚举避免大图拖慢首屏。
        clean["format"] = "json"
        if clean.get("resolution") not in ("4k", "1080"):
            clean["resolution"] = "1080"
    return clean


def _cache_key(tool: str, params: dict) -> str:
    """工具名 + 规范化参数摘要，避免超长 / 特殊字符主键。"""
    canonical = json.dumps(
        params, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    return f"{tool}:{digest}"


# ---------------------------------------------------------------------------
# SQLite：幂等建表、缓存读写、日熔断
# ---------------------------------------------------------------------------
_CACHE_DDL = """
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

_TABLES_GUARD = threading.Lock()
_TABLES_READY: set[str] = set()


def _conn():
    """取连接并兜底建表。

    既有测试会 monkeypatch ``database.DB_PATH`` / ``_SCHEMA_READY`` 指向临时库，
    此时主 SCHEMA 可能没跑过本模块的两张表，必须在这里幂等补齐。
    """
    conn = database.get_conn()
    db_key = str(database.DB_PATH)
    with _TABLES_GUARD:
        if db_key not in _TABLES_READY:
            conn.executescript(_CACHE_DDL)
            _TABLES_READY.add(db_key)
    return conn


class _CacheEntry(NamedTuple):
    payload: dict
    fresh: bool
    fetched_at: int
    hit_count: int


def _cache_get(key: str, now: int) -> _CacheEntry | None:
    """读缓存：fresh 直接可用，stale 仅在上游失败时作降级副本。"""
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT payload, fetched_at, expires_at, stale_until, hit_count "
            "FROM tool_cache WHERE cache_key = ?",
            (key,),
        ).fetchone()
        if row is None:
            return None
        fresh = row["expires_at"] > now
        if not fresh and row["stale_until"] <= now:
            return None
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            return None
        conn.execute(
            "UPDATE tool_cache SET hit_count = hit_count + 1 WHERE cache_key = ?",
            (key,),
        )
        conn.commit()
        return _CacheEntry(payload, fresh, row["fetched_at"], row["hit_count"])
    finally:
        conn.close()


def _cache_put(key: str, tool: str, params: dict, payload: dict,
               now: int, ttl: int, grace: int) -> None:
    """写入成功响应，并顺带清理彻底失效的副本（不挂 startup 钩子）。"""
    conn = _conn()
    try:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        raw_params = json.dumps(params, ensure_ascii=False, sort_keys=True)
        conn.execute(
            "INSERT INTO tool_cache "
            "(cache_key, tool, params, payload, fetched_at, expires_at, "
            " stale_until, hit_count) VALUES (?, ?, ?, ?, ?, ?, ?, 0) "
            "ON CONFLICT(cache_key) DO UPDATE SET "
            "tool = excluded.tool, params = excluded.params, "
            "payload = excluded.payload, fetched_at = excluded.fetched_at, "
            "expires_at = excluded.expires_at, stale_until = excluded.stale_until, "
            "hit_count = 0",
            (key, tool, raw_params, body, now, now + ttl, now + ttl + grace),
        )
        conn.execute("DELETE FROM tool_cache WHERE stale_until < ?", (now,))
        conn.commit()
    finally:
        conn.close()


def _consume_quota(tool: str, cost: int = 1) -> bool:
    """占用一次上游调用额度。超限或计数异常时返回 False（fail-safe）。

    用 ``BEGIN IMMEDIATE`` 包住读 + 写，避免并发下超出单日硬上限。
    失败的请求同样计数，防止重试风暴刷爆积分。
    """
    conn = _conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        day = date.today().isoformat()
        now = int(time.time())
        limit = int(getattr(Config, "TOOLS_DAILY_CALL_LIMIT", 100))
        row = conn.execute(
            "SELECT calls FROM tool_api_usage WHERE day = ? AND tool = ?",
            (day, "__all__"),
        ).fetchone()
        if row is not None and row["calls"] >= limit:
            conn.execute(
                "UPDATE tool_api_usage SET blocked = blocked + 1, updated_at = ? "
                "WHERE day = ? AND tool = '__all__'",
                (now, day),
            )
            conn.commit()
            return False
        for name in ("__all__", tool):
            conn.execute(
                "INSERT INTO tool_api_usage "
                "(day, tool, calls, credits, blocked, updated_at) "
                "VALUES (?, ?, 1, ?, 0, ?) "
                "ON CONFLICT(day, tool) DO UPDATE SET "
                "calls = calls + 1, credits = credits + excluded.credits, "
                "updated_at = excluded.updated_at",
                (day, name, cost, now),
            )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        # 只记录异常类型，绝不打印可能含 Key 的异常文本 / URL
        logger.exception("工具额度计数异常 tool=%s", tool)
        return False
    finally:
        conn.close()


def usage_stats() -> dict:
    """查询今日上游调用量，便于运维核对积分消耗。"""
    day = date.today().isoformat()
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT calls, credits, blocked FROM tool_api_usage "
            "WHERE day = ? AND tool = '__all__'",
            (day,),
        ).fetchone()
    finally:
        conn.close()
    limit = int(getattr(Config, "TOOLS_DAILY_CALL_LIMIT", 100))
    calls = row["calls"] if row else 0
    return {
        "day": day,
        "calls": calls,
        "credits": row["credits"] if row else 0,
        "blocked": row["blocked"] if row else 0,
        "limit": limit,
        "remaining": max(0, limit - calls),
    }


# ---------------------------------------------------------------------------
# 并发单飞锁：同一 cache_key 同时只允许一个上游请求
# ---------------------------------------------------------------------------
_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, threading.Lock] = {}


def _lock_for(key: str) -> threading.Lock:
    """按缓存键取锁；字典设上限防止无限增长。"""
    with _LOCKS_GUARD:
        if len(_LOCKS) > 512:
            _LOCKS.clear()
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
        return lock


# ---------------------------------------------------------------------------
# 上游请求
# ---------------------------------------------------------------------------
_SUCCESS_CODES = {"0", "1", "200", "ok", "success", "true"}


def _build_url(path: str, base: str | None = None) -> str:
    """拼接并校验最终 URL 未越出配置的 Base URL（防 SSRF）。

    ``base`` 省略时沿用聚合平台基址（极客百宝箱等工具）；传入时用于
    其它路径前缀不同的接口（如敏感词检测的宿主根）。
    """
    base = (base or getattr(Config, "TOOLS_API_BASE_URL", "") or "").rstrip("/")
    url = f"{base}{path}"
    expected, actual = urlparse(base), urlparse(url)
    if (actual.scheme, actual.netloc) != (expected.scheme, expected.netloc):
        raise ValueError("上游地址越界")
    return url


def _auth() -> tuple[dict, dict]:
    """返回 (headers, 额外 query 参数)；密钥绝不写入日志或缓存。"""
    key = getattr(Config, "TOOLS_API_KEY", "") or ""
    mode = (getattr(Config, "TOOLS_AUTH_MODE", "x-api-key") or "x-api-key").lower()
    headers = {"Accept": "application/json", "User-Agent": "NexusAI/1.0"}
    query: dict[str, str] = {}
    if mode == "bearer":
        headers["Authorization"] = f"Bearer {key}"
    elif mode == "query":
        query[getattr(Config, "TOOLS_AUTH_QUERY_PARAM", "key") or "key"] = key
    else:
        header_name = getattr(Config, "TOOLS_AUTH_HEADER", "X-API-KEY") or "X-API-KEY"
        if header_name.lower() == "authorization":
            headers["Authorization"] = f"Bearer {key}"
        else:
            headers[header_name] = key
    return headers, query


def _unwrap(payload: Any) -> Any:
    """解包上游响应包络，保留原始业务数据。

    注意：UApiPro 成功响应是扁平 JSON（如语录用 ``content``、热榜用
    ``list``），不能把 ``content`` 当成包络键，否则语录正文会被解成字符串
    而丢失 ``source`` / ``author`` 等字段。这里只解 dict/list 型的
    ``data`` / ``result`` / ``results``。
    """
    if not isinstance(payload, dict):
        return payload
    for key in ("data", "result", "results"):
        value = payload.get(key)
        if isinstance(value, (dict, list)) and value not in ([], {}):
            return value
    return payload


def _business_error(payload: Any) -> str:
    """识别上游业务错误码，避免把错误响应缓存 1 小时。"""
    if not isinstance(payload, dict):
        return ""
    code = payload.get("code", payload.get("status"))
    has_explicit_error = bool(payload.get("error")) or payload.get("success") is False
    bad_code = code is not None and str(code).strip().lower() not in _SUCCESS_CODES
    if not (has_explicit_error or bad_code):
        return ""
    message = payload.get("msg") or payload.get("message") or "上游业务错误"
    return str(message)[:120]


def _upstream_transport_kwargs() -> dict:
    """本模块出站点统一走共享传输层（单一真源，见 upstream_transport.py）。

    Windows 上 ``requests`` 会经 ``urllib.request.getproxies()`` 读到注册表的
    WinINET 系统代理；该代理常是 TLS 中间人（自签 CA），会让 certifi 抛
    ``CERTIFICATE_VERIFY_FAILED``。显式传 ``proxies`` 可覆盖它：
    ``None`` = 直连，非空 = 走指定代理。凭据/CA 路径一律走 .env，
    **永不关闭 TLS 校验**（不设 ``verify=False``）。
    """
    return requests_transport_kwargs()



_thread_local = threading.local()


_CompatSession = http_session.CompatSession


def _session() -> http_session.CompatSession:
    """当前线程的复会话（连接池复用，省掉每次新建 TCP+TLS 的 200~300ms）。"""
    return http_session.session()


def reset_sessions() -> None:
    """测试用：关闭并丢弃当前线程的会话。"""
    http_session.reset_sessions()


def _streaming_post(url: str, **kwargs):
    """给 ``asyncio.to_thread`` 用：在目标线程里取该线程自己的 Session。"""
    return _session().post(url, **kwargs)

def _scrub_secrets(text: str) -> str:
    """日志脱敏：query 鉴权模式下 URL 会带 Key，堆栈打印前必须清洗。

    绝不把 API Key / Token 写进日志；除了替换已配置的 Key，还对 URL 查询串里
    ``key=`` / ``token=`` / ``api_key=`` 之类的值做兜底遮蔽。
    """
    if not isinstance(text, str):
        text = str(text)
    key = (getattr(Config, "TOOLS_API_KEY", "") or "").strip()
    if key:
        text = text.replace(key, "***REDACTED***")
    return re.sub(
        r"((?:key|token|api_key|apikey|access_token)=)[^&\s\"'<>]+",
        r"\1***REDACTED***",
        text,
        flags=re.IGNORECASE,
    )


def _log_upstream_exception(tool: str, path: str, exc: BaseException) -> None:
    """把真实异常类型 + 脱敏后的完整堆栈写到 ERROR，供 SRE 定位根因。

    不用 ``logger.exception`` 直接输出：requests 在 query 鉴权模式下会把 Key
    拼进 URL，未清洗的异常文本有凭据泄漏风险。这里只额外打印工具名与上游路径，
    不打印 URL / headers。
    """
    stack = "".join(
        traceback.format_exception(type(exc), exc, exc.__traceback__)
    )
    logger.error(
        "工具上游调用失败 tool=%s path=%s exc_type=%s\n%s",
        tool,
        path,
        f"{type(exc).__module__}.{type(exc).__name__}",
        _scrub_secrets(stack),
    )


def _fail_upstream(tool: str, path: str, exc: BaseException,
                   code: int, hint: str) -> _Upstream:
    """统一构造上游失败结果：先留证据，再返回可区分的业务文案。"""
    _log_upstream_exception(tool, path, exc)
    return _Upstream(code, f"{hint}（{type(exc).__name__}）", None)


def _request(path: str, *, tool: str, method: str = "GET",
             params: dict | None = None, body: dict | None = None,
             cost: int = 1) -> _Upstream:
    """发起一次上游 HTTP 调用：先过白名单与日熔断，再发请求。

    异常按类型分级（Timeout / SSLError / ProxyError / ConnectionError /
    RequestException / 其它），每一类都有独立的返回文案与 ERROR 级堆栈日志。
    绝不把所有错误笼统压缩成「上游服务不可用」。
    """
    if path not in _allowed_paths():
        return _Upstream(CODE_BAD_REQUEST, "上游路径不在白名单内", None)
    if not _consume_quota(tool, cost):
        return _Upstream(CODE_QUOTA_EXCEEDED, "今日工具调用额度已用尽", None)

    try:
        url = _build_url(path)
    except ValueError:
        return _Upstream(CODE_BAD_REQUEST, "上游地址配置非法", None)

    headers, extra_query = _auth()
    query = {**(params or {}), **extra_query}
    timeout = int(getattr(Config, "TOOLS_API_TIMEOUT", 12))
    try:
        resp = requests.request(
            method,
            url,
            headers=headers,
            params=query or None,
            json=body,
            timeout=timeout,
            **_upstream_transport_kwargs(),
        )
    # 子类必须先于父类匹配：SSLError / ProxyError 都继承自 ConnectionError，
    # ConnectTimeout 同时是 Timeout 与 ConnectionError，Timeout 也要排在前面。
    except requests.exceptions.Timeout as exc:
        return _fail_upstream(
            tool, path, exc, CODE_UPSTREAM_TIMEOUT, "上游服务响应超时"
        )
    except requests.exceptions.SSLError as exc:
        return _fail_upstream(
            tool, path, exc, CODE_UPSTREAM_ERROR, "上游 TLS 证书校验失败"
        )
    except requests.exceptions.ProxyError as exc:
        return _fail_upstream(
            tool, path, exc, CODE_UPSTREAM_ERROR,
            "上游代理不可达：检查 HTTP_PROXY / HTTPS_PROXY 是否为失效的本地端口",
        )
    except requests.exceptions.ConnectionError as exc:
        return _fail_upstream(
            tool, path, exc, CODE_UPSTREAM_ERROR,
            "上游连接失败：DNS / 网络 / 防火墙不可达",
        )
    except requests.exceptions.RequestException as exc:
        return _fail_upstream(
            tool, path, exc, CODE_UPSTREAM_ERROR, "上游请求异常"
        )
    except Exception as exc:
        # 兜底：非 requests 体系的异常也不能变成 500，但要留完整堆栈。
        return _fail_upstream(
            tool, path, exc, CODE_UPSTREAM_ERROR,
            "上游调用发生非网络类异常，详见服务端日志",
        )

    if resp.status_code in (401, 403):
        return _Upstream(CODE_UPSTREAM_ERROR, "上游鉴权失败，请检查 API Key 配置", None)
    if resp.status_code == 429:
        return _Upstream(CODE_QUOTA_EXCEEDED, "上游额度已耗尽", None)
    if resp.status_code >= 400:
        logger.warning(
            "工具 %s 上游返回 HTTP %s path=%s", tool, resp.status_code, path
        )
        return _Upstream(
            CODE_UPSTREAM_ERROR, f"上游服务返回 {resp.status_code}", None
        )

    resp.encoding = "utf-8"
    try:
        payload = resp.json()
    except ValueError:
        return _Upstream(CODE_UPSTREAM_ERROR, "上游返回格式异常", None)
    error = _business_error(payload)
    if error:
        return _Upstream(CODE_UPSTREAM_ERROR, error, None)
    return _Upstream(CODE_OK, "ok", _unwrap(payload))


# ---------------------------------------------------------------------------
# 字段归一化：接入真实平台后集中调整这里
# ---------------------------------------------------------------------------
def _extract_word(payload: Any) -> str:
    """从 /daily/word 的响应里取出词条，供 /dictionary/lookup 使用。

    平台返回 ``{lang, category, count, words: [{word, ...}]}``；
    同时兼容直接返回词条字符串或扁平对象的其他平台。
    """
    if isinstance(payload, str):
        return payload.strip()[:64]
    if isinstance(payload, dict):
        words = payload.get("words")
        if isinstance(words, list) and words:
            first = words[0]
            if isinstance(first, str) and first.strip():
                return first.strip()[:64]
            if isinstance(first, dict):
                value = first.get("word") or first.get("name") or ""
                if isinstance(value, str) and value.strip():
                    return value.strip()[:64]
        for key in ("word", "text", "content", "name", "title"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:64]
    return ""


def _extract_text(payload: Any) -> str:
    """从 OCR 响应里取出识别文本（平台字段：text / plain_text / words_result）。"""
    if isinstance(payload, str):
        return payload.strip()
    if isinstance(payload, list):
        lines = [
            str(item.get("text") or item.get("words") or item.get("content") or "")
            for item in payload if isinstance(item, dict)
        ]
        return "\n".join(line for line in lines if line.strip()).strip()
    if isinstance(payload, dict):
        for key in ("plain_text", "text", "content", "result", "ocr_text"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for key in ("words_result", "lines", "blocks", "words"):
            value = payload.get(key)
            if isinstance(value, list):
                return _extract_text(value)
    return ""


def _normalize_results(payload: Any, limit: int = 5) -> list:
    """把搜索结果归一化为 Tavily 兼容结构，可直接拼进 Prompt。"""
    if isinstance(payload, dict):
        for key in ("results", "items", "list", "data"):
            if isinstance(payload.get(key), list):
                payload = payload[key]
                break
    if not isinstance(payload, list):
        return []
    results = []
    for item in payload[:max(1, min(int(limit), 10))]:
        if not isinstance(item, dict):
            continue
        results.append({
            "title": str(item.get("title") or item.get("name") or "")[:200],
            "url": str(item.get("url") or item.get("link") or "")[:500],
            "content": str(
                item.get("content") or item.get("snippet")
                or item.get("description") or item.get("summary")
                or item.get("abstract") or item.get("text") or ""
            )[:1000],
        })
    return results


def _fetch_daily_word(spec: ToolSpec, params: dict) -> _Upstream:
    """组合 /daily/word + /dictionary/lookup，两次调用、一次缓存。"""
    first = _request(spec.path, tool=spec.name, params=params, cost=1)
    if first.code != CODE_OK:
        return first
    word = _extract_word(first.payload)
    if not word:
        return _Upstream(CODE_UPSTREAM_ERROR, "每日一词返回结构异常", None)
    detail = _request(
        COMPOSE_LOOKUP_PATH, tool=spec.name, params={"word": word}, cost=1
    )
    if detail.code != CODE_OK:
        return detail
    return _Upstream(
        CODE_OK, "ok",
        {"word": word, "detail": detail.payload, "source": first.payload},
    )


def _from_upstream(tool: str, upstream: _Upstream) -> dict:
    """把中间结果转成对外统一包络。"""
    if upstream.code != CODE_OK:
        return _fail(upstream.code, upstream.msg, tool)
    return _ok(upstream.payload, tool=tool)


# ---------------------------------------------------------------------------
# 对外主入口
# ---------------------------------------------------------------------------
def fetch_tool(name: str, params: dict | None = None) -> dict:
    """获取一个工具的数据：缓存命中 → 上游调用 → 陈旧降级。

    并发下同一缓存键只有一个请求能穿透到上游（单飞锁），避免多用户同时
    刷新打爆每日 100 次额度。

    ``params["fresh"] == "1"`` 表示强制刷新（前端「换一句」按钮）：跳过
    SQLite 缓存的读写、直接回源，但仍受日熔断与单飞锁保护。该参数不会
    进入上游请求，也不会污染缓存键。
    """
    raw = params or {}
    force = str(raw.get("fresh", "")) == "1"
    spec = TOOL_SPECS.get(name)
    if spec is None:
        return _fail(CODE_NOT_FOUND, "未知工具", name)

    clean = _clean_params(spec, raw)
    now = int(time.time())
    key = _cache_key(name, clean)

    with _lock_for(key):
        entry = None
        if spec.ttl > 0 and not force:
            entry = _cache_get(key, now)
        if entry is not None and entry.fresh:
            return _ok(
                entry.payload, tool=name, cached=True,
                fetched_at=entry.fetched_at,
            )

        if not platform_ready():
            result = _fail(
                CODE_NOT_CONFIGURED,
                "第三方平台尚未配置，请在 .env 填入 TOOLS_API_KEY 与 "
                "TOOLS_API_BASE_URL",
                name,
            )
        elif spec.compose:
            result = _from_upstream(name, _fetch_daily_word(spec, clean))
        else:
            result = _from_upstream(
                name,
                _request(spec.path, tool=name, params=clean, cost=spec.cost),
            )

        # 强制刷新：只返回结果，不写缓存，避免把「换一句」的内容固化 30 分钟
        if result["code"] == CODE_OK and force:
            return result
        if result["code"] == CODE_OK and spec.ttl > 0:
            grace = int(getattr(Config, "TOOLS_STALE_GRACE", 86400))
            _cache_put(key, name, clean, result["data"], now, spec.ttl, grace)
            return result

        # 上游失败：返回过期副本，既不空白也不触发重试风暴
        if entry is not None and not entry.fresh:
            return _ok(
                entry.payload, tool=name, cached=True, stale=True,
                fetched_at=entry.fetched_at, msg="上游暂不可用，展示缓存数据",
            )
        return result


def search_aggregate(query: str, limit: int = 5) -> list:
    """上游 ``POST /search/aggregate``：归一化成 Tavily 兼容结构。

    未配置平台时返回空列表，绝不发起外网请求。
    """
    if not platform_ready() or not query.strip():
        return []
    # 平台 /search/aggregate 只接受 query / site / filetype / fetch_full /
    # sort / time_range，没有 limit 字段；结果条数在本侧裁剪。
    upstream = _request(
        SEARCH_PATH,
        tool="search_aggregate",
        method="POST",
        body={"query": query.strip()[:500]},
    )
    if upstream.code != CODE_OK:
        logger.info("智能搜索不可用: %s", upstream.msg)
        return []
    return _normalize_results(upstream.payload, limit)


def ocr_image(image_bytes: bytes, mime_type: str = "image/jpeg") -> dict:
    """上游 ``POST /image/ocr``：供 ocr_provider 作 OCR.space 的 fallback。

    图片内容不缓存（千变万化），但仍计入日熔断。
    """
    if not platform_ready():
        return {"ok": False, "text": "", "error": "第三方平台未配置"}
    encoded = base64.b64encode(image_bytes).decode("ascii")
    # 平台字段为 image_base64（纯 Base64 或 Data URI 均可），纯 Base64 时
    # 建议同时给 image_name 以便推断扩展名；不可与 file / url 同时提交。
    ext = "png" if "png" in (mime_type or "").lower() else "jpg"
    upstream = _request(
        OCR_PATH,
        tool="image_ocr",
        method="POST",
        body={
            "image_base64": encoded,
            "image_name": f"nexus_ocr.{ext}",
            "need_location": False,
        },
    )
    if upstream.code != CODE_OK:
        return {"ok": False, "text": "", "error": upstream.msg}
    text = _extract_text(upstream.payload)
    if not text:
        return {"ok": False, "text": "", "error": "未识别到文本"}
    return {"ok": True, "text": text, "error": None}


# ---------------------------------------------------------------------------
# 前端灰度配置 + 壁纸同域下载
# ---------------------------------------------------------------------------
# 壁纸 CDN 域名白名单：下载代理只从自身缓存里取 URL，并二次校验 host，
# 前端无法传任意地址，杜绝 SSRF / 内网探测。
_ALLOWED_IMAGE_HOSTS = (
    "bing.com", "bing.net", "akamaized.net", "microsoft.com", "windows.com",
)
_WALLPAPER_MAX_BYTES = 12 * 1024 * 1024


def widget_config() -> dict:
    """前端初始化用的灰度配置；改 .env 后重启后端即生效。"""
    return {
        "widget_enabled": bool(getattr(Config, "TOOLS_WIDGET_ENABLED", True)),
        "cache_ttl_seconds": 600,
        "daily_call_limit": int(getattr(Config, "TOOLS_DAILY_CALL_LIMIT", 100)),
    }


def wallpaper_download() -> tuple[bytes, str, str]:
    """取当前 Bing 壁纸的二进制，供后端同域 ``attachment`` 下载。

    跨域图片的 ``<a download>`` 会被浏览器忽略（手机端尤甚），因此由后端
    代理一层：URL 来自自身 SQLite 缓存（通常零上游调用），返回同域响应并
    带 ``Content-Disposition: attachment``，电脑可直接保存、手机可长按保存。
    这是 CDN 直链，不消耗聚合平台积分，也不计入日熔断。

    返回 ``(content, media_type, filename)``，失败抛 ``RuntimeError``。
    """
    result = fetch_tool("bing_wallpaper")
    if result["code"] != CODE_OK:
        raise RuntimeError(result["msg"])

    body = result["data"]
    url = str(body.get("image_url_4k") or body.get("image_url") or "")
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    allowed = any(
        host == suffix or host.endswith("." + suffix)
        for suffix in _ALLOWED_IMAGE_HOSTS
    )
    if parsed.scheme != "https" or not allowed:
        raise RuntimeError("壁纸地址不在允许的图片域名内")

    timeout = int(getattr(Config, "TOOLS_API_TIMEOUT", 12))
    try:
        with _session().get(
            url, timeout=timeout, stream=True,
            headers={"User-Agent": "NexusAI/1.0", "Accept": "image/*"},
            **_upstream_transport_kwargs(),
        ) as resp:
            if resp.status_code != 200:
                raise RuntimeError(f"图片 CDN 返回 HTTP {resp.status_code}")
            media_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
            if not media_type.startswith("image/"):
                raise RuntimeError("上游返回的不是图片")
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_content(65536):
                total += len(chunk)
                if total > _WALLPAPER_MAX_BYTES:
                    raise RuntimeError("壁纸文件过大")
                chunks.append(chunk)
    except requests.RequestException as exc:
        raise RuntimeError(f"图片 CDN 不可用: {type(exc).__name__}") from exc

    ext = "png" if "png" in media_type else "webp" if "webp" in media_type else "jpg"
    day = str(body.get("date") or date.today().isoformat())
    return b"".join(chunks), media_type, f"bing-wallpaper-{day}.{ext}"


# ---------------------------------------------------------------------------
# 论坛内容安全：敏感词检测（复用聚合平台，不计入极客百宝箱日熔断）
# ---------------------------------------------------------------------------
# 设计要点（与极客百宝箱的工具调用严格区分）：
#   * 这是「写路径同步网关」，超时短（PROFANITY_TIMEOUT，默认 3s）；
#   * 完全不消耗 TOOLS_DAILY_CALL_LIMIT 的 100/天额度，避免论坛/工具互相拖累；
#   * fail-open：远端超时/失败 → 本地兜底 → 仍不可用则放行，绝不阻塞发帖；
#   * 命中判定对平台响应做宽口径兼容，上线前需与平台确认真实字段。
@dataclass
class ProfanityResult:
    """敏感词检测结果。

    source: "remote"（远端命中） | "local_fallback"（本地兜底命中）
            | "open"（放行：未配置 / 空文本 / 远端失败且无本地命中）
    """

    hit: bool
    words: list
    source: str
    error: str | None


# 本地兜底词库占位：默认空，由运维通过 PROFANITY_LOCAL_WORDS 注入。
# 切勿在代码内硬编码真实敏感词；为空时本地兜底不生效（等价于纯失败放行）。
_BUILTIN_LOCAL_WORDS: tuple = ()


def _strip_api_suffix(base: str) -> str:
    """截掉基址尾部可能携带的 /api/v1 或 /api 版本段，得到宿主根。

    工具基址既可能是 https://HOST/api（旧约定），也可能是
    https://HOST/api/v1（UApiPro 现状），甚至 https://HOST。统一截到宿主根，
    后续再以完整路径 /api/v1/... 拼接，避免变成 …/api/v1/api/v1/… 导致 404。
    """
    base = (base or "").rstrip("/")
    low = base.lower()
    if low.endswith("/api/v1"):
        base = base[:-7]
    elif low.endswith("/api"):
        base = base[:-4]
    return base


def _derive_profanity_base() -> str:
    """从聚合平台基址推导出检测接口的宿主根。

    工具基址形如 https://HOST/api/v1（UApiPro 现状）或 https://HOST/api（旧约定），
    检测接口是完整路径 /api/v1/text/...，需截掉尾部版本段得到宿主根再拼接，
    避免变成 …/api/v1/api/v1/… 而 404。
    """
    base = (getattr(Config, "TOOLS_API_BASE_URL", "") or "").rstrip("/")
    return _strip_api_suffix(base) or "https://invalid.invalid"


def _load_local_words() -> tuple:
    """汇总本地兜底词库：环境变量优先，叠加内置占位（默认空）。去重保序。"""
    env = (getattr(Config, "PROFANITY_LOCAL_WORDS", "") or "").strip()
    words = [w.strip() for w in env.split(",") if w.strip()] if env else []
    words.extend(_BUILTIN_LOCAL_WORDS)
    seen: set = set()
    out: list = []
    for word in words:
        key = word.lower()
        if key and key not in seen:
            seen.add(key)
            out.append(word)
    return tuple(out)


def _extract_profanity_words(payload: Any) -> list:
    """从响应里取出命中的敏感词列表，兼容多种字段名 / 结构。"""
    if not isinstance(payload, dict):
        return []
    for key in (
        "words", "matched", "matches", "hits", "sensitive_words",
        "bad_words", "word_list", "list", "results",
    ):
        value = payload.get(key)
        if isinstance(value, list) and value:
            found: list = []
            for item in value[:20]:
                if isinstance(item, str) and item.strip():
                    found.append(item.strip())
                elif isinstance(item, dict):
                    leaf = item.get("word") or item.get("text") or item.get("name")
                    if isinstance(leaf, str) and leaf.strip():
                        found.append(leaf.strip())
            if found:
                return found
    return []


def _parse_profanity_hit(payload: Any) -> tuple[bool, list]:
    """宽口径判定是否命中。

    1) 显式布尔标志为 true → 命中；
    2) 否则若返回了非空命中词列表 → 命中（平台返回命中词即代表发现）；
    3) 其余 → 未命中。
    """
    if not isinstance(payload, dict):
        return False, []
    body = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    for flag in (
        "hit", "has_sensitive", "sensitive", "is_sensitive", "blocked",
        "is_blocked", "dirty", "is_dirty", "bad", "is_bad",
        "contains_sensitive", "has_badword", "profane",
    ):
        if body.get(flag, payload.get(flag)) is True:
            return True, _extract_profanity_words(body) or _extract_profanity_words(payload)
    words = _extract_profanity_words(body) or _extract_profanity_words(payload)
    if words:
        return True, words
    return False, []


def _profanity_remote(text: str) -> tuple[bool, list]:
    """调用聚合平台的敏感词检测；任何异常都上抛，交由 check_profanity 降级。"""
    if not platform_ready():
        raise RuntimeError("聚合平台未配置，跳过敏感词检测")
    base = _strip_api_suffix(getattr(Config, "PROFANITY_API_BASE_URL", "") or _derive_profanity_base())
    url = _build_url("/api/v1/text/profanitycheck", base)
    headers, extra_query = _auth()
    timeout = int(getattr(Config, "PROFANITY_TIMEOUT", 3))
    try:
        resp = _session().post(
            url, headers=headers, params=extra_query or None,
            json={"text": text}, timeout=timeout,
            **_upstream_transport_kwargs(),
        )
    except requests.Timeout as exc:
        raise RuntimeError("敏感词接口超时") from exc
    except requests.RequestException as exc:
        raise RuntimeError("敏感词接口网络异常") from exc
    if resp.status_code >= 400:
        raise RuntimeError(f"敏感词接口返回 HTTP {resp.status_code}")
    try:
        payload = resp.json()
    except ValueError:
        raise RuntimeError("敏感词接口返回格式异常")
    return _parse_profanity_hit(payload)


def _local_profanity_hit(text: str) -> list:
    """本地保守兜底：子串匹配，大小写不敏感（中文无词边界）。"""
    words = _load_local_words()
    if not words:
        return []
    lowered = text.lower()
    return [word for word in words if word and word.lower() in lowered]


def check_profanity(text: str) -> ProfanityResult:
    """同步、fail-open 的敏感词检测，供论坛发帖 / 评论 / 树洞落库前调用。

    绝不因为审核服务异常而阻塞用户：远端失败 → 本地兜底 → 仍不可用则放行。
    """
    if not bool(getattr(Config, "PROFANITY_ENABLED", True)):
        return ProfanityResult(hit=False, words=[], source="open", error=None)
    text = (text or "").strip()
    if not text:
        return ProfanityResult(hit=False, words=[], source="open", error=None)
    try:
        hit, words = _profanity_remote(text)
        return ProfanityResult(hit=hit, words=words, source="remote", error=None)
    except Exception:
        logger.warning("敏感词远端检测失败，尝试本地兜底 text_len=%d", len(text))
    if bool(getattr(Config, "PROFANITY_LOCAL_FALLBACK_ENABLED", True)):
        local = _local_profanity_hit(text)
        if local:
            return ProfanityResult(hit=True, words=local, source="local_fallback", error=None)
    return ProfanityResult(hit=False, words=[], source="open", error=None)


# ---------------------------------------------------------------------------
# 答案之书（玄学随机答案）：免费接口，不缓存、直接透传，不计入日熔断
# ---------------------------------------------------------------------------
def ask_answerbook(question: str) -> dict:
    """答案之书：玄学随机答案，免费接口。

    与极客百宝箱的工具（fetch_tool）严格区分：这里不经过 SQLite 缓存与日熔断
    额度——既避免玄学随机答案被固化，也避免挤占 widgets 的 100/天额度。
    返回统一包络 {"code", "msg", "data": {question, answer}}，成功 code=0。
    """
    text = (question or "").strip()
    if not text:
        return _fail(CODE_BAD_REQUEST, "问题不能为空", "answerbook")
    text = text[:200]
    if not platform_ready():
        return _fail(
            CODE_NOT_CONFIGURED,
            "第三方平台尚未配置，请在 .env 填入 TOOLS_API_KEY 与 TOOLS_API_BASE_URL",
            "answerbook",
        )
    # 复用极客百宝箱接口的宿主根（与敏感词检测同一套推导），拼 /api/v1 版本路径
    base = _strip_api_suffix(getattr(Config, "PROFANITY_API_BASE_URL", "") or _derive_profanity_base())
    url = _build_url("/api/v1/answerbook/ask", base)
    headers, extra_query = _auth()
    params = {**(extra_query or {}), "question": text}
    timeout = int(getattr(Config, "TOOLS_API_TIMEOUT", 12))
    try:
        resp = _session().get(
            url, headers=headers, params=params, timeout=timeout,
            **_upstream_transport_kwargs(),
        )
    except requests.Timeout:
        logger.warning("答案之书上游超时")
        return _fail(CODE_UPSTREAM_TIMEOUT, "答案之书响应超时，请稍后重试", "answerbook")
    except requests.RequestException:
        logger.warning("答案之书上游网络异常")
        return _fail(CODE_UPSTREAM_ERROR, "答案之书暂时不可用，请稍后重试", "answerbook")
    if resp.status_code >= 400:
        logger.warning("答案之书上游返回 HTTP %s", resp.status_code)
        return _fail(CODE_UPSTREAM_ERROR, f"答案之书返回 {resp.status_code}", "answerbook")
    try:
        payload = resp.json()
    except ValueError:
        return _fail(CODE_UPSTREAM_ERROR, "答案之书返回格式异常", "answerbook")
    data = _unwrap(payload)
    if not isinstance(data, dict):
        return _fail(CODE_UPSTREAM_ERROR, "答案之书返回结构异常", "answerbook")
    answer = data.get("answer")
    if answer is None:
        answer = data.get("content") or data.get("text") or data.get("reply")
    if answer is None or (isinstance(answer, str) and not answer.strip()):
        return _fail(CODE_UPSTREAM_ERROR, "答案之书未返回有效答案", "answerbook")
    question_out = data.get("question")
    if not isinstance(question_out, str) or not question_out.strip():
        question_out = text
    return _ok({"question": question_out, "answer": str(answer)}, tool="answerbook")


# ---------------------------------------------------------------------------
# 时间差 / 随机图片 / Gravatar 头像（均为免费工具：不经过 SQLite 缓存与日熔断）
# ---------------------------------------------------------------------------

def _normalize_datetime(value: str) -> str:
    """把 datetime-local（YYYY-MM-DDTHH:MM）等常见输入规范为 UApiPro date-diff
    接受的 'YYYY-MM-DD HH:MM:SS'。UApiPro 对 'T' 分隔符识别不稳，统一转空格并补秒。
    """
    v = (value or "").strip()
    if not v:
        return v
    v = v.replace("T", " ").replace("t", " ")   # 兼容大小写 T
    parts = v.split(" ")
    if len(parts) == 2:                          # 仅日期+时间，补秒
        date_part, time_part = parts
        if time_part.count(":") == 1:
            time_part = time_part + ":00"
        v = f"{date_part} {time_part}"
    return v


def _map_uapipro_lang(code: str) -> str:
    """把 ISO / 中文 语言代码映射到 UApiPro translate 的 to_lang / from_lang 取值
    （仅接受 '中文' / '英文' / 'auto'，默认目标语言中文）。"""
    c = (code or "").strip().lower()
    if c in ("zh", "zh-cn", "zh-tw", "chinese", "中文"):
        return "中文"
    if c in ("en", "eng", "english", "英文"):
        return "英文"
    return "中文"


def date_diff(start_date: str, end_date: str) -> dict:
    """时间差计算：代理上游 POST /api/v1/misc/date-diff。

    与答案之书一致——免费、不缓存、不计入日熔断额度；时间差虽是确定性结果，
    但调用频率低且上游返回结构未定，先直接透传其 data 字段。
    """
    s = (start_date or "").strip()
    e = (end_date or "").strip()
    if not s or not e:
        return _fail(CODE_BAD_REQUEST, "开始时间与结束时间均不能为空", "date_diff")
    if not platform_ready():
        return _fail(
            CODE_NOT_CONFIGURED,
            "第三方平台尚未配置，请在 .env 填入 TOOLS_API_KEY 与 TOOLS_API_BASE_URL",
            "date_diff",
        )
    base = _strip_api_suffix(getattr(Config, "PROFANITY_API_BASE_URL", "") or _derive_profanity_base())
    url = _build_url("/api/v1/misc/date-diff", base)
    headers, extra_query = _auth()
    timeout = int(getattr(Config, "TOOLS_API_TIMEOUT", 12))
    try:
        resp = _session().post(
            url, headers=headers, params=extra_query or None,
            json={"start_date": _normalize_datetime(s), "end_date": _normalize_datetime(e)},
            timeout=timeout,
            **_upstream_transport_kwargs(),
        )
    except requests.Timeout:
        return _fail(CODE_UPSTREAM_TIMEOUT, "时间差计算响应超时，请稍后重试", "date_diff")
    except requests.RequestException:
        return _fail(CODE_UPSTREAM_ERROR, "时间差计算暂时不可用，请稍后重试", "date_diff")
    if resp.status_code >= 400:
        return _fail(CODE_UPSTREAM_ERROR, f"时间差计算返回 {resp.status_code}", "date_diff")
    try:
        payload = resp.json()
    except ValueError:
        return _fail(CODE_UPSTREAM_ERROR, "时间差计算返回格式异常", "date_diff")
    data = _unwrap(payload)
    if not isinstance(data, dict):
        return _fail(CODE_UPSTREAM_ERROR, "时间差计算返回结构异常", "date_diff")
    return _ok(data, tool="date_diff")


def _extract_image_url(data) -> str:
    """从上游响应里递归寻找第一个 http(s) 图片地址（兼容 url/data.url/image 等）。"""
    if isinstance(data, str):
        try:
            return data if urlparse(data).scheme in ("http", "https") else ""
        except ValueError:
            return ""
    if isinstance(data, list):
        for item in data:
            found = _extract_image_url(item)
            if found:
                return found
        return ""
    if isinstance(data, dict):
        for key in ("url", "image", "image_url", "link", "src", "pic", "cover"):
            if key in data:
                found = _extract_image_url(data[key])
                if found:
                    return found
        for value in data.values():
            found = _extract_image_url(value)
            if found:
                return found
    return ""


def resolve_random_image() -> dict:
    """随机图片：解析上游 /api/v1/random/image。

    - 上游返回 JSON（含图片地址）：307 重定向到该地址（浏览器 <img> 直接展示，
      不受 CORS 限制，且天然支持 loading="lazy"）。
    - 上游直接返回图片二进制：同源字节代理返回（避免暴露上游、兼容鉴权）。
    两种情况都不缓存（Cache-Control: no-store）。
    """
    if not platform_ready():
        return _fail(CODE_NOT_CONFIGURED, "第三方平台尚未配置", "random_image")
    base = _strip_api_suffix(getattr(Config, "PROFANITY_API_BASE_URL", "") or _derive_profanity_base())
    url = _build_url("/api/v1/random/image", base)
    headers, extra_query = _auth()
    timeout = int(getattr(Config, "TOOLS_API_TIMEOUT", 12))
    try:
        resp = _session().get(
            url, headers=headers, params=extra_query or None,
            timeout=timeout, allow_redirects=True,
            **_upstream_transport_kwargs(),
        )
    except requests.Timeout:
        return _fail(CODE_UPSTREAM_TIMEOUT, "随机图片响应超时，请稍后重试", "random_image")
    except requests.RequestException:
        return _fail(CODE_UPSTREAM_ERROR, "随机图片暂时不可用，请稍后重试", "random_image")
    if resp.status_code >= 400:
        return _fail(CODE_UPSTREAM_ERROR, f"随机图片返回 {resp.status_code}", "random_image")
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "application/json" in ctype or (ctype and not ctype.startswith("image/")):
        try:
            payload = resp.json()
        except ValueError:
            return _fail(CODE_UPSTREAM_ERROR, "随机图片返回格式异常", "random_image")
        img_url = _extract_image_url(_unwrap(payload))
        if not img_url:
            return _fail(CODE_UPSTREAM_ERROR, "随机图片未返回可用地址", "random_image")
        return {"kind": "redirect", "url": img_url}
    return {"kind": "image", "content": resp.content, "content_type": ctype or "image/jpeg"}


def build_gravatar(email: str, size: int = 200, default: str = "identicon") -> dict:
    """Gravatar 头像：根据邮箱本地计算 MD5 并构造公开头像地址。

    不依赖聚合平台、不发上游请求、不计额度；返回 307 重定向地址由前端 <img> 直接展示。
    """
    email = (email or "").strip().lower()
    if not email or "@" not in email or len(email) > 254:
        return _fail(CODE_BAD_REQUEST, "邮箱格式不正确", "avatar")
    try:
        size_i = int(size)
    except (TypeError, ValueError):
        size_i = 200
    size_i = max(1, min(size_i, 2000))
    digest = hashlib.md5(email.encode("utf-8")).hexdigest()
    default = (default or "identicon")[:32]
    url = (
        f"https://www.gravatar.com/avatar/{digest}"
        f"?s={size_i}&d={quote(default)}&r=g"
    )
    return {"url": url}


def fetch_remote_image(url: str, timeout: int = 4) -> bytes:
    """同域代理：服务端拉取外部图片字节并返回；失败抛异常由调用方回退。

    gravatar.com 在部分网络环境不可达，因此这里只负责「尽力回源」，任何异常
    （连接拒绝 / DNS / 超时 / 非图片响应）都向上抛出，由路由回退到本地 SVG。
    """
    resp = _session().get(url, timeout=timeout, **_upstream_transport_kwargs())
    resp.raise_for_status()
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "image" not in ctype:
        raise ValueError("远端返回非图片内容")
    return resp.content


def gravatar_identicon_svg(email: str, size: int = 120) -> str:
    """本地生成确定性 SVG 头像（identicon 风格），完全不依赖 gravatar.com。

    用邮箱 MD5 派生对称 5x5 图案 + 配色，保证任何环境都能渲染出稳定且唯一的头像，
    彻底避免 gravatar.com 不可达时 <img> 裂图。
    """
    email = (email or "").strip().lower() or "unknown"
    digest = hashlib.md5(email.encode("utf-8")).hexdigest()
    hue = int(digest[:2], 16)
    fg = f"hsl({hue}, 62%, 45%)"
    bg = f"hsl({(hue + 40) % 360}, 32%, 88%)"
    cells = []
    for row in range(5):
        for col in range(3):                       # 仅左侧 3 列决定，右侧镜像
            if int(digest[(row * 3 + col) % 32], 16) % 2 == 0:
                cells.append((col, row))
                if col != 2:                        # 中间列不镜像
                    cells.append((4 - col, row))
    unit = 100 / 5
    rects = "".join(
        f'<rect x="{c * unit:.2f}" y="{r * unit:.2f}" width="{unit:.2f}" height="{unit:.2f}"/>'
        for (c, r) in cells
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 100 100" shape-rendering="crispEdges">'
        f'<rect width="100" height="100" fill="{bg}"/>'
        f'<g fill="{fg}">{rects}</g></svg>'
    )


# ---------------------------------------------------------------------------
# 流式翻译（异步生成器：透传聚合平台 /api/v1/translate/stream 的 SSE）
# ---------------------------------------------------------------------------

def _sse_error(message: str) -> str:
    """构造一个 SSE data 行（type:error），供流式异常时回写给前端。"""
    payload = json.dumps({"type": "error", "message": message}, ensure_ascii=False)
    return f"data: {payload}\n\n"


async def translate_stream(text: str, target_lang: str = "zh") -> AsyncGenerator[str, None]:
    """流式翻译：代理上游 POST /api/v1/translate/stream 并逐行透传 SSE。

    作为异步生成器运行，复用 chat.py 的 SSE 范式：

    * 通过 ``asyncio.to_thread`` 在后台线程发起 ``requests.post(stream=True)``，
      避免阻塞事件循环；
    * 用 ``iterate_in_threadpool(resp.iter_lines())`` 逐行安全地遍历阻塞流；
    * 上游返回 ChatGPT 风格 ``data: {choices:[{delta:{content}}]}`` 行时，原样
      透传（保留 ``data: ...\\n\\n`` 包络），前端可直接复用 SSE 解析器；
    * 任何异常（超时 / 上游错误 / **客户端断开 CancelledError**）都只记日志、
      优雅终止，并回写一条 ``type:error`` 事件，绝不抛到事件循环外导致后端崩溃；
    * ``finally`` 中关闭上游响应，防止连接泄漏。

    与 date-diff / random-image 同思路：上游基址使用 ``PROFANITY_API_BASE_URL``
    或自动推导的宿主根，密钥与鉴权方式由 ``_auth()`` 统一提供。
    """
    if not platform_ready():
        logger.warning("翻译流：第三方平台尚未配置，无法发起请求")
        yield _sse_error(
            "第三方平台尚未配置，请在 .env 填入 TOOLS_API_KEY 与 TOOLS_API_BASE_URL"
        )
        return

    try:
        base = _strip_api_suffix(getattr(Config, "PROFANITY_API_BASE_URL", "") or _derive_profanity_base())
        url = _build_url("/api/v1/translate/stream", base)
    except ValueError:
        logger.warning("翻译流：上游地址越界，拒绝发起请求")
        yield _sse_error("上游地址配置异常，已拒绝请求")
        return

    headers, extra_query = _auth()
    headers["Accept"] = "text/event-stream"
    timeout = int(getattr(Config, "TOOLS_API_TIMEOUT", 12))
    resp = None
    try:
        resp = await asyncio.to_thread(
            _streaming_post,
            url,
            headers=headers,
            params=extra_query or None,
            json={
                "query": text,
                "to_lang": _map_uapipro_lang(target_lang),
                "from_lang": "auto",
            },
            stream=True,
            timeout=timeout,
            **_upstream_transport_kwargs(),
        )
        resp.encoding = "utf-8"
        if resp.status_code >= 400:
            # 上游非 2xx：把错误体当作 SSE 透传会让前端把 HTML/JSON 当译文，
            # 这里直接回写一条 type:error 事件，干净收尾。
            logger.warning("翻译流：上游返回 %s", resp.status_code)
            yield _sse_error(f"翻译服务返回 {resp.status_code}，请稍后重试")
            return
        async for line in iterate_in_threadpool(resp.iter_lines(decode_unicode=True)):
            if not line:
                continue
            # 透传上游原始 SSE：保留 data: 包络，前端可直接复用 SSE 解析器；
            # 非 data 行（如注释 :keep-alive）也照常透传，不丢弃任何帧。
            if line.startswith("data:"):
                yield line + "\n\n"
            else:
                yield line + "\n"
    except asyncio.CancelledError:
        # 客户端断开连接（浏览器关闭 / 取消请求）：仅记录、正常结束，不回写错误。
        logger.warning("翻译流：客户端断开，终止透传")
        return
    except requests.Timeout:
        logger.warning("翻译流：上游响应超时")
        yield _sse_error("翻译响应超时，请稍后重试")
    except requests.RequestException:
        logger.warning("翻译流：上游请求异常（连接 / 协议错误）")
        yield _sse_error("翻译服务暂时不可用，请稍后重试")
    except Exception:
        logger.exception("翻译流：未知异常")
        yield _sse_error("翻译过程中发生未知错误")
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
