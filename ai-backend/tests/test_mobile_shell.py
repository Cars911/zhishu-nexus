"""Day 1 移动端修补的静态护栏：键盘避让、触摸滑动、微信上传提示。

这些是纯文本断言（不起浏览器），交互验收靠 frontend/tests/mobile.test.mjs 与真机。
"""

import pathlib

FRONT = pathlib.Path(__file__).resolve().parents[1] / "frontend"


def _read(name: str) -> str:
    return (FRONT / name).read_text(encoding="utf-8")


def test_main_site_declares_keyboard_widget_resize():
    html = _read("index.html")
    # Android Chrome 需要在 keyboard 出现时缩内容，而不是只缩 visual viewport
    assert "interactive-widget=resizes-content" in html
    # 适配层必须早于 app.js，DOMContentLoaded 后才能拿到 showToast
    mobile = html.index('<script src="mobile.js')
    app = html.index('<script src="app.js')
    assert mobile < app


def test_body_height_follows_visual_viewport():
    css = _read("app.css")
    assert "height: var(--app-vh, 100vh)" in css
    assert "--app-vh: 100vh" in css
    assert "@supports (height: 100dvh)" in css
    assert "body.kb-open .input-area" in css
    assert "body.kb-open .import-modal-backdrop" in css


def test_mobile_module_covers_three_day1_parts():
    src = _read("mobile.js")
    # 1) 键盘：visualViewport + 焦点兜底 + iOS 回滚
    assert "visualViewport" in src
    assert "computeViewport" in src
    assert "addEventListener('focusin'" in src
    assert "window.scrollTo(0, 0)" in src or "win.scrollTo(0, 0)" in src
    # 2) 触摸滑动：方向锁定 + 导入弹窗下滑关闭
    assert "classifySwipe" in src
    assert "if (dy < 0) { drag = null; return; }" in src
    assert "dismiss = d.dy > 96" in src
    # 3) 微信浏览器提示
    assert "wechatUploadHint" in src
    assert "在浏览器打开" in src


def test_view_swipe_ignores_horizontal_scrollers():
    motion = _read("motion.js")
    assert "const INTERACTIVE = '" in motion
    assert "pre,table" in motion
    # 底部抽屉整条头部可下拉，不再只认 4px 的 grip
    assert "app-drawer-head" in motion


def test_wechat_tip_has_styles():
    css = _read("app.css")
    assert ".wechat-upload-tip" in css
