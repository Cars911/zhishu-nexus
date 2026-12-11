"""dependencies.get_current_user 的 uid 鉴权适配测试。

约定：token 带 uid 时必须走 uid 查询；历史 token（无 uid）才回落到 username，
且返回的身份字典始终带 uid，供上层业务使用。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import HTTPException

import dependencies


def _call(**kwargs):
    return asyncio.run(dependencies.get_current_user(**kwargs))


def test_prefers_uid_lookup(monkeypatch):
    monkeypatch.setattr(
        dependencies, "verify_token",
        lambda token: {"username": "陈旧用户名", "uid": "NX_abc"},
    )
    seen = {}

    def fake_by_uid(uid):
        seen["uid"] = uid
        return {"username": "alice", "uid": uid, "role": "admin"}

    monkeypatch.setattr(dependencies, "get_user_by_uid", fake_by_uid)
    monkeypatch.setattr(
        dependencies, "get_user",
        lambda name: pytest.fail("有 uid 时不应回落到 username 查询"),
    )

    user = _call(authorization="Bearer token")
    assert seen["uid"] == "NX_abc"
    assert user["username"] == "alice"
    assert user["role"] == "admin"


def test_uid_not_found_returns_401(monkeypatch):
    monkeypatch.setattr(dependencies, "verify_token", lambda token: {"uid": "NX_missing"})
    monkeypatch.setattr(dependencies, "get_user_by_uid", lambda uid: None)

    with pytest.raises(HTTPException) as info:
        _call(authorization="Bearer token")
    assert info.value.status_code == 401
    assert info.value.detail == "用户不存在"


def test_legacy_token_falls_back_to_username(monkeypatch):
    monkeypatch.setattr(dependencies, "verify_token", lambda token: {"username": "bob"})
    monkeypatch.setattr(
        dependencies, "get_user_by_uid",
        lambda uid: pytest.fail("无 uid 的 token 不应走 uid 查询"),
    )
    monkeypatch.setattr(
        dependencies, "get_user",
        lambda name: {"uid": "NX_backfilled", "role": "user", "email": "b@x"},
    )

    user = _call(authorization="Bearer token")
    assert user["username"] == "bob"
    assert user["uid"] == "NX_backfilled", "回填后的 uid 必须随身份一起返回"


def test_token_without_identity_returns_401(monkeypatch):
    monkeypatch.setattr(dependencies, "verify_token", lambda token: {"exp": 1})
    with pytest.raises(HTTPException) as info:
        _call(authorization="Bearer token")
    assert info.value.status_code == 401


def test_legacy_user_missing_returns_401(monkeypatch):
    monkeypatch.setattr(dependencies, "verify_token", lambda token: {"username": "ghost"})
    monkeypatch.setattr(dependencies, "get_user", lambda name: None)
    with pytest.raises(HTTPException) as info:
        _call(authorization="Bearer token")
    assert info.value.status_code == 401
