"""隐私数据导出：只导出当前账号、必须登录、不进入 OpenAPI 契约。"""
from fastapi.testclient import TestClient

import routers.data as data_router
from api_gateway import app
from dependencies import get_current_user

client = TestClient(app)


def _login(username="alice", uid="NX_ALICE"):
    app.dependency_overrides[get_current_user] = lambda: {"username": username, "uid": uid}


def teardown_function():
    app.dependency_overrides.clear()


def test_export_requires_login():
    resp = client.get("/v1/data/export")
    assert resp.status_code == 401


def test_export_returns_own_data_and_attachment(monkeypatch):
    calls = {}

    def fake_conversations(user_id, limit=50):
        calls["conversations"] = (user_id, limit)
        return [{"id": 1, "role": "user", "content": "你好"}]

    def fake_memories(user_id, limit=100):
        calls["memories"] = (user_id, limit)
        return [{"id": 2, "content": "喜欢蓝色"}]

    def fake_state(user_id):
        calls["state"] = user_id
        return {"persona": "测试人设"}

    monkeypatch.setattr(data_router.database, "get_conversations", fake_conversations)
    monkeypatch.setattr(data_router.database, "get_memories", fake_memories)
    monkeypatch.setattr(data_router.database, "get_user_state", fake_state)

    _login()
    resp = client.get("/v1/data/export")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["user"] == {"username": "alice", "uid": "NX_ALICE"}
    assert body["conversations"] == [{"id": 1, "role": "user", "content": "你好"}]
    assert body["memories"] == [{"id": 2, "content": "喜欢蓝色"}]
    assert body["state"] == {"persona": "测试人设"}
    assert calls == {"conversations": ("alice", 2000), "memories": ("alice", 2000), "state": "alice"}
    assert resp.headers["content-disposition"].startswith("attachment; filename=\"zhishu-data-")
    assert resp.headers["cache-control"] == "no-store"


def test_export_is_hidden_from_openapi():
    assert "/v1/data/export" not in app.openapi()["paths"]
