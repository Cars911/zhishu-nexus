# ============================================================
#  tests/test_routers_admin_auto.py — 自动生成的 routers/admin.py 单元测试
#  仅覆盖，绝不修改业务代码。
#  用 TestClient + require_admin 依赖覆盖 + 临时 DB 进行测试。
# ============================================================
import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
import auth
import crypto_core
import pytest
from dependencies import require_admin
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routers import admin


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "db.sqlite"
    monkeypatch.setattr(database, "DB_PATH", db)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)

    users_file = tmp_path / "users.json"
    users_file.write_text(json.dumps({
        "admin": {"role": "admin", "email": "admin@x.com", "created_at": "2026"},
        "alice": {"role": "user", "email": "alice@x.com", "created_at": "2026"},
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(auth, "USERS_FILE", users_file)

    app = FastAPI()
    app.include_router(admin.router)
    # 覆盖管理员鉴权依赖，避免需要真实 token
    app.dependency_overrides[require_admin] = lambda: {"username": "admin", "role": "admin"}
    # 提前建表，确保 db 浏览类端点（直接 sqlite3.connect）也能找到表
    database.get_conn().close()
    return TestClient(app)


# ----------------------------- 纯函数 -----------------------------

def test_clamp_page_normal():
    assert admin._clamp_page(50, 10) == (50, 10)


def test_clamp_page_invalid_limit_becomes_100():
    assert admin._clamp_page("abc", 0) == (100, 0)


def test_clamp_page_negative_clamped():
    assert admin._clamp_page(-5, -3) == (1, 0)


def test_clamp_page_over_max_capped():
    assert admin._clamp_page(99999, 0) == (1000, 0)


# ----------------------------- 端点 -----------------------------

def test_risk_logs(client):
    database.add_risk_log("a1", "d1", "u1", "red", "测试")
    r = client.get("/v1/admin/risk-logs")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert len(body["logs"]) == 1


def test_list_archives(client):
    database.create_archive("arc1", "u1", "d1", 3, "h")
    r = client.get("/v1/admin/archives")
    assert r.status_code == 200
    assert r.json()["archives"][0]["archive_id"] == "arc1"


def test_admin_users(client):
    r = client.get("/v1/admin/users")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    names = {u["username"] for u in body["users"]}
    assert names == {"admin", "alice"}
    roles = {u["username"]: u["role"] for u in body["users"]}
    assert roles["admin"] == "admin" and roles["alice"] == "user"


def test_chat_stats(client):
    r = client.get("/v1/admin/chat-stats")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_chat_history_and_delete(client):
    database.add_conversation("alice", "user", "你好")
    r = client.get("/v1/admin/chat-history", params={"user_id": "alice"})
    assert r.status_code == 200
    assert r.json()["total"] == 1

    d = client.delete("/v1/admin/chat-history", params={"user_id": "alice"})
    assert d.status_code == 200
    assert "1" in d.json()["message"]

    r2 = client.get("/v1/admin/chat-history", params={"user_id": "alice"})
    assert r2.json()["total"] == 0


def test_admin_logs(client):
    database.add_user_log("alice", "chat", "做了点什么")
    r = client.get("/v1/admin/logs", params={"user_id": "alice"})
    assert r.status_code == 200
    assert r.json()["total"] == 1


def test_realtime_stats(client):
    r = client.get("/v1/stats/realtime")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_db_tables(client):
    r = client.get("/v1/admin/db/tables")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    names = {t["name"] for t in body["tables"]}
    assert "conversations" in names
    assert all("columns" in t for t in body["tables"])


def test_db_query_valid_and_invalid_table(client):
    database.add_conversation("alice", "user", "内容")
    ok = client.get("/v1/admin/db/query", params={"table": "conversations"})
    assert ok.status_code == 200
    assert ok.json()["ok"] is True
    assert ok.json()["total"] >= 1

    bad = client.get("/v1/admin/db/query", params={"table": "sqlite_master"})
    assert bad.status_code == 200
    assert bad.json()["ok"] is False


def test_db_decrypt_context(client, monkeypatch):
    master = bytes(range(32))
    monkeypatch.setenv("STORAGE_MASTER_KEY", master.hex())
    enc_key, _ = crypto_core.derive_keys(master)
    blob = crypto_core.encrypt_chunk(enc_key, "hello-decrypt".encode())
    database.save_encrypted_context("alice", "default", blob, b"n" * 12, "h", 1)

    r = client.get("/v1/admin/db/decrypt-context", params={"user_id": "alice"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert "hello-decrypt" in body["plaintext"]


def test_admin_stream_requires_token(client):
    # admin_stream 不走 require_admin，而是直接校验 Header 中的 token
    r = client.get("/v1/admin/stream")
    assert r.status_code == 401
