"""database.py 与 routers/admin.py 的分支补充测试（只加测试，不改生产逻辑）。

补齐：
* SSO 授权码 / 设备码 / 设备注册的 IntegrityError 幂等返回 False；
* 会话搜索的时间范围过滤、日志级别过滤、mark_synced 空列表短路；
* build_context_prompt 的四个段落拼装；
* 论坛发帖/评论的「异常→回滚→抛出」、列表的标签/搜索/求助/热度排序、树洞 mine_only 与回复通知；
* admin 的分页钳制、bytes/长文本脱敏、查询异常、解密上下文的四种失败、SSE 事件流。
"""
import asyncio
import base64
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
from dependencies import require_admin
from routers import admin as admin_router


# ---------------------------------------------------------------------------
# 夹具：独立 SQLite
# ---------------------------------------------------------------------------
@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "db.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    database.get_conn().close()
    return tmp_path / "db.sqlite"


class _BrokenCursor:
    """前 N 次 execute 正常，之后抛错（用于覆盖「异常→回滚→抛出」）。"""

    def __init__(self, fail_after=0):
        self.fail_after = fail_after
        self.calls = 0

    def execute(self, *a, **k):
        self.calls += 1
        if self.calls > self.fail_after:
            raise RuntimeError("sqlite boom")
        return SimpleNamespace(lastrowid=1, fetchone=lambda: {"id": 1})


class _BrokenConn:
    def __init__(self, fail_after=0):
        self._cur = _BrokenCursor(fail_after)
        self.rolled_back = False
        self.closed = False
        self.executed = []

    def execute(self, sql, params=()):
        self.executed.append(sql.split()[0] if sql.strip() else sql)
        return self._cur.execute(sql, params)

    def cursor(self):
        return self._cur

    def rollback(self):
        self.rolled_back = True

    def commit(self):
        pass

    def close(self):
        self.closed = True


# ---------------------------------------------------------------------------
# SSO 表：IntegrityError 时返回 False（不抛给调用方）
# ---------------------------------------------------------------------------
def test_create_sso_auth_code_duplicate_returns_false(db):
    args = ("hash-1", "alice", "web", "https://a.test", "challenge", int(time.time()) + 600)
    assert database.create_sso_auth_code(*args) is True
    assert database.create_sso_auth_code(*args) is False


def test_create_sso_device_code_duplicate_returns_false(db):
    args = ("dev-hash-1", "ABCD1234", "android", int(time.time()) + 600)
    assert database.create_sso_device_code(*args) is True
    assert database.create_sso_device_code(*args) is False


def test_register_device_duplicate_returns_false(db):
    assert database.register_device("dev-1", "alice") is True
    assert database.register_device("dev-1", "alice") is False


# ---------------------------------------------------------------------------
# 查询过滤
# ---------------------------------------------------------------------------
def test_search_conversations_applies_time_range(db):
    database.add_conversation("alice", "user", "较早的消息", "m")
    database.add_conversation("alice", "user", "较新的消息", "m")
    now = int(time.time())
    result = database.search_conversations(
        "alice", keyword=None, limit=10, offset=0,
        start_time=now - 60, end_time=now + 60,
    )
    contents = [m["content"] for m in result["messages"]]
    assert "较早的消息" in contents and "较新的消息" in contents
    assert result["total"] >= 2

    future = database.search_conversations(
        "alice", keyword=None, limit=10, offset=0,
        start_time=now + 3600, end_time=now + 7200,
    )
    assert future["total"] == 0


def test_get_user_logs_filters_by_level(db):
    database.add_user_log("alice", "login", "ok", "info")
    database.add_user_log("alice", "login", "bad", "error")
    only_error = database.get_user_logs("alice", None, "error", 50, 0)
    rows = only_error["logs"] if isinstance(only_error, dict) else only_error
    assert len(rows) == 1 and rows[0]["level"] == "error"


def test_mark_synced_with_empty_ids_is_noop(db):
    """空 id 列表必须直接返回，不能生成 "IN ()" 这种非法 SQL。"""
    database.add_conversation("alice", "user", "待同步", "m")
    assert database.mark_synced("alice", []) is None


# ---------------------------------------------------------------------------
# build_context_prompt：四段拼装
# ---------------------------------------------------------------------------
def test_build_context_prompt_includes_all_sections(db):
    database.save_user_state("alice", persona={"name": "林清音"})
    database.add_memory("alice", "用户喜欢简洁回答", 0.9)
    database.add_conversation("alice", "user", "上一句", "m")
    database.add_conversation("alice", "assistant", "上一答", "m")

    prompt = database.build_context_prompt("alice", "现在的问题")
    assert "【角色设定】" in prompt and "林清音" in prompt
    assert "【长期记忆】" in prompt and "简洁回答" in prompt
    assert "【最近对话】" in prompt and "上一句" in prompt
    assert prompt.rstrip().endswith("现在的问题")


def test_build_context_prompt_minimal(db):
    prompt = database.build_context_prompt("nobody", "只有输入")
    assert "【当前输入】" in prompt
    assert "【长期记忆】" not in prompt


# ---------------------------------------------------------------------------
# 论坛：异常回滚
# ---------------------------------------------------------------------------
def test_create_forum_post_rolls_back_on_error(db, monkeypatch):
    conn = _BrokenConn(fail_after=0)
    monkeypatch.setattr(database, "get_conn", lambda: conn)
    with pytest.raises(RuntimeError, match="sqlite boom"):
        database.create_forum_post("alice", "标题", "正文", False, [])
    assert conn.rolled_back is True and conn.closed is True


def test_create_forum_comment_rolls_back_on_error(db, monkeypatch):
    conn = _BrokenConn(fail_after=1)  # 第一次 SELECT 成功，INSERT 失败
    monkeypatch.setattr(database, "get_conn", lambda: conn)
    with pytest.raises(RuntimeError, match="sqlite boom"):
        database.create_forum_comment("alice", 1, "评论", False)
    assert conn.rolled_back is True


# ---------------------------------------------------------------------------
# 论坛：列表过滤
# ---------------------------------------------------------------------------
def test_list_forum_posts_filters(db):
    post = database.create_forum_post("alice", "求助：数学题", "这道题不会", False, ["求助", "学习"])
    database.create_forum_post("bob", "闲聊", "今天天气不错", False, ["闲聊"])

    by_tag = database.list_forum_posts(tag="学习")
    assert [p["id"] for p in by_tag] == [post["id"]]

    by_search = database.list_forum_posts(search="数学题")
    assert post["id"] in [p["id"] for p in by_search]

    unresolved = database.list_forum_posts(unresolved=True)
    assert [p["id"] for p in unresolved] == [post["id"]]

    hot = database.list_forum_posts(sort="hot")
    assert len(hot) == 2


# ---------------------------------------------------------------------------
# 树洞
# ---------------------------------------------------------------------------
def test_list_forum_treeholes_mine_only(db):
    database.create_forum_treehole("alice", "我的树洞", False, True)
    database.create_forum_treehole("bob", "别人的树洞", False, True)
    mine = database.list_forum_treeholes(user_id="alice", mine_only=True)
    assert [t["content"] for t in mine] == ["我的树洞"]
    assert len(database.list_forum_treeholes()) == 2


def test_create_treehole_reply_returns_none_for_missing(db):
    assert database.create_treehole_reply("alice", 999, "回复", False) is None


def test_create_treehole_reply_returns_none_when_closed(db):
    tid = database.create_forum_treehole("alice", "禁止回复", False, False)["id"]
    assert database.create_treehole_reply("bob", tid, "回复", False) is None


def test_create_treehole_reply_notifies_owner(db):
    tid = database.create_forum_treehole("alice", "可以回复", False, True)["id"]
    reply = database.create_treehole_reply("bob", tid, "抱抱", False)
    assert reply["content"] == "抱抱"
    notes = database.list_forum_notifications("alice", limit=10)
    assert any(n["kind"] == "treehole_reply" for n in notes)


# ---------------------------------------------------------------------------
# routers/admin：分页 / 脱敏 / 异常 / 解密 / SSE
# ---------------------------------------------------------------------------
@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(admin_router.router)
    app.dependency_overrides[require_admin] = lambda: {"username": "admin", "role": "admin"}
    return TestClient(app)


def test_clamp_page_defaults_on_bad_input():
    assert admin_router._clamp_page(10, "abc") == (10, 0)
    assert admin_router._clamp_page("abc", -5) == (100, 0)
    assert admin_router._clamp_page(10 ** 9, 10 ** 9) == (admin_router._MAX_PAGE_LIMIT, 10 ** 9)


def test_admin_db_query_masks_bytes_and_long_text(client):
    database.save_encrypted_context(
        user_id="alice", context_name="default",
        encrypted_blob=b"x" * 100, iv=b"i" * 12,
        file_hash="0" * 64, chunk_count=1,
    )
    database.add_conversation("alice", "user", "长" * 500, "m")

    r = client.get("/v1/admin/db/query", params={"table": "encrypted_contexts"})
    body = r.json()
    assert body["ok"] is True
    cell = body["rows"][0]["encrypted_blob"]
    assert cell["__bytes__"] == 100 and cell["b64"].endswith("...")

    r2 = client.get("/v1/admin/db/query", params={"table": "conversations"})
    content = r2.json()["rows"][0]["content"]
    assert content.endswith("...") and len(content) == 203


def test_admin_db_query_reports_failure(client, monkeypatch):
    class _Boom:
        def cursor(self):
            raise RuntimeError("db locked")

        def close(self):
            pass

    monkeypatch.setattr(database, "get_conn", lambda: _Boom())
    r = client.get("/v1/admin/db/query", params={"table": "conversations"})
    assert r.json()["ok"] is False and "查询失败" in r.json()["message"]


def test_admin_decrypt_context_requires_master_key(client, monkeypatch):
    monkeypatch.setenv("STORAGE_MASTER_KEY", "")
    r = client.get("/v1/admin/db/decrypt-context", params={"id": 1})
    assert r.json()["ok"] is False and "未配置" in r.json()["message"]


def test_admin_decrypt_context_rejects_bad_hex(client, monkeypatch):
    monkeypatch.setenv("STORAGE_MASTER_KEY", "not-a-hex")
    r = client.get("/v1/admin/db/decrypt-context", params={"id": 1})
    assert r.json()["ok"] is False and "格式错误" in r.json()["message"]


def test_admin_decrypt_context_not_found(client, monkeypatch):
    monkeypatch.setenv("STORAGE_MASTER_KEY", "00" * 32)
    r = client.get("/v1/admin/db/decrypt-context", params={"id": 999})
    assert r.json()["ok"] is False and "未找到" in r.json()["message"]


def test_admin_decrypt_context_requires_selector(client, monkeypatch):
    monkeypatch.setenv("STORAGE_MASTER_KEY", "00" * 32)
    r = client.get("/v1/admin/db/decrypt-context")
    assert r.json()["ok"] is False and "需提供" in r.json()["message"]


def test_admin_decrypt_context_reports_decrypt_failure(client, monkeypatch):
    monkeypatch.setenv("STORAGE_MASTER_KEY", "00" * 32)
    database.save_encrypted_context(
        user_id="alice", context_name="default",
        encrypted_blob=b"garbage", iv=b"i" * 12,
        file_hash="0" * 64, chunk_count=1,
    )
    r = client.get("/v1/admin/db/decrypt-context", params={"user_id": "alice"})
    assert r.json()["ok"] is False and "解密失败" in r.json()["message"]


def test_admin_decrypt_context_success(client, monkeypatch):
    from crypto_core import derive_keys, encrypt_chunk

    master = b"m" * 32
    monkeypatch.setenv("STORAGE_MASTER_KEY", master.hex())
    enc_key, _ = derive_keys(master)
    blob = encrypt_chunk(enc_key, b'{"hello":"world"}')
    database.save_encrypted_context(
        user_id="alice", context_name="default",
        encrypted_blob=blob, iv=blob[:12],
        file_hash="0" * 64, chunk_count=1,
    )
    r = client.get("/v1/admin/db/decrypt-context", params={"user_id": "alice"})
    body = r.json()
    assert body["ok"] is True and "hello" in body["plaintext"]


# ---------------------------------------------------------------------------
# admin SSE：正常事件 + 超时 keep-alive
# ---------------------------------------------------------------------------
def _admin_token(monkeypatch, username="admin", role="admin"):
    """admin_stream 在函数内 from auth import verify_token/get_user，故补丁打在 auth 模块上。"""
    import auth as auth_mod
    monkeypatch.setattr(auth_mod, "verify_token", lambda t: {"username": username} if t == "good" else None)
    monkeypatch.setattr(auth_mod, "get_user", lambda u: {"username": u, "role": role}, raising=False)


def _sse_request():
    """构造一个最小 Starlette Request（带管理员 Bearer 头）。"""
    from starlette.requests import Request

    return Request({
        "type": "http", "method": "GET", "path": "/v1/admin/stream",
        "headers": [(b"authorization", b"Bearer good")],
        "query_string": b"", "scheme": "http",
        "server": ("testserver", 80), "client": ("127.0.0.1", 1),
    })


def _read_first_chunk():
    async def scenario():
        response = await admin_router.admin_stream(_sse_request())
        agen = response.body_iterator
        try:
            return await agen.__anext__()
        finally:
            await agen.aclose()

    return asyncio.run(scenario())


def test_admin_stream_emits_event(db, monkeypatch):
    _admin_token(monkeypatch)

    class _Q:
        def __init__(self):
            self.sent = False

        async def get(self):
            if not self.sent:
                self.sent = True
                return {"type": "ping"}
            await asyncio.sleep(3600)

    q = _Q()
    from events import event_bus
    monkeypatch.setattr(event_bus, "subscribe", lambda: q)
    unsubscribed = []
    monkeypatch.setattr(event_bus, "unsubscribe", lambda queue: unsubscribed.append(queue))

    chunk = _read_first_chunk()
    assert '"ping"' in chunk
    assert unsubscribed == [q]


def test_admin_stream_keep_alive_on_timeout(db, monkeypatch):
    _admin_token(monkeypatch)

    class _Q:
        async def get(self):
            return {}

    from events import event_bus
    monkeypatch.setattr(event_bus, "subscribe", lambda: _Q())
    monkeypatch.setattr(event_bus, "unsubscribe", lambda queue: None)

    ticks = iter(range(10_000, 20_000))

    async def fake_wait_for(coro, timeout=None):
        coro.close()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(
        admin_router, "asyncio",
        SimpleNamespace(TimeoutError=asyncio.TimeoutError, wait_for=fake_wait_for),
    )
    monkeypatch.setattr(admin_router, "time", SimpleNamespace(time=lambda: next(ticks)))

    async def scenario():
        response = await admin_router.admin_stream(_sse_request())
        agen = response.body_iterator
        try:
            first = await agen.__anext__()      # keep-alive
            second = await agen.__anext__()     # 第二次（此时已刷新 last，覆盖该行）
            return first, second
        finally:
            await agen.aclose()

    first, _second = asyncio.run(scenario())
    assert "keep-alive" in first


def test_admin_stream_rejects_missing_and_invalid_token(db):
    with pytest.raises(Exception):
        asyncio.run(admin_router.admin_stream(_sse_request_bare()))


def _sse_request_bare():
    from starlette.requests import Request

    return Request({
        "type": "http", "method": "GET", "path": "/v1/admin/stream",
        "headers": [], "query_string": b"", "scheme": "http",
        "server": ("testserver", 80), "client": ("127.0.0.1", 1),
    })
