# ============================================================
#  services/quota_service.py — 配额服务（IP 滑动窗口 + 每日 Token 配额）
# ============================================================
"""「智枢」网关的限流 / 配额领域服务。

职责边界（本模块不感知 HTTP、不导入任何 router / model / DB）：

* **IP 级滑动窗口限流**：``hit_ip()`` 在 ``ip_window`` 秒的滑动窗口内最多放行
  ``ip_limit`` 次请求。与固定窗口（每分钟 00 秒清零）不同，滑动窗口记录每次
  命中的时间戳，窗口随当前时刻连续右移，因此不存在「窗口交界处 2 倍突发」漏洞。
* **用户级每日 Token 配额**：按 ``uid`` 统计当日已消耗 Token，``check_token_quota()``
  做事前闸门，``record_token_usage()`` 做事后计费。跨自然日自动换 key 归零。

存储解耦：所有状态读写都收敛到 :class:`QuotaBackend` 的 4 个原子操作后面。
:class:`InMemoryBackend` 是零依赖、线程安全的进程内实现（TTLCache + RLock）；
:class:`RedisBackend` 提供同一契约的 Redis 实现；:class:`SqliteBackend` 用项目
已有的 SQLite 做持久化，重启不丢当天用量。业务代码只认 ``QuotaService``，
切换后端只需改 ``QUOTA_BACKEND`` 环境变量或注入不同 backend，无需改一行调用方。

.. warning::
   进程内后端只在**单个进程**内一致。Uvicorn 多 worker / 多机部署必须切到 Redis，
   否则每个 worker 各持一份计数，实际限流阈值 = 阈值 × worker 数。单机多 worker
   可以用 ``QUOTA_BACKEND=sqlite`` 兜住；跨机仍只能靠 Redis。

依赖说明：优先使用 ``cachetools.TTLCache``；未安装时自动回落到本文件内置的
等价 TTL 缓存实现（相同 MutableMapping 语义），因此**不引入新的强制依赖**。
"""
from __future__ import annotations

import math
import os
import sqlite3
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Callable, Deque, Optional, Tuple

# ------------------------------------------------------------------
# TTLCache：项目环境未安装 cachetools 时提供语义等价的内置实现。
# cachetools.TTLCache 本身不是线程安全的；线程安全由下方 InMemoryBackend
# 的 RLock 统一保证（所有缓存读写都在锁内，含「读-改-写」复合操作）。
# ------------------------------------------------------------------
try:  # pragma: no cover - 分支取决于部署环境是否装了 cachetools
    from cachetools import TTLCache  # type: ignore

    USING_CACHETOOLS = True
except ImportError:  # pragma: no cover
    USING_CACHETOOLS = False
    from collections.abc import MutableMapping

    class TTLCache(MutableMapping):  # type: ignore[no-redef]
        """``cachetools.TTLCache`` 的最小等价实现：定长 + 固定 TTL + FIFO 淘汰。

        与 cachetools 一致：写入刷新 TTL、读取不刷新、过期项惰性清理。
        固定 TTL 下「过期时刻顺序 == 插入顺序」，因此只需从队头清理。
        """

        def __init__(
            self,
            maxsize: int,
            ttl: float,
            timer: Callable[[], float] = time.monotonic,
        ) -> None:
            if maxsize <= 0:
                raise ValueError("maxsize must be positive")
            if ttl <= 0:
                raise ValueError("ttl must be positive")
            self.maxsize = maxsize
            self.ttl = ttl
            self.timer = timer
            self._data: "OrderedDict[object, Tuple[float, object]]" = OrderedDict()

        def _expire(self) -> None:
            now = self.timer()
            while self._data:
                first_key = next(iter(self._data))
                expires_at, _ = self._data[first_key]
                if expires_at > now:
                    break
                self._data.popitem(last=False)

        def __getitem__(self, key):
            self._expire()
            expires_at, value = self._data[key]  # KeyError 由调用方/MutableMapping.get 处理
            if expires_at <= self.timer():
                del self._data[key]
                raise KeyError(key)
            return value

        def __setitem__(self, key, value) -> None:
            self._expire()
            self._data.pop(key, None)  # 已有 key 重新入队，保证过期顺序不变
            self._data[key] = (self.timer() + self.ttl, value)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

        def __delitem__(self, key) -> None:
            self._expire()
            del self._data[key]

        def __iter__(self):
            self._expire()
            return iter(list(self._data))

        def __len__(self) -> int:
            self._expire()
            return len(self._data)

        def __repr__(self) -> str:  # pragma: no cover - 仅调试用
            return f"TTLCache({dict(self.items())!r}, maxsize={self.maxsize}, ttl={self.ttl})"


# ------------------------------------------------------------------
# 返回值数据结构
# ------------------------------------------------------------------
@dataclass(frozen=True)
class WindowHit:
    """一次 IP 限流判定结果。"""

    allowed: bool
    limit: int
    count: int  # 当前滑动窗口内的命中数（含本次，若被放行）
    remaining: int
    retry_after: float  # 被拒时距下一个可放行时刻的秒数；放行时为 0
    reset_at: float  # epoch 秒，窗口整体滚出所需时刻（近似）


@dataclass(frozen=True)
class QuotaStatus:
    """一次用户配额判定结果。"""

    allowed: bool
    limit: int
    used: int
    remaining: int
    reset_at: float  # 次日 00:00 的 epoch 秒（本地时区，除非 QUOTA_DAY_UTC=1）
    day: str  # 归属自然日 YYYY-MM-DD


# ------------------------------------------------------------------
# 存储后端契约
# ------------------------------------------------------------------
class QuotaBackend(ABC):
    """配额状态存储契约。

    新增后端（Redis / 数据库 / 分布式 KV）只需实现这 4 个方法。
    ``record_window_hit`` 必须是**原子操作**：并发下不能出现「都读到 count < limit
    然后都放行」的超发。内存实现靠 RLock，Redis 实现靠 Lua 脚本。
    """

    @abstractmethod
    def record_window_hit(
        self, key: str, now: float, window: float, limit: int, member: str
    ) -> Tuple[bool, int, float]:
        """清理窗口外数据 → 判定 → 计入本次命中。

        :returns: ``(allowed, count_in_window, retry_after_seconds)``
        :param member: 本次命中的唯一标识，供 ZSET 类后端去重；内存实现可忽略。
        """

    @abstractmethod
    def get_counter(self, key: str) -> int:
        """读取计数器的当前值，不存在返回 0。"""

    @abstractmethod
    def incr_counter(self, key: str, amount: int, ttl: float) -> int:
        """原子累加计数器，返回累加后的值；首次写入时设置 ``ttl`` 秒过期。"""

    @abstractmethod
    def clear(self) -> None:
        """清空本后端管理的全部状态（运维 / 测试用）。"""


class InMemoryBackend(QuotaBackend):
    """线程安全的进程内后端。

    * 每个 IP 一个 ``deque[float]``，保存滑动窗口内的命中时间戳；
    * 每个 ``(uid, day)`` 一个整数计数器；
    * 两张 TTLCache 负责自动淘汰长期不活跃的 IP / 用户，避免内存无限增长；
    * 单把 ``RLock`` 包住所有「读-改-写」，保证复合操作原子性。
    """

    DAY_TTL_SECONDS = 25 * 3600  # 计数器 key 已含日期，25h 足够且能自动回收

    def __init__(
        self,
        *,
        clock: Optional[Callable[[], float]] = None,
        window_ttl: float = 120.0,
        max_ips: int = 100_000,
        max_users: int = 100_000,
    ) -> None:
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._window_ttl = float(window_ttl)
        self._max_ips = int(max_ips)
        self._max_users = int(max_users)
        self._windows: TTLCache = self._new_cache(
            self._max_ips, self._window_ttl
        )
        self._counters: TTLCache = self._new_cache(
            self._max_users, self.DAY_TTL_SECONDS
        )

    def _new_cache(self, maxsize: int, ttl: float) -> TTLCache:
        try:
            return TTLCache(maxsize=maxsize, ttl=ttl, timer=self._clock)
        except TypeError:  # 极旧版本 cachetools 不支持 timer 关键字
            return TTLCache(maxsize=maxsize, ttl=ttl)

    def record_window_hit(
        self, key: str, now: float, window: float, limit: int, member: str
    ) -> Tuple[bool, int, float]:
        with self._lock:
            dq: Optional[Deque[float]] = self._windows.get(key)
            if dq is None:
                dq = deque()
            cutoff = now - window
            while dq and dq[0] <= cutoff:
                dq.popleft()

            count = len(dq)
            if count >= limit:
                retry_after = max(0.0, (dq[0] + window - now) if dq else window)
                # 被拒也要写回，刷新 TTLCache 的活跃期，防止高频攻击下 key 被淘汰后「洗白」
                self._windows[key] = dq
                return False, count, retry_after

            dq.append(now)
            self._windows[key] = dq
            return True, len(dq), 0.0

    def get_counter(self, key: str) -> int:
        with self._lock:
            return int(self._counters.get(key, 0) or 0)

    def incr_counter(self, key: str, amount: int, ttl: float) -> int:
        with self._lock:
            current = int(self._counters.get(key, 0) or 0)
            updated = current + int(amount)
            self._counters[key] = updated
            return updated

    def clear(self) -> None:
        with self._lock:
            self._windows = self._new_cache(self._max_ips, self._window_ttl)
            self._counters = self._new_cache(self._max_users, self.DAY_TTL_SECONDS)


class RedisBackend(QuotaBackend):
    """Redis 后端（可选，需 ``pip install redis`` 与可用的 Redis 实例）。

    启用：``QUOTA_BACKEND=redis`` + ``QUOTA_REDIS_URL``。
    滑动窗口用 ZSET + Lua 保证原子；每日计数用 INCRBY + TTL。
    key 已带日期，跨天自动归零且旧 key 由 Redis 过期回收。

    .. note::
       本项目当前环境未安装 ``redis`` 且无 Redis 实例，此实现**未纳入单元测试**，
       仅作为无缝切换的落地契约。上线前需在真实 Redis 上补一轮集成测试。
    """

    # KEYS[1]=ZSET key; ARGV: now, window, limit, member, exclusive_cutoff
    _WINDOW_LUA = """
local now    = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit  = tonumber(ARGV[3])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', '(' .. ARGV[5])
local count = redis.call('ZCARD', KEYS[1])
if count >= limit then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  local retry = window
  if oldest[2] then
    retry = math.max(0.001, tonumber(oldest[2]) + window - now)
  end
  redis.call('PEXPIRE', KEYS[1], math.ceil(window * 1000))
  return {0, count, tostring(retry)}
end
redis.call('ZADD', KEYS[1], now, ARGV[4])
redis.call('PEXPIRE', KEYS[1], math.ceil(window * 1000))
return {1, count + 1, '0'}
"""

    # KEYS[1]=counter key; ARGV: amount, ttl_seconds
    _INCR_LUA = """
local value = redis.call('INCRBY', KEYS[1], ARGV[1])
if redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[2])
end
return value
"""

    def __init__(
        self,
        url: Optional[str] = None,
        *,
        key_prefix: str = "nexus:quota",
        **client_kwargs,
    ) -> None:
        try:
            import redis  # type: ignore
        except ImportError as exc:  # pragma: no cover - 取决于部署环境
            raise RuntimeError(
                "RedisBackend 需要 redis 包：pip install redis；"
                "或设置 QUOTA_BACKEND=memory 使用进程内后端"
            ) from exc

        # 连接串只从环境变量 / 构造参数读取，绝不硬编码凭据
        dsn = url or os.getenv("QUOTA_REDIS_URL", "redis://127.0.0.1:6379/0")
        self._client = redis.Redis.from_url(dsn, **client_kwargs)
        self._prefix = key_prefix.rstrip(":") + ":"

    def _key(self, key: str) -> str:
        return self._prefix + key

    def record_window_hit(
        self, key: str, now: float, window: float, limit: int, member: str
    ) -> Tuple[bool, int, float]:
        result = self._client.eval(
            self._WINDOW_LUA,
            1,
            self._key(key),
            f"{now:.6f}",
            f"{window:.6f}",
            int(limit),
            member,
            f"{now - window:.6f}",
        )
        allowed, count, retry_after = result
        return bool(int(allowed)), int(count), float(retry_after)

    def get_counter(self, key: str) -> int:
        raw = self._client.get(self._key(key))
        return int(raw) if raw is not None else 0

    def incr_counter(self, key: str, amount: int, ttl: float) -> int:
        return int(
            self._client.eval(
                self._INCR_LUA, 1, self._key(key), int(amount), max(1, int(ttl))
            )
        )

    def clear(self) -> None:
        batch = []
        for key in self._client.scan_iter(match=self._prefix + "*", count=500):
            batch.append(key)
            if len(batch) >= 500:
                self._client.delete(*batch)
                batch = []
        if batch:
            self._client.delete(*batch)


# ------------------------------------------------------------------
# 门面：业务代码唯一需要认识的类
# ------------------------------------------------------------------
class SqliteBackend(QuotaBackend):
    """SQLite 持久化后端：**重启不清零**，同一台机器的多个 worker 也共用一份计数。

    为什么需要它
    ------------
    ``InMemoryBackend`` 的计数随进程消失：服务重启一次，当天的 Token 用量就回到
    0（等于「重启洗白」）；uvicorn 起多 worker 时更是各算各的，实际阈值 = 阈值 ×
    worker 数。本机没有 Redis，而项目本来就有 SQLite，于是用同一份契约做持久化实现。

    并发模型
    --------
    * 每个线程一条独立连接（``threading.local``），WAL 模式让读不阻塞写；
    * 所有「读-改-写」都包在 ``BEGIN IMMEDIATE`` 事务里，抢不到写锁时由
      ``busy_timeout``（默认 5s）排队重试，从而保证 ``record_window_hit`` /
      ``incr_counter`` 的原子性——这是限流不超发的底线；
    * 逾期数据按需回收：计数器到期即删；窗口记录只保留最近 1 天（每 512 次
      调用顺手清一次），库不会无限增长。

    ``ttl`` 语义与内存后端一致：计数器首次写入时定下过期时刻，过期后读取视为 0。
    """

    HITS_TABLE = "quota_window_hits"
    COUNTERS_TABLE = "quota_counters"
    DEFAULT_PATH = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "quota.db"
    )
    PRUNE_EVERY = 512
    HIT_RETENTION_SECONDS = 86400.0

    def __init__(
        self,
        path: Optional[str] = None,
        *,
        clock: Optional[Callable[[], float]] = None,
        busy_timeout_ms: int = 5000,
    ) -> None:
        self._path = str(path or os.getenv("QUOTA_SQLITE_PATH") or self.DEFAULT_PATH)
        self._clock = clock or time.time
        self._busy_timeout_ms = max(1, int(busy_timeout_ms))
        self._local = threading.local()
        self._ensure_schema()

    # ---------------- 连接 / 建表 ----------------
    def _connect(self) -> "sqlite3.Connection":
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        directory = os.path.dirname(os.path.abspath(self._path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        conn = sqlite3.connect(
            self._path,
            timeout=self._busy_timeout_ms / 1000.0,
            isolation_level=None,  # 手动管理事务
        )
        conn.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        self._local.conn = conn
        self._local.calls = 0
        return conn

    def _ensure_schema(self) -> None:
        conn = self._connect()
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {self.HITS_TABLE} ("
            "  key TEXT NOT NULL,"
            "  ts REAL NOT NULL"
            ")"
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{self.HITS_TABLE}_key_ts "
            f"ON {self.HITS_TABLE}(key, ts)"
        )
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {self.COUNTERS_TABLE} ("
            "  key TEXT PRIMARY KEY,"
            "  value INTEGER NOT NULL,"
            "  expires_at REAL NOT NULL"
            ")"
        )

    def _maybe_prune(self, now: float) -> None:
        calls = int(getattr(self._local, "calls", 0)) + 1
        self._local.calls = calls
        if calls % self.PRUNE_EVERY:
            return
        conn = self._connect()
        conn.execute(
            f"DELETE FROM {self.HITS_TABLE} WHERE ts <= ?",
            (now - self.HIT_RETENTION_SECONDS,),
        )

    # ---------------- QuotaBackend 契约 ----------------
    def record_window_hit(
        self, key: str, now: float, window: float, limit: int, member: str
    ) -> Tuple[bool, int, float]:
        conn = self._connect()
        cutoff = now - window
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                f"DELETE FROM {self.HITS_TABLE} WHERE key = ? AND ts <= ?", (key, cutoff)
            )
            row = conn.execute(
                f"SELECT COUNT(*), MIN(ts) FROM {self.HITS_TABLE} WHERE key = ?", (key,)
            ).fetchone()
            count = int(row[0] or 0)
            oldest = row[1]
            if count >= limit:
                retry_after = max(
                    0.0, (float(oldest) + window - now) if oldest is not None else float(window)
                )
                conn.execute("COMMIT")
                self._maybe_prune(now)
                return False, count, retry_after
            conn.execute(f"INSERT INTO {self.HITS_TABLE}(key, ts) VALUES(?, ?)", (key, now))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        self._maybe_prune(now)
        return True, count + 1, 0.0

    def get_counter(self, key: str) -> int:
        conn = self._connect()
        row = conn.execute(
            f"SELECT value, expires_at FROM {self.COUNTERS_TABLE} WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return 0
        value, expires_at = int(row[0]), float(row[1])
        if expires_at <= self._clock():
            conn.execute(
                f"DELETE FROM {self.COUNTERS_TABLE} WHERE key = ? AND expires_at = ?",
                (key, expires_at),
            )
            return 0
        return value

    def incr_counter(self, key: str, amount: int, ttl: float) -> int:
        now = self._clock()
        conn = self._connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                f"SELECT value, expires_at FROM {self.COUNTERS_TABLE} WHERE key = ?", (key,)
            ).fetchone()
            if row is None or float(row[1]) <= now:
                value = int(amount)
                expires_at = now + max(0.0, float(ttl))
                conn.execute(
                    f"INSERT INTO {self.COUNTERS_TABLE}(key, value, expires_at) "
                    "VALUES(?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                    "value = excluded.value, expires_at = excluded.expires_at",
                    (key, value, expires_at),
                )
            else:
                value = int(row[0]) + int(amount)
                conn.execute(
                    f"UPDATE {self.COUNTERS_TABLE} SET value = ? WHERE key = ?", (value, key)
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return value

    def clear(self) -> None:
        conn = self._connect()
        conn.execute(f"DELETE FROM {self.HITS_TABLE}")
        conn.execute(f"DELETE FROM {self.COUNTERS_TABLE}")

    def close(self) -> None:
        """关闭当前线程的连接（测试 / 优雅退出用；跨线程连接互不影响）。"""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None


class QuotaService:
    """IP 滑动窗口限流 + 用户每日 Token 配额的门面服务。

    典型用法::

        quota = QuotaService.from_env()          # 单例，整个进程复用
        hit = quota.hit_ip("1.2.3.4")            # 每次请求调用一次（会计数）
        if not hit.allowed: ...                  # → 429
        status = quota.check_token_quota(uid)    # 仅 LLM 路由，事前闸门（不计数）
        quota.record_token_usage(uid, 1234)      # 事后计费

    所有阈值 / 时间源都可注入，便于单元测试用假时钟验证滑动窗口与跨天归零。
    """

    IP_KEY_PREFIX = "ip:"
    TOKEN_KEY_PREFIX = "tokens:"

    def __init__(
        self,
        *,
        backend: Optional[QuotaBackend] = None,
        ip_limit: int = 60,
        ip_window: float = 60.0,
        daily_token_limit: int = 100_000,
        clock: Optional[Callable[[], float]] = None,
        utc_day: bool = False,
    ) -> None:
        if int(ip_limit) <= 0:
            raise ValueError("ip_limit must be positive")
        if float(ip_window) <= 0:
            raise ValueError("ip_window must be positive")
        if int(daily_token_limit) <= 0:
            raise ValueError("daily_token_limit must be positive")

        self._clock = clock or time.time
        self._backend = backend or InMemoryBackend(clock=self._clock)
        self.ip_limit = int(ip_limit)
        self.ip_window = float(ip_window)
        self.daily_token_limit = int(daily_token_limit)
        self.utc_day = bool(utc_day)

    @classmethod
    def from_env(cls, *, backend: Optional[QuotaBackend] = None) -> "QuotaService":
        """按环境变量构造；未配置任何变量时即为 60 次/分 + 100000 Tokens/天。"""

        def _int(name: str, default: int) -> int:
            try:
                return int(os.getenv(name, str(default)))
            except (TypeError, ValueError):
                return default

        def _float(name: str, default: float) -> float:
            try:
                return float(os.getenv(name, str(default)))
            except (TypeError, ValueError):
                return default

        if backend is None:
            kind = (os.getenv("QUOTA_BACKEND", "memory") or "memory").strip().lower()
            if kind == "memory":
                backend = InMemoryBackend()
            elif kind == "redis":
                backend = RedisBackend()
            elif kind in {"sqlite", "sqlite3"}:
                backend = SqliteBackend()
            else:
                raise ValueError(
                    f"未知的 QUOTA_BACKEND={kind!r}，可选 memory / redis / sqlite"
                )

        return cls(
            backend=backend,
            ip_limit=_int("RATE_LIMIT_IP_PER_MINUTE", 60),
            ip_window=_float("RATE_LIMIT_IP_WINDOW_SECONDS", 60.0),
            daily_token_limit=_int("QUOTA_DAILY_TOKEN_LIMIT", 100_000),
            utc_day=(os.getenv("QUOTA_DAY_UTC", "0") == "1"),
        )

    @property
    def backend(self) -> QuotaBackend:
        return self._backend

    @property
    def backend_name(self) -> str:
        return type(self._backend).__name__

    def now(self) -> float:
        """返回服务当前逻辑时间（注入假时钟时随之变化），供调用方算 Retry-After。"""
        return self._clock()

    # ---------------- 时间 / key ----------------
    def _day_key(self, now: float) -> str:
        converter = time.gmtime if self.utc_day else time.localtime
        return time.strftime("%Y-%m-%d", converter(now))

    def _next_day_reset(self, now: float) -> float:
        if self.utc_day:
            return (math.floor(now / 86400) + 1) * 86400
        lt = time.localtime(now)
        # mktime 会把 tm_mday=32 这类越界值自动归一化到次月 1 日
        return time.mktime(
            (lt.tm_year, lt.tm_mon, lt.tm_mday + 1, 0, 0, 0, 0, 0, -1)
        )

    def _token_key(self, uid: str, now: float) -> str:
        return f"{self.TOKEN_KEY_PREFIX}{self._day_key(now)}:{uid}"

    # ---------------- IP 滑动窗口 ----------------
    def hit_ip(self, ip: str) -> WindowHit:
        """记录一次 IP 命中并返回判定。**会消耗一个配额槽位**。"""
        now = self._clock()
        member = f"{now:.6f}-{uuid.uuid4().hex}"  # ZSET 后端去重用
        allowed, count, retry_after = self._backend.record_window_hit(
            f"{self.IP_KEY_PREFIX}{ip}", now, self.ip_window, self.ip_limit, member
        )
        return WindowHit(
            allowed=allowed,
            limit=self.ip_limit,
            count=count,
            remaining=max(0, self.ip_limit - count),
            retry_after=max(0.0, retry_after),
            reset_at=now + (retry_after if not allowed else self.ip_window),
        )

    # ---------------- 每日 Token 配额 ----------------
    def get_token_usage(self, uid: str) -> int:
        """返回该用户当日已计入的 Token 数。"""
        return self._backend.get_counter(self._token_key(uid, self._clock()))

    def check_token_quota(self, uid: str, pending: int = 0) -> QuotaStatus:
        """事前闸门（**不计数**）。

        :param pending: 本次调用的预估 Token 数。传入后按
            ``used + pending >= limit`` 拦截，可在网关能提供预估时降低超额幅度。
            默认为 0，即只按已结算用量判定。
        """
        now = self._clock()
        used = self._backend.get_counter(self._token_key(uid, now))
        projected = used + max(0, int(pending))
        allowed = projected < self.daily_token_limit
        return QuotaStatus(
            allowed=allowed,
            limit=self.daily_token_limit,
            used=used,
            remaining=max(0, self.daily_token_limit - projected),
            reset_at=self._next_day_reset(now),
            day=self._day_key(now),
        )

    def record_token_usage(self, uid: str, tokens: int) -> int:
        """事后计费，返回累加后的当日用量。``tokens <= 0`` 视为无效，不写入。"""
        try:
            amount = int(tokens)
        except (TypeError, ValueError):
            return self.get_token_usage(uid)
        if amount <= 0:
            return self.get_token_usage(uid)
        now = self._clock()
        ttl = max(60.0, self._next_day_reset(now) - now + 60.0)
        return self._backend.incr_counter(self._token_key(uid, now), amount, ttl)

    def consume_token_quota(self, uid: str, tokens: int) -> QuotaStatus:
        """原子预扣：先原子累加再判定，杜绝 check-then-act 竞态。

        ``check_token_quota`` 是只读预检，并发下多个请求都会通过预检再各自
        计费，导致超额。本方法依赖后端 ``incr_counter`` 的原子性
        （InMemoryBackend 用线程锁，RedisBackend 用 Lua），失败的请求也计入
        用量，天然阻断重试风暴。
        """
        try:
            amount = int(tokens)
        except (TypeError, ValueError):
            amount = 0
        if amount <= 0:
            return self.check_token_quota(uid)
        used = self.record_token_usage(uid, amount)
        now = self._clock()
        return QuotaStatus(
            allowed=used <= self.daily_token_limit,
            limit=self.daily_token_limit,
            used=used,
            remaining=max(0, self.daily_token_limit - used),
            reset_at=self._next_day_reset(now),
            day=self._day_key(now),
        )

    def reset(self) -> None:
        """清空全部状态（运维 / 单元测试用）。"""
        self._backend.clear()
