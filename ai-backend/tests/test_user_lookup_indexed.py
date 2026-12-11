"""鉴权查询必须是索引单行，不能每次把整张用户表读出来。

`get_current_user` 优先用 uid 定位用户，也就是**每个带 token 的请求**都会调
`get_user_by_uid`。原来的实现是 `_load_users()` 全表扫 + 遍历：
3000 个用户时实测 36 ms/次，单行索引查询 1.3 ms —— 27 倍，且随用户数线性增长。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import auth
import user_store


@pytest.fixture()
def seeded_users(tmp_path, monkeypatch):
    """造 200 个用户，把 auth.USERS_FILE 指过去（走内存引擎 + JSON 种子）。"""
    seed = {
        f"u{i:03d}": {
            "uid": f"NX_{i:016X}",
            "password": "x" * 60,
            "email": "",
            "created_at": "2026-01-01 00:00:00",
            "role": "user",
        }
        for i in range(200)
    }
    path = tmp_path / "users.json"
    path.write_text(json.dumps(seed), encoding="utf-8")
    monkeypatch.setattr(auth, "USERS_FILE", path)
    user_store._LEGACY_ENGINES.clear()
    user_store._INITIALIZED.clear()
    try:
        yield path, seed
    finally:
        user_store._LEGACY_ENGINES.clear()
        user_store._INITIALIZED.clear()


def _counting_load_users(monkeypatch):
    calls = {"n": 0}
    original = user_store.load_users

    def counting_load(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(user_store, "load_users", counting_load)
    monkeypatch.setattr(auth, "_load_users", counting_load)
    return calls


def test_uid_lookup_does_not_scan_all_users(seeded_users, monkeypatch):
    _, seed = seeded_users
    calls = _counting_load_users(monkeypatch)

    record = auth.get_user_by_uid(seed["u123"]["uid"])

    assert record is not None and record["username"] == "u123"
    assert calls["n"] == 0, "get_user_by_uid 又去全表扫了"


def test_username_lookup_does_not_scan_all_users(seeded_users, monkeypatch):
    _, seed = seeded_users
    calls = _counting_load_users(monkeypatch)

    record = auth.get_user("u042")

    assert record is not None and record["uid"] == seed["u042"]["uid"]
    assert calls["n"] == 0, "get_user 又去全表扫了"


def test_missing_lookups_return_none(seeded_users):
    assert auth.get_user("nobody") is None
    assert auth.get_user_by_uid("NX_FFFFFFFFFFFFFFFF") is None
    assert auth.get_user("") is None
    assert auth.get_user_by_uid("") is None
