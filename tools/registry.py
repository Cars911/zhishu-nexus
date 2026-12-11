"""全站 Agent 标准化工具注册中心（Tool Registry）。

职责：注册 → 存储 → 暴露元数据（OpenAI / DeepSeek function calling schema）
      → 权限钩子 → 严格参数校验 → 执行 Mock 实现。

不依赖 ai-backend 任何模块，也不修改 main.py / services/ / models/ / 前端。
可执行：``python -m tools.registry`` 直接打印生成的 tools schema。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Callable, Iterable, Literal

from pydantic import BaseModel, ValidationError

from schemas.tool_inputs import (
    ChangePasswordInput,
    GetHomeworkInput,
    ParseProtocolInput,
    SearchKnowledgeInput,
)

Role = Literal["guest", "user", "admin"]
_ROLE_RANK: dict[str, int] = {"guest": 0, "user": 1, "admin": 2}
_TOOL_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")

ToolHandler = Callable[[BaseModel], dict[str, Any]]
PermissionHook = Callable[["ToolSpec", "UserContext"], bool]


@dataclass(frozen=True)
class UserContext:
    """调用方身份。默认是普通登录用户，不传 role 就别想碰高危工具。"""

    username: str
    role: Role = "user"
    is_active: bool = True


@dataclass(frozen=True)
class ToolSpec:
    """一条工具元数据。冻结，注册后不可被运行时篡改。"""

    name: str
    description: str
    input_model: type[BaseModel]
    handler: ToolHandler
    required_role: Role | None = None
    tags: tuple[str, ...] = field(default_factory=tuple)


def default_permission_hook(spec: ToolSpec, user: UserContext) -> bool:
    """默认权限钩子（Mock 实现，fail-closed）。

    * 未激活用户一律拒绝；
    * 普通工具最低要求 user（guest 不可调用）；
    * ``required_role`` 是「最低角色等级」，例如 admin 工具只有 admin 能过。
    """
    if not user.is_active:
        return False
    needed = spec.required_role or "user"
    if user.role not in _ROLE_RANK or needed not in _ROLE_RANK:
        return False
    return _ROLE_RANK[user.role] >= _ROLE_RANK[needed]


def default_permission_hook_with_fail_closed(
    registry: "ToolRegistry", spec: ToolSpec, user: UserContext
) -> bool:
    """包一层：钩子自身抛异常时按「拒绝」处理，绝不因异常放行。"""
    try:
        return bool(registry.permission_hook(spec, user))
    except Exception:  # noqa: BLE001 - 安全钩子必须 fail-closed
        return False


def _openai_parameters(model: type[BaseModel], *, strict: bool) -> dict[str, Any]:
    """Pydantic → OpenAI function.parameters（JSON Schema）。

    OpenAI strict 模式要求 additionalProperties=false 且所有属性都出现在
    required 里；extra="forbid" 已保证前者，这里补齐后者。
    """
    schema = model.model_json_schema(by_alias=True)
    schema.pop("title", None)
    schema["additionalProperties"] = False
    if strict:
        schema["required"] = list(schema.get("properties", {}))
    return schema


class ToolRegistry:
    """注册、存储、暴露并执行工具。线程不安全的部分只有 register，构建期调用即可。"""

    def __init__(self, permission_hook: PermissionHook | None = None) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self.permission_hook: PermissionHook = permission_hook or default_permission_hook

    # ------------------------------------------------------------------
    #  注册 / 存储
    # ------------------------------------------------------------------
    def register(
        self,
        name: str,
        description: str,
        input_model: type[BaseModel],
        handler: ToolHandler,
        *,
        required_role: Role | None = None,
        tags: Iterable[str] = (),
    ) -> ToolSpec:
        if not _TOOL_NAME_RE.match(name):
            raise ValueError(f"工具名非法（需匹配 {_TOOL_NAME_RE.pattern}）: {name!r}")
        if name in self._tools:
            raise ValueError(f"工具已注册，禁止重复: {name}")
        if not description or not description.strip():
            raise ValueError("description 不能为空")
        if not (isinstance(input_model, type) and issubclass(input_model, BaseModel)):
            raise TypeError("input_model 必须是 Pydantic BaseModel 子类")
        if not callable(handler):
            raise TypeError("handler 必须可调用")
        if required_role is not None and required_role not in _ROLE_RANK:
            raise ValueError(f"未知角色: {required_role!r}")

        spec = ToolSpec(
            name=name,
            description=description.strip(),
            input_model=input_model,
            handler=handler,
            required_role=required_role,
            tags=tuple(tags),
        )
        self._tools[name] = spec
        return spec

    def get(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise KeyError(f"未知工具: {name}") from exc

    def list_tools(self) -> list[str]:
        return list(self._tools)

    def __len__(self) -> int:
        return len(self._tools)

    def describe(self, name: str) -> dict[str, Any]:
        """暴露单条完整元数据（给人看的调试/管理接口）。"""
        spec = self.get(name)
        return {
            "name": spec.name,
            "description": spec.description,
            "required_role": spec.required_role,
            "tags": list(spec.tags),
            "parameters": _openai_parameters(spec.input_model, strict=False),
        }

    # ------------------------------------------------------------------
    #  OpenAI / DeepSeek tools 列表
    # ------------------------------------------------------------------
    def get_openai_tools_schema(
        self,
        names: Iterable[str] | None = None,
        *,
        strict: bool = False,
    ) -> list[dict[str, Any]]:
        """生成可直接塞进 ``chat.completions.create(tools=...)`` 的列表。

        格式::

            [{"type": "function",
              "function": {"name": ..., "description": ..., "parameters": {...}}}]
        """
        selected = self.list_tools() if names is None else list(names)
        result: list[dict[str, Any]] = []
        for name in selected:
            spec = self.get(name)
            function: dict[str, Any] = {
                "name": spec.name,
                "description": spec.description,
                "parameters": _openai_parameters(spec.input_model, strict=strict),
            }
            if strict:
                function["strict"] = True
            result.append({"type": "function", "function": function})
        return result

    # ------------------------------------------------------------------
    #  校验 + 执行（参数来自模型输出，一律按不可信输入处理）
    # ------------------------------------------------------------------
    def invoke(
        self,
        name: str,
        arguments: str | bytes | dict[str, Any] | BaseModel,
        user: UserContext,
    ) -> dict[str, Any]:
        try:
            spec = self.get(name)
        except KeyError:
            return self._error("unknown_tool", f"未知工具: {name}")

        if not default_permission_hook_with_fail_closed(self, spec, user):
            needed = spec.required_role or "user"
            return self._error("permission_denied", f"权限不足：需要 {needed} 角色")

        try:
            validated = self._validate(spec, arguments)
        except (ValidationError, ValueError, TypeError):
            # 不回灌原始参数，避免把模型输出/敏感值写进日志或对话上下文
            return self._error("invalid_arguments", "参数不符合工具契约")

        try:
            data = spec.handler(validated)
        except Exception as exc:  # noqa: BLE001 - 工具失败不能打断 Agent 流程
            return self._error("tool_error", f"工具执行失败: {type(exc).__name__}")

        return {"ok": True, "tool": spec.name, "data": data}

    @staticmethod
    def _validate(spec: ToolSpec, arguments: Any) -> BaseModel:
        if isinstance(arguments, spec.input_model):
            return arguments
        if isinstance(arguments, (str, bytes, bytearray)):
            return spec.input_model.model_validate_json(arguments)
        if isinstance(arguments, dict):
            return spec.input_model.model_validate(arguments)
        raise TypeError("arguments 必须是 JSON 字符串或 dict")

    @staticmethod
    def _error(code: str, message: str) -> dict[str, Any]:
        return {"ok": False, "code": code, "error": message}


# ----------------------------------------------------------------------
#  核心工具的 Mock 实现（业务逻辑全是假的，但链路真实可跑）
# ----------------------------------------------------------------------

def _mock_get_homework(payload: GetHomeworkInput) -> dict[str, Any]:
    return {
        "subject": payload.subject,
        "date": payload.date,
        "items": [
            {
                "id": f"HW-{payload.date.replace('-', '')}-01",
                "title": f"{payload.subject}课后练习",
                "status": "pending",
            }
        ],
    }


def _mock_search_knowledge(payload: SearchKnowledgeInput) -> dict[str, Any]:
    return {
        "query": payload.query,
        "total": 1,
        "hits": [{"doc": "知识库索引.md", "score": 0.92, "excerpt": f"关于 {payload.query} 的片段"}],
    }


def _mock_parse_protocol(payload: ParseProtocolInput) -> dict[str, Any]:
    return {
        "book_id": payload.book_id,
        "page": payload.page,
        "answer": f"Mock 官方答案：{payload.book_id} 第 {payload.page} 页",
    }


def _mock_change_password(payload: ChangePasswordInput) -> dict[str, Any]:
    # 安全提醒：真实实现绝不能把明文密码回传模型，此处仅验证 admin 钩子。
    return {"user_id": payload.user_id, "changed": True, "note": "Mock：仅演示 admin 权限"}


def build_default_registry(permission_hook: PermissionHook | None = None) -> ToolRegistry:
    """构建带 3 个核心工具 + 1 个 admin 高危工具的注册中心。"""
    registry = ToolRegistry(permission_hook=permission_hook)
    registry.register(
        name="get_homework",
        description="按科目和日期查询作业列表，返回作业 ID、标题与完成状态。",
        input_model=GetHomeworkInput,
        handler=_mock_get_homework,
        tags=("core", "homework"),
    )
    registry.register(
        name="search_knowledge",
        description="在本地文档知识库中按关键词检索相关片段。",
        input_model=SearchKnowledgeInput,
        handler=_mock_search_knowledge,
        tags=("core", "rag"),
    )
    registry.register(
        name="parse_protocol",
        description="按教材编号和页码解析官方答案/协议页内容。",
        input_model=ParseProtocolInput,
        handler=_mock_parse_protocol,
        tags=("core", "protocol"),
    )
    registry.register(
        name="change_password",
        description="[高危] 修改指定用户的登录密码，仅管理员可用。",
        input_model=ChangePasswordInput,
        handler=_mock_change_password,
        required_role="admin",
        tags=("dangerous", "account"),
    )
    return registry


@lru_cache(maxsize=1)
def get_default_registry() -> ToolRegistry:
    """进程内共享的只读注册表（注册完成后不要再改）。"""
    return build_default_registry()


if __name__ == "__main__":  # pragma: no cover
    print(json.dumps(build_default_registry().get_openai_tools_schema(),
                     ensure_ascii=False, indent=2))
