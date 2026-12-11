"""routers/context.py 单元测试（仅新增测试，不改动业务代码）。

覆盖：
- ECDH 会话存储/读取/用户隔离/TTL 过期/超量淘汰
- /v1/context/key-exchange（mock crypto_core 成功；坏 base64 → 400）
- 上下文保存 init / chunk / complete / load（会话缺失 401 / ArchiveError 400 / 成功转发）
- /v1/context/list（mock database.list_contexts）
- 设备管理：register（成功/已存在/非法 id 400）、devices 列表（临时 DB）
"""
import base64
import sys
import time as _time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import routers.context as ctx
from dependencies import get_current_user


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path, monkeypatch):
    db = tmp_path / "test_context.sqlite"
    monkeypatch.setattr(database, "DB_PATH", db)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    ctx._ecdh_sessions.clear()
    yield
    ctx._ecdh_sessions.clear()


def _client():
    app = FastAPI()
    app.include_router(ctx.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "tester", "role": "user"}
    return TestClient(app)


# ---------------------------------------------------------------------------
# ECDH 会话逻辑
# ---------------------------------------------------------------------------
def test_store_and_get_session():
    sid = ctx._store_ecdh_session(b"secret-123", "tester")
    assert ctx._get_ecdh_session(sid, "tester") == b"secret-123"


def test_get_session_wrong_user_returns_none():
    sid = ctx._store_ecdh_session(b"secret-123", "tester")
    assert ctx._get_ecdh_session(sid, "other") is None


def test_get_session_expired_returns_none(monkeypatch):
    monkeypatch.setattr(ctx, "ECDH_SESSION_TTL", -1)  # 立即过期
    sid = ctx._store_ecdh_session(b"secret-123", "tester")
    assert ctx._get_ecdh_session(sid, "tester") is None


def test_store_cleans_expired_sessions():
    # 手动塞入一个已过期会话
    old_sid = "old" * 8
    ctx._ecdh_sessions[old_sid] = {
        "shared_secret": b"x", "user_id": "tester",
        "created_at": int(_time.time()) - 999999,
    }
    new_sid = ctx._store_ecdh_session(b"new", "tester")
    assert old_sid not in ctx._ecdh_sessions
    assert new_sid in ctx._ecdh_sessions


def test_store_evicts_oldest_beyond_max(monkeypatch):
    # 让 created_at 单调递增，便于判断最早被淘汰
    counter = {"t": 1000}

    def fake_time():
        counter["t"] += 1
        return float(counter["t"])

    monkeypatch.setattr(ctx.time, "time", fake_time)
    first = None
    for _ in range(ctx._MAX_ECDH_SESSIONS + 1):
        sid = ctx._store_ecdh_session(b"k", "tester")
        if first is None:
            first = sid
    assert len(ctx._ecdh_sessions) <= ctx._MAX_ECDH_SESSIONS
    assert first not in ctx._ecdh_sessions  # 最早被淘汰


# ---------------------------------------------------------------------------
# 密钥交换端点
# ---------------------------------------------------------------------------
def test_key_exchange_success(monkeypatch):
    monkeypatch.setattr(
        ctx.crypto_core, "ecdh_server_handshake",
        lambda pub: (b"server-pub-bytes", b"shared-secret"),
    )
    c = _client()
    body = {"client_pubkey": base64.b64encode(b"client-pub").decode()}
    r = c.post("/v1/context/key-exchange", json=body)
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert "session_id" in data
    assert base64.b64decode(data["server_pubkey"]) == b"server-pub-bytes"


def test_key_exchange_bad_base64_400():
    c = _client()
    r = c.post("/v1/context/key-exchange", json={"client_pubkey": "!!!notbase64!!!"})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# 上下文保存 / 读取
# ---------------------------------------------------------------------------
def _valid_session():
    return ctx._store_ecdh_session(b"shared", "tester")


def test_save_init_success(monkeypatch):
    sid = _valid_session()
    monkeypatch.setattr(
        ctx.archive_handler, "init_session",
        lambda **kw: {"ok": True, "archive_id": kw.get("archive_id")},
    )
    c = _client()
    r = c.post("/v1/context/save/init", json={
        "session_id": sid, "archive_id": "abc123", "total_chunks": 1,
        "chunk_hmacs": ["h"], "file_hash": "fh", "header": "hd", "tail": "tl",
    })
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_save_init_no_session_401():
    c = _client()
    r = c.post("/v1/context/save/init", json={
        "session_id": "nope", "archive_id": "abc123", "total_chunks": 1,
        "chunk_hmacs": ["h"], "file_hash": "fh", "header": "hd", "tail": "tl",
    })
    assert r.status_code == 401


def test_save_init_archive_error_400(monkeypatch):
    sid = _valid_session()
    monkeypatch.setattr(
        ctx.archive_handler, "init_session",
        lambda **kw: (_ for _ in ()).throw(ctx.archive_handler.ArchiveError("bad")),
    )
    c = _client()
    r = c.post("/v1/context/save/init", json={
        "session_id": sid, "archive_id": "abc123", "total_chunks": 1,
        "chunk_hmacs": ["h"], "file_hash": "fh", "header": "hd", "tail": "tl",
    })
    assert r.status_code == 400


def test_save_chunk_success(monkeypatch):
    sid = _valid_session()
    monkeypatch.setattr(
        ctx.archive_handler, "receive_chunk",
        lambda **kw: {"ok": True},
    )
    c = _client()
    r = c.post("/v1/context/save/chunk", json={
        "session_id": sid, "archive_id": "abc123", "chunk_index": 0, "data": "ZGF0YQ==",
    })
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_save_complete_success(monkeypatch):
    sid = _valid_session()
    monkeypatch.setattr(
        ctx.archive_handler, "complete_context_save",
        lambda **kw: {"ok": True, "context_name": kw.get("context_name")},
    )
    c = _client()
    r = c.post("/v1/context/save/complete", json={
        "session_id": sid, "archive_id": "abc123", "context_name": "default",
    })
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_load_success(monkeypatch):
    sid = _valid_session()
    monkeypatch.setattr(
        ctx.archive_handler, "load_context",
        lambda **kw: {"ok": True, "chunks": []},
    )
    c = _client()
    r = c.post("/v1/context/load", json={"session_id": sid, "context_name": "default"})
    assert r.status_code == 200
    assert r.json()["ok"] is True


# ---------------------------------------------------------------------------
# 上下文列表
# ---------------------------------------------------------------------------
def test_context_list(monkeypatch):
    monkeypatch.setattr(
        database, "list_contexts",
        lambda u: [{"name": "default", "updated_at": "t"}],
    )
    c = _client()
    r = c.get("/v1/context/list")
    assert r.status_code == 200
    assert r.json()["contexts"][0]["name"] == "default"


# ---------------------------------------------------------------------------
# 设备管理
# ---------------------------------------------------------------------------
def test_register_device_success(monkeypatch):
    monkeypatch.setattr(database, "register_device", lambda did, uid: True)
    c = _client()
    r = c.post("/v1/devices/register", json={"device_id": "dev-001", "user_id": "tester"})
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_register_device_already_exists(monkeypatch):
    monkeypatch.setattr(database, "register_device", lambda did, uid: False)
    c = _client()
    r = c.post("/v1/devices/register", json={"device_id": "dev-001", "user_id": "tester"})
    assert r.status_code == 200
    assert r.json()["ok"] is False


def test_register_device_invalid_id_400():
    c = _client()
    r = c.post("/v1/devices/register", json={"device_id": "   ", "user_id": "tester"})
    assert r.status_code == 400
    r2 = c.post("/v1/devices/register",
                json={"device_id": "x" * 200, "user_id": "tester"})
    assert r2.status_code == 400


def test_list_devices_from_db():
    database.register_device("dev-list-1", "tester")
    c = _client()
    r = c.get("/v1/devices")
    assert r.status_code == 200
    ids = [d["device_id"] for d in r.json()["devices"]]
    assert "dev-list-1" in ids
