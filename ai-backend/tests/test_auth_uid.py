"""auth.py 的 NX_UID 接入测试：注册、回填、查询与 Token 载荷。"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import auth

UID_RE = re.compile(r"^NX_[A-Za-z0-9]{16}$")


@pytest.fixture
def users_file(tmp_path, monkeypatch):
    """把用户库指向临时文件，绝不触碰真实 data/users.json。"""
    path = tmp_path / "users.json"
    monkeypatch.setattr(auth, "USERS_FILE", path)
    monkeypatch.setattr(auth, "DATA_DIR", tmp_path)
    return path


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 注册 / 管理员创建
# ---------------------------------------------------------------------------
def test_register_assigns_uid(users_file):
    result = auth.register_user("alice", "StrongPass123")
    assert result["ok"] is True
    assert UID_RE.match(result["uid"])
    assert _read(users_file)["alice"]["uid"] == result["uid"]


def test_two_users_get_distinct_uids(users_file):
    a = auth.register_user("alice", "StrongPass123")["uid"]
    b = auth.register_user("bob", "StrongPass123")["uid"]
    assert a != b


def test_admin_user_gets_uid(users_file):
    result = auth.create_admin_user("root", "StrongPass1234")
    assert result["ok"] is True
    assert UID_RE.match(result["uid"])
    assert _read(users_file)["root"]["uid"] == result["uid"]


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------
def test_uid_exists_and_get_user_by_uid(users_file):
    uid = auth.register_user("carol", "StrongPass123")["uid"]
    assert auth.uid_exists(uid) is True
    assert auth.uid_exists("NX_不存在") is False
    assert auth.uid_exists("") is False

    found = auth.get_user_by_uid(uid)
    assert found["username"] == "carol"
    assert found["uid"] == uid
    assert auth.get_user_by_uid("NX_nope") is None
    assert auth.get_user_by_uid("") is None


# ---------------------------------------------------------------------------
# 历史用户回填
# ---------------------------------------------------------------------------
def test_legacy_user_is_backfilled_and_persisted(users_file):
    users_file.write_text(
        json.dumps({"old": {"password": "x", "role": "user", "email": "", "created_at": "2026"}}),
        encoding="utf-8",
    )
    loaded = auth._load_users()
    uid = loaded["old"]["uid"]
    assert UID_RE.match(uid)
    # 必须落盘，而不是只在内存里补
    assert _read(users_file)["old"]["uid"] == uid


def test_backfill_is_idempotent(users_file):
    users_file.write_text(
        json.dumps({"old": {"password": "x", "role": "user"}}), encoding="utf-8"
    )
    first = auth._load_users()["old"]["uid"]
    second = auth._load_users()["old"]["uid"]
    assert first == second


def test_backfill_gives_each_legacy_user_a_distinct_uid(users_file):
    users_file.write_text(
        json.dumps({
            "u1": {"password": "x", "role": "user"},
            "u2": {"password": "x", "role": "user"},
            "u3": {"password": "x", "role": "admin"},
        }),
        encoding="utf-8",
    )
    users = auth._load_users()
    uids = [record["uid"] for record in users.values()]
    assert len(set(uids)) == 3
    assert all(UID_RE.match(uid) for uid in uids)


def test_existing_uid_is_never_overwritten(users_file):
    users_file.write_text(
        json.dumps({"kept": {"password": "x", "role": "user", "uid": "NX_" + "A" * 16}}),
        encoding="utf-8",
    )
    assert auth._load_users()["kept"]["uid"] == "NX_" + "A" * 16


# ---------------------------------------------------------------------------
# JWT 载荷
# ---------------------------------------------------------------------------
def test_token_payload_carries_uid(users_file):
    uid = auth.register_user("dave", "StrongPass123")["uid"]
    token = auth.create_token("dave")
    payload = auth.verify_token(token)
    assert payload["uid"] == uid
    assert payload["username"] == "dave"


def test_login_result_includes_uid(users_file):
    uid = auth.register_user("erin", "StrongPass123")["uid"]
    result = auth.login_user("erin", "StrongPass123")
    assert result["ok"] is True
    assert result["uid"] == uid
    assert auth.verify_token(result["token"])["uid"] == uid


def test_create_token_for_unknown_user_omits_uid(users_file):
    payload = auth.verify_token(auth.create_token("ghost"))
    assert "uid" not in payload
