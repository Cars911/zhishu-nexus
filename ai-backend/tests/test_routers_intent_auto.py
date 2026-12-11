"""routers/intent.py 单元测试（仅新增测试，不改动业务代码）。

覆盖 /v1/intent 的意图识别与中文名称映射（draw/map/search/chat/未知）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI
from fastapi.testclient import TestClient

import routers.intent as intent


def _client():
    app = FastAPI()
    app.include_router(intent.router)
    return TestClient(app)


def test_intent_draw():
    c = _client()
    r = c.post("/v1/intent", json={"message": "画一只可爱的猫"})
    body = r.json()
    assert body["intent"] == "draw"
    assert body["intent_name"] == "画图生成"
    assert "画图生成" in body["message"]


def test_intent_map():
    c = _client()
    r = c.post("/v1/intent", json={"message": "查一下去北京的路线"})
    body = r.json()
    assert body["intent"] == "map"
    assert body["intent_name"] == "地图导航"


def test_intent_search():
    c = _client()
    r = c.post("/v1/intent", json={"message": "搜索最新新闻"})
    body = r.json()
    assert body["intent"] == "search"
    assert body["intent_name"] == "联网搜索"


def test_intent_chat():
    c = _client()
    r = c.post("/v1/intent", json={"message": "讲个笑话"})
    body = r.json()
    assert body["intent"] == "chat"
    assert body["intent_name"] == "聊天对话"


def test_intent_unknown_mapping(monkeypatch):
    monkeypatch.setattr(intent, "detect_intent", lambda m: "weird_type")
    c = _client()
    r = c.post("/v1/intent", json={"message": "任意内容"})
    body = r.json()
    assert body["intent"] == "weird_type"
    assert body["intent_name"] == "未知"
    assert "未知" in body["message"]
