"""关注系统 + 蓝V认证 + 权限防越权。

覆盖三块：
1. follows 表：关注 / 取消 / 幂等 / 自关注 400 / 不存在 404；
2. 公开记录：匿名不挂身份、管理员挂蓝V、following 由关注集合驱动；
3. 越权防线：注册接口永远写 role=user，资料接口夹带 role / is_verified 一律 403。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
import database
import routers.forum as forum
import routers.profile as profile_router
import user_store
from dependencies import get_current_user

ALICE = {"uid": "UID_ALICE", "nickname": "爱丽丝", "role": "user", "is_verified": False}
BOB = {"uid": "UID_BOB", "nickname": "鲍勃", "role": "user", "is_verified": False}
OFFICIAL = {"uid": "UID_OFFICIAL", "nickname": "智枢官方", "role": "admin", "is_verified": True}
_BY_UID = {u["uid"]: u for u in (ALICE, BOB, OFFICIAL)}


class _DummyBus:
    async def publish(self, *a, **k):
        return None


@pytest.fixture(autouse=True)
def _setup(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "follow.sqlite")
    monkeypatch.setattr(database, "_SCHEMA_READY", False)
    monkeypatch.setattr(database, "_WAL_READY_PATH", None)
    monkeypatch.setattr(forum.auth, "get_user_by_uid", lambda uid: _BY_UID.get(uid))
    monkeypatch.setattr(forum, "get_user", lambda username: {
        "alice": ALICE, "bob": BOB, "official": OFFICIAL,
    }.get(username))
    yield


def _client(uid: str = "UID_ALICE", username: str = "alice", role: str = "user"):
    app = FastAPI()
    app.include_router(forum.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": username, "uid": uid, "role": role,
    }
    app.state.event_bus = _DummyBus()
    return TestClient(app)


# --------------------------------------------------------------- 关注 / 取关


def test_follow_creates_relation_and_counts():
    client = _client()
    resp = client.post("/v1/forum/follow/UID_BOB")
    assert resp.status_code == 200
    body = resp.json()
    assert body["is_following"] is True
    assert body["followers"] == 1
    assert database.is_following("UID_ALICE", "UID_BOB") is True


def test_follow_is_idempotent():
    client = _client()
    client.post("/v1/forum/follow/UID_BOB")
    second = client.post("/v1/forum/follow/UID_BOB")
    assert second.status_code == 200
    assert second.json()["followers"] == 1
    stats = database.follow_stats("UID_BOB")
    assert stats == {"followers": 1, "following": 0}


def test_follow_self_rejected():
    resp = _client().post("/v1/forum/follow/UID_ALICE")
    assert resp.status_code == 400
    assert "自己" in resp.json()["detail"]


def test_follow_unknown_user_404():
    assert _client().post("/v1/forum/follow/UID_GHOST").status_code == 404


def test_unfollow_removes_and_is_idempotent():
    client = _client()
    client.post("/v1/forum/follow/UID_BOB")
    first = client.delete("/v1/forum/unfollow/UID_BOB")
    assert first.status_code == 200
    assert first.json()["is_following"] is False
    assert first.json()["followers"] == 0
    # 再取消一次依旧 200（幂等）
    assert client.delete("/v1/forum/unfollow/UID_BOB").status_code == 200
    assert database.is_following("UID_ALICE", "UID_BOB") is False


def test_follow_listing_batch():
    client = _client()
    client.post("/v1/forum/follow/UID_BOB")
    client.post("/v1/forum/follow/UID_OFFICIAL")
    assert database.list_following("UID_ALICE") == {"UID_BOB", "UID_OFFICIAL"}


# --------------------------------------------------------------- 主页名片数据


def test_user_card_official_payload():
    body = _client().get("/v1/forum/users/UID_OFFICIAL").json()
    assert body["user"]["official"] is True
    assert body["user"]["verified"] is True
    assert body["user"]["role"] == "admin"
    assert body["is_self"] is False
    assert body["is_following"] is False
    assert "username" not in body["user"]  # 绝不能下发登录名


def test_user_card_self_flag():
    body = _client().get("/v1/forum/users/UID_ALICE").json()
    assert body["is_self"] is True
    assert body["user"]["official"] is False


def test_user_card_reports_following_state():
    client = _client()
    client.post("/v1/forum/follow/UID_BOB")
    body = client.get("/v1/forum/users/UID_BOB").json()
    assert body["is_following"] is True
    assert body["followers"] == 1


# --------------------------------------------------------------- 公开记录装饰


def test_record_anonymous_has_no_identity():
    out = forum._forum_public_user_record(
        {"id": 1, "user_id": "official", "is_anonymous": True, "_viewer": "alice"}
    )
    assert out["author"] == "匿名同学"
    assert out["author_uid"] == ""
    assert out["author_verified"] is False
    assert out["following"] is False


def test_record_admin_gets_verified_badge():
    out = forum._forum_public_user_record(
        {"id": 2, "user_id": "official", "is_anonymous": False, "_viewer": "alice"}
    )
    assert out["author_verified"] is True
    assert out["author_role"] == "admin"
    assert out["author_uid"] == "UID_OFFICIAL"


def test_record_verified_flag_without_admin_role():
    forum.get_user = lambda username: {"uid": "UID_V", "nickname": "认证号", "role": "user", "is_verified": True}
    out = forum._forum_public_user_record(
        {"id": 3, "user_id": "v", "is_anonymous": False, "_viewer": "alice"}
    )
    assert out["author_verified"] is True
    assert out["developer_badge"] is False


def test_record_following_uses_precomputed_set():
    out = forum._forum_public_user_record(
        {"id": 4, "user_id": "bob", "is_anonymous": False, "_viewer": "alice",
         "_following_ids": {"UID_BOB"}}
    )
    assert out["following"] is True


# --------------------------------------------------------------- 越权防线


def test_register_forces_user_role(tmp_path, monkeypatch):
    path = tmp_path / "users.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(auth, "USERS_FILE", path)
    result = auth.register_user("newbie", "Passw0rd!2026")
    assert result["ok"] is True
    record = user_store.load_users(path)["newbie"]
    assert record["role"] == "user"
    assert record["is_verified"] is False


def test_register_request_has_no_role_field():
    from schemas import RegisterRequest

    req = RegisterRequest(username="newbie", password="Passw0rd!2026", role="admin")
    assert not hasattr(req, "role") or req.role != "admin"


@pytest.mark.parametrize("payload", [
    {"role": "admin"},
    {"is_verified": True},
    {"official": True},
    {"nickname": "正常昵称", "role": "admin"},
])
def test_profile_rejects_privilege_fields(tmp_path, monkeypatch, payload):
    path = tmp_path / "users.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(auth, "USERS_FILE", path)
    auth.register_user("plain", "Passw0rd!2026")
    uid = user_store.load_users(path)["plain"]["uid"]

    app = FastAPI()
    app.include_router(profile_router.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "username": "plain", "uid": uid, "role": "user",
    }
    resp = TestClient(app).post("/v1/user/profile", json=payload)
    assert resp.status_code == 403
    assert user_store.load_users(path)["plain"]["role"] == "user"


def test_post_detail_comments_carry_badge_and_follow_state():
    """评论区同样要挂蓝V与关注态；匿名评论不泄露任何身份。"""
    bob = _client("UID_BOB", "bob")
    post = bob.post("/v1/forum/posts", json={
        "title": "蓝V测试帖", "content": "正文", "is_anonymous": False,
    }).json()["post"]
    official = _client("UID_OFFICIAL", "official", role="admin")
    official.post(f"/v1/forum/posts/{post['id']}/comments", json={
        "content": "官方回复", "is_anonymous": False,
    })
    official.post(f"/v1/forum/posts/{post['id']}/comments", json={
        "content": "匿名回复", "is_anonymous": True,
    })

    alice = _client()
    alice.post("/v1/forum/follow/UID_OFFICIAL")
    comments = alice.get(f"/v1/forum/posts/{post['id']}").json()["post"]["comments"]
    real = next(c for c in comments if c["content"] == "官方回复")
    anon = next(c for c in comments if c["content"] == "匿名回复")

    assert real["author_uid"] == "UID_OFFICIAL"
    assert real["author_verified"] is True
    assert real["following"] is True
    assert anon["author"] == "匿名同学"
    assert anon["author_uid"] == ""
    assert anon["author_verified"] is False
    assert anon["following"] is False
