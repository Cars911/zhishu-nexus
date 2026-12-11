"""回归测试：改密码后立刻重新登录，不能被黑名单判成「已撤销」。

真实事故：`revoke_user()` 记录撤销时刻用浮点秒，而 token 里的 `iatms` 是截断的毫秒值。
`float(iatms)/1000 <= revoked_at` 这个比较会让「同一毫秒内签发的新 token」也满足条件，
于是用户改完密码、立刻重新登录 → 401「认证令牌已注销或失效」，全量跑测试时稳定复现。
修法：撤销时刻向下取整到整毫秒，只封「早于该毫秒」签发的 token。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.security_advanced import TokenBlocklist


FIXED_NOW = 1_800_000_000.1234  # 撤销发生的那一瞬间


def _blocklist() -> TokenBlocklist:
    return TokenBlocklist(clock=lambda: FIXED_NOW)


def test_token_issued_in_same_millisecond_survives_revoke():
    bl = _blocklist()
    bl.revoke_user("alice")

    same_ms = {"uid": "alice", "iatms": int(FIXED_NOW * 1000)}
    assert bl.is_blocked("new-token", same_ms) is False, "同一毫秒签发的新 token 不能被封"


def test_token_issued_after_revoke_survives():
    bl = _blocklist()
    bl.revoke_user("alice")

    later = {"uid": "alice", "iatms": int(FIXED_NOW * 1000) + 250}
    assert bl.is_blocked("new-token", later) is False


def test_token_issued_before_revoke_is_blocked():
    bl = _blocklist()
    bl.revoke_user("alice")

    earlier = {"uid": "alice", "iatms": int(FIXED_NOW * 1000) - 5}
    assert bl.is_blocked("stolen-token", earlier) is True


def test_legacy_token_without_iatms_is_still_blocked():
    bl = _blocklist()
    bl.revoke_user("alice")

    legacy = {"username": "alice", "iat": int(FIXED_NOW) - 30}
    assert bl.is_blocked("legacy-token", legacy) is True


def test_other_users_are_not_affected():
    bl = _blocklist()
    bl.revoke_user("alice")

    bob = {"uid": "bob", "iatms": int(FIXED_NOW * 1000) - 5}
    assert bl.is_blocked("bob-token", bob) is False
