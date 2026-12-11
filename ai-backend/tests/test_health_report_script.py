"""状态报告脚本自己的单元测试：只测纯函数，不碰真实库、不发网络请求。"""
import sqlite3
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import health_report as hr  # noqa: E402


def test_format_bytes_units():
    assert hr.format_bytes(512) == "512 B"
    assert hr.format_bytes(2048) == "2 KB"
    assert hr.format_bytes(5 * 1024 * 1024) == "5 MB"
    assert hr.format_bytes(int(1.5 * 1024**3)).endswith("GB")


def test_sqlite_stats_counts_rows(tmp_path):
    db = tmp_path / "sample.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE big (x INTEGER)")
    con.execute("CREATE TABLE small (x INTEGER)")
    con.executemany("INSERT INTO big (x) VALUES (?)", [(1,), (2,), (3,)])
    con.execute("INSERT INTO small (x) VALUES (1)")
    con.commit()
    con.close()

    info = hr.sqlite_stats(db)

    assert info["exists"] is True
    assert info["bytes"] > 0
    assert info["table_count"] == 2
    assert info["tables"][0] == (3, "big")  # 行数多的排前面


def test_sqlite_stats_handles_missing_file(tmp_path):
    info = hr.sqlite_stats(tmp_path / "nope.db")
    assert info["exists"] is False


def test_quota_today_reads_counters(tmp_path):
    db = tmp_path / "quota.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE quota_counters (key TEXT PRIMARY KEY, value INTEGER)")
    today = date.today().isoformat()
    con.execute("INSERT INTO quota_counters VALUES (?, ?)", (f"tokens:{today}:NX_a", 4242))
    con.execute("INSERT INTO quota_counters VALUES (?, ?)", (f"draw:{today}:NX_a", 3))
    con.commit()
    con.close()

    info = hr.quota_today(db)

    assert info["exists"] is True
    assert info["tokens"] == [(f"tokens:{today}:NX_a", 4242)]
    assert any(row[1] == 3 for row in info["calls"])


def test_render_smoke_with_partial_report():
    report = {
        "time": "2026-11-23 05:00:00",
        "local": {"url": hr.LOCAL + "/health", "ok": True, "status": 200, "ms": 12.3},
        "public": {"url": hr.PUBLIC + "/health", "ok": False, "status": None, "error": "timed out"},
        "openapi": {"ok": True, "paths": 93, "ops": 99},
        "databases": {
            "gateway": {"exists": True, "bytes": 640 * 1024, "table_count": 34, "tables": [(960, "conversations")]},
            "users": {"exists": False},
        },
        "chroma_bytes": 255 * 1024 * 1024,
        "quota_today": {"exists": True, "tokens": [], "calls": []},
        "memory": {"ok": True, "chunks": 18951, "kinds": {"turn": 11}, "turn_limit": 2000},
    }

    text = hr.render(report)

    assert "智枢状态" in text
    assert "93 路径 / 99 操作" in text
    assert "不可用" in text  # 公网那条
    assert "今天还没有 Token 用量" in text
    assert "18951" in text
