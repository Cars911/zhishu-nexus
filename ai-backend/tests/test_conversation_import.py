"""对话分享链接导入：SSRF、超时、解析、降级与用户隔离回归。"""
from __future__ import annotations

import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
from dependencies import get_current_user
from routers import conversation_import as import_router
from services import conversation_import as ci


SAMPLE_HTML = """
<!doctype html>
<html>
<head><title>关于星空的讨论 - Kimi</title></head>
<body>
  <nav>首页 登录 注册</nav>
  <div class="advert">广告位：点击下载 App</div>
  <main>
    <div class="conversation">
      <div class="message user"><div class="bubble">你好，请帮我解释一下恒星光谱的红移。</div></div>
      <div class="message assistant"><div class="bubble">当然。红移是指光谱线向长波方向移动……</div></div>
      <div class="message user"><div class="bubble">那和宇宙膨胀有什么关系？</div></div>
      <div class="message assistant"><div class="bubble">星系越远，退行速度越大，红移也越大。</div></div>
    </div>
  </main>
  <footer>版权所有 京ICP备123号</footer>
</body>
</html>
"""


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "import.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    app = FastAPI()
    app.include_router(import_router.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "alice", "uid": "u-alice", "role": "user",
    }
    return TestClient(app)


# ---------------------------------------------------------------------------
# SSRF：字面 IP、内网/非白名单域名、协议、端口、用户信息
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("url", [
    "https://127.0.0.1/share/abc",
    "https://127.0.0.1:443/share/abc",
    "https://[::1]/share/abc",
    "https://localhost/share/abc",
    "https://chat.deepseek.com.evil.example/share/abc",
    "https://evil.example/share/abc",
    "http://chat.deepseek.com/share/abc",
    "https://user:pass@chat.deepseek.com/share/abc",
    "https://chat.deepseek.com:8443/share/abc",
    "file:///etc/passwd",
])
def test_validate_share_url_blocks_ssrf_and_non_whitelist(url):
    with pytest.raises(ci.ShareImportError):
        ci.validate_share_url(url)


def test_127_0_0_1_is_rejected_by_api(client):
    r = client.post("/v1/context/import/link", json={"url": "https://127.0.0.1/share/abc"})
    assert r.status_code == 400
    assert r.json()["code"] == 400
    assert "拒绝访问" in r.json()["msg"]


def test_redirect_to_private_ip_is_blocked(monkeypatch):
    monkeypatch.setattr(ci, "_assert_public_dns", lambda host: None)
    transport = httpx.MockTransport(lambda request: httpx.Response(
        302,
        headers={"location": "https://127.0.0.1/secret"},
    ))
    with httpx.Client(transport=transport, timeout=5.0) as http_client:
        with pytest.raises(ci.UnsafeTarget):
            ci.fetch_html("https://chat.deepseek.com/share/abc", client=http_client)


def test_whitelist_host_resolving_to_private_ip_is_blocked(monkeypatch):
    """域名白名单挡不住 DNS 污染：解析到内网也必须拒绝。"""
    monkeypatch.setattr(
        ci.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(ci.UnsafeTarget):
        ci.validate_share_url("https://chat.deepseek.com/share/abc")


def test_current_kimi_share_domains_are_allowlisted(monkeypatch):
    """真实分享链接已使用 www.kimi.com/share，旧 moonshot.cn 链接仍需兼容。"""
    monkeypatch.setattr(ci, "_assert_public_dns", lambda host: None)
    for url in (
        "https://kimi.moonshot.cn/share/abc",
        "https://kimi.com/share/abc",
        "https://www.kimi.com/share/abc",
    ):
        target = ci.validate_share_url(url)
        assert target.host in ci.ALLOWED_HOSTS


# ---------------------------------------------------------------------------
# 超时：默认 httpx 客户端必须带 timeout=5.0，且 ReadTimeout 映射为明确异常
# ---------------------------------------------------------------------------
def test_httpx_client_uses_five_second_timeout(monkeypatch):
    captured: dict = {}

    class TimeoutClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def stream(self, *_args, **_kwargs):
            raise httpx.ReadTimeout("upstream timeout")

        def close(self):
            captured["closed"] = True

    monkeypatch.setattr(ci.httpx, "Client", TimeoutClient)
    monkeypatch.setattr(ci, "_assert_public_dns", lambda host: None)

    with pytest.raises(ci.FetchTimeout):
        ci.fetch_html("https://chat.deepseek.com/share/abc")

    assert captured["timeout"] == 5.0
    assert captured["follow_redirects"] is False
    assert captured["trust_env"] is False
    assert captured["closed"] is True


def test_read_timeout_from_mock_transport_is_mapped(monkeypatch):
    monkeypatch.setattr(ci, "_assert_public_dns", lambda host: None)

    def handler(_request):
        raise httpx.ReadTimeout("simulated timeout")

    with httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0) as http_client:
        with pytest.raises(ci.FetchTimeout):
            ci.fetch_html("https://chat.deepseek.com/share/abc", client=http_client)


# ---------------------------------------------------------------------------
# 解析成功：正文进入 content，广告/导航/页脚被剔除
# ---------------------------------------------------------------------------
def test_parse_share_html_extracts_conversation_only():
    parsed = ci.parse_share_html(SAMPLE_HTML)
    assert parsed.title == "关于星空的讨论"
    assert parsed.message_count == 4
    assert "用户：你好，请帮我解释一下恒星光谱的红移。" in parsed.content
    assert "助手：当然。红移是指光谱线向长波方向移动……" in parsed.content
    assert "那和宇宙膨胀有什么关系？" in parsed.content
    assert "广告位" not in parsed.content
    assert "首页" not in parsed.content
    assert "版权所有" not in parsed.content


# ---------------------------------------------------------------------------
# DeepSeek：前端壳页面只放 og:description，优先走平台自己的 JSON 分享接口
# ---------------------------------------------------------------------------
def test_deepseek_share_api_parses_requests_and_responses(monkeypatch):
    monkeypatch.setattr(ci, "_assert_public_dns", lambda host: None)
    payload = {
        "code": 0,
        "data": {
            "biz_code": 0,
            "biz_data": {
                "title": "Shared Conversation",
                "messages": [
                    {
                        "role": "USER",
                        "fragments": [
                            {"type": "REQUEST", "content": "许昌今天天气怎么样？"},
                            {"type": "FILE", "content": "无关附件内容"},
                        ],
                    },
                    {
                        "role": "ASSISTANT",
                        "fragments": [
                            {"type": "THINK", "content": "先想想天气工具怎么调。"},
                            {"type": "RESPONSE", "content": "今天许昌晴，适合出门。白天气温大约 12 到 18 度，早晚偏凉，建议带一件外套。"},
                            {"type": "TIP", "content": "仅供参考"},
                            {"type": "TOOL_SEARCH", "content": "搜索结果"},
                        ],
                    },
                ],
            },
        },
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=payload))
    with httpx.Client(transport=transport, timeout=5.0) as http_client:
        parsed = ci.fetch_and_parse(
            "https://chat.deepseek.com/share/abcdef123456", client=http_client
        )
    assert parsed.title == "导入的对话"
    assert parsed.message_count == 2
    assert "用户：许昌今天天气怎么样？" in parsed.content
    assert "助手：今天许昌晴，适合出门。白天气温大约 12 到 18 度，早晚偏凉，建议带一件外套。" in parsed.content
    assert "先想想" not in parsed.content
    assert "无关附件" not in parsed.content
    assert "TOOL_SEARCH" not in parsed.content
    assert parsed.source_host == "chat.deepseek.com"


def test_deepseek_api_failure_falls_back_to_html(monkeypatch):
    monkeypatch.setattr(ci, "_assert_public_dns", lambda host: None)

    def handler(request):
        if request.url.path == "/api/v0/share/content":
            return httpx.Response(403, text="blocked")
        return httpx.Response(200, text=SAMPLE_HTML, headers={"content-type": "text/html"})

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, timeout=5.0) as http_client:
        parsed = ci.fetch_and_parse(
            "https://chat.deepseek.com/share/abcdef123456", client=http_client
        )
    assert parsed.title == "关于星空的讨论"
    assert parsed.message_count == 4


def test_dynamic_empty_page_falls_back_to_antibot_message():
    with pytest.raises(ci.EmptyConversation):
        ci.parse_share_html("<html><body><div id='app'></div><script>window.__DATA__={}</script></body></html>")
    with pytest.raises(ci.EmptyConversation):
        ci.parse_share_html("<main><div>请稍候，正在加载页面……</div></main>")


def test_403_and_503_are_antibot(monkeypatch):
    monkeypatch.setattr(ci, "_assert_public_dns", lambda host: None)
    for status in (403, 503):
        transport = httpx.MockTransport(lambda request, status=status: httpx.Response(status, text="blocked"))
        with httpx.Client(transport=transport, timeout=5.0) as http_client:
            with pytest.raises(ci.AntiBotProtection):
                ci.fetch_html("https://chat.deepseek.com/share/abc", client=http_client)


def test_api_returns_exact_fallback_json(monkeypatch, client):
    def blocked(_url):
        raise ci.AntiBotProtection()

    monkeypatch.setattr(ci, "fetch_and_parse", blocked)
    r = client.post("/v1/context/import/link", json={"url": "https://chat.deepseek.com/share/abc"})
    assert r.status_code == 403
    assert r.json() == {
        "code": 403,
        "msg": "该平台的分享链接受反爬保护，请直接下载对话文件后上传。",
    }


# ---------------------------------------------------------------------------
# 入库：抓取结果清洗后绑定当前用户
# ---------------------------------------------------------------------------
def test_parsed_link_is_persisted_and_bound_to_current_user(monkeypatch, client):
    parsed = ci.ParsedConversation(
        title="星空讨论",
        content="用户：红移是什么？\n助手：光谱线向长波方向移动。",
        message_count=2,
        source_url="https://chat.deepseek.com/share/abc",
        source_host="chat.deepseek.com",
    )
    monkeypatch.setattr(ci, "fetch_and_parse", lambda _url: parsed)

    r = client.post("/v1/context/import/link", json={"url": parsed.source_url})
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["data"]["message_count"] == 2

    row = database.get_latest_imported_context("alice")
    assert row is not None
    assert row["user_id"] == "alice"
    assert row["source_host"] == "chat.deepseek.com"
    assert row["content"] == parsed.content
    # 同一份内容不能被别的用户读到（即便知道 URL 也不行）
    assert database.get_latest_imported_context("bob") is None

    # 聊天链路同时拿 uid 与 username：导入记录按 username 存，也必须在 uid 用户下注入。
    from routers import chat as chat_router
    assert chat_router._context_enabled("u-alice", "alice") is True
    blocks = chat_router._collect_context("继续聊", "u-alice", "alice")
    assert any("【导入的对话上下文" in block for block in blocks)
    assert not chat_router._collect_context("继续聊", "u-bob", "bob")


def test_uploaded_file_is_persisted_and_bound_to_current_user(client):
    r = client.post(
        "/v1/context/import/file",
        files={"file": ("对话.txt", "用户：你好\n助手：你好，有什么可以帮你？\n".encode("utf-8"), "text/plain")},
    )
    assert r.status_code == 200
    assert r.json()["code"] == 0
    row = database.get_latest_imported_context("alice")
    assert row is not None
    assert row["source_host"] == "file"
    assert "用户：你好" in row["content"]
