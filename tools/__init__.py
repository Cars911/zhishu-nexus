"""全站 Agent 工具注册中心包（独立于 ai-backend）。

惰性导出：避免 ``python -m tools.registry`` 时因包预导入子模块而触发
runpy 的 "found in sys.modules" 警告；同时保留 ``from tools import ToolRegistry``。
"""
from __future__ import annotations

from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查器
    from tools.registry import (
        PermissionHook,
        Role,
        ToolHandler,
        ToolRegistry,
        ToolSpec,
        UserContext,
        build_default_registry,
        default_permission_hook,
        get_default_registry,
    )

_EXPORTS = {
    "ToolRegistry",
    "ToolSpec",
    "UserContext",
    "Role",
    "ToolHandler",
    "PermissionHook",
    "default_permission_hook",
    "build_default_registry",
    "get_default_registry",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module 'tools' has no attribute {name!r}")
    from tools import registry

    return getattr(registry, name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | _EXPORTS)
