"""routers/data.py 单元测试（仅新增测试，不改动业务代码）。

覆盖：
- _resolve_user_id 的 IDOR 防护（非管理员查他人 403 / 管理员可查他人）与 limit 钳制
- /v1/data/conversations、/v1/data/memories、/v1/data/state、/v1/data/sync（依赖覆盖 + mock database）
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.data as data
from dependencies import get_current_user


def _client_as(role="user", username="tester"):
    app = FastAPI()
    app.include_router(data.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": username, "role": role}
    return TestClient(app)


# ---------------------------------------------------------------------------
# _resolve_user_id
# ---------------------------------------------------------------------------
def test_resolve_own_user_id():
    uid, limit = data._resolve_user_id("tester", {"username": "tester", "role": "user"}, 10)
    assert uid == "tester"
    assert limit == 10


def test_resolve_empty_user_id_defaults_to_self():
    uid, limit = data._resolve_user_id("", {"username": "tester", "role": "user"}, 10)
    assert uid == "tester"
    assert limit == 10


def test_resolve_other_user_forbidden_for_non_admin():
    with pytest.raises(Exception):  # HTTPException 403
        data._resolve_user_id("victim", {"username": "tester", "role": "user"}, 10)


def test_resolve_other_user_allowed_for_admin():
    uid, limit = data._resolve_user_id("victim", {"username": "admin", "role": "admin"}, 10)
    assert uid == "victim"
    assert limit == 10


def test_resolve_limit_clamping():
    user = {"username": "tester", "role": "user"}
    # 超过上限 -> 200
    _, lim = data._resolve_user_id("", user, 9999)
    assert lim == data._MAX_LIMIT
    # 小于 1 -> 1
    _, lim = data._resolve_user_id("", user, 0)
    assert lim == 1
    # 非法整数 -> 50
    _, lim = data._resolve_user_id("", user, "abc")
    assert lim == 50
    # 合法中间值不变
    _, lim = data._resolve_user_id("", user, 30)
    assert lim == 30


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------
def test_get_conversations(monkeypatch):
    monkeypatch.setattr(database, "get_conversations", lambda u, lim: [{"id": 1, "role": "user"}])
    c = _client_as()
    r = c.get("/v1/data/conversations?limit=10")
    assert r.status_code == 200
    assert r.json()["conversations"][0]["id"] == 1


def test_get_conversations_other_forbidden(monkeypatch):
    monkeypatch.setattr(database, "get_conversations", lambda u, lim: [])
    c = _client_as(role="user", username="tester")
    r = c.get("/v1/data/conversations?user_id=victim")
    assert r.status_code == 403


def test_get_memories(monkeypatch):
    monkeypatch.setattr(database, "get_memories", lambda u, lim: [{"id": 2, "content": "记住了"}])
    c = _client_as()
    r = c.get("/v1/data/memories")
    assert r.status_code == 200
    assert r.json()["memories"][0]["content"] == "记住了"


def test_get_state(monkeypatch):
    monkeypatch.setattr(database, "get_user_state",
                        lambda u: {"persona": {"name": "李白"}})
    c = _client_as()
    r = c.get("/v1/data/state")
    assert r.status_code == 200
    assert r.json()["state"]["persona"]["name"] == "李白"


def test_sync_mark(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        database, "mark_synced",
        lambda u, ids: captured.update({"u": u, "ids": ids}),
    )
    c = _client_as()
    r = c.post("/v1/data/sync", json=[1, 2, 3])
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert captured["ids"] == [1, 2, 3]
    assert captured["u"] == "tester"
