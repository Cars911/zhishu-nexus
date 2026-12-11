"""手动「记住这段」：/v1/memory/index 与 index_note。

自动写入只覆盖聊天；用户想记一段外部资料（笔记、网页摘录）时需要一条
同步接口，写完立刻能被 /v1/memory/search 检索到。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_current_user
from routers import memory as mem_router
from services import past_memory as pm

UID_A = "NX_AAAAAAAAAAAAAAAA"


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(mem_router.router, include_in_schema=False)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "alice",
        "uid": UID_A,
        "role": "user",
    }
    return TestClient(app)


def test_index_note_writes_document(monkeypatch):
    calls = []
    monkeypatch.setattr(pm, "index_session", lambda uid, sid, text, **kw: calls.append((uid, sid, text)) or {"doc_id": "d1"})
    pm.index_note(UID_A, "  这段资料要记住  ", title="笔记/一")
    assert calls[0][0] == UID_A
    assert calls[0][2] == "这段资料要记住"
    assert calls[0][1].startswith("note-")
    assert len(calls[0][1]) <= 64


def test_chinese_titles_stay_distinguishable(monkeypatch):
    """中文标题净化后全是下划线，得靠短哈希区分，否则库里一堆 note-____。"""
    seen = []
    monkeypatch.setattr(pm, "index_session", lambda uid, sid, text, **kw: seen.append(sid) or {})
    pm.index_note(UID_A, "甲", title="部署笔记")
    pm.index_note(UID_A, "乙", title="面试准备")
    assert seen[0] != seen[1]
    assert seen[0].split("-")[1] != seen[1].split("-")[1] or seen[0].split("-")[2] != seen[1].split("-")[2]


def test_index_note_rejects_blank():
    with pytest.raises(ValueError):
        pm.index_note("", "正文")
    with pytest.raises(ValueError):
        pm.index_note(UID_A, "   ")


def test_endpoint_indexes_note(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        pm,
        "index_note",
        lambda uid, text, title="": seen.update(uid=uid, text=text, title=title) or {"doc_id": "doc-9", "chunks": 2},
    )
    resp = client.post("/v1/memory/index", json={"text": "服务器在 8000 端口", "title": "部署"})
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"ok": True, "uid": UID_A, "doc_id": "doc-9", "chunks": 2}
    assert seen == {"uid": UID_A, "text": "服务器在 8000 端口", "title": "部署"}


def test_endpoint_rejects_short_text(client):
    assert client.post("/v1/memory/index", json={"text": "x"}).status_code == 422


def test_endpoint_maps_value_error_to_400(client, monkeypatch):
    def boom(*_a, **_k):
        raise ValueError("内容为空")

    monkeypatch.setattr(pm, "index_note", boom)
    resp = client.post("/v1/memory/index", json={"text": "有内容"})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "内容为空"


def test_endpoint_maps_backend_failure_to_503(client, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("chroma down")

    monkeypatch.setattr(pm, "index_note", boom)
    resp = client.post("/v1/memory/index", json={"text": "有内容"})
    assert resp.status_code == 503
    assert "历史记忆暂不可用" in resp.json()["detail"]
