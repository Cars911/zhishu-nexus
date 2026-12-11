"""设置中心与图标纠偏的护栏测试。

改前端最容易的翻车方式是「静态文件被删/引用写错/悄悄退回 Emoji」，
所以这里把关键锚点钉死：页面能 200、入口在、齿轮不再冒充管理员、
偏好真的从 localStorage 流进聊天请求。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient

import api_gateway

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
client = TestClient(api_gateway.app)


def _read(name: str) -> str:
    return (FRONTEND / name).read_text(encoding="utf-8")


def test_settings_page_is_served():
    resp = client.get("/settings")

    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    body = resp.text
    for anchor in ('id="profile"', 'id="security"', 'id="ai"', 'id="data"', "设置中心"):
        assert anchor in body, f"设置中心缺少 {anchor}"


def test_settings_assets_are_served():
    for name in ("settings.css", "settings.js", "prefs.js"):
        resp = client.get(f"/{name}")
        assert resp.status_code == 200, name
        assert len(resp.content) > 500, name


def test_settings_route_stays_out_of_openapi():
    # 新页面不参与 94 paths / 100 ops 的契约快照
    assert "/settings" not in api_gateway.app.openapi()["paths"]


def test_admin_entry_removed_and_settings_stays_gear():
    html = _read("index.html")

    # 管理员入口已收敛到 localhost:5174 的管理控制台，主站不再保留第二套验证入口
    assert 'id="adminBtn"' not in html
    assert 'id="menuAdmin"' not in html
    settings_block = html.split('id="menuSettings"', 1)[1][:220]
    assert "#i-settings" in settings_block, "设置入口必须继续使用齿轮图标"
    assert "管理员验证" not in html


def test_user_menu_links_to_settings():
    html = _read("index.html")

    assert 'id="userMenuBtn"' in html
    assert 'href="/settings"' in html
    assert 'id="menuSettings"' in html
    # 抽屉里也要有入口，手机上才找得到
    assert 'class="app-drawer-link" href="/settings"' in html


def test_no_emoji_left_in_shell_scripts():
    # 侧边栏/气泡里的 emoji 在 Windows 和 Android 上字形不一致，统一换成 SVG
    for name in ("index.html", "app.js"):
        text = _read(name)
        for emoji in ("⚙", "🔑", "🛡", "👤", "🤖", "🎨", "📷", "🧰", "🗑", "🚪", "📎", "🎤"):
            assert emoji not in text, f"{name} 里还残留 {emoji}"


def test_chat_request_honours_preferences():
    js = _read("app.js")

    assert "NexusPrefs" in js
    assert "model: (window.NexusPrefs" in js
    assert "deepThinking" in js
    assert "speakText(fullAnswer)" in js, "开启语音播报后要在回答结束时朗读"
    assert "speechSynthesis" in js


def test_settings_js_has_clipboard_fallback_and_password_flow():
    js = _read("settings.js")

    assert "navigator.clipboard" in js
    assert 'execCommand' in js and "请手动复制" in js
    assert "/v1/auth/password" in js
    assert "/v1/user/avatar" in js
    assert "defaultAvatarSvg" in js, "没上传头像时要按 UID 生成默认头像"


@pytest.mark.parametrize(
    "needle",
    [
        "stroke-width",
        "prefers-reduced-motion",
        ".user-menu-pop",
        ".icon",
    ],
)
def test_icon_styles_keep_layout_stable(needle):
    css = _read("app.css")

    assert needle in css
    # 微交互只允许 transform，不许改宽高（否则切换图标时布局抖动）
    hover_rules = [line for line in css.splitlines() if ".icon" in line and "transform" in line]
    assert hover_rules, "图标 hover 应该有 transform 微交互"
    assert not any("width:" in line and "hover" in line for line in css.splitlines())
