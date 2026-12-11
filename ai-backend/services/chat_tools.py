"""流式对话可调用的服务端工具（OpenAI function-calling 协议）。

只登记「后端确实能执行」的工具，避免模型调用不存在的函数。
扩展方式：① 往 ``TOOL_SCHEMAS`` 加声明；② 在 ``_HANDLERS`` 注册实现；③ 补测试。

安全约定：
* 参数来自模型输出，一律按不可信输入处理，缺字段/类型错误都返回结构化错误；
* 返回值序列化后截断到 ``MAX_RESULT_CHARS``，避免把超长结果回灌给模型拖爆上下文；
* 工具异常只记录异常类型（不落参数），并以 ``{"ok": false}`` 回灌，绝不打断流。
"""
from __future__ import annotations

import json
import logging
from typing import Any, Callable

import ai_service
from services import tool_service

logger = logging.getLogger(__name__)

MAX_RESULT_CHARS = 4000

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "联网搜索时效性信息，返回标题、链接与摘要列表。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"},
                    "limit": {
                        "type": "integer",
                        "description": "返回条数，1-8，默认 5",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查询指定城市的实时天气（温度/天气/风向）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名，例如 深圳"},
                },
                "required": ["city"],
            },
        },
    },
]


def _parse_arguments(raw: str) -> dict:
    """把模型给的 arguments 字符串解析成 dict；任何异常都退化为空字典。"""
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _web_search(args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "query 不能为空"}
    try:
        limit = int(args.get("limit") or 5)
    except (TypeError, ValueError):
        limit = 5
    limit = max(1, min(limit, 8))
    results = ai_service.web_search(query, limit)
    return {"ok": True, "query": query, "results": results}


def _get_weather(args: dict) -> dict:
    city = str(args.get("city") or "").strip()
    if not city:
        return {"ok": False, "error": "city 不能为空"}
    payload = tool_service.fetch_tool("weather", {"city": city})
    return {
        "ok": payload.get("code") == 0,
        "city": city,
        "data": payload.get("data"),
        "message": payload.get("msg"),
    }


_HANDLERS: dict[str, Callable[[dict], dict]] = {
    "web_search": _web_search,
    "get_weather": _get_weather,
}


def run_tool(name: str, raw_arguments: str) -> str:
    """执行一个工具，返回可直接作为 ``role=tool`` content 的 JSON 字符串。"""
    handler = _HANDLERS.get(name)
    if handler is None:
        return json.dumps({"ok": False, "error": f"未知工具: {name}"}, ensure_ascii=False)
    try:
        payload = handler(_parse_arguments(raw_arguments))
    except Exception as exc:  # noqa: BLE001 - 工具失败不能打断对话流
        logger.warning("工具执行失败 name=%s type=%s", name, type(exc).__name__)
        payload = {"ok": False, "error": f"工具执行失败: {type(exc).__name__}"}
    text = json.dumps(payload, ensure_ascii=False)
    return text[:MAX_RESULT_CHARS]
