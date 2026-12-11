"""记忆接口的身份隔离：谁登录就只看得见谁的记忆。

结构上 uid 只从 token 来（`Depends(get_current_user)`），请求体里的 uid 一律忽略。
这条约束以前没有端到端用例，一旦有人在路由里顺手加上 `req.uid or current_uid`，
别人的画像就会串号。本文件把它钉死。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.memory as memory_router
from dependencies import get_current_user
from services import past_memory as past_svc

UID_A = "NX_AAAAAAAAAAAAAAAA"
UID_B = "NX_BBBBBBBBBBBBBBBB"


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "memory.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(database, "_WAL_READY_PATH", None)
    monkeypatch.setenv("USER_MEMORY_ENABLED", "1")
    yield database
    monkeypatch.delenv("USER_MEMORY_ENABLED", raising=False)


def _client(user: dict | None) -> TestClient:
    app = FastAPI()
    app.include_router(memory_router.router)
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: dict(user)
    return TestClient(app)


def test_other_user_cannot_read_my_memories(isolated_db):
    alice = _client({"uid": UID_A, "username": "alice"})
    bob = _client({"uid": UID_B, "username": "bob"})

    added = alice.post(
        "/v1/memory",
        json={"category": "profile", "content": "用户就读：长葛二高", "importance": 0.8},
    )
    assert added.status_code == 200, added.text

    mine = alice.get("/v1/memory").json()
    assert mine["count"] == 1
    assert any("长葛二高" in item["content"] for item in mine["items"])

    theirs = bob.get("/v1/memory").json()
    assert theirs["count"] == 0, "bob 读到了 alice 的记忆"
    assert theirs["uid"] == UID_B


def test_body_uid_cannot_impersonate(isolated_db):
    alice = _client({"uid": UID_A, "username": "alice"})
    alice.post("/v1/memory", json={"category": "profile", "content": "用户称呼：小明"})

    bob = _client({"uid": UID_B, "username": "bob"})
    # 请求体里塞别人的 uid：必须被忽略（Pydantic 忽略多余字段），仍是 bob 自己
    resp = bob.post(
        "/v1/memory",
        json={"category": "profile", "content": "用户喜欢的歌：《晴天》", "uid": UID_A},
    )
    assert resp.status_code == 200

    # 两条记忆各归各的：bob 那条没有写进 alice 名下
    alice_items = alice.get("/v1/memory").json()
    bob_items = bob.get("/v1/memory").json()
    assert alice_items["count"] == 1 and bob_items["count"] == 1
    assert bob_items["uid"] == UID_B
    assert all("晴天" not in item["content"] for item in alice_items["items"])
    assert any("晴天" in item["content"] for item in bob_items["items"])


def test_token_without_uid_is_refused(isolated_db):
    anon = _client({"username": "legacy"})
    resp = anon.get("/v1/memory")
    assert resp.status_code == 403, "没有 uid 的历史 token 不能退化成按用户名共享记忆"


def test_search_uses_current_uid_as_owner(isolated_db, monkeypatch):
    seen: list[str] = []

    def fake_search(question, uid=None, top_k=4, **kwargs):
        seen.append(uid)
        return []

    monkeypatch.setattr(past_svc, "search_past_memory", fake_search)
    alice = _client({"uid": UID_A, "username": "alice"})
    resp = alice.post("/v1/memory/search", json={"query": "容灾 闸门"})
    assert resp.status_code == 200
    assert seen == [UID_A]
