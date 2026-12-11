"""账户级登录锁定：不能变成内存泄漏。

`/v1/auth/login` 对任何人开放，`_failed_logins` 原先是个无上限 dict，
而且 `check_account_lockout()` 会给**每个**被尝试的用户名写一条记录
（初次登录也会留空列表）——随机用户名刷一遍就能把它撑大。
"""
import time

import pytest

from routers import auth as auth_router


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    auth_router._failed_logins.clear()
    monkeypatch.setattr(auth_router, "_LOCKOUT_MAX_BUCKETS", 4096)
    yield
    auth_router._failed_logins.clear()


def test_unknown_username_does_not_create_entry():
    before = len(auth_router._failed_logins)
    locked, remaining = auth_router.check_account_lockout("never-seen-user")
    assert (locked, remaining) == (False, 0)
    assert len(auth_router._failed_logins) == before
    assert "never-seen-user" not in auth_router._failed_logins


def test_five_failures_lock_the_account():
    for _ in range(5):
        auth_router.register_failed_login("victim")
    locked, remaining = auth_router.check_account_lockout("victim")
    assert locked is True
    assert remaining > 0


def test_success_path_clears_failures():
    for _ in range(3):
        auth_router.register_failed_login("alice")
    assert "alice" in auth_router._failed_logins
    auth_router.clear_failed_login("alice")
    assert "alice" not in auth_router._failed_logins
    assert auth_router.check_account_lockout("alice") == (False, 0)


def test_bucket_cap_holds_under_random_usernames(monkeypatch):
    monkeypatch.setattr(auth_router, "_LOCKOUT_MAX_BUCKETS", 8)
    for i in range(40):
        auth_router.register_failed_login(f"bot-{i}")
    assert len(auth_router._failed_logins) <= 8


def test_expired_buckets_are_pruned(monkeypatch):
    monkeypatch.setattr(auth_router, "_LOCKOUT_MAX_BUCKETS", 2)
    # 造两条「早就过期」的记录
    stale = time.monotonic() - auth_router._LOCKOUT_WINDOW_SECONDS - 60
    auth_router._failed_logins["old-1"] = [stale]
    auth_router._failed_logins["old-2"] = [stale]
    auth_router.register_failed_login("fresh")
    assert "old-1" not in auth_router._failed_logins
    assert "old-2" not in auth_router._failed_logins
    assert "fresh" in auth_router._failed_logins
