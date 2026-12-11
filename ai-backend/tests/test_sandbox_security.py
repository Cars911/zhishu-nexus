"""在线 Python / 计算器 RCE 防线回归（TDD 红灯先行）。

覆盖用户给出的三类攻击：
1. ``shutil.rmtree('/')`` —— 必须先被 AST 拦截，绝不能进入子进程；
2. ``while True`` 死循环 —— 必须由 3 秒子进程超时杀掉；
3. ``open('.env').read()`` —— 必须拦截文件读取，防止偷 Key。

另外锁定：全库生产代码不得出现裸 ``eval`` / ``exec`` / ``compile`` 调用；
计算器字面量走 ``ast.literal_eval``；Copilot 在线 Python 同样只能使用 3 秒。
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _ws():
    return importlib.import_module("services.workspace_sandbox")


def _forbid_subprocess(monkeypatch):
    ws = _ws()
    calls = []

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("危险代码不应进入子进程")

    monkeypatch.setattr(ws.subprocess, "run", spy)
    return ws, calls


def test_rmtree_slash_is_blocked_before_subprocess(monkeypatch):
    """import shutil; shutil.rmtree('/') 必须死在 AST 层。"""
    ws, calls = _forbid_subprocess(monkeypatch)
    with pytest.raises(ws.WorkspaceSecurityError):
        ws.run_code("import shutil\nshutil.rmtree('/')")
    assert calls == []


def test_read_dotenv_is_blocked_before_subprocess(monkeypatch):
    """open('.env').read() 不得进入子进程，避免读取服务端密钥。"""
    ws, calls = _forbid_subprocess(monkeypatch)
    with pytest.raises(ws.WorkspaceSecurityError):
        ws.run_code("print(open('.env').read())")
    assert calls == []


@pytest.mark.parametrize(
    "payload",
    [
        "import shutil",
        "from shutil import rmtree",
        "shutil.rmtree('/')",
        "__import__('shutil').rmtree('/')",
        "eval('1+1')",
        "exec('print(1)')",
        "open('.env').read()",
        "os.system('whoami')",
        "().__class__.__bases__[0].__subclasses__()",
        "getattr(__builtins__, 'open')('.env')",
    ],
)
def test_dangerous_payloads_are_rejected(payload):
    ws = _ws()
    with pytest.raises(ws.WorkspaceSecurityError):
        ws.validate_source(payload)


def test_infinite_loop_is_killed_by_three_second_timeout():
    """真实子进程执行；只允许 3 秒，超时返回 timeout=True。"""
    started = time.monotonic()
    result = _ws().run_code("while True:\n    pass")
    elapsed = time.monotonic() - started
    assert result["ok"] is False
    assert result["timeout"] is True
    assert elapsed < 8, f"死循环没有被及时终止: {elapsed:.2f}s"


def test_subprocess_contract_is_temp_cwd_empty_env_and_three_seconds(monkeypatch):
    ws = _ws()
    captured = {}

    class Done:
        returncode = 0
        stdout = "3\n"
        stderr = ""

    def fake_run(argv, **kwargs):
        captured["argv"] = list(argv)
        captured.update(kwargs)
        return Done()

    monkeypatch.setattr(ws.subprocess, "run", fake_run)
    ws.run_code("print(1 + 2)")

    assert ws.WORKSPACE_TIMEOUT_SECONDS == 3
    assert captured["timeout"] == 3
    assert captured["shell"] is False
    assert captured["env"] == {}
    assert captured["stdin"] is not None
    assert "-I" in captured["argv"] and "-S" in captured["argv"] and "-B" in captured["argv"]
    cwd = Path(captured["cwd"])
    assert cwd.name.startswith("ws_sandbox_")
    assert str(cwd) != str(ROOT)


def test_run_code_caps_caller_timeout_to_three_seconds(monkeypatch):
    """即使调用方传 60 秒，物理隔离层也必须回收成 3 秒。"""
    ws = _ws()
    captured = {}

    class Done:
        returncode = 0
        stdout = "ok\n"
        stderr = ""

    def fake_run(argv, **kwargs):
        captured.update(kwargs)
        return Done()

    monkeypatch.setattr(ws.subprocess, "run", fake_run)
    ws.run_code("print('ok')", timeout=60)
    assert captured["timeout"] == 3


def test_copilot_python_tool_uses_three_seconds(monkeypatch):
    """Copilot 的 run_python 与工作区共用同一物理隔离，不允许 10 秒。"""
    ws = _ws()
    captured = {}

    def fake_run_code(code, **kwargs):
        captured["code"] = code
        captured.update(kwargs)
        return {"ok": True, "output": "ok"}

    monkeypatch.setattr(ws, "run_code", fake_run_code)
    from services import copilot_tools

    result = asyncio.run(copilot_tools._run_python({"code": "print('ok')"}, {}))
    assert result["ok"] is True
    assert captured["timeout"] == 3


def test_calculator_uses_ast_literal_eval_for_literals(monkeypatch):
    """计算器字面量优先走 ast.literal_eval；不是 eval/exec。"""
    from routers import ai_tools

    calls = []
    original = ast.literal_eval

    def spy(node):
        calls.append(node)
        return original(node)

    monkeypatch.setattr(ai_tools.ast, "literal_eval", spy)
    result = ai_tools._run_calc("[1, 2, 3]", False)
    assert calls, "计算器没有调用 ast.literal_eval"
    assert result["value"] == "[1, 2, 3]"


def test_calculator_rejects_code_execution_payloads():
    from routers import ai_tools

    for payload in (
        "__import__('os').system('whoami')",
        "eval('1+1')",
        "open('.env').read()",
    ):
        with pytest.raises(ValueError):
            ai_tools._run_calc(payload, False)


def test_production_python_has_no_bare_eval_exec_compile():
    """全库生产 Python 代码不得直接调用 eval/exec/compile 执行用户输入。"""
    findings = []
    for path in (ROOT / "ai-backend").rglob("*.py"):
        rel = path.relative_to(ROOT)
        if "tests" in rel.parts or path.name.startswith("test_"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in {"eval", "exec", "compile"}
            ):
                findings.append(f"{rel}:{node.lineno}:{node.func.id}")
    assert findings == [], "生产代码仍有裸 eval/exec/compile 调用: " + ", ".join(findings)


def test_workspace_endpoint_blocks_rmtree_and_dotenv():
    """HTTP 侧也必须是 400/403，而不是执行或超时。"""
    from dependencies import get_current_user
    from routers import workspace

    app = FastAPI()
    app.include_router(workspace.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester", "uid": "NX_TESTER", "role": "user"
    }
    client = TestClient(app)

    for payload in ("import shutil\nshutil.rmtree('/')", "print(open('.env').read())"):
        response = client.post("/api/workspace/run", json={"code": payload})
        assert response.status_code in (400, 403), (payload, response.status_code, response.text[:200])
