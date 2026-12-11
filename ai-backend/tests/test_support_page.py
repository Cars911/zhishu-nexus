"""募捐页与公开链接字段的静态契约。"""
import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api_gateway import app
from config import Config


def test_support_page_is_served_and_has_hard_declaration():
    client = TestClient(app)
    resp = client.get("/support")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "纯捐赠，不解锁任何功能，所有功能永久免费。" in resp.text
    assert "/support.css" in resp.text
    assert "/support.js" in resp.text
    assert "爱发电" in resp.text
    assert "/support" not in app.openapi()["paths"]


def test_support_trailing_slash_redirects():
    client = TestClient(app, follow_redirects=False)
    resp = client.get("/support/")
    assert resp.status_code == 308
    assert resp.headers["location"].endswith("/support")


def test_support_head_returns_headers_without_body():
    client = TestClient(app)
    resp = client.head("/support")
    assert resp.status_code == 200
    assert resp.content == b""


def test_public_links_returns_configured_afdian_url(monkeypatch):
    monkeypatch.setenv("AFDIAN_URL", "https://afdian.com/a/nexus")
    client = TestClient(app)
    body = client.get("/v1/public-links").json()
    assert body["afdian_url"] == "https://afdian.com/a/nexus"


def test_public_links_drops_non_https_afdian_url(monkeypatch):
    monkeypatch.setenv("AFDIAN_URL", "http://afdian.com/a/nexus")
    client = TestClient(app)
    assert client.get("/v1/public-links").json()["afdian_url"] == ""


def test_afdian_default_is_https():
    assert Config.AFDIAN_URL.startswith("https://")
