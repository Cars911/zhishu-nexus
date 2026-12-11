"""应用日志可见性（默认 INFO 打到 stderr）。

背景：项目此前**没有任何 logging 配置**，于是只有 WARNING/ERROR 会经 logging
的 ``lastResort`` handler 落到 stderr，``logger.info(...)`` 全部凭空消失。
表现就是「服务没问题，但日志里什么都看不到」——预热完成、配额提醒、容灾
切换这类关键运维信息都看不见，排查只能靠猜。

这里只做一件最小的事：给 root logger 挂一个 stderr handler，并设默认 INFO。
uvicorn 自己的 logger 带 ``propagate=False``，所以不会重复打印。
测试环境（pytest）也能接到日志，但不会因为多一个 handler 而改变行为。

等级可用环境变量 ``LOG_LEVEL`` 覆盖（DEBUG/INFO/WARNING/ERROR）。
"""
from __future__ import annotations

import logging
import os
import sys

_DEFAULT_FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"
_DEFAULT_DATEFMT = "%Y-%m-%d %H:%M:%S"
_MARKER = "_nexus_logging_configured"


def _resolve_level(raw: str | None) -> int:
    name = (raw or "INFO").strip().upper()
    level = getattr(logging, name, None)
    if isinstance(level, int):
        return level
    return logging.INFO


def configure_logging(level: str | None = None) -> logging.Logger:
    """幂等地给 root logger 装一个 stderr handler，返回 root logger。"""
    root = logging.getLogger()
    if getattr(root, _MARKER, False):
        return root

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(_DEFAULT_FORMAT, _DEFAULT_DATEFMT))

    root.addHandler(handler)
    # 只有当 root 还没定过等级时才动它，避免覆盖用户显式配置（如 -vv）
    if root.level in (logging.NOTSET, logging.WARNING):
        root.setLevel(_resolve_level(level if level is not None else os.getenv("LOG_LEVEL")))
    setattr(root, _MARKER, True)
    return root
