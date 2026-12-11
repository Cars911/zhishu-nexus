"""手势控制模块的静态护栏。

真正的判定逻辑在 ``ai-backend/frontend/tests/gesture.test.mjs``（node --test，模拟坐标），
这里只守住「不该退化的约束」：纯前端、不碰后端、必须释放摄像头、必须有冷却和防抖。
"""

from __future__ import annotations

import pathlib
import re

import pytest

FRONTEND = pathlib.Path(__file__).resolve().parents[1] / "frontend"
JS = FRONTEND / "gesture.js"
DEMO = FRONTEND / "gesture-demo.html"


@pytest.fixture(scope="module")
def js_source() -> str:
    assert JS.is_file(), "gesture.js 必须存在"
    return JS.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def demo_source() -> str:
    assert DEMO.is_file(), "gesture-demo.html 必须存在"
    return DEMO.read_text(encoding="utf-8")


def test_frontend_only_no_backend_calls(js_source: str) -> None:
    """手势模块是纯前端，不该有任何后端往返。"""
    for pattern in ("fetch(", "XMLHttpRequest", "/v1/", "WebSocket"):
        assert pattern not in js_source, f"手势模块不该出现 {pattern}"


def test_camera_requested_in_start_and_released_in_stop(js_source: str) -> None:
    assert "navigator.mediaDevices.getUserMedia" in js_source
    assert "getTracks().forEach" in js_source and "track.stop()" in js_source
    stop_body = js_source.split("GestureController.prototype.stop", 1)[1]
    assert "hands.close()" in stop_body
    assert "video.srcObject = null" in stop_body


def test_detector_keeps_thresholds_debounce_and_cooldown(js_source: str) -> None:
    assert "minRatio: 1 / 3" in js_source
    assert "maxMs: 500" in js_source
    assert "cooldownMs: 2000" in js_source
    assert "lastTriggerAt" in js_source


def test_uses_raf_not_setinterval(js_source: str) -> None:
    assert "requestAnimationFrame" in js_source
    assert "setInterval" not in js_source


def test_mediapipe_lazy_loaded_from_cdn_with_failure_path(js_source: str) -> None:
    assert "cdn.jsdelivr.net/npm/@mediapipe/hands" in js_source
    assert "手势模型加载失败" in js_source


def test_mirrored_coordinates_for_detection_and_drawing(js_source: str) -> None:
    assert "1 - palm.x" in js_source
    assert "ctx.scale(-1, 1)" in js_source


def test_demo_has_explicit_start_and_stop_buttons(demo_source: str) -> None:
    assert 'id="startBtn"' in demo_source and 'id="stopBtn"' in demo_source
    # 摄像头只能在点击回调里申请，页面加载阶段不许调 start()
    before_first_click = demo_source.split("addEventListener('click'", 1)[0]
    assert "controller.start()" not in before_first_click


def test_demo_loads_gesture_js_and_has_no_emoji(demo_source: str) -> None:
    assert '<script src="/gesture.js"></script>' in demo_source
    emojis = "⚙🔑🛡👤🤖🎨📷🧰🗑🚪📎🎤👉👈🎯"
    hit = [ch for ch in emojis if ch in demo_source]
    assert not hit, f"演示页不要用 Emoji：{hit}"


def test_settings_page_links_to_gesture_demo() -> None:
    html = (FRONTEND / "settings.html").read_text(encoding="utf-8")
    assert 'href="/gesture-demo.html"' in html
    assert 'id="gestureToggle"' in html
    snippet = html.split('id="gestureToggle"', 1)[0][-160:]
    assert "disabled" not in snippet, "开关不该还是 disabled 占位"
