"""P0：Python 工作区 RCE 防御回归（TDD 红灯先行）。

攻击者视角的载荷：``import os`` / ``__import__('os')`` / ``exec()`` /
``open()`` / dunder 逃逸 / ``while True: pass``，以及 subprocess 三要素、
中间件限流、``/v1/calc`` 彻底移除 eval。
"""
import ast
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


BLOCKED_PAYLOADS = [
    "import os",
    "import os; os.system('whoami')",
    "from os import system; system('whoami')",
    "__import__('os').system('whoami')",
    "exec('import os; os.system(\"whoami\")')",
    "eval('__import__(\"os\").system(\"whoami\")')",
    "open('/etc/passwd').read()",
    "compile('1+1', '<s>', 'eval')",
    "().__class__.__bases__[0].__subclasses__()",
    "globals()['__builtins__']",
    "getattr(__builtins__, 'eval')('1+1')",
    "print(__name__)",
    "importlib.import_module('os')",
    "while True:\n    import os",
    "lambda: __import__('os')",
    "(lambda: 1)()",
    "'{0.__class__.__mro__}'.format(1)",
    "'{0.__globals__}'.format(print)",
    "def f():\n    import os\nf()",
    "async def f():\n    pass",
]

ALLOWED_PAYLOADS = [
    "print(1 + 2)",
    "x = [i * i for i in range(5)]\nprint(sum(x))",
    "print('hello'.upper())",
    "print(json.dumps({'a': 1}))",
    "print(math.sqrt(16))",
    "name = 'world'\nprint(f'hello {name}')",
]


# ---------------------------------------------------------------------------
# 1. AST 校验：Import / ImportFrom / 危险调用 / dunder 一律拦截
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("payload", BLOCKED_PAYLOADS)
def test_ast_validator_rejects_dangerous_source(payload):
    ws = _ws()
    with pytest.raises(ws.WorkspaceSecurityError) as info:
        ws.validate_source(payload)
    assert info.value.status_code in (400, 403)


@pytest.mark.parametrize("payload", ALLOWED_PAYLOADS)
def test_ast_validator_allows_pure_computation(payload):
    assert _ws().validate_source(payload) is not None


@pytest.mark.parametrize("payload", BLOCKED_PAYLOADS)
def test_run_code_never_hands_dangerous_source_to_subprocess(payload, monkeypatch):
    ws = _ws()
    calls = []

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("危险代码不应进入子进程")

    monkeypatch.setattr(ws.subprocess, "run", spy)
    with pytest.raises(ws.WorkspaceSecurityError):
        ws.run_code(payload)
    assert calls == []


# ---------------------------------------------------------------------------
# 2. 真实执行：正常代码可跑，死循环必须被 3 秒超时杀掉
# ---------------------------------------------------------------------------
def test_benign_code_runs_and_captures_stdout():
    result = _ws().run_code("print(1 + 2)")
    assert result["ok"] is True
    assert "3" in result["output"]


def test_pure_data_and_string_helpers_work():
    result = _ws().run_code(
        "print(json.dumps({'v': math.sqrt(16)}))\n"
        "print('abc'.upper())\n"
        "print(sum(i * i for i in range(5)))"
    )
    assert result["ok"] is True, result["output"]
    assert "4.0" in result["output"] and "ABC" in result["output"] and "30" in result["output"]


def test_while_true_is_killed_by_timeout():
    ws = _ws()
    started = time.monotonic()
    result = ws.run_code("while True:\n    pass")
    elapsed = time.monotonic() - started
    assert result["ok"] is False
    assert result.get("timeout") is True
    assert elapsed < 8, f"死循环没有被及时终止: {elapsed:.2f}s"


def test_subprocess_uses_timeout_3_shell_false_and_empty_env(monkeypatch):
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
    assert "-I" in captured["argv"] and "-S" in captured["argv"]


def test_sandbox_modules_contain_no_exec_eval_or_compile():
    for rel in (
        "services/workspace_sandbox.py",
        "services/_workspace_runner.py",
        "routers/workspace.py",
        "routers/ai_tools.py",
    ):
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        bad = [
            n for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id in {"eval", "exec", "compile"}
        ]
        assert bad == [], f"{rel} 仍在用 eval/exec/compile 直接执行代码"


# ---------------------------------------------------------------------------
# 3. 频率限制：中间件层挡住疯狂提交
# ---------------------------------------------------------------------------
def test_rate_limiter_blocks_burst_and_is_per_identity():
    ws = _ws()
    rl = ws.WorkspaceRateLimiter(limit=3, window_seconds=60)
    assert [rl.allow("u1") for _ in range(3)] == [True, True, True]
    assert rl.allow("u1") is False
    assert rl.allow("u2") is True, "不能因为一个用户超限就拖垮所有人"


def test_rate_limiter_recovers_after_window():
    ws = _ws()
    clock = {"now": 1000.0}
    rl = ws.WorkspaceRateLimiter(limit=1, window_seconds=10,
                                 clock=lambda: clock["now"])
    assert rl.allow("u") is True
    assert rl.allow("u") is False
    clock["now"] += 11
    assert rl.allow("u") is True


def test_middleware_returns_429_only_on_workspace_path():
    from middleware.workspace_rate_limit import WorkspaceRateLimitMiddleware

    app = FastAPI()
    app.add_middleware(WorkspaceRateLimitMiddleware, limit=2, window_seconds=60)

    @app.post("/api/workspace/run")
    def _run():
        return {"ok": True}

    @app.post("/other")
    def _other():
        return {"ok": True}

    client = TestClient(app)
    codes = [client.post("/api/workspace/run").status_code for _ in range(4)]
    assert codes == [200, 200, 429, 429]
    assert client.post("/other").status_code == 200, "限流不能误伤其它路由"


# ---------------------------------------------------------------------------
# 4. HTTP 端点：四组攻击载荷端到端拦截 / 超时
# ---------------------------------------------------------------------------
def _client():
    from routers import workspace
    from dependencies import get_current_user

    app = FastAPI()
    app.include_router(workspace.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "tester", "uid": "NX_TESTER", "role": "user"
    }
    return TestClient(app)


@pytest.mark.parametrize("payload", [
    "import os; os.system('whoami')",
    "__import__('os').system('whoami')",
    "exec('print(1)')",
    "open('/etc/passwd')",
])
def test_run_endpoint_blocks_rce_payloads(payload):
    r = _client().post("/api/workspace/run", json={"code": payload})
    assert r.status_code in (400, 403), (payload, r.status_code, r.text[:200])


def test_run_endpoint_returns_ok_for_pure_code():
    r = _client().post("/api/workspace/run", json={"code": "print(1 + 2)"})
    assert r.status_code == 200, r.text
    assert "3" in r.json()["output"]


def test_run_endpoint_kills_infinite_loop():
    r = _client().post("/api/workspace/run", json={"code": "while True:\n    pass"})
    assert r.status_code in (400, 408), r.text
    assert r.json().get("timeout") is True
