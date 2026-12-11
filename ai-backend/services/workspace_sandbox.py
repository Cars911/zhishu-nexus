"""Python 工作区安全执行沙箱（P0，2026-11-20）。

设计原则（对齐 P0 防御指令）：

1. **请求链路里绝不出现 ``exec`` / ``eval`` / ``compile``**。用户代码先过
   :func:`validate_source` 的 AST 白名单，再写成临时 ``.py`` 文件，由独立
   子进程以 ``runpy.run_path`` 执行**文件**（不是执行字符串）。
2. AST 校验拒绝所有 ``Import`` / ``ImportFrom``、危险调用
   （``eval`` / ``exec`` / ``open`` / ``__import__`` / ``compile`` / ...）、
   dunder 名称与属性访问、函数/类定义、lambda、with/try/async 等。
   只保留纯数据运算、字符串处理与预置的 ``math`` / ``json``。
3. 子进程强制 ``timeout=3``、``shell=False``、``env={}``，并用
   ``-I -S -B`` 隔离环境、禁用 site 与字节码写入；``cwd`` 为一次性临时目录。
4. :class:`WorkspaceRateLimiter` 提供按身份的滑动窗口限流，供中间件调用。

注意：本模块用 ``subprocess`` 是**可选执行后端**；即便不用子进程，
``validate_source`` 也是独立可测的纯函数。
"""
from __future__ import annotations

import ast
import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

__all__ = [
    "WorkspaceSecurityError", "validate_source", "run_code",
    "WorkspaceRateLimiter", "default_run_limiter",
    "WORKSPACE_TIMEOUT_SECONDS", "MAX_SOURCE_CHARS", "MAX_OUTPUT_CHARS",
]

WORKSPACE_TIMEOUT_SECONDS = 3
MAX_SOURCE_CHARS = 4000
MAX_AST_NODES = 2000
MAX_OUTPUT_CHARS = 8000

# 服务端自带的子进程入口（只接受文件路径，不接受网络输入）
_RUNNER = str(Path(__file__).resolve().parent / "_workspace_runner.py")


class WorkspaceSecurityError(ValueError):
    """代码未通过 AST 白名单；HTTP 层按 400 返回。"""

    status_code = 400

    def __init__(self, message: str, *, reason: str = "unsafe_syntax") -> None:
        super().__init__(message)
        self.reason = reason


# ---------------------------------------------------------------------------
# 1. AST 白名单
# ---------------------------------------------------------------------------
_ALLOWED_NODES = (
    # 结构
    ast.Module, ast.Expr, ast.Assign, ast.AugAssign,
    # 名字 / 常量
    ast.Name, ast.Load, ast.Store, ast.Del, ast.Constant,
    # 运算
    ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp,
    ast.Add, ast.Sub, ast.Mult, ast.MatMult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.LShift, ast.RShift, ast.BitAnd, ast.BitOr, ast.BitXor,
    ast.USub, ast.UAdd, ast.Not, ast.Invert, ast.And, ast.Or,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot,
    ast.In, ast.NotIn,
    # 容器 / 下标 / 推导式
    ast.List, ast.Tuple, ast.Set, ast.Dict, ast.Subscript, ast.Slice, ast.Starred,
    ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.comprehension,
    # 控制流（无限循环交由子进程 timeout 兜底）
    ast.If, ast.For, ast.While, ast.Break, ast.Continue, ast.Pass,
    # 调用 / 属性 / f-string
    ast.Call, ast.keyword, ast.Attribute, ast.JoinedStr, ast.FormattedValue,
)

# 显式列出禁止节点，报错信息更可读；不在 _ALLOWED_NODES 里的一律同样拒绝
_FORBIDDEN_NODES = (
    ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal,
    ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
    ast.Await, ast.Yield, ast.YieldFrom, ast.With, ast.AsyncWith,
    ast.Try, ast.TryStar, ast.ExceptHandler, ast.Raise, ast.Assert,
    ast.Delete, ast.NamedExpr, ast.AnnAssign,
)

_FORBIDDEN_NODE_LABELS = {
    ast.Import: "禁止 import 语句",
    ast.ImportFrom: "禁止 from ... import 语句",
    ast.Global: "禁止 global 语句",
    ast.Nonlocal: "禁止 nonlocal 语句",
    ast.FunctionDef: "工作区不允许定义函数",
    ast.AsyncFunctionDef: "工作区不允许定义异步函数",
    ast.ClassDef: "工作区不允许定义类",
    ast.Lambda: "工作区不允许 lambda",
    ast.With: "工作区不允许 with 上下文",
    ast.Try: "工作区不允许 try/except",
    ast.Raise: "工作区不允许 raise",
    ast.Assert: "工作区不允许 assert",
}

# 任何以 __ 开头的名字都拒绝；这里再补一批高危模块名
_FORBIDDEN_NAMES = frozenset({
    "eval", "exec", "compile", "open", "input", "breakpoint", "help",
    "exit", "quit", "globals", "locals", "vars", "getattr", "setattr",
    "delattr", "memoryview", "__import__", "importlib", "builtins",
    "os", "sys", "subprocess", "socket", "shutil", "pathlib", "ctypes",
    "pickle", "marshal", "threading", "multiprocessing", "webbrowser",
    "pty", "commands", "posix", "nt", "code", "codeop", "runpy",
})

# 允许直接调用的裸名字（纯数据运算 / 字符串处理）
_SAFE_CALL_NAMES = frozenset({
    "print", "len", "abs", "round", "min", "max", "sum", "sorted", "reversed",
    "int", "float", "str", "bool", "list", "tuple", "set", "dict", "frozenset",
    "range", "enumerate", "zip", "map", "filter", "all", "any", "divmod",
    "pow", "repr", "format", "chr", "ord", "bin", "hex", "oct", "bytes",
    "bytearray", "slice",
})

# 预置模块暴露的属性/方法（math / json 由子进程注入，用户不能 import）
_SAFE_MODULE_ATTRS = {
    "math": frozenset({
        "pi", "e", "tau", "inf", "nan", "sqrt", "sin", "cos", "tan",
        "floor", "ceil", "trunc", "fabs", "factorial", "gcd", "lcm",
        "log", "log2", "log10", "exp", "pow", "degrees", "radians",
        "hypot", "isclose", "isfinite", "isnan", "comb", "perm", "prod",
    }),
    "json": frozenset({"dumps", "loads"}),
}

# 哪怕是非 dunder 属性，这些名字也不允许调用
_FORBIDDEN_METHODS = frozenset({
    "system", "popen", "spawn", "spawnl", "spawnv", "check_output",
    "check_call", "call", "run", "exec", "eval", "read", "write",
    "open", "remove", "unlink", "rmdir", "mkdir", "rename", "connect",
    "send", "recv", "import_module", "load_module", "apply", "execute",
    # str.format / format_map 的格式串能访问 dunder 属性，属于经典沙箱逃逸
    # 载荷族（例如 "{0.__class__}".format(x)），即便 AST 看不到也一并封掉。
    "format", "format_map",
})


def _check_attribute(node: ast.Attribute) -> None:
    if node.attr.startswith("_"):
        raise WorkspaceSecurityError(
            f"禁止访问 dunder/私有属性: {node.attr}", reason="dunder"
        )
    if node.attr in _FORBIDDEN_METHODS:
        raise WorkspaceSecurityError(
            f"禁止调用危险方法: {node.attr}", reason="dangerous_call"
        )
    if isinstance(node.value, ast.Name) and node.value.id in _SAFE_MODULE_ATTRS:
        allowed = _SAFE_MODULE_ATTRS[node.value.id]
        if node.attr not in allowed:
            raise WorkspaceSecurityError(
                f"{node.value.id}.{node.attr} 不在白名单内", reason="module_attr"
            )


def _check_call(node: ast.Call) -> None:
    func = node.func
    if isinstance(func, ast.Name):
        if func.id not in _SAFE_CALL_NAMES:
            raise WorkspaceSecurityError(
                f"禁止调用函数: {func.id}", reason="dangerous_call"
            )
    elif isinstance(func, ast.Attribute):
        _check_attribute(func)
    else:
        raise WorkspaceSecurityError("不允许的调用形式", reason="call_form")
    if len(node.args) > 32 or len(node.keywords) > 8:
        raise WorkspaceSecurityError("调用参数过多", reason="complexity")
    for kw in node.keywords:
        if kw.arg is None:
            raise WorkspaceSecurityError("不支持 **kwargs 展开", reason="call_form")


def validate_source(source: str) -> ast.Module:
    """用 ``ast.parse`` 做严格白名单校验；通过则返回 AST，否则抛 400 语义异常。"""
    if not isinstance(source, str) or not source.strip():
        raise WorkspaceSecurityError("代码为空", reason="empty")
    if len(source) > MAX_SOURCE_CHARS:
        raise WorkspaceSecurityError(
            f"代码过长（>{MAX_SOURCE_CHARS} 字符）", reason="too_long"
        )
    # 拒绝 NUL 与其它控制字符（防源码混淆/注入）
    if any(ord(ch) < 9 or (13 < ord(ch) < 32) for ch in source):
        raise WorkspaceSecurityError("代码包含非法控制字符", reason="control_char")

    try:
        tree = ast.parse(source, mode="exec")
    except SyntaxError as exc:
        raise WorkspaceSecurityError(f"语法错误: {exc.msg}", reason="syntax") from exc
    except ValueError as exc:  # 源码含 NUL 时 ast.parse 抛 ValueError
        raise WorkspaceSecurityError(f"源码非法: {exc}", reason="syntax") from exc

    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_AST_NODES:
        raise WorkspaceSecurityError("AST 节点过多", reason="complexity")

    for node in nodes:
        if isinstance(node, _FORBIDDEN_NODES):
            label = _FORBIDDEN_NODE_LABELS.get(type(node))
            raise WorkspaceSecurityError(
                label or f"禁止的语法: {type(node).__name__}",
                reason="forbidden_syntax",
            )
        if not isinstance(node, _ALLOWED_NODES):
            raise WorkspaceSecurityError(
                f"不支持的语法: {type(node).__name__}", reason="unsupported_syntax"
            )
        if isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in _FORBIDDEN_NAMES:
                raise WorkspaceSecurityError(
                    f"禁止使用名称: {node.id}", reason="forbidden_name"
                )
        elif isinstance(node, ast.Attribute):
            _check_attribute(node)
        elif isinstance(node, ast.Call):
            _check_call(node)
    return tree


# ---------------------------------------------------------------------------
# 2. 子进程执行（timeout=3 / shell=False / env={}）
# ---------------------------------------------------------------------------
def run_code(source: str, *, timeout: float = WORKSPACE_TIMEOUT_SECONDS) -> dict:
    """校验后把代码写入临时文件，在隔离子进程中执行并返回输出。

    绝不在当前进程里 ``exec``/``eval`` 用户代码；子进程超时直接 kill。
    调用方即使传入更长的 timeout，也会被硬上限收回到 3 秒。
    """
    try:
        requested_timeout = float(timeout)
    except (TypeError, ValueError):
        requested_timeout = float(WORKSPACE_TIMEOUT_SECONDS)
    timeout = max(0.1, min(requested_timeout, float(WORKSPACE_TIMEOUT_SECONDS)))

    validate_source(source)  # 第一道闸门：不过校验绝不落盘、绝不启动子进程

    with tempfile.TemporaryDirectory(prefix="ws_sandbox_") as tmpdir:
        script = Path(tmpdir) / "main.py"
        script.write_text(source.rstrip() + "\n", encoding="utf-8")
        argv = [sys.executable, "-I", "-S", "-B", _RUNNER, str(script)]
        started = time.monotonic()
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                shell=False,
                env={},
                cwd=str(tmpdir),
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "timeout": True,
                "output": "",
                "error": f"执行超时（超过 {timeout} 秒），已终止进程",
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
        except OSError as exc:
            return {
                "ok": False,
                "timeout": False,
                "output": "",
                "error": f"沙箱启动失败: {exc}",
                "duration_ms": int((time.monotonic() - started) * 1000),
            }

        output = (proc.stdout or "") + (proc.stderr or "")
        truncated = len(output) > MAX_OUTPUT_CHARS
        return {
            "ok": proc.returncode == 0,
            "timeout": False,
            "output": output[:MAX_OUTPUT_CHARS],
            "truncated": truncated,
            "returncode": proc.returncode,
            "error": "" if proc.returncode == 0 else "程序运行出错",
            "duration_ms": int((time.monotonic() - started) * 1000),
        }


# ---------------------------------------------------------------------------
# 3. 频率限制（供中间件调用）
# ---------------------------------------------------------------------------
class WorkspaceRateLimiter:
    """按身份的滑动窗口限流；线程安全，避免并发绕过。"""

    def __init__(self, *, limit: int = 5, window_seconds: float = 10.0,
                 clock: Callable[[], float] | None = None) -> None:
        self.limit = max(1, int(limit))
        self.window = max(0.1, float(window_seconds))
        self._clock = clock or time.monotonic
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.RLock()

    def check(self, key: str) -> tuple[bool, float]:
        """返回 ``(是否放行, 需等待秒数)``。"""
        now = self._clock()
        with self._lock:
            hits = [t for t in self._hits.get(key, ()) if now - t < self.window]
            if len(hits) >= self.limit:
                self._hits[key] = hits
                return False, max(0.0, self.window - (now - hits[0]))
            hits.append(now)
            self._hits[key] = hits
            return True, 0.0

    def allow(self, key: str) -> bool:
        return self.check(key)[0]

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


_default_limiter: WorkspaceRateLimiter | None = None
_default_lock = threading.RLock()


def default_run_limiter() -> WorkspaceRateLimiter:
    """全局单例；可由 ``.env`` 的 WORKSPACE_RATE_LIMIT / WORKSPACE_RATE_WINDOW 调整。"""
    global _default_limiter
    with _default_lock:
        if _default_limiter is None:
            try:
                limit = int(os.getenv("WORKSPACE_RATE_LIMIT", "5"))
                window = float(os.getenv("WORKSPACE_RATE_WINDOW", "10"))
            except (TypeError, ValueError):
                limit, window = 5, 10.0
            _default_limiter = WorkspaceRateLimiter(limit=limit, window_seconds=window)
        return _default_limiter


def identity_from_token(token: str) -> str:
    """把 Bearer token 折成不可逆短指纹，避免把凭证放进限流表。"""
    return "t:" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:32]
