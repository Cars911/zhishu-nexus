"""Copilot 侧边栏可调用的工具注册表（带风险分级）。

与 ``services/chat_tools.py`` 的分工：
* ``chat_tools`` 是「对话里让模型顺手查一下」，全部低风险、同步实现；
* 这里的工具会真的动系统状态（跑代码 / 删数据 / 花钱生图），所以每个工具都要
  显式声明 ``requires_approval``，由 ``services/copilot_agent.py`` 决定是否挂起等人点同意。

扩展方式：往 ``TOOL_REGISTRY`` 注册一条 ``ToolSpec``；参数 schema 直接复用 OpenAI function 协议。
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import ai_service
from services import tool_service

logger = logging.getLogger(__name__)

MAX_RESULT_CHARS = 4000
DRAW_DEFAULT_SIZE = 1024


@dataclass(frozen=True)
class ToolSpec:
    """一个可被 Agent 调用的工具。

    ``requires_approval=True`` 表示「执行前必须有人点同意」——这是人机协同的
    唯一闸门，所以默认必须是保守值：加新工具时如果拿不准，就写 True。
    """

    name: str
    label: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]
    requires_approval: bool = False


# ---------------------------------------------------------------- 工具实现

async def _web_search(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "query 不能为空"}
    try:
        limit = int(args.get("limit") or 5)
    except (TypeError, ValueError):
        limit = 5
    limit = max(1, min(limit, 8))
    searcher = getattr(ai_service, "web_search", None) or ai_service._web_search  # noqa: SLF001
    results = await asyncio.to_thread(searcher, query, limit)
    return {"ok": True, "query": query, "count": len(results or []), "results": results}


async def _get_weather(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    city = str(args.get("city") or "").strip()
    if not city:
        return {"ok": False, "error": "city 不能为空"}
    payload = await asyncio.to_thread(tool_service.fetch_tool, "weather", {"city": city})
    return {"ok": payload.get("code") == 0, "city": city, "data": payload.get("data")}


async def _write_essay(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    topic = str(args.get("topic") or "").strip()
    if not topic:
        return {"ok": False, "error": "topic 不能为空"}
    style = str(args.get("style") or "议论文")
    try:
        length = int(args.get("length") or 600)
    except (TypeError, ValueError):
        length = 600
    length = max(200, min(length, 2000))
    messages = [
        {
            "role": "system",
            "content": (
                "你是一名中学语文教师，擅长命题作文训练。请直接输出一篇完整作文，"
                f"文体 {style}，约 {length} 字，结构清晰、语言自然，不要任何前言或注释。"
            ),
        },
        {"role": "user", "content": f"题目：{topic}\n请开始写作。"},
    ]
    result = await asyncio.to_thread(ai_service._deepseek_chat, messages)  # noqa: SLF001
    reply = str(result.get("reply") or "").strip()
    if not reply:
        return {"ok": False, "error": "模型没有返回内容"}
    return {"ok": True, "topic": topic, "style": style, "essay": reply}


async def _draw_image(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        return {"ok": False, "error": "prompt 不能为空"}
    try:
        size = int(args.get("size") or DRAW_DEFAULT_SIZE)
    except (TypeError, ValueError):
        size = DRAW_DEFAULT_SIZE
    size = max(256, min(size, 1536))
    # 只拼 URL、不在这里下载：图片是浏览器按需拉取的，Agent 不需要把几百 KB 塞进上下文。
    url = (
        "https://image.pollinations.ai/prompt/"
        f"{quote(prompt)}?width={size}&height={size}&nologo=true&seed={uuid.uuid4().hex[:8]}"
    )
    return {"ok": True, "prompt": prompt, "size": size, "url": url}


async def _run_python(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    from services import workspace_sandbox

    code = str(args.get("code") or "")
    if not code.strip():
        return {"ok": False, "error": "code 不能为空"}
    try:
        # 与工作区共用同一套物理隔离；强制 3 秒上限，不允许 Agent 自己放宽。
        result = await asyncio.to_thread(
            workspace_sandbox.run_code,
            code,
            timeout=workspace_sandbox.WORKSPACE_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - 沙箱异常要变成结构化结果
        return {"ok": False, "error": f"执行失败：{type(exc).__name__}"}
    payload = dict(result)
    payload.setdefault("ok", False)
    return payload


async def _delete_data(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """只允许删「当前用户自己的一条会话」——高危不在于删，而在于删错人的。"""
    import database

    uid = str(ctx.get("uid") or "")
    conversation_id = args.get("conversation_id")
    if not uid:
        return {"ok": False, "error": "缺少用户身份"}
    try:
        conversation_id = int(conversation_id)
    except (TypeError, ValueError):
        return {"ok": False, "error": "conversation_id 必须是整数"}

    def _do_delete() -> int:
        conn = database.get_conn()
        try:
            cur = conn.execute(
                "DELETE FROM conversations WHERE id = ? AND user_id = ?",
                (conversation_id, uid),
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    deleted = await asyncio.to_thread(_do_delete)
    # 删不到就直说，不要假装成功
    return {"ok": deleted > 0, "deleted": deleted, "conversation_id": conversation_id}


# ---------------------------------------------------------------- 注册表

class ToolRegistry:
    """Copilot 工具注册表：统一收口 schema、审批标记与执行入口。

    单独做成类，方便测试替换 / 后续插件化注册；生产代码通过模块级
    ``TOOL_REGISTRY`` 使用同一份实例。
    """

    def __init__(self) -> None:
        self.specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self.specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self.specs.get(name)

    def schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.parameters,
                },
            }
            for spec in self.specs.values()
        ]


TOOL_REGISTRY = ToolRegistry()
TOOL_SPECS: dict[str, ToolSpec] = TOOL_REGISTRY.specs


def _register(spec: ToolSpec) -> None:
    TOOL_REGISTRY.register(spec)


_register(
    ToolSpec(
        name="web_search",
        label="联网搜索",
        description="联网搜索时效性信息，返回标题、链接与摘要列表。",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词"},
                "limit": {"type": "integer", "description": "返回条数 1-8，默认 5"},
            },
            "required": ["query"],
        },
        handler=_web_search,
        requires_approval=False,
    )
)

_register(
    ToolSpec(
        name="get_weather",
        label="天气查询",
        description="查询指定城市的实时天气。",
        parameters={
            "type": "object",
            "properties": {"city": {"type": "string", "description": "城市名，例如 深圳"}},
            "required": ["city"],
        },
        handler=_get_weather,
        requires_approval=False,
    )
)

_register(
    ToolSpec(
        name="write_essay",
        label="作文生成",
        description="按题目写一篇完整的中学作文，返回正文。",
        parameters={
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "作文题目"},
                "style": {"type": "string", "description": "文体，默认议论文"},
                "length": {"type": "integer", "description": "目标字数，默认 600"},
            },
            "required": ["topic"],
        },
        handler=_write_essay,
        requires_approval=False,
    )
)

_register(
    ToolSpec(
        name="draw_image",
        label="生图",
        description="根据描述生成一张图片，返回可直接打开的图片链接。",
        parameters={
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "画面描述"},
                "size": {"type": "integer", "description": "边长像素，默认 1024"},
            },
            "required": ["prompt"],
        },
        handler=_draw_image,
        requires_approval=False,
    )
)

_register(
    ToolSpec(
        name="run_python",
        label="在线 Python",
        description="在受限沙箱里执行一段 Python 代码并返回输出（不能读写文件、不能 import）。",
        parameters={
            "type": "object",
            "properties": {"code": {"type": "string", "description": "要执行的 Python 代码"}},
            "required": ["code"],
        },
        handler=_run_python,
        requires_approval=True,      # 高危：执行代码必须人工批准
    )
)

_register(
    ToolSpec(
        name="delete_data",
        label="删除数据",
        description="删除当前用户自己的一条会话记录，返回删除条数。",
        parameters={
            "type": "object",
            "properties": {
                "conversation_id": {"type": "integer", "description": "要删除的会话 id"}
            },
            "required": ["conversation_id"],
        },
        handler=_delete_data,
        requires_approval=True,      # 高危：删数据必须人工批准
    )
)


def get_spec(name: str) -> ToolSpec | None:
    return TOOL_REGISTRY.get(name)


def tool_schemas() -> list[dict[str, Any]]:
    """转成 OpenAI function-calling 的 tools 参数。"""
    return TOOL_REGISTRY.schemas()


def parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


async def run_tool(name: str, args: dict[str, Any], ctx: dict[str, Any] | None = None) -> str:
    """执行工具，返回可直接回灌给模型的 JSON 字符串。"""
    spec = get_spec(name)
    if spec is None:
        return json.dumps({"ok": False, "error": f"未知工具: {name}"}, ensure_ascii=False)
    try:
        payload = await spec.handler(args or {}, ctx or {})
    except Exception as exc:  # noqa: BLE001 - 工具失败不能打断整条流
        logger.warning("copilot 工具失败 name=%s type=%s", name, type(exc).__name__)
        payload = {"ok": False, "error": f"工具执行失败：{type(exc).__name__}"}
    text = json.dumps(payload, ensure_ascii=False)
    return text[:MAX_RESULT_CHARS]
