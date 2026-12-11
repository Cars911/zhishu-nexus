"""前端把 413/502/503/504 也翻译成人话（而不是只显示「请求失败（503）」）。

真实用户看到的错误提示，全是前端这一层决定的：
后端 503 返回 `{"detail":"模型服务繁忙，请稍后重试"}`，但 `ux-guard.classifyApiError`
原来只认 429 和 400，其它状态码直接落到调用方 `请求失败（${resp.status}）`。

这里只做静态护栏（真正的行为断言在 `ai-backend/frontend/tests/ux-guard.test.mjs`，
用 `node --test` 跑）：防止有人把这两个文件改回去。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


def test_ux_guard_explains_more_status_codes():
    src = (FRONTEND / "ux-guard.js").read_text(encoding="utf-8")
    for status in ("413", "502", "503", "504"):
        assert f"status === {status}" in src, f"ux-guard 没有处理 {status}"
    assert "请求超时，请稍后重试" in src
    assert "服务暂时繁忙，请稍后重试" in src


def test_app_intercepts_the_same_status_codes():
    src = (FRONTEND / "app.js").read_text(encoding="utf-8")
    assert "API_TOAST_STATUSES" in src
    for status in ("400", "413", "429", "502", "503", "504"):
        assert status in src


def test_500_is_not_swallowed_by_the_toast_layer():
    """500 的 detail 可能带内部信息，不能直接弹给用户。"""
    src = (FRONTEND / "ux-guard.js").read_text(encoding="utf-8")
    start = src.index("function classifyApiError")
    end = src.index("// ---------------- SSE ----------------")
    body = src[start:end]
    assert "status === 500" not in body
