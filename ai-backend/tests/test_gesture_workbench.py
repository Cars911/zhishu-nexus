"""工作台手势翻页的静态护栏：不改运行时，只锁结构与关键约束。"""
import pathlib
import re

FRONT = pathlib.Path(__file__).resolve().parents[1] / "frontend"


def read(name):
    return (FRONT / name).read_text(encoding="utf-8")


def test_bridge_script_is_loaded_before_app():
    html = read("index.html")
    bridge = html.index("gesture-bridge.js")
    app = html.index("app.js?v=")
    assert bridge < app, "gesture-bridge.js 必须在 app.js 之前加载（app.js 在 enterApp 里就要挂载它）"


def test_bridge_only_starts_camera_on_user_click():
    js = read("gesture-bridge.js")
    # 挂载不得触碰摄像头：start() 只能由点击回调触发
    mount_body = js[js.index("function mount()"):js.index("function unmount()")]
    assert "getUserMedia" not in mount_body
    assert "new lib.GestureController" in js
    assert "chip.addEventListener('click'" in js


def test_bridge_releases_camera_on_stop():
    js = read("gesture-bridge.js")
    stop_body = js[js.index("function stop()"):js.index("async function start()")]
    assert "controller.stop()" in stop_body
    assert "STATE.controller = null" in stop_body
    # 页面隐藏时必须释放，避免后台偷拍
    assert "visibilitychange" in js and "document.hidden" in js


def test_bridge_dispatches_swipe_event():
    js = read("gesture-bridge.js")
    assert "nexus:gesture-swipe" in js
    assert "document.dispatchEvent(new CustomEvent('nexus:gesture-swipe'" in js


def test_app_switches_mode_on_swipe_only_in_workbench():
    js = read("app.js")
    assert "function handleGestureSwipe" in js
    assert "view.classList.contains('active')" in js
    assert "nexus:gesture-swipe" in js
    assert "activateMode(order[next])" in js


def test_workbench_mount_respects_prefs():
    js = read("app.js")
    body = js[js.index("function setupGestureWorkbench()"):js.index("// ===== 宣传门户首屏输入直通")]
    assert "NexusPrefs" in body and "prefs.gesture" in body
    assert "NexusGestureBridge.mount()" in body


def test_css_has_fab_and_panel_rules():
    css = read("app.css")
    for selector in (".gesture-fab", ".gesture-fab-panel", ".gesture-fab-canvas", ".gesture-fab-note[data-tone=\"error\"]"):
        assert selector in css, selector
    assert "prefers-reduced-motion" in css


def test_no_emoji_in_bridge():
    js = read("gesture-bridge.js")
    assert not re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", js)
