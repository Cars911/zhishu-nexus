"""新版双入口启动器的只读契约测试（不启动 / 不停止任何服务）。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GUI_CMD = ROOT / "启动智枢.cmd"
CLI_CMD = ROOT / "启动智枢CLI.cmd"
GUI_PS1 = ROOT / "launcher" / "gui.ps1"
CLI_PS1 = ROOT / "launcher" / "cli.ps1"
CORE_PS1 = ROOT / "launcher" / "core.ps1"


def _powershell(prefer_pwsh: bool = True):
    names = ("pwsh", "powershell") if prefer_pwsh else ("powershell", "pwsh")
    for name in names:
        exe = shutil.which(name)
        if exe:
            return exe
    return ""


def _run_cli(action: str, *extra: str, timeout: int = 90) -> dict:
    exe = _powershell()
    if not exe:
        pytest.skip("当前环境没有 PowerShell")
    proc = subprocess.run(
        [exe, "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", str(CLI_PS1), "-Action", action, *extra],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=timeout,
    )
    assert proc.returncode == 0, f"PowerShell 退出码 {proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
    return json.loads(proc.stdout)


def test_gui_entry_script_exists_and_is_double_clickable():
    assert GUI_CMD.exists()
    assert GUI_PS1.exists()
    text = GUI_CMD.read_text(encoding="utf-8-sig")
    assert "-WindowStyle Hidden" in text
    assert "launcher\\gui.ps1" in text


def test_cli_entry_script_passes_arguments_and_has_no_gui():
    assert CLI_CMD.exists()
    assert CLI_PS1.exists()
    text = CLI_CMD.read_text(encoding="utf-8-sig")
    assert "launcher\\cli.ps1" in text
    assert "%*" in text
    assert "-WindowStyle Hidden" not in text


def test_core_stop_only_targets_project_uvicorn():
    text = CORE_PS1.read_text(encoding="utf-8-sig")
    assert "Test-CommandLineIsBackend" in text
    assert "api_gateway:app" in text
    assert "Stop-Process -Id $pidValue" in text
    assert "端口被其他程序占用" in text


def test_cli_status_json_reports_three_services():
    result = _run_cli("status", "-Json")
    assert result["ok"] is True
    assert len(result["services"]) == 3
    assert {item["key"] for item in result["services"]} == {"8000", "8001", "frpc"}


def test_cli_preflight_json_has_required_checks():
    result = _run_cli("check", "-Json")
    checks = {item["key"]: item for item in result["checks"]}
    for key in ("python", "backend_files", "backend_deps", "logs"):
        assert key in checks
        assert checks[key]["required"] is True
    assert "blocking" in result


def test_gui_script_loads_without_opening_window():
    exe = _powershell(prefer_pwsh=False)
    if not exe:
        pytest.skip("当前环境没有 PowerShell")
    proc = subprocess.run(
        [exe, "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", str(GUI_PS1), "-CheckOnly"],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "gui-check-ok" in proc.stdout
