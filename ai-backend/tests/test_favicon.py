"""站点图标：必须是用户给的那张图，而且三个入口页都要引用它。

这里断言的是「文件本身」+「HTTP 头」+「HTML 引用」三件事 —— 少任何一环，
浏览器就会退回默认图标或拿到缓存里的旧图。
"""
from __future__ import annotations

import pathlib

import pytest
from fastapi.testclient import TestClient
from PIL import Image

FRONTEND = pathlib.Path(__file__).resolve().parents[1] / "frontend"


def test_favicon_files_exist():
    for name in ("favicon.ico", "favicon-32x32.png", "apple-touch-icon.png"):
        path = FRONTEND / name
        assert path.is_file(), f"缺少 {name}"
        assert path.stat().st_size > 1000, f"{name} 太小，可能不是真图"


def test_favicon_ico_has_multiple_sizes():
    # 只放一张 256 的图，Windows 任务栏（16px）会糊成一片；多尺寸才清晰
    with Image.open(FRONTEND / "favicon.ico") as img:
        sizes = sorted(img.ico.sizes())
    assert (16, 16) in sizes
    assert (32, 32) in sizes
    assert (256, 256) in sizes


def test_apple_touch_icon_is_180_square_without_alpha():
    # iOS 会把透明区域填黑，所以导出的 apple-touch-icon 必须是白底 RGB
    with Image.open(FRONTEND / "apple-touch-icon.png") as img:
        assert img.size == (180, 180)
        assert img.mode in ("RGB", "P")


def test_favicon_32_is_square_png():
    with Image.open(FRONTEND / "favicon-32x32.png") as img:
        assert img.size == (32, 32)


@pytest.fixture(scope="module")
def client():
    import api_gateway

    with TestClient(api_gateway.app) as c:
        yield c


def test_favicon_is_served_as_icon(client):
    resp = client.get("/favicon.ico")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/")
    assert len(resp.content) > 1000
    # 图标也要能缓存，否则每次进页面都重新下载（见 services/static_cache.py）
    assert "max-age" in resp.headers.get("cache-control", "")


def test_png_icons_are_served(client):
    for path in ("/favicon-32x32.png", "/apple-touch-icon.png"):
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert resp.headers["content-type"].startswith("image/"), path


@pytest.mark.parametrize("page", ["index.html", "landing/index.html", "campus-forum/index.html"])
def test_pages_link_to_new_icon(page):
    html = (FRONTEND / page).read_text(encoding="utf-8")
    assert "/favicon.ico" in html, f"{page} 没引用 favicon.ico"
    assert "/apple-touch-icon.png" in html, f"{page} 没引用 apple-touch-icon"
    assert 'href="/favicon.svg"' not in html, f"{page} 还留着旧的 svg 图标"
