# ============================================================
#  tests/test_error_reports_auto.py — 自动生成的 error_reports.py 单元测试
#  仅覆盖，绝不修改业务代码。
# ============================================================
import sys
import time as _time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import error_reports
import pytest


@pytest.fixture(autouse=True)
def _reset_windows():
    error_reports._CLIENT_ERROR_WINDOWS.clear()
    yield
    error_reports._CLIENT_ERROR_WINDOWS.clear()


# ----------------------------- 脱敏 -----------------------------

def test_redact_api_key():
    out = error_reports._redact_error_text("api_key=sk-1234567890secret")
    assert "[REDACTED]" in out
    assert "sk-1234567890secret" not in out


def test_redact_authorization_password_token():
    out = error_reports._redact_error_text("password=hunter2; token=abc.def")
    assert "[REDACTED]" in out
    assert "hunter2" not in out
    assert "abc.def" not in out


def test_redact_bearer():
    out = error_reports._redact_error_text("Authorization: Bearer eyJabc.def.ghi")
    assert "[REDACTED]" in out
    assert "eyJabc" not in out
    assert "Authorization" in out  # 字段名保留，仅值被脱敏


def test_redact_no_secret_unchanged():
    text = "普通日志信息，没有敏感字段"
    assert error_reports._redact_error_text(text) == text


# ----------------------------- 客户端错误上报限流 -----------------------------

def test_allow_client_error_report_limit():
    ip = "203.0.113.5"
    for i in range(30):
        assert error_reports._allow_client_error_report(ip) is True
    # 第 31 次被限流
    assert error_reports._allow_client_error_report(ip) is False


def test_allow_client_error_report_expiry(monkeypatch):
    class Clock:
        def __init__(self):
            self.t = 1000.0

        def time(self):
            return self.t

    clock = Clock()
    monkeypatch.setattr(error_reports, "time", clock)
    ip = "203.0.113.6"
    assert error_reports._allow_client_error_report(ip) is True
    # 推进超过 60 秒窗口后，计数重置
    clock.t += 70
    assert error_reports._allow_client_error_report(ip) is True


def test_allow_client_error_report_distinct_ips():
    assert error_reports._allow_client_error_report("1.1.1.1") is True
    # 不同 IP 互不影响
    assert error_reports._allow_client_error_report("2.2.2.2") is True


# ----------------------------- 报告落盘 -----------------------------

def test_write_error_report_exception(monkeypatch, tmp_path):
    monkeypatch.setattr(error_reports, "ERROR_REPORT_DIR", tmp_path)
    rid = error_reports._write_error_report(ValueError("boom"))
    assert len(rid) == 12
    files = list(tmp_path.glob("*.json"))
    assert len(files) == 1
    import json
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data["error_type"] == "ValueError"
    assert data["message"] == "boom"
    assert data["report_id"] == rid


def test_write_error_report_redacts_secret(monkeypatch, tmp_path):
    monkeypatch.setattr(error_reports, "ERROR_REPORT_DIR", tmp_path)
    rid = error_reports._write_error_report(RuntimeError("password=topsecret"))
    files = list(tmp_path.glob(f"*-{rid}.json"))
    assert files
    import json
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert "[REDACTED]" in data["message"]
    assert "topsecret" not in data["message"]


def test_write_error_report_client_error_string(monkeypatch, tmp_path):
    monkeypatch.setattr(error_reports, "ERROR_REPORT_DIR", tmp_path)
    rid = error_reports._write_error_report("客户端错误文本", source="frontend",
                                            context={"uid": 7})
    files = list(tmp_path.glob(f"*-{rid}.json"))
    data = __import__("json").loads(files[0].read_text(encoding="utf-8"))
    assert data["error_type"] == "ClientError"
    assert data["context"] == {"uid": 7}


def test_global_exception_handler_writes(monkeypatch, tmp_path):
    monkeypatch.setattr(error_reports, "ERROR_REPORT_DIR", tmp_path)
    monkeypatch.setattr(error_reports, "ERROR_LOG_FILE", tmp_path / "error.log")
    # 直接调用不应抛出异常
    error_reports.global_exception_handler(ValueError, ValueError("oops"), None)
    assert len(list(tmp_path.glob("*.json"))) >= 1
    assert (tmp_path / "error.log").exists()


def test_excepthook_installed():
    assert sys.excepthook is error_reports.global_exception_handler
    assert hasattr(error_reports.threading, "excepthook")
    assert error_reports.threading.excepthook is error_reports.global_thread_exception_handler
