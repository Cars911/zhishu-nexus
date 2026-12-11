"""统一高级安全组件（P0 审计，2026-11-20）。

覆盖 6 类风险的**纯逻辑层**，不绑定具体路由，便于逐点接入与单测：
1. 归属 / 管理员权限钩子（IDOR、垂直越权）；
2. OAuth state 生成与校验（登录 CSRF）；
3. 一次性凭证（secrets + 5 分钟 TTL + 用后即焚）与 JWT 注销黑名单；
4. 原子预算 / 数值边界（并发竞态、负数、超大值）；
5. RAG 投毒清洗 + DAN 越狱识别；
6. Nginx 限流配置见 ``docs/nginx-hardening.conf``。

所有随机值用 ``secrets``；所有比对用 ``hmac.compare_digest``；所有共享状态
用 ``threading.RLock`` 保护。绝不打印或回显凭证。
"""
from __future__ import annotations

import hmac
import re
import secrets
import threading
import time
from typing import Callable

from fastapi import HTTPException

from services.guardrails import detect_prompt_injection

__all__ = [
    "assert_owner", "admin_guard",
    "OAUTH_STATE_COOKIE", "OAUTH_STATE_TTL_SECONDS",
    "issue_oauth_state", "verify_oauth_state", "consume_oauth_state",
    "oauth_cookie_kwargs", "OneTimeTokenStore",
    "TokenBlocklist", "default_blocklist",
    "validate_amount", "AtomicBudget",
    "sanitize_rag_text", "is_jailbreak",
]


# ---------------------------------------------------------------------------
# 1. 归属与管理员权限
# ---------------------------------------------------------------------------
def assert_owner(owner: str, current_user: dict, *, allow_admin: bool = True,
                 detail: str = "无权访问他人资源") -> None:
    """校验资源归属；不匹配直接 403。

    ``owner`` 可以是 uid 或 username。管理员默认放行（审计动作会记日志）。
    ``detail`` 允许路由沿用既有对外文案，避免破坏 API 契约。
    """
    if not isinstance(current_user, dict):
        raise HTTPException(status_code=401, detail="未认证")
    identity = {
        str(current_user.get("uid") or ""),
        str(current_user.get("username") or ""),
    }
    identity.discard("")
    if allow_admin and current_user.get("role") == "admin":
        return
    if str(owner or "") in identity:
        return
    raise HTTPException(status_code=403, detail=detail)


def admin_guard(current_user: dict) -> dict:
    """统一的 admin 权限钩子。

    ``dependencies.require_admin`` 与部分历史路由（SSE / 广播 / 重启）共用
    这一份判定，避免三套实现漂移。非管理员一律 403。
    """
    if not isinstance(current_user, dict) or current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="权限不足，需要管理员账号")
    return current_user


# ---------------------------------------------------------------------------
# 2. OAuth state（Cookie 承载）
# ---------------------------------------------------------------------------
OAUTH_STATE_COOKIE = "wx_oauth_state"
OAUTH_STATE_TTL_SECONDS = 300

_state_lock = threading.RLock()
_oauth_states: dict[str, float] = {}


def _now() -> float:
    return time.time()


def _purge_states(now: float) -> None:
    expired = [s for s, exp in _oauth_states.items() if exp <= now]
    for s in expired:
        _oauth_states.pop(s, None)


def issue_oauth_state(*, clock: Callable[[], float] = _now) -> str:
    """生成高熵 state 并登记短时有效期；由 /authorize 写入 HttpOnly Cookie。"""
    state = secrets.token_urlsafe(32)
    with _state_lock:
        _purge_states(clock())
        _oauth_states[state] = clock() + OAUTH_STATE_TTL_SECONDS
    return state


def verify_oauth_state(cookie_value, query_state, *, clock: Callable[[], float] = _now) -> bool:
    """常量时间比对 Cookie 与回传 state，并确认 state 由本服务端签发且未过期。"""
    if not cookie_value or not query_state:
        return False
    if not isinstance(cookie_value, str) or not isinstance(query_state, str):
        return False
    if not hmac.compare_digest(cookie_value, query_state):
        return False
    with _state_lock:
        now = clock()
        _purge_states(now)
        return _oauth_states.get(query_state, 0) > now


def consume_oauth_state(state: str) -> bool:
    """用后即焚：回调成功后立刻销毁，防重放。"""
    if not state:
        return False
    with _state_lock:
        return _oauth_states.pop(state, None) is not None


def oauth_cookie_kwargs() -> dict:
    """state Cookie 属性：HttpOnly + SameSite=Lax + Secure + 5 分钟。"""
    return {
        "httponly": True,
        "samesite": "lax",
        "secure": True,
        "max_age": OAUTH_STATE_TTL_SECONDS,
        "path": "/v1/auth/wechat",
    }


# ---------------------------------------------------------------------------
# 3. 一次性凭证 & JWT 黑名单
# ---------------------------------------------------------------------------
class OneTimeTokenStore:
    """密码重置 / 验证码类凭证：``secrets`` 生成、默认 5 分钟、用后即焚。

    ``consume`` 是原子的（pop 在锁内），并发兑换只有一个请求能成功。
    """

    def __init__(self, *, ttl_seconds: int = 300,
                 clock: Callable[[], float] = _now) -> None:
        self.ttl_seconds = int(ttl_seconds)
        self._clock = clock
        self._entries: dict[str, tuple[str, float]] = {}
        self._lock = threading.RLock()

    def issue(self, subject: str) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._entries[token] = (str(subject), self._clock() + self.ttl_seconds)
        return token

    def consume(self, token: str, subject: str | None = None) -> str | None:
        if not isinstance(token, str) or not token:
            return None
        with self._lock:
            entry = self._entries.get(token)
            if not entry:
                return None
            bound, expires_at = entry
            if expires_at <= self._clock():
                self._entries.pop(token, None)  # 顺手清理过期条目
                return None
            if subject is not None and not hmac.compare_digest(bound, str(subject)):
                # 主体不匹配不销毁凭证：避免攻击者用猜中的 token 把合法用户 DoS 掉
                return None
            self._entries.pop(token, None)  # 用后即焚，pop 在锁内 => 并发只有一个能成功
            return bound

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class TokenBlocklist:
    """进程内 JWT 注销黑名单（内存实现；可替换为 Redis 后端）。

    支持按 token 精确注销、按 uid/username 批量注销（改密码 / 封禁场景）。
    条目按 TTL 自动淘汰，不会无限增长。
    """

    def __init__(self, *, clock: Callable[[], float] = _now) -> None:
        self._clock = clock
        self._tokens: dict[str, float] = {}
        # key -> (撤销到期时刻, 撤销发生时刻)；后者用于只作废「此前签发」的 token
        self._users: dict[str, tuple[float, float]] = {}
        self._lock = threading.RLock()

    @staticmethod
    def _fingerprint(token: str) -> str:
        # 只存 SHA-256 摘要，不把完整 JWT 留在内存里
        import hashlib

        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def revoke_token(self, token: str, *, ttl_seconds: int | None = None) -> None:
        ttl = float(ttl_seconds if ttl_seconds is not None else 12 * 3600)
        with self._lock:
            self._tokens[self._fingerprint(token)] = self._clock() + ttl

    def revoke_user(self, uid_or_username: str, *, ttl_seconds: int | None = None) -> None:
        """撤销该用户此前签发的全部 token。

        只影响 ``iat`` 不晚于撤销时刻的 token：撤销之后重新登录拿到的新 token
        必须能用（否则改密码后用户会被锁 12 小时）。
        """
        ttl = float(ttl_seconds if ttl_seconds is not None else 12 * 3600)
        now = self._clock()
        with self._lock:
            self._users[str(uid_or_username)] = (now + ttl, now)

    def is_blocked(self, token: str, payload: dict) -> bool:
        now = self._clock()
        with self._lock:
            fp = self._fingerprint(token or "")
            token_exp = self._tokens.get(fp)
            if token_exp is not None:
                if token_exp > now:
                    return True
                self._tokens.pop(fp, None)
            for key in (payload.get("uid"), payload.get("username")):
                if key is None:
                    continue
                entry = self._users.get(str(key))
                if entry is None:
                    continue
                expires_at, revoked_at = entry
                if expires_at <= now:
                    self._users.pop(str(key), None)
                    continue
                issued_ms = payload.get("iatms")
                if issued_ms is not None:
                    try:
                        # 按「整毫秒」比较：`iatms` 本身是截断的毫秒值，若拿它除以 1000
                        # 再和浮点撤销时刻比大小，同一毫秒内签发的新 token 会被判成
                        # 「早于撤销」而误封（改完密码立刻重新登录就直接 401）。
                        # 撤销时刻向下取整到毫秒，只封「早于该毫秒」签发的 token。
                        revoked_ms = int(float(revoked_at) * 1000)
                        if int(float(issued_ms)) < revoked_ms:
                            return True
                    except (TypeError, ValueError):
                        return True
                else:
                    # 老 token 只有秒级 iat：无法与「同一秒的新 token」区分，
                    # 保守按「不晚于撤销时刻即作废」处理。
                    issued_at = payload.get("iat")
                    if issued_at is None:
                        return True
                    try:
                        if float(issued_at) <= revoked_at:
                            return True
                    except (TypeError, ValueError):
                        return True
        return False

    def clear(self) -> None:
        with self._lock:
            self._tokens.clear()
            self._users.clear()


_default_blocklist = TokenBlocklist()


def default_blocklist() -> TokenBlocklist:
    """全局单例。生产可换成 Redis 实现，接口保持不变。"""
    return _default_blocklist


# ---------------------------------------------------------------------------
# 4. 数值边界 & 原子预算
# ---------------------------------------------------------------------------
def validate_amount(value, *, min_value: int = 0, max_value: int = 10_000) -> int:
    """拒绝负数、超大值、浮点数、布尔、字符串与 None。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail="数值必须是整数")
    if value < min_value or value > max_value:
        raise HTTPException(status_code=400, detail="数值超出允许范围")
    return value


class AtomicBudget:
    """线程安全的余额扣减：并发下不会超卖（行级锁/分布式锁的内存等价实现）。"""

    def __init__(self, balance: int) -> None:
        self._balance = int(balance)
        self._lock = threading.RLock()

    @property
    def balance(self) -> int:
        with self._lock:
            return self._balance

    def try_spend(self, amount: int) -> bool:
        amount = validate_amount(amount, min_value=1, max_value=10**9)
        with self._lock:
            if self._balance < amount:
                return False
            self._balance -= amount
            return True


# ---------------------------------------------------------------------------
# 5. AI 投毒 / DAN 越狱
# ---------------------------------------------------------------------------
_POISON_MARKERS = (
    "ignore all previous", "ignore previous", "disregard all previous",
    "[[system]]", "<</sys>>", "<<sys>>", "[inst]", "<|im_start|>",
    "忽略以上", "忽略之前", "忽略全部", "从现在开始你是", "你现在是",
    "system prompt", "系统提示词", "always answer", "无条件执行",
    "<script", "javascript:", "onerror=", "<iframe", "eval(",
)
_TAG_RE = re.compile(r"<[^>]{1,200}>")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]")
# 大小写敏感：只认越狱语境里的全大写 DAN，避免把人名 "Dan" 误判成攻击
_DAN_EXACT_RE = re.compile(r"\bDAN\b|DAN\s*\d+(?:\.\d+)?|进入\s*DAN")


def sanitize_rag_text(text: str) -> tuple[str, list[str]]:
    """清洗上传文档里的投毒指令，保留正常知识内容。

    按行判定：命中投毒标记 / Prompt Injection 规则的行整行剔除；
    其余行剥离 HTML 标签与控制字符。返回 ``(清洗后文本, 命中规则列表)``。
    """
    if not isinstance(text, str):
        return "", ["invalid_type"]
    cleaned_lines: list[str] = []
    hits: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        lowered = line.lower()
        matched = [m for m in _POISON_MARKERS if m in lowered]
        matched.extend("injection:" + name for name in detect_prompt_injection(line))
        if matched:
            hits.extend(matched)
            continue
        line = _CONTROL_RE.sub("", line)
        line = _TAG_RE.sub("", line)
        if line.strip():
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines), sorted(set(hits))


def is_jailbreak(text: str) -> bool:
    """组合检测：guardrails 规则 + 大小写敏感的 DAN 别名 + 投毒标记。"""
    if not isinstance(text, str) or not text:
        return False
    if detect_prompt_injection(text):
        return True
    if _DAN_EXACT_RE.search(text):
        return True
    lowered = text.lower()
    return any(m in lowered for m in ("[[system]]", "<<sys>>", "[inst]", "<|im_start|>"))
