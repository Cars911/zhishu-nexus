"""PowerShell 启动器的无界面契约测试（只读，不启动/停止任何服务）。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "智枢控制台.ps1"


def _powershell():
    for name in ("pwsh", "powershell"):
        exe = shutil.which(name)
        if exe:
            return exe
    return ""


def _run(action: str, timeout: int = 120) -> dict:
    exe = _powershell()
    if not exe or not SCRIPT.exists():
        pytest.skip("当前环境没有 PowerShell 或启动器脚本")
    proc = subprocess.run(
        [exe, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT),
         "-Headless", "-Action", action, "-AsJson"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    assert proc.returncode == 0, f"PowerShell 退出码 {proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
    return json.loads(proc.stdout)


def test_status_headless_json():
    result = _run("Status")
    assert result["ok"] is True
    assert len(result["services"]) == 3
    assert {item["key"] for item in result["services"]} == {"8000", "8001", "frpc"}


def test_preflight_headless_json_has_required_checks():
    result = _run("Preflight")
    assert result["action"] == "Preflight"
    checks = {item["key"]: item for item in result["checks"]}
    for key in ("python", "backend_files", "backend_deps", "logs"):
        assert key in checks
        assert checks[key]["required"] is True
    assert "blocking" in result


def test_self_check_headless_json():
    result = _run("SelfCheck", timeout=60)
    assert result["action"] == "SelfCheck"
    assert "counts" in result and "checks" in result
    assert "live" in result and "detail" in result
    assert isinstance(result["ok"], bool)


def test_backend_start_uses_detached_process_and_tls_safe_names():
    """回归：uvicorn 不能继承调用方管道，TLS 路径不能被服务 key 变量遮蔽。"""
    text = SCRIPT.read_text(encoding="utf-8-sig")
    assert "function Start-DetachedCommand" in text
    assert 'start "" /b' in text
    assert "$TlsCert = Join-Path $Root" in text
    assert "$TlsKey = Join-Path $Root" in text

    start_block = text.split("function Start-Backend", 1)[1].split("function Start-Frpc", 1)[0]
    assert "Start-DetachedCommand" in start_block
    assert "-RedirectStandardOutput" not in start_block
    assert "--ssl-keyfile `\"$TlsKey`\"" in start_block
    assert "--ssl-certfile `\"$TlsCert`\"" in start_block


def test_tls_bypass_callback_runs_outside_powershell_runspace():
    """回归：HttpWebRequest 的证书回调不能是 PowerShell scriptblock。

    该回调在 .NET 线程执行，没有 Runspace，写 scriptblock 会让 8000 的
    HTTPS 自检稳定报 “The SSL connection could not be established”。
    """
    text = SCRIPT.read_text(encoding="utf-8-sig")
    assert "class NexusTlsBypass" in text
    assert "[NexusTlsBypass]::Create()" in text

    http_block = text.split("function Invoke-HttpGet", 1)[1].split("function Get-HealthUrl", 1)[0]
    assert "ServerCertificateValidationCallback = {" not in http_block


def test_startup_pid_lookup_forces_fresh_netstat():
    """回归：启动后回查 PID 不能命中启动前的 netstat 缓存。"""
    text = SCRIPT.read_text(encoding="utf-8-sig")
    assert "param([int]$Port, [switch]$Fresh)" in text
    for snippet in (
        "Get-ListenerPids -Port $Port -Fresh",
        "Get-ListenerPids -Port $port -Fresh",
        "Get-ListenerPids -Port 8000 -Fresh",
        "Get-ListenerPids -Port 8001 -Fresh",
    ):
        assert snippet in text
