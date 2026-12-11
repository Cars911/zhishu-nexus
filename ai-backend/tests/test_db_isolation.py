"""用例不许碰生产库。

2026-11-23 踩过：`ai-backend/test_essay_api.py` 这类「根目录 + 真 app +
dependency_overrides」的用例会走 `database.add_conversation` 落库，而当时
`database.DB_PATH` 指向生产库，于是真实的 conversations 表里多出
`user_id='tester'` 的假会话（726 条）。
"""
import pathlib

import pytest

import database
from services import startup_guard


BACKEND = pathlib.Path(__file__).resolve().parents[1]
PRODUCTION_DB = BACKEND / "data" / "ai_gateway.db"


def test_pytest_never_uses_production_database():
    assert not startup_guard.is_production_db(database.DB_PATH)
    assert pathlib.Path(database.DB_PATH).resolve() != PRODUCTION_DB.resolve()


def test_conftest_isolates_database_path():
    src = (BACKEND / "conftest.py").read_text(encoding="utf-8")
    assert "NEXUS_DB_PATH" in src


def test_essay_flow_writes_into_the_isolated_db(tmp_path, monkeypatch):
    """跑一遍会落库的接口，确认写的是临时库。"""
    db_file = tmp_path / "isolated.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)
    database._SCHEMA_READY = False  # 换库后重新建表

    from fastapi.testclient import TestClient
    from api_gateway import app, get_current_user
    from routers import homework

    app.dependency_overrides[get_current_user] = lambda: {"username": "tester", "uid": "u-tester"}
    try:
        with monkeypatch.context() as m:
            m.setattr(homework, "_deepseek_chat", lambda *a, **k: {"reply": "这是作文正文内容"})
            client = TestClient(app)
            resp = client.post(
                "/v1/essay/generate",
                json={"topic": "环境保护的重要性", "style": "议论文", "length": 400},
            )
        assert resp.status_code == 200, resp.text
    finally:
        app.dependency_overrides.clear()

    assert db_file.exists()
    import sqlite3

    conn = sqlite3.connect(str(db_file))
    try:
        rows = conn.execute("SELECT COUNT(1) FROM conversations WHERE user_id='tester'").fetchone()[0]
    finally:
        conn.close()
    assert rows >= 1
