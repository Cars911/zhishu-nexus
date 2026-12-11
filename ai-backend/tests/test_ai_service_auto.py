"""自动生成的单元测试：ai_service.py

仅做单元测试，不修改任何业务代码。
对 detect_intent 做纯函数断言；对需要联网的函数通过 monkeypatch 配置 + mock requests 实现离线、确定性测试。
"""
import os
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import ai_service
from config import Config


# ---------------- detect_intent（纯函数） ----------------
def test_detect_intent_draw_chinese():
    assert ai_service.detect_intent("帮我画一只猫") == "draw"
    assert ai_service.detect_intent("生成图片") == "draw"


def test_detect_intent_draw_english():
    assert ai_service.detect_intent("draw a cat") == "draw"
    assert ai_service.detect_intent("image of sun") == "draw"


def test_detect_intent_map():
    assert ai_service.detect_intent("怎么走到火车站") == "map"
    assert ai_service.detect_intent("附近有什么餐厅") == "map"
    assert ai_service.detect_intent("明天天气怎么样") == "map"


def test_detect_intent_search():
    assert ai_service.detect_intent("今天最新新闻") == "search"
    assert ai_service.detect_intent("查一下2026年的政策") == "search"
    assert ai_service.detect_intent("搜索量子计算") == "search"


def test_detect_intent_chat_default():
    # 无关键词时归为 chat（注意：实现把“今天/最近/天气”等也当作搜索/地图信号）
    assert ai_service.detect_intent("讲个笑话") == "chat"
    assert ai_service.detect_intent("帮我写一首诗") == "chat"


def test_detect_intent_priority_draw_over_search():
    # 画图关键词优先
    assert ai_service.detect_intent("画一张最新的地图") == "draw"


# ---------------- _deepseek_chat ----------------
class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.encoding = ""

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("http error")

    def json(self):
        return self._payload


def test_deepseek_chat_no_key_returns_error(monkeypatch):
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "")
    monkeypatch.setattr(Config, "DEEPSEEK_ENDPOINT", "https://api.remote.example/v1")
    result = ai_service.deepseek_chat([{"role": "user", "content": "hi"}])
    assert result["reply"].startswith("[错误] 未配置 DEEPSEEK_API_KEY")
    assert result["thought"] == ""


def test_deepseek_chat_openai_format(monkeypatch):
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setattr(Config, "DEEPSEEK_ENDPOINT", "https://api.remote.example/v1")
    payload = {"choices": [{"message": {"content": "  你好世界  "}}]}
    with patch.object(ai_service.requests, "post", return_value=_Resp(payload)):
        result = ai_service.deepseek_chat([{"role": "user", "content": "hi"}])
    assert result["reply"] == "你好世界"
    assert result["thought"] == ""


def test_deepseek_chat_ollama_format(monkeypatch):
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setattr(Config, "DEEPSEEK_ENDPOINT", "https://api.remote.example/v1")
    payload = {"message": {"content": "ollama回复"}}
    with patch.object(ai_service.requests, "post", return_value=_Resp(payload)):
        result = ai_service.deepseek_chat([{"role": "user", "content": "hi"}])
    assert result["reply"] == "ollama回复"


def test_deepseek_chat_deep_thinking_parse(monkeypatch):
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setattr(Config, "DEEPSEEK_ENDPOINT", "https://api.remote.example/v1")
    content = "<think>让我想想</think>最终答案"
    payload = {"choices": [{"message": {"content": content}}]}
    with patch.object(ai_service.requests, "post", return_value=_Resp(payload)):
        result = ai_service.deepseek_chat(
            [{"role": "user", "content": "hi"}], deep_thinking=True
        )
    assert result["thought"] == "让我想想"
    assert result["reply"] == "最终答案"


def test_deepseek_chat_api_error_returns_error_dict(monkeypatch):
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setattr(Config, "DEEPSEEK_ENDPOINT", "https://api.remote.example/v1")

    class _Boom:
        def raise_for_status(self):
            raise RuntimeError("boom")

        def json(self):
            return {}

        encoding = ""

    with patch.object(ai_service.requests, "post", return_value=_Boom()):
        result = ai_service.deepseek_chat([{"role": "user", "content": "hi"}])
    assert result["reply"].startswith("[错误]")


# ---------------- _web_search ----------------
def test_web_search_no_key_returns_empty(monkeypatch):
    monkeypatch.setattr(ai_service, "SEARCH_API_KEY", "")
    assert ai_service.web_search("任意查询") == []


def test_web_search_success(monkeypatch):
    monkeypatch.setattr(ai_service, "SEARCH_API_KEY", "tvly-test")
    monkeypatch.setattr(ai_service, "SEARCH_API_URL", "https://api.tavily.com/search")
    payload = {
        "results": [
            {"title": "A", "url": "https://a.com", "content": "aaa"},
            {"title": "B", "url": "https://b.com", "content": "bbb"},
        ]
    }
    with patch.object(ai_service.requests, "post", return_value=_Resp(payload)):
        results = ai_service.web_search("测试", limit=5)
    assert len(results) == 2
    assert results[0]["title"] == "A"
    assert results[0]["url"] == "https://a.com"


# ---------------- _deepseek_chat_stream ----------------
class _StreamResp:
    def __init__(self, lines):
        self._lines = lines
        self.encoding = ""

    def raise_for_status(self):
        pass

    def iter_lines(self):
        for ln in self._lines:
            yield ln


def test_deepseek_chat_stream_no_key_yields_error(monkeypatch):
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "")
    monkeypatch.setattr(Config, "DEEPSEEK_ENDPOINT", "https://api.remote.example/v1")
    chunks = list(ai_service.deepseek_chat_stream([{"role": "user", "content": "hi"}]))
    assert chunks
    assert chunks[0]["type"] == "error"


def test_deepseek_chat_stream_success(monkeypatch):
    monkeypatch.setattr(Config, "DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setattr(Config, "DEEPSEEK_ENDPOINT", "https://api.remote.example/v1")
    lines = [
        "data: {\"choices\":[{\"delta\":{\"content\":\"你好\"}}]}".encode("utf-8"),
        "data: {\"choices\":[{\"delta\":{\"content\":\"世界\"}}]}".encode("utf-8"),
        b"data: [DONE]",
    ]
    with patch.object(ai_service.requests, "post", return_value=_StreamResp(lines)):
        chunks = list(ai_service.deepseek_chat_stream([{"role": "user", "content": "hi"}]))
    replies = [c for c in chunks if c["type"] == "reply"]
    assert "".join(c["content"] for c in replies) == "你好世界"
