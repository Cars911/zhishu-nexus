# ============================================================
#  tests/test_database_auto.py — 自动生成的 database.py 单元测试
#  仅覆盖，绝不修改业务代码。
# ============================================================
import sys
import time
import sqlite3
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
import pytest


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path, monkeypatch):
    """每次测试使用独立的临时 SQLite 文件，并强制重建 schema。"""
    db_file = tmp_path / "test_ai_gateway.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    yield
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = Path(str(db_file) + suffix)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass


# ----------------------------- 连接层 -----------------------------

def test_get_conn_wal_pragma_once_per_db_file(monkeypatch, tmp_path):
    """WAL 是数据库级持久设置：同一 DB 文件只执行一次 journal_mode；
    连接级 PRAGMA（synchronous / foreign_keys）仍每次执行；换库后重新设置。"""
    db_file = tmp_path / "wal-once.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(database, "_WAL_READY_PATH", None)
    statements = []
    real_connect = sqlite3.connect

    def _traced_connect(path, *args, **kwargs):
        conn = real_connect(path, *args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(database.sqlite3, "connect", _traced_connect)
    c1 = database.get_conn(); c1.close()
    c2 = database.get_conn(); c2.close()
    assert sum("journal_mode" in sql for sql in statements) == 1
    assert sum("synchronous" in sql for sql in statements) == 2
    assert sum("foreign_keys" in sql for sql in statements) == 2

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "wal-two.db")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    c3 = database.get_conn(); c3.close()
    assert sum("journal_mode" in sql for sql in statements) == 2


def test_get_conn_wal_pragma_once_per_db_file(monkeypatch, tmp_path):
    """WAL 是数据库级持久设置：同一 DB 文件只执行一次 journal_mode；
    连接级 PRAGMA（synchronous / foreign_keys）仍每次执行；换库后重新设置。"""
    db_file = tmp_path / "wal-once.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(database, "_WAL_READY_PATH", None)
    statements = []
    real_connect = sqlite3.connect

    def _traced_connect(path, *args, **kwargs):
        conn = real_connect(path, *args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(database.sqlite3, "connect", _traced_connect)
    c1 = database.get_conn(); c1.close()
    c2 = database.get_conn(); c2.close()
    assert sum("journal_mode" in sql for sql in statements) == 1
    assert sum("synchronous" in sql for sql in statements) == 2
    assert sum("foreign_keys" in sql for sql in statements) == 2

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "wal-two.db")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    c3 = database.get_conn(); c3.close()
    assert sum("journal_mode" in sql for sql in statements) == 2


def test_get_conn_returns_connection_and_schema():
    conn = database.get_conn()
    try:
        assert isinstance(conn, sqlite3.Connection)
        assert conn.row_factory is sqlite3.Row
        tables = {r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "conversations" in tables
        assert "sso_auth_codes" in tables
        assert "encrypted_contexts" in tables
    finally:
        conn.close()


def test_get_realtime_stats_keys():
    stats = database.get_realtime_stats()
    assert set(stats.keys()) == {
        "total_messages", "today_messages", "today_draws",
        "today_errors", "active_users_24h",
    }
    assert stats["total_messages"] == 0


def test_get_conversations_stats_empty():
    assert database.get_conversations_stats() == []


def test_get_pending_conversations_empty():
    assert database.get_pending_conversations("u1") == []


# ----------------------------- SSO 授权码 -----------------------------

def test_sso_auth_code_roundtrip():
    ch = "abc"
    assert database.create_sso_auth_code(
        code_hash="h1", username="alice", client_id="cid",
        client_origin="https://a.com", code_challenge=ch,
        expires_at=int(time.time()) + 3600)
    user = database.consume_sso_auth_code(
        code_hash="h1", client_id="cid", client_origin="https://a.com",
        code_challenge=ch)
    assert user == "alice"


def test_sso_auth_code_mismatch_client():
    database.create_sso_auth_code(
        code_hash="h2", username="bob", client_id="cid",
        client_origin="https://a.com", code_challenge="c",
        expires_at=int(time.time()) + 3600)
    assert database.consume_sso_auth_code(
        code_hash="h2", client_id="WRONG", client_origin="https://a.com",
        code_challenge="c") is None


def test_sso_auth_code_wrong_challenge():
    database.create_sso_auth_code(
        code_hash="h3", username="bob", client_id="cid",
        client_origin="https://a.com", code_challenge="correct",
        expires_at=int(time.time()) + 3600)
    assert database.consume_sso_auth_code(
        code_hash="h3", client_id="cid", client_origin="https://a.com",
        code_challenge="wrong") is None


def test_sso_auth_code_expired():
    database.create_sso_auth_code(
        code_hash="h4", username="bob", client_id="cid",
        client_origin="https://a.com", code_challenge="c",
        expires_at=int(time.time()) - 10)
    # 已过期：consume 返回 None
    assert database.consume_sso_auth_code(
        code_hash="h4", client_id="cid", client_origin="https://a.com",
        code_challenge="c") is None


def test_sso_auth_code_double_consume():
    ch = "x"
    database.create_sso_auth_code(
        code_hash="h5", username="alice", client_id="cid",
        client_origin="https://a.com", code_challenge=ch,
        expires_at=int(time.time()) + 3600)
    assert database.consume_sso_auth_code(
        code_hash="h5", client_id="cid", client_origin="https://a.com",
        code_challenge=ch) == "alice"
    # 消费后不应再能消费
    assert database.consume_sso_auth_code(
        code_hash="h5", client_id="cid", client_origin="https://a.com",
        code_challenge=ch) is None


# ----------------------------- SSO 设备码 -----------------------------

def test_sso_device_code_pending_then_approved():
    ok = database.create_sso_device_code(
        device_code_hash="dh1", user_code="U-1234", client_id="cid",
        expires_at=int(time.time()) + 3600)
    assert ok is True
    # 先轮询一次，确认处于 pending（并设置 last_poll_at）
    status, user = database.poll_sso_device_code("dh1", "cid")
    assert status == "pending"
    assert user is None
    assert database.approve_sso_device_code("U-1234", "cid", "alice") is True
    # 授权后等待限流窗口再轮询，避免 slow_down
    time.sleep(5)
    status, user = database.poll_sso_device_code("dh1", "cid")
    assert status == "approved"
    assert user == "alice"


def test_sso_device_code_slow_down():
    database.create_sso_device_code(
        device_code_hash="dh2", user_code="U-2222", client_id="cid",
        expires_at=int(time.time()) + 3600)
    assert database.poll_sso_device_code("dh2", "cid")[0] == "pending"
    # 立即再次轮询应被限流
    assert database.poll_sso_device_code("dh2", "cid")[0] == "slow_down"


def test_sso_device_code_expired():
    database.create_sso_device_code(
        device_code_hash="dh3", user_code="U-3333", client_id="cid",
        expires_at=int(time.time()) - 10)
    status, user = database.poll_sso_device_code("dh3", "cid")
    assert status == "expired"
    assert user is None


def test_approve_sso_device_code_no_match():
    assert database.approve_sso_device_code("NOPE", "cid", "alice") is False


# ----------------------------- SSO 会话 -----------------------------

def test_sso_session_lifecycle():
    database.create_sso_session("sh1", "alice", True, int(time.time()) + 3600)
    sess = database.get_sso_session("sh1")
    assert sess is not None
    assert sess["username"] == "alice"
    assert sess["is_admin"] == 1
    database.delete_sso_session("sh1")
    assert database.get_sso_session("sh1") is None


def test_sso_session_expired_returns_none():
    database.create_sso_session("sh2", "bob", False, int(time.time()) - 10)
    assert database.get_sso_session("sh2") is None


# ----------------------------- 对话 -----------------------------

def test_add_and_get_conversations():
    cid = database.add_conversation("u1", "user", "你好", model_used="gpt")
    assert isinstance(cid, int)
    rows = database.get_conversations("u1")
    assert len(rows) == 1
    assert rows[0]["content"] == "你好"
    assert rows[0]["model_used"] == "gpt"


def test_conversation_imported_flag_defaults_zero():
    database.add_conversation("u-flag", "user", "原生对话")
    row = database.get_conversations("u-flag")[0]
    assert row["imported"] == 0

    database.add_imported_conversation("u-flag", "整段旧对话", source_name="chat.md")
    imported = database.get_latest_imported_conversation("u-flag")
    assert imported is not None
    assert imported["imported"] == 1


def test_get_conversations_order_and_limit():
    for i in range(5):
        database.add_conversation("u2", "user", f"msg{i}")
    rows = database.get_conversations("u2", limit=3)
    assert len(rows) == 3
    # id 倒序，最新在前
    assert rows[0]["content"] == "msg4"


def test_search_conversations():
    database.add_conversation("u3", "user", "苹果很好吃")
    database.add_conversation("u3", "user", "香蕉也不错")
    res = database.search_conversations("u3", keyword="苹果")
    assert res["total"] == 1
    assert res["messages"][0]["content"] == "苹果很好吃"


def test_search_conversations_other_user_empty():
    database.add_conversation("u3", "user", "苹果很好吃")
    res = database.search_conversations("someone_else", keyword="苹果")
    assert res["total"] == 0


# ----------------------------- 记忆 -----------------------------

def test_add_and_get_memories_sorted_by_importance():
    database.add_memory("u1", "普通记忆", importance=0.3)
    database.add_memory("u1", "重要记忆", importance=0.9)
    mems = database.get_memories("u1")
    assert len(mems) == 2
    assert mems[0]["content"] == "重要记忆"


# ----------------------------- 招募申请 -----------------------------

def test_recruitment_application_flow():
    aid = database.create_recruitment_application("张三", "研发部")
    assert aid > 0
    res = database.get_recruitment_applications()
    assert res["total"] == 1
    assert res["new_count"] == 1
    assert res["applications"][0]["name"] == "张三"
    assert database.update_recruitment_application_status(aid, "reviewed") is True
    res2 = database.get_recruitment_applications()
    assert res2["new_count"] == 0
    # 不存在的 id
    assert database.update_recruitment_application_status(99999, "reviewed") is False


# ----------------------------- 用户状态 -----------------------------

def test_user_state_save_and_get():
    database.save_user_state("u1", persona={"name": "小智"}, settings={"theme": "dark"})
    st = database.get_user_state("u1")
    assert st["persona"] == {"name": "小智"}
    assert st["settings"] == {"theme": "dark"}


def test_user_state_partial_merge():
    database.save_user_state("u2", persona={"a": 1}, settings={"b": 2})
    # 只更新 persona，settings 应保留
    database.save_user_state("u2", persona={"c": 3})
    st = database.get_user_state("u2")
    assert st["persona"] == {"c": 3}
    assert st["settings"] == {"b": 2}


def test_user_state_missing_returns_none():
    assert database.get_user_state("nobody") is None


# ----------------------------- 加密上下文 -----------------------------

def test_encrypted_context_save_get_list():
    cid = database.save_encrypted_context(
        "u1", "default", encrypted_blob=b"SECRET", iv=b"NONCE1234567",
        file_hash="sha256:x", chunk_count=3)
    assert cid > 0
    ctx = database.get_encrypted_context("u1", "default")
    assert ctx["encrypted_blob"] == b"SECRET"
    assert ctx["iv"] == b"NONCE1234567"
    assert ctx["chunk_count"] == 3
    contexts = database.list_contexts("u1")
    assert len(contexts) == 1


def test_encrypted_context_update_in_place():
    first = database.save_encrypted_context(
        "u1", "ctxA", encrypted_blob=b"v1", iv=b"i1", file_hash="h1", chunk_count=1)
    second = database.save_encrypted_context(
        "u1", "ctxA", encrypted_blob=b"v2", iv=b"i2", file_hash="h2", chunk_count=2)
    # 同一 user+context_name 应原地更新，id 不变
    assert first == second
    ctx = database.get_encrypted_context("u1", "ctxA")
    assert ctx["encrypted_blob"] == b"v2"


def test_encrypted_context_missing():
    assert database.get_encrypted_context("uX", "nope") is None
    assert database.list_contexts("uX") == []


# ----------------------------- Python 项目 -----------------------------

def test_python_project_crud():
    proj = database.create_python_project("u1", "demo", code="print(1)")
    assert proj["name"] == "demo"
    assert proj["code"] == "print(1)"
    listed = database.list_python_projects("u1")
    assert len(listed) == 1
    got = database.get_python_project("u1", proj["id"])
    assert got["name"] == "demo"
    updated = database.save_python_project("u1", proj["id"], "renamed", code="x=2")
    assert updated["name"] == "renamed"
    assert updated["code"] == "x=2"


def test_python_project_get_missing():
    assert database.get_python_project("u1", 12345) is None


# ----------------------------- 存档 -----------------------------

def test_archive_lifecycle():
    assert database.create_archive("arc1", "u1", "dev1", total_chunks=5, file_hash="h") is True
    # 重复 id 应失败
    assert database.create_archive("arc1", "u1", "dev1", total_chunks=5, file_hash="h") is False
    database.update_archive_status("arc1", "complete")
    arc = database.get_archive("arc1")
    assert arc["status"] == "complete"
    assert arc["completed_at"] is not None


def test_archive_missing():
    assert database.get_archive("nope") is None


# ----------------------------- 设备 -----------------------------

def test_device_register_and_info():
    assert database.register_device("dev1", "u1") is True
    dev = database.get_device("dev1")
    assert dev["user_id"] == "u1"
    # 注册时 authorized=0，因此未授权
    assert database.is_device_authorized("dev1") is False
    database.update_device_info("dev1", ip="1.2.3.4", city="北京", gps="39,116")
    dev = database.get_device("dev1")
    assert dev["last_ip"] == "1.2.3.4"
    assert dev["last_city"] == "北京"


def test_device_missing():
    assert database.get_device("nope") is None
    assert database.is_device_authorized("nope") is False


# ----------------------------- 风险日志 -----------------------------

def test_risk_log_add_and_list():
    rid = database.add_risk_log("arc1", "dev1", "u1", "red", "可疑上传", ip="1.1.1.1")
    assert rid > 0
    logs = database.get_risk_logs()
    assert len(logs) == 1
    assert logs[0]["risk_level"] == "red"


# ----------------------------- 用户日志 -----------------------------

def test_user_log_add_and_query():
    database.add_user_log("u1", "chat", "说了句话", level="info")
    database.add_user_log("u1", "draw", "画了图", level="success")
    res = database.get_user_logs(user_id="u1")
    assert res["total"] == 2
    assert len(res["logs"]) == 2
    # 过滤 action
    res2 = database.get_user_logs(user_id="u1", action="draw")
    assert res2["total"] == 1
    assert res2["logs"][0]["action"] == "draw"


# ----------------------------- 论坛 -----------------------------

def test_forum_post_crud():
    post = database.create_forum_post("u1", "标题", "内容", is_anonymous=False, tags=["闲聊", "求助"])
    assert post["id"] > 0
    assert set(post["tags"]) == {"闲聊", "求助"}
    posts = database.list_forum_posts()
    assert len(posts) == 1
    # list_forum_posts 按标签名排序返回
    assert posts[0]["tags"] == ["求助", "闲聊"]


def test_forum_post_increment_view():
    post = database.create_forum_post("u1", "标题", "内容", is_anonymous=True, tags=[])
    got = database.get_forum_post(post["id"], increment_view=True)
    assert got["view_count"] == 1
    got2 = database.get_forum_post(post["id"])
    assert got2["view_count"] == 1


def test_forum_post_missing():
    assert database.get_forum_post(99999) is None


def test_forum_comment_and_relation():
    post = database.create_forum_post("u1", "标题", "内容", is_anonymous=True, tags=[])
    comment = database.create_forum_comment("u2", post["id"], "不错", is_anonymous=True)
    assert comment["id"] > 0
    full = database.get_forum_post(post["id"])
    assert full["comment_count"] == 1
    # 点赞：第一次 True，取消 False
    assert database.toggle_forum_relation("u2", post["id"], "like") is True
    assert database.toggle_forum_relation("u2", post["id"], "like") is False
    # 收藏
    assert database.toggle_forum_relation("u2", post["id"], "favorite") is True


def test_forum_comment_on_missing_post():
    assert database.create_forum_comment("u2", 99999, "x", True) is None


def test_forum_tags_listed():
    database.create_forum_post("u1", "标题", "内容", is_anonymous=True, tags=["标签A"])
    tags = database.list_forum_tags()
    names = {t["name"] for t in tags}
    assert "标签A" in names


# ----------------------------- 广播 -----------------------------

def test_broadcast_flow():
    bid = database.create_broadcast("admin", "系统维护", "info")
    assert bid > 0
    msgs = database.get_broadcasts("anyone")
    assert len(msgs) == 1
    assert msgs[0]["message"] == "系统维护"


def test_broadcast_target_user_filter():
    database.create_broadcast("admin", "私信", "info", target_user="vip")
    # 非目标用户看不到
    assert database.get_broadcasts("normal") == []
    # 目标用户能看到
    msgs = database.get_broadcasts("vip")
    assert len(msgs) == 1
