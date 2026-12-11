"""工作区子进程入口（services/_workspace_runner.py）的安全约束测试。

这个文件是「用户代码真正被执行的最后一跳」，覆盖率必须锁住：
- 白名单 builtins 生效（print/math/json 可用）；
- 危险内建函数（open / eval / exec / __import__ / compile / globals）确实拿不到；
- 参数个数不对时立刻退出。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _run(tmp_path: Path, code: str) -> subprocess.CompletedProcess:
    script = tmp_path / "user_program.py"
    script.write_text(code, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "services._workspace_runner", str(script)],
        cwd=str(BACKEND_DIR),
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_runs_script_with_print_and_math(tmp_path):
    proc = _run(tmp_path, "print('hello'); print(math.sqrt(9)); print(json.dumps({'a': 1}))\n")
    assert proc.returncode == 0, proc.stderr
    assert "hello" in proc.stdout
    assert "3.0" in proc.stdout
    assert '{"a": 1}' in proc.stdout


def test_open_is_not_available(tmp_path):
    proc = _run(tmp_path, "print(open('C:/Windows/win.ini').read())\n")
    assert proc.returncode != 0
    assert "NameError" in proc.stderr or "open" in proc.stderr
    assert "win.ini" not in proc.stdout


def test_import_machinery_is_not_available(tmp_path):
    proc = _run(tmp_path, "import os\nprint(os.getcwd())\n")
    # import 需要 __import__，白名单里没有，必须失败
    assert proc.returncode != 0
    assert "ImportError" in proc.stderr or "NameError" in proc.stderr


def test_eval_exec_and_compile_are_not_available(tmp_path):
    for snippet in ("eval('1+1')", "exec('x = 1')", "compile('1', '<s>', 'eval')"):
        proc = _run(tmp_path, f"print({snippet})\n")
        assert proc.returncode != 0, f"{snippet} 本不该可用"
        assert "NameError" in proc.stderr, proc.stderr


def test_globals_and_locals_are_not_available(tmp_path):
    for snippet in ("globals()", "locals()"):
        proc = _run(tmp_path, f"print({snippet})\n")
        assert proc.returncode != 0
        assert "NameError" in proc.stderr


def test_requires_exactly_one_argument():
    proc = subprocess.run(
        [sys.executable, "-m", "services._workspace_runner"],
        cwd=str(BACKEND_DIR),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode != 0
    assert "需要且只需要一个脚本路径" in (proc.stderr + proc.stdout)


def test_user_exception_produces_readable_traceback(tmp_path):
    proc = _run(tmp_path, "print(1/0)\n")
    assert proc.returncode != 0
    assert "ZeroDivisionError" in proc.stderr
