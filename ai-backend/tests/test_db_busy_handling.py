"""SQLite 锁冲突 → 503，而不是「未知错误 500」。

实测（本机 SQLite 3.43）：一个连接 `BEGIN IMMEDIATE` 持有写锁，另一个连接用
`busy_timeout=5000` 去写，会等 5.55s，然后抛 `OperationalError: database is locked`。
在那之前它落到 catch-all 的 `Exception` 处理器 —— 用户看到「项目有错误，请联系管理员」，
后台还写一份 error report，把一次预期内的瞬时并发记成异常。
"""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api_gateway
from services import error_handlers


def test_is_db_busy_markers():
    assert error_handlers.is_db_busy(sqlite3.OperationalError("database is locked"))
    assert error_handlers.is_db_busy(sqlite3.OperationalError("database table is busy"))
    assert not error_handlers.is_db_busy(sqlite3.OperationalError("no such table: nope"))


def test_handler_maps_lock_to_503():
    app = FastAPI()
    app.add_exception_handler(sqlite3.OperationalError, error_handlers.handle_db_operational_error)

    @app.get("/boom-locked")
    def boom_locked():
        raise sqlite3.OperationalError("database is locked")

    @app.get("/boom-other")
    def boom_other():
        raise sqlite3.OperationalError("unable to open database file")

    client = TestClient(app, raise_server_exceptions=False)

    busy = client.get("/boom-locked")
    assert busy.status_code == 503
    assert busy.json()["error"] == "db_busy"
    assert busy.headers["Retry-After"] == "1"

    other = client.get("/boom-other")
    assert other.status_code == 500
    assert other.json()["error"] == "db_error"


def test_real_app_registers_the_handler():
    """api_gateway 必须真的挂上这个处理器，否则线上还是走 catch-all 的 500。"""
    assert api_gateway.app.exception_handlers.get(sqlite3.OperationalError) is not None


def test_waiting_for_write_lock_times_out_then_raises(tmp_path):
    """把探针固化成用例：并发写锁确实会等到 busy_timeout 再抛 locked。"""
    import threading
    import time

    db = tmp_path / "lock.db"
    setup = sqlite3.connect(db)
    setup.execute("PRAGMA journal_mode=WAL")
    setup.execute("CREATE TABLE t(a)")
    setup.commit()
    setup.close()

    holder = sqlite3.connect(db)
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("INSERT INTO t VALUES (1)")

    result = {}

    def writer():
        conn = sqlite3.connect(db, timeout=0.3)
        conn.execute("PRAGMA busy_timeout=300")
        started = time.monotonic()
        try:
            conn.execute("INSERT INTO t VALUES (2)")
            conn.commit()
            result["outcome"] = "ok"
        except sqlite3.OperationalError as exc:
            result["outcome"] = str(exc)
        result["waited"] = time.monotonic() - started
        conn.close()

    thread = threading.Thread(target=writer)
    thread.start()
    thread.join()
    holder.rollback()
    holder.close()

    assert "locked" in result["outcome"]
    assert result["waited"] >= 0.25
