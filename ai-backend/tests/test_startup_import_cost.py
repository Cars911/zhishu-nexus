"""启动期 import 成本守卫。

`pypdf` 只在「有人上传 PDF」时才用得上，却曾经在模块顶层 import，
光这一条就占启动 import 的 ~340ms（约 12%）。这里用子进程确认它不再被
启动路径带进来——否则以后有人好心把 import 挪回顶层，也没人会发现。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]


def test_pypdf_is_not_imported_at_startup():
    code = (
        "import sys, api_gateway, routers.ai_tools\n"
        "print('PYPDF_LOADED' if 'pypdf' in sys.modules else 'PYPDF_LAZY')\n"
    )
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND_DIR),
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert "PYPDF_LAZY" in result.stdout, result.stdout + result.stderr[-1000:]
