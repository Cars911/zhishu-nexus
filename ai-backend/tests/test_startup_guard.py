"""启动期安全提醒：本地假上游 + 生产库必须被点名。

背景：2026-11-23 凌晨一个 e2e 探针用本地假上游起了 `api_gateway:app`，
而当时 `database.DB_PATH` 写死生产库，结果 726 条假会话写进了真实数据库。
这里把「组合检测」和「可隔离的数据库路径」都钉成回归用例。
"""
import os
import subprocess
import sys
import pathlib

import pytest

from services import startup_guard as guard

BACKEND = pathlib.Path(__file__).resolve().parents[1]
PROD_DB = BACKEND / "data" / "ai_gateway.db"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    guard.reset()
    monkeypatch.delenv("NEXUS_ALLOW_LOCAL_UPSTREAM", raising=False)
    yield
    guard.reset()


def test_loopback_endpoint_detection():
    assert guard.is_loopback_endpoint("http://127.0.0.1:8899/v1/chat/completions")
    assert guard.is_loopback_endpoint("http://localhost:8000/v1")
    assert guard.is_loopback_endpoint("http://[::1]:8000/v1")
    assert guard.is_loopback_endpoint("http://127.7.7.7/v1")
    assert not guard.is_loopback_endpoint("https://api.deepseek.com/v1/chat/completions")
    assert not guard.is_loopback_endpoint("")
    assert not guard.is_loopback_endpoint(None)


def test_production_db_detection(tmp_path):
    assert guard.is_production_db(PROD_DB)
    assert not guard.is_production_db(tmp_path / "ai_gateway.db")
    assert not guard.is_production_db(BACKEND / "data" / "quota.db")


def test_loopback_on_production_db_warns():
    text = guard.check_upstream_safety("http://127.0.0.1:8899/v1", PROD_DB)
    assert text and "NEXUS_DB_PATH" in text
    assert guard.last_warning() == text


def test_loopback_on_temp_db_is_quiet(tmp_path):
    assert guard.check_upstream_safety("http://127.0.0.1:8899/v1", tmp_path / "ai_gateway.db") is None
    assert guard.last_warning() is None


def test_remote_endpoint_on_production_db_is_quiet():
    assert guard.check_upstream_safety("https://api.deepseek.com/v1/chat/completions", PROD_DB) is None


def test_explicit_allow_flag_silences_warning(monkeypatch):
    monkeypatch.setenv("NEXUS_ALLOW_LOCAL_UPSTREAM", "1")
    assert guard.check_upstream_safety("http://127.0.0.1:8899/v1", PROD_DB) is None


def test_guard_is_wired_into_gateway():
    src = (BACKEND / "api_gateway.py").read_text(encoding="utf-8")
    assert "startup_guard.check_upstream_safety()" in src
    assert "startup_guard" in src


def test_db_path_honours_env_override(tmp_path):
    target = tmp_path / "temp_gateway.db"
    env = dict(os.environ)
    env["NEXUS_DB_PATH"] = str(target)
    env.pop("NEXUS_ALLOW_LOCAL_UPSTREAM", None)
    out = subprocess.run(
        [sys.executable, "-c", "import database; print(database.DB_PATH)"],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stderr
    assert pathlib.Path(out.stdout.strip()) == target
