"""冷启动时建表只能跑一次，而且不能被并发请求同时触发。

`database.get_conn()` 原来是这样：

```python
if not _SCHEMA_READY:
    conn.executescript(SCHEMA)   # 26 张表 + FTS
    _SCHEMA_READY = True
```

第一个请求进来时 `_SCHEMA_READY` 还是 False。如果此时恰好两个请求并发（uvicorn 单 worker
也会把同步端点丢进 anyio 线程池），两边都会看到 False、都去 `executescript`：
轻则重复建表（IF NOT EXISTS 兜住），重则撞上 `database is locked` / `table already exists`。
"""
import sqlite3
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database


def _use_temp_db(monkeypatch, tmp_path, name: str) -> None:
    monkeypatch.setattr(database, "DB_PATH", tmp_path / name)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(database, "_WAL_READY_PATH", None)


def test_concurrent_first_connections_only_init_once(tmp_path, monkeypatch):
    _use_temp_db(monkeypatch, tmp_path, "cold.db")

    calls = {"n": 0}
    real_connect = sqlite3.connect

    class CountingConnection(sqlite3.Connection):
        def executescript(self, script):
            calls["n"] += 1
            return super().executescript(script)

    def fake_connect(*args, **kwargs):
        kwargs["factory"] = CountingConnection
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", fake_connect)

    errors = []
    barrier = threading.Barrier(6)

    def worker():
        try:
            barrier.wait(timeout=5)
            conn = database.get_conn()
            try:
                conn.execute("SELECT 1 FROM conversations LIMIT 1").fetchall()
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert not errors, f"并发建表抛了异常：{errors[:3]}"
    assert calls["n"] == 1, f"executescript 被跑了 {calls['n']} 次，应该只有 1 次"


def test_busy_timeout_is_set_explicitly(tmp_path, monkeypatch):
    _use_temp_db(monkeypatch, tmp_path, "pragma.db")

    conn = database.get_conn()
    try:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    finally:
        conn.close()
