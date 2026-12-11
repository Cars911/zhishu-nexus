"""用户库 SQLite / SQLAlchemy 迁移的独立测试。

严格隔离：
* 不修改、不依赖 conftest.py；
* 每台用例自建 ``sqlite:///:memory:`` 引擎（StaticPool），不碰
  ``data/users.db``、不写 ``data/users.json``；
* 真实 43 条用户仅作为只读输入，用于验证迁移无损与幂等。
"""
from __future__ import annotations

import concurrent.futures
import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import auth  # noqa: E402
import user_store  # noqa: E402
from migrations.migrate_users_json import (  # noqa: E402
    MigrationError,
    load_payload,
    migrate_payload,
    verify_database,
)
from models import Base, User  # noqa: E402

REAL_USERS_JSON = user_store.DEFAULT_USERS_FILE


@pytest.fixture
def memory_db():
    """每台用例一台全新的内存 SQLite，用完清理模块级缓存。"""
    engine = user_store.build_memory_engine()
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        user_store._INITIALIZED.discard(id(engine))
        user_store._SESSION_FACTORIES.pop(id(engine), None)
        engine.dispose()


def _record(uid: str = "NX_AAAAAAAAAAAAAAAA", **extra):
    return {
        "uid": uid,
        "password": "salt$hash",
        "email": "u@example.com",
        "created_at": "2026-11-20 12:00:00",
        "role": "user",
        **extra,
    }


# ---------------------------------------------------------------------------
# 模型与唯一约束
# ---------------------------------------------------------------------------
def test_user_model_roundtrip_preserves_extra_fields():
    raw = _record(privileges=["all"], salt="deadbeef")
    row = User.from_record("alice", raw)
    restored = row.to_record()
    assert restored == raw
    assert row.password_hash == "salt$hash"
    assert row.username == "alice"
    assert row.uid == "NX_AAAAAAAAAAAAAAAA"


def test_username_is_unique_at_database_level(memory_db):
    with Session(memory_db) as session:
        session.add_all([
            User.from_record("same", _record("NX_1111111111111111")),
            User.from_record("same", _record("NX_2222222222222222")),
        ])
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_uid_is_unique_at_database_level(memory_db):
    with Session(memory_db) as session:
        session.add_all([
            User.from_record("alice", _record("NX_DUPLICATE_UID_001")),
            User.from_record("bob", _record("NX_DUPLICATE_UID_001")),
        ])
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_null_uids_coexist_for_legacy_backfill(memory_db):
    """历史用户没 uid 时存 NULL，多个 NULL 不违反 UNIQUE，回填后再补真实 uid。"""
    with Session(memory_db) as session:
        session.add_all([
            User.from_record("old1", {k: v for k, v in _record().items() if k != "uid"}),
            User.from_record("old2", {k: v for k, v in _record().items() if k != "uid"}),
        ])
        session.commit()
        assert session.query(User).count() == 2
        assert [row.uid for row in session.execute(select(User)).scalars()] == [None, None]


# ---------------------------------------------------------------------------
# 迁移：43 条真实数据、幂等、冲突检测、逐字段校验
# ---------------------------------------------------------------------------
def test_migrate_real_users_is_lossless_and_idempotent(memory_db):
    if not REAL_USERS_JSON.exists():
        pytest.skip("data/users.json 不存在，跳过真实数据迁移用例")
    payload = load_payload(REAL_USERS_JSON)
    assert len(payload) == 43

    with Session(memory_db) as session:
        first = migrate_payload(session, payload)
        session.commit()
        assert first == {"inserted": 43, "skipped": 0, "updated": 0, "total": 43}
        assert verify_database(session, payload) == {"total": 43, "mismatched": 0}

    with Session(memory_db) as session:
        second = migrate_payload(session, payload)
        session.commit()
        assert second == {"inserted": 0, "skipped": 43, "updated": 0, "total": 43}
        assert verify_database(session, payload) == {"total": 43, "mismatched": 0}


def test_migrate_detects_conflict_and_force_overrides(memory_db):
    payload = {"alice": _record()}
    with Session(memory_db) as session:
        migrate_payload(session, payload)
        session.commit()

    changed = {"alice": _record(email="changed@example.com")}
    with Session(memory_db) as session:
        with pytest.raises(MigrationError):
            migrate_payload(session, changed)
        session.rollback()

    with Session(memory_db) as session:
        stats = migrate_payload(session, changed, force=True)
        session.commit()
        assert stats["updated"] == 1
        assert verify_database(session, changed)["total"] == 1


def test_load_payload_rejects_duplicate_uid(tmp_path):
    path = tmp_path / "users.json"
    path.write_text(json.dumps({
        "alice": _record("NX_SAME_UID_0000001"),
        "bob": _record("NX_SAME_UID_0000001"),
    }), encoding="utf-8")
    with pytest.raises(MigrationError, match="uid 重复"):
        load_payload(path)


def test_load_payload_rejects_corrupt_json(tmp_path):
    path = tmp_path / "users.json"
    path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(MigrationError, match="合法 JSON"):
        load_payload(path)


# ---------------------------------------------------------------------------
# Session 存储层
# ---------------------------------------------------------------------------
def test_store_load_and_save_roundtrip(memory_db):
    payload = {
        "alice": _record("NX_1111111111111111", privileges=["all"]),
        "bob": _record("NX_2222222222222222"),
    }
    user_store.save_users(payload, bind=memory_db)
    assert user_store.count_users(bind=memory_db) == 2
    assert user_store.load_users(bind=memory_db) == payload
    assert user_store.find_by_uid("NX_1111111111111111", bind=memory_db)["username"] == "alice"
    assert user_store.find_by_username("bob", bind=memory_db)["uid"] == "NX_2222222222222222"
    assert user_store.uid_exists_db("NX_2222222222222222", bind=memory_db) is True
    assert user_store.find_by_uid("", bind=memory_db) is None


def test_store_unique_constraint_surfaces_as_duplicate_user_error(memory_db):
    payload = {
        "alice": _record("NX_SHARED_UID_00001"),
        "bob": _record("NX_SHARED_UID_00001"),
    }
    with pytest.raises(user_store.DuplicateUserError):
        user_store.save_users(payload, bind=memory_db)
    assert user_store.count_users(bind=memory_db) == 0, "冲突必须整批回滚"


def test_concurrent_writes_are_serialized(memory_db):
    """两个线程并发全量写：写锁把事务串行化，不产生重复行/半事务状态。"""
    payloads = [
        {"alice": _record("NX_1111111111111111")},
        {"bob": _record("NX_2222222222222222")},
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda p: user_store.save_users(p, bind=memory_db), payloads))

    rows = user_store.load_users(bind=memory_db)
    assert user_store.count_users(bind=memory_db) == 1
    assert set(rows) in ({"alice"}, {"bob"})


def test_auth_register_is_serialized_under_concurrency(tmp_path, monkeypatch):
    """同名并发注册只有一个成功；用的是隔离的内存 SQLite，不碰真实用户库。"""
    users_file = tmp_path / "users.json"
    monkeypatch.setattr(auth, "USERS_FILE", users_file)

    def worker(_):
        return auth.register_user("race_user", "StrongPass123")["ok"]

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(8)))
    assert results.count(True) == 1
    assert results.count(False) == 7
    assert user_store.count_users(users_file=users_file) == 1


def test_auth_public_return_signatures_unchanged(tmp_path, monkeypatch):
    """迁移后对外函数签名/返回键保持原状（password 键、uid、role）。"""
    monkeypatch.setattr(auth, "USERS_FILE", tmp_path / "users.json")
    created = auth.register_user("alice", "StrongPass123", "a@x.com")
    assert set(created) == {"ok", "message", "username", "uid"}
    record = auth.get_user("alice")
    assert record["password"].count("$") == 1
    assert record["role"] == "user"
    assert auth.get_user_by_uid(created["uid"])["username"] == "alice"
    assert auth.uid_exists(created["uid"]) is True
    assert auth.login_user("alice", "StrongPass123")["uid"] == created["uid"]
