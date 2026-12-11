# services/security_audit.py
"""安全审计日志：集中记录认证成败、限流命中、越权尝试、关键管理动作等安全事件。

设计要点：
- 采用追加式 JSON Lines（每行一条事件），落盘到 ``data/security_audit.log``；
- 写入加线程锁，避免并发把日志写坏；
- 文件超过阈值（默认 5MB）自动按行裁剪，保留最近约 5000 条，防止无限膨胀；
- 读取可按 ``category`` / ``severity`` 过滤并分页，供管理后台「网络安全」分区展示。

注意：这里只记录「安全相关」事件，普通业务日志仍走 database 的 user_logs。
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

AUDIT_LOG_PATH = DATA_DIR / "security_audit.log"
_MAX_BYTES = 5 * 1024 * 1024  # 5MB
_TRIM_KEEP = 5000
_write_lock = threading.Lock()

# 严重级别（从低到高），用于前端配色与排序
SEVERITY_ORDER = {"info": 0, "notice": 1, "warning": 2, "error": 3, "critical": 4}


def record_event(
    category: str,
    action: str,
    detail: str = "",
    *,
    username: Optional[str] = None,
    ip: Optional[str] = None,
    severity: str = "info",
) -> None:
    """记录一条安全事件（失败不影响主流程）。

    :param category: 事件大类，如 ``auth`` / ``rate_limit`` / ``admin`` / ``csrf``。
    :param action:   具体动作，如 ``login_fail`` / ``login_success`` / ``lockout``。
    :param detail:   可读说明。
    :param username: 关联用户名（如有）。
    :param ip:       客户端 IP（如有）。
    :param severity: 严重级别，见 ``SEVERITY_ORDER``。
    """
    if severity not in SEVERITY_ORDER:
        severity = "info"
    entry = {
        "ts": int(time.time()),
        "iso": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
        "category": category,
        "action": action,
        "detail": detail,
        "username": username or "",
        "ip": ip or "",
        "severity": severity,
    }
    line = json.dumps(entry, ensure_ascii=False)
    try:
        with _write_lock:
            # 超过阈值：先整体重写，保留最近 _TRIM_KEEP 行
            if AUDIT_LOG_PATH.exists() and AUDIT_LOG_PATH.stat().st_size > _MAX_BYTES:
                try:
                    lines = AUDIT_LOG_PATH.read_text(encoding="utf-8").splitlines()
                    tail = lines[-_TRIM_KEEP:] if len(lines) > _TRIM_KEEP else lines
                    AUDIT_LOG_PATH.write_text("\n".join(tail) + "\n", encoding="utf-8")
                except Exception:
                    pass
            with AUDIT_LOG_PATH.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:
        # 审计日志写失败绝不能拖垮主业务
        pass


def get_events(
    limit: int = 100,
    offset: int = 0,
    category: Optional[str] = None,
    severity: Optional[str] = None,
) -> dict:
    """读取安全事件，支持按类别 / 级别过滤并分页。

    返回 ``{"ok": True, "total": int, "events": [...]}``，事件按时间倒序（最新在前）。
    """
    try:
        if not AUDIT_LOG_PATH.exists():
            return {"ok": True, "total": 0, "events": []}
        raw = AUDIT_LOG_PATH.read_text(encoding="utf-8").splitlines()
    except Exception:
        return {"ok": True, "total": 0, "events": []}

    events: list[dict[str, Any]] = []
    for line in raw:
        line = line.strip()
        if not line:
            continue
        try:
            evt = json.loads(line)
        except Exception:
            continue
        if category and evt.get("category") != category:
            continue
        if severity and evt.get("severity") != severity:
            continue
        events.append(evt)

    # 倒序（最新在前）
    events.reverse()
    total = len(events)
    limit = max(1, min(int(limit), 1000))
    offset = max(0, int(offset))
    page = events[offset : offset + limit]
    return {"ok": True, "total": total, "events": page}


def clear_events() -> int:
    """清空审计日志，返回被清除的条数。"""
    try:
        if not AUDIT_LOG_PATH.exists():
            return 0
        before = len(AUDIT_LOG_PATH.read_text(encoding="utf-8").splitlines())
        with _write_lock:
            AUDIT_LOG_PATH.write_text("", encoding="utf-8")
        return before
    except Exception:
        return 0
