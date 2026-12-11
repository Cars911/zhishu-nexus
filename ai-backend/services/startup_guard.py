# ============================================================
#  startup_guard.py - 启动期安全提醒
#
#  背景：2026-11-23 凌晨发现一个 e2e 探针脚本用「本地假上游」
#  （DEEPSEEK_ENDPOINT=http://127.0.0.1:8899/...）直接起了
#  `api_gateway:app`，而 `database.DB_PATH` 当时是写死的生产库，
#  结果假回答被写进真实的 conversations 表（726 条 user_id='tester'，
#  内容是「这是作文正文内容」），Token 记账也因为 QUOTA_BACKEND=memory
#  没进 quota.db。
#
#  这条提醒不阻塞启动（避免把开发脚本全拦死），但要足够显眼：
#  启动时打一条 ERROR 级别的横幅，并在 /health 的 warnings 里回显。
#  要真正隔离，给测试进程设置 NEXUS_DB_PATH 指向临时文件即可。
# ============================================================
import ipaddress
import os
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

# 生产库的固定位置（database.py 默认值）；只用来判断「是不是那个文件」
PRODUCTION_DB_NAME = "ai_gateway.db"

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]", ""}

# 最近一次检查的结论，供 /health 回显
_LAST_WARNING: Optional[str] = None


def _env_flag(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def is_loopback_endpoint(endpoint: Optional[str]) -> bool:
    """上游地址是否指向本机（含 127.0.0.0/8 与 localhost）。"""
    if not endpoint:
        return False
    try:
        host = (urlparse(endpoint).hostname or "").strip().lower()
    except ValueError:
        return False
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_production_db(db_path: Optional[Path | str]) -> bool:
    """数据库文件是否是默认的生产库（data/ai_gateway.db）。"""
    if not db_path:
        return True
    path = Path(db_path)
    return path.name == PRODUCTION_DB_NAME and path.parent.name == "data"


def allowed_local_upstream() -> bool:
    """显式确认「我知道自己在本地假上游 + 生产库上跑」。"""
    return _env_flag("NEXUS_ALLOW_LOCAL_UPSTREAM")


def check_upstream_safety(
    endpoint: Optional[str] = None,
    db_path: Optional[Path | str] = None,
) -> Optional[str]:
    """检查「本地假上游 + 生产库」组合，返回需要提示的文案（None 表示没问题）。"""
    global _LAST_WARNING
    if endpoint is None:
        try:
            from config import Config

            endpoint = getattr(Config, "DEEPSEEK_ENDPOINT", "")
        except Exception:  # pragma: no cover - config 不可用时跳过
            endpoint = ""
    if db_path is None:
        try:
            import database

            db_path = database.DB_PATH
        except Exception:  # pragma: no cover
            db_path = None

    if not is_loopback_endpoint(endpoint):
        _LAST_WARNING = None
        return None
    if not is_production_db(db_path):
        _LAST_WARNING = None
        return None
    if allowed_local_upstream():
        _LAST_WARNING = None
        return None

    _LAST_WARNING = (
        "DEEPSEEK_ENDPOINT 指向本机（假上游），但数据库是生产库 "
        f"{db_path}：测试数据会写进真实数据库。"
        "请给该进程设置 NEXUS_DB_PATH 指向临时文件；"
        "确实要这么做时设置 NEXUS_ALLOW_LOCAL_UPSTREAM=1。"
    )
    return _LAST_WARNING


def last_warning() -> Optional[str]:
    return _LAST_WARNING


def reset() -> None:
    """测试用：清空缓存的提示。"""
    global _LAST_WARNING
    _LAST_WARNING = None
