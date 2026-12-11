"""极客百宝箱里的「本地小工具」入口：两张卡片必须在、链接正确、页面能取到。"""
import pathlib
import re

import pytest
from fastapi.testclient import TestClient

import api_gateway

FRONTEND = pathlib.Path(__file__).resolve().parents[1] / "frontend"
INDEX = FRONTEND / "index.html"
CSS = FRONTEND / "app.css"


def _geek_block() -> str:
    html = INDEX.read_text(encoding="utf-8")
    start = html.index('id="view-geek"')
    end = html.index('id="view-', start + 10) if 'id="view-' in html[start + 10:] else len(html)
    return html[start:end]


@pytest.mark.parametrize(
    "href, marker",
    [("text-stats.html", "文本统计"), ("focus-clock.html", "专注时钟")],
)
def test_tool_card_points_to_page(href, marker):
    block = _geek_block()
    pattern = r'<a class="geek-tool-card" href="%s"[^>]*target="_blank"[^>]*>' % re.escape(href)
    assert re.search(pattern, block), f"百宝箱里没有指向 {href} 的卡片"
    assert re.search(r'rel="noopener"', block)
    assert marker in block


def test_tool_pages_exist_and_are_not_stubs():
    for name in ("text-stats.html", "focus-clock.html"):
        path = FRONTEND / name
        assert path.is_file(), f"{name} 不存在"
        assert path.stat().st_size > 8000, f"{name} 太小，像是空壳"


def test_tool_pages_are_served_by_the_app():
    client = TestClient(api_gateway.app)
    for name in ("text-stats.html", "focus-clock.html"):
        resp = client.get(f"/{name}")
        assert resp.status_code == 200, f"{name} 返回 {resp.status_code}"
        assert "<!doctype html" in resp.text[:200].lower()


def test_cards_use_shared_style_not_inline():
    css = CSS.read_text(encoding="utf-8")
    assert ".geek-tool-card" in css and ".geek-tools-grid" in css
    block = _geek_block()
    assert "geek-tool-card" in block and "style=" not in block.split("geek-tools-grid", 1)[1][:2000]
