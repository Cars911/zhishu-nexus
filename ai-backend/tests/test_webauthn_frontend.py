"""WebAuthn 前端接线护栏：按钮存在、只在支持时显示、调用正确的端点。"""

from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
FRONTEND = BASE / "frontend"
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


def read(name: str) -> str:
    return (FRONTEND / name).read_text(encoding="utf-8")


def test_settings_has_biometric_block_hidden_by_default():
    html = read("settings.html")
    for element in ("bioRow", "bioBlock", "bioAdd", "bioList", "bioMsg"):
        assert f'id="{element}"' in html, element
    # 默认隐藏，等 JS 确认浏览器支持才显示
    assert 'id="bioRow" hidden' in html
    assert 'id="bioBlock" hidden' in html


def test_settings_js_registers_credential():
    js = read("settings.js")
    assert "window.PublicKeyCredential" in js
    assert "navigator.credentials.create" in js
    assert "/v1/auth/webauthn/register/options" in js
    assert "/v1/auth/webauthn/register/verify" in js
    assert "/v1/auth/webauthn/credentials" in js
    # base64url 与 ArrayBuffer 互转必须存在，否则系统 API 会拒绝
    assert "atob(" in js and "btoa(" in js
    assert "attestationObject" in js and "clientDataJSON" in js


def test_settings_js_hides_block_without_webauthn():
    js = read("settings.js")
    marker = "if (!window.isSecureContext || !window.PublicKeyCredential || !navigator.credentials) return;"
    assert marker in js


def test_login_page_has_biometric_button_hidden():
    html = read("index.html")
    assert 'id="bioUnlock" hidden' in html
    assert 'id="bioUnlockBtn"' in html
    assert "指纹 / 面容解锁" in html


def test_app_js_unlocks_with_assertion():
    js = read("app.js")
    assert "initBioUnlock" in js
    assert "navigator.credentials.get" in js
    assert "/v1/auth/webauthn/login/options" in js
    assert "/v1/auth/webauthn/login/verify" in js
    assert "authenticatorData" in js and "signature" in js
    # 启动时由 initQuickUnlock 统一试 PIN 和指纹
    assert "initPinUnlock(who)" in js and "initBioUnlock(who)" in js
    assert "initQuickUnlock();" in js


def test_no_emoji_in_webauthn_ui():
    for name in ("settings.html", "index.html", "app.js", "settings.js"):
        text = read(name)
        assert "🔒" not in text and "🔑" not in text and "👆" not in text, name


def test_gateway_has_biometric_login_below_password():
    gateway = (BASE.parent / "login-gateway")
    html = (gateway / "index.html").read_text(encoding="utf-8")
    js = (gateway / "gateway.js").read_text(encoding="utf-8")
    for element in ("biometric-login", "bio-identify", "bio-login-btn", "bio-factor",
                    "bio-account-name", "bio-pin", "bio-password", "bio-submit"):
        assert f'id="{element}"' in html, element
    # 指纹/面容入口必须位于账密 + 微信之后，且默认隐藏等浏览器能力检测。
    assert html.index('id="wechat-login"') < html.index('id="biometric-login"')
    assert 'id="biometric-login" class="biometric-login" hidden' in html
    # 无用户名 -> 认证器选账号 -> 二次验证 -> 原 SSO 回跳。
    assert "/v1/auth/webauthn/discover/options" in js
    assert "/v1/auth/webauthn/discover/verify" in js
    assert "/v1/sso/biometric/authorize" in js
    assert "navigator.credentials.get" in js
    assert "completeAuthorization(result)" in js
    assert "has_pin" in js


def test_main_app_boots_without_login_flash():
    js = read("app.js")
    html = read("index.html")
    assert "DOMContentLoaded" in js
    assert "window.addEventListener('load'" not in js
    assert "/v1/sso/session-token" in js
    assert "restoreSessionFromCookie" in js
    assert "nexus-booting" in html
    assert "html.nexus-booting .view" in html
