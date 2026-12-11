# slide_captcha.py - 自包含滑动拼图人机验证
# 全站统一的人机验证：服务端签发挑战、校验拖拽落点，通过后签发带 HMAC 签名、
# 绑定 IP、短时有效的令牌；供 /v1/auth/*、/v1/forum/* 与 /v1/sso/* 共同消费。
# 无外部依赖（不依赖 Pillow / 第三方服务）。
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

# ----------------------------------------------------------------
#  配置
# ----------------------------------------------------------------
SLIDE_WIDTH = 300          # 拼图舞台宽
SLIDE_HEIGHT = 160         # 拼图舞台高
SLIDE_PIECE = 46           # 拼图块边长
SLIDE_TOLERANCE = 8        # 落点允许误差（像素）
SLIDE_CHALLENGE_TTL = 120  # 挑战有效期（秒）
SLIDE_TOKEN_TTL = 300      # 校验通过后签发令牌的有效期（秒）
# 多进程/多 worker 部署时务必在 .env 设置固定 SLIDE_CAPTCHA_SECRET，否则重启后已签发令牌失效
SLIDE_SECRET = os.getenv("SLIDE_CAPTCHA_SECRET", "").strip() or secrets.token_hex(32)

# 挑战存储：内存字典（单进程内有效）。key=challenge_id
_challenges: dict[str, dict] = {}
_lock = threading.Lock()

# 已消费令牌登记表：key=令牌里的随机数（payload["r"]），value=令牌过期时间。
# 令牌一旦通过校验就作废，避免「解一次滑块，300 秒内无限重放」。
_USED_TOKENS_MAX = 4096
_used_tokens: dict[str, float] = {}


def _cleanup_used(now: float) -> None:
    """清掉过期条目；超容量时按过期时间淘汰最旧，保证内存有上限。"""
    expired = [key for key, exp in _used_tokens.items() if exp < now]
    for key in expired:
        _used_tokens.pop(key, None)
    while len(_used_tokens) >= _USED_TOKENS_MAX:
        oldest = min(_used_tokens, key=_used_tokens.get)
        _used_tokens.pop(oldest, None)


def _cleanup() -> None:
    now = time.time()
    expired = [cid for cid, c in _challenges.items() if c["exp"] < now]
    for cid in expired:
        _challenges.pop(cid, None)


def create_challenge() -> dict:
    """生成一个新的滑动拼图挑战，返回前端渲染所需参数。

    注意：target_x / target_y 会下发给前端用于绘制缺口位置（这是自托管滑块验证码的固有妥协：
    不暴露坐标则前端无法渲染缺口；安全性由“落点服务端校验 + 一次性挑战 + 绑定 IP 的短时效令牌”保证）。
    """
    _cleanup()
    cid = uuid4().hex
    margin = SLIDE_PIECE
    span_x = max(1, SLIDE_WIDTH - 2 * margin)
    span_y = max(1, SLIDE_HEIGHT - 2 * margin)
    target_x = secrets.randbelow(span_x) + margin
    target_y = secrets.randbelow(span_y) + margin
    target_x = max(margin, min(SLIDE_WIDTH - SLIDE_PIECE, target_x))
    target_y = max(margin, min(SLIDE_HEIGHT - SLIDE_PIECE, target_y))
    with _lock:
        _challenges[cid] = {
            "target_x": target_x,
            "target_y": target_y,
            "exp": time.time() + SLIDE_CHALLENGE_TTL,
            "used": False,
        }
    return {
        "challenge_id": cid,
        "target_x": target_x,
        "target_y": target_y,
        "width": SLIDE_WIDTH,
        "height": SLIDE_HEIGHT,
        "piece": SLIDE_PIECE,
    }


def verify_attempt(challenge_id: str, x, client_ip: str = "") -> str | None:
    """校验一次滑动落点。成功返回签名令牌，失败返回 None（挑战不存在/已用/过期/落点偏差过大）。"""
    with _lock:
        challenge = _challenges.get(challenge_id)
        if not challenge:
            return None
        if challenge["used"]:
            return None
        if challenge["exp"] < time.time():
            _challenges.pop(challenge_id, None)
            return None
        try:
            xv = int(x)
        except (TypeError, ValueError):
            return None
        if abs(xv - challenge["target_x"]) > SLIDE_TOLERANCE:
            return None
        challenge["used"] = True
    return _issue_token(challenge_id, client_ip)


def _issue_token(challenge_id: str, client_ip: str) -> str:
    exp = int(time.time()) + SLIDE_TOKEN_TTL
    ip_hash = hashlib.sha256(client_ip.encode("utf-8")).hexdigest()[:16] if client_ip else ""
    payload = {"cid": challenge_id, "ip": ip_hash, "exp": exp, "r": secrets.token_hex(8)}
    payload_b64 = (
        base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":")).encode("utf-8")
        )
        .decode("ascii")
        .rstrip("=")
    )
    signature = hmac.new(
        SLIDE_SECRET.encode("utf-8"), payload_b64.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{payload_b64}.{signature}"


def verify_slide_token(token: str, client_ip: str = "") -> bool:
    """校验前端提交的人机验证令牌（HMAC 签名 + 有效期 + 可选 IP 绑定）。"""
    if not token or not SLIDE_SECRET:
        return False
    try:
        payload_b64, signature = token.split(".", 1)
    except ValueError:
        return False
    expected = hmac.new(
        SLIDE_SECRET.encode("utf-8"), payload_b64.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return False
    try:
        padding = "=" * (-len(payload_b64) % 4)
        payload = json.loads(
            base64.urlsafe_b64decode(payload_b64 + padding).decode("utf-8")
        )
    except (ValueError, json.JSONDecodeError):
        return False
    if int(payload.get("exp", 0)) < time.time():
        return False
    if payload.get("ip"):
        ip_hash = hashlib.sha256(client_ip.encode("utf-8")).hexdigest()[:16]
        if payload["ip"] != ip_hash:
            return False
    # 一次性：签名有效但已用过的令牌直接拒绝（防重放）
    nonce = str(payload.get("r") or payload_b64)
    exp = int(payload.get("exp", 0))
    now = time.time()
    with _lock:
        _cleanup_used(now)
        if nonce in _used_tokens:
            return False
        _used_tokens[nonce] = float(exp)
    return True
