"""工作区子进程入口（服务端资产，不接收网络输入）。

只做两件事：
1. 构造最小 ``__builtins__`` 白名单（没有 open / eval / exec / __import__）；
2. 用 ``runpy.run_path`` 执行**临时脚本文件**。

注意 ``runpy`` 执行的是文件，不是 ``exec("...")`` 字符串；用户代码在进入
本进程之前已经过 ``services/workspace_sandbox.validate_source`` 的 AST 白名单。
"""
from __future__ import annotations

import builtins
import json
import math
import runpy
import sys

_SAFE_BUILTIN_NAMES = (
    "abs", "all", "any", "bin", "bool", "bytearray", "bytes", "chr",
    "dict", "divmod", "enumerate", "filter", "float", "format", "frozenset",
    "hash", "hex", "int", "len", "list", "map", "max", "min", "oct", "ord",
    "pow", "print", "range", "repr", "reversed", "round", "set", "slice",
    "sorted", "str", "sum", "tuple", "zip",
    # 常见异常类型：让用户代码报错时仍然能得到可读的 Traceback
    "Exception", "ValueError", "TypeError", "ZeroDivisionError",
    "IndexError", "KeyError", "RuntimeError", "StopIteration",
)

_SAFE_BUILTINS = {
    name: getattr(builtins, name)
    for name in _SAFE_BUILTIN_NAMES
    if hasattr(builtins, name)
}


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("workspace runner: 需要且只需要一个脚本路径")
    runpy.run_path(
        sys.argv[1],
        init_globals={
            "__builtins__": _SAFE_BUILTINS,
            "math": math,
            "json": json,
        },
        run_name="__main__",
    )


if __name__ == "__main__":
    main()
