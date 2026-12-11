# ============================================================
#  tests/test_routers_archive_auto.py — 自动生成的 routers/archive.py 单元测试
#  （已废弃路由，仅保留契约测试覆盖）
#  仅覆盖，绝不修改业务代码。
# ============================================================
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
import archive_handler
import device_risk
from routers import archive
from dependencies import get_current_user
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    db = tmp_path / "db.sqlite"
    monkeypatch.setattr(database, "DB_PATH", db)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(archive, "MASTER_KEY", b"0" * 32)
    app = FastAPI()
    app.include_router(archive.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "tester", "role": "user"}
    return TestClient(app)


INIT_BODY = {
    "archive_id": "a1", "total_chunks": 1, "chunk_hmacs": ["ab"],
    "file_hash": "h", "header": "aaa", "tail": "bbb",
    "device_id": "d1", "encrypted_gps": "", "client_timestamp": 0,
}


def test_archive_init_success(client, monkeypatch):
    monkeypatch.setattr(device_risk, "assess_risk",
                        lambda **kw: {"level": "green", "action": "allow", "reason": "ok", "city": ""})
    monkeypatch.setattr(archive_handler, "init_session", lambda **kw: {"ok": True, "archive_id": "a1"})
    r = client.post("/v1/archive/init", json=INIT_BODY)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["risk_level"] == "green"
    assert body["risk_action"] == "allow"


def test_archive_init_risk_quarantine(client, monkeypatch):
    monkeypatch.setattr(device_risk, "assess_risk",
                        lambda **kw: {"level": "red", "action": "quarantine", "reason": "设备未授权", "city": ""})
    r = client.post("/v1/archive/init", json=INIT_BODY)
    assert r.status_code == 403
    assert "red" in r.json()["detail"]


def test_archive_init_handler_error_400(client, monkeypatch):
    monkeypatch.setattr(device_risk, "assess_risk",
                        lambda **kw: {"level": "green", "action": "allow", "reason": "ok", "city": ""})
    monkeypatch.setattr(archive_handler, "init_session",
                        lambda **kw: (_ for _ in ()).throw(archive_handler.ArchiveError("archive_id 非法")))
    r = client.post("/v1/archive/init", json=INIT_BODY)
    assert r.status_code == 400
    assert "archive_id 非法" in r.json()["detail"]


def test_archive_chunk_success(client, monkeypatch):
    monkeypatch.setattr(archive_handler, "receive_chunk", lambda **kw: {"ok": True, "index": 0})
    r = client.post("/v1/archive/chunk",
                    json={"archive_id": "a1", "chunk_index": 0, "data": "c2VjcmV0"})
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_archive_chunk_handler_error_400(client, monkeypatch):
    monkeypatch.setattr(archive_handler, "receive_chunk",
                        lambda **kw: (_ for _ in ()).throw(archive_handler.ArchiveError("越权")))
    r = client.post("/v1/archive/chunk",
                    json={"archive_id": "a1", "chunk_index": 0, "data": "c2VjcmV0"})
    assert r.status_code == 400
    assert "越权" in r.json()["detail"]


def test_archive_complete_success(client, monkeypatch):
    monkeypatch.setattr(archive_handler, "complete_archive", lambda **kw: {"ok": True, "status": "complete"})
    r = client.post("/v1/archive/complete", json={"archive_id": "a1"})
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_archive_status(client, monkeypatch):
    monkeypatch.setattr(archive_handler, "get_status",
                        lambda *a, **kw: {"status": "uploading", "received": []})
    r = client.get("/v1/archive/status", params={"archive_id": "a1"})
    assert r.status_code == 200
    assert r.json()["status"] == "uploading"


def test_archive_cancel(client, monkeypatch):
    monkeypatch.setattr(archive_handler, "cancel_archive",
                        lambda *a, **kw: {"ok": True, "cancelled": "a1"})
    r = client.post("/v1/archive/cancel", json={"archive_id": "a1"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
