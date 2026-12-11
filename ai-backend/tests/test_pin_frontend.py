"""PIN 前端的静态护栏：登录页面板、设置页区块、以及「别把敏感逻辑写进 HTML」。

这些都是字符串级断言——它们防的是「重构时不小心把接线删了」，不替代真浏览器验收
（真链路由 `.run/verify_pin.py` 跑，7 项全过）。
"""

from pathlib import Path

FRONT = Path(__file__).resolve().parents[1] / "frontend"


def read(name: str) -> str:
    return (FRONT / name).read_text(encoding="utf-8")


def test_login_page_has_pin_panel():
    html = read("index.html")
    assert 'id="pinUnlock"' in html
    assert 'id="pinInput"' in html
    assert 'id="pinUnlockBtn"' in html
    assert 'id="pinUsePassword"' in html
    # 面板默认隐藏，由 JS 判断后再显示
    assert 'id="pinUnlock" hidden' in html


def test_app_js_wires_pin_unlock():
    js = read("app.js")
    assert "DEVICE_KEY = 'nexus.device_id'" in js
    assert "function deviceId()" in js
    assert "function initPinUnlock(who)" in js
    assert "initQuickUnlock()" in js
    assert "function unlockWithPin()" in js
    assert "/v1/auth/pin/status" in js
    assert "/v1/auth/pin/verify" in js
    # 解锁成功后必须走和密码登录一样的收尾（setToken + USER_KEY + enterApp）
    tail = js[js.index("function unlockWithPin()"):]
    tail = tail[: tail.index("\n        }\n")]
    assert "setToken(data.token)" in tail
    assert "enterApp()" in tail


def test_settings_page_has_pin_block():
    html = read("settings.html")
    for needle in ('id="pinState"', 'id="pinValue"', 'id="pinPassword"', 'id="pinSave"', 'id="pinClear"'):
        assert needle in html, needle


def test_settings_js_posts_and_deletes_pin():
    js = read("settings.js")
    assert "api('/v1/auth/pin'," in js or 'api("/v1/auth/pin",' in js
    assert "method: 'POST'" in js
    assert "method: 'DELETE'" in js
    assert "nexus.device_id" in js
    # PIN 区块必须在主 IIFE 内（曾经放外面导致 api/profile 不在作用域，徽标永远「状态未知」）
    body = js[js.index("(function () {"):]
    assert body.index("/* ===== 快速解锁（PIN）===== */") < body.rindex("})();")


def test_pin_panel_is_before_password_button():
    """面板放在登录按钮上方，用户先看到「快速解锁」，再看到密码登录。"""
    html = read("index.html")
    assert html.index('id="pinUnlock"') < html.index('id="loginBtn"')
