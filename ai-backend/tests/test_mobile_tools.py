"""移动端适配的静态护栏：手机上不该只剩「键盘提示」，复制也不该假装成功。

这些是纯文本断言（不起浏览器），真机/模拟器的交互验收在 .run/verify_mobile_ux.py。
"""

import pathlib

FRONT = pathlib.Path(__file__).resolve().parents[1] / "frontend"


def _read(name: str) -> str:
    return (FRONT / name).read_text(encoding="utf-8")


def test_clock_hides_keyboard_hints_on_narrow_screen():
    html = _read("focus-clock.html")
    assert "@media (max-width: 768px)" in html
    # 快捷键提示在窄屏必须被隐藏（手机没有键盘，留着只会让人困惑）
    media_block = html[html.index("@media (max-width: 768px)") :][:800]
    assert ".keys" in media_block and "display: none" in media_block


def test_clock_ships_touch_buttons_for_phones():
    html = _read("focus-clock.html")
    assert 'id="mobileActions"' in html
    assert html.count('data-step="-1"') == 1
    assert html.count('data-step="1"') == 1
    for action in ("toggle", "reset", "home"):
        assert f'data-action="{action}"' in html
    assert "function stepMode(" in html
    assert "function syncMobile(" in html


def test_clock_swipe_left_from_first_mode_goes_home():
    html = _read("focus-clock.html")
    # 用户要求：在第一个模式（世界时间）再向左滑 -> 回主站
    assert "SWIPE_MIN_PX" in html
    assert "stepMode(dx < 0 ? -1 : 1)" in html
    assert "location.href = \"/\"" in html


def test_text_stats_has_honest_clipboard_fallback():
    html = _read("text-stats.html")
    assert "navigator.clipboard.writeText" in html
    # 老路径必须检查返回值，否则 iOS 上会「没复制却提示已复制」
    assert 'document.execCommand("copy") === true' in html
    assert "function legacyCopy(" in html
    assert "function selectSummaryForManualCopy(" in html
    assert "请长按复制" in html
    assert "window.TextAnalyzer = { analyze: analyze, formatDuration: formatDuration, copyStats: copyStats }" in html


def test_text_stats_lifts_toolbar_above_soft_keyboard():
    html = _read("text-stats.html")
    assert "visualViewport" in html
    assert 'setProperty("--kb"' in html
    assert "bottom: var(--kb, 0px)" in html
    # iOS 只有在字号 >= 16px 时才不会自动放大页面
    assert "font-size: 16px" in html
