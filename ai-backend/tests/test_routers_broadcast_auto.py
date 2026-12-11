"""routers/broadcast.py 单元测试（仅新增测试，不改动业务代码）。

覆盖：
- 内部连接注册/注销与每用户最多 5 路队列（最早被踢）
- 广播推送（定向/全体/无人订阅/队列满丢弃）
- 管理员广播端点（非管理员 403 / 空内容 400 / 过长 400 / 成功 + 实时投递）
- SSE 订阅端点（缺令牌 401 / 格式错 401 / 无效令牌 401 / 用户不存在 401 / 成功）
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.broadcast as bc
from dependencies import get_current_user


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path, monkeypatch):
    db = tmp_path / "test_broadcast.sqlite"
    monkeypatch.setattr(database, "DB_PATH", db)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    bc._broadcast_streams.clear()
    yield
    bc._broadcast_streams.clear()


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# 注册 / 注销
# ---------------------------------------------------------------------------
def test_register_returns_token_and_queue():
    token, q = _run(bc._broadcast_register("u1"))
    assert isinstance(token, str) and len(token) == 32
    assert isinstance(q, asyncio.Queue)
    assert token in bc._broadcast_streams["u1"]


def test_register_evicts_oldest_beyond_limit():
    tokens = [_run(bc._broadcast_register("u2"))[0] for _ in range(bc._MAX_CONNECTIONS_PER_USER + 1)]
    # 只保留上限数量
    assert len(bc._broadcast_streams["u2"]) == bc._MAX_CONNECTIONS_PER_USER
    # 最早的被踢出
    assert tokens[0] not in bc._broadcast_streams["u2"]


def test_unregister_removes_connection():
    token, _ = _run(bc._broadcast_register("u3"))
    _run(bc._broadcast_unregister("u3", token))
    assert "u3" not in bc._broadcast_streams


# ---------------------------------------------------------------------------
# 推送
# ---------------------------------------------------------------------------
def test_push_to_target_delivers():
    _, q = _run(bc._broadcast_register("tu"))
    delivered = _run(bc._broadcast_push("tu", "hi", "info", "admin", 1))
    assert delivered == 1
    item = q.get_nowait()
    assert item["message"] == "hi"
    assert item["id"] == 1


def test_push_all_delivers_to_all_users():
    _, q1 = _run(bc._broadcast_register("a1"))
    _, q2 = _run(bc._broadcast_register("a2"))
    delivered = _run(bc._broadcast_push("all", "all-msg", "warning", "admin", 2))
    assert delivered == 2
    assert q1.get_nowait()["message"] == "all-msg"
    assert q2.get_nowait()["message"] == "all-msg"


def test_push_to_offline_target_delivers_zero():
    # 目标无人订阅
    delivered = _run(bc._broadcast_push("nobody", "x", "info", "admin", 3))
    assert delivered == 0


def test_push_queue_full_drops():
    token, q = _run(bc._broadcast_register("full"))
    # 填满队列
    for i in range(q.maxsize):
        q.put_nowait({"message": "old", "id": i})
    delivered = _run(bc._broadcast_push("full", "new", "info", "admin", 999))
    # 队列已满，新消息被丢弃
    assert delivered == 0


# ---------------------------------------------------------------------------
# 管理员广播端点
# ---------------------------------------------------------------------------
def _client_as(role="admin", username="admin"):
    app = FastAPI()
    app.include_router(bc.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": username, "role": role,
    }
    return TestClient(app)


def test_admin_broadcast_forbidden_for_non_admin():
    c = _client_as(role="user", username="bob")
    r = c.post("/v1/admin/broadcast", json={"message": "hi"})
    assert r.status_code == 403


def test_admin_broadcast_empty_message_400():
    c = _client_as()
    r = c.post("/v1/admin/broadcast", json={"message": "   "})
    assert r.status_code == 400


def test_admin_broadcast_too_long_400():
    c = _client_as()
    r = c.post("/v1/admin/broadcast", json={"message": "x" * 1001})
    assert r.status_code == 400


def test_admin_broadcast_success_no_subscribers():
    c = _client_as()
    r = c.post("/v1/admin/broadcast", json={"message": "全体注意", "target": "all", "level": "warning"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["delivered"] == 0
    assert body["online_users"] == 0
    # DB 中确有记录
    rows = database.get_broadcasts("all")
    assert any(b["message"] == "全体注意" for b in rows)


def test_admin_broadcast_delivers_to_subscriber():
    # 预先注册一个在线订阅者
    _run(bc._broadcast_register("online_user"))
    c = _client_as()
    r = c.post("/v1/admin/broadcast", json={"message": "私信", "target": "online_user"})
    assert r.status_code == 200
    assert r.json()["delivered"] == 1


# ---------------------------------------------------------------------------
# SSE 订阅端点
# ---------------------------------------------------------------------------
def test_subscribe_missing_token_401():
    c = _client_as()
    r = c.get("/v1/broadcast/subscribe")
    assert r.status_code == 401


def test_subscribe_bad_format_401():
    # 真实 verify_token 无法解析 "xyz" -> None -> 401
    c = _client_as()
    r = c.get("/v1/broadcast/subscribe?token=xyz")
    assert r.status_code == 401


def test_subscribe_invalid_token_401(monkeypatch):
    monkeypatch.setattr(bc, "verify_token", lambda t: None)
    c = _client_as()
    r = c.get("/v1/broadcast/subscribe?token=bad")
    assert r.status_code == 401


def test_subscribe_user_not_exist_401(monkeypatch):
    monkeypatch.setattr(bc, "verify_token", lambda t: {"username": "ghost"})
    monkeypatch.setattr(bc, "get_user", lambda u: None)
    c = _client_as()
    r = c.get("/v1/broadcast/subscribe?token=tok")
    assert r.status_code == 401


def test_subscribe_success_streams(monkeypatch):
    monkeypatch.setattr(bc, "verify_token", lambda t: {"username": "bob"})
    monkeypatch.setattr(bc, "get_user", lambda u: {"username": "bob"})
    # 让 is_disconnected 立即返回 True，使生成器在 hello 事件后及时退出
    async def _always_dc(self):
        return True
    monkeypatch.setattr("fastapi.Request.is_disconnected", _always_dc)
    c = _client_as()
    with c.stream("GET", "/v1/broadcast/subscribe?token=tok") as r:
        assert r.status_code == 200
        assert "text/event-stream" in r.headers.get("content-type", "")
        first = next(r.iter_lines())
        assert "event: hello" in first
    # 断开后连接应被注销
    assert "bob" not in bc._broadcast_streams


# ---------------- 全站连接总数闸门 ----------------
def test_global_connection_cap_rejects_then_recovers(monkeypatch):
    import asyncio as _asyncio
    from fastapi import HTTPException

    monkeypatch.setattr(bc, '_MAX_TOTAL_CONNECTIONS', 2)
    bc._broadcast_streams.clear()

    first = _run(bc._broadcast_register('cap-a'))
    _run(bc._broadcast_register('cap-b'))

    with pytest.raises(HTTPException) as excinfo:
        _run(bc._broadcast_register('cap-c'))
    assert excinfo.value.status_code == 429
    assert '上限' in excinfo.value.detail

    # 断开一个连接后必须能再进来（上限不是一次性熔断）
    _run(bc._broadcast_unregister('cap-a', first[0]))
    token, _queue = _run(bc._broadcast_register('cap-c'))
    assert token

    bc._broadcast_streams.clear()
