# middleware/__init__.py
"""独立的安全 / 可观测性中间件包（多模块并行开发共用）。

本包内的模块均为「可插拔、零侵入」实现：不修改任何既有路由 / 数据库 /
前端 / main.py，只有显式调用各自的 ``install_*`` 才会挂载到应用上。

刻意 **不在包初始化时导入任何子模块**：本目录由多个并行模块共用
（``input_security.py`` / ``trace.py`` ...），急切导入会让一个模块的依赖
问题污染另一个模块的导入。需要时请用显式路径，例如：

    from middleware.input_security import install_input_security
    from middleware.trace import TraceIDMiddleware

仅对 ``InputSecurityMiddleware`` / ``install_input_security`` 提供惰性快捷属性。
"""
from typing import Any

__all__ = ["InputSecurityMiddleware", "install_input_security"]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from . import input_security
        return getattr(input_security, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
