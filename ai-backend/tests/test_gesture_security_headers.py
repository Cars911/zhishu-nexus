"""手势相关页面的安全头：只给「需要摄像头的那几页」放开，CSP 允许 MediaPipe 的 wasm 与 CDN。

这两条是「能跑起来」的前提：
- Permissions-Policy 全站 camera=() 时，getUserMedia 直接被浏览器拒绝；
- CSP 缺 'wasm-unsafe-eval' 或 connect-src 缺 cdn.jsdelivr.net 时，
  MediaPipe 的 wasm / 模型文件加载失败（表现为 preloadedPackages 相关报错）。
"""

import pytest
from fastapi.testclient import TestClient

from api_gateway import app
from services.security_headers import CAMERA_PATHS, _permissions_policy

client = TestClient(app)


def test_gesture_demo_allows_camera_only_for_itself():
    demo = client.get("/gesture-demo.html")
    assert demo.status_code == 200
    policy = demo.headers["permissions-policy"]
    assert "camera=(self)" in policy
    # 其它能力仍然全禁
    assert "geolocation=()" in policy
    assert "microphone=()" in policy


@pytest.mark.parametrize("path", ["/settings", "/gesture.js", "/text-stats.html", "/focus-clock.html"])
def test_other_pages_still_forbid_camera(path):
    """摄像头只给手势相关页面；设置页 / 静态脚本 / 小工具一律禁用。"""
    resp = client.get(path)
    assert resp.status_code == 200
    assert "camera=()" in resp.headers["permissions-policy"]


def test_workbench_allows_camera_for_gesture():
    """工作台要跑手势翻页，所以入口页也放开到 camera=(self)（同源才能用）。"""
    resp = client.get("/")
    assert resp.status_code == 200
    assert "camera=(self)" in resp.headers["permissions-policy"]


def test_app_prefix_workbench_allows_camera_for_gesture():
    """`/app/` 是同一份 SPA 的落地页入口，手势不能因为换了前缀就被 CSP 拒掉。"""
    for path in ("/app/", "/app/index.html"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert "camera=(self)" in resp.headers["permissions-policy"], path


def test_csp_allows_wasm_and_mediapipe_cdn():
    csp = client.get("/gesture-demo.html").headers["content-security-policy"]
    assert "'wasm-unsafe-eval'" in csp, "Chrome 97+ 实例化 WebAssembly 必须显式声明"
    assert "https://cdn.jsdelivr.net" in csp.split("connect-src", 1)[1]


def test_csp_allows_local_admin_console_iframe():
    """本机游戏中心 iframe（:5174）不能被 default-src 'self' 误伤。"""
    csp = client.get("/").headers["content-security-policy"]
    frame_src = csp.split("frame-src", 1)[1].split(";", 1)[0]
    assert "http://localhost:5174" in frame_src
    assert "http://127.0.0.1:5174" in frame_src
    # 只放开本机回环，公网页面依然不能被任意站点嵌套
    assert "frame-ancestors 'none'" in csp
    connect_src = csp.split("connect-src", 1)[1].split(";", 1)[0]
    assert "http://localhost:5174" in connect_src


def test_permissions_policy_helper_is_driven_by_camera_paths():
    assert "/gesture-demo.html" in CAMERA_PATHS
    assert "/" in CAMERA_PATHS
    assert "/app/" in CAMERA_PATHS
    assert "camera=(self)" in _permissions_policy("/gesture-demo.html")
    assert "camera=(self)" in _permissions_policy("/")
    assert "camera=(self)" in _permissions_policy("/app/")
    assert "camera=()" in _permissions_policy("/settings")
    # 不认识的路径一律按全站默认（禁用）
    assert "camera=()" in _permissions_policy("/not-a-page")
