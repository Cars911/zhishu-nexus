"""全局错误捕获、脱敏与落盘报告（原 api_gateway.py 顶部逻辑）。"""
import json
import re
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path


ERROR_LOG_FILE = Path(__file__).resolve().parent / "error.log"
ERROR_REPORT_DIR = Path(__file__).resolve().parent / "error_reports"
_ERROR_REPORT_LOCK = threading.Lock()
_SECRET_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|authorization|password|token|secret)\b(\s*[:=]\s*[\"']?)([^\s,;\"'}]+)"
)
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[^\s,;\"'}]+")
_CLIENT_ERROR_WINDOWS = {}


def _redact_error_text(value: str) -> str:
    return _SECRET_PATTERN.sub(r"\1\2[REDACTED]", _BEARER_PATTERN.sub("Bearer [REDACTED]", value))


def _allow_client_error_report(client_ip: str) -> bool:
    now = time.time()
    with _ERROR_REPORT_LOCK:
        expired = [ip for ip, (started, _) in _CLIENT_ERROR_WINDOWS.items() if now - started >= 60]
        for ip in expired:
            _CLIENT_ERROR_WINDOWS.pop(ip, None)
        started, count = _CLIENT_ERROR_WINDOWS.get(client_ip, (now, 0))
        if count >= 30:
            return False
        _CLIENT_ERROR_WINDOWS[client_ip] = (started, count + 1)
    return True


def _write_error_report(error, source="backend", stack=None, context=None) -> str:
    report_id = uuid.uuid4().hex[:12]
    if isinstance(error, BaseException):
        error_type = type(error).__name__
        message = str(error)
        stack = stack or "".join(traceback.format_exception(type(error), error, error.__traceback__))
    else:
        error_type = "ClientError"
        message = str(error)

    report = {
        "report_id": report_id,
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": _redact_error_text(str(source)[:120]),
        "error_type": error_type[:120],
        "message": _redact_error_text(message[:3000]),
        "stack": _redact_error_text(str(stack or "")[:20000]),
        "context": context or {},
    }
    try:
        with _ERROR_REPORT_LOCK:
            ERROR_REPORT_DIR.mkdir(parents=True, exist_ok=True)
            report_path = ERROR_REPORT_DIR / f"{report['timestamp'][:10]}-{report_id}.json"
            temp_path = report_path.with_suffix(".tmp")
            temp_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            temp_path.replace(report_path)
    except Exception:
        traceback.print_exc()
    return report_id

def global_exception_handler(exc_type, exc_value, exc_tb):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    error_msg = f"\n{'='*60}\n[{timestamp}] 未捕获异常:\n"
    error_msg += ''.join(traceback.format_exception(exc_type, exc_value, exc_tb))
    error_msg += f"{'='*60}\n"
    _write_error_report(exc_value, source="process", stack=error_msg)
    try:
        with ERROR_LOG_FILE.open('a', encoding='utf-8') as f:
            f.write(error_msg)
            f.flush()
    except Exception as e:
        print(f"FATAL: 无法写入错误日志文件: {e}")
        print(error_msg)
    sys.__excepthook__(exc_type, exc_value, exc_tb)

sys.excepthook = global_exception_handler


def global_thread_exception_handler(args):
    stack = ''.join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
    _write_error_report(args.exc_value, source=f"thread:{args.thread.name}", stack=stack)


threading.excepthook = global_thread_exception_handler
