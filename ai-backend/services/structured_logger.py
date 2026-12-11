"""结构化 JSON 日志封装（可观测性基础设施，不改动任何业务代码）。

设计要点
--------
* 每条日志固定输出 ``timestamp / level / trace_id / message`` 四个字段，
  额外上下文（component、latency_ms、status_code ...）平铺进同一个 JSON 对象，
  stdout / stderr 单行 JSON 可直接被 Promtail / Filebeat / Fluent Bit 采集到
  Grafana Loki 或 ELK，无需再做 grok 解析。
* ``trace_id`` 由 ``ContextVar`` 自动继承：同一个请求内的同步代码、
  ``asyncio.to_thread`` 之外的新建 Task、以及下游函数，无需层层传参。
* 只给自己的命名 logger 装 handler，``propagate=False``，绝不改 root logger，
  也不影响其它 Agent 正在写的日志行为。
* 不含任何凭据；日志内容里不打印 API Key / Token。

环境变量
--------
* ``OBS_LOG_LEVEL``：默认 INFO。
* ``OBS_LOG_STREAM``：stdout（默认）/ stderr。
* ``APP_NAME``：写入 service 字段，复用项目既有配置。
"""
from __future__ import annotations

import json
import logging
import os
import sys
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from typing import Any

__all__ = [
    "JsonFormatter",
    "StructuredLogger",
    "get_json_logger",
    "get_trace_id",
    "set_trace_id",
    "reset_trace_id",
]

#: 请求级 trace_id 上下文。默认空串，格式化时回落为 ``-``。
_trace_id_var: ContextVar[str] = ContextVar("obs_trace_id", default="")

_HANDLER_MARKER = "_obs_json_handler"


def set_trace_id(value: str) -> Token:
    """绑定当前上下文的 trace_id，返回 token 供 finally 中复位。"""
    return _trace_id_var.set(value or "")


def reset_trace_id(token: Token) -> None:
    """复位上下文，避免线程池 / 长连接复用时 trace_id 串号。"""
    _trace_id_var.reset(token)


def get_trace_id() -> str:
    """取当前上下文 trace_id；没有绑定时返回 ``-``。"""
    return _trace_id_var.get() or "-"


class JsonFormatter(logging.Formatter):
    """把 LogRecord 序列化成单行 JSON。"""

    def __init__(self, *, service: str | None = None) -> None:
        super().__init__()
        self.service = service or os.getenv("APP_NAME", "Nexus AI") or "Nexus AI"

    def format(self, record: logging.LogRecord) -> str:
        fields: dict[str, Any] = dict(getattr(record, "obs_fields", None) or {})
        trace_id = fields.pop("trace_id", None) or get_trace_id()
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "trace_id": trace_id,
            "message": record.getMessage(),
            "service": self.service,
            "logger": record.name,
        }
        # 四个必填字段不可被业务上下文覆盖
        for key, value in fields.items():
            if key not in payload:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def _resolve_level(level: str | int | None) -> int:
    if level is None:
        level = os.getenv("OBS_LOG_LEVEL", "INFO")
    if isinstance(level, int):
        return level
    resolved = logging.getLevelName(str(level).strip().upper())
    return resolved if isinstance(resolved, int) else logging.INFO


def get_json_logger(
    name: str = "observability",
    *,
    level: str | int | None = None,
    stream: Any = None,
) -> logging.Logger:
    """返回一个带单行 JSON handler 的标准库 Logger（幂等）。

    也允许业务代码直接用 stdlib 风格：
    ``get_json_logger("foo").info("hi", extra={"obs_fields": {"latency_ms": 3}})``
    """
    logger = logging.getLogger(name)
    logger.setLevel(_resolve_level(level))
    logger.propagate = False

    if any(getattr(h, _HANDLER_MARKER, False) for h in logger.handlers):
        return logger

    if stream is None:
        stream = sys.stderr if os.getenv("OBS_LOG_STREAM", "stdout").strip().lower() == "stderr" else sys.stdout
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    setattr(handler, _HANDLER_MARKER, True)
    logger.addHandler(handler)
    return logger


class StructuredLogger:
    """极简封装：``log.info("msg", component="redis", latency_ms=1.2)``。

    ``trace_id`` 自动从 ContextVar 取，也可用关键字显式覆盖。
    ``exc_info=True`` 会把异常栈写进 ``exception`` 字段。
    """

    def __init__(
        self,
        name: str = "observability",
        *,
        level: str | int | None = None,
        stream: Any = None,
    ) -> None:
        self._logger = get_json_logger(name, level=level, stream=stream)

    def _emit(self, level: int, message: str, **fields: Any) -> None:
        if not self._logger.isEnabledFor(level):
            return
        exc_info = fields.pop("exc_info", False)
        trace_id = fields.pop("trace_id", None) or get_trace_id()
        fields["trace_id"] = trace_id
        self._logger.log(
            level,
            message,
            extra={"obs_fields": fields},
            exc_info=exc_info,
        )

    def debug(self, message: str, **fields: Any) -> None:
        self._emit(logging.DEBUG, message, **fields)

    def info(self, message: str, **fields: Any) -> None:
        self._emit(logging.INFO, message, **fields)

    def warning(self, message: str, **fields: Any) -> None:
        self._emit(logging.WARNING, message, **fields)

    def error(self, message: str, **fields: Any) -> None:
        self._emit(logging.ERROR, message, **fields)

    def critical(self, message: str, **fields: Any) -> None:
        self._emit(logging.CRITICAL, message, **fields)
